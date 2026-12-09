"""한 문서의 청크를 쪽 번호로 골라 그대로 보여 준다 (추출 규칙을 만들 때 실제 표 모양을 보려고).

    uv run --project backend python backend/ingest/show_chunks.py --doc vlo-10q-2026-09-30 --page 4 --page 8
"""

import argparse
import json

from registry import chunks_path, get_doc


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--page", type=int, action="append", required=True, help="PDF page (repeatable)")
    parser.add_argument("--parser", default="llamaparse")
    args = parser.parse_args()

    path = chunks_path(get_doc(args.doc), args.parser)
    for line in path.read_text(encoding="utf-8").splitlines():
        chunk = json.loads(line)
        if chunk["page"] in args.page:
            print(f"\n=== {chunk['chunk_id']} [{chunk['type']}] p{chunk['page']} {chunk.get('section', '')} "
                  f"| {chunk.get('heading') or ''}")
            print(chunk["text"])


if __name__ == "__main__":
    main()