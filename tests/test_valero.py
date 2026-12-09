"""Valero (정유사) 10-K 추출: 내용으로 표 찾기, LLM 라벨 매핑과 그 검사, 브리지 일반화 (Phase 10-1b).

표 텍스트는 실제 청크(vlo-10k-fy2025 c0239, c0240, c0249~c0251)를 그대로 붙였다.
LLM은 가짜 mapper로 바꿔 끼운다: 테스트가 보는 것은 'LLM이 무엇을 답하든 코드가 받아들이는 규칙'이다.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "numbers"))
sys.path.insert(0, str(ROOT / "backend" / "api"))

import extract  # noqa: E402
from bridge import eps_bridge, net_income_bridge  # noqa: E402
from summary import kpis, waterfall  # noqa: E402

DOC = "vlo-10k-fy2025"
IS_UNIT = "(millions of dollars, except per share amounts)"
CF_UNIT = "(millions of dollars)"

C0239 = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Revenues (a) | $ 122,687 | $ 129,881 | $ 144,766 |
| Cost of sales: |  |  |  |
| Cost of materials and other | 101,096 | 110,616 | 117,367 |
| Taxes other than income taxes | 6,720 | 5,900 | 5,720 |
| Operating expenses (excluding depreciation and amortization expense reflected below) | 6,344 | 5,831 | 6,089 |
| Depreciation and amortization expense | 3,095 | 2,729 | 2,658 |
| Total cost of sales | 117,255 | 125,076 | 131,834 |
| Asset impairment loss | 1,131 | — | — |
| Other operating expenses | 15 | 44 | 33 |
| General and administrative expenses (excluding depreciation and amortization expense reflected below) | 1,042 | 961 | 998 |
| Depreciation and amortization expense | 63 | 45 | 43 |
| Operating income | 3,181 | 3,755 | 11,858 |
| Other income, net | 380 | 499 | 502 |
| Interest and debt expense, net of capitalized interest | (556) | (556) | (592) |
| Income before income tax expense | 3,005 | 3,698 | 11,768 |
| Income tax expense | 759 | 692 | 2,619 |
| Net income | 2,246 | 3,006 | 9,149 |
| Less: Net income (loss) attributable to noncontrolling interests | (102) | 236 | 314 |
| Net income attributable to Valero Energy Corporation stockholders | $ 2,348 | $ 2,770 | $ 8,835 |
|  |  |  |  |
"""

C0240 = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Cost of sales: |  |  |  |
| Earnings per common share | $ 7.57 | $ 8.58 | $ 24.93 |
| Weighted-average common shares outstanding (in millions) | 309 | 322 | 353 |
|  |  |  |  |
| Earnings per common share – assuming dilution | $ 7.57 | $ 8.58 | $ 24.92 |
| Weighted-average common shares outstanding – assuming dilution (in millions) | 309 | 322 | 353 |
| \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ |  |  |  |
| Supplemental information: |  |  |  |
| (a) Includes excise taxes on sales by certain of our foreign operations | $ 6,748 | $ 5,907 | $ 5,765 |
"""

C0249 = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Cash flows from operating activities: |  |  |  |
| Net income | $ 2,246 | $ 3,006 | $ 9,149 |
| Adjustments to reconcile net income to net cash provided by operating activities: |  |  |  |
| Depreciation and amortization expense | 3,158 | 2,774 | 2,701 |
| Gain on early retirement of debt, net | — | — | (11) |
| Asset impairment loss | 1,131 | — | — |
| Deferred income tax expense (benefit) | (197) | (87) | 103 |
| Changes in operating assets and liabilities: |  |  |  |
| Current assets and current liabilities (see Note 18) | (192) | 795 | (2,326) |
| Deferred charges and other assets | (171) | (579) | (210) |
| Long-term liabilities | (136) | 296 | (127) |
| Other operating activities, net | (13) | 478 | (50) |
| Net cash provided by operating activities | 5,826 | 6,683 | 9,229 |
| Cash flows from investing activities: |  |  |  |
| Capital expenditures (excluding variable interest entities (VIEs)) | (719) | (649) | (665) |
| Capital expenditures of VIEs: |  |  |  |
| Diamond Green Diesel Holdings LLC (DGD) | (71) | (250) | (235) |
| Other VIEs | (6) | (8) | (11) |
| Deferred turnaround and catalyst cost expenditures (excluding VIEs) | (990) | (1,079) | (946) |
| Deferred turnaround and catalyst cost expenditures of DGD | (99) | (71) | (59) |
| Purchases of available-for-sale (AFS) debt securities | (27) | (29) | (276) |
"""

