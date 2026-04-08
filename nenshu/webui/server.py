"""ローカル GUI (FastAPI + Jinja2).

CLI に頼らず fetch/extract/generate/publish/設定編集 まで全てブラウザから操作できる。
重い処理はバックグラウンドスレッドで実行し、進捗は runs テーブルで確認する。

起動: `nenshu webui` → http://127.0.0.1:8787
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select

from nenshu.config import Config, get_config, reload_config, save_env, save_settings
from nenshu.db import Article, Company, Document, Fact, Run, init_db, session_scope
from nenshu.progress import PROGRESS, StopRequested
from nenshu.publish.pipeline import _md_to_html, approve_and_publish

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


# ----- バックグラウンド実行ヘルパ -----------------------------------------

_action_lock = threading.Lock()


def _progress_cb(current: int, total: int, label: str = "") -> None:
    PROGRESS.update(current, total, label)
    PROGRESS.check_stop()  # ユーザー停止要求があれば StopRequested を raise


def _spawn(name: str, func) -> bool:
    """重い処理をスレッドで起動。多重起動はブロック.

    func は引数 0 個 (lambda でクロージャに包む)。内部で PROGRESS を更新する想定。
    """
    if not _action_lock.acquire(blocking=False):
        return False

    def target() -> None:
        PROGRESS.start(name)
        err: str | None = None
        was_stopped = False
        try:
            func()
        except StopRequested:
            logger.info("action stopped by user: %s", name)
            was_stopped = True
        except Exception as e:  # noqa: BLE001
            logger.exception("background action failed: %s", name)
            err = str(e)
        finally:
            PROGRESS.finish(error=err, stopped=was_stopped)
            _action_lock.release()

    threading.Thread(target=target, daemon=True).start()
    return True


# ----- アプリ生成 ---------------------------------------------------------


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or get_config()
    init_db(cfg.paths.db_path)
    app = FastAPI(title="Nenshu Jiten Console")

    def _cfg() -> Config:
        return get_config()

    # ===== ダッシュボード =====
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        with session_scope() as s:
            stats = {
                "companies": s.execute(
                    select(func.count()).select_from(
                        select(Document.edinet_code).distinct().subquery()
                    )
                ).scalar()
                or 0,
                "documents": s.execute(select(func.count(Document.doc_id))).scalar() or 0,
                "downloaded": s.execute(
                    select(func.count(Document.doc_id)).where(Document.status == "downloaded")
                ).scalar()
                or 0,
                "extracted": s.execute(
                    select(func.count(Document.doc_id)).where(Document.status == "extracted")
                ).scalar()
                or 0,
                "articles_total": s.execute(select(func.count(Article.id))).scalar() or 0,
                "articles_generated": s.execute(
                    select(func.count(Article.id)).where(Article.status == "generated")
                ).scalar()
                or 0,
                "articles_published": s.execute(
                    select(func.count(Article.id)).where(Article.status == "published")
                ).scalar()
                or 0,
                "cost_total": s.execute(select(func.sum(Article.cost_usd))).scalar() or 0.0,
            }
            recent_runs = list(
                s.execute(select(Run).order_by(desc(Run.id)).limit(8)).scalars()
            )
            run_list = [
                {
                    "id": r.id,
                    "type": r.type,
                    "started_at": r.started_at,
                    "finished_at": r.finished_at,
                    "ok": r.ok,
                    "items": r.items_processed,
                    "error": r.error,
                }
                for r in recent_runs
            ]
        active = PROGRESS.snapshot()["action"] if PROGRESS.running else None
        c = _cfg()
        keys_set = bool(c.secrets.openai_api_key) and bool(c.secrets.edinet_api_key)
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {
                "stats": stats,
                "runs": run_list,
                "active": active,
                "publish_mode": c.settings.publish_mode,
                "model": c.settings.model,
                "keys_set": keys_set,
                "wp_url": c.secrets.wp_url,
            },
        )

    # ===== アクション =====
    @app.post("/actions/fetch")
    def action_fetch(days: int = Form(...)):
        from nenshu.edinet.ingest import fetch_range

        c = _cfg()
        ok = _spawn("fetch", lambda: fetch_range(c, days=days, progress=_progress_cb))
        return _redirect_with_msg("/", "fetch を開始しました" if ok else "別の処理が実行中です")

    @app.post("/actions/extract")
    def action_extract(limit: int | None = Form(None)):
        from nenshu.extract.facts import extract_pending

        c = _cfg()
        ok = _spawn(
            "extract", lambda: extract_pending(c, limit=limit, progress=_progress_cb)
        )
        return _redirect_with_msg("/", "extract を開始しました" if ok else "別の処理が実行中です")

    @app.post("/actions/generate")
    def action_generate(limit: int | None = Form(None)):
        from nenshu.generate.article import generate_pending

        c = _cfg()
        if not c.secrets.openai_api_key:
            return _redirect_with_msg("/settings", "OPENAI_API_KEY が未設定です", level="error")
        ok = _spawn(
            "generate", lambda: generate_pending(c, limit=limit, progress=_progress_cb)
        )
        return _redirect_with_msg("/", "generate を開始しました" if ok else "別の処理が実行中です")

    @app.post("/actions/generate-doc/{doc_id}")
    def action_generate_doc(doc_id: str):
        from nenshu.generate.article import generate_article_for_doc

        c = _cfg()
        if not c.secrets.openai_api_key:
            return _redirect_with_msg("/settings", "OPENAI_API_KEY が未設定です", level="error")

        def runner() -> None:
            _progress_cb(0, 1, f"生成中 {doc_id}")
            generate_article_for_doc(c, doc_id)
            _progress_cb(1, 1, "完了")

        ok = _spawn(f"generate:{doc_id}", runner)
        return _redirect_with_msg(
            "/documents", "記事生成を開始しました" if ok else "別の処理が実行中です"
        )

    @app.post("/actions/publish")
    def action_publish(limit: int | None = Form(None)):
        from nenshu.publish.pipeline import publish_pending

        c = _cfg()
        ok = _spawn(
            "publish", lambda: publish_pending(c, limit=limit, progress=_progress_cb)
        )
        return _redirect_with_msg("/", "publish を開始しました" if ok else "別の処理が実行中です")

    @app.post("/actions/run-all")
    def action_run_all(days: int = Form(2), limit: int | None = Form(None)):
        from nenshu.edinet.ingest import fetch_range
        from nenshu.extract.facts import extract_pending
        from nenshu.generate.article import generate_pending
        from nenshu.publish.pipeline import publish_pending

        c = _cfg()

        def phase_cb(phase: str):
            def cb(cur: int, total: int, label: str = "") -> None:
                PROGRESS.update(cur, total, f"[{phase}] {label}")

            return cb

        def pipeline() -> None:
            fetch_range(c, days=days, progress=phase_cb("fetch"))
            extract_pending(c, limit=limit, progress=phase_cb("extract"))
            generate_pending(c, limit=limit, progress=phase_cb("generate"))
            publish_pending(c, limit=limit, progress=phase_cb("publish"))

        ok = _spawn("run-all", pipeline)
        return _redirect_with_msg("/", "run-all を開始しました" if ok else "別の処理が実行中です")

    # ===== JSON 状態取得 (フロントのポーリング用) =====
    @app.get("/api/state")
    def api_state():
        return JSONResponse(PROGRESS.snapshot())

    @app.post("/actions/stop")
    def action_stop():
        PROGRESS.request_stop()
        return JSONResponse({"ok": True, "message": "stop requested"})

    # ===== クリーンアップ =====
    @app.post("/actions/purge-non-matching")
    def action_purge_non_matching():
        from nenshu.maintenance import purge_non_matching

        c = _cfg()
        result = purge_non_matching(c)
        msg = (
            f"クリーンアップ完了: 削除 {result['deleted_docs']} 件, "
            f"保持 {result['kept_docs']} 件, 解放 {result['freed_bytes'] // 1024} KB, "
            f"孤立企業削除 {result['orphan_companies']} 社"
        )
        return _redirect_with_msg("/", msg)

    # ===== 書類一覧 =====
    @app.get("/documents", response_class=HTMLResponse)
    def documents(request: Request, status: str | None = None, q: str | None = None):
        from nenshu.xbrl.parser import COMPANY_NAME_FACT_KEYS

        with session_scope() as s:
            stmt = (
                select(Document, Company.name, Company.securities_code)
                .outerjoin(Company, Company.edinet_code == Document.edinet_code)
                .order_by(desc(Document.submitted_at))
                .limit(500)
            )
            if status:
                stmt = stmt.where(Document.status == status)
            if q:
                like = f"%{q}%"
                stmt = stmt.where(Company.name.like(like))
            rows = list(s.execute(stmt).all())

            doc_ids = [d.doc_id for d, _, _ in rows]
            article_status = {
                row[0]: row[1]
                for row in s.execute(select(Article.doc_id, Article.status)).all()
            }

            # 各書類のカバーページ会社名を facts から取得 (優先順位順)
            cover_name_by_doc: dict[str, str] = {}
            if doc_ids:
                fact_rows = s.execute(
                    select(Fact.doc_id, Fact.key, Fact.value_text).where(
                        Fact.doc_id.in_(doc_ids),
                        Fact.key.in_(COMPANY_NAME_FACT_KEYS),
                        Fact.value_text.isnot(None),
                    )
                ).all()
                # doc_id ごとに優先順位の高いキーを採用
                priority = {k: i for i, k in enumerate(COMPANY_NAME_FACT_KEYS)}
                best: dict[str, tuple[int, str]] = {}
                for did, key, val in fact_rows:
                    if not val:
                        continue
                    p = priority.get(key, 99)
                    cur = best.get(did)
                    if cur is None or p < cur[0]:
                        best[did] = (p, val.strip())
                cover_name_by_doc = {k: v[1] for k, v in best.items()}

            data = []
            for d, name, sec_code in rows:
                cover = cover_name_by_doc.get(d.doc_id)
                display_name = cover or name or "(未登録)"
                data.append(
                    {
                        "doc_id": d.doc_id,
                        "edinet_code": d.edinet_code,
                        "company_name": display_name,
                        "name_from_cover": bool(cover),
                        "filer_name": name,  # EDINET の filerName (参考表示用)
                        "securities_code": sec_code,
                        "description": d.doc_description,
                        "period_end": d.period_end,
                        "submitted_at": d.submitted_at,
                        "status": d.status,
                        "xbrl_path": d.xbrl_path,
                        "article_status": article_status.get(d.doc_id),
                    }
                )
        return templates.TemplateResponse(
            request,
            "documents.html",
            {"docs": data, "filter": status or "", "q": q or ""},
        )

    # ===== 記事一覧 =====
    @app.get("/articles", response_class=HTMLResponse)
    def articles(request: Request, status: str | None = None):
        with session_scope() as s:
            stmt = select(Article).order_by(desc(Article.generated_at)).limit(300)
            if status:
                stmt = select(Article).where(Article.status == status).order_by(
                    desc(Article.generated_at)
                ).limit(300)
            rows = list(s.execute(stmt).scalars())
            data = [
                {
                    "id": a.id,
                    "title": a.title,
                    "status": a.status,
                    "generated_at": a.generated_at,
                    "wp_post_id": a.wp_post_id,
                    "doc_id": a.doc_id,
                    "cost_usd": a.cost_usd,
                }
                for a in rows
            ]
        return templates.TemplateResponse(
            request, "articles.html", {"rows": data, "filter": status or ""}
        )

    @app.get("/articles/{article_id}", response_class=HTMLResponse)
    def show(request: Request, article_id: int):
        with session_scope() as s:
            article = s.get(Article, article_id)
            if article is None:
                raise HTTPException(404)
            doc = s.get(Document, article.doc_id)
            facts = list(
                s.execute(select(Fact).where(Fact.doc_id == article.doc_id)).scalars()
            )
            html = _md_to_html(article.body_md or "")
            data = {
                "id": article.id,
                "title": article.title,
                "slug": article.slug,
                "status": article.status,
                "wp_post_id": article.wp_post_id,
                "model": article.model,
                "tokens_in": article.tokens_in,
                "tokens_out": article.tokens_out,
                "cost_usd": article.cost_usd,
                "body_md": article.body_md,
                "html": html,
                "eyecatch_path": article.eyecatch_path,
                "doc_id": article.doc_id,
                "edinet_code": doc.edinet_code if doc else None,
                "facts": [
                    {
                        "key": f.key,
                        "value": f.value_num
                        if f.value_num is not None
                        else ((f.value_text or "")[:200]),
                        "unit": f.unit,
                        "period": f.period,
                    }
                    for f in facts
                ],
            }
        return templates.TemplateResponse(request, "show.html", {"a": data})

    @app.post("/articles/{article_id}/edit")
    def edit_body(article_id: int, body_md: str = Form(...)):
        with session_scope() as s:
            article = s.get(Article, article_id)
            if article is None:
                raise HTTPException(404)
            article.body_md = body_md
        return RedirectResponse(f"/articles/{article_id}", status_code=303)

    @app.post("/articles/{article_id}/approve")
    def approve(article_id: int):
        approve_and_publish(_cfg(), article_id)
        return RedirectResponse(f"/articles/{article_id}", status_code=303)

    @app.post("/articles/{article_id}/regenerate")
    def regenerate(article_id: int):
        from nenshu.generate.article import generate_article_for_doc

        with session_scope() as s:
            article = s.get(Article, article_id)
            if article is None:
                raise HTTPException(404)
            doc_id = article.doc_id
            s.delete(article)
        c = _cfg()
        if not c.secrets.openai_api_key:
            return _redirect_with_msg("/settings", "OPENAI_API_KEY が未設定です", level="error")
        _spawn(f"regen:{doc_id}", lambda: generate_article_for_doc(c, doc_id))
        return _redirect_with_msg("/articles", "再生成を開始しました")

    @app.post("/articles/{article_id}/reject")
    def reject(article_id: int):
        with session_scope() as s:
            article = s.get(Article, article_id)
            if article is None:
                raise HTTPException(404)
            article.status = "rejected"
        return RedirectResponse("/articles", status_code=303)

    @app.get("/eyecatch/{article_id}")
    def eyecatch(article_id: int):
        with session_scope() as s:
            article = s.get(Article, article_id)
            if article is None or not article.eyecatch_path:
                raise HTTPException(404)
            path = Path(article.eyecatch_path)
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path)

    # ===== 実行履歴 =====
    @app.get("/runs", response_class=HTMLResponse)
    def runs_view(request: Request):
        with session_scope() as s:
            rows = list(
                s.execute(select(Run).order_by(desc(Run.id)).limit(100)).scalars()
            )
            data = [
                {
                    "id": r.id,
                    "type": r.type,
                    "started_at": r.started_at,
                    "finished_at": r.finished_at,
                    "ok": r.ok,
                    "items": r.items_processed,
                    "error": r.error,
                }
                for r in rows
            ]
        return templates.TemplateResponse(request, "runs.html", {"rows": data})

    # ===== 設定 =====
    @app.get("/settings", response_class=HTMLResponse)
    def settings_view(request: Request):
        c = _cfg()
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "publish_mode": c.settings.publish_mode,
                "model": c.settings.model,
                "wp_url": c.secrets.wp_url,
                "wp_user": c.secrets.wp_user,
                "openai_set": bool(c.secrets.openai_api_key),
                "edinet_set": bool(c.secrets.edinet_api_key),
                "wp_pwd_set": bool(c.secrets.wp_app_password),
            },
        )

    @app.post("/settings/save")
    def settings_save(
        publish_mode: str = Form(...),
        model: str = Form(...),
        openai_api_key: str = Form(""),
        edinet_api_key: str = Form(""),
        wp_url: str = Form(""),
        wp_user: str = Form(""),
        wp_app_password: str = Form(""),
    ):
        save_settings({"publish_mode": publish_mode, "model": model})
        save_env(
            {
                "OPENAI_API_KEY": openai_api_key,
                "EDINET_API_KEY": edinet_api_key,
                "WP_URL": wp_url,
                "WP_USER": wp_user,
                "WP_APP_PASSWORD": wp_app_password,
            }
        )
        reload_config()
        return _redirect_with_msg("/settings", "設定を保存しました")

    return app


def _redirect_with_msg(path: str, msg: str, level: str = "info") -> RedirectResponse:
    from urllib.parse import urlencode

    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}{urlencode({'msg': msg, 'level': level})}", status_code=303)


def run(cfg: Config | None = None) -> None:
    import uvicorn

    cfg = cfg or get_config()
    app = create_app(cfg)
    uvicorn.run(app, host=cfg.settings.webui.host, port=cfg.settings.webui.port)
