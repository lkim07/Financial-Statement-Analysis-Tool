"""Rule-based document router: which documents should a question search?

Two steps (decision 026):
1. Document type: annual report (10-K) or proxy statement (DEF 14A)?
   - compensation / board / shareholder-meeting words -> proxy
   - financial-statement words -> 10-K
   - both -> both types (e.g. "How did CEO pay compare with net income?")
   - neither -> 10-K (most questions are about the business)
2. Year, within each chosen type (decision 021):
   - "FY2024 10-K" named explicitly -> that report
   - 10-K: a year Y -> the Y and Y+1 reports (the next 10-K repeats Y, possibly recast)
   - proxy: a year Y -> the proxy covering fiscal Y
   - no year -> the latest document of that type
   - a year with no matching document -> all documents of that type

Years are looked up per type: a 10-K and a proxy can both cover fiscal 2025,
and one dict keyed by year would silently keep only one of them.

Quarterly reports (10-Q, Phase 10-6) are added on top of the 10-K/proxy choice, never instead of it:
   - quarter words ("third quarter", "Q3", "nine months", "year to date", "latest", "10-Q") -> 10-Qs
   - a year Y that only 10-Qs cover (no FY Y 10-K yet, e.g. "in 2026" for Valero) -> 10-Qs
   - which 10-Qs: those of the named year(s), else the latest one. A fiscal year has up to three 10-Qs,
     so they are kept in a list per year, not a dict (the same trap as above).
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from registry import load_sources  # noqa: E402

TEN_K, PROXY, TEN_Q = "10-K", "DEF 14A", "10-Q"

EXPLICIT_DOC = re.compile(r"\b(?:fy\s?)?(20\d{2})\s+10-?k\b")
YEAR = re.compile(r"\b(?:fy|fiscal(?:\s+year)?)\s?(20\d{2})\b")

PROXY_WORDS = re.compile(
    r"\b(compensat\w*|salary|salaries|bonus\w*|pay ratio|say[- ]on[- ]pay|pay versus performance|"
    r"named executive\w*|neos?|ceo pay|executive pay|equity awards? to|perquisites?|"
    r"directors?|board|nominees?|independen\w*|committees?|annual meeting|shareholder proposals?|"
    r"stockholder proposals?|beneficial(?:ly)? own\w*|ratif\w*|audit fees|auditor fees|"
    r"proxy|def 14a)\b",
    re.IGNORECASE,
)
QUARTER_WORDS = re.compile(
    r"\b(quarters?|quarterly|q[1-4]|(?:three|six|nine)[- ]months?|year[- ]to[- ]date|ytd|interim|"
    r"10-?q|trailing|ttm|so far this year)\b",
    re.IGNORECASE,
)
# '최근'은 연간을 말하지 않을 때만 분기로 본다: "latest fiscal year"는 10-K다 (화면의 예시 질문)
LATEST_WORDS = re.compile(r"\b(latest|most recent|recent|current|now)\b", re.IGNORECASE)
ANNUAL_WORDS = re.compile(r"\b(fiscal|annual|year[- ]end|10-?k|fy\s?\d{4})\b", re.IGNORECASE)
BARE_YEAR = re.compile(r"\b(20\d{2})\b")
FINANCIAL_WORDS = re.compile(
    r"\b(revenue|net income|gross (?:margin|profit)|operating (?:income|margin)|eps|earnings per share|"
    r"cash flow|tax\w*|inventor\w*|segment|capital expenditures|repurchas\w*|dividends?|10-?k)\b",
    re.IGNORECASE,
)


def load_docs(company_id: str | None = None) -> list[dict]:
    """라우터가 고를 수 있는 문서: ready 문서만, company_id를 주면 그 회사 것만 (decision 033)."""
    return load_sources(company_id)


def doc_types(question: str) -> list[str]:
    """1단계: 어느 종류의 문서를 볼지."""
    proxy = bool(PROXY_WORDS.search(question))
    financial = bool(FINANCIAL_WORDS.search(question))
    if proxy and financial:
        return [TEN_K, PROXY]
    if proxy:
        return [PROXY]
    return [TEN_K]


def one_company(docs: list[dict]) -> None:
    """라우터와 브리지는 연도로 문서를 고른다. 두 회사의 FY2025 10-K가 섞이면 dict의 같은 칸을 덮어써서
    한 회사의 문서가 조용히 사라진다 (Phase 6의 프록시 함정과 같다). 그래서 회사가 섞이면 멈춘다 (decision 036).
    """
    companies = {d.get("company_id") for d in docs} - {None}
    if len(companies) > 1:
        raise ValueError(f"documents from several companies: {', '.join(sorted(companies))}. "
                         "Filter the registry to one company first (load_docs(company_id)).")


def route_within_type(q: str, docs: list[dict], doc_type: str) -> list[str]:
    """2단계: 한 종류 안에서 연도로 고른다."""
    by_year = {d["fiscal_year"]: d["doc_id"] for d in docs if d["doc_type"] == doc_type}
    if not by_year:
        return []
    years = [int(y) for y in YEAR.findall(q)]
    chosen = set()
    if doc_type == TEN_K:
        chosen |= {by_year[int(y)] for y in EXPLICIT_DOC.findall(q) if int(y) in by_year}
    for y in years:
        # 10-K는 다음 해 리포트도 그해를 비교 연도로 싣는다. 프록시는 그해 보상만 다룬다
        for report_year in ((y, y + 1) if doc_type == TEN_K else (y,)):
            if report_year in by_year:
                chosen.add(by_year[report_year])
    if chosen:
        return sorted(chosen)
    if years or (doc_type == TEN_K and EXPLICIT_DOC.findall(q)):
        return sorted(by_year.values())  # 연도를 말했는데 맞는 문서가 없으면 그 종류 전부
    return [by_year[max(by_year)]]  # 연도가 없으면 그 종류의 최신 문서


def quarterly_docs(q: str, docs: list[dict], asked: bool = False) -> list[str]:
    """분기보고서(10-Q) 고르기. asked: 분류기가 이미 10-Q가 필요하다고 정했다 (LLM 분류).

    10-K/프록시 고르기는 그대로 두고 그 위에 더한다: 기존 질문(평가 골든셋)의 경로가 바뀌지 않는다.
    """
    quarters = [d for d in docs if d["doc_type"] == TEN_Q]
    if not quarters:
        return []
    annual_years = {d["fiscal_year"] for d in docs if d["doc_type"] == TEN_K}
    years = {int(y) for y in BARE_YEAR.findall(q)}
    only_quarterly_year = bool(years - annual_years) and any(d["fiscal_year"] in years for d in quarters)
    latest = bool(LATEST_WORDS.search(q)) and not ANNUAL_WORDS.search(q)
    if not (asked or QUARTER_WORDS.search(q) or latest or only_quarterly_year):
        return []
    # 같은 회계연도에 10-Q가 세 개까지 있다: 연도별 dict가 아니라 목록으로 고른다
    named = [d for d in quarters if d["fiscal_year"] in years or int(d["period_end"][:4]) in years]
    if named:
        return sorted(d["doc_id"] for d in named)
    return [max(quarters, key=lambda d: d["period_end"])["doc_id"]]  # 연도가 없으면 가장 최근 분기


def route_docs(question: str, docs: list[dict], types: list[str] | None = None) -> list[str]:
    one_company(docs)
    quarterly = quarterly_docs(question.lower(), docs, asked=bool(types and TEN_Q in types))
    annual_types = [t for t in types if t != TEN_Q] if types else None
    if types == [TEN_Q]:
        # 분류기가 10-Q만 필요하다고 했다. 그런데 올린 10-Q가 없으면 기본값(10-K)으로: 빈 목록이면 아무것도 못 찾는다
        annual_types = [] if quarterly else [TEN_K]
    chosen = _route_docs(question, docs, annual_types) if annual_types != [] else []
    return sorted(set(chosen) | set(quarterly))


def _route_docs(question: str, docs: list[dict], types: list[str] | None = None) -> list[str]:
    """types: 문서 종류를 밖에서 정했으면 (LLM 분류기, decision 026) 그것을 쓴다. 없으면 규칙."""
    q = question.lower()
    chosen = []
    for t in types or doc_types(question):
        chosen += route_within_type(q, docs, t)
    return sorted(set(chosen))