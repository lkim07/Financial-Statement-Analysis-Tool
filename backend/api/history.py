"""답변 기록 (Phase 10-7, decision 049).

    GET /answers?kind=ask&company_id=vlo     최근 질문 목록 (답 본문 없이). stale = 그 뒤 문서가 바뀌었다
    GET /answers/{id}                        저장한 답 그대로 (화면이 다시 그린다. LLM을 부르지 않는다)
    DELETE /answers/{id}                     기록 하나 지우기
    DELETE /answers?kind=ask&company_id=vlo  그 폴더의 기록 모두 지우기 (compare는 company_id 없이)

저장은 /ask와 /compare/stream이 답을 보낼 때 서버가 한다 (화면이 따로 보내지 않는다: 보낸 답과 저장한 답이
어긋날 수 없다). 화면에 보낸 답을 그대로 저장한다: 하이라이트 좌표는 PDF 파일의 좌표라서 문서를 다시
처리해도 맞다. 반대로 열 때 다시 계산하면, 다시 처리로 청크 번호가 바뀐 경우 엉뚱한 곳을 칠할 수 있다.

기록은 물은 사람의 것이다 (Phase 11-3): 목록과 열기 모두 로그인한 사용자의 답만. 남의 답 id는 404.
"""

from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException, Query

import store
from auth_api import current_user

router = APIRouter()


def save(kind: str, company_ids: list[str], question: str, response: dict, user_id: int | None = None) -> int | None:
    """답을 저장하고 id를 돌려준다. 저장이 실패해도 답은 보낸다 (기록은 덤이다). 기록은 물은 사람의 것이다."""
    try:
        with closing(store.connect()) as conn:
            return store.add_answer(conn, kind, company_ids, question, response, user_id=user_id)
    except Exception as e:  # noqa: BLE001
        print(f"[history] could not save the answer: {e}")
        return None


@router.get("/answers")
def list_answers(kind: str = Query(pattern="^(ask|compare)$"), company_id: str | None = None,
                 limit: int = Query(default=20, ge=1, le=100), user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        return store.list_answers(conn, kind, company_id, limit, user_id=user["id"])


@router.get("/answers/{answer_id}")
def get_answer(answer_id: int, user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        answer = store.get_answer(conn, answer_id, user_id=user["id"])
    if answer is None:
        raise HTTPException(404, f"unknown answer: {answer_id}")
    return answer

@router.delete("/answers/{answer_id}", status_code=204)
def delete_answer(answer_id: int, user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        if store.delete_answers(conn, user["id"], answer_id=answer_id) == 0:
            raise HTTPException(404, f"unknown answer: {answer_id}")


@router.delete("/answers")
def clear_answers(kind: str = Query(pattern="^(ask|compare)$"), company_id: str | None = None,
                  user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        return {"deleted": store.delete_answers(conn, user["id"], kind=kind, company_id=company_id)}
