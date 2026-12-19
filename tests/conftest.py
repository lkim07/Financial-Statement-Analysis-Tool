"""테스트 공통 설정.

1. 테스트가 backend/ingest와 evals의 모듈을 import할 수 있게 경로를 추가한다.
2. 테스트는 진짜 데이터 폴더(data/)를 절대 건드리지 않는다 (Phase 11-3에서 발견한 사고).
   test_api.py가 진짜 app.db에 가짜 답변을 저장하고(이 행이 새로고침 흰 화면을 만들었다),
   test_quarterly.py가 진짜 data/uploads/vlo/vlo-10q-2026-09-30.pdf를 가짜 PDF로 덮어썼다.
   테스트마다 임시 폴더를 기억해서 넘기는 방식은 하나만 빠뜨려도 사고가 난다. 그래서 테스트가 시작될 때
   (어떤 backend 모듈보다 먼저) DATA_DIR을 임시 폴더로 바꾼다: paths.py가 모든 경로를 여기서 만든다.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# backend 모듈을 import하기 전에 해야 한다: paths.py는 import될 때 경로를 정한다
_TEST_DATA = Path(tempfile.mkdtemp(prefix="fsa-test-data-"))
shutil.copy(ROOT / "data" / "sources.json", _TEST_DATA / "sources.json")  # 커밋된 초기 데이터만 복사한다
os.environ["DATA_DIR"] = str(_TEST_DATA)
for key in ("APP_DB", "NUMBERS_DB", "MILVUS_URI", "PDF_STORAGE"):  # .env의 값이 섞이지 않게
    os.environ.pop(key, None)

sys.path[:0] = [str(ROOT / "backend" / "ingest"), str(ROOT / "backend" / "rag"), str(ROOT / "backend" / "numbers"),
                str(ROOT / "backend" / "api"), str(ROOT / "evals")]


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_DATA, ignore_errors=True)