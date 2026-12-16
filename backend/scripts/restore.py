"""Restore a backup made by backup.py into an empty data folder, then rebuild the search index.

    uv run --project backend python backend/scripts/restore.py data-20261215-031500.tar.gz --to restored-data

Then point the app at it (DATA_DIR=restored-data) or swap the folders while the server is stopped.
Never restore into the folder a running server uses: Milvus Lite and SQLite are open there.

Steps:
1. Unpack into an empty folder (refuses a folder that already has files, to never mix two states).
2. Rebuild Milvus from the chunks of every ready document (local embedding model: no API cost).
   The backup leaves Milvus out on purpose (backup.py explains why).
A backup is only trusted once it has been restored: tests/test_backup.py does backup -> restore -> rebuild.
"""

import argparse
import os
import sys
import tarfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def unpack(archive: Path, target: Path) -> int:
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise SystemExit(f"{target} is not empty: restore into an empty folder")
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        for m in members:  # 압축 안의 경로가 폴더 밖('../../')을 가리키면 거절한다
            if m.name.startswith(("/", "\\")) or ".." in Path(m.name).parts or not (m.isfile() or m.isdir()):
                raise SystemExit(f"unsafe path in archive: {m.name}")
        tar.extractall(target, filter="data")  # 파이썬의 안전 필터도 함께 (링크, 권한 등)
    return len(members)


def rebuild_index(milvus, embedder, collection: str, parser: str = "llamaparse", log=lambda msg: None) -> dict[str, int]:
    """처리를 마친 문서마다 청크를 다시 임베딩해서 넣는다. {doc_id: 청크 수}. 청크 파일이 없으면 0 (다시 처리 필요).

    임베딩은 CPU에서 돌아서 문서 하나에 수십 초~몇 분 걸린다: 문서마다 시작과 끝을 알린다 (멈춘 것처럼 보이지 않게)."""
    import time

    import extract
    from index import replace_document
    from registry import chunks_path, load_sources

    docs = load_sources()
    done = {}
    for i, doc in enumerate(docs, start=1):
        path = chunks_path(doc, parser)
        if not path.exists():
            done[doc["doc_id"]] = 0
            log(f"  [{i}/{len(docs)}] {doc['doc_id']}: no chunk file  <- reprocess this document")
            continue
        chunks = extract.load_chunks(path)
        log(f"  [{i}/{len(docs)}] {doc['doc_id']}: embedding {len(chunks)} chunks ...")
        started = time.monotonic()
        done[doc["doc_id"]] = replace_document(milvus, collection, doc["doc_id"], chunks, embedder)
        log(f"           done in {time.monotonic() - started:.0f}s")
    return done


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="restore a data backup")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--to", type=Path, required=True, help="an empty folder")
    parser.add_argument("--collection", default=os.environ.get("COLLECTION", "docs_v3"))
    args = parser.parse_args(argv)

    n = unpack(args.archive, args.to)
    print(f"unpacked {n} entries into {args.to}", flush=True)
    # 경로는 paths.py가 import될 때 정한다: 복원한 폴더를 보게 한 뒤에 모듈을 부른다
    os.environ["DATA_DIR"] = str(args.to)
    for key in ("APP_DB", "NUMBERS_DB", "MILVUS_URI"):
        os.environ.pop(key, None)
    sys.path[:0] = [str(BACKEND / "ingest"), str(BACKEND / "numbers")]
    from pymilvus import MilvusClient
    from sentence_transformers import SentenceTransformer

    from index import MODEL_NAME
    from paths import MILVUS_URI

    print(f"rebuilding the search index in {MILVUS_URI} (local embedding model, no API cost)", flush=True)
    counts = rebuild_index(MilvusClient(MILVUS_URI), SentenceTransformer(MODEL_NAME), args.collection,
                           log=lambda msg: print(msg, flush=True))
    print(f"done: {sum(counts.values())} chunks from {sum(1 for k in counts.values() if k)} documents")


if __name__ == "__main__":
    main()