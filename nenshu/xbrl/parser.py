"""EDINET XBRL を lxml で軽量パース.

EDINET の zip を展開すると XBRL/PublicDoc/ 配下に *.xbrl がある。
名前空間 jpcrp_cor / jppfs_cor の主要要素のみ拾う。arelle はオプション。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

logger = logging.getLogger(__name__)


# ローカル名で抽出する主要要素の対応表
# (key: facts.key として保存, local_name: XBRL のローカル名, kind: numeric|text)
NUMERIC_KEYS: dict[str, str] = {
    # 従業員情報
    "average_annual_salary": "AverageAnnualSalaryInformationAboutReportingCompanyInformationAboutEmployees",
    "number_of_employees": "NumberOfEmployees",
    "average_age_years": "AverageAgeYearsInformationAboutReportingCompanyInformationAboutEmployees",
    "average_length_of_service_years": "AverageLengthOfServiceYearsInformationAboutReportingCompanyInformationAboutEmployees",
    # 主要財務 (jppfs / IFRS / US-GAAP の差は最小限のフォールバックで吸収)
    "net_sales": "NetSales",
    "revenue": "Revenue",
    "operating_income": "OperatingIncome",
    "operating_profit_loss": "OperatingProfitLoss",
    "ordinary_income": "OrdinaryIncome",
    "profit_loss": "ProfitLoss",
    "profit_loss_attributable_to_owners_of_parent": "ProfitLossAttributableToOwnersOfParent",
    # 概要 / 会社名 (jpcrp = 一般事業会社, jpdei = 共通DEI)
    "company_name_cover_page": "CompanyNameCoverPage",
    "filer_name_jp_dei": "FilerNameInJapaneseDEI",
    "filer_name_en_dei": "FilerNameInEnglishDEI",
    "fund_name_cover_page": "FundNameCoverPage",
    "filing_date_cover_page": "FilingDateCoverPage",
    "fiscal_year_end_cover_page": "FiscalYearEndCoverPage",
}


# 会社名として使う候補 (優先順位順)
COMPANY_NAME_FACT_KEYS: tuple[str, ...] = (
    "company_name_cover_page",
    "filer_name_jp_dei",
    "fund_name_cover_page",
)

TEXT_BLOCK_KEYS: dict[str, str] = {
    "description_of_business": "DescriptionOfBusinessTextBlock",
    "company_history": "CompanyHistoryTextBlock",
    "business_risks": "BusinessRisksTextBlock",
    "management_analysis": "ManagementAnalysisOfFinancialPositionOperatingResultsAndCashFlowsTextBlock",
    "business_policy": "BusinessPolicyBusinessEnvironmentIssuesToAddressEtcTextBlock",
    "overview_of_business": "OverviewOfBusinessTextBlock",
    "major_shareholders": "MajorShareholdersTextBlock",
}


@dataclass
class ExtractedFact:
    key: str
    value_text: str | None = None
    value_num: float | None = None
    unit: str | None = None
    period: str | None = None
    context_ref: str | None = None


@dataclass
class ParsedDocument:
    facts: list[ExtractedFact] = field(default_factory=list)
    raw_path: Path | None = None


def find_xbrl_files(doc_dir: Path) -> list[Path]:
    """EDINET 展開ディレクトリから本文 XBRL ファイルを返す."""
    candidates: list[Path] = []
    public = doc_dir / "XBRL" / "PublicDoc"
    if public.exists():
        candidates.extend(sorted(public.glob("*.xbrl")))
    if not candidates:
        candidates.extend(sorted(doc_dir.rglob("*.xbrl")))
    return candidates


def parse_document(doc_dir: Path) -> ParsedDocument:
    """ディレクトリ内 XBRL を解析し ExtractedFact のリストを返す."""
    files = find_xbrl_files(doc_dir)
    parsed = ParsedDocument(raw_path=doc_dir)
    if not files:
        logger.warning("no .xbrl found under %s", doc_dir)
        return parsed

    seen_keys: set[str] = set()
    for f in files:
        try:
            tree = etree.parse(str(f))
        except etree.XMLSyntaxError:
            logger.exception("invalid XBRL: %s", f)
            continue

        # contextRef -> period (instant or duration end) のマップ
        contexts = _build_context_map(tree)

        # numeric facts (key, local-name)
        for key, local_name in NUMERIC_KEYS.items():
            for el in _iter_local(tree, local_name):
                if key in seen_keys and not _is_current_period(el, contexts):
                    continue
                fact = _to_numeric_fact(key, el, contexts)
                if fact is None:
                    continue
                parsed.facts.append(fact)
                seen_keys.add(key)
                break  # 最初の有効値（通常 CurrentYearInstant/Duration）のみ

        # text-block facts
        for key, local_name in TEXT_BLOCK_KEYS.items():
            for el in _iter_local(tree, local_name):
                text = _strip_html(el)
                if not text:
                    continue
                parsed.facts.append(
                    ExtractedFact(
                        key=key,
                        value_text=text,
                        period=contexts.get(el.get("contextRef") or ""),
                        context_ref=el.get("contextRef"),
                    )
                )
                seen_keys.add(key)
                break

    return parsed


# --- helpers ---------------------------------------------------------------


def _iter_local(tree: etree._ElementTree, local_name: str):
    """名前空間を無視してローカル名でマッチ."""
    return tree.xpath(f"//*[local-name()='{local_name}']")


def _build_context_map(tree: etree._ElementTree) -> dict[str, str]:
    out: dict[str, str] = {}
    for ctx in tree.xpath("//*[local-name()='context']"):
        cid = ctx.get("id") or ""
        period = ctx.find("{*}period")
        if period is None:
            continue
        instant = period.find("{*}instant")
        if instant is not None and instant.text:
            out[cid] = instant.text.strip()
            continue
        end = period.find("{*}endDate")
        if end is not None and end.text:
            out[cid] = end.text.strip()
    return out


def _to_numeric_fact(
    key: str, el: etree._Element, contexts: dict[str, str]
) -> ExtractedFact | None:
    text = (el.text or "").strip()
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        # 数値でなければテキストとして保存（社名などのカバーページ系）
        return ExtractedFact(
            key=key,
            value_text=text,
            period=contexts.get(el.get("contextRef") or ""),
            context_ref=el.get("contextRef"),
        )
    return ExtractedFact(
        key=key,
        value_num=num,
        unit=el.get("unitRef"),
        period=contexts.get(el.get("contextRef") or ""),
        context_ref=el.get("contextRef"),
    )


def _is_current_period(el: etree._Element, contexts: dict[str, str]) -> bool:
    cref = (el.get("contextRef") or "").lower()
    return "currentyear" in cref or "current_year" in cref


def _strip_html(el: etree._Element) -> str:
    """textBlock は HTML 文字列を含むので素のテキストへ変換."""
    raw = "".join(el.itertext()).strip()
    if raw:
        return raw
    inner = (el.text or "").strip()
    return inner
