"""비교 화면의 API (Phase 10-5): 이벤트 흐름, 회사 확인, 화면용 출처. 에이전트와 하이라이트는 가짜로 바꾼다."""

import json
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "api"), str(ROOT / "backend" / "ingest")]

import auth_api  # noqa: E402
import compare  # noqa: E402
import store  # noqa: E402

REGISTRY = [
    {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025},
    {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "doc_type": "10-K", "fiscal_year": 2025},
]


class FakeMilvus:
    def __init__(self):
        self.asked = []

    def get(self, collection, ids, output_fields):
        self.asked.append(ids)
        return [{"chunk_id": i, "doc_id": i.split(":")[0], "page": 77, "text": "t", "heading": "h",
                 "locations": "[]", "doc_label": "FY2025 10-K"} for i in ids]


def fake_agent(question, ctx, llm, model, on_event):
    on_event({"type": "thinking", "step": 0})
    on_event({"type": "tool_started", "step": 1, "tool": "compare_metrics", "arguments": {}})
    on_event({"type": "tool_done", "step": 1, "tool": "compare_metrics", "ms": 3, "error": None, "repeated": False})
    return {"question": question, "status": "partial", "missing": "", "unavailable": ["Marathon Petroleum"],
            "notes": [], "stopped": None, "problems": [],
            "results": [{"companies": [{"company_id": "vlo", "metrics": [{"name": "net_margin", "value": 1.9,
                         "unit": "percent", "sources": [
                             {"item": "net_income_attributable", "value": 2348.0, "unit": "USD_millions",
                              "chunk_id": "vlo-10k-fy2025:c0239"},
                             {"item": "net_revenue", "value": 122687.0, "unit": "USD_millions",
                              "chunk_id": "vlo-10k-fy2025:c0239"}]}]}], "big": "x" * 10_000}],
            "trace": [{"step": 1, "tool": "compare_metrics"}], "cited_chunks": [],
            "sentences": [
                {"text": "Valero's net margin was 1.9%.", "citations": ["vlo-10k-fy2025:c0239"], "inferred": False},
                {"text": "Valero's FY2025 ended December 31, 2025.", "citations": ["vlo-10k-fy2025:document"],
                 "inferred": False},
                {"text": "Marathon Petroleum is not in this app.", "citations": ["registry"], "inferred": False},
            ]}


@pytest.fixture
def client():
    milvus = FakeMilvus()
    deps = SimpleNamespace(registry=REGISTRY, milvus=milvus, collection="c", llm=None, model="m")
    seen = {}
    compare.STATE.update({
        "deps": deps, "run_agent": fake_agent,
        "save": lambda kind, ids, question, out, user_id: seen.setdefault("saved", (kind, ids, question, out["status"],
                                                                                   user_id)) and 42,
        "context": lambda d, ids: seen.setdefault("ids", ids),
        "chunk_view": lambda row, text, d: {"kind": "chunk", "doc_id": row["doc_id"], "label": "FY2025 10-K p77",
                                            "page": row["page"], "heading": row["heading"], "highlights": [],
                                            "terms_from": text},
    })
    app = FastAPI()
    app.include_router(compare.router)
    # 회사 권한은 check_companies가 store로 확인한다: 테스트 DB에 공유 샘플로 넣어 둔다
    with closing(store.connect()) as conn:
        for cid in ("vlo", "lrcx"):
            store.add_company(conn, cid, cid)
    app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "is_admin": False}
    c = TestClient(app)
    c.seen, c.milvus = seen, milvus
    return c


def read_events(response) -> list[dict]:
    return [json.loads(line.removeprefix("data: ")) for line in response.text.split("\n\n") if line.strip()]


def test_stream_sends_progress_then_one_answer(client):
    r = client.post("/compare/stream", json={"question": "Compare Valero and Marathon", "company_ids": ["vlo", "vlo"]})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = read_events(r)
    assert [e["type"] for e in events] == ["start", "thinking", "tool_started", "tool_done", "answer"]
    assert events[0]["companies"] == ["vlo"] and client.seen["ids"] == ["vlo"]  # 중복은 뺀다
    answer = events[-1]["answer"]
    assert "results" not in answer  # 도구 결과 원문은 보내지 않는다
    assert answer["unavailable"] == ["Marathon Petroleum"]
    # 보낸 답을 서버가 저장하고 그 id를 같이 보낸다 (Phase 10-7)
    assert client.seen["saved"] == ("compare", ["vlo"], "Compare Valero and Marathon", "partial", 1)
    assert answer["answer_id"] == 42


def test_sources_for_chunks_cover_pages_and_the_registry(client):
    events = read_events(client.post("/compare/stream", json={"question": "Compare", "company_ids": ["vlo"]}))
    sources = events[-1]["answer"]["sources"]
    # 문장의 숫자(1.9%는 PDF에 없다) + 계산의 재료가 된 숫자들로 칠한다
    assert sources["vlo-10k-fy2025:c0239"]["terms_from"] == "Valero's net margin was 1.9%. 2,348 122,687"
    assert sources["vlo-10k-fy2025:document"] == {"kind": "document", "doc_id": "vlo-10k-fy2025",
                                                  "label": "FY2025 10-K cover", "page": 1, "heading": "Cover page",
                                                  "highlights": []}
    assert sources["registry"]["kind"] == "registry"
    assert client.milvus.asked == [["vlo-10k-fy2025:c0239"]]  # 표지와 registry는 Milvus에 묻지 않는다


def test_unknown_company_is_rejected_before_the_agent_runs(client):
    r = client.post("/compare/stream", json={"question": "Compare", "company_ids": ["vlo", "mpc"]})
    assert r.status_code == 400 and "mpc" in r.json()["detail"]
    assert "ids" not in client.seen


def test_too_many_companies(client):
    r = client.post("/compare/stream", json={"question": "Compare", "company_ids": ["a1", "b1", "c1", "d1", "e1", "f1"]})
    assert r.status_code == 422


def test_agent_failure_becomes_an_error_event(client):
    def broken(*args, **kwargs):
        raise RuntimeError("OpenAI is down")
    compare.STATE["run_agent"] = broken
    events = read_events(client.post("/compare/stream", json={"question": "Compare", "company_ids": ["lrcx"]}))
    assert events[-1] == {"type": "error", "message": "RuntimeError: OpenAI is down"}


def test_numbers_by_chunk_reads_metric_sources_and_bridge_drivers():
    results = [
        {"unit": "USD_thousands", "drivers": [{"item": "net_revenue", "prior": 14905386, "current": 18435591,
                                               "contribution": 3530205, "chunk_id": "lrcx:c0169"}]},
        {"metrics": [{"name": "eps_diluted", "value": 4.15, "unit": "USD_per_share",
                      "sources": [{"value": 4.15, "unit": "USD_per_share", "chunk_id": "lrcx:c0170"}]}]},
    ]
    assert compare.numbers_by_chunk(results) == {"lrcx:c0169": ["14,905,386", "18,435,591"], "lrcx:c0170": ["4.15"]}