C0250 = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Capital expenditures of VIEs: |  |  |  |
| Proceeds from sales and maturities of AFS debt securities | 30 | 81 | 314 |
| Investments in nonconsolidated joint ventures | (3) | — | — |
| Other investing activities, net | 40 | 24 | 13 |
| Net cash used in investing activities | (1,845) | (1,981) | (1,865) |
| Cash flows from financing activities: |  |  |  |
| Proceeds from debt issuance and borrowings (excluding VIEs) | 6,899 | 6,700 | 1,750 |
| Proceeds from debt borrowings of VIEs: |  |  |  |
| DGD | 675 | 410 | 550 |
| Other VIEs | — | 27 | 120 |
| Repayments of debt and finance lease obligations (excluding VIEs) | (6,931) | (7,086) | (2,125) |
| Repayments of debt and finance lease obligations of VIEs: |  |  |  |
| DGD | (702) | (686) | (480) |
| Other VIEs | (35) | (13) | (77) |
| Premiums paid on early retirement of debt | — | — | (5) |
| Purchases of common stock for treasury | (2,598) | (2,875) | (5,136) |
| Payment of excise tax on purchases of common stock for treasury | (28) | (49) | — |
| Common stock dividend payments | (1,405) | (1,384) | (1,452) |
| Contributions from noncontrolling interests | 328 | 90 | 75 |
| Distributions to noncontrolling interests | (369) | (182) | (164) |
| Other financing activities, net | (16) | (1) | 3 |
"""

C0251 = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Repayments of debt and finance lease obligations of VIEs: |  |  |  |
| Net cash used in financing activities | (4,182) | (5,049) | (6,941) |
| Effect of foreign exchange rate changes on cash | 237 | (248) | 139 |
| Net increase (decrease) in cash, cash equivalents, and restricted cash | 36 | (595) | 562 |
| Cash, cash equivalents, and restricted cash at beginning of year (a) | 4,829 | 5,424 | 4,862 |
| Cash, cash equivalents, and restricted cash at end of year (a) | $ 4,865 | $ 4,829 | $ 5,424 |
"""

# 함정 1: MD&A 요약표. 매출, 영업이익, 순이익, EPS는 있지만 주식 수가 없다 -> 손익계산서 후보가 아니다
MDNA = r"""|  | 2025 | 2024 |
| --- | --- | --- |
| Revenues | $ 122,687 | $ 129,881 |
| Cost of sales | 117,255 | 125,076 |
| Operating income | 3,181 | 3,755 |
| Income tax expense | 759 | 692 |
| Net income | 2,246 | 3,006 |
| Earnings per common share – assuming dilution | $ 7.57 | $ 8.58 |
"""
# 함정 2: 바로 다음 쪽의 포괄손익계산서. 'Net income'과 'income tax'가 있다 -> 이어 붙이면 안 된다
COMPREHENSIVE = r"""|  | Year Ended December 31,<br/>2025 | Year Ended December 31,<br/>2024 | Year Ended December 31,<br/>2023 |
| --- | --- | --- | --- |
| Net income | $ 2,246 | $ 3,006 | $ 9,149 |
| Other comprehensive income (loss): |  |  |  |
| Foreign currency translation adjustment | 500 | (300) | 200 |
| Income tax expense (benefit) related to items of other comprehensive income | 10 | (5) | 3 |
| Comprehensive income attributable to Valero Energy Corporation stockholders | $ 2,800 | $ 2,450 | $ 9,000 |
"""


def chunk(cid, page, text, heading, type_="table"):
    return {"chunk_id": f"{DOC}:{cid}", "doc_id": DOC, "page": page, "type": type_,
            "heading": heading, "text": text, "section": "body"}


CHUNKS = [
    chunk("c0100", 45, MDNA, "Results of Operations"),
    chunk("c0239", 77, C0239, IS_UNIT),
    chunk("c0240", 77, C0240, IS_UNIT),
    chunk("c0241", 77, "See Notes to Consolidated Financial Statements.", IS_UNIT, "text"),
    chunk("c0243", 78, COMPREHENSIVE, IS_UNIT),
    chunk("c0249", 80, C0249, CF_UNIT),
    chunk("c0250", 80, C0250, CF_UNIT),
    chunk("c0251", 80, C0251, CF_UNIT),
]

# 사람이 표를 보고 만든 정답 (evals/label_truth_vlo.json과 같다). 여기 없는 라벨의 정답은 '키 없음'
TRUTH = json.loads((ROOT / "evals" / "label_truth_vlo.json").read_text(encoding="utf-8"))


def fake_mapper(answers):
    """LLM 대신: 정해 둔 답을 돌려주고, 무엇을 물었는지 기록한다."""
    calls = []

    def mapper(statement, rows, keys):
        calls.append((statement, set(rows)))
        return {label: answers.get(statement, {}).get(label) for label in rows}

    mapper.calls = calls
    return mapper


@pytest.fixture
def label_map(tmp_path):
    return tmp_path / "label_map.json"


