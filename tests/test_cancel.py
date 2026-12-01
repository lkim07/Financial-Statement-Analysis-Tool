"""Delete and cancel go through the single worker (Phase 9-5, decision 040). Fake steps, temporary DB."""

import pytest

import store
from pipeline import Worker, run


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "app.db"
    with store.connect(path) as c:
        store.add_company(c, "lrcx", "Lam Research", "LRCX")
        store.add_document(c, {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "doc_type": "10-K",
                               "fiscal_year": 2025, "file": "uploads/lrcx/x.pdf", "sha256": "a" * 64})
    return lambda: store.connect(path)


def steps(log, on_step=None):
    def make(name):
        def step(doc):
            log.append(name)
            if on_step:
                on_step(name)
        return step
    return {n: make(n) for n in ("parsing", "chunking", "indexing", "extracting")}


def doc(connect, doc_id="lrcx-10k-fy2025"):
    with connect() as c:
        return store.get_document(c, doc_id)


def test_cancel_while_parsing_stops_before_the_next_step(db):
    """사용자가 파싱 도중 취소했다: 파싱은 끝까지 가지만 청킹은 시작하지 않고, 만든 것을 지운다."""
    log, removed = [], []

    def cancel_during_parsing(name):
        if name == "parsing":
            with db() as c:
                store.mark_deleting(c, "lrcx-10k-fy2025")  # API가 하는 일: 표시만

    assert run("lrcx-10k-fy2025", steps(log, cancel_during_parsing), db, remover=removed.append) == "deleted"
    assert log == ["parsing"]
    assert [d["doc_id"] for d in removed] == ["lrcx-10k-fy2025"]
    assert doc(db) is None


def test_the_next_step_cannot_overwrite_a_cancel(db):
    with db() as c:
        store.mark_deleting(c, "lrcx-10k-fy2025")
        assert store.advance(c, "lrcx-10k-fy2025", "chunking") is False  # 원자적 조건부 UPDATE
        assert store.get_document(c, "lrcx-10k-fy2025")["status"] == "deleting"


def test_queued_delete_of_a_ready_document(db):
    with db() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
        store.mark_deleting(c, "lrcx-10k-fy2025")
    removed = []
    assert run("lrcx-10k-fy2025", steps([]), db, remover=removed.append) == "deleted"
    assert len(removed) == 1 and doc(db) is None


def test_failed_removal_keeps_the_row_marked_for_retry(db):
    """지우다가 오류가 나도 '지우기 중'으로 남는다: 재시작하면 워커가 다시 시도한다 (ready로 돌아가지 않는다)."""
    with db() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
        store.mark_deleting(c, "lrcx-10k-fy2025")

    def broken(_doc):
        raise OSError("file in use")

    assert run("lrcx-10k-fy2025", steps([]), db, remover=broken) == "failed"
    assert doc(db)["status"] == "deleting"
    with db() as c:
        assert store.unfinished(c) == ["lrcx-10k-fy2025"]


def test_folder_marked_for_deletion_goes_with_its_last_document(db):
    with db() as c:
        store.add_document(c, {"doc_id": "lrcx-10k-fy2024", "company_id": "lrcx", "doc_type": "10-K",
                               "fiscal_year": 2024, "file": "uploads/lrcx/y.pdf", "sha256": "b" * 64}, "ready")
        store.mark_company_deleting(c, "lrcx")
        store.mark_deleting(c, "lrcx-10k-fy2025")
        store.mark_deleting(c, "lrcx-10k-fy2024")
    w = Worker(steps([]), connect=db, remover=lambda d: None)
    assert sorted(w.start()) == ["lrcx-10k-fy2024", "lrcx-10k-fy2025"]  # 재시작해도 마저 지운다
    w.stop(timeout=5)
    with db() as c:
        assert store.list_companies(c) == []


def test_document_deleted_while_queued_is_skipped(db):
    with db() as c:
        store.delete_document(c, "lrcx-10k-fy2025")
    assert run("lrcx-10k-fy2025", steps([]), db) == "missing"


def test_move_deletes_the_original_only_after_the_copy_is_ready(db):
    """옮기기: 새 폴더의 문서가 ready가 된 바로 뒤에 옛 문서를 지운다. 그 전에는 옛 문서가 그대로 쓰인다."""
    with db() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
        store.add_company(c, "test", "Test")
        store.add_document(c, {"doc_id": "test-10k-fy2025", "company_id": "test", "doc_type": "10-K",
                               "fiscal_year": 2025, "file": "uploads/test/x.pdf", "sha256": "a" * 64})
        store.set_replaces(c, "test-10k-fy2025", "lrcx-10k-fy2025")
    seen = []

    def check_original_still_ready(name):
        seen.append(doc(db)["status"])  # 새 문서가 처리되는 동안 옛 문서는

    removed = []
    assert run("test-10k-fy2025", steps([], check_original_still_ready), db, remover=removed.append) == "ready"
    assert seen == ["ready"] * 4
    assert [d["doc_id"] for d in removed] == ["lrcx-10k-fy2025"] and doc(db) is None
    assert doc(db, "test-10k-fy2025")["replaces"] is None


def test_failed_move_keeps_the_original(db):
    with db() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
        store.add_company(c, "test", "Test")
        store.add_document(c, {"doc_id": "test-10k-fy2025", "company_id": "test", "doc_type": "10-K",
                               "fiscal_year": 2025, "file": "uploads/test/x.pdf", "sha256": "a" * 64})
        store.set_replaces(c, "test-10k-fy2025", "lrcx-10k-fy2025")

    def boom(name):
        if name == "indexing":
            raise RuntimeError("milvus down")

    assert run("test-10k-fy2025", steps([], boom), db, remover=lambda d: None) == "failed"
    assert doc(db)["status"] == "ready"  # 옛 문서는 그대로: 다시 시도해서 ready가 되면 그때 지운다


def test_restart_note_and_number_warnings_do_not_survive_reprocessing(db):
    with db() as c:
        store.set_status(c, "lrcx-10k-fy2025", "uploaded",
                         warning="company mismatch: x; search data was missing at startup; processing again")
    run("lrcx-10k-fy2025", steps([]), db)
    assert doc(db)["warning"] == "company mismatch: x"