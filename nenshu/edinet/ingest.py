"""日次クロール: EDINET 一覧 → DB 登録 → XBRL zip ダウンロード/展開."""

from __future__ import annotations

import logging
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from nenshu.config import Config
from nenshu.db import Company, Document, Run, session_scope
from nenshu.edinet.client import EdinetClient
from nenshu.progress import ProgressCallback, StopRequested

logger = logging.getLogger(__name__)


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def fetch_range(
    cfg: Config,
    days: int | None = None,
    progress: ProgressCallback | None = None,
) -> int:
    """直近 N 日分の有報を取得し DB に登録/ダウンロード. 取り込み件数を返す."""
    days = days or cfg.settings.fetch.default_days
    target_codes = set(cfg.settings.target.doc_type_codes)
    target_form_codes = set(cfg.settings.target.form_codes)
    listed_only = cfg.settings.target.listed_only
    excluded = set(cfg.settings.target.exclude_edinet_codes)
    processed = 0

    def _progress(cur: int, total: int, label: str = "") -> None:
        if progress:
            progress(cur, total, label)

    stopped = False
    with session_scope() as s:
        run = Run(type="fetch", started_at=datetime.utcnow())
        s.add(run)
        s.commit()

        try:
            with EdinetClient(
                cfg.secrets.edinet_api_key,
                timeout=cfg.settings.fetch.request_timeout_sec,
                max_retries=cfg.settings.fetch.max_retries,
            ) as client:
                # フェーズ1: 全日付の一覧を取得し対象書類を集める
                jobs: list[dict] = []
                for offset in range(days):
                    try:
                        _progress(0, max(len(jobs), 1), f"一覧取得 {date.today() - timedelta(days=offset)}")
                    except StopRequested:
                        stopped = True
                        break
                    target_day = date.today() - timedelta(days=offset)
                    logger.info("EDINET list %s", target_day)
                    payload = client.list_documents(target_day)
                    for result in payload.get("results", []):
                        doc_type = str(result.get("docTypeCode") or "")
                        if doc_type not in target_codes:
                            continue
                        form_code = str(result.get("formCode") or "")
                        if target_form_codes and form_code not in target_form_codes:
                            continue
                        # 上場企業のみ (証券コードが付いているもの) に絞る
                        if listed_only and not result.get("secCode"):
                            continue
                        edinet_code = result.get("edinetCode")
                        if not edinet_code or edinet_code in excluded:
                            continue
                        if not result.get("docID"):
                            continue
                        jobs.append(result)

                total = len(jobs)
                if not stopped:
                    try:
                        _progress(0, total, f"対象 {total} 件")
                    except StopRequested:
                        stopped = True

                # フェーズ2: ダウンロード (停止可能、各イテレーションでコミット)
                if not stopped:
                    for i, result in enumerate(jobs, 1):
                        edinet_code = result["edinetCode"]
                        doc_id = result["docID"]
                        filer = (result.get("filerName") or "")[:30]
                        try:
                            _progress(i, total, f"DL {filer} ({doc_id})")
                        except StopRequested:
                            stopped = True
                            break

                        company = s.get(Company, edinet_code)
                        if company is None:
                            company = Company(
                                edinet_code=edinet_code,
                                securities_code=result.get("secCode"),
                                name=result.get("filerName") or "",
                            )
                            s.add(company)
                        else:
                            if result.get("filerName"):
                                company.name = result["filerName"]
                            if result.get("secCode"):
                                company.securities_code = result["secCode"]

                        doc = s.get(Document, doc_id)
                        if doc is None:
                            doc = Document(
                                doc_id=doc_id,
                                edinet_code=edinet_code,
                                doc_type_code=str(result.get("docTypeCode") or ""),
                                doc_description=result.get("docDescription"),
                                period_start=result.get("periodStart"),
                                period_end=result.get("periodEnd"),
                                submitted_at=_parse_dt(result.get("submitDateTime")),
                                status="discovered",
                            )
                            s.add(doc)

                        if doc.status == "discovered" or not doc.xbrl_path:
                            dest_dir = cfg.paths.raw_dir / edinet_code / doc_id
                            zip_path = dest_dir / f"{doc_id}.zip"
                            try:
                                client.download_document(doc_id, zip_path, doc_type=1)
                                _extract_zip(zip_path, dest_dir)
                                doc.xbrl_path = str(dest_dir)
                                doc.status = "downloaded"
                                processed += 1
                            except Exception:  # noqa: BLE001
                                logger.exception("download failed for %s", doc_id)
                                doc.status = "failed"
                                doc.updated_at = datetime.utcnow()

                        # 各イテレーションでコミットして途中停止しても進捗を残す
                        s.commit()

            run.ok = 0 if stopped else 1
            run.items_processed = processed
            if stopped:
                run.error = f"stopped by user after {processed} items"
        except Exception as e:  # noqa: BLE001
            run.ok = 0
            run.error = str(e)
            raise
        finally:
            run.finished_at = datetime.utcnow()

    if stopped:
        raise StopRequested()
    return processed


def _extract_zip(zip_path: Path, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest)


def list_pending_extract(limit: int = 100) -> list[str]:
    with session_scope() as s:
        rows = s.execute(
            select(Document.doc_id).where(Document.status == "downloaded").limit(limit)
        ).all()
        return [r[0] for r in rows]
