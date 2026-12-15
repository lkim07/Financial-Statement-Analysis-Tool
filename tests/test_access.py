"""Who may see and change which folder (Phase 11-3 step 3, docs/design/auth.md).

Two users and a shared sample folder:
- private folders: only the owner sees them; everyone else gets 404, even the admin
- shared samples (owner_id NULL): everyone signed in reads them; only the admin changes them
- only the admin shares a folder as a sample (and takes it back)
"""

from contextlib import closing

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import auth_api  # noqa: E402
import compare  # noqa: E402
import main  # noqa: E402
import store  # noqa: E402
import uploads  # noqa: E402
from service import Deps  # noqa: E402

ALICE = {"id": 1, "email": "alice@example.com", "name": None, "plan": "free", "is_admin": False}
BOB = {"id": 2, "email": "bob@example.com", "name": None, "plan": "free", "is_admin": False}
ADMIN = {"id": 9, "email": "admin@example.com", "name": None, "plan": "unlimited", "is_admin": True}

REGISTRY = [
    {"doc_id": "u1-acme-10k-fy2025", "company_id": "u1-acme", "doc_type": "10-K", "fiscal_year": 2025,
     "file": "uploads/u1-acme/u1-acme-10k-fy2025.pdf", "company": "Acme"},
    {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025,
     "file": "uploads/vlo/vlo-10k-fy2025.pdf", "company": "Valero"},
]


class FakeWorker:
    def __init__(self):
        self.jobs = []

    def submit(self, doc_id):
        self.jobs.append(doc_id)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    with closing(store.connect()) as c:
        store.add_company(c, "u1-acme", "Acme", owner_id=ALICE["id"])  # Alice의 비공개 폴더
        store.add_company(c, "vlo", "Valero")  # 공유 샘플
        for d in REGISTRY:
            store.add_document(c, {**d, "sha256": d["doc_id"][:8].ljust(64, "0")}, status="ready")
    main.STATE["deps"] = Deps(embedder=None, milvus=None, llm=None, model="m", router_model="m",
                              collection="test", registry=REGISTRY)
    uploads.WORKER.update(worker=FakeWorker(), on_change=lambda: None)
    monkeypatch.setattr(main, "ask", lambda question, deps, **kw: {"status": "answered", "sentences": [], "sources": {}})
    who = {"user": ALICE}
    main.app.dependency_overrides[auth_api.current_user] = lambda: who["user"]
    with TestClient(main.app) as c:
        c.who = who
        yield c
    main.app.dependency_overrides.clear()
    main.STATE.clear()
    uploads.WORKER.update(worker=None, on_change=None)


def as_user(client, user):
    client.who["user"] = user
    return client


def folder_ids(client):
    return [c["company_id"] for c in client.get("/companies").json()]


def test_owner_sees_and_changes_their_folder(client):
    as_user(client, ALICE)
    assert folder_ids(client) == ["u1-acme", "vlo"]
    assert client.get("/companies/u1-acme/documents").status_code == 200
    assert client.patch("/companies/u1-acme", json={"name": "Acme Corp"}).status_code == 200
    assert client.post("/ask", json={"question": "Why?", "company_id": "u1-acme"}).status_code == 200


