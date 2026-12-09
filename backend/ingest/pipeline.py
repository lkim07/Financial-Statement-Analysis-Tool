"""Upload processing: parsing -> chunking -> indexing -> extracting -> ready | failed (Phase 9-2, decision 034).

Two rules make this safe to restart at any point:
1. The state lives in the database (documents.status), not in memory. The database row is the queue.
2. Every step can run twice with the same result (it replaces that document's output: files,
   Milvus chunks, facts). So after a crash the document is simply processed again from the start.
   Parsing is cached by sha256, so running again does not pay LlamaParse again.

A failed number check does not fail the document: Ask still works, and the dashboard shows a warning.

Deleting (and cancelling) also goes through this one worker (decision 040). The API only marks the
document `deleting`; the worker notices it between steps, stops, and removes the outputs. One thread
touches Milvus and the files, so a cancelled document can never be written back after it was removed.
"""

import queue
import shutil
import threading
import traceback
from collections.abc import Callable

import store

STEPS = ("parsing", "chunking", "indexing", "extracting")
NUMBERS = "numbers need review: "
# 다시 처리할 때 남기는 경고: 업로드 때 표지를 보고 붙인 것만 (uploads.MISMATCH).
# 나머지(숫자 검토, 시작 때 복구 안내)는 이번 처리 결과로 새로 정한다
KEEP_WARNINGS = ("company mismatch: ",)


class NumbersNeedReview(Exception):
    """숫자 추출 단계의 경고: 문서는 ready로 두고, 대시보드에 '숫자 검토 필요'를 띄운다."""


def remove(conn, doc_id: str, remover: Callable[[dict], None] | None,
           on_removed: Callable[[str], None] | None = None) -> str:
    """지우기가 요청된 문서: 만든 것을 지우고 목록에서 뺀다. 폴더도 지우기 중이고 비었으면 폴더까지."""
    doc = store.get_document(conn, doc_id)
    if doc is None:
        return "deleted"
    if remover:
        remover(doc)  # 검색 청크와 숫자 먼저, 목록은 마지막에: 반대 순서면 유령 청크가 남는다
    store.delete_document(conn, doc_id)
    company = store.get_company(conn, doc["company_id"])
    if company and company.get("deleting") and not store.list_documents(conn, company_id=doc["company_id"], status=None):
        store.delete_company(conn, doc["company_id"])
    if on_removed:
        on_removed(doc_id)
    return "deleted"


def run(doc_id: str, steps: dict[str, Callable[[dict], None]], connect=store.connect,
        on_ready: Callable[[str], None] | None = None, remover: Callable[[dict], None] | None = None,
        on_removed: Callable[[str], None] | None = None) -> str:
    """문서 하나를 처음부터 끝까지 처리한다 (지우기가 요청됐으면 그 자리에서 멈추고 지운다). 마지막 상태를 돌려준다."""
    conn = connect()
    step = "start"
    try:
        doc = store.get_document(conn, doc_id)
        if doc is None:
            return "missing"  # 대기열에 있는 동안 지워졌다
        if doc["status"] == "deleting":
            return remove(conn, doc_id, remover, on_removed)
        # 업로드 때 붙은 경고(폴더와 표지의 회사가 다름)만 남긴다. 숫자 경고나 '시작 때 다시 처리' 안내는
        # 지난번 일이라 이번 처리가 끝나면 맞지 않는다
        warnings = [w for w in (doc.get("warning") or "").split("; ") if w.startswith(KEEP_WARNINGS)]
        for step in STEPS:
            if not store.advance(conn, doc_id, step, warning="; ".join(warnings) or None):
                return remove(conn, doc_id, remover, on_removed)  # 처리 중에 취소됐다: 이 단계 앞에서 멈춘다
            doc = store.get_document(conn, doc_id)  # 사용자가 메타데이터를 고쳤을 수 있다: 매번 새로 읽는다
            try:
                steps[step](doc)
            except NumbersNeedReview as e:
                if step != "extracting":
                    raise
                warnings.append(f"{NUMBERS}{e}")
        if not store.advance(conn, doc_id, "ready", warning="; ".join(warnings) or None):
            return remove(conn, doc_id, remover, on_removed)
        if old := doc.get("replaces"):
            # 옮기기: 새 폴더에서 처리가 끝났으니 이제 옛 문서를 지운다. 그 전까지 옛 문서는 그대로 쓸 수 있다
            if store.get_document(conn, old):
                store.mark_deleting(conn, old)
                remove(conn, old, remover, on_removed)
            store.set_replaces(conn, doc_id, None)
        if on_ready:
            on_ready(doc_id)
        return "ready"
    except Exception as e:  # noqa: BLE001 - 어떤 오류든 failed와 이유로 남긴다. 서버는 계속 돈다
        traceback.print_exc()
        if not store.advance(conn, doc_id, "failed", error=f"{step}: {type(e).__name__}: {e}"[:500]):
            try:  # 실패한 단계가 지우기 요청과 겹쳤다: 그래도 지운다
                return remove(conn, doc_id, remover, on_removed)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return "failed"
    finally:
        conn.close()


