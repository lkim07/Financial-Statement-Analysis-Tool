"""데이터 경로는 여기 한 곳에만 적는다 (Phase 11-2, decision 052).

예전에는 "data/numbers.db"가 bridge.py와 extract.py에, "data/milvus.db"가 index.py와 answer.py에 따로
적혀 있었다. 한쪽만 바꾸면 쓰는 곳과 읽는 곳이 다른 파일을 보게 되고, 오류 없이 "근거 없음"이나 빈 대시보드가
나온다. 모든 경로는 환경변수로 바꿀 수 있고, 기본값은 예전과 같다 (로컬 개발은 그대로 돈다).

    DATA_DIR    데이터 폴더 (기본 data). Docker에서는 볼륨이 붙는 자리
    APP_DB      레지스트리, 답변 기록 (기본 DATA_DIR/app.db)
    NUMBERS_DB  재무제표 숫자 (기본 DATA_DIR/numbers.db)
    MILVUS_URI  파일 경로면 Milvus Lite, http(s)://로 시작하면 Milvus 서버나 Zilliz Cloud
"""

import os
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "data"))
APP_DB = Path(os.environ.get("APP_DB") or DATA / "app.db")
NUMBERS_DB = Path(os.environ.get("NUMBERS_DB") or DATA / "numbers.db")
MILVUS_URI = os.environ.get("MILVUS_URI") or (DATA / "milvus.db").as_posix()
SOURCES = DATA / "sources.json"  # 커밋된 초기 데이터 (기본 제공 문서)
LABEL_MAP = DATA / "label_map.json"  # LLM이 배운 라벨 매핑 (런타임 데이터)