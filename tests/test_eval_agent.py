"""에이전트 평가의 채점 (Phase 10-4). 채점이 틀리면 평가 숫자가 거짓말을 한다: 채점 규칙부터 시험한다."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "evals"), str(ROOT / "backend" / "agent")]

import eval_agent as ev  # noqa: E402
from test_loop import ctx  # noqa: E402,F401  (fixture: Valero와 Lam의 진짜 추출 숫자)

Q = {"id": "c02", "numbers": ["29.4%", "4.2%"], "must_mention": [r"month|fiscal years? end"],
     "status": ["answered"], "tools": {"required": ["compare_metrics"], "forbidden": []}}


def out(*texts, status="answered", tools=("compare_metrics",), problems=(), missing=""):
    return {"sentences": [{"text": t, "citations": [], "inferred": False} for t in texts], "status": status,
            "missing": missing, "problems": list(problems), "stopped": None,
            "trace": [{"step": i + 1, "tool": t, "error": None} for i, t in enumerate(tools)]}


def test_correct_answer_passes_with_rounding():
    r = ev.score(Q, out("Lam's FCF margin was 29.4% vs Valero's 4.2%.", "Their fiscal years end six months apart."))
    assert r["correct"] and r["tools_ok"] and r["checks_ok"]


def test_less_precise_numbers_still_count():
    assert ev.has_number([("$5.1 billion", 5.1e9, 0.1e9)], "$5.11 billion")
    assert ev.has_number([("$5,107 million", 5107e6, 1e6)], "$5.11 billion")
    assert not ev.has_number([("$5.3 billion", 5.3e9, 0.1e9)], "$5.11 billion")


def test_each_failure_is_named():
    r = ev.score(Q, out("Lam's FCF margin was 29.4%.", status="partial", tools=("get_metrics", "get_metrics"),
                        problems=["sentence 1: no citation"]))
    assert not r["correct"] and r["missing_numbers"] == ["4.2%"] and r["missing_mentions"] == [Q["must_mention"][0]]
    assert not r["status_ok"] and not r["tools_ok"] and not r["checks_ok"] and r["steps"] == 2


def test_forbidden_tool_fails_tool_selection():
    q = {**Q, "tools": {"required": [], "forbidden": ["search_filing"]}}
    assert not ev.score(q, out("29.4% 4.2% months", tools=("compare_metrics", "search_filing")))["tools_ok"]


def test_summary_counts_instability():
    runs = {"a": [ev.score(Q, out("29.4% 4.2% month")), ev.score(Q, out("29.4% 4.2% month", status="partial"))],
            "b": [ev.score(Q, out("29.4% 4.2% month"))] * 2}
    s = ev.summarize(runs)
    assert s["overall"]["correct"] == pytest.approx((0.5 + 1) / 2)
    assert s["overall"]["unstable_status"] == ["a"] and s["overall"]["unstable_tools"] == []


def test_gold_numbers_come_from_the_tools(ctx):  # noqa: F811
    """Valero와 Lam만 나오는 질문의 정답을 진짜 추출 숫자로 확인한다 (AMAT는 서버의 validate로)."""
    qs = [q for q in ev.load_questions() if set(q["companies"]) <= {"vlo", "lrcx"} and not q.get("requires")]
    assert {q["id"] for q in qs} >= {"s01", "s03", "c02", "w01", "w02", "t01", "t04"}
    assert ev.validate(qs, ctx) == []


def test_validate_catches_a_wrong_gold_number(ctx):  # noqa: F811
    q = {**ev.load_questions(only=["s01"])[0], "numbers": ["$5.31 billion"]}
    assert ev.validate([q], ctx) == ["s01: gold number $5.31 billion is not in the gold tool results"]


def test_question_file_is_well_formed():
    qs = ev.load_questions()
    assert len(qs) == 17 and len({q["id"] for q in qs}) == 17
    assert {q["category"] for q in qs} == {"single", "compare", "why", "trap"}
    for q in qs:
        for g in q["numbers"]:
            ev.gold_value(g)  # 숫자 하나로 읽혀야 한다
        assert set(q["status"]) <= {"answered", "partial", "no_evidence"}