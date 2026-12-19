# Accounts, access and quotas: closed beta (Phase 11-3)

Status: design, agreed 2026-12-14. Decisions 051 (staged access) and 054 (own auth).

## Goal

Only people the owner invites can use the app. Each user has private folders. The three sample
companies (AMAT, Lam Research, Valero) are shared and read-only. Free users have quotas, because every
question costs OpenAI tokens and every upload costs LlamaParse credits.

Later stages (open beta, early access) relax the invite gate and add Google and GitHub sign-in and
password-reset email. The data model below does not change for them.

## Out of scope for the closed beta

- Google / GitHub sign-in (the `identities` table is ready for them)
- Email (password reset, invites by email): the admin uses a CLI instead
- Payments: the `unlimited` plan is set by the admin
- Teams or shared folders between users

## Authentication (who are you)

**Passwords.** Stored as argon2id hashes (argon2-cffi), never in plain text and never with a fast hash.
argon2 is deliberately slow and memory-hard and adds a random salt per password, so a leaked database
cannot be brute-forced cheaply on GPUs and identical passwords do not look identical.
Minimum length 10. Emails are compared lower-cased.

**Sessions.** On login the server creates a random 32-byte token, stores only its SHA-256 in `sessions`,
and sends the token in a cookie:

- `HttpOnly` (JavaScript cannot read it, so an XSS bug cannot steal it)
- `Secure` in production (HTTPS only)
- `SameSite=Lax` (not sent on cross-site POSTs)
- 30-day expiry, extended on use; logout deletes the row

A fast hash is fine for session tokens: they are random and 256 bits long, so there is nothing to guess.
Passwords are short and human-chosen, which is why they need argon2.

Server-side sessions instead of JWTs: logout, password reset and disabling a user take effect
immediately (delete the rows), and we already have a database.

**CSRF.** Requests that change data (POST, PATCH, DELETE) must carry an `Origin` header matching the
site. Together with `SameSite=Lax` this blocks forged requests from other sites.

**Login throttling.** At most 5 failed logins per email per 15 minutes; then 429.

**Sign-up.** Email + password + invite code. The code is single-use and expires after 14 days.
Only its hash is stored; the admin sees the code once when creating it.

## Authorization (what may you do)

Every company folder has an owner:

