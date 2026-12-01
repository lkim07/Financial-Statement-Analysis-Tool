"""Company boundaries in routing and bridges (Phase 9-4, decision 036).

AMAT and Lam both have a FY2025 10-K. Routing and bridges pick documents by fiscal year with a dict,
so a mixed registry silently keeps only one of them. They must refuse a mixed registry.
"""

import pytest

from decompose import bridge_source
from router import route_docs

AMAT = [{"doc_id": "amat-10k-fy2025", "company_id": "amat", "doc_type": "10-K", "fiscal_year": 2025},
        {"doc_id": "amat-10k-fy2024", "company_id": "amat", "doc_type": "10-K", "fiscal_year": 2024},
        {"doc_id": "amat-def14a-2026", "company_id": "amat", "doc_type": "DEF 14A", "fiscal_year": 2025}]
LAM = [{"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "doc_type": "10-K", "fiscal_year": 2025}]


def test_one_company_routes_as_before():
    assert route_docs("Why did net income decrease?", AMAT) == ["amat-10k-fy2025"]
    assert route_docs("Why did net income increase?", LAM) == ["lrcx-10k-fy2025"]


def test_mixed_registry_is_refused_not_overwritten():
    # 막지 않으면 by_year[2025]에 나중 것(lrcx)이 남아서 AMAT 질문이 Lam 문서로 간다
    with pytest.raises(ValueError, match="several companies"):
        route_docs("Why did net income decrease?", AMAT + LAM)
    with pytest.raises(ValueError, match="several companies"):
        bridge_source("Why did net income decrease?", AMAT + LAM)


def test_company_registry_scopes_and_unknown_folder_is_an_error():
    pytest.importorskip("pymupdf")  # service.py imports highlights
    from service import Deps, company_registry

    deps = Deps(embedder=None, milvus=None, llm=None, model="m", router_model="m", collection="c",
                registry=AMAT + LAM)
    assert [d["doc_id"] for d in company_registry(deps, "lrcx")] == ["lrcx-10k-fy2025"]
    with pytest.raises(LookupError):
        company_registry(deps, "nope")