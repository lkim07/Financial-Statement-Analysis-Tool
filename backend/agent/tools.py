"""비교 에이전트의 도구들 (Phase 10-2, decision 044).

도구 = (이름, 설명, 입력 스키마, 함수). 에이전트 루프(10-3)는 LLM이 고른 도구를 call_tool()로 부른다.

규칙:
- 숫자는 도구가 계산한다 (decision 042). LLM에게 원본 facts를 통째로 주지 않는다: 주면 다시 계산하려 한다.
- 입력은 열거형으로 좁힌다. 회사 id는 지금 등록된 회사만, 지표는 metrics.DEFINITIONS의 13개만.
- 오류도 결과다: 예외 대신 {"error": ..., 고칠 단서}를 돌려준다. LLM이 읽고 고쳐서 다시 부를 수 있다.
- 모든 숫자에 출처(doc_id, 쪽, chunk_id)가 붙는다. 답변의 하이라이트가 여기서 온다.

여기 함수는 순수하다: 데이터는 Context로 받는다 (테스트는 가짜 Context, 서버는 진짜 DB와 검색).
"""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "numbers"))
from bridge import eps_bridge, net_income_bridge  # noqa: E402
from metrics import DEFINITIONS, as_dict, company_metrics, compare_periods  # noqa: E402
from ttm import build_ttm, ttm_metrics  # noqa: E402

BASES = ["auto", "ttm", "fiscal_year"]

MAX_COMPANIES = 5
SEARCH_TEXT_CHARS = 1200  # 검색 결과 청크 하나의 최대 길이: 길면 LLM 입력(토큰)이 금방 찬다


@dataclass
class Context:
    """도구가 읽는 데이터. 회사 경계(decision 033/036)도 여기서 지킨다: documents에 없는 회사는 없다."""

    documents: list[dict]  # ready 문서들: doc_id, company_id, company, doc_type, fiscal_year, period_end
    load_facts: Callable[[str], list[dict]]  # doc_id -> 그 문서의 숫자들
    search: Callable[[str, str, int], list[dict]] | None = None  # (company_id, query, k) -> 청크들

    def company_ids(self) -> list[str]:
        return sorted({d["company_id"] for d in self.documents})


class ToolError(Exception):
    """LLM에게 돌려줄 오류. 메시지와 함께 고칠 단서(known 등)를 담는다."""

    def __init__(self, message: str, **hints):
        super().__init__(message)
        self.payload = {"error": message, **hints}


# --- 공통 -------------------------------------------------------------------------------------

def check_company(ctx: Context, company_id: str) -> None:
    if company_id not in ctx.company_ids():
        raise ToolError(f"unknown company '{company_id}'", known_companies=ctx.company_ids())


