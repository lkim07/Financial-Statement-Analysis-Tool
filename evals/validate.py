"""golden.jsonl 검증 스크립트.

사용법:
    python evals/validate.py evals/golden.jsonl
    python evals/validate.py evals/golden.jsonl --check-quotes

1단계(항상): 각 줄이 JSON인지, 필수 필드와 타입이 맞는지 검사한다.
2단계(--check-quotes): evidence의 quote가 그 문서(doc)의 그 page에 정말 있는지 PDF에서 확인한다.
                       문서 파일 위치는 data/sources.json에서 찾는다.
"""

import argparse
import json
import re
import sys
from pathlib import Path

# 질문 유형은 이 네 가지만 허용한다. 라우터를 평가할 때 정답 라벨로 쓸 값이다.
DEFAULT_DOC = "amat-10k-fy2025"  # doc이 없는 근거는 FY2025 10-K의 것이다

VALID_TYPES = {"why", "numeric", "compare", "unanswerable"}

# 필드 이름 -> 기대하는 파이썬 타입
REQUIRED_FIELDS = {
    "id": str,
    "type": str,
    "question": str,
    "answer": str,
    "evidence": list,
    "numbers": dict,
}


def validate_row(row: dict) -> list[str]:
    """한 줄(질문 하나)을 검사하고, 발견한 문제를 문자열 목록으로 돌려준다."""
    errors = []

    # 1) 필수 필드가 있고 타입이 맞는가
    for field, expected_type in REQUIRED_FIELDS.items():
        if field not in row:
            errors.append(f"'{field}' 필드가 없음")
        elif not isinstance(row[field], expected_type):
            errors.append(f"'{field}'는 {expected_type.__name__}이어야 함")

    # 타입이 틀렸으면 아래 검사는 의미가 없으니 여기서 멈춘다
    if errors:
        return errors

    # 2) type 값이 허용된 것인가
    if row["type"] not in VALID_TYPES:
        errors.append(f"type '{row['type']}'은 {sorted(VALID_TYPES)} 중 하나여야 함")

    # 3) 답 없는 질문은 근거가 비어 있어야 하고, 나머지는 근거가 최소 1개 있어야 한다
    if row["type"] == "unanswerable" and row["evidence"]:
        errors.append("unanswerable인데 evidence가 있음")
    if row["type"] != "unanswerable" and not row["evidence"]:
        errors.append("evidence가 비어 있음")

    # 4) evidence 하나하나(와 그 alternatives)가 page(양의 정수)와 quote(비어 있지 않은 문자열)를 갖는가
    for i, ev in enumerate(row["evidence"]):
        alternatives = ev.get("alternatives", [])
        if not isinstance(alternatives, list):
            errors.append(f"evidence[{i}].alternatives는 리스트여야 함")
            alternatives = []
        for label, option in [(f"evidence[{i}]", ev)] + [
            (f"evidence[{i}].alternatives[{j}]", alt) for j, alt in enumerate(alternatives)
        ]:
            page = option.get("page")
            if not isinstance(page, int) or page < 1:
                errors.append(f"{label}.page는 1 이상의 정수여야 함")
            if "doc" in option and not isinstance(option["doc"], str):
                errors.append(f"{label}.doc은 문자열(doc_id)이어야 함")
            if not option.get("quote"):
                errors.append(f"{label}.quote가 비어 있음")

    # 5) numbers의 값은 모두 숫자여야 한다 (bool은 int의 하위 타입이라 따로 막는다)
    for key, value in row["numbers"].items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"numbers['{key}']가 숫자가 아님")

    return errors


def normalize(text: str) -> str:
    """공백, 줄바꿈을 한 칸으로 합친다. PDF 텍스트는 줄바꿈 위치가 제멋대로라서 필요하다."""
    return re.sub(r"\s+", " ", text).strip()


def check_quotes(rows: list[dict]) -> list[str]:
    """evidence의 quote가 그 문서의 그 page에 실제로 있는지 PDF를 열어 확인한다.

    문서는 evidence의 doc(없으면 FY2025 10-K)으로 정하고, 파일 위치는 data/sources.json과 data/app.db에서 찾는다.
    """
    import pymupdf  # --check-quotes를 쓸 때만 필요하므로 여기서 import한다

    sources = {d["doc_id"]: d for d in json.loads(Path("data/sources.json").read_text(encoding="utf-8-sig"))}
    app_db = Path("data/app.db")  # 업로드한 문서(Phase 9)는 sources.json이 아니라 레지스트리 DB에만 있다
    if app_db.exists():
        import sqlite3
        with sqlite3.connect(app_db) as conn:
            sources |= {doc_id: {"doc_id": doc_id, "file": file}
                        for doc_id, file in conn.execute("SELECT doc_id, file FROM documents")}
    pages_by_doc = {}  # 문서마다 페이지 텍스트를 한 번만 뽑아 둔다

    def pages_of(doc_id: str) -> list[str] | None:
        if doc_id not in pages_by_doc:
            if doc_id not in sources:
                return None
            pdf = pymupdf.open(Path("data") / sources[doc_id]["file"])
            pages_by_doc[doc_id] = [normalize(page.get_text()) for page in pdf]
        return pages_by_doc[doc_id]

    errors = []
    for row in rows:
        options = [opt for ev in row.get("evidence", []) for opt in [ev, *ev.get("alternatives", [])]]
        for ev in options:
            doc_id = ev.get("doc", DEFAULT_DOC)
            pages = pages_of(doc_id)
            if pages is None:
                errors.append(f"{row['id']}: 등록되지 않은 문서 '{doc_id}'")
                continue
            page = ev.get("page")
            if not isinstance(page, int) or not 1 <= page <= len(pages):
                errors.append(f"{row['id']}: {doc_id} p{page}는 PDF 범위(1~{len(pages)}) 밖")
                continue
            if normalize(ev["quote"]) not in pages[page - 1]:
                errors.append(f"{row['id']}: {doc_id} p{page}에서 quote를 찾지 못함 -> {ev['quote']!r}")
    return errors