class Worker:
    """한 번에 문서 하나씩 처리하는 백그라운드 스레드.

    하나씩인 이유: 임베딩 모델과 Milvus Lite를 여러 스레드가 동시에 쓰지 않게 하려고. 업로드가 몰리면
    대기열에서 기다린다(상태는 uploaded). 나중에 AWS에서는 이 자리에 별도 워커 서버와 큐가 들어간다.
    """

    def __init__(self, steps: dict, connect=store.connect, on_ready=None, remover=None, on_removed=None):
        self.steps, self.connect, self.on_ready = steps, connect, on_ready
        self.remover, self.on_removed = remover, on_removed
        self.jobs: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="upload-worker")

    def start(self) -> list[str]:
        """서버가 켜질 때: 끝나지 않은 문서(고아 작업)를 다시 대기열에 넣고 스레드를 시작한다."""
        conn = self.connect()
        try:
            orphans = store.unfinished(conn)
        finally:
            conn.close()
        for doc_id in orphans:
            self.jobs.put(doc_id)
        self.thread.start()
        return orphans

    def submit(self, doc_id: str) -> None:
        self.jobs.put(doc_id)

    def stop(self, timeout: float | None = None) -> None:
        self.jobs.put(None)
        self.thread.join(timeout)

    def _loop(self) -> None:
        while (doc_id := self.jobs.get()) is not None:
            run(doc_id, self.steps, self.connect, self.on_ready, self.remover, self.on_removed)
            self.jobs.task_done()


# --- 실제 단계 (무거운 라이브러리는 여기서만 import한다) ---------------------------------

def remove_outputs(doc: dict, milvus, collection: str, parser: str = "llamaparse") -> None:
    """문서를 지울 때: 이 문서가 만든 것을 모두 지운다 (검색 청크, 숫자, 파싱·청크 파일, 올린 PDF).

    LlamaParse 캐시(sha256)는 남긴다: 같은 파일을 다시 올리면 비용 없이 처리된다.
    """
    import extract
    from registry import DATA, pdf_path

    if milvus is not None and milvus.has_collection(collection):
        milvus.delete(collection, filter=f'doc_id == "{doc["doc_id"]}"')
    extract.replace_facts(doc["doc_id"], [])
    for folder in (DATA / "parsed" / doc["doc_id"], DATA / "chunks" / doc["doc_id"]):
        shutil.rmtree(folder, ignore_errors=True)
    if doc["file"].startswith("uploads/"):  # 기본 제공 문서(sources.json)의 PDF는 지우지 않는다
        try:
            pdf_path(doc).unlink(missing_ok=True)
        except OSError as e:
            # Windows는 열려 있는 파일을 지우지 못한다. 남은 PDF는 해가 없다: 지우기 전체를 실패시키지 않는다
            print(f"[remove] could not delete {pdf_path(doc)}: {e}")


def find_exhibits(doc: dict, connect=store.connect) -> int | None:
    """첨부 서류 시작 쪽을 찾아 레지스트리에 적는다. 청킹이 이 값으로 본문/첨부를 나눈다 (decision 014)."""
    import pymupdf

    from detect import exhibit_start_page
    from registry import pdf_path

    with pymupdf.open(pdf_path(doc)) as pdf:
        page = exhibit_start_page([p.get_text() for p in pdf])
    if page:
        conn = connect()
        try:
            store.update_metadata(conn, doc["doc_id"], exhibit_start_page=page)
        finally:
            conn.close()
    return page



def real_steps(embedder, milvus, collection: str, parser: str = "llamaparse", llm=None, model=None) -> dict:
    from chunk import chunk_document
    from index import replace_document
    from parse_llamaparse import convert, fetch
    from registry import DATA, parsed_dir

    import extract
    mapper = None
    if llm is not None:  # 처음 보는 라벨은 LLM에게 묻는다 (검산을 통과해야 받아들인다)
        from label_map import llm_mapper
        mapper = llm_mapper(llm, model)

    def parsing(doc: dict) -> None:
        if doc.get("exhibit_start_page") is None:  # 업로드한 문서: 첨부 서류가 어디서 시작하는지 찾는다
            find_exhibits(doc)
        out = parsed_dir(doc, parser)
        out.mkdir(parents=True, exist_ok=True)
        cache = DATA / "cache" / parser / f"{doc['sha256']}.json"  # 내용이 같으면 어느 폴더든 한 번만 낸다
        if cache.exists():
            shutil.copyfile(cache, out / "raw.json")
        else:
            fetch(doc, None)  # 유료 단계
            cache.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / "raw.json", cache)
        for old in out.glob("page_*.json"):  # 다시 처리할 때 예전 페이지가 섞이지 않게
            old.unlink()
        convert(doc)

    def chunking(doc: dict) -> None:
        chunk_document(doc, embedder.tokenizer, parser)

    def indexing(doc: dict) -> None:
        from registry import chunks_path
        chunks = extract.load_chunks(chunks_path(doc, parser))
        replace_document(milvus, collection, doc["doc_id"], chunks, embedder)

    def extracting(doc: dict) -> None:
        if doc["doc_type"] not in ("10-K", "10-Q"):
            return  # 프록시(DEF 14A)에는 재무제표가 없다: 숫자 없이 질문만 (대시보드는 10-K만)
        from registry import chunks_path
        chunks = extract.load_chunks(chunks_path(doc, parser))
        # fiscal_year: 10-Q 머리의 연도(달력)를 회계연도로 맞춘다 (Lam의 2026년 9월 분기 = FY2027)
        facts, errors, gaps = extract.extract_document(doc["doc_id"], chunks, mapper, fiscal_year=doc["fiscal_year"])
        if errors:
            # 검산이 틀린 숫자는 저장하지 않는다: 대시보드가 틀린 워터폴을 그리는 것보다 경고가 낫다
            extract.replace_facts(doc["doc_id"], [])
            raise NumbersNeedReview(f"{len(errors)} check(s) failed, e.g. {errors[0]}")
        extract.replace_facts(doc["doc_id"], facts)
        if gaps:  # 있는 숫자는 맞으니 저장하고, 빠진 것을 알린다 (조용한 누락을 경고로 바꾼다)
            raise NumbersNeedReview("; ".join(gaps))

    return {"parsing": parsing, "chunking": chunking, "indexing": indexing, "extracting": extracting}