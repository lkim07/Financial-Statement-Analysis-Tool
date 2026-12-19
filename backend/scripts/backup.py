"""Back up the data folder into one .tar.gz (Phase 11, before deployment; decision 056).

    uv run --project backend python backend/scripts/backup.py                 # -> data/backups/
    uv run --project backend python backend/scripts/backup.py --keep 30
    docker compose exec app python backend/scripts/backup.py                  # on the server

Safe while the server runs:
- SQLite files (app.db, numbers.db) are copied with SQLite's online backup API, which takes a consistent
  snapshot even while the app writes. Copying the file bytes could catch a half-written page.
- Milvus Lite (milvus.db) is NOT copied: it is written and locked while the server runs, so a byte copy
  can be broken, and it can be rebuilt for free from the chunks (restore.py does that). parsed/ is skipped
  too: reprocessing rebuilds it from the parse cache at no cost.

What is kept, by what it would cost to lose: app.db (accounts, folders, history: cannot be recreated),
PDFs (users would have to upload again), cache/ (LlamaParse results: paid), label_map.json (LLM-learned
labels), numbers.db and chunks/ (free to rebuild, but small and they make restore fast).

The archive is written next to the data (data/backups/, excluded from itself). Phase 11-4 copies it to S3.
"""

import argparse
import sqlite3
import sys
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from paths import DATA  # noqa: E402

SKIP_DIRS = {"backups", "parsed", "_tmp"}  # 백업 자신, 무료로 다시 만드는 것, 받는 중인 임시 파일
SQLITE = {"app.db", "numbers.db"}


def skipped(rel: Path) -> bool:
    if any(part in SKIP_DIRS for part in rel.parts):
        return True
    name = rel.name
    # Milvus Lite: 'milvus.db'와 잠금 파일 ('.milvus.db.lock'). smoke.db는 실험용
    return name.startswith(("milvus", ".milvus", "smoke")) or name.endswith(("-journal", "-wal", "-shm"))


def sqlite_snapshot(src: Path, dst: Path) -> None:
    """돌아가는 중에도 일관된 복사본: SQLite의 online backup API."""
    with closing(sqlite3.connect(src)) as source, closing(sqlite3.connect(dst)) as target:
        source.backup(target)


def backup(data: Path, out_dir: Path, now: datetime | None = None) -> Path:
    now = now or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"data-{now:%Y%m%d-%H%M%S}.tar.gz"
    partial = archive.with_suffix(".partial")  # 다 쓴 뒤에만 이름을 바꾼다: 반쯤 쓴 백업을 진짜로 믿지 않게
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(partial, "w:gz") as tar:
        for path in sorted(data.rglob("*")):
            rel = path.relative_to(data)
            if not path.is_file() or skipped(rel):
                continue
            if rel.as_posix() in SQLITE:
                snap = Path(tmp) / rel.name
                sqlite_snapshot(path, snap)
                tar.add(snap, arcname=rel.as_posix())
            else:
                tar.add(path, arcname=rel.as_posix())
    partial.rename(archive)
    return archive


def prune(out_dir: Path, keep: int) -> list[Path]:
    """최근 keep개만 남긴다 (이름에 시각이 들어 있어 이름순 = 시간순)."""
    archives = sorted(out_dir.glob("data-*.tar.gz"))
    old = archives[:-keep] if keep > 0 else []
    for p in old:
        p.unlink()
    return old


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="back up the data folder")
    parser.add_argument("--out", type=Path, default=DATA / "backups")
    parser.add_argument("--keep", type=int, default=30, help="how many archives to keep here (0 = all)")
    args = parser.parse_args(argv)
    archive = backup(DATA, args.out)
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    print(f"backup: {archive} ({archive.stat().st_size / 1e6:.1f} MB, {len(names)} files)")
    for p in prune(args.out, args.keep):
        print(f"removed old backup {p.name}")


if __name__ == "__main__":
    main()
