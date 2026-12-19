"""FastAPI 서버 (Phase 8).

    uv run --project backend --env-file .env uvicorn main:app --app-dir backend/api --reload

엔드포인트:
    GET  /health              서버와 컬렉션 상태
    GET  /docs/list           등록된 문서 목록 (/docs는 FastAPI의 API 문서 페이지라 피했다)
    GET  /docs/{doc_id}/pdf   PDF 파일 (뷰어가 연다)
    GET  /reports/{doc_id}/summary   핵심 지표 + 순이익 워터폴 (숫자 테이블, LLM 없음)
    POST /ask                 질문 -> 답변 + 출처 + 하이라이트
    회사 폴더, 업로드, 처리 상태, 피드백: uploads.py (Phase 9)
"""

import os
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "rag"), str(ROOT / "ingest"), str(ROOT / "numbers")]
import access  # noqa: E402
import auth_api  # noqa: E402
from auth_api import check_quota, count_usage, current_user  # noqa: E402
import uploads  # noqa: E402
import upstream  # noqa: E402
import compare  # noqa: E402
import history  # noqa: E402
from service import Deps, ask, report_summary  # noqa: E402

COLLECTION = os.environ.get("COLLECTION", "docs_v3")
STATE: dict = {}


def build_deps() -> Deps:
    """무거운 것들(임베딩 모델, Milvus, OpenAI 클라이언트)을 한 번만 만든다."""
    from answer import DB_PATH, EMBED_MODEL, missing_docs
    from index import ensure_collection
    from openai import OpenAI
    from pymilvus import MilvusClient
    from router import load_docs
    from sentence_transformers import SentenceTransformer

    milvus = MilvusClient(DB_PATH)
    ensure_collection(milvus, COLLECTION)  # 새 서버(빈 data/): 컬렉션이 없으면 빈 것을 만든다 (11-4)
    milvus.load_collection(COLLECTION)
    registry = load_docs()
    if missing := missing_docs(milvus, COLLECTION, registry):
        registry = heal_missing(missing, registry)
    model = os.environ["OPENAI_MODEL"]
    return Deps(embedder=SentenceTransformer(EMBED_MODEL), milvus=milvus, llm=OpenAI(), model=model,
                router_model=os.environ.get("ROUTER_MODEL") or model, collection=COLLECTION, registry=registry)


def heal_missing(missing: list[str], registry: list[dict]) -> list[dict]:
    """레지스트리(SQLite)는 ready라는데 검색(Milvus)에 청크가 없는 문서.

    두 저장소를 한 트랜잭션으로 묶을 수 없어서 생길 수 있는 어긋남이다 (예: 청크를 지운 뒤 목록에서
    빼기 전에 서버가 꺼짐). 업로드한 문서는 처음부터 다시 처리하면 맞춰진다: 파이프라인은 멱등이고
    파싱은 캐시에서 온다. 그래서 서버를 멈추지 않고 대기열에 다시 넣는다 (워커가 켜질 때 가져간다).
    기본 제공 문서(sources.json)는 그렇게 고칠 수 없으니 예전처럼 멈추고 알린다 (decision 040).
    """
    import store
    from router import load_docs

    by_id = {d["doc_id"]: d for d in registry}
    built_in = [d for d in missing if not by_id[d]["file"].startswith("uploads/")]
    if built_in:
        raise RuntimeError(f"collection '{COLLECTION}' has no chunks for: {', '.join(built_in)}. "
                           "Rebuild it with backend/ingest/index.py.")
    conn = store.connect()
    try:
        for doc_id in missing:
            store.set_status(conn, doc_id, "uploaded",
                             warning="search data was missing at startup; processing again")
    finally:
        conn.close()
    print(f"[startup] no chunks in '{COLLECTION}' for {', '.join(missing)}: requeued for processing")
    return load_docs()  # 다시 처리가 끝날 때까지 질문 목록에서는 빠진다


def refresh_registry(doc_id: str | None = None) -> None:
    """문서가 ready가 되면 라우터와 문서 목록이 바로 보도록 레지스트리를 다시 읽는다."""
    from router import load_docs
    STATE["deps"].registry = load_docs()


def remove_document(doc: dict) -> None:
    """워커가 문서를 지울 때. 하이라이트용으로 열어 둔 PDF를 먼저 닫는다 (Windows는 열린 파일을 못 지운다)."""
    from pipeline import remove_outputs
    deps = STATE["deps"]
    if pdf := deps.pdfs.pop(doc["doc_id"], None):
        pdf.close()
    remove_outputs(doc, deps.milvus, deps.collection)


def build_worker():
    from pipeline import Worker, real_steps
    deps = STATE["deps"]
    w = Worker(real_steps(deps.embedder, deps.milvus, deps.collection, llm=deps.llm, model=deps.model),
               on_ready=refresh_registry)
    if orphans := w.start():
        print(f"requeued unfinished uploads: {', '.join(orphans)}")
    return w