def annual_report(ctx: Context, company_id: str, fiscal_year: int | None) -> dict:
    """그 회사의 10-K. 연도를 안 주면 가장 최근 것. 숫자가 없는 10-K(추출 실패)는 건너뛴다."""
    check_company(ctx, company_id)
    reports = sorted((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-K"),
                     key=lambda d: d["fiscal_year"] or 0, reverse=True)
    if fiscal_year is not None:
        reports = [d for d in reports if d["fiscal_year"] == fiscal_year]
    for doc in reports:
        if ctx.load_facts(doc["doc_id"]):
            return doc
    available = sorted({d["fiscal_year"] for d in ctx.documents
                        if d["company_id"] == company_id and d["doc_type"] == "10-K"})
    raise ToolError(f"no annual report with numbers for {company_id}"
                    + (f" FY{fiscal_year}" if fiscal_year else ""), available_fiscal_years=available)


def check_metrics(metrics: list[str]) -> list[str]:
    unknown = [m for m in metrics if m not in DEFINITIONS]
    if unknown or not metrics:
        raise ToolError(f"unknown metrics: {unknown}" if unknown else "no metrics requested",
                        known_metrics=list(DEFINITIONS))
    return list(dict.fromkeys(metrics))  # 순서는 지키고 중복은 뺀다


def document_ref(doc_id: str) -> str:
    """문서 자체를 가리키는 인용 id. 결산일, 회계연도처럼 표지에서 읽은 정보의 출처 (청크가 아니다)."""
    return f"{doc_id}:document"


def metric_view(m, statement_chunks: list[str] | None = None) -> dict:
    """LLM에게 보여 줄 지표 하나. 값이 없으면 null과 이유 (빼지 않는다: 빼면 LLM이 기억으로 채운다)."""
    d = as_dict(m)
    out = {"name": d["name"], "value": d["value"], "unit": d["unit"]}
    if d["reason"]:
        out["reason"] = d["reason"]
    if d["note"]:
        out["note"] = d["note"]
    # TTM 숫자는 계산 재료 세 개(10-K 1년치, 10-Q 올해 누적, 10-Q 작년 누적)로 펼친다: 출처가 PDF까지 간다
    inputs = [src for f in d["inputs"] for src in (f.get("sources") or [f])]
    out["sources"] = [{"item": f["item"], "fiscal_year": f["period"], "months": f.get("months") or 12,
                       "value": f["value"], "unit": f["unit"], "page": f["page"], "chunk_id": f["chunk_id"]}
                      for f in inputs]
    if d["reason"] == "not_reported" and statement_chunks:
        # '보고하지 않았다'의 근거: 그 줄이 없는 손익계산서. 인용할 수 있고, 화면은 그 표를 보여 준다
        out["checked"] = [{"chunk_id": c, "what": "income statement, no such line"} for c in statement_chunks]
    return out


def ttm_for(ctx: Context, company_id: str) -> dict:
    """그 회사의 TTM: 숫자가 있는 가장 최근 10-Q + 그 전 회계연도의 10-K. {'ttm': ..., 'why': 못 쓰는 이유}."""
    check_company(ctx, company_id)
    quarters = sorted((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-Q"
                       and ctx.load_facts(d["doc_id"])), key=lambda d: d["period_end"] or "", reverse=True)
    if not quarters:
        return {"ttm": None, "why": "no 10-Q with numbers"}
    q = quarters[0]
    annual = next((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-K"
                   and d["fiscal_year"] == q["fiscal_year"] - 1 and ctx.load_facts(d["doc_id"])), None)
    if annual is None:
        return {"ttm": None, "why": f"needs the FY{q['fiscal_year'] - 1} 10-K to go with {q['doc_id']}"}
    t = build_ttm(ctx.load_facts(annual["doc_id"]), annual, ctx.load_facts(q["doc_id"]), q)
    if t["problems"]:
        return {"ttm": None, "why": "; ".join(t["problems"])}
    return {"ttm": {**t, "annual": annual, "quarter": q}, "why": None}


def company_block(ctx: Context, company_id: str, metrics: list[str], fiscal_year: int | None,
                  basis: str = "fiscal_year"):
    """basis: 'ttm'(최근 12개월) 또는 'fiscal_year'(10-K 한 해). 고르는 규칙은 resolve_basis."""
    if basis == "ttm":
        found = ttm_for(ctx, company_id)
        if not found["ttm"]:
            raise ToolError(f"no TTM for {company_id}: {found['why']}", try_basis="fiscal_year")
        t = found["ttm"]
        computed = ttm_metrics(t)
        statement_chunks = sorted({f["chunk_id"] for f in t["facts"] if f["statement"] == "income_statement"})
        q, annual = t["quarter"], t["annual"]
        return {"company_id": company_id, "company": q.get("company"), "basis": "ttm",
                "period": f"TTM to {q['period_end']} (FY{annual['fiscal_year']} 10-K + {t['months']} months "
                          f"FY{q['fiscal_year']} - {t['months']} months FY{annual['fiscal_year']})",
                "doc_id": q["doc_id"], "fiscal_year": q["fiscal_year"], "period_end": q["period_end"],
                "period_source": document_ref(q["doc_id"]),
                "metrics": [metric_view(computed[m], statement_chunks) for m in metrics if m in computed]}, computed
    doc = annual_report(ctx, company_id, fiscal_year)
    facts = ctx.load_facts(doc["doc_id"])
    computed = company_metrics(facts, doc, fiscal_year)
    statement_chunks = sorted({f["chunk_id"] for f in facts if f["statement"] == "income_statement"})
    year = next(iter(computed.values())).fiscal_year if computed else doc["fiscal_year"]
    block = {"company_id": company_id, "company": doc.get("company"), "basis": "fiscal_year",
             "period": f"FY{year}" + (f" (ends {doc['period_end']})" if doc.get("period_end") else ""),
             "doc_id": doc["doc_id"], "fiscal_year": year,
             "period_end": doc.get("period_end"), "period_source": document_ref(doc["doc_id"]),
             "metrics": [metric_view(computed[m], statement_chunks) for m in metrics if m in computed]}
    return block, computed


def resolve_basis(ctx: Context, company_ids: list[str], basis: str | None,
                  fiscal_year: int | None = None) -> tuple[str, str | None]:
    """(쓸 기준, 설명). 비교는 모든 회사가 같은 기준이어야 한다 (TTM과 회계연도를 섞지 않는다).

    auto: 모든 회사에 TTM이 있으면 TTM, 하나라도 없으면 모두 회계연도 (decision 048, 10-1에서 정한 원칙).
    연도를 지정했으면 회계연도.
    """
    basis = basis or "auto"
    if basis not in BASES:
        raise ToolError(f"unknown basis '{basis}'", known_bases=BASES)
    if fiscal_year is not None or basis == "fiscal_year":
        return "fiscal_year", None
    if basis == "ttm":
        return "ttm", None
    missing = {c: ttm_for(ctx, c)["why"] for c in company_ids}
    missing = {c: why for c, why in missing.items() if why}
    if not missing:
        return "ttm", "Compared on trailing twelve months (latest 10-Q)."
    # '모든 회사에 없다'로 읽히지 않게, 있는 회사와 없는 회사를 나눠 적는다 (실제로 모델이 그렇게 옮겨 적었다)
    have = [c for c in company_ids if c not in missing]
    lacking = "; ".join(f"{c} ({why})" for c, why in missing.items())
    head = f"TTM is available for {', '.join(have)} but not for {lacking}" if have else f"TTM is not available for {lacking}"
    return "fiscal_year", f"{head}, so all companies are compared by fiscal year."


# --- 도구 -------------------------------------------------------------------------------------

def list_companies(ctx: Context) -> dict:
    companies = {}
    for d in sorted(ctx.documents, key=lambda d: (d["company_id"], -(d["fiscal_year"] or 0))):
        c = companies.setdefault(d["company_id"], {"company_id": d["company_id"], "company": d.get("company"),
                                                   "documents": []})
        c["documents"].append({"doc_id": d["doc_id"], "doc_type": d["doc_type"], "fiscal_year": d["fiscal_year"],
                               "period_end": d.get("period_end"),
                               "has_numbers": d["doc_type"] == "10-K" and bool(ctx.load_facts(d["doc_id"]))})
    return {"companies": list(companies.values()), "metrics": {k: v[1] for k, v in DEFINITIONS.items()}}


def get_metrics(ctx: Context, company_id: str, metrics: list[str], fiscal_year: int | None = None,
                basis: str | None = None) -> dict:
    metrics = check_metrics(metrics)
    check_company(ctx, company_id)
    chosen, note = resolve_basis(ctx, [company_id], basis, fiscal_year)
    block, _ = company_block(ctx, company_id, metrics, fiscal_year, chosen)
    if note and chosen == "ttm":
        block["basis_note"] = note
    return block


def compare_metrics(ctx: Context, company_ids: list[str], metrics: list[str], basis: str | None = None) -> dict:
    """회사마다 같은 기준(TTM 또는 회계연도)으로 같은 지표를 계산하고, 기간이 어긋나는지 한 곳에서 판정한다.

    get_metrics를 회사마다 불러도 숫자는 같다. 이 도구를 따로 두는 이유: 기준을 모든 회사에 똑같이 고르고,
    기간 경고(compare_periods)를 LLM이 잊지 않게 결과에 붙여서 준다.
    """
    metrics = check_metrics(metrics)
    company_ids = list(dict.fromkeys(company_ids))
    if not 2 <= len(company_ids) <= MAX_COMPANIES:
        raise ToolError(f"compare needs 2 to {MAX_COMPANIES} companies, got {len(company_ids)}")
    for c in company_ids:
        check_company(ctx, c)
    chosen, note = resolve_basis(ctx, company_ids, basis)
    blocks, sets, failed = [], [], []
    for c in company_ids:
        try:
            block, computed = company_block(ctx, c, metrics, None, chosen)
        except ToolError as e:  # 한 회사가 없어도 나머지는 보여 준다: 무엇이 빠졌는지 함께
            failed.append({"company_id": c, **e.payload})
            continue
        blocks.append(block)
        sets.append(computed)
    periods = compare_periods(sets) if sets else {"periods": [], "max_offset_months": 0, "warning": None}
    out = {"basis": chosen, "basis_note": note, "companies": blocks, "period_warning": periods["warning"],
           "max_offset_months": periods["max_offset_months"]}
    if failed:
        out["unavailable"] = failed
    return out


def explain_change(ctx: Context, company_id: str, fiscal_year: int | None = None) -> dict:
    """순이익이 전년보다 왜 변했나: 손익계산서 항목별 기여도 (합 = 순이익 변화). 희석 EPS 분해도 함께."""
    doc = annual_report(ctx, company_id, fiscal_year)
    facts = ctx.load_facts(doc["doc_id"])
    try:
        b = net_income_bridge(facts, fiscal_year)
    except (KeyError, ValueError) as e:
        raise ToolError(f"cannot build the bridge for {doc['doc_id']}: {e}") from e
    drivers = sorted(b["drivers"], key=lambda d: -abs(d["contribution"]))
    out = {
        "company_id": company_id, "doc_id": doc["doc_id"], "fiscal_year": b["year"], "prior_year": b["prior_year"],
        "unit": next((f["unit"] for f in facts if f["item"] == b["target"]), None),
        "explains": b["target"],  # net_income 또는 net_income_attributable (지배주주 몫)
        "net_income": b["net_income"], "net_income_prior": b["net_income_prior"], "change": b["change"],
        "drivers": [{"item": d["item"], "label": d["label"], "prior": d["prior"], "current": d["current"],
                     "contribution": d["contribution"], "page": d["page"], "chunk_id": d["chunk_id"]}
                    for d in drivers if d["contribution"] != 0],
        "note": "contribution > 0 raised net income. Contributions add up to the change.",
    }
    try:
        e = eps_bridge(facts, b["year"])
        out["eps_diluted"] = {"current": e["eps"], "prior": e["eps_prior"], "reported_change": e["reported_change"],
                              "net_income_effect": round(e["effects"]["net_income"], 3),
                              "share_count_effect": round(e["effects"]["shares"], 3),
                              "shares_diluted": e["shares"], "shares_diluted_prior": e["shares_prior"]}
    except (KeyError, ValueError):
        pass  # EPS 분해는 덤이다: 없어도 브리지는 쓸 수 있다
    return out


def search_filing(ctx: Context, company_id: str, query: str, k: int = 5) -> dict:
    """그 회사 문서들에서 문장 근거를 찾는다 (MD&A의 경영진 설명 등). 숫자는 get_metrics 쪽이 정확하다."""
    check_company(ctx, company_id)
    if ctx.search is None:
        raise ToolError("search is not available")
    hits = ctx.search(company_id, query, k)
    return {"company_id": company_id, "query": query,
            "results": [{"doc_id": h["doc_id"], "page": h["page"], "chunk_id": h["chunk_id"],
                         "heading": h.get("heading"), "text": h["text"][:SEARCH_TEXT_CHARS]} for h in hits]}


# --- LLM에게 보여 줄 스키마 -----------------------------------------------------------------------
# 손으로 쓴다: OpenAI strict 모드는 모든 속성이 required이고 additionalProperties가 false여야 한다.
# 선택 입력은 null을 허용하는 타입으로 ("type": ["integer", "null"]).

def _metric_list() -> dict:
    return {"type": "array", "items": {"type": "string", "enum": list(DEFINITIONS)},
            "description": "Metric names. " + "; ".join(f"{k}: {v[1]}" for k, v in DEFINITIONS.items())}


def _year() -> dict:
    return {"type": ["integer", "null"], "description": "Fiscal year of the annual report. null = the latest."}


def _basis() -> dict:
    return {"type": "string", "enum": BASES,
            "description": "ttm = trailing twelve months (latest 10-K + latest 10-Q year to date - same period a year "
                           "earlier); fiscal_year = one fiscal year from a 10-K; auto = ttm when every company has "
                           "it, else fiscal_year. Use fiscal_year when the user names a fiscal year or asks about "
                           "the annual report; ttm or auto for 'latest', 'current', 'now'."}


def _object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


SPECS = {
    "list_companies": (
        "List the companies and filings (10-K, 10-Q, proxy) available, with fiscal years and period end dates, and the metric "
        "names. Use it when the user names a company you cannot match to a company_id.",
        lambda ids: _object({}),
        lambda ctx, a: list_companies(ctx),
    ),
    "get_metrics": (
        "Metrics for ONE company, computed by code from the financial statements: trailing twelve months (10-K + "
        "10-Q) or one fiscal year (10-K), see basis. Each value comes with its period and source pages. "
        "value null means not available; read 'reason'.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids}, "metrics": _metric_list(),
                             "fiscal_year": _year(), "basis": _basis()}),
        lambda ctx, a: get_metrics(ctx, a["company_id"], a["metrics"], a.get("fiscal_year"), a.get("basis")),
    ),
    "compare_metrics": (
        "Compare the same metrics across 2 to 5 companies on the same basis (TTM or fiscal year). Always use this "
        "(not get_metrics per company) to compare companies: it picks one basis for all and reports when periods "
        "end months apart.",
        lambda ids: _object({"company_ids": {"type": "array", "items": {"type": "string", "enum": ids}},
                             "metrics": _metric_list(), "basis": _basis()}),
        lambda ctx, a: compare_metrics(ctx, a["company_ids"], a["metrics"], a.get("basis")),
    ),
    "explain_change": (
        "Why net income changed vs the prior year, for ONE company: the contribution of each income statement "
        "line (revenue, costs, expenses, taxes, ...), adding up exactly to the change, plus the diluted EPS split.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids}, "fiscal_year": _year()}),
        lambda ctx, a: explain_change(ctx, a["company_id"], a.get("fiscal_year")),
    ),
    "search_filing": (
        "Search ONE company's filings for text evidence: management's explanations, risks, segments, guidance. "
        "Use for 'why' and qualitative questions. For numbers prefer get_metrics or explain_change.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids},
                             "query": {"type": "string", "description": "What to look for, in English."}}),
        lambda ctx, a: search_filing(ctx, a["company_id"], a["query"]),
    ),
}


def tool_schemas(ctx: Context) -> list[dict]:
    """OpenAI Responses API의 tools 인자. 회사 id 열거형은 지금 등록된 회사로 매번 만든다."""
    ids = ctx.company_ids()
    tools = []
    for name, (description, schema, _) in SPECS.items():
        if name == "search_filing" and ctx.search is None:
            continue
        tools.append({"type": "function", "name": name, "description": description,
                      "parameters": schema(ids), "strict": True})
    return tools


def call_tool(ctx: Context, name: str, arguments: str | dict) -> dict:
    """LLM이 고른 도구를 부른다. 무슨 일이 있어도 dict를 돌려준다 (루프가 멈추지 않게)."""
    if name not in SPECS:
        return {"error": f"unknown tool '{name}'", "known_tools": list(SPECS)}
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
    except json.JSONDecodeError as e:
        return {"error": f"arguments are not valid JSON: {e}"}
    try:
        return SPECS[name][2](ctx, args)
    except ToolError as e:
        return e.payload
    except KeyError as e:
        return {"error": f"missing argument {e}"}