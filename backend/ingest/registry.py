"""Document registry: everything the pipeline knows about a document comes from the registry database.

Since Phase 9 the registry lives in SQLite (store.py, decision 033). data/sources.json is the committed
seed: an empty database is filled from it on first use. No document-specific values live in code.
"""

from contextlib import closing
from pathlib import Path

import storage
import store
from paths import DATA  # noqa: F401 - pipeline이 registry.DATA를 쓴다


def _conn():
    conn = store.connect()
    if not conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
        store.seed(conn, store.load_seed())  # 처음 쓰는 환경: sources.json으로 채운다
    return conn


def load_sources(company_id: str | None = None) -> list[dict]:
    """질문과 대시보드에 쓸 문서: 처리를 마친(ready) 것만. company_id를 주면 그 회사 것만."""
    with closing(_conn()) as conn:  # with conn은 트랜잭션일 뿐 연결을 닫지 않는다
        return store.list_documents(conn, company_id=company_id, status="ready")


def get_doc(doc_id: str) -> dict:
    """처리 중인 문서도 찾는다: 파싱과 청킹 단계가 ready 전에 이 함수를 부른다."""
    with closing(_conn()) as conn:
        doc = store.get_document(conn, doc_id)
        if doc is None:
            known = [d["doc_id"] for d in store.list_documents(conn, status=None)]
            raise SystemExit(f"unknown doc '{doc_id}'. registered: {', '.join(known)}")
        return doc


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def doc_label(doc: dict) -> str:
    """사람이 읽는 짧은 이름. 인용에 붙는다: 'FY2025 10-K', 'FY2026 10-Q (Sep 2026)'

    10-Q는 한 회계연도에 세 개라서 결산 월을 붙인다. 분기 번호(Q3)는 쓰지 않는다: 표지에 없고,
    회계연도가 달력과 다른 회사(Lam: 9월 = 1분기)에서 헷갈린다. 결산 월은 누구에게나 같은 뜻이다.
    """
    label = f"FY{doc['fiscal_year']} {doc['doc_type']}"
    if doc["doc_type"].startswith("10-Q") and doc.get("period_end"):
        year, month = doc["period_end"][:4], int(doc["period_end"][5:7])
        label += f" ({MONTHS[month - 1]} {year})"
    return label


def doc_title(doc: dict) -> str:
    """맥락 머리글에 쓰는 긴 이름: 'Applied Materials FY2025 10-K'"""
    return f"{doc['company']} {doc_label(doc)}"


def pdf_path(doc: dict) -> Path:
    """PDF를 여는 모든 곳이 이 함수를 지난다. 저장소가 S3여도 로컬 파일 경로를 준다 (storage.py)."""
    return storage.local_path(doc["file"])


def parsed_dir(doc: dict, parser: str) -> Path:
    return DATA / "parsed" / doc["doc_id"] / parser


def chunks_path(doc: dict, parser: str, strategy: str = "v2") -> Path:
    suffix = "" if strategy == "v2" else f"_{strategy}"
    return DATA / "chunks" / doc["doc_id"] / f"{parser}{suffix}.jsonl"
