#!/bin/sh
set -eu

BASE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$BASE_DIR"

TMP_FILE="$(mktemp)"
DOWNLOADED_FILE="$(mktemp)"
WAS_STOPPED=0

cleanup() {
  if [ "$WAS_STOPPED" -eq 1 ]; then
    docker compose start node1 >/dev/null 2>&1 || true
  fi
  rm -f "$TMP_FILE" "$DOWNLOADED_FILE"
}
trap cleanup EXIT INT TERM

echo "Ожидаем готовности обеих нод..."
i=0
until curl -fsS http://localhost:8001/health >/dev/null &&
      curl -fsS http://localhost:8002/health >/dev/null; do
  i=$((i + 1))
  if [ "$i" -ge 30 ]; then
    echo "Ноды не запустились за 30 секунд" >&2
    exit 1
  fi
  sleep 1
done

printf 'Проверка репликации Mini IPFS\\nВремя: %s\\n' "$(date)" > "$TMP_FILE"

echo "1. Загружаем файл на первую ноду"
UPLOAD_RESULT="$(curl -fsS -F "file=@$TMP_FILE" http://localhost:8001/files)"
CID="$(printf '%s' "$UPLOAD_RESULT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["cid"])')"
printf '%s' "$UPLOAD_RESULT" | python3 -c '
import json,sys
result=json.load(sys.stdin)
replicas=result.get("replication", [])
if not any(item.get("node_id") == "node2" and item.get("status") == "replicated" for item in replicas):
    raise SystemExit("Ошибка: node2 не подтвердила получение реплики: " + repr(replicas))
'
echo "CID: $CID"

echo "2. Вторая нода подтвердила получение реплики"
curl -fsS http://localhost:8001/nodes

echo "3. Останавливаем первую ноду"
docker compose stop node1
WAS_STOPPED=1

echo "4. Скачиваем файл со второй ноды"
curl -fsS "http://localhost:8002/files/$CID" -o "$DOWNLOADED_FILE"

echo "5. Сравниваем содержимое"
cmp "$TMP_FILE" "$DOWNLOADED_FILE"
echo "УСПЕХ: вторая нода вернула исходный файл после остановки первой."
