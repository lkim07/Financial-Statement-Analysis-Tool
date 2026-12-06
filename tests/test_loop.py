"""에이전트 루프 (Phase 10-3). 진짜 LLM 대신 각본대로 답하는 가짜 LLM: 루프의 규칙만 시험한다.

- 도구 호출 -> 실행 -> 결과를 previous_response_id로 이어서 보낸다
- 같은 호출은 다시 실행하지 않는다
- 단계 상한, 시간 예산에 걸리면 도구를 끄고 답하게 한다 (partial)
- 인용과 숫자를 코드로 확인한다
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "agent"))

import extract  # noqa: E402
import test_extract_lam as lam  # noqa: E402
import test_tools  # noqa: E402
import test_valero as vlo  # noqa: E402
from loop import AgentAnswer, Sentence, numbers_in, run_agent  # noqa: E402
from tools import Context  # noqa: E402


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    label_map = tmp_path_factory.mktemp("lm") / "label_map.json"
    v, _, _ = extract.extract_document(vlo.DOC, vlo.CHUNKS, vlo.fake_mapper(vlo.TRUTH), label_map_path=label_map)
    cf = [{**lam.chunk(i, t, page=pg), "heading": "(in thousands)"}
          for i, t, pg in [(178, lam.C178, 41), (179, lam.C179, 41), (180, lam.C180, 42)]]
    l, _, _ = extract.extract_document("lrcx-10k-fy2025", lam.CHUNKS + cf)
    facts = {"vlo-10k-fy2025": v, "lrcx-10k-fy2025": l}
    return Context(documents=test_tools.DOCS, load_facts=lambda d: facts.get(d, []),
                   search=test_tools.fake_search([]))


def call(name, args, call_id):
    return SimpleNamespace(type="function_call", name=name, arguments=json.dumps(args), call_id=call_id)


def say(*sentences, status="answered", missing=""):
    answer = AgentAnswer(status=status, missing=missing,
                         sentences=[Sentence(text=t, citations=c, inferred=i) for t, c, i in sentences])
    return SimpleNamespace(type="message"), answer


class FakeLLM:
    """각본: 응답 목록을 차례로 돌려준다. 응답 = 도구 호출 목록 또는 say(...)의 최종 답."""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.responses = SimpleNamespace(parse=self.parse)

    def parse(self, **kwargs):
        self.requests.append(kwargs)
        n = len(self.requests)
        step = self.script.pop(0)
        if isinstance(step, tuple):  # 최종 답
            return SimpleNamespace(id=f"resp_{n}", output=[step[0]], output_parsed=step[1])
        return SimpleNamespace(id=f"resp_{n}", output=step, output_parsed=None)


COMPARE = {"company_ids": ["vlo", "lrcx"], "metrics": ["net_margin"]}
VLO_IS = "vlo-10k-fy2025:c0239"
LAM_IS = "lrcx-10k-fy2025:c0170"  # 테스트 청크에서는 매출 행도 이 청크에 있다 (머리 행이 반복된다)


def test_tool_call_then_answer(ctx):
    llm = FakeLLM([
        [call("compare_metrics", COMPARE, "call_1")],
        say(("Lam's FY2025 net margin was 29.1%, Valero's 1.9%.", [LAM_IS, VLO_IS], False),
            ("Their fiscal years end 6 months apart.", [VLO_IS], False)),
    ])
    out = run_agent("Who is more profitable?", ctx, llm, "m")
    assert out["status"] == "answered" and out["stopped"] is None
    assert [t["tool"] for t in out["trace"]] == ["compare_metrics"]
    assert out["problems"] == []
    # 두 번째 요청: 도구 결과만, 앞 응답에 이어서
    second = llm.requests[1]
    assert second["previous_response_id"] == "resp_1"
    assert second["input"][0]["call_id"] == "call_1"
    assert json.loads(second["input"][0]["output"])["max_offset_months"] == 6
    assert {t["name"] for t in llm.requests[0]["tools"]} >= {"compare_metrics", "explain_change"}


def test_repeated_call_is_not_run_again(ctx):
    llm = FakeLLM([
        [call("explain_change", {"company_id": "vlo", "fiscal_year": None}, "a")],
        [call("explain_change", {"fiscal_year": None, "company_id": "vlo"}, "b")],  # 순서만 다른 같은 입력
        say(("Valero's net income fell by 422.", [VLO_IS], False)),
    ])
    out = run_agent("Why did Valero's profit fall?", ctx, llm, "m")
    assert [t["repeated"] for t in out["trace"]] == [False, True]
    assert "already called" in json.loads(llm.requests[2]["input"][0]["output"])["note"]
    assert len(out["results"]) == 1  # 도구는 한 번만 실행됐다
    assert out["problems"] == []


def test_step_limit_turns_tools_off_and_marks_partial(ctx):
    loops = [[call("search_filing", {"company_id": "vlo", "query": f"margin {i}"}, f"c{i}")] for i in range(3)]
    llm = FakeLLM(loops + [say(("Refining margin decreased.", ["vlo:c0100"], False))])
    out = run_agent("Why?", ctx, llm, "m", max_steps=3)
    final = llm.requests[-1]
    assert final["tool_choice"] == "none" and "Stop calling tools" in final["instructions"]
    assert out["stopped"] == "stopped after 3 tool steps"
    assert out["status"] == "partial" and out["missing"] == "stopped after 3 tool steps"  # answered라고 해도
    assert len(llm.requests) == 4


def test_time_budget(ctx):
    ticks = iter(range(0, 1000, 40))  # 부를 때마다 40초가 흐른다
    llm = FakeLLM([[call("list_companies", {}, "x")], say(("Three companies are available.", [], True))])
    out = run_agent("What companies?", ctx, llm, "m", time_budget=60, clock=lambda: next(ticks))
    assert out["stopped"] == "stopped after 60 seconds"


def test_number_not_in_tool_results_is_flagged(ctx):
    llm = FakeLLM([
        [call("compare_metrics", COMPARE, "c")],
        say(("Valero's net margin was 1.9% on revenue of $122.69 billion.", [VLO_IS], False),  # 단위를 바꿔 적음: OK
            ("Lam's net margin was 31.2%.", [LAM_IS], False),  # 도구는 29.1이라고 했다
            ("Lam's margin is 27.2 points higher.", [LAM_IS, VLO_IS], True)),  # 스스로 계산했다고 밝힘: 검사 안 함
    ])
    out = run_agent("Compare margins", ctx, llm, "m")
    assert out["problems"] == ["sentence 2: 31.2% is not in any tool result"]


def test_citation_must_come_from_a_tool_result(ctx):
    llm = FakeLLM([
        [call("get_metrics", {"company_id": "vlo", "metrics": ["revenue"], "fiscal_year": None}, "c")],
        say(("Valero's FY2025 revenue was $122.69B.", ["vlo-10k-fy2025:c9999"], False),
            ("It is a refiner.", [], False)),
    ])
    out = run_agent("Valero revenue?", ctx, llm, "m")
    assert out["problems"] == ["sentence 1: cites 'vlo-10k-fy2025:c9999', which no tool returned",
                               "sentence 2: no citation"]


def test_no_structured_answer_becomes_no_evidence(ctx):
    llm = FakeLLM([(SimpleNamespace(type="refusal"), None)])
    out = run_agent("?", ctx, llm, "m")
    assert out["status"] == "no_evidence" and out["sentences"] == []


def test_numbers_in_reads_units_and_skips_years_and_dates():
    assert numbers_in("In FY2025 revenue was $122.69 billion, up 4.4% from 2024 (3 segments).") == [
        ("$122.69 billion", 122.69e9, pytest.approx(0.01e9)), ("4.4%", 4.4, pytest.approx(0.1))]
    assert [n[:2] for n in numbers_in("Net income fell from 2,770 to 2,348 million.")] == [
        ("2,770", 2770.0), ("2,348 million", 2348e6)]
    assert numbers_in("Lam's FY2025 ended June 29, 2025, and Valero's December 31, 2025.") == []


def test_rounded_and_text_numbers_count_as_grounded(ctx):
    """실제 실행에서 나온 거짓 경보: 검색 결과 글의 숫자, 반올림해서 적은 숫자."""
    llm = FakeLLM([
        [call("explain_change", {"company_id": "vlo", "fiscal_year": 2025}, "a")],
        [call("search_filing", {"company_id": "vlo", "query": "why"}, "b")],
        say(("The asset impairment loss of $1.1 billion weighed on results.", [VLO_IS], False),  # 1,131 백만
            ("Revenue fell $7.2 billion.", [VLO_IS], False),  # 7,194 백만
            ("Operating income fell by $574 million.", ["vlo:c0100"], False),  # 검색 결과 글에 있다
            ("Renewable Diesel fell $663 million.", ["vlo:c0100"], False)),  # 어디에도 없다
    ])
    ctx.search, original = (lambda c, q, k: [{"doc_id": "vlo-10k-fy2025", "page": 40, "chunk_id": "vlo:c0100",
                                              "heading": "Results", "text": "Operating income decreased $574 million."}]
                            ), ctx.search
    try:
        out = run_agent("Why?", ctx, llm, "m")
    finally:
        ctx.search = original
    assert out["problems"] == ["sentence 4: $663 million is not in any tool result"]


def test_not_reported_and_period_end_are_citable(ctx):
    llm = FakeLLM([
        [call("compare_metrics", {"company_ids": ["lrcx", "vlo"], "metrics": ["rd_intensity"]}, "a")],
        say(("Valero does not report R&D.", [VLO_IS], False),
            ("Valero's FY2025 ended December 31, 2025.", ["vlo-10k-fy2025:document"], False)),
    ])
    out = run_agent("R&D?", ctx, llm, "m")
    assert out["problems"] == []
    vlo_block = json.loads(llm.requests[1]["input"][0]["output"])["companies"][1]
    assert vlo_block["metrics"][0]["checked"][0]["chunk_id"].startswith("vlo-10k-fy2025:")