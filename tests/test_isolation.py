"""테스트는 진짜 데이터 폴더를 쓰지 않는다 (conftest.py). 이 테스트가 그 약속을 지킨다."""

from pathlib import Path

import paths
import storage
import store

ROOT = Path(__file__).resolve().parents[1]


def test_tests_never_use_the_real_data_folder():
    real = (ROOT / "data").resolve()
    for p in (paths.DATA, paths.APP_DB, paths.NUMBERS_DB, Path(paths.MILVUS_URI), store.DB_PATH,
              storage.BACKEND.local_path("uploads/x.pdf")):
        assert not Path(p).resolve().is_relative_to(real), f"{p} is inside the real data folder"