# syntax=docker/dockerfile:1
# 이미지 하나 = 프런트 빌드 결과 + 백엔드 (Phase 11-1, decision 050)
# 비밀(.env)과 데이터(data/)는 이미지에 넣지 않는다: 실행할 때 env_file과 볼륨으로 받는다

# ---------- 1단계: 프런트 빌드 (node는 이 단계에만 있고 최종 이미지에는 안 들어간다) ----------
FROM node:22-bookworm-slim AS frontend
WORKDIR /frontend
# 패키지 목록만 먼저 복사: 코드만 바뀌면 npm ci 레이어는 캐시에서 온다
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# 빈 값 = 같은 주소로 요청 (/ask). 화면과 API를 한 서버가 준다
ENV VITE_API_URL=""
RUN npm run build

# ---------- 2단계: 백엔드 ----------
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/opt/hf \
    PYTHONUNBUFFERED=1 \
    UV_HTTP_TIMEOUT=300
WORKDIR /app

# 의존성: pyproject와 lock만 먼저 (가장 오래 걸리고 가장 덜 바뀌는 레이어)
COPY backend/pyproject.toml backend/uv.lock backend/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --project backend --frozen --no-dev --no-install-project
ENV PATH="/app/backend/.venv/bin:$PATH"

# 임베딩 모델을 이미지에 굽는다: 컨테이너가 켜질 때마다 내려받지 않게
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"
# 모델은 이미 이미지 안에 있다: 켜질 때 HF Hub에 묻지 않는다 (네트워크 없이도 뜨고, 더 빨리 뜬다)
ENV HF_HUB_OFFLINE=1

# 자주 바뀌는 것은 마지막에
COPY backend/ backend/
COPY --from=frontend /frontend/dist frontend/dist
ENV FRONTEND_DIST=/app/frontend/dist

EXPOSE 8000
# 작업 폴더는 /app: 코드의 상대 경로 "data/..."가 볼륨(/app/data)을 가리킨다
CMD ["uvicorn", "main:app", "--app-dir", "backend/api", "--host", "0.0.0.0", "--port", "8000"]