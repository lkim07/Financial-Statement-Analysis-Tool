"""회사 비교 질문: 에이전트(Phase 10-3)를 화면에 붙인다. 진행 상황은 실시간으로 흘려보낸다 (Phase 10-5, decision 047).

    POST /compare/stream   {question, company_ids}   -> text/event-stream

SSE(Server-Sent Events): 연결 하나로 서버가 이벤트를 여러 번 보낸다. 한 이벤트 = 'data: {json}\\n\\n'.
    {"type": "start", "companies": [...]}
    {"type": "thinking", ...}  {"type": "tool_started", ...}  {"type": "tool_done", ...}   (loop.run_agent가 보낸다)
    {"type": "answer", "answer": {...}}   마지막: 코드 검사를 마친 답 + 화면용 출처
    {"type": "error", "message": "..."}   실패

답의 글자는 흘려보내지 않는다. 숫자와 인용 검사를 마친 뒤에 보여 줘야 하기 때문이다.

회사는 화면에서 고른다 (체크박스). 에이전트는 고른 회사만 볼 수 있다: 도구의 회사 열거형이 그것뿐이다.
"""

import json
import queue
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from auth_api import check_quota, count_usage, current_user  # noqa: E402

COMPANY_ID = r"^[a-z0-9][a-z0-9-]{1,31}$"
MAX_COMPANIES = 5
router = APIRouter()
# main.py가 넣는다: 서버의 Deps를 돌려주는 함수. 테스트는 가짜를 넣는다
STATE: dict = {"deps": None, "run_agent": None, "context": None, "chunk_view": None, "save": None}


class CompareIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    company_ids: list[str] = Field(min_length=1, max_length=MAX_COMPANIES)


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str, ensure_ascii=False)}\n\n"


def doc_label_of(deps, doc_id: str) -> str:
    from registry import doc_label
    doc = next((d for d in deps.registry if d["doc_id"] == doc_id), None)
    return doc_label(doc) if doc else doc_id


def numbers_by_chunk(results: list[dict]) -> dict[str, list[str]]:
    """도구 결과에서 청크마다 그 청크에서 온 숫자들 (PDF에 적힌 모양으로: '2,348', '7.57').

    '순이익률 24.7%'를 인용한 문장의 숫자(24.7)는 PDF에 없다. 계산의 재료(순이익 2,348, 매출 122,687)가
    그 청크에 있다: 그 숫자들로 행을 칠해야 '어디서 계산했나'가 보인다 (대시보드의 fact_source와 같은 생각).
    """
    from summary import pdf_text

    found: dict[str, list[str]] = {}

    def visit(value, unit):
        if isinstance(value, list):
            for v in value:
                visit(v, unit)
        elif isinstance(value, dict):
            unit = value.get("unit") if isinstance(value.get("unit"), str) else unit
            if value.get("chunk_id"):
                for key in ("value", "prior", "current"):
                    v = value.get(key)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v and unit != "percent":
                        found.setdefault(value["chunk_id"], []).append(pdf_text(v, unit or ""))
            for v in value.values():
                if isinstance(v, (dict, list)):
                    visit(v, unit)

    for r in results:
        visit(r, None)
    return {cid: list(dict.fromkeys(nums)) for cid, nums in found.items()}


def build_views(out: dict, deps, chunk_view: Callable, numbers: dict[str, list[str]] | None = None) -> dict:
    """인용 id -> 화면이 여는 출처. /ask의 sources와 같은 모양에 두 종류를 더한다.

    - 청크: PDF의 그 부분 (하이라이트는 그 청크를 인용한 문장들의 숫자로)
    - '<doc_id>:document': 표지 (결산일, 회계연도의 출처)
    - 'registry': 이 앱에 있는 회사 목록 ('Marathon은 없다'의 출처). PDF가 없다
    """
    cited: dict[str, list[str]] = {}
    for s in out["sentences"]:
        for cid in s["citations"]:
            cited.setdefault(cid, []).append(s["text"])
    chunk_ids = [c for c in cited if c != "registry" and not c.endswith(":document")]
    rows = {r["chunk_id"]: r for r in deps.milvus.get(deps.collection, ids=chunk_ids,
                                                      output_fields=["text", "page", "heading", "locations",
                                                                     "doc_id", "doc_label"])} if chunk_ids else {}
    views = {}
    for cid, texts in cited.items():
        if cid == "registry":
            views[cid] = {"kind": "registry", "doc_id": "", "label": "Companies in this app", "page": 0,
                          "heading": "", "highlights": []}
        elif cid.endswith(":document"):
            doc_id = cid.removesuffix(":document")
            views[cid] = {"kind": "document", "doc_id": doc_id, "label": f"{doc_label_of(deps, doc_id)} cover",
                          "page": 1, "heading": "Cover page", "highlights": []}
        elif cid in rows:
            # 칠할 숫자: 문장에 적힌 숫자 + 도구가 이 청크에서 읽은 숫자 (계산된 지표의 재료)
            views[cid] = chunk_view(rows[cid], " ".join(texts + (numbers or {}).get(cid, [])), deps)
        # 그 밖의 id는 루프의 인용 검사가 이미 problems로 알렸다
    return views


