# Backlog

Known gaps and deferred work, with the phase that should handle each. Move an item to
docs/decisions.md when it is decided, and delete it here when it is done.

## Before the first public deployment (Phase 11)

- **Backups on the server (11-4).** `backend/scripts/backup.py` and `restore.py` exist and are tested
  (decision 056). Still to do on AWS: run the backup nightly (systemd timer or cron), copy archives to S3
  with 30-day retention, and daily EBS snapshots (Data Lifecycle Manager). Do one real restore drill.
<!-- - **Separate API keys per environment.** Local and server keys, so one can be rotated or revoked
  alone. -->
- **Prompt injection in uploaded PDFs.** A user's PDF can contain text that tries to steer the LLM.
  Today the impact stays within that user's own answers (private folders, read-only tools). Record
  this in docs/design/auth.md and re-check it before any sharing between users.
- **CI smoke test on an empty data volume (11-5).** Run the built image with an empty data volume and
  require `GET /health` = 200 before pushing. The first deploy crashed on an empty `data/` (no Milvus
  collection, no `sources.json`) and no unit test caught it, because conftest copies `sources.json`
  into the test data folder. Fixed in code; this keeps it fixed.
- **Per-IP login limit: Cloudflare (11-4).** Done at the edge, not in the app: a Cloudflare rate
  limiting rule on POST /auth/login and /auth/signup (free plan: one rule, short windows). The app keeps
  its per-email lockout for slow password spraying. The security group accepts 443 only from
  Cloudflare's IPv4 ranges, so the origin cannot be reached directly. Recheck the ranges
  (https://www.cloudflare.com/ips-v4) every few months; they rarely change.
  
## Portfolio readiness

- **Start from an empty data folder.** Half done in 11-4: a truly empty `data/` now starts (the
  collection is created if missing, and a missing `sources.json` means no documents). Still open: a
  fresh clone has the committed `data/sources.json`, which seeds the AMAT filings as `ready` without
  their PDFs or chunks, so they get requeued and fail. Either seed only when the processed data exists,
  or drop the seed and let the user upload. Needed so a reviewer can run the README steps.

## Accounts (after the closed beta)

- **Self-serve plan changes.** Upgrading to a paid plan needs payments (e.g. Stripe checkout and
  webhooks); until then the admin sets plans with `admin.py set-plan`. Settings shows the plan.
- **Admin screen.** Invites, plans, disabling users and unlocking sign-ins are CLI-only; an admin page
  in Settings would remove the need for server access.
- **Account emails.** Welcome email on sign-up, a notice when the plan changes, and password reset by
  email (open beta). Needs a sending service (AWS SES: leave the sandbox first) and our own domain
  with SPF/DKIM records, so it follows the domain and HTTPS setup in 11-4.
- **Public demo account for reviewers.** Recruiters rarely ask for an invite. A demo account listed in the
  README needs restrictions first: no password, name or email change, no uploads, a low daily question
  quota, read-only shared samples. Then add the credentials to the README.

### Sign in with Google / GitHub (after 11-4, needs the real domain)
- Uses the existing `identities` table (provider = google | github, subject = provider user id).
- Closed beta: OAuth signup still requires an invite code. Plans stay manual (`set-plan unlimited`).
- Auto-link to an existing account by email only when BOTH emails are verified:
  - Google: trust `email_verified`.
  - GitHub: use only a primary email marked `verified` (from the `/user/emails` API).
  - Password accounts are unverified until email verification exists (needs SES, see account emails).
- If the email matches an unverified password account: refuse auto-link and tell the user to log in
  with the password and connect Google/GitHub from Settings (linking while logged in is safe).
  Reason: prevents pre-account takeover (attacker pre-registers a victim's email with a password).
- Add `users.email_verified` (default 0) when building this.
- Callback URLs: https://citedfinance.com/auth/{google,github}/callback. Google needs a privacy policy page.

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
- **PDFs in S3 (deferred from 11-4).** PDFs stay on the server disk for now: the nightly backup already
  copies them to S3, and Milvus Lite (one process) rules out running several servers anyway. Do this
  together with moving to a server Milvus/Zilliz or adding a second server. Needs a local cache, because
  parsing and the PDF viewer read local files.

## Technical debt

- **`sys.path` inserts in many modules.** Each module adds sibling folders to the import path, so a
  file placed in the wrong folder fails at import (happened in 11-3). Turning `backend/` into a real
  package with absolute imports would fix it; it touches every file, so do it in a quiet moment,
  not mid-phase.

## Market overview (Phase 12 candidate)
- Preloaded operating-margin history for the current top-20 S&P 500 companies by market cap.
- Source: SEC XBRL `companyfacts` API (free, structured). Coverage ~2009+, so 10–15 years, not 20.
- Each data point links to its source filing via the accession number (keeps the evidence-first rule).
- Banks/insurers have no operating margin: show "n/a" or a sector-appropriate metric.
- Tag differences across companies need a mapping, like `label_map`.
- Stock price: no dual-axis chart. Use stacked small multiples with a shared year axis, or index both to 100.
  Check the data license before showing prices in a public app; v1 ships margins only.
- Label clearly as "top 20 by current market cap" (the list changes over time).

## Frontend
- Redesign the frontend with /Unslop (after deployment is stable).