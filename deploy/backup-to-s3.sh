#!/usr/bin/env bash
# 매일 밤 백업 (서버, Phase 11-4): 앱 컨테이너 안에서 backup.py -> 결과를 S3 backups/ 로 올린다
#   sudo ./backup-to-s3.sh          (systemd 타이머가 매일 부른다: deploy/systemd/)
# backup.py는 SQLite 온라인 백업이라 앱을 멈추지 않는다 (decision 056)
# S3에서는 수명 주기 규칙이 35일 뒤 지운다. 서버 디스크에는 최근 3개만 남긴다
set -euo pipefail
cd "$(dirname "$0")"
source ./backup.conf   # BUCKET=... (서버에서 한 번 만든다. 저장소에는 없다)

docker compose -f compose.prod.yaml exec -T app python backend/scripts/backup.py --keep 3

latest=$(ls -t data/backups/*.tar.gz | head -n 1)
aws s3 cp "$latest" "s3://$BUCKET/backups/$(basename "$latest")" --region us-west-2 --only-show-errors
echo "uploaded $(basename "$latest") ($(du -h "$latest" | cut -f1)) to s3://$BUCKET/backups/"
