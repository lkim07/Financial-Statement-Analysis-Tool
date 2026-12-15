# Backlog

Known gaps and deferred work, with the phase that should handle each. Move an item to
docs/decisions.md when it is decided, and delete it here when it is done.

## Before the first public deployment (Phase 11)

- **Backups.** All state is in `data/` (two SQLite files, Milvus Lite, PDFs, parse cache). Losing it
  means paying LlamaParse again. Decide EBS snapshots and/or a copy to S3 before 11-4.
- **Upstream errors look like bugs.** An expired OpenAI key surfaced as "500 Internal Server Error".
  Map OpenAI / LlamaParse failures to a clear message (and 502/503), and check the keys at startup.
  Pulled forward from 11-6 to before 11-4.
- **Separate API keys per environment.** Local and server keys, so one can be rotated or revoked
  alone.
- **Prompt injection in uploaded PDFs.** A user's PDF can contain text that tries to steer the LLM.
  Today the impact stays within that user's own answers (private folders, read-only tools). Record
  this in docs/design/auth.md and re-check it before any sharing between users.

## Portfolio readiness

- **Start from an empty data folder.** `data/sources.json` seeds the AMAT filings as `ready`, so a fresh
  clone stops at startup ("collection has no chunks"). Either seed only when the processed data exists,
  or start empty and let the user upload. Needed so a reviewer can run the README steps.
- Screenshots or a short GIF in the README (citation click -> highlighted PDF; compare timeline).

## Accounts (after the closed beta)

- **Self-serve plan changes.** Upgrading to a paid plan needs payments (e.g. Stripe checkout and
  webhooks); until then the admin sets plans with `admin.py set-plan`. Settings shows the plan.
- **Admin screen.** Invites, plans, disabling users and unlocking sign-ins are CLI-only; an admin page
  in Settings would remove the need for server access.

## Evaluation (before Phase 12)

- **Held-out eval set.** Golden questions were written from the same documents the pipeline was
  tuned on. Add questions written before tuning, or a company never seen during development
  (e.g. Marathon Petroleum), so the scores can be defended.
- Refine the `unstable_tools` metric in the agent eval.

## Extraction and analysis

- Cash-flow bridge (golden l14, q04).
- Magnitude checks for cash-flow label mappings (checks today are sums on the income statement).
- Company-name check against the SEC ticker list when a folder is created.
- 10-Qs for Lam and AMAT (need their newer 10-Ks first).

## Operations

- Store the LlamaParse job id, so a restart during parsing does not pay for a second parse.

## Technical debt

- **`sys.path` inserts in many modules.** Each module adds sibling folders to the import path, so a
  file placed in the wrong folder fails at import (happened in 11-3). Turning `backend/` into a real
  package with absolute imports would fix it; it touches every file, so do it in a quiet moment,
  not mid-phase.