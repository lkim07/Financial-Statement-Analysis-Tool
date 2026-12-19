"""Errors from outside services, shown as messages people can act on (Phase 11, before deployment).

Before: an expired OpenAI key reached the user as "500 Internal Server Error". The user could not tell a bug
from an outage, and the owner only found out by reading the traceback.

Now:
- `describe(e)` maps OpenAI errors to (HTTP status, message). 503 = the service is unavailable, try later;
  504 = it took too long; 502 = it answered with an error we do not know. Never 500: it is not our bug.
- Problems only the owner can fix (invalid or expired key, no budget left) say so without details:
  the user is told the owner needs to act, the log line says exactly what to fix.
- `check_openai()` runs at startup: a bad key shows up in the log and in /health right away,
  not when the first user asks.

The openai package is imported lazily: CI runs the API tests without it.
"""

OWNER = "The owner has been notified."


def describe(e: Exception) -> tuple[int, str] | None:
    """(HTTP 상태, 사용자에게 보여 줄 문장). OpenAI 오류가 아니면 None (원래대로 처리한다)."""
    try:
        import openai
    except ImportError:
        return None
    if isinstance(e, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return 503, f"The answer service is not available right now (the server's AI access needs attention). {OWNER}"
    if isinstance(e, openai.RateLimitError):
        if getattr(e, "code", None) == "insufficient_quota":
            return 503, f"The answer service has used up its budget for now. {OWNER}"
        return 503, "The answer service is busy. Try again in a minute."
    if isinstance(e, openai.APITimeoutError):  # APIConnectionError의 한 종류라서 먼저 본다
        return 504, "The answer service took too long. Try again."
    if isinstance(e, openai.APIConnectionError):
        return 503, "The server cannot reach the answer service right now. Try again in a minute."
    if isinstance(e, openai.InternalServerError):
        return 503, "The answer service is having problems. Try again in a minute."
    if isinstance(e, openai.APIStatusError):
        return 502, "The answer service returned an error. Try again; if it keeps happening, report it."
    return None


def owner_note(e: Exception) -> str:
    """로그에 남길 한 줄: 무엇을 고쳐야 하는지."""
    name = type(e).__name__
    hints = {"AuthenticationError": "check OPENAI_API_KEY (expired or revoked?)",
             "PermissionDeniedError": "the key has no access to OPENAI_MODEL",
             "RateLimitError": "rate limit or budget (insufficient_quota = add credit / raise the limit)"}
    return f"[upstream] openai {name}: {e} -> {hints.get(name, 'see the message')}"


def user_message(e: Exception) -> str:
    """비교 화면(SSE)처럼 HTTP 상태를 못 바꾸는 곳: 문장만."""
    described = describe(e)
    if described:
        print(owner_note(e))
        return described[1]
    return f"{type(e).__name__}: {e}"


def install(app) -> None:
    """FastAPI 앱에 OpenAI 오류 처리기를 붙인다 (openai가 없으면 붙일 것도 없다)."""
    try:
        import openai
    except ImportError:
        return
    from fastapi.responses import JSONResponse

    @app.exception_handler(openai.OpenAIError)
    async def openai_error(request, e):  # noqa: ANN001
        described = describe(e)
        print(owner_note(e))
        status, message = described or (502, "The answer service returned an error.")
        return JSONResponse({"detail": {"message": message, "reason": "upstream", "service": "openai"}},
                            status_code=status)


def check_openai(llm, model: str) -> str:
    """서버가 켜질 때: 키와 모델이 쓸 수 있는지 (모델 정보 조회: 토큰을 쓰지 않는다). 'ok' 또는 'error'."""
    try:
        llm.models.retrieve(model)
        return "ok"
    except Exception as e:  # noqa: BLE001 - 켜지는 것은 막지 않는다: 대시보드와 PDF는 LLM 없이도 된다
        print("!" * 72)
        print(owner_note(e) if describe(e) else f"[upstream] openai check failed: {type(e).__name__}: {e}")
        print("Questions will fail until this is fixed. Dashboards and PDFs still work.")
        print("!" * 72)
        return "error"