| Folder | `companies.owner_id` | Who sees it | Who may change it |
|---|---|---|---|
| Shared sample (amat, lrcx, vlo) | NULL | everyone signed in | admin only |
| User folder (also the admin's) | the user's id | that user | that user |

Every new folder starts private, the admin's too. Only the admin can turn one of their folders into a
shared sample, or take a sample back (`POST /companies/{id}/share`). The admin cannot see other
users' private folders. To see the app as a normal user, the admin uses a second, normal test account.

Rules, enforced in one dependency that every endpoint uses:

- List folders: shared + mine.
- Read (dashboard, PDF, ask, compare, answer history): shared or mine.
- Write (upload, rename, delete, move, reprocess): mine only (shared: admin only).
- Someone else's folder answers **404**, not 403, so folder ids cannot be probed. A shared sample that
  the user may read but not change answers 403.
- Compare: every company in the question must be readable by the user.
- Answer history and feedback rows carry `user_id`; each user sees only their own.

**Folder ids.** Today `company_id` is a global key chosen by the user ('lrcx') and it appears in
doc ids, chunk ids, Milvus filters and file paths. Two users could both want 'lrcx'. New folders get a
server-made prefix: `u{user_id}-{slug}` (e.g. `u7-lrcx`). The shared samples keep their ids, so evals
and scripts keep working. The UI shows the folder name and ticker, never the id.

**History from before sign-in.** Answers saved before accounts existed have no `user_id`; the admin
CLI `adopt-answers` gives them to one user (decided: the admin).

## Quotas

| Plan | Questions (Ask + Compare) | PDF uploads |
|---|---|---|
| free | 30 per day | 10 per month |
| unlimited | no limit | no limit |

- Days and months are UTC.
- A question counts when an answer is returned (a server error does not use quota).
- An upload counts when it is accepted (re-uploading the same file returns the existing document and
  does not count).
- Over the limit: 429 with the limit, the usage and when it resets. The UI shows remaining usage.
- Limits are settings, not code constants (`QUOTA_QUESTIONS_PER_DAY`, `QUOTA_UPLOADS_PER_MONTH`).

## Tables (data/app.db)

```sql
users (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT,
  plan TEXT NOT NULL DEFAULT 'free',          -- 'free' | 'unlimited'
  is_admin INTEGER NOT NULL DEFAULT 0,
  invited_by INTEGER, disabled_at TEXT, created_at TEXT NOT NULL
)
identities (                                   -- one user, many ways to sign in
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  provider TEXT NOT NULL,                      -- 'password' now; 'google', 'github' later
  subject TEXT NOT NULL,                       -- email for password; provider's user id later
  secret_hash TEXT,                            -- argon2 hash for password; NULL for OAuth
  created_at TEXT NOT NULL, UNIQUE (provider, subject)
)
sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
)
invites (
  code_hash TEXT PRIMARY KEY, created_by INTEGER, note TEXT,
  expires_at TEXT NOT NULL, used_by INTEGER, used_at TEXT, created_at TEXT NOT NULL
)
usage_events (                                 -- counted per window for quotas
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL,  -- 'question' | 'upload'
  created_at TEXT NOT NULL
)
login_failures (email TEXT NOT NULL, created_at TEXT NOT NULL)
```

Columns added by migration: `companies.owner_id`, `answers.user_id`, `feedback.user_id`.
Existing folders (amat, lrcx, vlo) stay `owner_id = NULL` (shared).

## API

| Method | Path | |
|---|---|---|
| POST | /auth/signup | email, password, invite code -> session cookie |
| POST | /auth/login | email, password -> session cookie |
| POST | /auth/logout | delete the session |
| GET | /me | user, plan, usage and limits (401 if not signed in) |
| POST | /companies/{id}/share | admin only: `{shared: true}` makes a folder a sample, `false` makes it private |

Every other endpoint requires a session (401 otherwise), except `/health` and the static frontend.

## Admin CLI (closed beta)

```
python backend/auth/admin.py create-admin --email ...
python backend/auth/admin.py invite --note "friend from UBC"       # prints the code once
python backend/auth/admin.py reset-password --email ...            # prints a temporary password, ends sessions
python backend/auth/admin.py set-plan --email ... --plan unlimited
python backend/auth/admin.py disable --email ...                   # ends sessions
python backend/auth/admin.py users
python backend/auth/admin.py unlock --email ...                    # clear the 5-failure sign-in lock
python backend/auth/admin.py adopt-answers --email ...             # answers saved before sign-in existed
```

## Frontend

- Login and sign-up screens; `GET /me` on start decides which screen to show.
- Any 401 returns to the login screen.
- Shared sample folders are marked and have no upload/rename/delete actions.
- Remaining questions and uploads are shown near the input; a 429 shows when it resets.

## Tests to write

- Password hashes verify, and the stored value is not the password.
- Sign-up needs a valid unused code; a used or expired code is refused.
- Session cookie flags; logout ends the session; disabled users are signed out.
- User A gets 404 on user B's folder, documents, PDF, summary, answers; compare with B's company is refused.
- Shared folders are readable by all and writable only by the admin.
- Quotas: the 31st question of the day is 429; unlimited plan is never limited; duplicates do not count.
- Requests without a matching Origin are refused for POST/PATCH/DELETE.

<!-- ## Build order

1. Tables, password hashing, sessions, `/auth/*`, `/me`, admin CLI
2. Ownership: `owner_id`, the access dependency on every endpoint, folder id prefix
3. Quotas
4. Frontend screens -->

## Implementation notes

- **Sign-up is one transaction.** Using the invite and creating the user commit together; if the
  email already exists, the invite stays unused. The invite is consumed by one conditional UPDATE
  (`used_by IS NULL AND expires_at > now`), so two people using the same code at once cannot both
  succeed.
- **No account enumeration.** An unknown email and a wrong password return the same message, and an
  unknown email is still checked against a dummy argon2 hash so the response time is similar.
- **Server sessions end immediately.** Resetting a password or disabling a user deletes all of that
  user's sessions.
- **Testing without signing in.** Tests replace `auth_api.current_user` with
  `app.dependency_overrides`. There is no "skip auth" setting in the app: such a switch can reach
  production by accident.

## Build order

1. Accounts API and admin CLI: tables, password hashing, sessions, invites, `/auth/*`, `/me`.
   Existing endpoints stay open in this step.
2. Frontend sign-in and sign-up screens (and a same-origin dev setup so the cookie reaches the API).
3. Require sign-in and apply ownership on every endpoint: `owner_id`, the access dependency,
   folder id prefix. Tests replace `current_user` with `app.dependency_overrides`.
4. Quotas.

Screens come before enforcement: once every endpoint requires a session, the app is unusable in a
browser until a sign-in screen exists.