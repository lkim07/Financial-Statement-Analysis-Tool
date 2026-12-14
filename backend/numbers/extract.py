"""재무제표 표 청크 -> (doc_id, statement, item, period, value) 숫자 테이블.

원칙: 숫자는 LLM이 아니라 코드가 읽고 계산한다. 여기서 뽑은 숫자로 7-2의 브리지(변동 분해)를 만든다.

사용법:
    uv run --project backend python backend/numbers/extract.py --doc amat-10k-fy2025 --doc amat-10k-fy2024

입력: data/chunks/<doc_id>/llamaparse.jsonl 의 표 청크 (LlamaParse 마크다운 표)
출력: data/numbers.db (SQLite) 의 facts 테이블
대상: 손익계산서(income_statement), 현금흐름표(cash_flow: 필요한 행만)
"""

import argparse
from datetime import datetime
import json
import re
import sqlite3
from contextlib import closing
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from paths import LABEL_MAP, NUMBERS_DB as DB_PATH  # noqa: E402 - bridge.py와 같은 파일 (Phase 11-2)
from registry import chunks_path, get_doc  # noqa: E402

YEAR = re.compile(r"^(?:fy\s?)?(20\d{2})$", re.IGNORECASE)

# 손익계산서 원문 라벨 -> 정규화한 키.
# 키를 따로 두는 이유: 해마다(또는 회사마다) 라벨 표현이 조금씩 달라도 같은 항목으로 비교하려고.
# 섹션 아래 행은 "섹션: 라벨"로 들어온다 (Basic이 EPS에도, 주식 수에도 있어서).
INCOME_STATEMENT_ITEMS = {
    "Net revenue": "net_revenue",
    "Cost of products sold": "cost_of_products_sold",
    "Gross profit": "gross_profit",
    "Operating expenses: Research, development and engineering": "rd_e",
    "Operating expenses: Marketing and selling": "marketing_selling",
    "Operating expenses: General and administrative": "general_admin",
    "Operating expenses: Restructuring charges": "restructuring",
    # FY2024 10-K는 같은 성격의 비용을 이 이름으로 적었다 (2022년 (4) = 이전 충당금 환입).
    # 같은 키로 묶어야 해마다 비교할 수 있다. 원문 라벨은 label 칸에 그대로 남는다.
    "Operating expenses: Severance and related charges": "restructuring",
    "Operating expenses: Total operating expenses": "total_operating_expenses",
    "Income from operations": "operating_income",
    "Interest expense": "interest_expense",
    "Interest and other income (expense), net": "other_income_net",
    "Income before income taxes": "pretax_income",
    "Provision for income taxes": "tax_provision",
    "Net income": "net_income",
    "Earnings per share: Basic": "eps_basic",
    "Earnings per share: Diluted": "eps_diluted",
    "Weighted average number of shares: Basic": "shares_basic",
    "Weighted average number of shares: Diluted": "shares_diluted",
    # --- 다른 회사의 표현 (Phase 9-3, Lam Research). 키는 AMAT 때 정한 것을 공통 항목으로 쓴다 ---
    "Revenue": "net_revenue",
    "Net sales": "net_revenue",
    "Total net revenue": "net_revenue",
    # 매출원가가 여러 줄이면 "Total"이 매출원가다. 나머지는 참고용 키로 따로 둔다 (함정 ②)
    "Total cost of goods sold": "cost_of_products_sold",
    "Cost of goods sold": "cost_of_goods_sold_before_restructuring",
    "Restructuring charges, net - cost of goods sold": "restructuring_in_cost_of_goods_sold",
    "Cost of revenue": "cost_of_products_sold",
    "Cost of sales": "cost_of_products_sold",
    # Lam의 "Gross margin"은 달러 금액이다 (AMAT에서는 %). 손익계산서 표의 %가 붙은 값은 따로 거른다 (함정 ③)
    "Gross margin": "gross_profit",
    "Research and development": "rd_e",
    # AMAT는 두 줄(marketing_selling, general_admin), Lam은 한 줄. 합쳐진 줄은 sg_a로 받는다
    "Selling, general, and administrative": "sg_a",
    "Selling, general and administrative": "sg_a",
    "Restructuring charges, net - operating expenses": "restructuring",
    "Total operating expenses": "total_operating_expenses",
    "Operating income": "operating_income",
    "Other income (expense), net": "other_income_net",
    "Income tax expense": "tax_provision",  # 괄호(음수)로 적는 회사가 있다: 부호는 검산으로 정한다 (함정 ④)
    "Net income per share: Basic": "eps_basic",
    "Net income per share: Diluted": "eps_diluted",
    "Number of shares used in per share calculations: Basic": "shares_basic",
    "Number of shares used in per share calculations: Diluted": "shares_diluted",
}

# 섹션 라벨 행("Operating expenses:", "Cost of sales:")은 그 섹션의 합계 행("Total …")에서 끝난다.
# Total operating expenses 다음의 Income from operations, Total cost of sales 다음의 Asset impairment loss는 섹션 밖이다
def ends_section(label: str) -> bool:
    return label.lower().startswith("total ")

# 현금흐름표는 행이 40개가 넘는다. 브리지와 질문에 쓰는 행만 고르고 나머지는 조용히 건너뛴다.
# 섹션 라벨이 여러 겹이라("Cash flows from operating activities:" 아래 "Adjustments ...:")
# 섹션을 뺀 맨 끝 라벨로 찾는다. 현금흐름표에는 같은 이름의 행이 두 번 나오지 않는다.
CASH_FLOW_ITEMS = {
    "Net income": "net_income",
    "Depreciation and amortization": "depreciation_amortization",
    "Deferred income taxes": "deferred_income_taxes",
    "(Gain) loss and impairments on investments, net": "investment_gains_losses",
    "Share-based compensation": "share_based_compensation",
    "Cash provided by operating activities": "operating_cash_flow",
    "Capital expenditures": "capital_expenditures",
    "Cash used in investing activities": "investing_cash_flow",
    "Common stock repurchases": "share_repurchases",
    "Payments of dividends to stockholders": "dividends_paid",
    "Cash used in financing activities": "financing_cash_flow",
    # Lam Research
    "Equity-based compensation expense": "share_based_compensation",
    "Net cash provided by operating activities": "operating_cash_flow",
    "Capital expenditures and intangible assets": "capital_expenditures",
    "Net cash used for investing activities": "investing_cash_flow",
    "Treasury stock purchases": "share_repurchases",
    "Dividends paid": "dividends_paid",
    "Net cash used for financing activities": "financing_cash_flow",
}

