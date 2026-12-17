#!/usr/bin/env bash
# Parameter Store의 /citedfinance/* 값을 읽어 .env 를 만든다 (서버에서 실행, Phase 11-4)
#   ./fetch-env.sh            -> 현재 폴더에 .env
# 비밀은 저장소에도 이미지에도 없다. 서버 디스크의 .env(관리자만 읽기)에만 잠깐 있다
set -euo pipefail
umask 077   # 새로 만드는 파일은 주인만 읽고 쓰기

aws ssm get-parameters-by-path \
  --path /citedfinance --with-decryption --region us-west-2 \
  --query "Parameters[].[Name,Value]" --output text \
  | sed -e 's#^/citedfinance/##' -e 's#\t#=#' > .env.new

mv .env.new .env
echo "wrote .env with $(wc -l < .env) settings: $(cut -d= -f1 .env | paste -sd' ')"