def check_chunk_quotes(rows: list[dict], parser: str = "llamaparse") -> list[str]:
    """evidence의 quote가 그 문서의 청크 중 하나에 그대로 있는지 (평가와 같은 정규화로).

    --check-quotes는 PDF 텍스트(PyMuPDF)와 대조한다. 그런데 표는 파서마다 읽는 순서가 다르다:
    PyMuPDF는 열 단위로 "29,649,352 27,799,212"처럼 붙여 읽지만, LlamaParse는 행 단위라
    두 숫자가 다른 행에 있다. PDF 검사를 통과해도 평가에서 영원히 못 찾는 quote가 생긴다 (q53).
    청크 파일이 없는 문서는 건너뛴다 (CI에는 청크가 없다).
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from textnorm import norm

    chunks_by_doc = {}

    def chunks_of(doc_id: str) -> list[str] | None:
        if doc_id not in chunks_by_doc:
            path = Path("data/chunks") / doc_id / f"{parser}.jsonl"
            chunks_by_doc[doc_id] = ([norm(json.loads(line)["text"]) for line in
                                      path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
                                     if path.exists() else None)
        return chunks_by_doc[doc_id]

    errors = []
    for row in rows:
        for ev in row.get("evidence", []):
            options = [ev, *ev.get("alternatives", [])]
            found, checked = False, False
            for opt in options:
                chunks = chunks_of(opt.get("doc", DEFAULT_DOC))
                if chunks is None:
                    continue
                checked = True
                if any(norm(opt["quote"]) in c for c in chunks):
                    found = True
            if checked and not found:
                errors.append(f"{row['id']}: 어느 청크에서도 찾지 못함 (원래 위치와 대안 모두) -> {ev['quote']!r}")
            # 대안 하나하나도 확인: 찾을 수 없는 대안은 쓸모가 없다
            for opt in ev.get("alternatives", []):
                chunks = chunks_of(opt.get("doc", DEFAULT_DOC))
                if chunks is not None and not any(norm(opt["quote"]) in c for c in chunks):
                    errors.append(f"{row['id']}: 대안 quote가 청크에 없음 -> {opt['quote']!r}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="golden.jsonl 검증")
    parser.add_argument("path", type=Path)
    parser.add_argument("--check-quotes", action="store_true", help="quote를 원본 PDF와 대조 (data/sources.json 사용)")
    parser.add_argument("--check-chunks", action="store_true",
                        help="quote가 청크(data/chunks/<doc>/llamaparse.jsonl)에 평가와 같은 정규화로 있는지 확인")
    args = parser.parse_args()

    rows, errors, seen_ids = [], [], set()

    # jsonl은 "한 줄 = JSON 하나"이므로 줄 단위로 읽는다
    with args.path.open(encoding="utf-8-sig") as f:  # BOM이 있어도 읽는다
        for line_no, line in enumerate(f, start=1):
            if not line.strip():
                continue  # 빈 줄은 건너뛴다
            try:
                row = json.loads(line)
            except json.JSONDecodeError as e:
                errors.append(f"{line_no}번째 줄: JSON 파싱 실패 ({e.msg})")
                continue

            for err in validate_row(row):
                errors.append(f"{line_no}번째 줄 ({row.get('id', '?')}): {err}")

            # id가 겹치면 평가 결과를 질문에 매칭할 수 없다
            if row.get("id") in seen_ids:
                errors.append(f"{line_no}번째 줄: id '{row['id']}' 중복")
            seen_ids.add(row.get("id"))
            rows.append(row)

    if args.check_quotes:
        errors += check_quotes(rows)
    if args.check_chunks:
        errors += check_chunk_quotes(rows)

    if errors:
        print(f"문제 {len(errors)}개 발견:")
        for err in errors:
            print("  -", err)
        return 1  # 0이 아닌 종료 코드 = 실패. 나중에 CI가 이 값을 보고 빌드를 멈춘다

    counts = {t: sum(r["type"] == t for r in rows) for t in sorted(VALID_TYPES)}
    print(f"OK: 질문 {len(rows)}개, 유형별 {counts}")
    # 초안(source: claude-draft) 중 사람이 아직 검증하지 않은 것
    unverified = [r["id"] for r in rows if r.get("verified") is False]
    if unverified:
        print(f"아직 검증 안 됨 {len(unverified)}개: {', '.join(unverified)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