# --- 공통 항목 (Phase 10-1b) ----------------------------------------------------------------
# 사전에 없는 라벨은 LLM이 이 목록 중 하나로 매핑한다 (label_map.py). 설명은 LLM이 읽는다.
# 정유사(Valero)처럼 매출총이익 줄이 없고 원가를 나눠 적는 회사를 위해 원가 구성과 영업비용 항목을 더했다
CANONICAL = {
    "income_statement": {
        "net_revenue": "Total revenue / net sales for the year",
        "cost_of_products_sold": "TOTAL cost of revenue / cost of sales (the total line when the cost is split)",
        "cost_component": "One component line inside a split cost of sales section (materials, other taxes, "
                          "operating expenses or depreciation reported inside cost of sales)",
        "gross_profit": "Gross profit or gross margin in DOLLARS (never a percentage)",
        "rd_e": "Research and development expense",
        "sg_a": "Selling, general and administrative expense reported as ONE line",
        "marketing_selling": "Marketing and selling expense when reported separately from G&A",
        "general_admin": "General and administrative expense when reported separately from selling",
        "restructuring": "Restructuring, severance or related charges in operating expenses",
        "impairment": "Asset or goodwill impairment loss reported as its own operating line",
        "depreciation_amortization": "Depreciation and amortization reported as its own operating line, "
                                     "outside cost of sales",
        "other_operating_expenses": "Other operating expenses (a small residual operating line)",
        "total_operating_expenses": "Total operating expenses",
        "operating_income": "Operating income / income from operations",
        "interest_expense": "Interest expense (net of capitalized interest)",
        "other_income_net": "Other income or expense, net (non-operating)",
        "pretax_income": "Income before income taxes",
        "tax_provision": "Income tax expense / provision for income taxes",
        "net_income": "Net income of the whole consolidated group (before noncontrolling interests)",
        "noncontrolling_interests": "Net income attributable to noncontrolling interests (subtracted)",
        "net_income_attributable": "Net income attributable to the company's own stockholders",
        "eps_basic": "Basic earnings per share",
        "eps_diluted": "Diluted earnings per share (assuming dilution)",
        "shares_basic": "Weighted-average basic shares outstanding",
        "shares_diluted": "Weighted-average diluted shares outstanding (assuming dilution)",
    },
    "cash_flow": {
        "net_income": "Net income (first line of operating activities)",
        "depreciation_amortization": "Depreciation and amortization (operating adjustment)",
        "share_based_compensation": "Share- or equity-based compensation (operating adjustment)",
        "operating_cash_flow": "Net cash provided by operating activities (the total)",
        "capital_expenditures": "Capital expenditures for property, plant and equipment of the company itself "
                                "(the main capex line, not of variable interest entities, not turnaround costs)",
        "investing_cash_flow": "Net cash used in / provided by investing activities (the total)",
        "share_repurchases": "Purchases of the company's own common stock (buybacks, treasury stock)",
        "dividends_paid": "Dividends paid to common stockholders",
        "financing_cash_flow": "Net cash used in / provided by financing activities (the total)",
    },
}
# 이 키로 매핑하려면 라벨에 이 단어가 있어야 한다. 검산이 못 잡는 실수를 막는다:
# 판관비와 기타영업비용을 바꿔 붙여도 영업이익 검산은 통과한다 (둘 다 빼는 항목이라서)
KEY_HINTS = {
    "net_revenue": r"revenue|sales", "cost_of_products_sold": r"total cost|cost of (sales|revenue|goods|products)",
    "gross_profit": r"gross", "rd_e": r"research", "sg_a": r"selling.*administrative",
    "marketing_selling": r"marketing|selling", "general_admin": r"administrative", "restructuring": r"restructur|severance",
    "impairment": r"impairment", "depreciation_amortization": r"depreciation|amortization",
    "other_operating_expenses": r"other operating", "interest_expense": r"interest",
    "other_income_net": r"other income|other \(expense\)|other, net", "pretax_income": r"before income tax",
    "tax_provision": r"income tax", "noncontrolling_interests": r"noncontrolling|minority",
    "net_income_attributable": r"attributable to (?!noncontrolling)", "eps_basic": r"per (common )?share|earnings per",
    "eps_diluted": r"dilut", "shares_basic": r"shares", "shares_diluted": r"shares.*dilut|dilut.*shares",
    "operating_cash_flow": r"operating activities", "investing_cash_flow": r"investing activities",
    "financing_cash_flow": r"financing activities", "capital_expenditures": r"capital expenditure|property",
    "share_repurchases": r"repurchase|treasury|purchases of common", "dividends_paid": r"dividend",
    "share_based_compensation": r"compensation", "net_income": r"net income",
}


def hint_ok(item: str, label: str) -> bool:
    pattern = KEY_HINTS.get(item)
    return pattern is None or re.search(pattern, label, re.IGNORECASE) is not None


PER_SHARE = {"eps_basic", "eps_diluted"}
RATIOS: set = set()  # %로 적힌 항목 (아직 재무제표에서 읽는 비율은 없다)
SHARES = {"shares_basic", "shares_diluted"}


def unit_of(item: str, scale: str) -> str:
    """scale: 'millions' | 'thousands' (표 위의 "(in thousands ...)"에서 읽는다, 함정 ⑤)."""
    if item in PER_SHARE:
        return "USD_per_share"
    return f"shares_{scale}" if item in SHARES else f"USD_{scale}"


# "(in thousands, ...)"(AMAT, Lam)도 "(millions of dollars, ...)"(Valero)도 잡는다
SCALE = re.compile(r"\(\s*(?:in\s+)?(thousands|millions|billions)", re.IGNORECASE)


def detect_scale(chunks: list[dict], default: str = "millions") -> str:
    """재무제표 청크의 제목이나 본문, 같은 쪽의 다른 청크에서 '(in thousands'를 찾는다."""
    for c in chunks:
        for text in (c.get("heading") or "", c.get("text") or ""):
            if m := SCALE.search(text):
                return m.group(1).lower()
    return default


def parse_number(cell: str) -> float | None:
    """표 칸 하나를 숫자로. 숫자가 아니면 None.

    "$ 28,368" -> 28368   "(792)" -> -792   "—" -> 0   "48.7 %" -> 48.7   "" -> None
    """
    s = cell.replace("$", "").replace(",", "").replace("%", "").replace("\xa0", " ").strip()
    if s in {"—", "–", "-"}:  # 대시는 "해당 금액 없음" = 0
        return 0.0
    negative = s.startswith("(") and s.endswith(")")  # 회계 표기: 괄호 = 음수
    s = s.strip("()").strip()
    try:
        value = float(s)
    except ValueError:
        return None
    return -value if negative else value


def split_row(line: str) -> list[str]:
    """'| a | b | c |' -> ['a', 'b', 'c']"""
    return [c.strip() for c in line.strip().strip("|").split("|")]


def is_table_line(line: str) -> bool:
    return line.strip().startswith("|")


