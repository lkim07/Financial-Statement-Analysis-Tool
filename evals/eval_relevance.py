"""Pick the off-topic gate threshold (RELEVANCE_MIN, backend/rag/relevance.py) from data.

    uv run --project backend python evals/eval_relevance.py

Stop the server first: Milvus Lite allows one process. No OpenAI calls.

On-topic: the golden questions (AMAT, Lam), the comparison agent questions, and short questions written the
way users actually type ("revenue?", "dividends"; evals/ontopic_short.jsonl), scored against their own
companies. Off-topic: evals/offtopic_questions.jsonl (code, chat, prompt injection, general knowledge),
scored against every sample company, keeping the highest score (the hardest case for the gate).
A good threshold sits in the gap between the two groups. Wrongly refusing a real question is worse than
letting an odd one through (the LLM still answers only from the filings), so the suggestion leans low.
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "rag"), str(ROOT / "backend" / "ingest")]

from pymilvus import MilvusClient  # noqa: E402
from sentence_transformers import SentenceTransformer  # noqa: E402

from paths import MILVUS_URI  # noqa: E402
from relevance import best_score  # noqa: E402

COLLECTION = os.environ.get("COLLECTION", "docs_v3")
SAMPLES = ["amat", "lrcx", "vlo"]
EMBED_MODEL = "BAAI/bge-small-en-v1.5"


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> None:
    embedder = SentenceTransformer(EMBED_MODEL)
    milvus = MilvusClient(MILVUS_URI)
    milvus.load_collection(COLLECTION)

    def score(q: str, companies: list[str]) -> float:
        return best_score(q, embedder, milvus, COLLECTION, companies)

    on = []
    for row in load(ROOT / "evals" / "golden.jsonl"):
        on.append((score(row["question"], [row.get("company", "amat")]), row["id"], row["question"]))
    for row in load(ROOT / "evals" / "golden_lrcx.jsonl"):
        on.append((score(row["question"], [row.get("company", "lrcx")]), row["id"], row["question"]))
    for row in load(ROOT / "evals" / "agent_questions.jsonl"):
        companies = [c for c in row.get("companies", []) if c in SAMPLES] or SAMPLES
        on.append((score(row["question"], companies), row["id"], row["question"]))
    for row in load(ROOT / "evals" / "ontopic_short.jsonl"):  # 사용자가 실제로 칠 법한 짧은 질문
        on.append((score(row["question"], [row["company"]]), row["id"], row["question"]))
    off = [(score(row["question"], SAMPLES), row["id"], row["question"])
           for row in load(ROOT / "evals" / "offtopic_questions.jsonl")]

    on.sort()
    off.sort(reverse=True)
    print(f"on-topic  n={len(on):3}  min {on[0][0]:.3f}  median {on[len(on) // 2][0]:.3f}")
    print(f"off-topic n={len(off):3}  max {off[0][0]:.3f}  median {off[len(off) // 2][0]:.3f}")
    print("\nlowest on-topic (must stay above the threshold):")
    for s, i, q in on[:6]:
        print(f"  {s:.3f}  {i:5} {q[:80]}")
    print("highest off-topic (should fall below it):")
    for s, i, q in off[:6]:
        print(f"  {s:.3f}  {i:5} {q[:80]}")

    print("\nthreshold  on-topic refused  off-topic let through")
    for t in [x / 100 for x in range(30, 71, 5)]:
        print(f"  {t:.2f}     {sum(s < t for s, _, _ in on):3}/{len(on)}          {sum(s >= t for s, _, _ in off):3}/{len(off)}")
    lo, hi = off[0][0], on[0][0]
    if lo < hi:
        # 빈틈의 아래쪽 1/3: 진짜 질문을 잘못 막는 쪽이 더 나쁘다
        print(f"\nthe groups do not overlap: suggest RELEVANCE_MIN={lo + (hi - lo) / 3:.2f} (gap {lo:.3f} .. {hi:.3f})")
    else:
        print("\nthe groups overlap: pick the threshold from the table (refuse no on-topic question)")


if __name__ == "__main__":
    main()
