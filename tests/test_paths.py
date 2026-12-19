"""데이터 경로는 paths.py 한 곳에서 (Phase 11-2, decision 052).

같은 파일을 가리키는 경로가 두 모듈에 따로 적혀 있으면, 하나만 바뀌었을 때 쓰는 곳과 읽는 곳이 갈라진다.
오류는 나지 않고 "근거 없음"이나 빈 대시보드가 나온다. 그래서 (1) 환경변수 하나로 모두가 같이 움직이는지,
(2) 코드에 "data/..." 경로가 다시 생기지 않았는지 검사한다.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


def test_one_env_var_moves_every_module(tmp_path):
    # 새 프로세스: 모듈은 import할 때 경로를 정한다. 이 테스트 프로세스에는 이미 import돼 있을 수 있다
    code = """
import json, sys
sys.path[:0] = [r"{b}/ingest", r"{b}/numbers"]
import paths, store, registry, extract, bridge
print(json.dumps({{
    "app_db": str(store.DB_PATH), "registry_data": str(registry.DATA),
    "numbers_extract": str(extract.DB_PATH), "numbers_bridge": str(bridge.DB_PATH),
    "label_map": str(extract.LABEL_MAP_PATH), "milvus": paths.MILVUS_URI,
}}))
""".format(b=BACKEND.as_posix())
    env = {**os.environ, "DATA_DIR": str(tmp_path / "vol")}
    for key in ("APP_DB", "NUMBERS_DB", "MILVUS_URI"):
        env.pop(key, None)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    got = json.loads(out.stdout.strip().splitlines()[-1])
    vol = tmp_path / "vol"
    assert Path(got["app_db"]) == vol / "app.db"
    assert Path(got["registry_data"]) == vol
    assert Path(got["numbers_extract"]) == Path(got["numbers_bridge"]) == vol / "numbers.db"  # 쓰는 곳 = 읽는 곳
    assert Path(got["label_map"]) == vol / "label_map.json"
    assert Path(got["milvus"]) == vol / "milvus.db"


DATA_LITERAL = re.compile(r"""["']data/|Path\(\s*["']data["']\s*\)""")
ALLOWED = {BACKEND / "ingest" / "paths.py"}


def test_no_data_paths_outside_paths_py():
    offenders = []
    for path in BACKEND.rglob("*.py"):
        if ".venv" in path.parts or "scripts" in path.parts or path in ALLOWED:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if DATA_LITERAL.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not offenders, "write data paths in backend/ingest/paths.py:\n" + "\n".join(offenders)