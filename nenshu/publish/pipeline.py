"""publish_mode に応じた WordPress 投稿フロー."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from markdown_it import MarkdownIt
from sqlalchemy import select

from nenshu.config import Config
from nenshu.db import Article, Company, Document, Fact, Run, session_scope
from nenshu.images.render import render_eyecatch
from nenshu.progress import ProgressCallback, StopRequested
from nenshu.publish.wordpress import WordPressClient

logger = logging.getLogger(__name__)

_md = MarkdownIt("commonmark", {"breaks": True, "html": False})


def _md_to_html(md: str) -> str:
    return _md.render(md)


def _build_acf_payload(facts: list[Fact], field_map: dict[str, str]) -> dict:
    by_key = {f.key: f for f in facts}
    out: dict = {}
    for key, acf_field in field_map.items():
        f = by_key.get(key)
        if f is None:
            continue
        out[acf_field] = f.value_num if f.value_num is not None else f.value_text
    return out


def _ensure_eyecatch(cfg: Config, article: Article, doc: Document, facts: list[Fact]) -> Path:
    if article.eyecatch_path and Path(article.eyecatch_path).exists():
        return Path(article.eyecatch_path)
    salary = next(
        (f.value_num for f in facts if f.key == "average_annual_salary" and f.value_num),
        None,
    )
    company_name = (
        next((f.value_text for f in facts if f.key == "company_name_cover_page"), None) or ""
    )
    if not company_name:
        with session_scope() as s:
            comp = s.get(Company, doc.edinet_code)
            company_name = comp.name if comp else doc.edinet_code

    out_path = cfg.paths.images_dir / doc.edinet_code / f"{doc.doc_id}_eyecatch.png"
    return render_eyecatch(cfg.settings.images, out_path, company_name, salary)


def publish_article(cfg: Config, article_id: int) -> dict:
    """settings.publish_mode に従って 1 記事を公開."""
    mode = cfg.settings.publish_mode
    with session_scope() as s:
        article = s.get(Article, article_id)
        if article is None:
            raise ValueError(f"article not found: {article_id}")
        if article.status not in ("generated", "approved", "draft"):
            logger.info("skip article %s (status=%s)", article.id, article.status)
            return {"skipped": True, "status": article.status}

        doc = s.get(Document, article.doc_id)
        facts = list(s.execute(select(Fact).where(Fact.doc_id == article.doc_id)).scalars())

        # eyecatch を確保
        eyecatch_path = _ensure_eyecatch(cfg, article, doc, facts)
        article.eyecatch_path = str(eyecatch_path)

        # HTML レンダリング
        body_html = _md_to_html(article.body_md or "")
        article.body_html = body_html

        if mode == "local_review":
            # ローカルレビュー: WP には送らず draft 状態のまま終了
            article.status = "draft"
            return {"mode": mode, "status": "draft", "wp_post_id": None}

        target_wp_status = "publish" if mode == "auto" else "draft"

        with WordPressClient(
            cfg.secrets.wp_url, cfg.secrets.wp_user, cfg.secrets.wp_app_password
        ) as wp:
            cat_id = wp.get_category_id_by_slug(cfg.settings.wordpress.default_category_slug)
            media = wp.upload_media(eyecatch_path, alt_text=article.title)
            acf = _build_acf_payload(facts, cfg.settings.wordpress.acf_field_map)

            post = wp.create_post(
                title=article.title or "",
                content_html=body_html,
                slug=article.slug,
                status=target_wp_status,
                category_ids=[cat_id] if cat_id else None,
                featured_media_id=media.get("id"),
                acf_fields=acf or None,
            )

        article.wp_post_id = post.get("id")
        article.status = "published" if mode == "auto" else "queued"
        article.published_at = datetime.utcnow() if mode == "auto" else None
        return {"mode": mode, "status": article.status, "wp_post_id": article.wp_post_id}


def publish_pending(
    cfg: Config,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
) -> int:
    with session_scope() as s:
        stmt = select(Article.id, Article.title).where(Article.status == "generated")
        if limit:
            stmt = stmt.limit(limit)
        rows = s.execute(stmt).all()

    total = len(rows)
    if progress:
        try:
            progress(0, total, f"対象 {total} 件")
        except StopRequested:
            return 0

    count = 0
    for i, (aid, title) in enumerate(rows, 1):
        if progress:
            try:
                progress(i, total, f"投稿 {(title or '')[:30]}")
            except StopRequested:
                raise
        try:
            publish_article(cfg, aid)
            count += 1
        except Exception:
            logger.exception("publish failed for article %s", aid)
    return count


def approve_and_publish(cfg: Config, article_id: int) -> dict:
    """ローカルレビュー後の手動承認 → 即時 WP publish."""
    # 一時的に publish_mode を auto 相当に切り替えて発行
    with session_scope() as s:
        article = s.get(Article, article_id)
        if article is None:
            raise ValueError(f"article not found: {article_id}")
        article.status = "approved"

    saved_mode = cfg.settings.publish_mode
    cfg.settings.publish_mode = "auto"
    try:
        return publish_article(cfg, article_id)
    finally:
        cfg.settings.publish_mode = saved_mode