def check_companies(deps, company_ids: list[str], user: dict | None = None) -> list[str]:
    """고른 회사가 모두 이 사용자가 볼 수 있는 폴더이고, 처리 끝난 문서가 있는가.

    볼 수 없는 회사(남의 비공개 폴더)는 '문서 없음'과 똑같이 답한다: 있는지조차 알려 주지 않는다."""
    ids = list(dict.fromkeys(company_ids))
    ready = {d["company_id"] for d in deps.registry}
    if user is not None:
        from contextlib import closing

        import access
        import store
        with closing(store.connect()) as conn:
            ready &= access.readable_company_ids(conn, user)
    unknown = [c for c in ids if c not in ready]
    if unknown:
        raise HTTPException(400, f"no ready documents for: {', '.join(unknown)}")
    return ids


def events(question: str, company_ids: list[str], deps, user: dict | None = None):
    """에이전트를 다른 스레드에서 돌리고, 그 스레드가 보내는 이벤트를 차례로 흘려보낸다."""
    run_agent, context, chunk_view = STATE["run_agent"], STATE["context"], STATE["chunk_view"]
    q: queue.Queue = queue.Queue()
    done = object()

    def work():
        try:
            ctx = context(deps, company_ids)
            out = run_agent(question, ctx, deps.llm, deps.model, on_event=q.put)
            results = out.pop("results", [])  # 도구 결과 원문은 크다: 화면에는 답, 출처, trace만
            out["sources"] = build_views(out, deps, chunk_view, numbers_by_chunk(results))
            out["company_ids"] = company_ids
            if user is not None:
                count_usage(user, "question")  # 답이 나왔을 때만 센다 (Ask와 같은 한도)
            if STATE.get("save"):  # 답변 기록 (Phase 10-7): 보낸 답 그대로
                out["answer_id"] = STATE["save"]("compare", company_ids, question, out, user and user["id"])
            q.put({"type": "answer", "answer": out})
        except Exception as e:  # noqa: BLE001 - 무슨 오류든 화면에 알리고 연결을 닫는다
            from upstream import user_message
            q.put({"type": "error", "message": user_message(e)})  # OpenAI 오류는 알아볼 수 있는 문장으로
        finally:
            q.put(done)

    threading.Thread(target=work, daemon=True, name="compare-agent").start()
    yield sse({"type": "start", "companies": company_ids})
    while (event := q.get()) is not done:
        yield sse(event)


@router.post("/compare/stream")
def compare_stream(body: CompareIn, user: dict = Depends(current_user)):
    deps = STATE["deps"]() if callable(STATE["deps"]) else STATE["deps"]
    if deps is None:
        raise HTTPException(503, "server is starting")
    company_ids = check_companies(deps, body.company_ids, user)
    from relevance import off_topic, refusal
    blocked, score = off_topic(body.question, deps, company_ids)
    if blocked:  # 범위 밖 질문: 에이전트를 시작하지 않는다 (rag/relevance.py)
        print(f"[off-topic] user {user['id']} companies {company_ids} score {score:.3f}: {body.question[:120]!r}")
        names = {d["company_id"]: d.get("company") or d["company_id"] for d in deps.registry}
        raise HTTPException(422, refusal([names.get(c, c) for c in company_ids], score))
    check_quota(user, "question")  # 에이전트(LLM)를 시작하기 전에
    # X-Accel-Buffering: 프록시(nginx 등)가 이벤트를 모아 두지 않고 바로 보내게 (AWS 배포 때 필요)
    return StreamingResponse(events(body.question.strip(), company_ids, deps, user),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def configure(get_deps: Callable) -> None:
    """서버가 켜질 때 main.py가 부른다: 진짜 에이전트, 진짜 데이터, 진짜 하이라이트."""
    from history import save
    from loop import real_context, run_agent
    from service import source_view

    STATE.update({
        "deps": get_deps,
        "run_agent": run_agent,
        "context": lambda deps, ids: real_context(deps.registry, deps=deps, company_ids=ids),
        "chunk_view": lambda row, text, deps: source_view({"chunk_id": row["chunk_id"], **row}, text, deps),
        "save": lambda kind, ids, question, out, user_id: save(kind, ids, question, out, user_id=user_id),
    })