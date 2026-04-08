"""WordPress REST API client (Application Passwords 認証)."""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class WordPressClient:
    def __init__(self, base_url: str, user: str, app_password: str, timeout: int = 60) -> None:
        if not (base_url and user and app_password):
            raise ValueError("WP_URL / WP_USER / WP_APP_PASSWORD must be set")
        self._base = base_url.rstrip("/")
        self._client = httpx.Client(
            timeout=timeout,
            auth=(user, app_password),
            headers={"User-Agent": "nenshu-jiten/0.1"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "WordPressClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ---- categories / tags ------------------------------------------------

    def get_category_id_by_slug(self, slug: str) -> int | None:
        r = self._client.get(f"{self._base}/wp-json/wp/v2/categories", params={"slug": slug})
        r.raise_for_status()
        data = r.json()
        return data[0]["id"] if data else None

    # ---- media ------------------------------------------------------------

    def upload_media(self, path: Path, alt_text: str | None = None) -> dict[str, Any]:
        mime, _ = mimetypes.guess_type(path.name)
        mime = mime or "application/octet-stream"
        with path.open("rb") as f:
            r = self._client.post(
                f"{self._base}/wp-json/wp/v2/media",
                content=f.read(),
                headers={
                    "Content-Type": mime,
                    "Content-Disposition": f'attachment; filename="{path.name}"',
                },
            )
        r.raise_for_status()
        media = r.json()
        if alt_text:
            self._client.post(
                f"{self._base}/wp-json/wp/v2/media/{media['id']}",
                json={"alt_text": alt_text},
            )
        return media

    # ---- posts ------------------------------------------------------------

    def create_post(
        self,
        title: str,
        content_html: str,
        slug: str | None = None,
        status: str = "draft",
        category_ids: list[int] | None = None,
        featured_media_id: int | None = None,
        acf_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": title,
            "content": content_html,
            "status": status,
        }
        if slug:
            payload["slug"] = slug
        if category_ids:
            payload["categories"] = category_ids
        if featured_media_id:
            payload["featured_media"] = featured_media_id
        if acf_fields:
            payload["acf"] = acf_fields  # ACF to REST API プラグインを想定

        r = self._client.post(f"{self._base}/wp-json/wp/v2/posts", json=payload)
        r.raise_for_status()
        return r.json()

    def update_post_status(self, post_id: int, status: str) -> dict[str, Any]:
        r = self._client.post(
            f"{self._base}/wp-json/wp/v2/posts/{post_id}",
            json={"status": status},
        )
        r.raise_for_status()
        return r.json()
