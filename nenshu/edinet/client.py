"""EDINET API v2 client.

Docs: https://disclosure2.edinet-fsa.go.jp/weee0010.aspx (operator portal)
API spec: https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinet_API_v2_Specifications.pdf
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

BASE_URL = "https://api.edinet-fsa.go.jp/api/v2"


class EdinetClient:
    def __init__(self, api_key: str, timeout: int = 60, max_retries: int = 3) -> None:
        if not api_key:
            raise ValueError("EDINET_API_KEY is required (register at disclosure2.edinet-fsa.go.jp)")
        self._api_key = api_key
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "nenshu-jiten/0.1 (+https://nenshu-jiten.com)"},
        )
        self._max_retries = max_retries

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EdinetClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=20))
    def list_documents(self, on: date, doc_type: int = 2) -> dict[str, Any]:
        """書類一覧 API.

        type=1: メタデータのみ / type=2: 提出書類一覧及びメタデータ
        """
        url = f"{BASE_URL}/documents.json"
        params = {
            "date": on.isoformat(),
            "type": str(doc_type),
            "Subscription-Key": self._api_key,
        }
        r = self._client.get(url, params=params)
        r.raise_for_status()
        return r.json()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=20))
    def download_document(self, doc_id: str, dest: Path, doc_type: int = 1) -> Path:
        """書類取得 API.

        type=1: 提出本文書及び監査報告書 (XBRL を含む zip)
        type=2: PDF
        type=5: CSV
        """
        url = f"{BASE_URL}/documents/{doc_id}"
        params = {"type": str(doc_type), "Subscription-Key": self._api_key}
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._client.stream("GET", url, params=params) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        return dest
