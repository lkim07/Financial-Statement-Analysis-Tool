"""Company folders, PDF upload, processing status, corrections and feedback (Phase 9-2, decision 034).

Every endpoint needs a signed-in user and checks folder access through access.py (Phase 11-3).

    GET   /companies                          folders, with document counts by status
    POST  /companies                          make a folder {company_id, name, ticker?}
    GET   /companies/{id}/documents           every document in the folder, any status
    POST  /companies/{id}/documents           upload a 10-K PDF -> 202 (processing) or 200 (already there)
    PATCH /companies/{id}                     rename a folder (the id stays)
    POST  /companies/{id}/share               admin: share a folder as a read-only sample, or take it back
    DELETE /companies/{id}                    delete a folder and the documents in it
    GET   /documents/{doc_id}                 status, error, warning
    PATCH /documents/{doc_id}                 rename (title only), or fix what the cover page detection got
                                              wrong (fiscal year, period end) -> process again
    DELETE /documents/{doc_id}                delete an uploaded document (or cancel its processing)
    POST  /documents/{doc_id}/move            put a document uploaded to the wrong folder into another one
    POST  /documents/{doc_id}/retry           process a failed (or finished) document again
    POST  /feedback                           "this is wrong" reports from the user
"""

import hashlib
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import storage
import store
from access import company_for, describe, document_for, readable_company_ids
from auth_api import check_quota, count_usage, current_user
from detect import cover_text, detect_cover, fiscal_year_of, same_company

from paths import DATA  # noqa: E402 - 경로는 한 곳에서 (Phase 11-2)
MAX_BYTES = 50 * 1024 * 1024  # 50 MB: 10-K는 보통 1~5 MB다
MAX_PAGES = 400
COMPANY_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")  # 필터 문자열과 파일 경로에 들어가므로 좁게 허용한다

MISMATCH = "company mismatch: "  # pipeline.KEEP_WARNINGS와 같아야 한다 (다시 처리해도 남는 경고)
# 받는 문서: 연차보고서, 분기보고서, 주주총회 안내서(프록시). doc_id에 들어가는 짧은 이름 (decision 041, 048)
DOC_TYPES = {"10-K": "10k", "10-Q": "10q", "DEF 14A": "def14a"}
# main.py가 서버를 켤 때 넣는다. 테스트는 가짜를 넣는다.
# 지우기는 워커가 한다 (decision 040): API는 'deleting'으로 표시하고 대기열에 넣을 뿐이다.
# on_change(): 질문용 문서 목록을 다시 읽는다 (지우기 중인 문서가 바로 질문에서 빠지게)
WORKER: dict = {"worker": None, "on_change": None}
router = APIRouter()


def db():
    return closing(store.connect())


def worker():
    if WORKER["worker"] is None:
        raise HTTPException(503, "upload worker is not running")
    return WORKER["worker"]


# --- 회사 폴더 ---------------------------------------------------------------------------

class CompanyIn(BaseModel):
    company_id: str = Field(pattern=COMPANY_ID.pattern)  # 사용자가 고른 짧은 이름. 서버가 'u{사용자}-'를 붙인다
    name: str = Field(min_length=2, max_length=100)
    ticker: str | None = Field(default=None, max_length=10)


@router.get("/companies")
def list_companies(user: dict = Depends(current_user)):
    """공유 샘플 + 내 폴더. 화면은 read_only로 업로드, 이름 바꾸기, 지우기 버튼을 감춘다."""
    with db() as conn:
        counts = {}
        for r in conn.execute("SELECT company_id, status, COUNT(*) n FROM documents GROUP BY company_id, status"):
            counts.setdefault(r["company_id"], {})[r["status"]] = r["n"]
        mine = readable_company_ids(conn, user)
        return [{**describe(c, user), "documents": counts.get(c["company_id"], {})}
                for c in store.list_companies(conn) if c["company_id"] in mine]


@router.post("/companies", status_code=201)
def create_company(body: CompanyIn, user: dict = Depends(current_user)):
    """새 폴더는 만든 사람의 비공개 폴더다. id 앞에 'u{사용자}-'를 붙인다: 두 사람이 모두 'lrcx'를 원해도 겹치지 않는다
    (company_id는 doc_id, 청크 id, 검색 필터, 파일 경로에 들어가는 열쇠라 사람마다 달라야 한다)."""
    company_id = f"u{user['id']}-{body.company_id}"
    if not COMPANY_ID.match(company_id):
        raise HTTPException(422, "folder id is too long")
    with db() as conn:
        if store.get_company(conn, company_id):
            raise HTTPException(409, f"you already have a folder '{body.company_id}'")
        store.add_company(conn, company_id, body.name, body.ticker, owner_id=user["id"])
        return describe(store.get_company(conn, company_id), user)