def is_separator(cells: list[str]) -> bool:
    return all(set(c) <= set("-: ") for c in cells)


DATE_YEAR = re.compile(r"^[A-Z][a-z]+\.? \d{1,2}, (20\d{2})$")  # 'June 29, 2025' (Lam 현금흐름표)
ANY_YEAR = re.compile(r"\b(20\d{2})\b")


def find_years(cells: list[str]) -> list[int] | None:
    """헤더 행이면 열마다 연도를 돌려준다.

    ['Fiscal Year','2025','2024','2023'] -> [2025, 2024, 2023]
    ['', 'June 29, 2025', 'June 30, 2024', 'June 25, 2023'] -> [2025, 2024, 2023]
    """
    years = [YEAR.match(c.strip()) or DATE_YEAR.match(c.strip()) for c in cells[1:]]
    if years and all(years):
        return [int(m.group(1)) for m in years]
    # 'Year Ended December 31,<br/>2025' (Valero): 칸 하나에 연도가 딱 하나면 그 칸의 연도다.
    # 칸마다 세 해가 다 적힌 Lam 모양은 여기서 걸리지 않고 repair_header가 맡는다
    found = [ANY_YEAR.findall(re.sub(r"<[^>]+>", " ", c)) for c in cells[1:]]
    if found and all(len(set(f)) == 1 for f in found):
        return [int(f[0]) for f in found]
    return None


def repair_header(cells: list[str]) -> tuple[list[int], list[str] | None] | None:
    """파서가 머리 행과 첫 데이터 행을 한 행으로 합친 경우 (Lam 손익계산서).

    '| June 29, …, 2025 2024 2023<br/>Revenue | Year Ended<br/>…<br/>$ 18,435,591 | … |'
    -> 연도 [2025, 2024, 2023]과 되찾은 첫 행 ['Revenue', '$ 18,435,591', …]

    칸마다 세 해가 다 적혀 있어서 "이 칸의 연도"는 알 수 없다. 대신 연도가 적힌 순서 = 값 열의 순서로 맞춘다.
    연도 수와 값 열 수가 다르면 추측하지 않는다 (None).
    """
    if not any("<br/>" in c for c in cells):
        return None
    heads = [c.rsplit("<br/>", 1)[0] if "<br/>" in c else c for c in cells]
    years = list(dict.fromkeys(int(y) for y in ANY_YEAR.findall(" ".join(heads))))  # 순서 유지, 중복 제거
    if len(years) != len(cells) - 1:
        return None
    tails = [c.rsplit("<br/>", 1)[1].strip() if "<br/>" in c else "" for c in cells]
    first_row = tails if tails[0] and any(parse_number(t) is not None for t in tails[1:]) else None
    return years, first_row


FOOTNOTE = re.compile(r"\s*\((?:[a-z]|\d{1,2})\)$")  # 'Revenues (a)' -> 'Revenues'


def clean_label(label: str) -> str:
    label = re.sub(r"\s+", " ", label.replace("*", "").replace("\\_", "_")).strip()
    return FOOTNOTE.sub("", label)


# 열의 기간 (Phase 10-6): 10-Q는 같은 해가 두 번 나온다 ('3개월 2026', '9개월 2026'). 연도만으로는 구분이 안 된다
DURATION = re.compile(r"\b(three|six|nine|twelve)\s+months\b", re.IGNORECASE)
MONTH_COUNT = {"three": 3, "six": 6, "nine": 9, "twelve": 12}
COLUMN_DATE = re.compile(r"\b([A-Z][a-z]+)\.?\s+(\d{1,2}),?\s+(20\d{2})\b")


def column_info(cell: str, year: int) -> dict:
    """머리 칸 하나 -> {year, months, end}. 'Nine Months Ended September 30,<br/>2026' -> (2026, 9, '2026-09-30').

    기간 말이 없으면 1년(12)이다 (10-K). 결산일은 칸에 연도가 하나뿐일 때만 읽는다: Lam처럼 칸마다 세 해의
    날짜가 다 적힌 머리에서는 어느 날짜가 이 열의 것인지 알 수 없다 (추측하지 않는다).
    """
    text = re.sub(r"<[^>]+>", " ", cell)
    duration = DURATION.search(text)
    end = None
    if len(set(ANY_YEAR.findall(text))) == 1 and (d := COLUMN_DATE.search(text)) and int(d.group(3)) == year:
        try:
            end = datetime.strptime(f"{d.group(1)[:3]} {d.group(2)} {d.group(3)}", "%b %d %Y").strftime("%Y-%m-%d")
        except ValueError:
            end = None
    return {"year": year, "months": MONTH_COUNT[duration.group(1).lower()] if duration else 12, "end": end}


HEADER_ROWS = 3  # 머리 행은 여러 줄일 수 있다 ('Year Ended' 줄 + 날짜 줄). 그 이상은 머리가 아니다


def table_years(text: str) -> list[int] | None:
    """표의 머리에서 읽은 연도 (없으면 None)."""
    columns = table_columns(text)
    return [c["year"] for c in columns] if columns else None


def table_columns(text: str) -> list[dict] | None:
    """표의 머리에서 읽은 열들 [{year, months, end}] (없으면 None). 쪼개진 표의 다음 청크에 넘겨줄 때 쓴다."""
    return header(text)[0]


def header(text: str) -> tuple[list[dict] | None, list[list[str]]]:
    """(열들, 데이터 행들). 머리 행을 못 찾으면 열은 None이고 모든 행이 데이터 행이다."""
    lines = [cells for cells in (split_row(ln) for ln in text.splitlines() if is_table_line(ln))
             if not is_separator(cells)]
    for i, cells in enumerate(lines[:HEADER_ROWS]):
        if years := find_years(cells):
            # 기간 말('Three Months')은 연도 칸이나 그 위 머리 행에 있다
            above = lines[:i]
            columns = []
            for j, y in enumerate(years, start=1):
                text_j = " ".join([cells[j]] + [row[j] for row in above if j < len(row)])
                info = column_info(text_j, y)
                info["end"] = column_info(cells[j], y)["end"] or info["end"]
                columns.append(info)
            return columns, lines[i + 1:]
        if fixed := repair_header(cells):  # 머리 행과 첫 데이터 행이 합쳐진 경우
            years, first = fixed
            return [{"year": y, "months": 12, "end": None} for y in years], ([first] if first else []) + lines[i + 1:]
    return None, lines


