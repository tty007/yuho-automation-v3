"""DB 上の Document に対し XBRL 解析を実行し facts テーブルへ書き込む."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy import delete, select

from nenshu.config import Config
from nenshu.db import Company, Document, Fact, Run, session_scope
from nenshu.progress import ProgressCallback, StopRequested
from nenshu.xbrl.parser import COMPANY_NAME_FACT_KEYS, parse_document

logger = logging.getLogger(__name__)


def extract_pending(
    cfg: Config,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
) -> int:
    """status='downloaded' の document を順次解析し facts に保存."""
    processed = 0

    def _progress(cur: int, total: int, label: str = "") -> None:
        if progress:
            progress(cur, total, label)

    stopped = False
    with session_scope() as s:
        run = Run(type="extract", started_at=datetime.utcnow())
        s.add(run)
        s.commit()

        try:
            stmt = select(Document).where(Document.status == "downloaded")
            if limit:
                stmt = stmt.limit(limit)
            docs = list(s.execute(stmt).scalars())
            total = len(docs)
            try:
                _progress(0, total, f"対象 {total} 件")
            except StopRequested:
                stopped = True

            if not stopped:
                for i, doc in enumerate(docs, 1):
                    if not doc.xbrl_path:
                        continue
                    comp = s.get(Company, doc.edinet_code)
                    name = (comp.name if comp else doc.edinet_code)[:30]
                    try:
                        _progress(i, total, f"解析中 {name}")
                    except StopRequested:
                        stopped = True
                        break
                    count = _extract_one(s, doc, Path(doc.xbrl_path))
                    if count > 0:
                        doc.status = "extracted"
                        processed += 1
                    else:
                        doc.status = "failed"
                    doc.updated_at = datetime.utcnow()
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


def extract_one_by_id(cfg: Config, doc_id: str) -> int:
    with session_scope() as s:
        doc = s.get(Document, doc_id)
        if doc is None or not doc.xbrl_path:
            return 0
        count = _extract_one(s, doc, Path(doc.xbrl_path))
        if count > 0:
            doc.status = "extracted"
        return count


def _extract_one(session, doc: Document, xbrl_dir: Path) -> int:
    parsed = parse_document(xbrl_dir)
    if not parsed.facts:
        logger.warning("no facts extracted for %s", doc.doc_id)
        return 0

    session.execute(delete(Fact).where(Fact.doc_id == doc.doc_id))
    for f in parsed.facts:
        session.add(
            Fact(
                doc_id=doc.doc_id,
                key=f.key,
                value_text=f.value_text,
                value_num=f.value_num,
                unit=f.unit,
                period=f.period,
                context_ref=f.context_ref,
            )
        )

    # 会社名を Document / Company に反映 (有報のカバーページ記載を優先)
    cover_name = _pick_cover_name(parsed.facts)
    if cover_name:
        doc.doc_description = doc.doc_description or ""
        # Company.name を上書き (filerName より cover page の方が正)
        company = session.get(Company, doc.edinet_code)
        if company is not None and company.name != cover_name:
            company.name = cover_name

    return len(parsed.facts)


def _pick_cover_name(facts) -> str | None:
    """parsed.facts から有報の会社名を優先順位で選ぶ."""
    by_key: dict[str, str] = {}
    for f in facts:
        if f.key in COMPANY_NAME_FACT_KEYS and f.value_text:
            by_key.setdefault(f.key, f.value_text.strip())
    for key in COMPANY_NAME_FACT_KEYS:
        if by_key.get(key):
            return by_key[key]
    return None
