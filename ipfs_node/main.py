import base64
import hashlib
import json
import os
from pathlib import Path
from typing import List

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response

DATA_DIR = Path(os.getenv("IPFS_DATA_DIR", "/data"))
BLOCK_SIZE = int(os.getenv("IPFS_BLOCK_SIZE", "262144"))
PEER = os.getenv("IPFS_PEER", "").rstrip("/")
BLOCKS = DATA_DIR / "blocks"
MANIFESTS = DATA_DIR / "manifests"

app = FastAPI(title="Mini IPFS Node", description="Упрощённое IPFS-хранилище")


def cid(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split_chunks(data: bytes, chunk_size: int = BLOCK_SIZE) -> List[bytes]:
    if chunk_size <= 0:
        raise ValueError("chunk_size должен быть положительным")
    return [data[i:i + chunk_size] for i in range(0, len(data), chunk_size)]


def manifest_bytes(chunks: list) -> bytes:
    return json.dumps({"chunks": chunks}, separators=(",", ":"), sort_keys=True).encode()


def save_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def store_file(data: bytes) -> str:
    chunk_cids = []
    for chunk in split_chunks(data):
        block_cid = cid(chunk)
        save_bytes(BLOCKS / block_cid, chunk)
        chunk_cids.append(block_cid)
    raw_manifest = manifest_bytes(chunk_cids)
    file_cid = cid(raw_manifest)
    save_bytes(MANIFESTS / file_cid, raw_manifest)
    return file_cid


def load_manifest(file_cid: str) -> dict:
    path = MANIFESTS / file_cid
    if not path.exists():
        raise FileNotFoundError(file_cid)
    raw = path.read_bytes()
    if cid(raw) != file_cid:
        raise ValueError("Некорректный CID манифеста")
    return json.loads(raw)


def assemble_file(manifest: dict) -> bytes:
    parts = []
    for block_cid in manifest["chunks"]:
        path = BLOCKS / block_cid
        if not path.exists():
            raise FileNotFoundError(block_cid)
        block = path.read_bytes()
        if cid(block) != block_cid:
            raise ValueError("Некорректный CID блока")
        parts.append(block)
    return b"".join(parts)


async def fetch_from_peer(url: str) -> bytes:
    if not PEER:
        raise HTTPException(status_code=404, detail="Файл не найден")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(PEER + url)
            response.raise_for_status()
            return response.content
    except Exception:
        raise HTTPException(status_code=404, detail="Файл не найден у этой ноды и её напарника")


@app.on_event("startup")
def create_storage():
    BLOCKS.mkdir(parents=True, exist_ok=True)
    MANIFESTS.mkdir(parents=True, exist_ok=True)


@app.post("/files")
async def upload_file(file: UploadFile = File(...)):
    data = await file.read()
    file_cid = store_file(data)

    # Передаём копию на соседнюю ноду, чтобы файл оставался доступен при остановке первой.
    if PEER:
        chunk_cids = [cid(chunk) for chunk in split_chunks(data)]
        raw_manifest = (MANIFESTS / file_cid).read_bytes()
        payload = {
            "file_cid": file_cid,
            "manifest": base64.b64encode(raw_manifest).decode(),
            "blocks": {
                block_cid: base64.b64encode((BLOCKS / block_cid).read_bytes()).decode()
                for block_cid in chunk_cids
            },
        }
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                await client.post(PEER + "/internal/replicate", json=payload)
        except Exception:
            pass

    return {"cid": file_cid, "filename": file.filename, "size": len(data)}


@app.post("/internal/replicate", include_in_schema=False)
async def receive_replica(payload: dict):
    try:
        file_cid = payload["file_cid"]
        raw_manifest = base64.b64decode(payload["manifest"])
        if cid(raw_manifest) != file_cid:
            raise ValueError("CID манифеста не совпадает")
        save_bytes(MANIFESTS / file_cid, raw_manifest)
        for block_cid, encoded in payload["blocks"].items():
            block = base64.b64decode(encoded)
            if cid(block) != block_cid:
                raise ValueError("CID блока не совпадает")
            save_bytes(BLOCKS / block_cid, block)
        return {"status": "replicated", "cid": file_cid}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/manifests/{file_cid}")
async def get_manifest(file_cid: str):
    try:
        return load_manifest(file_cid)
    except FileNotFoundError:
        raw = await fetch_from_peer(f"/manifests/{file_cid}")
        if cid(raw) != file_cid:
            raise HTTPException(status_code=502, detail="CID манифеста не совпадает")
        save_bytes(MANIFESTS / file_cid, raw)
        return json.loads(raw)


@app.get("/blocks/{block_cid}")
async def get_block(block_cid: str):
    path = BLOCKS / block_cid
    if not path.exists():
        raw = await fetch_from_peer(f"/blocks/{block_cid}")
        if cid(raw) != block_cid:
            raise HTTPException(status_code=502, detail="CID блока не совпадает")
        save_bytes(path, raw)
    return Response(path.read_bytes(), media_type="application/octet-stream")


@app.get("/files/{file_cid}")
async def download_file(file_cid: str):
    try:
        manifest = load_manifest(file_cid)
    except FileNotFoundError:
        raw = await fetch_from_peer(f"/manifests/{file_cid}")
        if cid(raw) != file_cid:
            raise HTTPException(status_code=502, detail="CID манифеста не совпадает")
        save_bytes(MANIFESTS / file_cid, raw)
        manifest = json.loads(raw)

    result = bytearray()
    for block_cid in manifest["chunks"]:
        path = BLOCKS / block_cid
        if not path.exists():
            raw = await fetch_from_peer(f"/blocks/{block_cid}")
            if cid(raw) != block_cid:
                raise HTTPException(status_code=502, detail="CID блока не совпадает")
            save_bytes(path, raw)
        block = path.read_bytes()
        if cid(block) != block_cid:
            raise HTTPException(status_code=500, detail="Повреждён блок")
        result.extend(block)
    return Response(bytes(result), media_type="application/octet-stream")