def parse_table(text: str, fallback_years: list | None = None) -> list[dict]:
    """마크다운 표 하나 -> [{"label", "period", "months", "period_end", "value", "percent"}, ...]

    - 머리 행(처음 몇 줄)에서 연도 열을 찾는다. 못 찾으면 fallback_years(같은 표의 앞 청크)를 쓰고,
      그것도 없으면 빈 목록 (연도 표가 아니다).
    - 값이 하나도 없는 행("Operating expenses:")은 섹션 라벨: 아래 행 라벨 앞에 붙인다.
    """
    columns, data = header(text)
    if columns is None:
        if not fallback_years:
            return []
        # 앞 청크의 열 (예전 호출은 연도 목록을 넘긴다)
        columns = [c if isinstance(c, dict) else {"year": c, "months": 12, "end": None} for c in fallback_years]
    section = ""
    rows = []
    for cells in data:
        label, values = clean_label(cells[0]), cells[1:]
        if not label:
            continue
        numbers = [parse_number(v) for v in values]
        if all(n is None for n in numbers):  # 섹션 라벨 행
            section = label.rstrip(":") + ":"
            continue
        full_label = f"{section} {label}" if section else label
        for col, value, raw in zip(columns, numbers, values):
            if value is not None:
                row = {"label": full_label, "period": col["year"], "value": value, "percent": "%" in raw}
                if col["months"] != 12 or col["end"]:  # 10-K의 예전 모양(연도만)은 그대로 둔다
                    row.update(months=col["months"], period_end=col["end"])
                rows.append(row)
        if ends_section(label):
            section = ""
    return rows


# 재무제표를 내용으로 찾을 때의 신호. 라벨 사전과 상관없이 회사 공통으로 쓰는 말들이다
# (사전으로 세면 처음 보는 회사의 표는 못 찾는다: Valero는 매핑되는 라벨이 3개뿐이었다)
SIGNATURES = {
    "income_statement": {
        "revenue": r"^(total )?(net )?(revenues?|sales)\b", "cost": r"\bcost of\b", "operating": r"operating income|income from operations",
        "tax": r"income tax", "net_income": r"^net income\b", "per_share": r"per (common )?share|earnings per",
        "shares": r"weighted.average|shares used|number of shares",
    },
    "cash_flow": {
        "operating": r"operating activities", "investing": r"investing activities", "financing": r"financing activities",
        "capex": r"capital expenditure", "net_income": r"^net income\b", "returns": r"dividend|repurchase|treasury",
        "end": r"end of (the )?(year|period)",
    },
}
# 표의 마지막 줄 신호. 이게 보이면 표가 끝났다: 다음 쪽을 이어 붙이지 않는다
END_SIGNATURE = {"income_statement": "shares", "cash_flow": "end"}
# 이 신호가 모두 있어야 후보다. MD&A 요약표도 매출과 영업이익은 있지만 주식 수까지는 없다
REQUIRED_SIGNATURES = {"income_statement": {"revenue", "net_income", "per_share", "shares"},
                       "cash_flow": {"operating", "capex", "net_income"}}


def find_by_content(chunks: list[dict], statement: str) -> list[dict]:
    """제목으로 못 찾았을 때: 재무제표다운 말이 가장 많은 쪽의 표들 (Lam, Valero는 제목 자리를 단위 줄이 차지했다).

    주석의 EPS 표나 MD&A 요약표도 'Net income'과 'per share'를 갖고 있다. 그래서 표 하나가 아니라
    쪽(page) 단위로 신호를 세고, 필수 신호가 다 있는 쪽 중 가장 많은 쪽을 고른다. 마지막 판정은 검산이 한다.
    """
    if isinstance(statement, dict):  # 예전 호출: 라벨 사전을 넘기던 때 (Phase 9)
        statement = "cash_flow" if statement is CASH_FLOW_ITEMS else "income_statement"
    signatures = SIGNATURES[statement]
    by_page: dict[int, set] = {}
    row_count: dict[int, int] = {}
    for c in chunks:
        if c["type"] != "table" or c.get("section", "body") != "body":
            continue
        labels = set()
        for r in parse_table(c["text"]):  # 'Net income per share: Basic'은 전체로, 'Cost of sales: Revenues'는 끝으로 맞는다
            labels |= {r["label"], r["label"].split(": ")[-1]}
        hits = {name for name, pattern in signatures.items()
                if any(re.search(pattern, lab, re.IGNORECASE) for lab in labels)}
        if hits:
            by_page.setdefault(c["page"], set()).update(hits)
            row_count[c["page"]] = row_count.get(c["page"], 0) + len(labels)

    def run_from(page: int) -> tuple[list[int], set]:
        # 표의 마지막 줄(현금흐름표: 기말 현금, 손익계산서: 주식 수)이 아직 안 나왔으면 다음 쪽으로 이어진다
        # (Lam 현금흐름표의 재무활동 부분). 끝난 표 뒤의 쪽(포괄손익계산서 등)은 붙이지 않는다
        pages, have = [page], set(by_page[page])
        while END_SIGNATURE[statement] not in have and pages[-1] + 1 in by_page:
            pages.append(pages[-1] + 1)
            have |= by_page[pages[-1]]
        return pages, have

    # 필수 신호는 이어지는 쪽까지 합쳐서 본다: Lam은 첫 쪽에 투자활동 합계도, 재무활동도 없다
    runs = {p: run_from(p) for p in by_page}
    candidates = {p: r for p, r in runs.items() if REQUIRED_SIGNATURES[statement] <= r[1]}
    if not candidates:
        return []
    # 신호 수가 같으면 행이 많은 쪽 (요약표보다 본표가 길다), 그것도 같으면 앞쪽
    best = max(candidates, key=lambda p: (len(candidates[p][1]), sum(row_count[q] for q in candidates[p][0]), -p))
    run = candidates[best][0]
    # 그 쪽들의 표는 전부: 쪼개진 표의 뒤 청크는 머리 행(연도)이 없어서 위에서 세지 못했다
    return [c for c in chunks if c["page"] in run and c["type"] == "table" and c.get("section", "body") == "body"]


def find_statement_chunks(chunks: list[dict], heading: str | tuple, statement: str | None = None) -> list[dict]:
    """제목이 heading인 표 청크들.

    표가 행 단위로 쪼개졌을 수 있고, 다음 페이지로 이어질 수도 있다 ("— (Continued)").
    첫 페이지부터 페이지가 끊기지 않고 이어지는 동안의 청크를 전부 돌려준다.
    (재무제표 본표만 잡고, 한참 뒤 주석에 같은 제목이 나와도 섞이지 않게)
    """
    headings = (heading,) if isinstance(heading, str) else heading
    matches = [c for c in chunks
               if c["type"] == "table" and any(h.lower() in (c.get("heading") or "").lower() for h in headings)
               and c.get("section", "body") == "body"]
    if not matches and statement:
        matches = find_by_content(chunks, statement)
    if not matches:
        return []
    pages = sorted({c["page"] for c in matches})
    run = [pages[0]]
    for p in pages[1:]:
        if p != run[-1] + 1:
            break
        run.append(p)
    return [c for c in matches if c["page"] in run]