class ShareIn(BaseModel):
    shared: bool


@router.post("/companies/{company_id}/share")
def share_company(company_id: str, body: ShareIn, user: dict = Depends(current_user)):
    """관리자만: 내 폴더를 공유 샘플로 (모두가 읽기만), 또는 공유 샘플을 다시 내 비공개 폴더로."""
    if not user.get("is_admin"):
        raise HTTPException(403, "only the admin can share sample folders")
    with db() as conn:
        company_for(conn, user, company_id, write=True)  # 남의 비공개 폴더는 관리자에게도 없는 폴더다
        store.set_owner(conn, company_id, None if body.shared else user["id"])
        company = store.get_company(conn, company_id)
    changed()
    return describe(company, user)


class CompanyRename(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    ticker: str | None = Field(default=None, max_length=10)


@router.patch("/companies/{company_id}")
def rename_company(company_id: str, body: CompanyRename, user: dict = Depends(current_user)):
    """이름만 바뀐다. company_id(폴더 열쇠)는 모든 청크와 필터에 들어 있어서 그대로 둔다."""
    with db() as conn:
        company_for(conn, user, company_id, write=True)
        store.rename_company(conn, company_id, body.name.strip(), (body.ticker or "").strip().upper() or None)
        return describe(store.get_company(conn, company_id), user)


def request_delete(conn, doc: dict) -> None:
    """지우기(처리 중이면 취소) 요청: 표시하고 워커에게 넘긴다. 워커가 단계 사이에서 보고 멈춘 뒤 지운다."""
    if not doc["file"].startswith("uploads/"):
        # 기본 제공 문서는 평가 골든셋이 기대고 있다: 화면에서 지우지 않는다
        raise HTTPException(403, "built-in sample documents cannot be deleted")
    if doc["status"] != "deleting":
        store.mark_deleting(conn, doc["doc_id"])
        worker().submit(doc["doc_id"])  # 처리 중인 문서라면 이 표시를 보고 멈추고, 이 작업은 '없음'으로 끝난다


def changed() -> None:
    if WORKER["on_change"]:
        WORKER["on_change"]()


@router.delete("/companies/{company_id}", status_code=202)
def delete_company(company_id: str, user: dict = Depends(current_user)):
    """빈 폴더는 바로, 문서가 있으면 문서를 모두 지운 뒤 워커가 폴더까지 지운다."""
    with db() as conn:
        company_for(conn, user, company_id, write=True)
        docs = store.list_documents(conn, company_id=company_id, status=None)
        if not docs:
            store.delete_company(conn, company_id)
            return JSONResponse({"deleted": company_id}, status_code=200)
        if any(not d["file"].startswith("uploads/") for d in docs):
            raise HTTPException(403, "this folder has built-in sample documents and cannot be deleted")
        store.mark_company_deleting(conn, company_id)
        for d in docs:
            request_delete(conn, d)
    changed()
    return {"deleting": company_id, "documents": [d["doc_id"] for d in docs]}


@router.get("/companies/{company_id}/documents")
def company_documents(company_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        company_for(conn, user, company_id)
        return store.list_documents(conn, company_id=company_id, status=None)


# --- 업로드 ------------------------------------------------------------------------------

def save_upload(file: UploadFile) -> tuple[Path, str]:
    """크기를 세면서 임시 파일로 받는다. sha256도 같이 계산한다. 다 읽은 뒤에 크기를 보면 늦다."""
    tmp_dir = DATA / "uploads" / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=".pdf", delete=False) as out:
        while block := file.file.read(1024 * 1024):
            size += len(block)
            if size > MAX_BYTES:
                out.close()
                Path(out.name).unlink(missing_ok=True)
                raise HTTPException(413, f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
            digest.update(block)
            out.write(block)
    return Path(out.name), digest.hexdigest()


def read_cover(path: Path) -> dict:
    import pymupdf

    if path.read_bytes()[:5] != b"%PDF-":  # 확장자가 아니라 내용으로 판단한다
        raise HTTPException(400, "not a PDF file")
    try:
        with pymupdf.open(path) as pdf:
            if pdf.page_count > MAX_PAGES:
                raise HTTPException(400, f"too many pages ({pdf.page_count} > {MAX_PAGES})")
            return detect_cover(cover_text(pdf))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - 깨진 PDF
        raise HTTPException(400, f"could not open the PDF: {e}") from e


@router.post("/companies/{company_id}/documents", status_code=202)
def upload_document(company_id: str, file: UploadFile = File(...),
                    fiscal_year: int | None = Form(default=None, ge=1990, le=2100),
                    period_end: str | None = Form(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    user: dict = Depends(current_user)):
    """표지에서 회사·문서 종류·회계연도를 읽는다. 폼으로 보낸 값이 있으면 그 값을 쓴다 (읽기 실패 대비)."""
    with db() as conn:
        company = company_for(conn, user, company_id, write=True)  # 파일을 받기 전에: 남의 폴더면 읽지도 않는다
    if company.get("deleting"):
        raise HTTPException(409, "this folder is being deleted")
    check_quota(user, "upload")  # 파일을 받기 전에 (같은 파일을 다시 올려도 한도에 닿았으면 막힌다: 단순함 우선)

    tmp, sha = save_upload(file)
    try:
        cover = read_cover(tmp)
        if fiscal_year:
            cover["fiscal_year"] = fiscal_year
        if period_end:
            cover["period_end"] = period_end
        doc_type = cover["doc_type"]
        if doc_type not in DOC_TYPES:
            # 정정 공시(10-K/A, 10-Q/A)는 원본의 일부만 담는다
            raise HTTPException(400, f"this kind of filing is not supported yet: {doc_type or 'unknown form'}. "
                                     "Upload an annual report (10-K), a quarterly report (10-Q) "
                                     "or a proxy statement (DEF 14A).")
        if doc_type == "10-Q":
            if not cover["period_end"]:
                raise HTTPException(422, {"message": "could not read the quarter end date from the cover page; "
                                                     "send period_end (YYYY-MM-DD) as a form field", "detected": cover})
            if not fiscal_year:  # 사용자가 보낸 값이 없으면: 회사의 10-K 결산일로 정한다
                with db() as conn:
                    cover["fiscal_year"] = fiscal_year_of(cover["period_end"], fiscal_year_end(conn, company_id))
        if not cover["fiscal_year"]:
            # 프록시 표지에는 'fiscal year ended'가 없다: 어느 회계연도에 대한 안내서인지 사용자가 정한다
            hint = (" (for a proxy: the fiscal year it reports on, e.g. 2025 for the 2026 annual meeting)"
                    if doc_type == "DEF 14A" else "")
            raise HTTPException(422, {"message": "could not read the fiscal year from the cover page; "
                                                 f"send fiscal_year as a form field{hint}", "detected": cover})

        doc_id = make_doc_id(company_id, doc_type, cover["fiscal_year"], cover["period_end"])
        doc = {"doc_id": doc_id, "company_id": company_id, "doc_type": doc_type,
               "fiscal_year": cover["fiscal_year"], "period_end": cover["period_end"],
               "file": f"uploads/{company_id}/{doc_id}.pdf", "sha256": sha}
        with db() as conn:
            try:
                saved, created = store.add_document(conn, doc)
            except sqlite3.IntegrityError as e:
                raise HTTPException(409, f"this folder already has a different {doc_type} for the same period "
                                         f"({doc_id}). Delete it first or correct the date.") from e
            if not created:  # 같은 폴더에 같은 파일: 다시 처리하지 않고 있는 문서를 돌려준다
                return JSONResponse({"document": saved, "created": False, "detected": cover}, status_code=200)
            if not same_company(cover["company_name"], company["name"]):
                store.set_status(conn, doc_id, "uploaded", warning=f"{MISMATCH}cover page says "
                                 f"'{cover['company_name']}', but this folder is '{company['name']}'")
            saved = store.get_document(conn, doc_id)

        storage.put(doc["file"], tmp)  # 임시 파일(서버 디스크) -> 저장소 (Phase 11-2b)
        count_usage(user, "upload")  # 새로 받은 문서만 센다 (같은 파일은 위에서 이미 돌아갔다)
        worker().submit(doc_id)
        return {"document": saved, "created": True, "detected": cover}
    finally:
        tmp.unlink(missing_ok=True)  # 옮겼으면 이미 없다


def make_doc_id(company_id: str, doc_type: str, fiscal_year: int, period_end: str | None) -> str:
    """'vlo-10k-fy2025', 'vlo-10q-2026-09-30'.

    10-Q는 회계연도 하나에 세 개다: 'vlo-10q-fy2026'이면 2분기와 3분기가 같은 id가 된다.
    그래서 결산일을 쓴다. 분기 번호(q3)는 표지에 없고 회사마다 회계연도가 달라 계산해야 한다.
    """
    if doc_type == "10-Q":
        return f"{company_id}-10q-{period_end}"
    return f"{company_id}-{DOC_TYPES[doc_type]}-fy{fiscal_year}"


def fiscal_year_end(conn, company_id: str) -> str | None:
    """그 회사의 가장 최근 10-K 결산일 (회계연도가 언제 끝나는지)."""
    row = conn.execute("SELECT period_end FROM documents WHERE company_id = ? AND doc_type = '10-K'"
                       " AND period_end IS NOT NULL ORDER BY period_end DESC LIMIT 1", (company_id,)).fetchone()
    return row["period_end"] if row else None


# --- 상태, 수정, 다시 처리 ---------------------------------------------------------------

@router.get("/documents/{doc_id}")
def document_status(doc_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        return document_for(conn, user, doc_id)


class MetadataIn(BaseModel):
    title: str | None = Field(default=None, max_length=80)  # 표시 이름. ""이면 기본 이름으로 되돌린다
    fiscal_year: int | None = Field(default=None, ge=1990, le=2100)
    period_end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    note: str = Field(default="", max_length=500)


@router.patch("/documents/{doc_id}")
def correct_metadata(doc_id: str, body: MetadataIn, user: dict = Depends(current_user)):
    """이름 바꾸기: 바로 끝난다. 표지 읽기가 틀렸을 때(연도, 기간): 고친 기록을 피드백으로 남기고 다시 처리한다."""
    changes = body.model_dump(exclude_none=True, exclude={"note", "title"})
    if body.title is not None:
        with db() as conn:
            document_for(conn, user, doc_id, write=True)
            store.rename_document(conn, doc_id, body.title.strip())
            if not changes:
                return store.get_document(conn, doc_id)
    if not changes:
        raise HTTPException(400, "nothing to change")
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        if doc["status"] not in ("ready", "failed"):
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        before = {k: doc[k] for k in changes}
        store.update_metadata(conn, doc_id, **changes)
        store.add_feedback(conn, "metadata", body.note or "cover page detection corrected", doc_id,
                           {"before": before, "after": changes}, user_id=user["id"])
        store.set_status(conn, doc_id, "uploaded", warning=doc["warning"])
    worker().submit(doc_id)  # 라벨('FY2025 10-K')이 청크에 들어 있어서 다시 처리한다. 파싱은 캐시에서 온다
    return JSONResponse({"doc_id": doc_id, "status": "uploaded", "changed": changes}, status_code=202)


@router.delete("/documents/{doc_id}", status_code=202)
def delete_document(doc_id: str, user: dict = Depends(current_user)):
    """올린 문서와 그 문서로 만든 것을 모두 지운다. 처리 중이면 취소다: 워커가 지금 단계를 마치고 멈춘다.

    API가 직접 지우지 않는 이유: 처리 중인 워커가 방금 지운 청크를 다시 넣을 수 있고, 지우다가 실패하면
    'ready인데 청크가 없는' 문서가 남는다 (실제로 겪었다: Windows가 열린 PDF를 지우지 못해 중간에 멈췄다).
    Milvus와 파일을 만지는 곳을 워커 하나로 모으면 둘 다 생기지 않는다 (decision 040).
    """
    with db() as conn:
        request_delete(conn, document_for(conn, user, doc_id, write=True))
    changed()
    return {"doc_id": doc_id, "status": "deleting"}


@router.post("/documents/{doc_id}/retry", status_code=202)
def retry(doc_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        if doc["status"] not in ("failed", "ready"):  # ready도 허용: 추출 규칙을 고친 뒤 다시 돌릴 때
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        store.set_status(conn, doc_id, "uploaded", warning=doc["warning"])
    worker().submit(doc_id)
    return {"doc_id": doc_id, "status": "uploaded"}


class MoveIn(BaseModel):
    company_id: str = Field(pattern=COMPANY_ID.pattern)


@router.post("/documents/{doc_id}/move", status_code=202)
def move_document(doc_id: str, body: MoveIn, user: dict = Depends(current_user)):
    """잘못된 폴더에 올린 문서를 옮긴다 = 새 폴더에 새 문서로 만들어 처리하고, ready가 되면 옛 문서를 지운다.

    순서가 중요하다: 새 폴더에서 처리가 실패하면 옛 문서가 그대로 남아 있어야 한다. 그래서 옛 문서는
    워커가 새 문서를 ready로 만든 바로 뒤에 지운다 (documents.replaces). 그때까지 옛 문서로 질문할 수 있다.

    company_id만 바꾸면 안 되는 이유: doc_id('lrcx-10k-fy2025'), 청크 id, Milvus의 company_id 칸,
    숫자 테이블, 파일 경로에 옛 폴더가 들어 있다. 하나라도 빠뜨리면 회사 경계가 깨진다 (decision 036).
    다시 처리는 이미 믿을 수 있는 길(멱등한 파이프라인)이고, 파싱은 sha256 캐시라 비용이 없다.
    """
    target = body.company_id
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        company = company_for(conn, user, target, write=True)  # 옮길 곳도 내가 쓸 수 있는 폴더여야 한다
        if target == doc["company_id"]:
            raise HTTPException(400, "the document is already in this folder")
        if doc["status"] not in ("ready", "failed"):
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        if not doc["file"].startswith("uploads/"):
            raise HTTPException(403, "built-in sample documents cannot be moved")
        if company.get("deleting"):
            raise HTTPException(409, "that folder is being deleted")
        if pending := store.moving_to(conn, doc_id):
            raise HTTPException(409, f"this document is already being moved ({pending})")

        new_id = make_doc_id(target, doc["doc_type"], doc["fiscal_year"], doc["period_end"])
        new = {**doc, "doc_id": new_id, "company_id": target, "file": f"uploads/{target}/{new_id}.pdf"}
        # 충돌은 파일을 건드리기 전에 확인한다: 복사부터 하면 그 폴더에 있던 같은 이름의 PDF를 덮어쓴다
        same_file = conn.execute("SELECT 1 FROM documents WHERE company_id = ? AND sha256 = ?",
                                 (target, doc["sha256"])).fetchone()
        if store.get_document(conn, new_id) or same_file:
            raise HTTPException(409, f"'{company['name']}' already has a FY{doc['fiscal_year']} {doc['doc_type']} "
                                     "(or this same file)")
        storage.copy(doc["file"], new["file"])  # 복사 먼저: 새 문서를 못 만들면 옛 문서는 그대로 남는다
        try:
            store.add_document(conn, new)  # status uploaded
        except sqlite3.IntegrityError as e:  # 그사이 다른 요청이 같은 자리를 차지했다
            storage.delete(new["file"])
            raise HTTPException(409, f"'{company['name']}' already has a FY{doc['fiscal_year']} {doc['doc_type']}") from e
        store.set_replaces(conn, new_id, doc_id)
        if doc.get("title"):
            store.rename_document(conn, new_id, doc["title"])
        cover = read_cover(storage.local_path(new["file"]))
        if not same_company(cover["company_name"], company["name"]):  # 옮긴 곳도 맞지 않으면 다시 알린다
            store.set_status(conn, new_id, "uploaded", warning=f"{MISMATCH}cover page says "
                             f"'{cover['company_name']}', but this folder is '{company['name']}'")
        # 어느 폴더에 잘못 올리는지 모아 두면 나중에 표지로 폴더를 추천할 수 있다
        store.add_feedback(conn, "metadata", "document moved to another folder", new_id,
                           {"from": doc["company_id"], "to": target, "old_doc_id": doc_id}, user_id=user["id"])

    worker().submit(new_id)  # 옛 문서는 이 문서가 ready가 될 때 워커가 지운다
    changed()
    return {"doc_id": new_id, "company_id": target, "status": "uploaded", "moved_from": doc_id}


# --- 피드백 ------------------------------------------------------------------------------

class FeedbackIn(BaseModel):
    kind: str = Field(pattern="^(metadata|answer|number|other)$")
    message: str = Field(min_length=3, max_length=2000)
    doc_id: str | None = None
    context: dict = Field(default_factory=dict)  # 질문, 답변 문장, 어떤 숫자가 틀렸나


@router.post("/feedback", status_code=201)
def post_feedback(body: FeedbackIn, user: dict = Depends(current_user)):
    with db() as conn:
        if body.doc_id:
            document_for(conn, user, body.doc_id)
        return {"id": store.add_feedback(conn, body.kind, body.message, body.doc_id, body.context, user_id=user["id"])}