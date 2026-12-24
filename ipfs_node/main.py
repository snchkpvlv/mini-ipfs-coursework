import asyncio
import base64
import hashlib
import json
import os
from contextlib import asynccontextmanager
from typing import Callable, List, Optional

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://ipfs:ipfs_password@localhost:5432/mini_ipfs",
)
NODE_ID = os.getenv("NODE_ID", "node-local")
NODE_ADVERTISE_URL = os.getenv("NODE_ADVERTISE_URL", "http://localhost:8000").rstrip("/")
BLOCK_SIZE = int(os.getenv("IPFS_BLOCK_SIZE", "262144"))
HEARTBEAT_INTERVAL = int(os.getenv("NODE_HEARTBEAT_INTERVAL", "10"))
NODE_TTL_SECONDS = int(os.getenv("NODE_TTL_SECONDS", "35"))


def db_connect():
    """Открывает короткое соединение с PostgreSQL."""
    import psycopg
    return psycopg.connect(DATABASE_URL)


def init_db() -> None:
    """Создаёт таблицы блоков, манифестов и реестра нод."""
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS nodes (
                node_id TEXT PRIMARY KEY,
                base_url TEXT NOT NULL,
                last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS blocks (
                node_id TEXT NOT NULL,
                cid TEXT NOT NULL,
                data BYTEA NOT NULL,
                PRIMARY KEY (node_id, cid)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS manifests (
                node_id TEXT NOT NULL,
                cid TEXT NOT NULL,
                data BYTEA NOT NULL,
                PRIMARY KEY (node_id, cid)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS nodes_last_seen_idx ON nodes(last_seen)")


def cid(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split_chunks(data: bytes, chunk_size: int = BLOCK_SIZE) -> List[bytes]:
    if chunk_size <= 0:
        raise ValueError("chunk_size должен быть положительным")
    return [data[i:i + chunk_size] for i in range(0, len(data), chunk_size)]


def manifest_bytes(chunks: list) -> bytes:
    return json.dumps(
        {"chunks": chunks}, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")


def put_block(block_cid: str, data: bytes) -> None:
    if cid(data) != block_cid:
        raise ValueError("CID блока не совпадает с содержимым")
    with db_connect() as conn:
        conn.execute(
            """
            INSERT INTO blocks(node_id, cid, data) VALUES (%s, %s, %s)
            ON CONFLICT(node_id, cid) DO UPDATE SET data = EXCLUDED.data
            """,
            (NODE_ID, block_cid, data),
        )


def get_local_block(block_cid: str) -> Optional[bytes]:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT data FROM blocks WHERE node_id = %s AND cid = %s",
            (NODE_ID, block_cid),
        ).fetchone()
    return bytes(row[0]) if row else None


def put_manifest(file_cid: str, raw_manifest: bytes) -> None:
    if cid(raw_manifest) != file_cid:
        raise ValueError("CID манифеста не совпадает с содержимым")
    with db_connect() as conn:
        conn.execute(
            """
            INSERT INTO manifests(node_id, cid, data) VALUES (%s, %s, %s)
            ON CONFLICT(node_id, cid) DO UPDATE SET data = EXCLUDED.data
            """,
            (NODE_ID, file_cid, raw_manifest),
        )


def get_local_manifest(file_cid: str) -> Optional[bytes]:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT data FROM manifests WHERE node_id = %s AND cid = %s",
            (NODE_ID, file_cid),
        ).fetchone()
    return bytes(row[0]) if row else None


def register_node() -> None:
    with db_connect() as conn:
        conn.execute(
            """
            INSERT INTO nodes(node_id, base_url, last_seen)
            VALUES (%s, %s, NOW())
            ON CONFLICT(node_id) DO UPDATE
            SET base_url = EXCLUDED.base_url, last_seen = NOW()
            """,
            (NODE_ID, NODE_ADVERTISE_URL),
        )


def active_nodes() -> list:
    with db_connect() as conn:
        rows = conn.execute(
            """
            SELECT node_id, base_url
            FROM nodes
            WHERE last_seen >= NOW() - (%s * INTERVAL '1 second')
              AND node_id <> %s
            ORDER BY node_id
            """,
            (NODE_TTL_SECONDS, NODE_ID),
        ).fetchall()
    return [{"node_id": row[0], "base_url": row[1].rstrip("/")} for row in rows]


def heartbeat() -> None:
    register_node()


async def sync_from_peers() -> None:
    """При подключении новой ноды загружает уже существующие файлы активных реплик."""
    peers = active_nodes()
    async with httpx.AsyncClient(timeout=30) as client:
        for peer in peers:
            try:
                catalog_response = await client.get(peer["base_url"] + "/internal/catalog")
                catalog_response.raise_for_status()
                for file_cid in catalog_response.json().get("cids", []):
                    export_response = await client.get(
                        peer["base_url"] + f"/internal/export/{file_cid}"
                    )
                    export_response.raise_for_status()
                    await receive_replica(export_response.json())
            except Exception:
                # Недоступность одного соседа не мешает регистрации остальных.
                continue


async def heartbeat_loop() -> None:
    while True:
        try:
            heartbeat()
        except Exception:
            # Временная недоступность БД не должна аварийно завершать ноду.
            pass
        await asyncio.sleep(HEARTBEAT_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    register_node()
    await sync_from_peers()
    task = asyncio.create_task(heartbeat_loop())
    app.state.heartbeat_task = task
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Mini IPFS Node",
    description="Упрощённое IPFS-хранилище с PostgreSQL и автоматическим обнаружением нод",
    lifespan=lifespan,
)


def store_file(data: bytes) -> str:
    chunk_cids = []
    for chunk in split_chunks(data):
        block_cid = cid(chunk)
        put_block(block_cid, chunk)
        chunk_cids.append(block_cid)
    raw_manifest = manifest_bytes(chunk_cids)
    file_cid = cid(raw_manifest)
    put_manifest(file_cid, raw_manifest)
    return file_cid


def assemble_file(
    manifest: dict,
    block_loader: Optional[Callable[[str], bytes]] = None,
) -> bytes:
    """Собирает файл по манифесту; loader позволяет тестировать функцию изолированно."""
    if block_loader is None:
        def block_loader(block_cid: str) -> bytes:
            block = get_local_block(block_cid)
            if block is None:
                raise FileNotFoundError(block_cid)
            return block

    parts = []
    for block_cid in manifest["chunks"]:
        block = block_loader(block_cid)
        if cid(block) != block_cid:
            raise ValueError("Некорректный CID блока")
        parts.append(block)
    return b"".join(parts)


async def fetch_from_nodes(path: str, expected_cid: str) -> bytes:
    """Ищет содержимое у всех активных нод, проверяя CID каждого ответа."""
    peers = active_nodes()
    if not peers:
        raise HTTPException(status_code=404, detail="Активные реплики не найдены")

    errors = []
    async with httpx.AsyncClient(timeout=20) as client:
        for peer in peers:
            try:
                response = await client.get(peer["base_url"] + path)
                response.raise_for_status()
                content = response.content
                if cid(content) != expected_cid:
                    raise ValueError("Полученные данные не соответствуют CID")
                return content
            except Exception as exc:
                errors.append(f'{peer["node_id"]}: {exc}')
    raise HTTPException(
        status_code=404,
        detail="Данные не найдены у активных реплик: " + "; ".join(errors),
    )


async def replicate_to_peers(file_cid: str, raw_manifest: bytes, chunk_cids: list) -> list:
    """Рассылает файл всем обнаруженным активным репликам."""
    blocks = {}
    for block_cid in chunk_cids:
        block = get_local_block(block_cid)
        if block is None:
            raise RuntimeError(f"Локальный блок {block_cid} не найден")
        blocks[block_cid] = base64.b64encode(block).decode("ascii")

    payload = {
        "file_cid": file_cid,
        "manifest": base64.b64encode(raw_manifest).decode("ascii"),
        "blocks": blocks,
    }
    results = []
    peers = active_nodes()
    async with httpx.AsyncClient(timeout=30) as client:
        for peer in peers:
            try:
                response = await client.post(
                    peer["base_url"] + "/internal/replicate",
                    json=payload,
                )
                response.raise_for_status()
                results.append({"node_id": peer["node_id"], "status": "replicated"})
            except Exception as exc:
                results.append({"node_id": peer["node_id"], "status": "error", "detail": str(exc)})
    return results


@app.get("/health")
async def health():
    return {"status": "ok", "node_id": NODE_ID}


@app.get("/nodes")
async def get_nodes():
    """Список реплик, которые недавно зарегистрировались в общей БД."""
    return {"node_id": NODE_ID, "nodes": active_nodes()}


@app.post("/files")
async def upload_file(file: UploadFile = File(...)):
    data = await file.read()
    chunk_cids = []
    for chunk in split_chunks(data):
        block_cid = cid(chunk)
        put_block(block_cid, chunk)
        chunk_cids.append(block_cid)

    raw_manifest = manifest_bytes(chunk_cids)
    file_cid = cid(raw_manifest)
    put_manifest(file_cid, raw_manifest)

    replication = await replicate_to_peers(file_cid, raw_manifest, chunk_cids)
    return {
        "cid": file_cid,
        "filename": file.filename,
        "size": len(data),
        "replication": replication,
    }


@app.get("/internal/catalog", include_in_schema=False)
async def internal_catalog():
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT cid FROM manifests WHERE node_id = %s ORDER BY cid",
            (NODE_ID,),
        ).fetchall()
    return {"cids": [row[0] for row in rows]}


@app.get("/internal/export/{file_cid}", include_in_schema=False)
async def internal_export(file_cid: str):
    raw_manifest = get_local_manifest(file_cid)
    if raw_manifest is None or cid(raw_manifest) != file_cid:
        raise HTTPException(status_code=404, detail="Манифест не найден")
    try:
        manifest = json.loads(raw_manifest)
        blocks = {}
        for block_cid in manifest["chunks"]:
            block = get_local_block(block_cid)
            if block is None or cid(block) != block_cid:
                raise HTTPException(status_code=404, detail=f"Блок {block_cid} не найден")
            blocks[block_cid] = base64.b64encode(block).decode("ascii")
        return {
            "file_cid": file_cid,
            "manifest": base64.b64encode(raw_manifest).decode("ascii"),
            "blocks": blocks,
        }
    except (KeyError, json.JSONDecodeError):
        raise HTTPException(status_code=500, detail="Повреждён манифест")


@app.post("/internal/replicate", include_in_schema=False)
async def receive_replica(payload: dict):
    try:
        file_cid = payload["file_cid"]
        raw_manifest = base64.b64decode(payload["manifest"], validate=True)
        if cid(raw_manifest) != file_cid:
            raise ValueError("CID манифеста не совпадает")

        manifest = json.loads(raw_manifest)
        if not isinstance(manifest.get("chunks"), list):
            raise ValueError("Некорректная структура манифеста")

        received_blocks = payload["blocks"]
        expected_blocks = set(manifest["chunks"])
        if set(received_blocks) != expected_blocks:
            raise ValueError("Список переданных блоков не совпадает с манифестом")

        # Сначала проверяем все блоки, затем сохраняем манифест и данные.
        decoded = {}
        for block_cid, encoded in received_blocks.items():
            block = base64.b64decode(encoded, validate=True)
            if cid(block) != block_cid:
                raise ValueError(f"CID блока {block_cid} не совпадает")
            decoded[block_cid] = block

        for block_cid, block in decoded.items():
            put_block(block_cid, block)
        put_manifest(file_cid, raw_manifest)
        return {"status": "replicated", "cid": file_cid, "blocks": len(decoded)}
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/manifests/{file_cid}")
async def get_manifest(file_cid: str):
    raw = get_local_manifest(file_cid)
    if raw is None:
        raw = await fetch_from_nodes(f"/manifests/{file_cid}", file_cid)
        put_manifest(file_cid, raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="Повреждён манифест")


@app.get("/blocks/{block_cid}")
async def get_block(block_cid: str):
    block = get_local_block(block_cid)
    if block is None:
        block = await fetch_from_nodes(f"/blocks/{block_cid}", block_cid)
        put_block(block_cid, block)
    if cid(block) != block_cid:
        raise HTTPException(status_code=500, detail="Повреждён блок")
    return Response(block, media_type="application/octet-stream")


@app.get("/files/{file_cid}")
async def download_file(file_cid: str):
    raw_manifest = get_local_manifest(file_cid)
    if raw_manifest is None:
        raw_manifest = await fetch_from_nodes(f"/manifests/{file_cid}", file_cid)
        put_manifest(file_cid, raw_manifest)

    if cid(raw_manifest) != file_cid:
        raise HTTPException(status_code=502, detail="CID манифеста не совпадает")

    try:
        manifest = json.loads(raw_manifest)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="Некорректный JSON манифеста")

    result = bytearray()
    for block_cid in manifest.get("chunks", []):
        block = get_local_block(block_cid)
        if block is None:
            block = await fetch_from_nodes(f"/blocks/{block_cid}", block_cid)
            put_block(block_cid, block)
        if cid(block) != block_cid:
            raise HTTPException(status_code=500, detail=f"Повреждён блок {block_cid}")
        result.extend(block)

    return Response(bytes(result), media_type="application/octet-stream")