HEADINGS = {
    "income_statement": ("STATEMENTS OF OPERATIONS", "STATEMENTS OF INCOME", "STATEMENTS OF EARNINGS"),
    "cash_flow": ("STATEMENTS OF CASH FLOWS",),
}
HAND_ITEMS = {"income_statement": INCOME_STATEMENT_ITEMS, "cash_flow": CASH_FLOW_ITEMS}
# 현금흐름표는 섹션이 여러 겹이라 맨 끝 라벨로 찾는다. 손익계산서는 전체 라벨로:
# Valero는 'Depreciation and amortization expense'가 매출원가 안(3,095)과 밖(63)에 두 번 나온다
BY_LAST_LABEL = {"income_statement": False, "cash_flow": True}
# 한 표에 여러 줄이 올 수 있는 키. 줄마다 cost_component_1, _2 ...로 따로 저장한다 (검산에서 더한다)
MULTI = {"cost_component"}


def col(f: dict) -> tuple[int, int]:
    """숫자 하나가 속한 열: (회계연도, 개월 수). 10-K는 (2025, 12), 10-Q는 (2026, 3)과 (2026, 9)가 따로다."""
    return f["period"], f.get("months") or 12


def col_name(c: tuple[int, int]) -> str:
    return str(c[0]) if c[1] == 12 else f"{c[0]} ({c[1]} months)"


def read_statement(chunks: list[dict], statement: str, fiscal_year: int | None = None) -> list[dict]:
    """재무제표 하나의 행들 (아직 키를 붙이기 전). 행 = {label, period, months, value, percent, page, chunk_id, scale}.

    period = 회계연도. 머리의 연도는 결산일의 달력 연도라서, 회계연도가 달력과 다른 회사의 10-Q는 다르다
    (Lam의 2026년 9월 분기 = FY2027). fiscal_year(문서의 회계연도)를 주면 가장 최근 열을 그 해로 맞춘다.
    """
    found = find_statement_chunks(chunks, HEADINGS[statement], statement)
    scale = detect_scale(found + [c for c in chunks if c["page"] in {f["page"] for f in found}])
    rows, columns = [], None
    for chunk in found:  # 청크 순서 = 표의 순서. 쪼개진 뒤 청크는 앞 청크의 열을 이어받는다
        columns = table_columns(chunk["text"]) or columns
        for row in parse_table(chunk["text"], fallback_years=columns):
            # lookup: 키를 찾을 때 쓰는 라벨. 저장하는 label은 원문 그대로 (섹션까지)
            lookup = row["label"].split(": ")[-1] if BY_LAST_LABEL[statement] else row["label"]
            rows.append({**row, "lookup": lookup, "page": chunk["page"], "chunk_id": chunk["chunk_id"], "scale": scale})
    if fiscal_year and rows:
        shift = fiscal_year - max(r["period"] for r in rows)
        for r in rows:
            r["period"] += shift
    return rows


def map_rows(rows: list[dict], doc_id: str, statement: str, items: dict[str, str],
             trusted: set[str] | frozenset = frozenset()) -> tuple[list[dict], dict[str, dict], list[str]]:
    """행에 키를 붙인다. (facts, 키가 없는 행 {라벨: {연도: 값}}, 충돌 오류).

    trusted: 사람이 확인한 라벨(코드의 사전). 사전 밖의 라벨 두 개가 같은 키에 다른 값을 주면 충돌이다:
    LLM이 'VIE 설비투자'와 '본사 설비투자'를 둘 다 capital_expenditures라고 하면 하나가 조용히 사라진다.
    """
    facts, lookups, unknown, components = [], [], {}, {}
    for row in rows:
        lookup = row.get("lookup", row["label"])
        item = items.get(lookup)
        if item is None and ": " in lookup and len(lookup.split(": ", 1)[1].split()) >= 2:
            # 청크가 쪼개질 때 앞 청크의 섹션 줄이 반복되어 붙은 경우 (Valero c0240, 10-Q c0011:
            # 'Cost of sales: Less: Net income (loss) attributable to noncontrolling interests').
            # 섹션을 뗀 라벨이 아는 라벨이면 그것으로. 'Basic' 같은 한 단어는 하지 않는다: 어느 표의 Basic인지 모른다.
            # 틀리게 붙으면 검산(영업이익, 순이익)이 잡는다
            item = items.get(lookup.split(": ", 1)[1])
        if item is None:
            unknown.setdefault(lookup, {})[col_name(col(row))] = row["value"]
            continue
        if row["percent"] and item not in RATIOS:  # 금액 항목에 %가 붙어 있으면 다른 표다 (함정 ③)
            continue
        if item in MULTI:
            item = f"{item}_{components.setdefault(lookup, len(components) + 1)}"
        facts.append({
            "doc_id": doc_id, "statement": statement, "item": item,
            "label": row["label"], "period": row["period"], "months": col(row)[1],
            "period_end": row.get("period_end"), "value": row["value"],
            "unit": unit_of(item, row["scale"]),
            "page": row["page"], "chunk_id": row["chunk_id"],
        })
        lookups.append(lookup)
    conflicts = []
    seen: dict[tuple, tuple] = {}
    for f, lookup in zip(facts, lookups):
        if (f["item"], col(f)) in seen:
            other, other_lookup = seen[(f["item"], col(f))]
            if other_lookup != lookup and abs(other["value"] - f["value"]) > 1.0 \
                    and not {other_lookup, lookup} <= set(trusted):
                conflicts.append(f"{doc_id} {col_name(col(f))} {f['item']}: two rows "
                                 f"('{other_lookup}' {other['value']:,.0f}, '{lookup}' {f['value']:,.0f})")
        seen[(f["item"], col(f))] = (f, lookup)
    # 표가 쪼개지며 머리 행이 반복되면 같은 숫자가 두 번 나올 수 있다: (item, 열)로 하나만 남긴다
    unique = {(f["item"], col(f)): f for f in facts}
    return list(unique.values()), unknown, sorted(set(conflicts))


def extract_statement(chunks: list[dict], doc_id: str, statement: str, items: dict[str, str] | None = None,
                      fiscal_year: int | None = None) -> tuple[list[dict], dict[str, dict], list[str]]:
    hand = HAND_ITEMS[statement]
    items = items if items is not None else hand
    rows = read_statement(chunks, statement, fiscal_year)
    facts, unknown, conflicts = map_rows(rows, doc_id, statement, items, set(hand))
    if statement == "income_statement":
        facts = normalize_signs(facts)
    return facts, unknown, conflicts


def extract_income_statement(chunks: list[dict], doc_id: str, items: dict[str, str] | None = None) -> list[dict]:
    return extract_statement(chunks, doc_id, "income_statement", items)[0]


