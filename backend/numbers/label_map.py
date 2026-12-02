"""처음 보는 재무제표 라벨을 공통 키로 매핑하는 LLM (Phase 10-1b, decision 043).

LLM이 하는 일은 하나: '이 라벨은 어느 키인가' (또는 '해당 없음'). 숫자는 읽지 않는다.
받아들일지는 extract.py가 정한다: 키다운 단어 검사(KEY_HINTS) -> 검산 -> 빠진 항목 검사.

실험 (사람이 만든 정답 매핑과 비교):
    uv run --project backend python backend/numbers/label_map.py --doc vlo-10k-fy2025 --truth evals/label_truth_vlo.json
"""

import argparse
import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract  # noqa: E402

INSTRUCTIONS = """You map row labels from a company's {statement} (a 10-K financial statement) to canonical keys.

Rules:
- Use only the keys listed. If no key fits, answer null. Most cash flow rows have no key: that is expected.
- A label can come with a section prefix ("Cost of sales: Depreciation ..."). The section tells you where the row
  sits. A section prefix can also be wrong (a repeated section line after a page break): judge by the row itself.
- Never map two labels to the same key, except cost_component.
- Values are shown only to help you tell rows apart (for example a total vs one of its parts). Do not compute.
"""


class Mapping(BaseModel):
    label: str
    key: str | None


class Mappings(BaseModel):
    mappings: list[Mapping]


def describe(rows: dict[str, dict], keys: dict[str, str]) -> str:
    key_lines = "\n".join(f"- {k}: {desc}" for k, desc in keys.items())
    row_lines = "\n".join(
        f"- {label!r}: " + ", ".join(f"{p}: {v:,.2f}" for p, v in sorted(values.items(), reverse=True))
        for label, values in rows.items())
    return f"Keys:\n{key_lines}\n\nRows (label: values by year):\n{row_lines}"


def llm_mapper(llm=None, model: str | None = None):
    """extract_document(mapper=...)에 넘길 함수를 만든다. 서버는 이미 만든 OpenAI 클라이언트를 넘긴다."""
    if llm is None:
        from openai import OpenAI
        llm = OpenAI()
    model = model or os.environ.get("LABEL_MAP_MODEL") or os.environ["OPENAI_MODEL"]

    def mapper(statement: str, rows: dict[str, dict], keys: dict[str, str]) -> dict[str, str | None]:
        response = llm.responses.parse(
            model=model,
            instructions=INSTRUCTIONS.format(statement=statement.replace("_", " ")),
            input=describe(rows, keys),
            text_format=Mappings,
        )
        answer = {m.label: m.key for m in response.output_parsed.mappings}
        return {label: answer.get(label) for label in rows}  # LLM이 라벨을 바꿔 적었으면 그 줄은 버린다

    return mapper


# --- 실험 ------------------------------------------------------------------------------------

def compare(proposals: dict[str, dict], truth: dict[str, dict]) -> dict:
    """LLM 제안 vs 정답. 정답에 없는 라벨은 '키 없음(null)'이 정답이다."""
    result = {"correct": 0, "total": 0, "wrong": []}
    for statement, mapping in proposals.items():
        expected = truth.get(statement, {})
        for label, key in mapping.items():
            want = expected.get(label)
            result["total"] += 1
            if key == want:
                result["correct"] += 1
            else:
                result["wrong"].append(f"{statement}: '{label}' -> {key} (truth: {want})")
    return result


def experiment(doc_id: str, truth_path: Path, parser: str = "llamaparse") -> None:
    from registry import chunks_path, get_doc

    chunks = extract.load_chunks(chunks_path(get_doc(doc_id), parser))
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    empty = {s: {} for s in extract.STATEMENTS}  # 배운 매핑 없이: 사전만 있는 상태에서 시작
    _, unknown, _ = extract.extract_all(chunks, doc_id, empty)

    mapper = llm_mapper()
    proposals = {s: mapper(s, rows, extract.CANONICAL[s]) for s, rows in unknown.items() if rows}
    raw = compare(proposals, truth)
    print(f"LLM raw: {raw['correct']}/{raw['total']} labels match the truth")
    for w in raw["wrong"]:
        print(f"  [wrong] {w}")

    accepted, rejected = extract.screen(proposals)
    print(f"keyword guard rejected {len(rejected)}")
    for r in rejected:
        print(f"  [rejected] {r}")

    for name, mapping in [("LLM (after guard)", accepted), ("truth", truth)]:
        facts, _, conflicts = extract.extract_all(chunks, doc_id, mapping)
        errors, gaps = extract.evaluate(facts, conflicts)
        print(f"{name}: checks {'OK' if not errors else f'{len(errors)} failed'}, "
              f"coverage {'OK' if not gaps else '; '.join(gaps)}")
        for e in errors[:5]:
            print(f"  [check] {e}")

    # 검산이 무엇을 못 잡는지: 정답에서 일부러 두 줄을 맞바꿔 본다
    swapped = {s: dict(m) for s, m in truth.items()}
    inc = swapped["income_statement"]
    ga = next(k for k, v in inc.items() if v == "general_admin")
    other = next(k for k, v in inc.items() if v == "other_operating_expenses")
    inc[ga], inc[other] = "other_operating_expenses", "general_admin"
    facts, _, conflicts = extract.extract_all(chunks, doc_id, swapped)
    errors, gaps = extract.evaluate(facts, conflicts)
    _, guard = extract.screen(swapped)
    print(f"swap G&A <-> other opex: checks {'OK' if not errors else 'failed'}, keyword guard rejected {len(guard)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--truth", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
    experiment(args.doc, args.truth)


if __name__ == "__main__":
    main()