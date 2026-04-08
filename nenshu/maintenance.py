"""データメンテナンス: 現在のフィルタに合わないドキュメントを削除する."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlalchemy import select

from nenshu.config import Config
from nenshu.db import Article, Company, Document, Fact, session_scope

logger = logging.getLogger(__name__)


def _doc_form_code(xbrl_dir: Path) -> str | None:
    """raw ディレクトリ内の本文 .xbrl ファイル名から formCode を推測する.

    EDINET の本文ファイル名は `<namespace><formCode>-...` の形式。
    例: jpcrp030000-asr-001_...  → 030000 (一般事業会社の有報)
        jpsps070000-asr-001_...  → 070000 (投資信託の特定有報)
    """
    public = xbrl_dir / "XBRL" / "PublicDoc"
    if not public.exists():
        return None
    for f in public.glob("*.xbrl"):
        name = f.name
        # 先頭の名前空間プレフィックスを取り除いて 6 桁の formCode を抽出
        for prefix in ("jpcrp", "jpsps", "jpdei"):
            if name.startswith(prefix):
                rest = name[len(prefix) :]
                if len(rest) >= 6 and rest[:6].isdigit():
                    return rest[:6]
        # それ以外は最初のハイフン前を返す
        head = name.split("-", 1)[0]
        digits = "".join(c for c in head if c.isdigit())
        if len(digits) >= 6:
            return digits[:6]
    return None


def purge_non_matching(cfg: Config) -> dict:
    """現在の target フィルタ (form_codes / listed_only) に合わない書類を削除."""
    target_form_codes = set(cfg.settings.target.form_codes)
    listed_only = cfg.settings.target.listed_only

    deleted = 0
    kept = 0
    freed = 0

    with session_scope() as s:
        docs = list(s.execute(select(Document)).scalars())
        for d in docs:
            xbrl_path = Path(d.xbrl_path) if d.xbrl_path else None
            form_code = _doc_form_code(xbrl_path) if xbrl_path else None

            # 削除条件: フォーム不一致 OR (上場限定でかつ会社に証券コードがない)
            should_delete = False
            if target_form_codes and (form_code is None or form_code not in target_form_codes):
                should_delete = True
            if listed_only:
                comp = s.get(Company, d.edinet_code)
                if comp is None or not comp.securities_code:
                    should_delete = True

            if should_delete:
                # 関連 facts / articles を削除
                s.execute(
                    Fact.__table__.delete().where(Fact.doc_id == d.doc_id)
                )
                s.execute(
                    Article.__table__.delete().where(Article.doc_id == d.doc_id)
                )
                s.delete(d)

                # raw ディレクトリも削除
                if xbrl_path and xbrl_path.exists():
                    try:
                        size = sum(
                            f.stat().st_size for f in xbrl_path.rglob("*") if f.is_file()
                        )
                        freed += size
                        shutil.rmtree(xbrl_path)
                    except Exception:
                        logger.exception("failed to remove %s", xbrl_path)
                deleted += 1
            else:
                kept += 1

        s.flush()

        # 孤立した Company (もうドキュメントが残っていないもの) を削除
        orphan = 0
        companies = list(s.execute(select(Company)).scalars())
        for c in companies:
            still_has = s.execute(
                select(Document.doc_id).where(Document.edinet_code == c.edinet_code)
            ).first()
            if not still_has:
                s.delete(c)
                orphan += 1

    return {
        "deleted_docs": deleted,
        "kept_docs": kept,
        "freed_bytes": freed,
        "orphan_companies": orphan,
    }


def purge_all_raw(cfg: Config) -> int:
    """data/raw 配下を完全に削除して DB の documents/facts/articles/runs もクリア.

    Companies は残す (将来の参考用)。
    """
    with session_scope() as s:
        s.execute(Article.__table__.delete())
        s.execute(Fact.__table__.delete())
        s.execute(Document.__table__.delete())

    raw_dir = cfg.paths.raw_dir
    freed = 0
    if raw_dir.exists():
        for child in raw_dir.iterdir():
            if child.is_dir():
                freed += sum(f.stat().st_size for f in child.rglob("*") if f.is_file())
                shutil.rmtree(child)
    return freed
