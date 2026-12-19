"""10-Q 업로드 (Phase 10-6a): 표지 읽기, 회계연도 정하기, 겹치지 않는 doc_id, 라벨."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("multipart")
pymupdf = pytest.importorskip("pymupdf")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import store  # noqa: E402
import auth_api  # noqa: E402
import uploads  # noqa: E402
from detect import detect_cover, fiscal_year_of  # noqa: E402
from registry import doc_label  # noqa: E402

# Valero 2026년 3분기 10-Q 표지에서 필요한 줄들 (실제 문서 그대로)
VLO_10Q = """UNITED STATES
SECURITIES AND EXCHANGE COMMISSION
FORM 10-Q
QUARTERLY REPORT PURSUANT TO SECTION 13 OR 15(d) OF THE SECURITIES EXCHANGE ACT OF 1934
For the quarterly period ended September 30, 2026
VALERO ENERGY CORPORATION
(Exact name of registrant as specified in its charter)"""


def test_10q_cover():
    c = detect_cover(VLO_10Q)
    assert c["doc_type"] == "10-Q" and c["period_end"] == "2026-09-30"
    assert c["company_name"] == "VALERO ENERGY CORPORATION"
    assert c["fiscal_year"] is None  # 표지에는 회계연도가 없다


def test_10k_that_mentions_10q_is_still_a_10k():
    text = "FORM 10-K\nFor the fiscal year ended December 31, 2025\nsee our quarterly reports on Form 10-Q"
    assert detect_cover(text)["doc_type"] == "10-K"
    assert detect_cover(text.replace("10-K", "10-K/A"))["doc_type"] == "10-K/A"


@pytest.mark.parametrize("quarter_end, fiscal_year_end, expected", [
    ("2026-09-30", "2025-12-31", 2026),  # Valero: 달력과 같은 회계연도
    ("2026-09-27", "2025-06-29", 2027),  # Lam: 9월은 2027년 6월에 끝나는 회계연도의 1분기
    ("2027-03-29", "2026-06-28", 2027),  # Lam 3분기
    ("2026-07-26", "2025-10-26", 2026),  # AMAT: 7월은 10월에 끝나는 FY2026
    ("2026-09-30", None, 2026),  # 10-K가 아직 없다: 달력 연도
])
def test_fiscal_year_of(quarter_end, fiscal_year_end, expected):
    assert fiscal_year_of(quarter_end, fiscal_year_end) == expected


def test_labels():
    assert doc_label({"fiscal_year": 2025, "doc_type": "10-K", "period_end": "2025-12-31"}) == "FY2025 10-K"
    assert doc_label({"fiscal_year": 2027, "doc_type": "10-Q", "period_end": "2026-09-27"}) == "FY2027 10-Q (Sep 2026)"


def pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(text.splitlines()):
        page.insert_text((72, 72 + 18 * i), line, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


class FakeWorker:
    def __init__(self):
        self.jobs = []

    def submit(self, doc_id):
        self.jobs.append(doc_id)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(uploads, "DATA", tmp_path)
    uploads.WORKER.update(worker=FakeWorker(), on_change=lambda: None)
    app = FastAPI()
    app.include_router(uploads.router)
    app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "is_admin": False}
    c = TestClient(app)
    conn = store.connect()
    # 폴더는 이 사용자의 것으로 바로 넣는다 (화면에서 만들면 id 앞에 'u1-'이 붙는다)
    store.add_company(conn, "vlo", "Valero Energy", "VLO", owner_id=1)
    store.add_company(conn, "lrcx", "Lam Research", "LRCX", owner_id=1)
    store.add_document(conn, {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025,
                              "period_end": "2025-12-31", "file": "x.pdf", "sha256": "a" * 64}, status="ready")
    store.add_document(conn, {"doc_id": "lrcx-10k-fy2026", "company_id": "lrcx", "doc_type": "10-K",
                              "fiscal_year": 2026, "period_end": "2026-06-28", "file": "y.pdf", "sha256": "b" * 64},
                       status="ready")
    conn.close()
    yield c
    uploads.WORKER.update(worker=None, on_change=None)


def upload(client, data, company):
    return client.post(f"/companies/{company}/documents", files={"file": ("q.pdf", data, "application/pdf")})


def test_two_quarters_of_one_year_get_different_ids(client):
    q3 = upload(client, pdf(VLO_10Q), "vlo")
    assert q3.status_code == 202
    doc = q3.json()["document"]
    assert doc["doc_id"] == "vlo-10q-2026-09-30" and doc["fiscal_year"] == 2026 and doc["doc_type"] == "10-Q"
    q2 = upload(client, pdf(VLO_10Q.replace("September 30", "June 30")), "vlo")
    assert q2.status_code == 202 and q2.json()["document"]["doc_id"] == "vlo-10q-2026-06-30"
    assert uploads.WORKER["worker"].jobs == ["vlo-10q-2026-09-30", "vlo-10q-2026-06-30"]


def test_fiscal_year_comes_from_the_companys_10k(client):
    lam = VLO_10Q.replace("September 30, 2026", "September 27, 2026").replace("VALERO ENERGY", "LAM RESEARCH")
    r = upload(client, pdf(lam), "lrcx")
    assert r.status_code == 202
    assert r.json()["document"]["fiscal_year"] == 2027  # Lam의 회계연도는 6월에 끝난다


def test_amended_10q_is_not_supported(client):
    r = upload(client, pdf(VLO_10Q.replace("FORM 10-Q", "FORM 10-Q/A")), "vlo")
    assert r.status_code == 400 and "10-Q/A" in r.json()["detail"]