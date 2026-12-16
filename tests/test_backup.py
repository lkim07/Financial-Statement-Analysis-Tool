"""Backup and restore (backend/scripts/backup.py, restore.py): a backup counts only once it restores."""

import io
import json
import sqlite3
import sys
import tarfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "scripts"))
import backup  # noqa: E402
import registry  # noqa: E402
import restore  # noqa: E402
import store  # noqa: E402

DOC = "vlo-10k-fy2025"


def make_data(root: Path) -> Path:
    data = root / "data"
    with closing(store.connect(data / "app.db")) as c:
        store.add_company(c, "vlo", "Valero")
        store.add_document(c, {"doc_id": DOC, "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025,
                               "file": f"uploads/vlo/{DOC}.pdf", "sha256": "a" * 64}, status="ready")
    with closing(sqlite3.connect(data / "numbers.db")) as c, c:
        c.execute("CREATE TABLE facts (doc_id TEXT, value REAL)")
        c.execute("INSERT INTO facts VALUES (?, 1.5)", (DOC,))
    files = {
        f"uploads/vlo/{DOC}.pdf": "%PDF-1.7 real",
        "cache/llamaparse/" + "a" * 64 + ".json": "{}",
        "label_map.json": "{}",
        f"chunks/{DOC}/llamaparse.jsonl": "\n".join(json.dumps({
            "chunk_id": f"{DOC}:c000{i}", "doc_id": DOC, "doc_label": "FY2025 10-K", "doc_type": "10-K",
            "fiscal_year": 2025, "embed_text": f"Valero chunk {i}", "text": f"chunk {i}", "page": i, "section": "body",
            "heading": "", "type": "text", "locations": []}) for i in range(2)),
        # 빠져야 하는 것들
        "milvus.db": "locked binary", ".milvus.db.lock": "", f"parsed/{DOC}/llamaparse/page_1.json": "{}",
        "uploads/_tmp/half.pdf": "partial", "backups/old.tar.gz": "old",
    }
    for rel, text in files.items():
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text(text, encoding="utf-8")
    return data


def test_backup_keeps_what_costs_to_lose_and_skips_what_is_rebuilt(tmp_path):
    data = make_data(tmp_path)
    reader = sqlite3.connect(data / "app.db")  # 서버가 열어 둔 상태처럼
    archive = backup.backup(data, tmp_path / "out", now=datetime(2026, 12, 15, 3, 15, tzinfo=timezone.utc))
    reader.close()
    assert archive.name == "data-20261215-031500.tar.gz" and not list((tmp_path / "out").glob("*.partial"))
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
    assert names == {"app.db", "numbers.db", "label_map.json", f"uploads/vlo/{DOC}.pdf",
                     "cache/llamaparse/" + "a" * 64 + ".json", f"chunks/{DOC}/llamaparse.jsonl"}


class Vec:
    def __init__(self, i):
        self.i = i

    def tolist(self):
        return [float(self.i)]


class FakeEmbedder:
    def encode(self, texts, **kw):
        return [Vec(i) for i, _ in enumerate(texts)]


class FakeMilvus:
    def __init__(self):
        self.rows = []

    def has_collection(self, name):
        return True

    def delete(self, collection, filter):
        pass

    def insert(self, collection, rows):
        self.rows += rows


def test_restore_unpacks_and_rebuilds_the_search_index(tmp_path, monkeypatch):
    pytest.importorskip("pymilvus")  # index.py가 쓴다 (CI에는 없다)
    data = make_data(tmp_path)
    archive = backup.backup(data, tmp_path / "out")
    target = tmp_path / "restored"
    restore.unpack(archive, target)
    assert (target / f"uploads/vlo/{DOC}.pdf").read_text() == "%PDF-1.7 real"
    with closing(sqlite3.connect(target / "numbers.db")) as c:
        assert c.execute("SELECT value FROM facts").fetchone()[0] == 1.5
    assert not (target / "milvus.db").exists()

    # 복원한 폴더를 보게 하고 검색 색인을 다시 만든다 (실제 restore.py는 DATA_DIR로 같은 일을 한다)
    monkeypatch.setattr(store, "DB_PATH", target / "app.db")
    monkeypatch.setattr(registry, "DATA", target)
    milvus = FakeMilvus()
    assert restore.rebuild_index(milvus, FakeEmbedder(), "c") == {DOC: 2}
    assert {r["chunk_id"] for r in milvus.rows} == {f"{DOC}:c0000", f"{DOC}:c0001"}
    assert all(r["company_id"] == "vlo" for r in milvus.rows)  # 회사 경계도 다시 들어간다


def test_restore_refuses_a_folder_in_use_and_unsafe_archives(tmp_path):
    data = make_data(tmp_path)
    archive = backup.backup(data, tmp_path / "out")
    with pytest.raises(SystemExit, match="not empty"):
        restore.unpack(archive, data)  # 쓰고 있는 폴더에 섞어 풀지 않는다
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        info = tarfile.TarInfo("../../outside.txt")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(SystemExit, match="unsafe"):
        restore.unpack(evil, tmp_path / "empty")


def test_prune_keeps_the_newest(tmp_path):
    for day in ("20261201", "20261202", "20261203"):
        (tmp_path / f"data-{day}-000000.tar.gz").write_text("x")
    removed = backup.prune(tmp_path, keep=2)
    assert [p.name for p in removed] == ["data-20261201-000000.tar.gz"]
    assert sorted(p.name for p in tmp_path.glob("*.tar.gz")) == ["data-20261202-000000.tar.gz",
                                                                 "data-20261203-000000.tar.gz"]
