"""Document registry in SQLite: companies, documents, processing status (Phase 9, decision 033).

Why not data/sources.json any more: uploads change the registry while the server runs.
A JSON file is rewritten whole (read -> modify -> write), so two uploads finishing together
can lose one entry, and a crash mid-write corrupts the file. SQLite writes one row in a
transaction instead.

data/sources.json stays as the committed seed: `seed()` copies it into the database.

    uv run --project backend python backend/ingest/store.py seed     # create/refresh from sources.json
    uv run --project backend python backend/ingest/store.py list
"""

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from paths import APP_DB as DB_PATH, SOURCES  # noqa: E402 - 경로는 한 곳에서 (Phase 11-2)

# 처리 단계. ready만 질문과 대시보드에 쓰인다. failed는 error 칸에 이유가 남는다.
# deleting: 사용자가 지우기(또는 처리 취소)를 눌렀다. 워커가 단계 사이에서 보고 멈춘 뒤 지운다 (decision 040)
STATUSES = ("uploaded", "parsing", "chunking", "indexing", "extracting", "ready", "failed", "deleting")

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    company_id TEXT PRIMARY KEY,            -- 'amat', 'lrcx': 폴더 = 회사
    name       TEXT NOT NULL,
    ticker     TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    doc_id             TEXT PRIMARY KEY,    -- 'lrcx-10k-fy2025'
    company_id         TEXT NOT NULL REFERENCES companies(company_id),
    doc_type           TEXT NOT NULL,       -- '10-K' | '10-Q' | 'DEF 14A'
    fiscal_year        INTEGER,
    period_end         TEXT,
    file               TEXT NOT NULL,
    sha256             TEXT NOT NULL,
    exhibit_start_page INTEGER,
    source_url         TEXT NOT NULL DEFAULT '',
    filing_url         TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL,
    error              TEXT,                -- failed: 왜 실패했나
    warning            TEXT,                -- ready지만 확인이 필요한 것 (숫자 검산 실패, 폴더와 표지의 회사가 다름)
    title              TEXT,                -- 사용자가 붙인 표시 이름 (없으면 'FY2025 10-K'). 인용 라벨은 바꾸지 않는다
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    UNIQUE (company_id, sha256)             -- 같은 폴더에 같은 파일 두 번 = 하나
);
CREATE TABLE IF NOT EXISTS answers (        -- 답변 기록 (Phase 10-7): 새로고침해도 남는다
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,              -- 'ask' (폴더 하나) | 'compare' (여러 회사)
    company_ids TEXT NOT NULL,              -- JSON 목록. ask는 하나
    question    TEXT NOT NULL,
    status      TEXT NOT NULL,              -- answered | partial | no_evidence
    response    TEXT NOT NULL,              -- 화면에 보낸 답 그대로 (JSON): 하이라이트 좌표까지
    docs_key    TEXT NOT NULL,              -- 그때 그 회사들의 문서 상태. 지금과 다르면 '문서가 바뀐 뒤의 옛 답'
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (       -- 사용자 리포트: 표지 정보, 답변, 숫자가 틀렸을 때
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id     TEXT,
    kind       TEXT NOT NULL,               -- 'metadata' | 'answer' | 'number' | 'other'
    message    TEXT NOT NULL,
    context    TEXT NOT NULL DEFAULT '{}',  -- JSON: 질문, 문장, 기존 값 -> 고친 값
    created_at TEXT NOT NULL
);
"""

# 이미 만들어진 app.db에는 CREATE TABLE IF NOT EXISTS가 새 칸을 더하지 않는다.
# 그래서 칸을 추가할 때는 여기에 적는다 (아주 작은 마이그레이션).
MIGRATIONS = [("documents", "warning", "TEXT"), ("documents", "title", "TEXT"),
              ("companies", "deleting", "INTEGER NOT NULL DEFAULT 0"),  # 문서를 다 지우면 폴더도 지운다
              ("documents", "replaces", "TEXT"),  # 옮기기: 이 문서가 ready가 되면 지울 옛 문서 (decision 040)
              # 소유권 (Phase 11-3, docs/design/auth.md). owner_id NULL = 공유 샘플 (모두 읽기, 관리자만 쓰기)
              ("companies", "owner_id", "INTEGER"), ("answers", "user_id", "INTEGER"),
              ("feedback", "user_id", "INTEGER")]

UNFINISHED = ("uploaded", "parsing", "chunking", "indexing", "extracting", "deleting")  # 재시작하면 마저 한다
FEEDBACK_KINDS = ("metadata", "answer", "number", "other")

# 예전 sources.json과 같은 모양의 dict를 돌려준다. 그래서 registry.py를 쓰던 코드는 그대로 동작한다.
DOC_COLUMNS = """d.doc_id, d.company_id, c.name AS company, c.ticker, d.doc_type, d.fiscal_year, d.period_end,
    d.file, d.sha256, d.exhibit_start_page, d.source_url, d.filing_url, d.status, d.error, d.warning, d.title, d.replaces, d.updated_at"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """연결을 열고 표가 없으면 만든다. 연결은 스레드마다 따로 연다 (sqlite3 연결은 스레드 간에 공유하지 않는다)."""
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)  # 다른 연결이 쓰는 중이면 10초까지 기다린다
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite는 기본값이 OFF다
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    for table, column, kind in MIGRATIONS:
        columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            with conn:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def add_company(conn: sqlite3.Connection, company_id: str, name: str, ticker: str | None = None,
                owner_id: int | None = None) -> None:
    """owner_id: 만든 사용자. None이면 공유 샘플 (시드로 들어오는 기본 제공 회사)."""
    with conn:  # with conn = 트랜잭션: 블록이 끝나면 commit, 예외가 나면 rollback
        # 칸 이름을 적는다: 마이그레이션으로 칸이 늘어도 깨지지 않게 (VALUES만 쓰면 칸 수가 맞아야 한다)
        conn.execute("INSERT OR IGNORE INTO companies (company_id, name, ticker, owner_id, created_at)"
                     " VALUES (?, ?, ?, ?, ?)", (company_id, name, ticker, owner_id, now()))


def set_owner(conn: sqlite3.Connection, company_id: str, owner_id: int | None) -> None:
    """None = 공유 샘플로 (관리자의 '샘플로 공유'). 다시 주인을 주면 비공개로 돌아간다."""
    with conn:
        cur = conn.execute("UPDATE companies SET owner_id = ? WHERE company_id = ?", (owner_id, company_id))
    if cur.rowcount == 0:
        raise KeyError(company_id)


def add_document(conn: sqlite3.Connection, doc: dict, status: str = "uploaded") -> tuple[dict, bool]:
    """문서 한 행을 넣는다. (문서, 새로 만들었나)를 돌려준다.

    같은 회사에 같은 sha256이 이미 있으면 새로 만들지 않고 기존 문서를 돌려준다 (멱등성).
    파싱 비용이 두 번 나가지 않는다. 다른 회사 폴더라면 새 문서다.
    """
    check_status(status)
    t = now()
    try:
        with conn:
            conn.execute(
                "INSERT INTO documents (doc_id, company_id, doc_type, fiscal_year, period_end, file, sha256,"
                " exhibit_start_page, source_url, filing_url, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (doc["doc_id"], doc["company_id"], doc["doc_type"], doc.get("fiscal_year"), doc.get("period_end"),
                 doc["file"], doc["sha256"], doc.get("exhibit_start_page"), doc.get("source_url") or "",
                 doc.get("filing_url") or "", status, t, t),
            )
    except sqlite3.IntegrityError:
        same_file = conn.execute("SELECT doc_id FROM documents WHERE company_id = ? AND sha256 = ?",
                                 (doc["company_id"], doc["sha256"])).fetchone()
        if same_file:
            return get_document(conn, same_file["doc_id"]), False
        raise  # 같은 파일이 아니라 doc_id가 겹친 것: 조용히 넘기면 안 된다
    return get_document(conn, doc["doc_id"]), True


def check_status(status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown status '{status}'. allowed: {', '.join(STATUSES)}")


def set_status(conn: sqlite3.Connection, doc_id: str, status: str, error: str | None = None,
               warning: str | None = None) -> None:
    """상태를 바꾼다. error와 warning은 매번 새로 쓴다: 다시 처리하면 지난번 메시지는 지워진다."""
    check_status(status)
    with conn:
        cur = conn.execute("UPDATE documents SET status = ?, error = ?, warning = ?, updated_at = ? WHERE doc_id = ?",
                           (status, error, warning, now(), doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def update_metadata(conn: sqlite3.Connection, doc_id: str, **fields) -> None:
    """사용자가 표지에서 읽은 값을 고친다. 다시 처리해야 청크의 라벨('FY2025 10-K')에 반영된다."""
    allowed = {"doc_type", "fiscal_year", "period_end", "exhibit_start_page"}
    if not fields or set(fields) - allowed:
        raise ValueError(f"can only change: {', '.join(sorted(allowed))}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    with conn:
        cur = conn.execute(f"UPDATE documents SET {sets}, updated_at = ? WHERE doc_id = ?",
                           (*fields.values(), now(), doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def rename_document(conn: sqlite3.Connection, doc_id: str, title: str | None) -> None:
    """표시 이름만 바꾼다. 처리 결과(청크, 숫자)와 인용 라벨에는 영향이 없어서 다시 처리하지 않는다."""
    with conn:
        # updated_at은 그대로 둔다: 화면은 처리 시각으로 요약을 캐시한다. 이름만 바뀌면 숫자는 같다
        cur = conn.execute("UPDATE documents SET title = ? WHERE doc_id = ?", (title or None, doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def rename_company(conn: sqlite3.Connection, company_id: str, name: str, ticker: str | None) -> None:
    """이름과 티커만 바꾼다. company_id는 청크와 필터에 들어 있는 열쇠라 바꾸지 않는다 (decision 039)."""
    with conn:
        cur = conn.execute("UPDATE companies SET name = ?, ticker = ? WHERE company_id = ?", (name, ticker, company_id))
    if cur.rowcount == 0:
        raise KeyError(company_id)


def delete_document(conn: sqlite3.Connection, doc_id: str) -> None:
    with conn:
        conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))


def advance(conn: sqlite3.Connection, doc_id: str, status: str, error: str | None = None,
            warning: str | None = None) -> bool:
    """워커용 set_status: 지우기가 요청된 문서는 덮어쓰지 않는다. False면 지우기가 요청된 것.

    '확인하고 쓰기'를 두 번에 나누면 그 사이에 사용자가 지우기를 눌러도 다음 단계 이름으로 덮어써서
    취소가 사라진다. 조건을 UPDATE 안에 넣으면 한 번에 끝난다 (원자적).
    """
    check_status(status)
    with conn:
        cur = conn.execute("UPDATE documents SET status = ?, error = ?, warning = ?, updated_at = ?"
                           " WHERE doc_id = ? AND status != 'deleting'", (status, error, warning, now(), doc_id))
    return cur.rowcount == 1


def set_replaces(conn: sqlite3.Connection, doc_id: str, old_doc_id: str | None) -> None:
    with conn:
        conn.execute("UPDATE documents SET replaces = ? WHERE doc_id = ?", (old_doc_id, doc_id))


def moving_to(conn: sqlite3.Connection, old_doc_id: str) -> str | None:
    """이 문서를 대신할 새 문서(옮기는 중)가 있으면 그 id."""
    row = conn.execute("SELECT doc_id FROM documents WHERE replaces = ?", (old_doc_id,)).fetchone()
    return row["doc_id"] if row else None


def mark_deleting(conn: sqlite3.Connection, doc_id: str) -> None:
    with conn:
        conn.execute("UPDATE documents SET status = 'deleting', updated_at = ? WHERE doc_id = ?", (now(), doc_id))


def mark_company_deleting(conn: sqlite3.Connection, company_id: str) -> None:
    with conn:
        conn.execute("UPDATE companies SET deleting = 1 WHERE company_id = ?", (company_id,))


def delete_company(conn: sqlite3.Connection, company_id: str) -> None:
    """빈 폴더만 지운다. 문서가 남아 있으면 foreign key가 막는다. 그 회사가 들어간 답변 기록도 지운다."""
    with conn:
        conn.execute("DELETE FROM companies WHERE company_id = ?", (company_id,))
        conn.execute("DELETE FROM answers WHERE id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j"
                     " WHERE j.value = ?)", (company_id,))


# --- 답변 기록 (Phase 10-7, decision 049) ----------------------------------------------------

def docs_key(conn: sqlite3.Connection, company_ids: list[str]) -> str:
    """그 회사들의 처리 끝난 문서와 처리 시각. 문서를 올리거나, 지우거나, 다시 처리하면 바뀐다.

    이름 바꾸기는 updated_at을 바꾸지 않는다 (rename_document): 이름만 바뀌면 답도 그대로다.
    """
    marks = ", ".join("?" * len(company_ids))
    rows = conn.execute(f"SELECT doc_id, updated_at FROM documents WHERE status = 'ready' AND company_id IN ({marks})"
                        " ORDER BY doc_id", company_ids).fetchall()
    return "|".join(f"{r['doc_id']}@{r['updated_at']}" for r in rows)


def add_answer(conn: sqlite3.Connection, kind: str, company_ids: list[str], question: str, response: dict,
               user_id: int | None = None) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO answers (kind, company_ids, question, status, response, docs_key, user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, json.dumps(sorted(company_ids)), question, response.get("status", ""),
             json.dumps(response, default=str), docs_key(conn, company_ids), user_id, now()))
    return cur.lastrowid


def _answer_row(conn: sqlite3.Connection, row: sqlite3.Row, with_response: bool) -> dict:
    ids = json.loads(row["company_ids"])
    out = {"id": row["id"], "kind": row["kind"], "company_ids": ids, "question": row["question"],
           "status": row["status"], "created_at": row["created_at"],
           "stale": row["docs_key"] != docs_key(conn, ids)}
    if with_response:
        out["response"] = json.loads(row["response"])
    return out


def list_answers(conn: sqlite3.Connection, kind: str, company_id: str | None = None, limit: int = 20,
                 user_id: int | None = None) -> list[dict]:
    """최근 것부터. ask는 그 폴더의 답만. compare는 전부 (어느 회사들을 비교했는지는 company_ids에).

    user_id를 주면 그 사람의 답만 (API는 항상 준다: 남의 질문 기록은 보이지 않는다)."""
    sql = "SELECT * FROM answers WHERE kind = ?"
    args: list = [kind]
    if user_id is not None:
        sql += " AND user_id = ?"
        args.append(user_id)
    if company_id:
        sql += " AND id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j WHERE j.value = ?)"
        args.append(company_id)
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [_answer_row(conn, r, with_response=False) for r in rows]


def get_answer(conn: sqlite3.Connection, answer_id: int, user_id: int | None = None) -> dict | None:
    sql, args = "SELECT * FROM answers WHERE id = ?", [answer_id]
    if user_id is not None:  # 남의 답 id를 넣어도 없는 것과 같다 (404)
        sql += " AND user_id = ?"
        args.append(user_id)
    row = conn.execute(sql, args).fetchone()
    return _answer_row(conn, row, with_response=True) if row else None


def delete_answers(conn: sqlite3.Connection, user_id: int, answer_id: int | None = None, kind: str | None = None,
                   company_id: str | None = None) -> int:
    """사용자가 자기 답변 기록을 지운다: 하나(answer_id) 또는 한꺼번에 (kind, 그 폴더). 지운 개수를 돌려준다.

    user_id는 항상 조건에 들어간다: 남의 기록은 id를 알아도 지워지지 않는다."""
    sql, args = "DELETE FROM answers WHERE user_id = ?", [user_id]
    if answer_id is not None:
        sql += " AND id = ?"
        args.append(answer_id)
    if kind is not None:
        sql += " AND kind = ?"
        args.append(kind)
    if company_id is not None:
        sql += " AND id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j WHERE j.value = ?)"
        args.append(company_id)
    with conn:
        return conn.execute(sql, args).rowcount


def unfinished(conn: sqlite3.Connection) -> list[str]:
    """처리가 끝나지 않은 문서. 서버가 꺼질 때 하던 일이다 (고아 작업): 켜질 때 다시 대기열에 넣는다."""
    marks = ", ".join("?" * len(UNFINISHED))
    return [r["doc_id"] for r in conn.execute(
        f"SELECT doc_id FROM documents WHERE status IN ({marks}) ORDER BY created_at", UNFINISHED)]


def add_feedback(conn: sqlite3.Connection, kind: str, message: str, doc_id: str | None = None,
                 context: dict | None = None, user_id: int | None = None) -> int:
    if kind not in FEEDBACK_KINDS:
        raise ValueError(f"unknown feedback kind '{kind}'")
    with conn:
        cur = conn.execute("INSERT INTO feedback (doc_id, kind, message, context, user_id, created_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)", (doc_id, kind, message, json.dumps(context or {}), user_id, now()))
    return cur.lastrowid


def get_company(conn: sqlite3.Connection, company_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM companies WHERE company_id = ?", (company_id,)).fetchone()
    return dict(row) if row else None


def get_document(conn: sqlite3.Connection, doc_id: str) -> dict | None:
    row = conn.execute(f"SELECT {DOC_COLUMNS} FROM documents d JOIN companies c USING (company_id)"
                       " WHERE d.doc_id = ?", (doc_id,)).fetchone()
    return dict(row) if row else None


def list_documents(conn: sqlite3.Connection, company_id: str | None = None,
                   status: str | None = "ready") -> list[dict]:
    """기본은 ready 문서만. status=None이면 처리 중인 것까지 전부."""
    sql = f"SELECT {DOC_COLUMNS} FROM documents d JOIN companies c USING (company_id) WHERE 1 = 1"
    args: list = []
    if company_id:
        sql += " AND d.company_id = ?"
        args.append(company_id)
    if status:
        sql += " AND d.status = ?"
        args.append(status)
    return [dict(r) for r in conn.execute(sql + " ORDER BY d.doc_id", args)]


def list_companies(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM companies ORDER BY company_id")]


def seed(conn: sqlite3.Connection, sources: list[dict]) -> int:
    """sources.json의 문서들을 넣는다. 이미 처리를 마친 문서라서 상태는 ready. 몇 번 돌려도 같은 결과다."""
    added = 0
    for s in sources:
        company_id = s.get("company_id") or s["ticker"].lower()
        add_company(conn, company_id, s["company"], s.get("ticker"))
        _, created = add_document(conn, {**s, "company_id": company_id}, status="ready")
        added += created
    return added


def load_seed(path: Path = SOURCES) -> list[dict]:
    """커밋된 초기 문서 목록. 없으면 빈 목록: 새 서버는 빈 상태로 켜지고, 데이터는 복원이나 업로드로 채운다 (11-4)."""
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(description="SQLite document registry")
    parser.add_argument("command", choices=["seed", "list"])
    args = parser.parse_args()
    conn = connect()
    if args.command == "seed":
        print(f"added {seed(conn, load_seed())} documents to {DB_PATH}")
    for d in list_documents(conn, status=None):
        print(f"{d['company_id']:6} {d['doc_id']:20} {d['doc_type']:8} FY{d['fiscal_year']}  {d['status']}")


if __name__ == "__main__":
    main()