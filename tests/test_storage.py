"""PDF 저장소 경계 (Phase 11-2b, decision 053): 로컬 구현과, 읽는 길이 storage 하나로 모이는지."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "ingest"))

import registry  # noqa: E402
import storage  # noqa: E402


@pytest.fixture
def local(tmp_path, monkeypatch):
    backend = storage.LocalStorage(tmp_path)
    monkeypatch.setattr(storage, "BACKEND", backend)
    return tmp_path


def tmp_pdf(folder: Path, data: bytes = b"%PDF-1.7 test") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "upload.tmp"
    path.write_bytes(data)
    return path


def test_put_moves_the_temp_file_into_place(local):
    src = tmp_pdf(local / "_tmp")
    storage.put("uploads/lrcx/lrcx-10k-fy2025.pdf", src)
    assert (local / "uploads" / "lrcx" / "lrcx-10k-fy2025.pdf").read_bytes() == b"%PDF-1.7 test"
    assert not src.exists()  # 옮겼다: 임시 파일이 남지 않는다
    assert storage.exists("uploads/lrcx/lrcx-10k-fy2025.pdf")


def test_copy_then_delete_is_idempotent(local):
    storage.put("uploads/lrcx/a.pdf", tmp_pdf(local / "_tmp"))
    storage.copy("uploads/lrcx/a.pdf", "uploads/amat/a.pdf")
    assert storage.exists("uploads/lrcx/a.pdf") and storage.exists("uploads/amat/a.pdf")
    storage.delete("uploads/lrcx/a.pdf")
    storage.delete("uploads/lrcx/a.pdf")  # 두 번 지워도 오류가 없다
    assert not storage.exists("uploads/lrcx/a.pdf")


def test_keys_cannot_leave_the_data_folder(local):
    with pytest.raises(ValueError):
        storage.local_path("../.env")
    with pytest.raises(ValueError):
        storage.delete("uploads/../../secret.pdf")


def test_local_storage_has_no_url(local):
    assert storage.url("uploads/lrcx/a.pdf") is None  # 서버가 파일을 직접 보낸다


def test_pdf_path_goes_through_storage(local):
    # 하이라이트, LlamaParse, 표지 읽기가 모두 pdf_path를 쓴다: 저장소를 바꾸면 같이 바뀌어야 한다
    doc = {"file": "uploads/lrcx/lrcx-10k-fy2025.pdf"}
    assert registry.pdf_path(doc) == local / "uploads" / "lrcx" / "lrcx-10k-fy2025.pdf"


def test_unknown_backend_is_refused(monkeypatch):
    monkeypatch.setenv("PDF_STORAGE", "dropbox")
    with pytest.raises(ValueError, match="unknown PDF_STORAGE"):
        storage.from_env()