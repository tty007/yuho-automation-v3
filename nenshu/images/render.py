"""アイキャッチおよびグラフ画像をプログラム生成 (Pillow + matplotlib).

実テンプレート (色味・フォント・レイアウト) は別途指示を反映する想定。
ここでは差し替え可能なベース実装のみ提供する。
"""

from __future__ import annotations

import logging
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from PIL import Image, ImageDraw, ImageFont

from nenshu.config import ImageConfig

logger = logging.getLogger(__name__)


def _load_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(font_path, size=size)
    except OSError:
        logger.warning("font not found: %s; falling back to default", font_path)
        return ImageFont.load_default()


def render_eyecatch(
    cfg: ImageConfig,
    out_path: Path,
    company_name: str,
    average_salary_yen: float | None,
) -> Path:
    """シンプルなアイキャッチを生成."""
    img = Image.new("RGB", (cfg.width, cfg.height), color=cfg.brand_color)
    draw = ImageDraw.Draw(img)

    title_font = _load_font(cfg.font_path, 64)
    salary_font = _load_font(cfg.font_path, 96)
    label_font = _load_font(cfg.font_path, 36)

    draw.text((60, 80), company_name, font=title_font, fill="#FFFFFF")
    draw.text((60, 200), "平均年収", font=label_font, fill=cfg.accent_color)

    if average_salary_yen is not None:
        man_yen = int(round(average_salary_yen / 10000))
        salary_text = f"{man_yen:,} 万円"
    else:
        salary_text = "—"
    draw.text((60, 260), salary_text, font=salary_font, fill="#FFFFFF")
    draw.text(
        (60, cfg.height - 80),
        "出典: 有価証券報告書 / 年収辞典",
        font=label_font,
        fill="#CCCCCC",
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def render_metric_chart(
    out_path: Path,
    title: str,
    labels: list[str],
    values: list[float],
    ylabel: str = "百万円",
) -> Path:
    """棒グラフを生成 (年収推移・売上推移など共通)."""
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    ax.bar(labels, values, color="#0F2A44")
    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path)
    plt.close(fig)
    return out_path
