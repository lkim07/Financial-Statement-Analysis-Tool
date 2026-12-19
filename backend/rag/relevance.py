"""Off-topic gate: refuse questions that are not about the chosen companies' filings, before any LLM call.

Why: the question box should not become a free general-purpose chatbot ("write me a Python script").
Every LLM call costs tokens; the quota (Phase 11-3) caps the damage, this gate avoids it.

How: the question is embedded (local model, no API cost) and compared with the chunks of the chosen
companies. If even the closest chunk is far away (cosine similarity below RELEVANCE_MIN), the question is
refused with a clear message: no routing, no retrieval, no LLM, no quota used.

The threshold comes from measurement, not a guess: evals/eval_relevance.py scores the golden (on-topic)
questions and evals/offtopic_questions.jsonl and suggests a value. RELEVANCE_MIN=0 turns the gate off.

This is one layer. The others: answers must cite the filings (checked by code), the instructions keep the
model on the filings, output length is capped, and the quota limits what any account can spend.
"""

import os

from filters import build_filter

# evals/eval_relevance.py로 잰 값 (2026-12-15, decision 055).
# 1차: 골든 질문 90개(최저 0.687) vs 엉뚱한 질문 20개(최고 0.642) -> 겹치지 않아 보였다.
# 2차: 사용자처럼 짧게 친 질문 18개를 더하자 겹쳤다 ("Who are the biggest customers?" 0.592, "EPS" 0.635).
# 길고 구체적인 골든 질문만으로 잰 첫 결과는 실제 입력을 대표하지 못했다.
# 0.55: 진짜 질문 108개 중 막는 것 0, 엉뚱한 질문 20개 중 11개를 막는다. 진짜 질문을 막는 쪽이 더 비싼 실수다
# (통과한 질문도 LLM은 문서로만 답하고, 한도 안에서만 비용이 든다). 0 = 꺼짐
RELEVANCE_MIN = float(os.environ.get("RELEVANCE_MIN", "0.55"))


def best_score(question: str, embedder, milvus, collection: str, company_ids: list[str]) -> float:
    """가장 가까운 본문 청크와의 코사인 유사도 (회사가 여럿이면 그중 가장 높은 값)."""
    vec = embedder.encode([question], normalize_embeddings=True).tolist()
    best = 0.0
    for company in company_ids:
        hits = milvus.search(collection, data=vec, limit=1, output_fields=["doc_id"],
                             filter=build_filter(None, company))[0]
        if hits:
            best = max(best, float(hits[0]["distance"]))  # COSINE: distance가 곧 유사도 (클수록 가깝다)
    return best


def off_topic(question: str, deps, company_ids: list[str], threshold: float | None = None) -> tuple[bool, float]:
    """(막을까, 점수). 기준이 0이거나 임베딩 모델이 없으면(테스트의 가짜 Deps) 막지 않는다."""
    threshold = RELEVANCE_MIN if threshold is None else threshold
    if threshold <= 0 or getattr(deps, "embedder", None) is None or getattr(deps, "milvus", None) is None:
        return False, 1.0
    score = best_score(question, deps.embedder, deps.milvus, deps.collection, company_ids)
    return score < threshold, score


def refusal(names: list[str], score: float) -> dict:
    """화면에 보여 줄 거절 (HTTP 422의 detail)."""
    who = " and ".join(names) if names else "these companies"
    return {"message": f"This question does not look like it is about {who}'s filings. This tool answers "
                       "questions from the uploaded reports (10-K, 10-Q, proxy), for example "
                       "\"Why did net income change last year?\"",
            "reason": "off_topic", "relevance": round(score, 3)}