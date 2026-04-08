"""nenshu CLI (Click)."""

from __future__ import annotations

import logging
import sys
from datetime import datetime

import click
from rich.console import Console
from rich.table import Table
from sqlalchemy import func, select

from nenshu.config import get_config
from nenshu.db import Article, Run, init_db, session_scope

console = Console()


def _setup() -> None:
    cfg = get_config()
    init_db(cfg.paths.db_path)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(cfg.paths.log_dir / "nenshu.log", encoding="utf-8"),
        ],
    )


@click.group()
def cli() -> None:
    """年収辞典 自動記事生成パイプライン."""
    _setup()


@cli.command()
@click.option("--days", type=int, default=None, help="直近何日分を取得するか")
def fetch(days: int | None) -> None:
    """EDINET から有報をクロールして XBRL を取得."""
    from nenshu.edinet.ingest import fetch_range

    cfg = get_config()
    n = fetch_range(cfg, days=days)
    console.print(f"[green]fetched {n} new documents[/]")


@cli.command()
@click.option("--doc-id", default=None, help="特定の doc_id のみ処理")
@click.option("--limit", type=int, default=None)
def extract(doc_id: str | None, limit: int | None) -> None:
    """ダウンロード済み XBRL を解析して facts を保存."""
    from nenshu.extract.facts import extract_one_by_id, extract_pending

    cfg = get_config()
    if doc_id:
        n = extract_one_by_id(cfg, doc_id)
        console.print(f"[green]extracted {n} facts for {doc_id}[/]")
    else:
        n = extract_pending(cfg, limit=limit)
        console.print(f"[green]extracted {n} documents[/]")


@cli.command()
@click.option("--doc-id", default=None)
@click.option("--limit", type=int, default=None)
def generate(doc_id: str | None, limit: int | None) -> None:
    """OpenAI で記事を生成."""
    from nenshu.generate.article import generate_article_for_doc, generate_pending

    cfg = get_config()
    if doc_id:
        aid = generate_article_for_doc(cfg, doc_id)
        console.print(f"[green]generated article id={aid}[/]")
    else:
        n = generate_pending(cfg, limit=limit)
        console.print(f"[green]generated {n} articles[/]")


@cli.command()
@click.option("--article-id", type=int, default=None)
@click.option("--limit", type=int, default=None)
def publish(article_id: int | None, limit: int | None) -> None:
    """settings.publish_mode に従って WordPress に投稿."""
    from nenshu.publish.pipeline import publish_article, publish_pending

    cfg = get_config()
    if article_id is not None:
        result = publish_article(cfg, article_id)
        console.print(f"[green]{result}[/]")
    else:
        n = publish_pending(cfg, limit=limit)
        console.print(f"[green]published {n} articles[/]")


@cli.command(name="run-all")
@click.option("--days", type=int, default=None)
@click.option("--limit", type=int, default=None)
def run_all(days: int | None, limit: int | None) -> None:
    """fetch → extract → generate → publish を順に実行 (launchd 用)."""
    from nenshu.edinet.ingest import fetch_range
    from nenshu.extract.facts import extract_pending
    from nenshu.generate.article import generate_pending
    from nenshu.publish.pipeline import publish_pending

    cfg = get_config()
    f = fetch_range(cfg, days=days)
    e = extract_pending(cfg, limit=limit)
    g = generate_pending(cfg, limit=limit)
    p = publish_pending(cfg, limit=limit)
    console.print(f"[green]fetch={f} extract={e} generate={g} publish={p}[/]")


@cli.command()
def webui() -> None:
    """ローカルレビュー UI を起動."""
    from nenshu.webui.server import run

    run(get_config())


@cli.command(name="cost-report")
@click.option("--month", default=None, help="YYYY-MM (省略時は当月)")
def cost_report(month: str | None) -> None:
    """月別のトークン消費とコストを表示."""
    target = month or datetime.utcnow().strftime("%Y-%m")
    with session_scope() as s:
        rows = s.execute(
            select(
                func.count(Article.id),
                func.sum(Article.tokens_in),
                func.sum(Article.tokens_out),
                func.sum(Article.cost_usd),
            ).where(func.strftime("%Y-%m", Article.generated_at) == target)
        ).one()

    table = Table(title=f"Cost report {target}")
    table.add_column("articles")
    table.add_column("tokens_in")
    table.add_column("tokens_out")
    table.add_column("cost USD")
    table.add_row(*[str(r or 0) for r in rows])
    console.print(table)


if __name__ == "__main__":
    cli()