def by(facts, statement="income_statement"):
    return {(f["item"], f["period"]): f for f in facts if f["statement"] == statement}


def test_finds_statements_by_content_not_decoys():
    rows = extract.read_statement(CHUNKS, "income_statement")
    assert {r["page"] for r in rows} == {77}  # MD&A(45)도, 포괄손익(78)도 아니다
    assert {r["page"] for r in extract.read_statement(CHUNKS, "cash_flow")} == {80}


def test_merged_header_cells_give_years_and_footnotes_are_stripped():
    rows = extract.read_statement(CHUNKS, "income_statement")
    revenue = {r["period"]: r["value"] for r in rows if r["label"] == "Revenues"}
    assert revenue == {2025: 122687, 2024: 129881, 2023: 144766}
    assert rows[0]["scale"] == "millions"


def test_same_label_inside_and_outside_cost_of_sales_stay_apart():
    labels = {r["label"] for r in extract.read_statement(CHUNKS, "income_statement")}
    assert "Cost of sales: Depreciation and amortization expense" in labels  # 3,095 (원가 안)
    assert "Depreciation and amortization expense" in labels  # 63 (원가 밖): 'Total cost of sales'에서 섹션이 끝난다


def test_without_mapper_checks_fail_and_nothing_is_learned(label_map):
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, label_map_path=label_map)
    assert errors and "income statement not found" not in errors
    assert any("net_revenue" in e for e in errors)
    assert not label_map.exists()


def test_llm_mapping_accepted_when_checks_pass(label_map):
    mapper = fake_mapper(TRUTH)
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, mapper, label_map_path=label_map)
    assert errors == [] and gaps == []
    v = by(facts)
    assert v[("net_revenue", 2025)]["value"] == 122687
    assert sum(f["value"] for (i, p), f in v.items() if i.startswith("cost_component_") and p == 2025) == 117255
    assert v[("interest_expense", 2025)]["value"] == 556  # (556) -> 비용은 양수: 검산으로 정했다
    assert v[("tax_provision", 2025)]["value"] == 759
    assert v[("noncontrolling_interests", 2025)]["value"] == -102  # 그 해 비지배지분은 손실
    assert v[("net_income_attributable", 2025)]["value"] == 2348
    assert v[("eps_diluted", 2025)]["value"] == 7.57 and v[("shares_diluted", 2025)]["unit"] == "shares_millions"
    cf = by(facts, "cash_flow")
    assert cf[("capital_expenditures", 2025)]["value"] == -719
    assert cf[("share_repurchases", 2025)]["value"] == -2598
    learned = json.loads(label_map.read_text(encoding="utf-8"))
    assert learned["income_statement"]["Revenues"] == "net_revenue"
    assert "Net income" not in learned["income_statement"]  # 사전에 있는 라벨은 묻지도 남기지도 않는다
    assert all("Net income" not in rows for _, rows in mapper.calls)


def test_learned_map_is_used_next_time_without_llm(label_map):
    extract.extract_document(DOC, CHUNKS, fake_mapper(TRUTH), label_map_path=label_map)
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, label_map_path=label_map)
    assert errors == [] and gaps == []


def swapped_truth():
    answers = json.loads(json.dumps(TRUTH))
    inc = answers["income_statement"]
    ga = next(k for k, v in inc.items() if v == "general_admin")
    other = next(k for k, v in inc.items() if v == "other_operating_expenses")
    inc[ga], inc[other] = "other_operating_expenses", "general_admin"
    return answers, ga, other


def test_swap_passes_the_checks_but_not_the_keyword_guard(label_map):
    answers, ga, other = swapped_truth()
    # 검산만으로는 못 잡는다: 둘 다 영업이익에서 빼는 항목이라 합이 같다
    facts, _, conflicts = extract.extract_all(CHUNKS, DOC, answers)
    assert extract.evaluate(facts, conflicts) == ([], [])
    # 키다운 단어 검사가 잡는다
    accepted, rejected = extract.screen(answers)
    assert ga not in accepted["income_statement"] and other not in accepted["income_statement"]
    assert len(rejected) == 2
    # 거절된 두 줄이 빠지면 영업이익 검산이 틀린다 -> 전체를 받아들이지 않는다
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, fake_mapper(answers), label_map_path=label_map)
    assert any("not accepted" in e for e in errors)
    assert not label_map.exists()