def extract_cash_flow(chunks: list[dict], doc_id: str, items: dict[str, str] | None = None) -> list[dict]:
    return extract_statement(chunks, doc_id, "cash_flow", items)[0]


# 부호를 정하는 검산: (항목, 결과, [(부호, 항목)...]). 이 항목을 뒤집어야만 맞으면 뒤집는다.
# 라벨로 추측하지 않는다: 'Provision for (benefit from) income taxes'처럼 정말 음수(환급)인 해도 있다.
# 저장 규칙: 세금, 이자 = 비용이면 양수 (AMAT 방식). 비지배지분 = 그 몫의 이익이면 양수
SIGN_RULES = [
    ("tax_provision", "net_income", [(1, "pretax_income"), (-1, "tax_provision")]),
    # Valero: 'Interest and debt expense' (556) -> 556
    ("interest_expense", "pretax_income", [(1, "operating_income"), (-1, "interest_expense"), (1, "other_income_net")]),
    ("noncontrolling_interests", "net_income_attributable", [(1, "net_income"), (-1, "noncontrolling_interests")]),
]


def normalize_signs(facts: list[dict], tolerance: float = 1.0) -> list[dict]:
    v = {(f["item"], col(f)): f for f in facts}
    for item, total, parts in SIGN_RULES:
        for period in {p for (i, p) in v if i == item}:
            needed = [total] + [i for _, i in parts if i != item]
            optional = {"other_income_net"}
            if any((i, period) not in v and i not in optional for i in needed):
                continue

            def val(i):
                return v[(i, period)]["value"] if (i, period) in v else 0.0

            def computed():
                return sum(sign * val(i) for sign, i in parts)

            if abs(computed() - val(total)) > tolerance:
                v[(item, period)]["value"] = -v[(item, period)]["value"] + 0.0
                if abs(computed() - val(total)) > tolerance:  # 뒤집어도 안 맞으면 원래대로: 검산이 알린다
                    v[(item, period)]["value"] = -v[(item, period)]["value"] + 0.0
    return facts


def normalize_tax_sign(facts: list[dict], tolerance: float = 1.0) -> list[dict]:
    """예전 이름 (테스트가 쓴다)."""
    return normalize_signs(facts, tolerance)


# --- 검산 (합계 = 항목들의 합) ----------------------------------------------

OPEX = ["rd_e", "marketing_selling", "general_admin", "sg_a", "restructuring",
        "impairment", "depreciation_amortization", "other_operating_expenses"]
# (결과 항목, [(부호, 항목), ...]): 결과 = 부호를 붙인 항목들의 합
INCOME_STATEMENT_CHECKS = [
    ("gross_profit", [(1, "net_revenue"), (-1, "cost_of_products_sold")]),
    ("cost_of_products_sold", [(1, "cost_of_goods_sold_before_restructuring"),
                              (1, "restructuring_in_cost_of_goods_sold")]),
    ("cost_of_products_sold", [(1, "cost_components")]),  # Valero: 매출원가 안의 네 줄
    ("total_operating_expenses", [(1, i) for i in OPEX]),
    # 매출총이익 줄이 없는 회사도 검산할 수 있게 매출에서 바로 내려온다. AMAT, Lam에서도 성립한다
    ("operating_income", [(1, "net_revenue"), (-1, "cost_of_products_sold")] + [(-1, i) for i in OPEX]),
    ("pretax_income", [(1, "operating_income"), (-1, "interest_expense"), (1, "other_income_net")]),
    ("net_income", [(1, "pretax_income"), (-1, "tax_provision")]),
    ("net_income_attributable", [(1, "net_income"), (-1, "noncontrolling_interests")]),
]
# 없는 해(또는 그 회사)에는 행 자체가 없을 수 있다 -> 0으로 본다.
# 0으로 봐도 안전한 이유: 합계를 함께 검사하니까, 있어야 할 행이 빠지면 합계가 어긋나서 잡힌다
OPTIONAL = set(OPEX) | {"interest_expense", "restructuring_in_cost_of_goods_sold", "noncontrolling_interests"}
# 이 검산은 구성 항목이 하나도 없으면 건너뛴다 (AMAT는 매출원가를 한 줄로만 적는다)
SKIP_IF_NO_PARTS = {"cost_of_products_sold"}
# 이 검산은 결과 줄이 없으면 건너뛴다 (Valero에는 매출총이익, 영업비용 합계 줄이 없다)
SKIP_IF_NO_TOTAL = {"gross_profit", "total_operating_expenses", "net_income_attributable"}


def check_cross_statement(facts: list[dict], tolerance: float = 1.0) -> list[str]:
    """손익계산서와 현금흐름표의 순이익이 같은가. 다르면 둘 중 하나를 잘못 읽은 것이다."""
    ni = {}
    for f in facts:
        if f["item"] == "net_income":
            ni.setdefault((f["doc_id"], col(f)), {})[f["statement"]] = f["value"]
    errors = []
    for (doc_id, c), by_stmt in sorted(ni.items()):
        if len(by_stmt) == 2 and abs(by_stmt["income_statement"] - by_stmt["cash_flow"]) > tolerance:
            errors.append(f"{doc_id} {col_name(c)} net_income: income statement {by_stmt['income_statement']:,.0f}"
                          f" vs cash flow {by_stmt['cash_flow']:,.0f}")
    return errors


def check_income_statement(facts: list[dict], tolerance: float = 1.0) -> list[str]:
    """검산이 틀린 곳을 문자열 목록으로. 반올림 때문에 1(백만 달러)까지는 허용한다."""
    facts = [f for f in facts if f.get("statement", "income_statement") == "income_statement"]
    values = {(f["doc_id"], col(f), f["item"]): f["value"] for f in facts}
    errors = []
    for doc_id, period in sorted({(f["doc_id"], col(f)) for f in facts}):  # period = 열 (연도, 개월 수)
        components = [v for (d, p, i), v in values.items() if d == doc_id and p == period
                      and i.startswith("cost_component_")]

        def has(item):
            return bool(components) if item == "cost_components" else (doc_id, period, item) in values

        def get(item):
            if item == "cost_components":
                return sum(components) if components else None
            if (doc_id, period, item) in values:
                return values[(doc_id, period, item)]
            return 0.0 if item in OPTIONAL else None

        for total, parts in INCOME_STATEMENT_CHECKS:
            if total in SKIP_IF_NO_PARTS and not any(has(i) for _, i in parts):
                continue
            if total in SKIP_IF_NO_TOTAL and not has(total):
                continue
            expected = get(total)
            part_values = [get(item) for _, item in parts]
            if expected is None or None in part_values:
                missing = [i for i in [total] + [p for _, p in parts] if get(i) is None]
                errors.append(f"{doc_id} {col_name(period)} {total}: missing {', '.join(missing)}")
                continue
            computed = sum(sign * v for (sign, _), v in zip(parts, part_values))
            # 반올림한 숫자를 여러 개 더하면 오차도 쌓인다: 항목이 많은 검산은 조금 더 허용한다
            allowed = max(tolerance, tolerance * len(parts) / 2)
            if abs(computed - expected) > allowed:
                errors.append(f"{doc_id} {col_name(period)} {total}: reported {expected:,.0f} vs computed {computed:,.0f}")
    return errors


