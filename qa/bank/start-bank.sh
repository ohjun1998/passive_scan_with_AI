#!/usr/bin/env bash
set -euo pipefail
# This job receives a fresh Actions VM. Only the build step needs public networking.
upstream_sha=4bb7cd5f46921959f034455e5615782481966177
source_dir=$(mktemp -d)
trap 'rm -rf -- "$source_dir"' EXIT
curl --retry 3 --fail --silent --show-error --location "https://codeload.github.com/Commando-X/vuln-bank/tar.gz/$upstream_sha" | tar -xz -C "$source_dir" --strip-components=1
docker build --tag bank-qa-app "$source_dir"
docker pull postgres:13
docker network create --internal passive-lab >/dev/null
db_password=$(openssl rand -hex 20)
docker run -d --network passive-lab --name db -e POSTGRES_DB=vulnerable_bank -e POSTGRES_PASSWORD="$db_password" postgres:13 >/dev/null
for _ in $(seq 1 90); do
  if docker exec db pg_isready -q -h 127.0.0.1 -U postgres -d vulnerable_bank; then break; fi
  sleep 1
done
docker exec db pg_isready -q -h 127.0.0.1 -U postgres -d vulnerable_bank
docker run -d --network passive-lab --name site -e DB_HOST=db -e DB_NAME=vulnerable_bank -e DB_USER=postgres -e DB_PASSWORD="$db_password" -e DEEPSEEK_API_KEY=offline-placeholder bank-qa-app >/dev/null