def test_vie_capex_and_excise_tax_are_rejected(label_map):
    answers = json.loads(json.dumps(TRUTH))
    cf = answers["cash_flow"]
    cf["Diamond Green Diesel Holdings LLC (DGD)"] = "capital_expenditures"  # 키다운 단어가 없다
    cf["Payment of excise tax on purchases of common stock for treasury"] = "share_repurchases"  # 한 키에 두 줄
    accepted, rejected = extract.screen(answers)
    assert "Diamond Green Diesel Holdings LLC (DGD)" not in accepted["cash_flow"]
    assert "share_repurchases" not in accepted["cash_flow"].values()
    # 자사주 매입이 빠지면 빠진 항목 검사에 걸린다 -> 받아들이지 않는다 (조용히 틀린 값을 넣지 않는다)
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, fake_mapper(answers), label_map_path=label_map)
    note = next(e for e in errors if "not accepted" in e)
    assert "share_repurchases" in note


def test_unknown_key_is_rejected():
    accepted, rejected = extract.screen({"income_statement": {"Revenues": "sales_total"}})
    assert accepted["income_statement"] == {} and "not a income_statement key" in rejected[0]


@pytest.fixture
def vlo_facts(label_map):
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, fake_mapper(TRUTH), label_map_path=label_map)
    assert errors == [] and gaps == []
    return facts


def test_bridge_without_gross_profit_explains_attributable_net_income(vlo_facts):
    b = net_income_bridge(vlo_facts, 2025)
    assert b["target"] == "net_income_attributable"
    assert b["change"] == 2348 - 2770
    contributions = {d["item"]: d["contribution"] for d in b["drivers"]}
    assert "gross_profit" not in contributions
    assert contributions["net_revenue"] == 122687 - 129881
    assert contributions["cost_of_products_sold"] == 125076 - 117255
    assert contributions["impairment"] == -1131
    assert contributions["noncontrolling_interests"] == 236 - (-102)
    assert sum(contributions.values()) == pytest.approx(b["change"])


def test_eps_bridge_uses_attributable(vlo_facts):
    e = eps_bridge(vlo_facts, 2025)
    assert e["target"] == "net_income_attributable" and e["net_income"] == 2348
    assert e["reported_change"] == pytest.approx(7.57 - 8.58)


def test_summary_gross_margin_fallback_and_waterfall_totals(vlo_facts):
    cards = {k["item"]: k for k in kpis(vlo_facts, 2025)}
    assert cards["gross_margin"]["current"] == round((122687 - 117255) / 122687 * 100, 1)
    assert cards["net_income"]["current"] == 2348
    w = waterfall(vlo_facts, 2025)
    assert w["bars"][0]["value"] == 2770 and w["bars"][-1]["value"] == 2348
    assert w["bars"][-1]["item"] == "net_income_attributable"


def test_llm_mapper_sends_labels_and_drops_renamed_ones():
    """진짜 OpenAI 대신 같은 모양의 가짜 클라이언트: 무엇을 보내고 어떻게 받는지만 본다."""
    from types import SimpleNamespace

    from label_map import Mapping, Mappings, llm_mapper

    sent = {}

    def parse(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(output_parsed=Mappings(mappings=[
            Mapping(label="Revenues", key="net_revenue"),
            Mapping(label="Total revenues", key="net_revenue"),  # 묻지 않은 라벨: 버린다
        ]))

    llm = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    mapper = llm_mapper(llm, "test-model")
    rows = {"Revenues": {2025: 122687.0}, "Asset impairment loss": {2025: 1131.0}}
    answer = mapper("income_statement", rows, extract.CANONICAL["income_statement"])
    assert answer == {"Revenues": "net_revenue", "Asset impairment loss": None}
    assert "'Revenues': 2025: 122,687.00" in sent["input"] and "- impairment:" in sent["input"]
    assert sent["text_format"] is Mappings and sent["model"] == "test-model"


# ---------- Ask의 "왜 순이익이 변했나" (decompose): 매출총이익 없는 회사의 막대에도 검색어가 있어야 한다 ----------

sys.path.insert(0, str(ROOT / "backend" / "rag"))
import decompose  # noqa: E402

REGISTRY = [{"doc_id": DOC, "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025},
            {"doc_id": "vlo-10q-2026-09-30", "company_id": "vlo", "doc_type": "10-Q", "fiscal_year": 2026}]


def test_decompose_plans_valero_bridge_from_the_10k(vlo_facts):
    loaded = []

    def loader(doc_id):
        loaded.append(doc_id)
        return vlo_facts

    p = decompose.plan("Why did net income change in the latest fiscal year?", REGISTRY, facts_loader=loader)
    assert loaded == [DOC]  # 10-Q가 더 최신이어도 브리지는 10-K에서
    assert p["year"] == 2025
    items = [d["item"] for d in p["drivers"]]
    assert "cost_of_products_sold" in items or "net_revenue" in items
    assert all(d["query"] for d in p["drivers"])


def test_unknown_driver_gets_a_query_from_its_label():
    q = decompose.driver_query({"item": "excise_taxes", "label": "Cost of sales: Excise taxes",
                                "current": 10, "prior": 5})
    assert q.startswith("Excise taxes increased")