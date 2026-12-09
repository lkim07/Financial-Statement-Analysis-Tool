"""TTM (Phase 10-6): 10-K 1년치 + 10-Q 올해 누적 - 10-Q 작년 누적. 숫자는 Valero의 진짜 추출 결과.

손으로 계산한 정답 (백만 달러): 매출 122,687 + 122,955 - 92,315 = 153,327
                                주주 몫 순이익 2,348 + 11,811 - 1,214 = 12,945 (순이익률 8.4%, FY2025는 1.9%)
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "numbers"), str(ROOT / "backend" / "agent")]

import extract  # noqa: E402
import test_quarterly_extract as q10  # noqa: E402
import test_tools  # noqa: E402
import test_valero as vlo  # noqa: E402
from tools import Context, call_tool, tool_schemas  # noqa: E402
from ttm import build_ttm, ttm_metrics  # noqa: E402

ANNUAL = {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "company": "Valero Energy", "doc_type": "10-K",
          "fiscal_year": 2025, "period_end": "2025-12-31"}
QUARTER = {"doc_id": q10.DOC, "company_id": "vlo", "company": "Valero Energy", "doc_type": "10-Q",
           "fiscal_year": 2026, "period_end": "2026-09-30"}


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    label_map = tmp_path_factory.mktemp("lm") / "label_map.json"
    label_map.write_text((ROOT / "evals" / "label_truth_vlo.json").read_text(encoding="utf-8"), encoding="utf-8")
    annual, errors, _ = extract.extract_document(vlo.DOC, vlo.CHUNKS, label_map_path=label_map)
    assert errors == []
    quarter, errors, gaps = extract.extract_document(q10.DOC, q10.CHUNKS, label_map_path=label_map, fiscal_year=2026)
    assert errors == [] and gaps == []
    return {"vlo-10k-fy2025": annual, q10.DOC: quarter}


def by(facts, statement="income_statement"):
    return {f["item"]: f for f in facts if f["statement"] == statement}


def test_ttm_totals(facts):
    t = build_ttm(facts["vlo-10k-fy2025"], ANNUAL, facts[q10.DOC], QUARTER)
    assert t["problems"] == [] and t["months"] == 9
    v = by(t["facts"])
    assert v["net_revenue"]["value"] == 153327
    assert v["net_income_attributable"]["value"] == 12945
    assert v["eps_diluted"]["value"] == pytest.approx(7.57 + 40.29 - 3.89) and "approximation" in v["eps_diluted"]["note"]
    assert v["shares_diluted"]["value"] == 285  # 더하지 않는다: 가장 최근 분기
    assert v["net_revenue"]["period_end"] == "2026-09-30" and v["net_revenue"]["months"] == 12
    assert [(s["doc_id"], s["months"]) for s in v["net_revenue"]["sources"]] == [
        ("vlo-10k-fy2025", 12), (q10.DOC, 9), (q10.DOC, 9)]
    cf = by(t["facts"], "cash_flow")
    assert cf["operating_cash_flow"]["value"] == 5826 + 13902 - 3769
    assert cf["capital_expenditures"]["value"] == -869
    assert "cost_component_1" not in v  # 세부 항목은 계산하지 않는다 (재분류 위험)


def test_needs_the_previous_fiscal_years_10k(facts):
    t = build_ttm(facts["vlo-10k-fy2025"], {**ANNUAL, "fiscal_year": 2024}, facts[q10.DOC], QUARTER)
    assert t["facts"] == [] and "needs the FY2025 10-K" in t["problems"][0]


def test_inconsistent_inputs_are_refused(facts):
    """작년 숫자가 재분류됐거나 잘못 읽혔다면: TTM끼리의 검산이 깨진다 -> TTM을 쓰지 않는다."""
    tampered = [{**f, "value": f["value"] + 50} if f["item"] == "tax_provision" and f["period"] == 2025
                and f["months"] == 9 else f for f in facts[q10.DOC]]
    t = build_ttm(facts["vlo-10k-fy2025"], ANNUAL, tampered, QUARTER)
    assert t["facts"] == [] and "reclassified" in t["problems"][0]


def test_ttm_metrics(facts):
    m = ttm_metrics(build_ttm(facts["vlo-10k-fy2025"], ANNUAL, facts[q10.DOC], QUARTER))
    assert m["net_margin"].value == 8.4 and m["net_margin"].period_end == "2026-09-30"
    assert m["revenue_growth"].value is None and m["revenue_growth"].reason == "not_available"
    assert m["free_cash_flow"].value == (15959 - 869) * 1e6


@pytest.fixture
def ctx(facts):
    lam_facts = test_tools.DOCS  # Lam 10-K는 test_tools의 진짜 추출을 쓴다
    import test_extract_lam as lam
    cf = [{**lam.chunk(i, t, page=pg), "heading": "(in thousands)"}
          for i, t, pg in [(178, lam.C178, 41), (179, lam.C179, 41), (180, lam.C180, 42)]]
    lrcx, _, _ = extract.extract_document("lrcx-10k-fy2025", lam.CHUNKS + cf)
    all_facts = {**facts, "lrcx-10k-fy2025": lrcx}
    docs = [ANNUAL, QUARTER] + [d for d in lam_facts if d["company_id"] == "lrcx"]
    return Context(documents=docs, load_facts=lambda d: all_facts.get(d, []))


def names(block):
    return {m["name"]: m for m in block["metrics"]}


def test_auto_uses_ttm_when_available(ctx):
    out = call_tool(ctx, "get_metrics", {"company_id": "vlo", "metrics": ["net_margin", "revenue_growth"],
                                        "fiscal_year": None, "basis": "auto"})
    assert out["basis"] == "ttm" and out["period"].startswith("TTM to 2026-09-30")
    m = names(out)
    assert m["net_margin"]["value"] == 8.4
    assert {(s["chunk_id"].split(":")[0], s["months"]) for s in m["net_margin"]["sources"]} == {
        ("vlo-10k-fy2025", 12), (q10.DOC, 9)}  # 계산 재료가 두 문서에서 온다
    assert m["revenue_growth"]["reason"] == "not_available"


def test_naming_a_fiscal_year_uses_the_10k(ctx):
    out = call_tool(ctx, "get_metrics", {"company_id": "vlo", "metrics": ["net_margin"], "fiscal_year": 2025,
                                        "basis": "auto"})
    assert out["basis"] == "fiscal_year" and names(out)["net_margin"]["value"] == 1.9


def test_compare_never_mixes_bases(ctx):
    out = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "lrcx"], "metrics": ["net_margin"], "basis": "auto"})
    assert out["basis"] == "fiscal_year"
    assert out["basis_note"] == ("TTM is available for vlo but not for lrcx (no 10-Q with numbers), "
                                 "so all companies are compared by fiscal year.")
    assert {c["basis"] for c in out["companies"]} == {"fiscal_year"}
    forced = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "lrcx"], "metrics": ["net_margin"],
                                                "basis": "ttm"})
    assert [c["company_id"] for c in forced["companies"]] == ["vlo"]
    assert forced["unavailable"][0]["company_id"] == "lrcx" and forced["unavailable"][0]["try_basis"] == "fiscal_year"


def test_schema_offers_the_basis(ctx):
    schemas = {t["name"]: t["parameters"] for t in tool_schemas(ctx)}
    assert schemas["compare_metrics"]["properties"]["basis"]["enum"] == ["auto", "ttm", "fiscal_year"]
    assert "basis" in schemas["get_metrics"]["required"]