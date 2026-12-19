# CitedFinance: Evidence-Based Financial Report Analyst

**Live at [citedfinance.com](https://citedfinance.com)** (closed beta, invite-only: [ask me for an invite](#author)).

Ask questions about SEC filings (10-K, 10-Q, proxy statements) and get answers where **every sentence
cites the page it came from**, with the evidence highlighted in the PDF. The focus is the question that
number-reading tools answer poorly: **why did profit change?**

> **Status (December 2026):** deployed on AWS behind Cloudflare, with nightly backups. CI/CD and
> monitoring are next ([roadmap](#roadmap)).

![Click a citation: the PDF opens at that page with the evidence highlighted](docs/images/ask-citation.gif)

| Net income bridge and key metrics | Comparison agent with checked answer |
|---|---|
| ![Dashboard](docs/images/dashboard.png) | ![Compare](docs/images/compare.png) |

## Why this project

People who use AI on financial statements say the arithmetic is reliable, but the explanation is not:
when net income drops, a model will often produce a plausible reason that the report never states.
This tool is built around three rules:

1. **Numbers come from code, not from the LLM.** Statement figures are parsed from the filing's tables,
   checked arithmetically, and stored. Metrics, growth rates and the net-income bridge are computed in
   Python.
2. **Every sentence cites its source, and code checks the citation.** A cited chunk must exist, and every
   number in the sentence must appear in a cited source (or be a one-step calculation from them).
3. **"Not stated" is an answer.** When the retrieved text shows what changed but not why, the answer is
   marked *partial* and says what is missing instead of guessing.

## What it does

- **Evidence-highlighted Q&A.** Click a citation and the PDF viewer jumps to the page and highlights the
  exact lines.
- **"Why did profit change?"** A net-income bridge (waterfall) splits the change into its drivers. The
  largest drivers become targeted searches for the management's explanation (query decomposition), so
  the answer pairs each number with the reason the report gives.
- **Company folders.** Upload a 10-K, 10-Q or proxy PDF; the cover page is read to detect the filing type
  and fiscal year; processing runs in the background with visible progress.
- **Cross-company comparison agent.** Ask "Compare net margin of Lam Research and Valero": an agent picks
  tools (metrics, bridge, document search), streams its progress, and answers on one basis
  (trailing twelve months or fiscal year), never mixing the two.
- **Quarterly data.** 10-Q figures are combined into trailing-twelve-month values
  (FY + year-to-date − prior year-to-date), re-checked against the statements.
- **Answer history** that survives a refresh and is marked stale when the underlying documents change.

## How it works

```mermaid
flowchart LR
    subgraph Ingest["Upload pipeline (background worker)"]
        PDF[PDF] --> Cover[Cover page<br/>type, fiscal year]
        Cover --> Parse[LlamaParse<br/>cached by sha256]
        Parse --> Chunk[Chunking<br/>page + bbox kept]
        Chunk --> Embed[Embeddings<br/>bge-small] --> Milvus[(Milvus Lite)]
        Chunk --> Extract[Statement extraction<br/>arithmetic checks] --> Facts[(SQLite facts)]
    end
    subgraph Ask["Questions"]
        Q[Question] --> Router[Document router<br/>rules, LLM when unsure]
        Router --> Decompose[Bridge drivers to<br/>search queries]
        Decompose --> Retrieve[Vector search<br/>company-scoped]
        Retrieve --> LLM[LLM answer<br/>structured, cited]
        LLM --> Check[Code checks<br/>citations, numbers]
    end
    Facts --> Decompose
    Milvus --> Retrieve
    Check --> UI[React UI<br/>PDF highlights]
```

- **Parsing:** LlamaParse turns tables into markdown; parse results are cached by file hash, so
  reprocessing never pays twice. Each chunk keeps its page and bounding boxes for highlighting.
- **Statement extraction:** the income statement and cash flow statement are found by their content
  (signature rows), not by headings, because each company formats them differently. Labels map to
  canonical keys; unknown labels are mapped by an LLM and **accepted only if the arithmetic checks
  pass** (e.g. revenue − costs = operating income). Accepted mappings are saved and reused without the LLM.
- **Answering:** OpenAI structured outputs (Pydantic schema) force a status
  (`answered` / `partial` / `no_evidence`) and per-sentence citations. Computed results (the bridge)
  are given to the model as a citable "COMPUTED" source.
- **Agent:** strict function tools, at most 6 steps, repeated calls de-duplicated, a 60-second budget,
  and the same code checks on the final answer. Missing companies are reported as unavailable, never
  substituted.

## Deployment

```mermaid
flowchart LR
    User[Browser] --> CF[Cloudflare<br/>proxy, HTTPS,<br/>login rate limit]
    subgraph AWS["AWS us-west-2"]
        SG{{Security group<br/>443 from Cloudflare only}}
        subgraph EC2["EC2 t4g.small (Graviton), Docker Compose"]
            Caddy[Caddy<br/>Origin certificate] --> App[App container<br/>FastAPI, Milvus Lite, SQLite]
            App --> Disk[(EBS disk<br/>data/)]
        end
        SG --> Caddy
        Disk -- nightly backup --> S3[(S3<br/>35-day retention)]
        Disk -. daily snapshot, keep 7 .-> Snap[(EBS snapshots)]
        SSM[SSM Parameter Store<br/>API keys, TLS key] -. read at deploy .-> App
    end
    CF --> SG
    GHCR[GHCR<br/>arm64 image] -. pull .-> App
```

- **One small server, on purpose.** Milvus Lite and SQLite are single-process, so one Graviton instance
  with Docker Compose (app + Caddy) fits the closed beta at about US$19/month. Measured memory: 0.55 GiB
  idle, 1.06 GiB peak while reprocessing a filing, so 2 GB RAM plus 2 GB swap.
- **The origin is not reachable directly.** Cloudflare proxies all traffic and rate-limits sign-in and
  sign-up per IP; the security group accepts port 443 only from Cloudflare's IP ranges, and port 22 is
  closed (shell access goes through SSM Session Manager). The app keeps its own per-email lockout for
  slow password spraying.
- **No stored credentials on the server.** The instance uses an IAM role with least privilege (it can
  write backups but not delete them). API keys and the TLS key live in SSM Parameter Store and are written
  to root-only files at deploy time; nothing secret is in the image or the repository.
- **Backups in two layers.** A nightly app-consistent backup (SQLite online backup, PDFs, chunks; the
  vector index is rebuilt from chunks on restore) goes to S3 through a systemd timer; Data Lifecycle
  Manager takes daily disk snapshots. The restore path was tested by moving the local data to the server
  with the same scripts.
- **What the first deploy taught.** The app crashed on an empty data folder (no vector collection, no seed
  file) because every test environment had been prepared like the development machine. Both are fixed
  and tested; a CI smoke test that starts the image on an empty volume is next.
- Server files: [`deploy/`](deploy/) (production compose, Caddyfile, scripts, IAM and lifecycle policies).

## Evaluation

All numbers below come from scripts in [`evals/`](evals/) and are logged per run in
[`evals/results.md`](evals/results.md).

**Applied Materials, 58 questions** (FY2025 and FY2024 10-Ks plus the 2026 proxy):

| Stage | Metric | Baseline | Now |
|---|---|---|---|
| Retrieval | quote recall (the gold sentence is retrieved) | 0.69 (k=5, no routing) | **0.90** (k=10) |
| Retrieval | page recall | 0.79 (k=5, no routing) | **0.94** (k=10) |
| Answers | correct status / valid citations / grounded numbers | | **58/58** each |
| Answers | evidence hit (cites the gold evidence) | | 0.83 |
| Router | correct filing | 57/58 (rules only) | **58/58** (rules first, LLM when unsure: 16 LLM calls instead of 58) |

What moved quote recall: chunking with a context header per chunk, excluding exhibits, routing between
filings, retrieving 10 chunks instead of 5, and bridge-driven query decomposition for multi-hop
"why" questions. Retrieval is scored on 52 of the 58 questions.

**Lam Research, 15 questions:** quote recall 0.96; 15/15 statuses, citations and numbers;
faithfulness judged sentence by sentence: 18/19 supported, 0 unsupported. No retrieved or cited chunk
from another company (company isolation check).

**Comparison agent, 17 questions × 3 runs:** 51/51 pass on answer correctness, tool choice and code checks.

**Valero (third company, different statement layout):** 81/81 statement facts extracted with mappings
learned once by the LLM and then reused without it. In a test that swapped similar labels, a keyword
guard rejected 2 mappings that the arithmetic checks alone would have accepted.

**Off-topic gate (20 off-topic vs 108 real questions):** questions far from every filing chunk are refused
before any LLM call. Golden questions alone suggested a clean threshold; short user-style questions
("Who are the biggest customers?") overlapped with off-topic ones, so the threshold was lowered to refuse
none of the real questions while still stopping 11 of 20 off-topic ones.

**Caveat.** The golden questions were written during development from the same documents the pipeline
was tuned on, so they are not a held-out test. A held-out set (unseen questions and an unseen company)
is planned before these numbers are final ([backlog](docs/backlog.md)).

## Engineering notes

- **State lives in the database; every pipeline step is idempotent.** A crash or restart simply
  reprocesses the document; parsing is served from cache. Deleting and moving documents go through the
  same single worker, so search chunks, numbers and files cannot drift apart.
- **One source of truth for paths and storage.** Data paths live in one module and can be moved with
  one environment variable; PDFs go through a storage interface (local disk, copied to S3 by the nightly
  backup; an S3 backend is deferred until the vector store moves off Milvus Lite).
- **Tests never touch real data.** The test session redirects the data folder before any module loads,
  and a test asserts it. (A bug here once wrote test rows into the real database; the fix is described
  in the commit history.)
- **Accounts and access:** invite-only sign-up, argon2id password hashes, server-side sessions in an
  HttpOnly / Secure / SameSite cookie, Origin checks on writes, login throttling. Every endpoint goes
  through one access check (other users' folders answer 404, tested request by request), and free-plan
  quotas are checked before any paid API call. Design: [`docs/design/auth.md`](docs/design/auth.md).
- **56 recorded design decisions** with context, alternatives and consequences:
  [`docs/decisions.md`](docs/decisions.md).
- **304 automated tests** (pytest); CI runs the ones that need no OpenAI, Milvus or embedding model.

## Tech stack

| Area | Tools |
|---|---|
| Backend | Python 3.13, FastAPI, uv |
| Parsing | LlamaParse, PyMuPDF |
| Retrieval | sentence-transformers (BAAI/bge-small-en-v1.5), Milvus Lite |
| LLM | OpenAI Responses API (structured outputs, function tools) |
| Data | SQLite (registry, statement facts, answers, accounts) |
| Frontend | React, TypeScript, Vite, react-pdf |
| Delivery | Docker (CPU-only PyTorch, arm64), GHCR, GitHub Actions CI |
| Hosting | AWS EC2 (Graviton), S3, SSM Parameter Store, IAM roles, Data Lifecycle Manager; Cloudflare; Caddy |

## Repository layout

```
backend/
  ingest/    upload pipeline, parsing, chunking, indexing, registry, storage, paths
  numbers/   statement extraction, label mapping, bridge, metrics, TTM
  rag/       routing, query decomposition, answering, grounding checks
  agent/     comparison agent tools and loop
  api/       FastAPI app, uploads, compare (SSE), history, sign-in
  auth/      accounts, sessions, invites, admin CLI
frontend/    React UI (dashboard, ask, compare, PDF viewer)
evals/       golden sets, evaluation scripts, results
deploy/      production compose, Caddyfile, server scripts, systemd units, AWS policies
docs/        decisions, design notes, backlog
tests/       pytest suite
```

## Running locally

Requirements: Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 22, an OpenAI API key and a
LlamaParse API key.

```bash
cp .env.example .env          # fill in OPENAI_API_KEY, OPENAI_MODEL, LLAMA_CLOUD_API_KEY
uv sync --project backend
uv run --project backend pytest -q

# backend (http://127.0.0.1:8000, API docs at /docs)
uv run --project backend --env-file .env uvicorn main:app --app-dir backend/api --reload
# frontend (http://localhost:5173), in another terminal
cd frontend && npm ci && npm run dev
```

Or in one container: `docker compose up --build` (http://localhost:8000).

Create an account with the admin CLI:

```bash
uv run --project backend python backend/auth/admin.py create-admin --email you@example.com
uv run --project backend python backend/auth/admin.py invite --note "a friend"
```

Filings and processed data are not committed (SEC filings are public, but parsing costs LlamaParse
credits and the processed data is large). An empty data folder starts with no documents: create a
company folder and upload a 10-K. A fresh clone still seeds the sample filings from `data/sources.json`
without their PDFs ([backlog](docs/backlog.md)); the hosted site at
[citedfinance.com](https://citedfinance.com) has the processed samples.

## Roadmap

- [x] Evidence-cited Q&A with PDF highlights, routing, bridge decomposition (Phases 1–8)
- [x] Company folders, uploads, three companies with different statement layouts (Phase 9)
- [x] Comparison agent, 10-Q / TTM, answer history (Phase 10)
- [x] Docker image, configurable paths, storage interface (Phase 11)
- [x] Closed beta accounts: invite-only sign-in, private folders, shared samples, quotas, account settings
- [x] AWS deployment: EC2 (Graviton), Cloudflare + Caddy HTTPS, IAM role, SSM secrets, nightly S3 backups,
      disk snapshots, budget alarm
- [ ] CI/CD: build on an arm runner, smoke-test on an empty volume, push to GHCR, deploy on merge
- [ ] Monitoring: uptime check, alert when a backup is missing
- [ ] Held-out evaluation set; cash-flow bridge

## Author

Nayeon Kim — UBC Computer Engineering. Built as a hands-on study of RAG, evaluation and LLM
engineering, with design decisions recorded as the project grew. For a beta invite, contact me on
LinkedIn(https://www.linkedin.com/in/nayeon-kim-42533a220/) or open an issue in this repository.