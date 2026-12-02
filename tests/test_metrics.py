"""Comparable metrics (Phase 10-1, decision 042). Facts as the extractor stores them, three companies."""

import pytest

from metrics import company_metrics, compare_periods, to_usd


def f(item, period, value, unit="USD_millions", statement="income_statement", page=47):
    return {"doc_id": "d", "statement": statement, "item": item, "label": item, "period": period, "value": value,
            "unit": unit, "page": page, "chunk_id": f"d:{item}:{period}"}


# AMAT FY2025 10-K (백만 달러)
AMAT = [f("net_revenue", 2025, 28368), f("net_revenue", 2024, 27176), f("gross_profit", 2025, 13808),
        f("operating_income", 2025, 8288), f("net_income", 2025, 6998), f("rd_e", 2025, 3570),
        f("tax_provision", 2025, 2273), f("pretax_income", 2025, 9271),
        f("eps_diluted", 2025, 8.66, "USD_per_share"), f("eps_diluted", 2024, 8.61, "USD_per_share"),
        f("operating_cash_flow", 2025, 7958, statement="cash_flow"),
        f("capital_expenditures", 2025, -2262, statement="cash_flow"),
        f("share_repurchases", 2025, -4895, statement="cash_flow"),
        f("dividends_paid", 2025, -1360, statement="cash_flow")]
AMAT_DOC = {"doc_id": "amat-10k-fy2025", "company_id": "amat", "fiscal_year": 2025, "period_end": "2025-10-26"}

# Lam FY2025 10-K (천 달러)
K = "USD_thousands"
LAM = [f("net_revenue", 2025, 18435591, K), f("net_revenue", 2024, 14905386, K), f("gross_profit", 2025, 8979059, K),
       f("net_income", 2025, 5358217, K), f("rd_e", 2025, 2096387, K),
       f("operating_cash_flow", 2025, 6173264, K, "cash_flow"), f("capital_expenditures", 2025, -759186, K, "cash_flow")]
LAM_DOC = {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "fiscal_year": 2025, "period_end": "2025-06-29"}

# Valero FY2025 10-K: 매출총이익 줄 없음, R&D 없음, 소수지분 (백만 달러)
VLO = [f("net_revenue", 2025, 122687), f("net_revenue", 2024, 129881), f("cost_of_products_sold", 2025, 117255),
       f("net_income", 2025, 2246), f("net_income_attributable", 2025, 2348),
       f("eps_diluted", 2025, 7.57, "USD_per_share"), f("eps_diluted", 2024, 8.58, "USD_per_share")]
VLO_DOC = {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "fiscal_year": 2025, "period_end": "2025-12-31"}


def test_ratios_are_computed_from_the_statements():
    m = company_metrics(AMAT, AMAT_DOC)
    assert m["gross_margin"].value == 48.7 and m["revenue_growth"].value == 4.4
    assert m["rd_intensity"].value == 12.6 and m["effective_tax_rate"].value == 24.5
    assert m["eps_growth"].value == pytest.approx(0.6)
    assert [i["chunk_id"] for i in m["gross_margin"].inputs] == ["d:gross_profit:2025", "d:net_revenue:2025"]
    assert m["revenue"].period_end == "2025-10-26" and m["revenue"].unit == "USD"


def test_cash_flow_metrics_use_real_dollars():
    m = company_metrics(AMAT, AMAT_DOC)
    assert m["free_cash_flow"].value == pytest.approx(5_696e6)  # 7,958 - 2,262 (설비투자는 음수로 저장)
    assert m["shareholder_returns"].value == pytest.approx(6_255e6)
    assert m["returns_to_fcf"].value == pytest.approx(109.8)  # FCF보다 많이 돌려줬다


def test_units_are_normalised_across_companies():
    """Lam은 천 달러, AMAT는 백만 달러. 비교는 실제 달러로."""
    lam, amat = company_metrics(LAM, LAM_DOC), company_metrics(AMAT, AMAT_DOC)
    assert lam["revenue"].value == pytest.approx(18_435_591_000)
    assert amat["revenue"].value == pytest.approx(28_368_000_000)
    assert lam["gross_margin"].value == 48.7  # 비율은 단위와 상관없다
    assert to_usd(1, "USD_thousands") * 1000 == to_usd(1, "USD_millions")


def test_not_reported_is_not_zero():
    m = company_metrics(VLO, VLO_DOC)
    assert m["rd_intensity"].value is None and m["rd_intensity"].reason == "not_reported"
    assert m["gross_margin"].value == pytest.approx(4.4) and "cost of revenue" in m["gross_margin"].note
    assert m["net_margin"].value == pytest.approx(1.9)  # 주주 몫(2,348)을 쓴다, 연결 순이익(2,246) 아님
    assert m["net_margin"].inputs[0]["item"] == "net_income_attributable"
    assert m["eps_growth"].value == pytest.approx(-11.8)
    assert m["free_cash_flow"].value is None and m["free_cash_flow"].reason == "missing"


def test_growth_from_a_loss_is_not_meaningful():
    facts = [f("net_revenue", 2025, 100), f("eps_diluted", 2025, 1.0, "USD_per_share"),
             f("eps_diluted", 2024, -0.5, "USD_per_share")]
    assert company_metrics(facts, AMAT_DOC)["eps_growth"].reason == "not_meaningful"


def test_period_offsets_are_flagged():
    sets = [company_metrics(AMAT, AMAT_DOC), company_metrics(LAM, LAM_DOC), company_metrics(VLO, VLO_DOC)]
    p = compare_periods(sets)
    assert p["max_offset_months"] == 6  # Lam 6월 말 vs Valero 12월 말
    assert "different months" in p["warning"]
    assert compare_periods(sets[:1])["warning"] is None