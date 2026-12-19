"""Usage quotas for the closed beta (Phase 11-3 step 4, decision 054, docs/design/auth.md).

    free       30 questions a day (Ask and Compare together), 10 PDF uploads a month
    unlimited  no limits

Why: every question costs OpenAI tokens and every upload costs LlamaParse credits.
Days and months are UTC. Limits are settings (QUOTA_QUESTIONS_PER_DAY, QUOTA_UPLOADS_PER_MONTH).

What counts: a question when an answer comes back (a server error does not use quota), an upload when it is
accepted (sending the same file again does not count). Checking and recording are separate steps, so two
requests sent at the same moment can go one over the limit: acceptable for a beta, and simpler than
reserving quota before every call.
"""

import os
from datetime import datetime, timezone

import accounts

KINDS = {
    "question": {"limit": int(os.environ.get("QUOTA_QUESTIONS_PER_DAY", "30")), "window": "day"},
    "upload": {"limit": int(os.environ.get("QUOTA_UPLOADS_PER_MONTH", "10")), "window": "month"},
}


class QuotaExceeded(Exception):
    def __init__(self, kind: str, limit: int, used: int, resets_at: str):
        self.kind, self.limit, self.used, self.resets_at = kind, limit, used, resets_at
        what = "questions today" if kind == "question" else "uploads this month"
        super().__init__(f"you have used all {limit} {what} on the free plan; it resets at {resets_at} (UTC)")

    def detail(self) -> dict:
        return {"message": str(self), "kind": self.kind, "limit": self.limit, "used": self.used,
                "resets_at": self.resets_at}


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).replace(microsecond=0)


def window(kind: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """(시작, 다음 시작). day: 오늘 0시 UTC부터. month: 이번 달 1일 0시 UTC부터."""
    t = _now(now)
    if KINDS[kind]["window"] == "day":
        start = t.replace(hour=0, minute=0, second=0)
        nxt = start.fromordinal(start.toordinal() + 1).replace(tzinfo=timezone.utc)
    else:
        start = t.replace(day=1, hour=0, minute=0, second=0)
        nxt = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    return start, nxt


def used(conn, user_id: int, kind: str, now: datetime | None = None) -> int:
    start, _ = window(kind, now)
    return conn.execute("SELECT COUNT(*) FROM usage_events WHERE user_id = ? AND kind = ? AND created_at >= ?",
                        (user_id, kind, start.isoformat())).fetchone()[0]


def limit_for(user: dict, kind: str) -> int | None:
    return None if user.get("plan") == "unlimited" else KINDS[kind]["limit"]


def status(conn, user: dict, now: datetime | None = None) -> dict:
    """화면용: {question: {used, limit, resets_at}, upload: {...}}. limit None = 무제한."""
    out = {}
    for kind in KINDS:
        _, nxt = window(kind, now)
        out[kind] = {"used": used(conn, user["id"], kind, now), "limit": limit_for(user, kind),
                     "resets_at": nxt.isoformat()}
    return out


def check(conn, user: dict, kind: str, now: datetime | None = None) -> None:
    """한도에 닿았으면 QuotaExceeded. 일을 시작하기 전에 부른다 (돈이 나가기 전에)."""
    limit = limit_for(user, kind)
    if limit is None:
        return
    n = used(conn, user["id"], kind, now)
    if n >= limit:
        raise QuotaExceeded(kind, limit, n, window(kind, now)[1].isoformat())


def record(conn, user_id: int, kind: str, now: datetime | None = None) -> None:
    """일이 끝난 뒤에 부른다 (답이 나왔을 때, 업로드를 받았을 때)."""
    with conn:
        conn.execute("INSERT INTO usage_events (user_id, kind, created_at) VALUES (?, ?, ?)",
                     (user_id, kind, _now(now).isoformat()))


def connect():
    return accounts.connect()
