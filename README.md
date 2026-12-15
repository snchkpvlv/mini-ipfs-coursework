# Упрощённое IPFS-хранилище

## Требования
- Docker
- Docker Compose

## Запуск проекта
В корневой папке проекта выполните:

```bash
docker compose up --build -d
```

Запустятся две IPFS-ноды и сервис uploader.

## Документация Swagger
- Uploader: http://localhost:8000/docs
- Нода 1: http://localhost:8001/docs
- Нода 2: http://localhost:8002/docs

## Создание и загрузка файла
Откройте http://localhost:8000/docs, выберите `POST /upload` и нажмите **Try it out**, затем **Execute**.
Сервис самостоятельно создаст текстовый файл и отправит его на первую ноду. В ответе будет CID.

## Загрузка собственного файла
```bash
curl -F "file=@имя_файла" http://localhost:8001/files
```

Скачивание по CID:
```bash
curl http://localhost:8001/files/CID -o downloaded_file
```

## Юнит-тесты
Установите зависимости в Python-окружение и выполните из корня проекта:

```bash
pip install -r requirements.txt
pytest -q
```

## Интеграционный тест репликации
Сначала запустите контейнеры командой `docker compose up --build -d`, затем выполните:

```bash
sh scripts/integration_test.sh
```

Скрипт загружает файл на первую ноду, останавливает её, скачивает файл со второй ноды и сравнивает содержимое с оригиналом. После проверки первая нода запускается обратно.

## Остановка
```bash
docker compose down
```

Данные хранятся в Docker volumes и сохраняются после перезапуска контейнеров.