def test_other_users_get_404_everywhere(client):
    """Bob은 Alice의 폴더가 있는지조차 알 수 없다: 보기, 바꾸기, 질문, 비교, 피드백, 옮기기 모두 404 (비교는 400)."""
    as_user(client, BOB)
    assert folder_ids(client) == ["vlo"]
    doc = "u1-acme-10k-fy2025"
    checks = {
        "documents": client.get("/companies/u1-acme/documents"),
        "rename": client.patch("/companies/u1-acme", json={"name": "Mine now"}),
        "delete folder": client.delete("/companies/u1-acme"),
        "upload": client.post("/companies/u1-acme/documents", files={"file": ("x.pdf", b"%PDF-1.7", "application/pdf")}),
        "status": client.get(f"/documents/{doc}"),
        "retry": client.post(f"/documents/{doc}/retry"),
        "delete document": client.delete(f"/documents/{doc}"),
        "pdf": client.get(f"/docs/{doc}/pdf"),
        "summary": client.get(f"/reports/{doc}/summary"),
        "ask": client.post("/ask", json={"question": "Why?", "company_id": "u1-acme"}),
        "feedback": client.post("/feedback", json={"kind": "answer", "message": "wrong", "doc_id": doc}),
        "move": client.post(f"/documents/{doc}/move", json={"company_id": "vlo"}),
    }
    assert {k: r.status_code for k, r in checks.items()} == {k: 404 for k in checks}
    assert "u1-acme" not in client.get("/docs/list").text
    with closing(store.connect()) as c:
        assert store.get_company(c, "u1-acme")["name"] == "Acme"  # 아무것도 바뀌지 않았다
        assert store.get_document(c, doc)["status"] == "ready"


def test_compare_refuses_companies_the_user_cannot_see(client):
    with pytest.raises(HTTPException) as e:
        compare.check_companies(main.STATE["deps"], ["vlo", "u1-acme"], BOB)
    assert e.value.status_code == 400 and "u1-acme" in e.value.detail
    assert compare.check_companies(main.STATE["deps"], ["vlo", "u1-acme"], ALICE) == ["vlo", "u1-acme"]


def test_shared_samples_are_read_only_for_users(client):
    as_user(client, BOB)
    vlo = next(c for c in client.get("/companies").json() if c["company_id"] == "vlo")
    assert vlo["shared"] is True and vlo["read_only"] is True
    assert client.get("/companies/vlo/documents").status_code == 200
    assert client.post("/ask", json={"question": "Why?", "company_id": "vlo"}).status_code == 200
    assert client.patch("/companies/vlo", json={"name": "Mine"}).status_code == 403
    assert client.delete("/documents/vlo-10k-fy2025").status_code == 403
    assert client.post("/companies/vlo/documents",
                       files={"file": ("x.pdf", b"%PDF-1.7", "application/pdf")}).status_code == 403


def test_only_the_admin_shares_and_unshares(client):
    as_user(client, ALICE)
    assert client.post("/companies/u1-acme/share", json={"shared": True}).status_code == 403  # 사용자는 못 한다

    as_user(client, ADMIN)
    assert client.get("/companies/u1-acme/documents").status_code == 404  # 관리자도 남의 비공개 폴더는 못 본다
    mine = client.post("/companies", json={"company_id": "mpc", "name": "Marathon"}).json()["company_id"]
    assert mine == "u9-mpc"
    shared = client.post(f"/companies/{mine}/share", json={"shared": True}).json()
    assert shared["shared"] is True and shared["read_only"] is False  # 관리자는 공유 샘플도 바꿀 수 있다

    as_user(client, BOB)
    assert "u9-mpc" in folder_ids(client)  # 공유하자 모두에게 보인다
    assert client.patch("/companies/u9-mpc", json={"name": "Mine"}).status_code == 403

    as_user(client, ADMIN)
    assert client.post("/companies/u9-mpc/share", json={"shared": False}).json()["shared"] is False
    as_user(client, BOB)
    assert "u9-mpc" not in folder_ids(client)  # 다시 관리자의 비공개 폴더


def test_everything_needs_a_session(client):
    main.app.dependency_overrides.clear()  # 가짜 사용자를 빼면 진짜 쿠키 검사: 쿠키가 없다
    for method, path in [("get", "/companies"), ("get", "/docs/list"), ("get", "/answers?kind=ask"),
                         ("post", "/ask"), ("post", "/compare/stream"), ("get", "/docs/vlo-10k-fy2025/pdf")]:
        r = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 401, (method, path, r.status_code)
    assert client.get("/health").status_code == 200  # 서버 상태는 로그인 없이
