import os
import uuid
import httpx
from fastapi import FastAPI, HTTPException

NODE_URL = os.getenv("IPFS_NODE_URL", "http://node1:8000")
app = FastAPI(title="Uploader", description="Создаёт файл и отправляет его в Mini IPFS")


@app.post("/upload")
async def create_and_upload():
    # Сервис самостоятельно создаёт небольшой текстовый файл.
    content = (
        "Это тестовый файл, созданный сервисом uploader.\n"
        "Он загружается в упрощённое IPFS-хранилище.\n"
        f"Идентификатор создания: {uuid.uuid4()}\n"
    ).encode("utf-8")
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                NODE_URL + "/files",
                files={"file": ("generated.txt", content, "text/plain")},
            )
            response.raise_for_status()
            result = response.json()
        return {"message": "Файл создан и загружен", "original_size": len(content), **result}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
