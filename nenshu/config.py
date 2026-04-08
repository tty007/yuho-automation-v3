"""設定ロード: .env と settings.yml を統合し、Pydantic 設定オブジェクトに変換."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Paths(BaseModel):
    data_dir: Path = Path("data")
    raw_dir: Path = Path("data/raw")
    images_dir: Path = Path("data/images")
    log_dir: Path = Path("data/logs")
    db_path: Path = Path("data/nenshu.db")

    def resolve(self, root: Path) -> "Paths":
        return Paths(
            data_dir=root / self.data_dir,
            raw_dir=root / self.raw_dir,
            images_dir=root / self.images_dir,
            log_dir=root / self.log_dir,
            db_path=root / self.db_path,
        )

    def ensure(self) -> None:
        for p in (self.data_dir, self.raw_dir, self.images_dir, self.log_dir):
            p.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)


class TargetConfig(BaseModel):
    doc_type_codes: list[str] = Field(default_factory=lambda: ["120"])
    # 様式コードでさらに絞り込む。空配列なら絞らない。
    # 030000 = 一般事業会社の有価証券報告書
    # 070000 = 投資信託の特定有価証券報告書
    form_codes: list[str] = Field(default_factory=lambda: ["030000"])
    # True なら証券コード (secCode) が付いている = 上場企業のみに限定する。
    # False なら非上場の有報提出会社 (会員権発行ゴルフ場・大会社等) も含まれる。
    listed_only: bool = True
    include_all_listed: bool = True
    exclude_edinet_codes: list[str] = Field(default_factory=list)


class FetchConfig(BaseModel):
    default_days: int = 1
    request_timeout_sec: int = 60
    max_retries: int = 3


class GenerateConfig(BaseModel):
    max_input_tokens: int = 60000
    max_output_tokens: int = 8000
    sections: list[str] = Field(
        default_factory=lambda: [
            "average_salary",
            "business",
            "suited_person",
            "performance",
            "future",
            "history",
            "basics",
        ]
    )


class ImageConfig(BaseModel):
    width: int = 1200
    height: int = 630
    brand_color: str = "#0F2A44"
    accent_color: str = "#F2A900"
    font_path: str = "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc"


class WordpressConfig(BaseModel):
    default_status: str = "draft"
    default_category_slug: str = "company-analysis"
    acf_field_map: dict[str, str] = Field(default_factory=dict)


class WebUIConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787


class SettingsFile(BaseModel):
    publish_mode: str = "wp_draft"
    model: str = "gpt-4o-mini"
    paths: Paths = Field(default_factory=Paths)
    target: TargetConfig = Field(default_factory=TargetConfig)
    fetch: FetchConfig = Field(default_factory=FetchConfig)
    generate: GenerateConfig = Field(default_factory=GenerateConfig)
    images: ImageConfig = Field(default_factory=ImageConfig)
    wordpress: WordpressConfig = Field(default_factory=WordpressConfig)
    webui: WebUIConfig = Field(default_factory=WebUIConfig)


class Secrets(BaseSettings):
    openai_api_key: str = ""
    edinet_api_key: str = ""
    wp_url: str = ""
    wp_user: str = ""
    wp_app_password: str = ""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


class Config(BaseModel):
    root: Path
    settings: SettingsFile
    secrets: Secrets

    @property
    def paths(self) -> Paths:
        return self.settings.paths


def _load_settings_file(root: Path) -> SettingsFile:
    settings_path = root / "settings.yml"
    if not settings_path.exists():
        return SettingsFile()
    with settings_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    sf = SettingsFile.model_validate(raw)
    sf.paths = sf.paths.resolve(root)
    return sf


@lru_cache
def get_config(root: Path | None = None) -> Config:
    root = (root or PROJECT_ROOT).resolve()
    load_dotenv(root / ".env", override=True)
    settings = _load_settings_file(root)
    settings.paths.ensure()
    return Config(root=root, settings=settings, secrets=Secrets())


def reload_config() -> Config:
    """`.env` / `settings.yml` を再読込."""
    get_config.cache_clear()
    return get_config()


def save_settings(updates: dict, root: Path | None = None) -> None:
    """settings.yml を部分更新して書き戻す (トップレベルのキーのみ)."""
    root = (root or PROJECT_ROOT).resolve()
    path = root / "settings.yml"
    raw: dict = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    raw.update(updates)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False)


def save_env(updates: dict[str, str], root: Path | None = None) -> None:
    """`.env` を upsert. 値が空文字なら既存値を温存."""
    root = (root or PROJECT_ROOT).resolve()
    path = root / ".env"
    existing: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            existing[k.strip()] = v
    for k, v in updates.items():
        if v:  # 空欄は既存温存
            existing[k] = v
    body = "\n".join(f"{k}={v}" for k, v in existing.items()) + "\n"
    path.write_text(body, encoding="utf-8")
