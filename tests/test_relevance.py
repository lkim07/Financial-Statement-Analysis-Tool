"""Off-topic gate (backend/rag/relevance.py): refuse non-filing questions before any LLM call."""

import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "rag"))
import relevance  # noqa: E402


class Vec:
    def tolist(self):
        return [[1.0, 0.0]]


class FakeEmbedder:
    def encode(self, texts, normalize_embeddings=True):
        return Vec()


class FakeMilvus:
    """회사마다 가장 가까운 청크의 유사도를 정해 둔다."""
    def __init__(self, scores):
        self.scores, self.filters = scores, []

    def search(self, collection, data, limit, output_fields, filter):
        self.filters.append(filter)
        company = filter.split('company_id == "')[1].split('"')[0]
        return [[{"distance": self.scores[company]}]] if company in self.scores else [[]]


def deps(scores):
    return SimpleNamespace(embedder=FakeEmbedder(), milvus=FakeMilvus(scores), collection="c", registry=[])


def test_gate_uses_the_closest_chunk_of_the_chosen_companies():
    d = deps({"vlo": 0.31, "lrcx": 0.72})
    assert relevance.off_topic("Write a Python script", d, ["vlo"], threshold=0.5) == (True, 0.31)
    assert relevance.off_topic("Compare margins", d, ["vlo", "lrcx"], threshold=0.5) == (False, 0.72)
    assert all('section == "body"' in f for f in d.milvus.filters)  # 첨부 서류가 아니라 본문과 비교한다


def test_gate_is_off_when_not_calibrated_or_without_a_model():
    assert relevance.off_topic("anything", deps({"vlo": 0.0}), ["vlo"], threshold=0) == (False, 1.0)
    no_model = SimpleNamespace(embedder=None, milvus=None, collection="c")
    assert relevance.off_topic("anything", no_model, ["vlo"], threshold=0.5) == (False, 1.0)


def test_refusal_explains_what_the_tool_answers():
    r = relevance.refusal(["Valero"], 0.3123)
    assert "Valero" in r["message"] and r["reason"] == "off_topic" and r["relevance"] == 0.312


def test_off_topic_ask_never_reaches_the_llm_or_the_quota(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("argon2")
    from fastapi.testclient import TestClient

    import auth_api
    import main
    import quotas
    import store
    import uploads

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    with closing(store.connect()) as c:
        store.add_company(c, "vlo", "Valero")
    monkeypatch.setattr(relevance, "RELEVANCE_MIN", 0.5)
    fake = deps({"vlo": 0.2})
    fake.registry = [{"company_id": "vlo", "company": "Valero"}]
    fake.pdfs = {}  # 서버가 꺼질 때 열린 PDF를 닫는다 (main.lifespan)
    main.STATE["deps"] = fake
    uploads.WORKER.update(worker=object(), on_change=lambda: None)
    called = []
    monkeypatch.setattr(main, "ask", lambda *a, **k: called.append(1))
    main.app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "plan": "free", "is_admin": False}
    try:
        with TestClient(main.app) as client:
            r = client.post("/ask", json={"question": "Write a Python function to sort a list", "company_id": "vlo"})
        assert r.status_code == 422 and r.json()["detail"]["reason"] == "off_topic"
        assert "Valero" in r.json()["detail"]["message"]
        assert called == []  # LLM(ask)까지 가지 않았다
        with closing(quotas.connect()) as c:
            assert quotas.used(c, 1, "question") == 0  # 한도도 쓰지 않았다
    finally:
        main.app.dependency_overrides.clear()
        main.STATE.clear()
        uploads.WORKER.update(worker=None, on_change=None)