# --- 저장 ---------------------------------------------------------------------

# period = 회계연도, months = 그 숫자가 덮는 기간 (12 = 1년, 3/6/9 = 10-Q의 분기·누적), period_end = 열의 결산일.
# 10-Q에는 같은 해가 두 번 나온다 ('3개월 2026', '9개월 2026'): 열쇠에 months가 없으면 하나가 조용히 사라진다
SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    doc_id     TEXT NOT NULL,
    statement  TEXT NOT NULL,
    item       TEXT NOT NULL,
    label      TEXT NOT NULL,
    period     INTEGER NOT NULL,
    months     INTEGER NOT NULL DEFAULT 12,
    period_end TEXT,
    value      REAL NOT NULL,
    unit       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    chunk_id   TEXT NOT NULL,
    PRIMARY KEY (doc_id, statement, item, period, months)
)
"""
COLUMNS = "doc_id, statement, item, label, period, months, period_end, value, unit, page, chunk_id"


def connect_facts(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """표가 없으면 만들고, 예전 모양(months 없음)이면 옮긴다.

    SQLite는 기본 키(PRIMARY KEY)를 ALTER로 못 바꾼다. 그래서 새 표를 만들어 옛 행을 복사하고 바꿔 끼운다.
    옛 행은 모두 10-K의 1년 숫자라서 months = 12다. 한 트랜잭션: 중간에 실패하면 옛 표가 그대로 남는다.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(facts)")}
    if columns and "months" not in columns:
        with conn:
            conn.execute("ALTER TABLE facts RENAME TO facts_v1")
            conn.execute(SCHEMA)
            conn.execute(f"INSERT INTO facts ({COLUMNS}) SELECT doc_id, statement, item, label, period, 12, NULL,"
                         " value, unit, page, chunk_id FROM facts_v1")
            conn.execute("DROP TABLE facts_v1")
    conn.execute(SCHEMA)
    return conn


def save(facts: list[dict], db_path: Path = DB_PATH) -> None:
    rows = [{**f, "months": f.get("months") or 12, "period_end": f.get("period_end")} for f in facts]
    with closing(connect_facts(db_path)) as conn, conn:
        # 같은 문서를 다시 추출하면 덮어쓴다 (INSERT OR REPLACE). 칸 이름을 적는다: 칸이 늘어도 깨지지 않게
        conn.executemany(
            f"INSERT OR REPLACE INTO facts ({COLUMNS}) VALUES "
            "(:doc_id, :statement, :item, :label, :period, :months, :period_end, :value, :unit, :page, :chunk_id)",
            rows,
        )


def replace_facts(doc_id: str, facts: list[dict], db_path: Path = DB_PATH) -> None:
    """업로드 파이프라인용: 이 문서의 숫자를 지우고 다시 넣는다 (INSERT OR REPLACE만으로는 옛 행이 남는다)."""
    with closing(connect_facts(db_path)) as conn, conn:
        conn.execute("DELETE FROM facts WHERE doc_id = ?", (doc_id,))
    if facts:
        save(facts, db_path)


# 이 항목이 없으면 '조용한 누락'이다: 검산은 있는 숫자끼리만 맞춰 보므로, 통째로 빠진 표는 못 잡는다
REQUIRED = {
    "income_statement": ["net_revenue", "operating_income", "pretax_income", "tax_provision", "net_income",
                         "eps_diluted", "shares_diluted"],
    "cash_flow": ["net_income", "operating_cash_flow", "capital_expenditures", "share_repurchases"],
}


def check_coverage(facts: list[dict]) -> list[str]:
    """꼭 있어야 할 항목이 가장 최근 두 해에 있는가 (브리지와 대시보드가 두 해를 비교한다)."""
    gaps = []
    for statement, items in REQUIRED.items():
        mine = [f for f in facts if f["statement"] == statement]
        if not mine:
            gaps.append(f"{statement.replace('_', ' ')} not found")
            continue
        # 기간 길이마다 가장 최근 두 해 (10-K: 12개월, 10-Q: 3개월과 9개월. 10-Q 현금흐름표는 누적만 있다)
        columns = []
        for months in sorted({col(f)[1] for f in mine}):
            columns += sorted({col(f) for f in mine if col(f)[1] == months})[-2:]
        have = {(f["item"], col(f)) for f in mine}
        missing = [f"{i} {col_name(c)}" for i in items for c in columns if (i, c) not in have]
        if missing:
            gaps.append(f"{statement.replace('_', ' ')} missing {', '.join(missing)}")
    return gaps


# --- 처음 보는 라벨: LLM 매핑 (Phase 10-1b, decision 043) ------------------------------------
# LLM은 '이 라벨은 어느 키인가'만 답한다. 숫자는 코드가 표에서 읽고, 받아들일지는 검산이 정한다.
# 받아들인 매핑은 파일에 남는다: 다음 문서부터는 LLM 없이 같은 라벨을 읽고, 사람이 열어 볼 수 있다
LABEL_MAP_PATH = LABEL_MAP
STATEMENTS = ("income_statement", "cash_flow")


def load_label_map(path: Path = LABEL_MAP_PATH) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {s: {} for s in STATEMENTS}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {s: dict(data.get(s, {})) for s in STATEMENTS}


