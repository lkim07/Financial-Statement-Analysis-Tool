"""TTM (trailing twelve months, 최근 12개월) 숫자 (Phase 10-6, decision 048).

    TTM = 최근 10-K의 1년치 + 10-Q의 올해 누적 - 10-Q의 작년 같은 기간 누적

10-Q에는 4분기가 없다 (4분기는 10-K의 1년치 안에만 있다). 그래서 분기 네 개를 더하지 않고 위 식을 쓴다.
10-K 하나와 그다음 해의 10-Q 하나면 된다: 10-Q가 작년 같은 기간을 비교 열로 싣기 때문이다.

지키는 것:
- 합계 줄만 계산한다. 10-Q는 작년 숫자를 '올해 방식으로 재분류'할 수 있어서(Valero 10-Q 9쪽),
  세부 항목(원가 구성 등)은 10-K와 정의가 다를 수 있다. 합계는 재분류해도 거의 바뀌지 않는다.
- 세 숫자의 단위가 같아야 한다. 하나라도 없으면 그 항목은 계산하지 않는다 (0으로 보지 않는다).
- 계산한 TTM끼리 검산한다 (순이익 = 세전이익 - 세금 등). 틀리면 재분류나 잘못 읽은 것: TTM을 쓰지 않는다.
- EPS는 근사치다: 주식 수가 분기마다 달라서 EPS의 합은 '연간 순이익 / 연간 주식 수'와 다르다.
  업계 관행(분기 EPS의 합)대로 계산하고 그렇다고 표시한다.
"""

from metrics import Metric, company_metrics

ITEMS = {
    "income_statement": ["net_revenue", "cost_of_products_sold", "gross_profit", "rd_e", "sg_a", "marketing_selling",
                         "general_admin", "operating_income", "interest_expense", "other_income_net", "pretax_income",
                         "tax_provision", "net_income", "noncontrolling_interests", "net_income_attributable",
                         "eps_basic", "eps_diluted"],
    "cash_flow": ["net_income", "depreciation_amortization", "share_based_compensation", "operating_cash_flow",
                  "capital_expenditures", "share_repurchases", "dividends_paid"],
}
# 주식 수는 더하고 빼지 않는다: 가장 최근 분기(3개월)의 가중평균 주식 수를 쓴다
LATEST = {"income_statement": ["shares_basic", "shares_diluted"]}
EPS_NOTE = "TTM EPS = sum of quarterly EPS (an approximation: share counts change each quarter)"
CHECKS = [  # (결과, [(부호, 항목)]): TTM끼리도 성립해야 한다
    ("net_income", [(1, "pretax_income"), (-1, "tax_provision")]),
    ("net_income_attributable", [(1, "net_income"), (-1, "noncontrolling_interests")]),
]


def _index(facts: list[dict]) -> dict:
    return {(f["statement"], f["item"], f["period"], f.get("months") or 12): f for f in facts}


def _ref(f: dict) -> dict:
    keys = ("doc_id", "item", "label", "period", "months", "period_end", "value", "unit", "page", "chunk_id")
    return {k: f.get(k) for k in keys}


def build_ttm(annual_facts: list[dict], annual_doc: dict, quarter_facts: list[dict], quarter_doc: dict) -> dict:
    """{'facts': TTM 숫자들, 'doc': 지표 계산용 문서 정보, 'problems': 못 쓰는 이유, 'months': 10-Q 누적 개월}.

    TTM 숫자 하나 = period(10-Q의 회계연도), months 12, period_end(10-Q 결산일). sources에 계산 재료 세 개.
    """
    fy = quarter_doc["fiscal_year"]
    problems = []
    if annual_doc["fiscal_year"] != fy - 1:
        problems.append(f"needs the FY{fy - 1} 10-K; have FY{annual_doc['fiscal_year']}")
    q = _index(quarter_facts)
    a = _index(annual_facts)
    ytd = max((k[3] for k in q if k[0] == "income_statement" and k[3] != 12), default=None)
    if ytd is None:
        problems.append(f"{quarter_doc['doc_id']} has no year-to-date columns")
    if problems:
        return {"facts": [], "doc": None, "problems": problems, "months": ytd}

    out = []
    for statement, items in ITEMS.items():
        for item in items:
            year_total, now, before = (a.get((statement, item, fy - 1, 12)), q.get((statement, item, fy, ytd)),
                                       q.get((statement, item, fy - 1, ytd)))
            if not (year_total and now and before):
                continue
            if len({year_total["unit"], now["unit"], before["unit"]}) != 1:
                problems.append(f"{statement} {item}: units differ ({year_total['unit']}, {now['unit']})")
                continue
            value = year_total["value"] + now["value"] - before["value"]
            out.append({
                "doc_id": quarter_doc["doc_id"], "statement": statement, "item": item, "label": now["label"],
                "period": fy, "months": 12, "period_end": quarter_doc["period_end"],
                "value": round(value, 4) if now["unit"] == "USD_per_share" else value, "unit": now["unit"],
                "page": now["page"], "chunk_id": now["chunk_id"],  # 하이라이트: 가장 최근 문서(10-Q)의 그 행
                "sources": [_ref(year_total), _ref(now), _ref(before)],
                "note": EPS_NOTE if item.startswith("eps_") else None,
            })
    for statement, items in LATEST.items():
        for item in items:
            if f := q.get((statement, item, fy, 3)):
                out.append({**f, "months": 12, "period_end": quarter_doc["period_end"], "sources": [_ref(f)],
                            "note": "weighted-average shares of the latest quarter"})

    v = {(f["statement"], f["item"]): f["value"] for f in out if f["statement"] == "income_statement"}
    for total, parts in CHECKS:
        if ("income_statement", total) in v and all(("income_statement", i) in v for _, i in parts):
            computed = sum(sign * v[("income_statement", i)] for sign, i in parts)
            if abs(computed - v[("income_statement", total)]) > 2:
                problems.append(f"TTM {total} {v[('income_statement', total)]:,.0f} vs computed {computed:,.0f} "
                                "(prior-year figures may have been reclassified)")
    doc = {**quarter_doc, "fiscal_year": fy, "basis": "ttm"}
    return {"facts": out if not problems else [], "doc": doc if not problems else None,
            "problems": problems, "months": ytd}


NOT_FOR_TTM = {"revenue_growth": "needs the prior-year TTM (the 10-Q from a year earlier)",
               "eps_growth": "needs the prior-year TTM (the 10-Q from a year earlier)"}


def ttm_metrics(ttm: dict) -> dict[str, Metric]:
    """TTM 숫자로 지표. 성장률은 1년 전 TTM이 없으면 계산하지 않는다 (같은 기간끼리 비교해야 한다)."""
    metrics = company_metrics(ttm["facts"], ttm["doc"], ttm["doc"]["fiscal_year"])
    for name, why in NOT_FOR_TTM.items():
        if name in metrics:
            m = metrics[name]
            m.value, m.reason, m.note, m.inputs = None, "not_available", why, []
    for name in ("eps_diluted",):
        if name in metrics and metrics[name].value is not None:
            metrics[name].note = EPS_NOTE
    return metrics