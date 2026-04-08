"""OpenAI による記事生成パイプライン.

facts テーブルから company コンテキストを構築し、セクション単位で gpt-4o-mini を呼ぶ。
プロンプト本文・文字数規約は prompts/ 配下で運用者があとから差し替えられる。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from openai import OpenAI
from sqlalchemy import select

from nenshu.config import Config
from nenshu.db import Article, Company, Document, Fact, Run, session_scope
from nenshu.progress import ProgressCallback, StopRequested

logger = logging.getLogger(__name__)

# 1M tokens あたりのドル単価 (gpt-4o-mini, 2026/04 時点の概算)
MINI_INPUT_USD_PER_MTOK = 0.15
MINI_OUTPUT_USD_PER_MTOK = 0.60

PROMPT_DIR = Path(__file__).parent / "prompts"


def _load_system_prompt() -> str:
    return (PROMPT_DIR / "system.md").read_text(encoding="utf-8")


def _load_sections() -> dict[str, dict]:
    return yaml.safe_load((PROMPT_DIR / "sections.yml").read_text(encoding="utf-8"))


def _build_context(session, doc: Document) -> dict[str, Any]:
    company = session.get(Company, doc.edinet_code)
    facts = session.execute(select(Fact).where(Fact.doc_id == doc.doc_id)).scalars().all()
    numeric: dict[str, Any] = {}
    text_blocks: dict[str, str] = {}
    for f in facts:
        if f.value_num is not None:
            numeric[f.key] = {"value": f.value_num, "unit": f.unit, "period": f.period}
        elif f.value_text:
            # narrative は長いので 8K 文字でクリップ
            text_blocks[f.key] = f.value_text[:8000]
    return {
        "company": {
            "edinet_code": doc.edinet_code,
            "securities_code": company.securities_code if company else None,
            "name": company.name if company else "",
            "fiscal_year_end": company.fiscal_year_end if company else None,
        },
        "document": {
            "doc_id": doc.doc_id,
            "doc_type_code": doc.doc_type_code,
            "period_start": doc.period_start,
            "period_end": doc.period_end,
            "submitted_at": doc.submitted_at.isoformat() if doc.submitted_at else None,
        },
        "facts_numeric": numeric,
        "facts_text": text_blocks,
    }


def _call_openai(
    client: OpenAI, model: str, system_prompt: str, user_prompt: str, max_output_tokens: int
) -> tuple[str, int, int]:
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=max_output_tokens,
        temperature=0.4,
    )
    msg = resp.choices[0].message.content or ""
    usage = resp.usage
    in_tok = usage.prompt_tokens if usage else 0
    out_tok = usage.completion_tokens if usage else 0
    return msg, in_tok, out_tok


def _section_prompt(section_key: str, section_def: dict, context: dict) -> str:
    return (
        f"# 依頼セクション\n"
        f"section_key: {section_key}\n"
        f"見出し: {section_def['heading']}\n"
        f"目標文字数: {section_def.get('target_chars', 500)}\n"
        f"執筆ガイド:\n{section_def.get('guideline', '').strip()}\n\n"
        f"# 会社・書類情報\n```json\n{json.dumps(context['company'], ensure_ascii=False, indent=2)}\n"
        f"{json.dumps(context['document'], ensure_ascii=False, indent=2)}\n```\n\n"
        f"# facts (数値)\n```json\n{json.dumps(context['facts_numeric'], ensure_ascii=False, indent=2)}\n```\n\n"
        f"# facts (テキスト)\n```\n"
        + "\n\n".join(f"## {k}\n{v}" for k, v in context["facts_text"].items())
        + f"\n```\n\n出力: 見出し `## {section_def['heading']}` から始まる Markdown 本文のみ。前置きや締め文は不要。"
    )


def generate_article_for_doc(cfg: Config, doc_id: str) -> int:
    """単一 document に対し記事を生成し articles に保存. article.id を返す."""
    if not cfg.secrets.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not set")

    client = OpenAI(api_key=cfg.secrets.openai_api_key)
    system_prompt = _load_system_prompt()
    sections = _load_sections()
    enabled = cfg.settings.generate.sections

    with session_scope() as s:
        run = Run(type="generate", started_at=datetime.utcnow())
        s.add(run)
        s.flush()

        try:
            doc = s.get(Document, doc_id)
            if doc is None:
                raise ValueError(f"document not found: {doc_id}")
            context = _build_context(s, doc)
            company_name = context["company"].get("name") or doc_id

            body_parts: list[str] = []
            total_in = 0
            total_out = 0

            for key in enabled:
                if key not in sections:
                    logger.warning("unknown section %s", key)
                    continue
                user_prompt = _section_prompt(key, sections[key], context)
                text, in_tok, out_tok = _call_openai(
                    client,
                    cfg.settings.model,
                    system_prompt,
                    user_prompt,
                    cfg.settings.generate.max_output_tokens,
                )
                body_parts.append(text.strip())
                total_in += in_tok
                total_out += out_tok

            body_md = f"# {company_name} 年収・企業分析\n\n" + "\n\n".join(body_parts)
            cost = (
                total_in / 1_000_000 * MINI_INPUT_USD_PER_MTOK
                + total_out / 1_000_000 * MINI_OUTPUT_USD_PER_MTOK
            )

            article = Article(
                doc_id=doc.doc_id,
                status="generated",
                title=f"{company_name}の平均年収・事業内容・将来性",
                slug=f"{doc.edinet_code}-{(doc.period_end or '').replace('-', '')}",
                body_md=body_md,
                model=cfg.settings.model,
                tokens_in=total_in,
                tokens_out=total_out,
                cost_usd=cost,
                generated_at=datetime.utcnow(),
            )
            s.add(article)
            s.flush()

            run.ok = 1
            run.items_processed = 1
            return article.id
        except Exception as e:  # noqa: BLE001
            run.ok = 0
            run.error = str(e)
            raise
        finally:
            run.finished_at = datetime.utcnow()


def generate_pending(
    cfg: Config,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
) -> int:
    """status='extracted' な document のうち未生成のものを順次生成."""
    with session_scope() as s:
        stmt = (
            select(Document.doc_id, Document.edinet_code)
            .outerjoin(Article, Article.doc_id == Document.doc_id)
            .where(Document.status == "extracted", Article.id.is_(None))
        )
        if limit:
            stmt = stmt.limit(limit)
        rows = s.execute(stmt).all()
        edinet_to_name = {
            c.edinet_code: c.name
            for c in s.execute(select(Company)).scalars()
        }

    total = len(rows)
    if progress:
        try:
            progress(0, total, f"対象 {total} 件")
        except StopRequested:
            return 0

    count = 0
    for i, (doc_id, edinet_code) in enumerate(rows, 1):
        name = (edinet_to_name.get(edinet_code, edinet_code) or "")[:30]
        if progress:
            try:
                progress(i, total, f"記事生成 {name}")
            except StopRequested:
                raise
        try:
            generate_article_for_doc(cfg, doc_id)
            count += 1
        except Exception:
            logger.exception("generation failed for %s", doc_id)
    return count
