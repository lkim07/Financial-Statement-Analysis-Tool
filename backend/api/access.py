"""누가 어느 폴더를 볼 수 있고 바꿀 수 있나 (Phase 11-3 step 3, docs/design/auth.md).

모든 엔드포인트가 이 모듈 하나로 검사한다: 규칙이 여러 곳에 흩어지면 하나를 빠뜨린 곳이 구멍이 된다.

    폴더                  owner_id    보기             바꾸기 (업로드, 이름, 지우기, 옮기기, 다시 처리)
    공유 샘플             NULL        로그인한 누구나   관리자만
    사용자 폴더           그 사용자    그 사용자         그 사용자

남의 폴더는 403이 아니라 404: "있지만 못 본다"를 알려 주면 폴더 id를 떠볼 수 있다.
관리자도 남의 비공개 폴더는 볼 수 없다 (운영자일 뿐, 사용자의 문서를 읽을 이유가 없다).
"""

from fastapi import HTTPException

import store


def can_read(company: dict, user: dict) -> bool:
    return company.get("owner_id") is None or company["owner_id"] == user["id"]


def can_write(company: dict, user: dict) -> bool:
    if company.get("owner_id") is None:
        return bool(user.get("is_admin"))
    return company["owner_id"] == user["id"]


def company_for(conn, user: dict, company_id: str, write: bool = False) -> dict:
    company = store.get_company(conn, company_id)
    if company is None or not can_read(company, user):
        raise HTTPException(404, f"unknown folder: {company_id}")
    if write and not can_write(company, user):
        raise HTTPException(403, "sample folders are read-only")
    return company


def document_for(conn, user: dict, doc_id: str, write: bool = False) -> dict:
    doc = store.get_document(conn, doc_id)
    if doc is None:
        raise HTTPException(404, f"unknown document: {doc_id}")
    try:
        company_for(conn, user, doc["company_id"], write)
    except HTTPException as e:
        if e.status_code == 404:  # 문서 id로 물었으면 문서가 없다고 답한다 (폴더 이름을 알려 주지 않는다)
            raise HTTPException(404, f"unknown document: {doc_id}") from e
        raise
    return doc


def readable_company_ids(conn, user: dict) -> set[str]:
    return {c["company_id"] for c in store.list_companies(conn) if can_read(c, user)}


def describe(company: dict, user: dict) -> dict:
    """화면용: 공유 샘플인지, 이 사용자가 바꿀 수 있는지."""
    return {**company, "shared": company.get("owner_id") is None, "read_only": not can_write(company, user)}
