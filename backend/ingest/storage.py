"""PDF 저장소 경계 (Phase 11-2b, decision 053).

PDF를 저장, 복사, 지우는 코드는 이 모듈만 부른다. 그래서 PDF가 로컬 디스크에 있든 S3에 있든
부르는 쪽은 바뀌지 않는다. 열쇠(key)는 문서 행의 `file` 칸 그대로다: 데이터 폴더 기준 상대 경로
('uploads/lrcx/lrcx-10k-fy2025.pdf'). DB를 고치지 않고 저장소만 바꿔 끼울 수 있다.

읽는 쪽은 registry.pdf_path(doc) -> local_path(key) 하나로 모인다. PyMuPDF와 LlamaParse는 '파일'이 있어야
열 수 있어서, S3 구현(11-4)은 로컬 캐시에 내려받은 경로를 준다. 하이라이트는 답마다 PDF를 열기 때문에
매번 내려받으면 느리다: 캐시에 있으면 그대로 쓴다.

DB 파일(SQLite, Milvus Lite)은 여기 오지 않는다: 파일의 일부를 고치고 잠그므로 S3에 둘 수 없다 (EBS).

    PDF_STORAGE=local   (기본) data/ 아래에 그대로
    PDF_STORAGE=s3      11-4에서 추가
"""

import os
import shutil
from pathlib import Path

from paths import DATA


class LocalStorage:
    """데이터 폴더에 그대로 둔다. 로컬 개발, 그리고 서버 디스크(EBS)만 쓸 때."""

    def __init__(self, root: Path = DATA):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = self.root / key
        # 열쇠가 데이터 폴더 밖을 가리키지 못하게 ('../../.env'): 열쇠는 사용자 입력에서 만들어진다
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError(f"key outside the data folder: {key!r}")
        return path

    def put(self, key: str, src: Path) -> None:
        """임시 파일을 그 자리로 옮긴다 (복사가 아니라 이동: 임시 파일은 남지 않는다)."""
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dst)

    def copy(self, src_key: str, dst_key: str) -> None:
        dst = self._path(dst_key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._path(src_key), dst)

    def delete(self, key: str) -> None:
        """없으면 조용히 넘어간다 (지우기는 두 번 불려도 같은 결과: 멱등)."""
        path = self._path(key)
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            # Windows는 열려 있는 파일을 지우지 못한다. 남은 PDF는 해가 없다: 지우기 전체를 실패시키지 않는다
            print(f"[storage] could not delete {path}: {e}")

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def url(self, key: str) -> str | None:
        """브라우저가 직접 받을 주소. 로컬은 없다: 서버가 파일을 보낸다."""
        return None


def from_env() -> LocalStorage:
    kind = os.environ.get("PDF_STORAGE", "local")
    if kind == "local":
        return LocalStorage()
    raise ValueError(f"unknown PDF_STORAGE '{kind}' (supported: local)")


# 서버 전체가 쓰는 저장소 하나. 테스트는 monkeypatch로 임시 폴더의 LocalStorage로 바꾼다
BACKEND = from_env()


def put(key: str, src: Path) -> None:
    BACKEND.put(key, src)


def copy(src_key: str, dst_key: str) -> None:
    BACKEND.copy(src_key, dst_key)


def delete(key: str) -> None:
    BACKEND.delete(key)


def exists(key: str) -> bool:
    return BACKEND.exists(key)


def local_path(key: str) -> Path:
    return BACKEND.local_path(key)


def url(key: str) -> str | None:
    return BACKEND.url(key)