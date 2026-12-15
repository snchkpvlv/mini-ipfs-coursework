#!/bin/sh
set -eu

BASE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$BASE_DIR"

cleanup() {
  docker compose start node1 >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "1. Загружаем файл через первую ноду..."
CID=$(curl -fsS -F "file=@README.md" http://localhost:8001/files | python -c 'import json,sys; print(json.load(sys.stdin)["cid"])')
echo "CID: $CID"

echo "2. Останавливаем первую ноду..."
docker compose stop node1

echo "3. Скачиваем файл со второй ноды..."
curl -fsS "http://localhost:8002/files/$CID" -o /tmp/ipfs-replica-test.bin

echo "4. Проверяем совпадение..."
cmp README.md /tmp/ipfs-replica-test.bin
echo "УСПЕХ: вторая нода вернула исходный файл."
