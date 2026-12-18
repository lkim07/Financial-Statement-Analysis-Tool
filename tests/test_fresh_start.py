"""새 서버(빈 data/)에서 앱이 켜지는지 (Phase 11-4).

첫 배포에서 서버가 두 번 연달아 못 켜졌다: 컬렉션 docs_v3가 없었고, sources.json도 없었다.
개발 PC에는 둘 다 늘 있어서 테스트가 한 번도 이 경우를 보지 못했다.
"""

from pymilvus import MilvusClient

import store
from index import ensure_collection


def test_collection_is_created_on_an_empty_milvus(tmp_path):
    milvus = MilvusClient(str(tmp_path / "milvus.db"))
    ensure_collection(milvus, "docs_v3")
    milvus.load_collection("docs_v3")       # 수정 전에는 여기서 'collection does not exist'
    ensure_collection(milvus, "docs_v3")    # 재시작: 이미 있으면 그대로 둔다
    assert milvus.has_collection("docs_v3")


def test_missing_seed_file_means_no_documents(tmp_path):
    assert store.load_seed(tmp_path / "sources.json") == []