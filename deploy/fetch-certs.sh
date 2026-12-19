#!/usr/bin/env bash
# Cloudflare Origin 인증서와 키를 Parameter Store(/citedfinance-tls)에서 받아 certs/ 에 둔다 (서버에서, Phase 11-4)
#   sudo ./fetch-certs.sh
set -euo pipefail
umask 077   # 새 파일과 폴더는 root만 읽고 쓰기

mkdir -p certs
aws ssm get-parameter --name /citedfinance-tls/origin-cert --region us-west-2 \
  --query Parameter.Value --output text > certs/origin.pem
aws ssm get-parameter --name /citedfinance-tls/origin-key --with-decryption --region us-west-2 \
  --query Parameter.Value --output text > certs/origin.key

head -n 1 certs/origin.pem
echo "wrote certs/origin.pem and certs/origin.key"