def save_label_map(learned: dict[str, dict[str, str]], path: Path = LABEL_MAP_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {s: dict(sorted(learned.get(s, {}).items())) for s in STATEMENTS}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def extract_all(chunks: list[dict], doc_id: str, learned: dict[str, dict[str, str]], fiscal_year: int | None = None):
    """두 재무제표를 읽는다. 사람의 사전이 먼저, 그다음 배운 매핑. (facts, {재무제표: 모르는 행}, 충돌)."""
    facts, unknown, conflicts = [], {}, []
    for statement in STATEMENTS:
        items = {**learned.get(statement, {}), **HAND_ITEMS[statement]}
        f, u, c = extract_statement(chunks, doc_id, statement, items, fiscal_year)
        facts += f
        unknown[statement] = u
        conflicts += c
    return facts, unknown, conflicts


def evaluate(facts: list[dict], conflicts: list[str] = ()) -> tuple[list[str], list[str]]:
    """(검산 오류, 빠진 항목)."""
    gaps = check_coverage(facts)
    if not any(f["statement"] == "income_statement" for f in facts):
        return ["income statement not found"], gaps
    return list(conflicts) + check_income_statement(facts) + check_cross_statement(facts), gaps


def screen(proposals: dict[str, dict[str, str | None]]) -> tuple[dict, list[str]]:
    """LLM의 제안 중 받아들일 수 있는 것만. (받은 매핑, 거절 사유).

    - 그 재무제표의 키 목록에 있는 키만
    - 라벨에 그 키다운 단어가 있어야 한다 (KEY_HINTS). 검산이 못 잡는 맞바꿈을 막는다
    - 한 키에 라벨 두 개는 안 된다 (cost_component만 예외)
    """
    accepted, rejected = {s: {} for s in STATEMENTS}, []
    for statement, mapping in proposals.items():
        by_key: dict[str, list[str]] = {}
        for label, key in mapping.items():
            if key is None:
                continue
            if key not in CANONICAL[statement]:
                rejected.append(f"{label} -> {key}: not a {statement} key")
            elif not hint_ok(key, label):
                rejected.append(f"{label} -> {key}: label does not look like {key}")
            else:
                by_key.setdefault(key, []).append(label)
        for key, labels in by_key.items():
            if len(labels) > 1 and key not in MULTI:
                rejected += [f"{label} -> {key}: {len(labels)} labels for one key" for label in labels]
                continue
            for label in labels:
                accepted[statement][label] = key
    return accepted, rejected


def extract_document(doc_id: str, chunks: list[dict], mapper=None, label_map_path: Path = LABEL_MAP_PATH,
                     fiscal_year: int | None = None) -> tuple[list[dict], list[str], list[str]]:
    """손익계산서와 현금흐름표를 뽑고 검사한다. (숫자들, 검산 오류, 빠진 항목).

    검산 오류 = 숫자가 틀렸다 -> 저장하지 않는다. 빠진 항목 = 있는 숫자는 맞다 -> 저장하고 경고한다.
    mapper(statement, rows, keys) -> {라벨: 키 또는 None}: 검사에 걸리고 모르는 라벨이 있을 때만 부른다.
    LLM 매핑은 검산과 빠진 항목 검사를 모두 통과해야 받아들이고, 그때만 label_map.json에 남긴다.
    """
    learned = load_label_map(label_map_path)
    facts, unknown, conflicts = extract_all(chunks, doc_id, learned, fiscal_year)
    errors, gaps = evaluate(facts, conflicts)
    if not (errors or gaps) or mapper is None or not any(unknown.values()):
        return facts, errors, gaps

    proposals = {s: mapper(s, rows, CANONICAL[s]) for s, rows in unknown.items() if rows}
    accepted, rejected = screen(proposals)
    for r in rejected:
        print(f"  [label_map] {doc_id} rejected {r}")
    if not any(accepted.values()):
        return facts, errors, gaps
    merged = {s: {**learned.get(s, {}), **accepted[s]} for s in STATEMENTS}
    new_facts, _, new_conflicts = extract_all(chunks, doc_id, merged, fiscal_year)
    new_errors, new_gaps = evaluate(new_facts, new_conflicts)
    if new_errors or new_gaps:
        why = (new_errors + new_gaps)[0]
        note = f"label mapping by LLM was not accepted ({why})"
        return facts, errors + [note] if errors else errors, gaps + [note] if not errors else gaps
    save_label_map(merged, label_map_path)
    for s in STATEMENTS:
        for label, key in accepted[s].items():
            print(f"  [label_map] {doc_id} learned {s}: '{label}' -> {key}")
    return new_facts, [], []


def load_chunks(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def stored_facts(doc_id: str, db_path: Path = DB_PATH) -> list[dict]:
    if not db_path.exists():
        return []
    with closing(connect_facts(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM facts WHERE doc_id = ?", (doc_id,))]


def compare_facts(old: list[dict], new: list[dict]) -> dict:
    """다시 추출하기 전에: 저장된 숫자와 새로 읽은 숫자가 같은가. 열쇠 = (재무제표, 항목, 연도, 개월 수)."""
    key = lambda f: (f["statement"], f["item"], f["period"], f.get("months") or 12)  # noqa: E731
    a, b = {key(f): f["value"] for f in old}, {key(f): f["value"] for f in new}
    changed = sorted(k for k in a.keys() & b.keys() if abs(a[k] - b[k]) > 1e-9)
    return {"same": len(a.keys() & b.keys()) - len(changed), "changed": [(k, a[k], b[k]) for k in changed],
            "gone": sorted(a.keys() - b.keys()), "new": sorted(b.keys() - a.keys())}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", action="append", required=True)
    parser.add_argument("--parser", default="llamaparse")
    parser.add_argument("--llm", action="store_true", help="map unknown labels with the LLM (label_map.py)")
    parser.add_argument("--compare", action="store_true",
                        help="only compare with the stored numbers; save nothing (check before re-extracting)")
    args = parser.parse_args()

    mapper = None
    if args.llm:
        from label_map import llm_mapper
        mapper = llm_mapper()

    for doc_id in args.doc:
        doc = get_doc(doc_id)
        chunks = load_chunks(chunks_path(doc, args.parser))
        facts, errors, gaps = extract_document(doc_id, chunks, mapper, fiscal_year=doc.get("fiscal_year"))
        for name in STATEMENTS:
            mine = [f for f in facts if f["statement"] == name]
            print(f"{doc_id} {name.replace('_', ' ')}: {len(mine)} facts, page {sorted({f['page'] for f in mine})}, "
                  f"columns {[col_name(c) for c in sorted({col(f) for f in mine})]}")
        for e in errors:
            print(f"  [check] {e}")
        print("checks: OK" if not errors else f"checks: {len(errors)} failed")
        print("coverage: " + ("OK" if not gaps else "; ".join(gaps)))
        if args.compare:
            d = compare_facts(stored_facts(doc_id), facts)
            print(f"compare with stored: same {d['same']}, changed {len(d['changed'])}, "
                  f"gone {len(d['gone'])}, new {len(d['new'])}")
            for k, before, after in d["changed"][:10]:
                print(f"  [changed] {k}: {before:,.2f} -> {after:,.2f}")
            for k in (d["gone"] + d["new"])[:10]:
                print(f"  [{'gone' if k in d['gone'] else 'new'}] {k}")
            continue
        if errors:  # 파이프라인과 같은 규칙: 검산이 틀린 숫자는 저장하지 않는다
            print(f"not saved: {doc_id}")
            continue
        replace_facts(doc_id, facts)
        print(f"saved {doc_id} to {DB_PATH}")


if __name__ == "__main__":
    main()