@asynccontextmanager
async def lifespan(app: FastAPI):
    if STATE.get("deps") is None:  # 테스트는 가짜 Deps를 미리 넣어 둔다
        STATE["deps"] = build_deps()
        STATE["llm"] = upstream.check_openai(STATE["deps"].llm, STATE["deps"].model)  # 키가 죽었으면 지금 알린다
    if uploads.WORKER["worker"] is None:  # 테스트는 가짜 워커를 미리 넣어 둔다
        uploads.WORKER["worker"] = build_worker()
        uploads.WORKER["on_change"] = refresh_registry
        if compare.STATE["run_agent"] is None:  # 테스트는 가짜를 미리 넣어 둔다
            compare.configure(lambda: STATE["deps"])
    yield
    for pdf in STATE["deps"].pdfs.values():
        pdf.close()


app = FastAPI(title="Evidence-Based Financial Report Analyst", lifespan=lifespan)
auth_api.install(app)  # 로그인 API와 Origin 검사 (Phase 11-3). /health와 화면 파일 말고는 모두 로그인이 필요하다
upstream.install(app)  # OpenAI 오류 -> 503/504와 알아볼 수 있는 문장 (500이 아니라)
app.include_router(uploads.router)
app.include_router(compare.router)
app.include_router(history.router)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://localhost:5173"],
                   allow_methods=["*"], allow_headers=["*"])


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    k: int = Field(default=10, ge=1, le=20)
    route: str = Field(default="cascade", pattern="^(none|rule|cascade|llm)$")
    decompose: bool = True
    company_id: str = Field(default="amat", pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")  # 9-5에서 화면이 폴더를 고른다


@app.get("/health")
def health():
    """로그인 없이 보는 서버 상태. llm: 켜질 때 OpenAI 키와 모델을 확인한 결과 (자세한 이유는 서버 로그에만)."""
    deps = STATE["deps"]
    return {"status": "ok", "collection": deps.collection, "documents": len(deps.registry),
            "llm": STATE.get("llm", "not checked")}


def readable(user: dict) -> set[str]:
    import store
    with closing(store.connect()) as conn:
        return access.readable_company_ids(conn, user)


def ready_doc(doc_id: str, user: dict) -> dict:
    """질문에 쓸 수 있는(ready) 문서 중, 이 사용자가 볼 수 있는 것. 남의 문서는 없는 문서와 같다 (404)."""
    doc = next((d for d in STATE["deps"].registry if d["doc_id"] == doc_id), None)
    if doc is None or doc.get("company_id") not in readable(user):
        raise HTTPException(404, f"unknown document: {doc_id}")
    return doc


@app.get("/docs/list")
def list_docs(user: dict = Depends(current_user)):
    from registry import doc_label
    mine = readable(user)
    return [{"doc_id": d["doc_id"], "label": doc_label(d), "doc_type": d["doc_type"],
             "fiscal_year": d["fiscal_year"], "company_id": d.get("company_id")}
            for d in STATE["deps"].registry if d.get("company_id") in mine]


@app.get("/docs/{doc_id}/pdf")
def get_pdf(doc_id: str, user: dict = Depends(current_user)):
    import storage
    from registry import pdf_path
    doc = ready_doc(doc_id, user)
    if url := storage.url(doc["file"]):  # S3: 브라우저가 저장소에서 바로 받는다 (서버를 거치지 않는다)
        return RedirectResponse(url)
    return FileResponse(pdf_path(doc), media_type="application/pdf")


@app.get("/reports/{doc_id}/summary")
def get_summary(doc_id: str, user: dict = Depends(current_user)):
    doc = ready_doc(doc_id, user)
    if doc["doc_type"] != "10-K":
        raise HTTPException(400, "summaries need financial statements (10-K only)")
    try:
        return report_summary(doc_id, STATE["deps"])
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/ask")
def post_ask(req: AskRequest, user: dict = Depends(current_user)):
    # 동기 함수(def)로 둔다: FastAPI가 스레드에서 돌려서, LLM을 기다리는 동안 서버가 멈추지 않는다
    if req.company_id not in readable(user):
        raise HTTPException(404, f"unknown folder: {req.company_id}")
    from relevance import off_topic, refusal
    blocked, score = off_topic(req.question, STATE["deps"], [req.company_id])
    if blocked:  # 범위 밖 질문: 라우터도 검색도 LLM도 부르지 않는다. 한도도 쓰지 않는다
        # 기준값을 다시 잴 때 쓸 수 있게 서버 로그에 남긴다 (진짜 질문이 막혔다면 여기서 보인다)
        print(f"[off-topic] user {user['id']} company {req.company_id} score {score:.3f}: {req.question[:120]!r}")
        name = next((d.get("company") for d in STATE["deps"].registry if d.get("company_id") == req.company_id),
                    req.company_id)
        raise HTTPException(422, refusal([name], score))
    check_quota(user, "question")  # LLM을 부르기 전에
    try:
        result = ask(req.question, STATE["deps"], k=req.k, route=req.route, decompose=req.decompose,
                     company=req.company_id)
    except KeyError:
        raise  # 계산 중의 KeyError는 버그다: 404가 아니라 500으로, 서버 로그에 traceback이 남게

    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    count_usage(user, "question")  # 답이 나왔을 때만 센다
    result["answer_id"] = history.save("ask", [req.company_id], req.question, result, user_id=user["id"])
    return result

# 빌드된 화면을 같은 서버가 준다 (Phase 11-1). API 경로가 먼저 등록돼 있어서 /ask 등은 가리지 않는다
if (dist := os.environ.get("FRONTEND_DIST")) and Path(dist).is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")