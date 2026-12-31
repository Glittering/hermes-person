"""hermes-person 本地后端（FastAPI）。

P1.1：静态资源挂载（P1.2 起有内容）+ GET /api/health。
后续节点在此扩展：/api/catalog、/api/tts/{sha1}.mp3、WS /ws。
"""
from __future__ import annotations

import time

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.catalog import catalog_dict
from app.config import APP_DIR, Settings, get_settings

STATIC_DIR = APP_DIR / "static"

app = FastAPI(title="hermes-person", docs_url=None, redoc_url=None, openapi_url=None)


async def probe_hermes_api(settings: Settings, timeout: float = 1.0) -> dict:
    """带 Bearer 探 Hermes API Server 的 /v1/models（1s 超时），不泄露密钥。"""
    result: dict = {"url": settings.api_url, "reachable": False, "model": None}
    headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
            resp = await client.get(f"{settings.api_url}/v1/models", headers=headers)
    except httpx.HTTPError as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return result
    if resp.status_code != 200:
        result["error"] = f"HTTP {resp.status_code}"
        return result
    model = None
    try:
        data = resp.json()
        models = data.get("data") if isinstance(data, dict) else None
        if isinstance(models, list) and models and isinstance(models[0], dict):
            model = models[0].get("id")
    except ValueError:
        pass
    result["reachable"] = True
    result["model"] = model
    return result


@app.get("/api/health")
async def health() -> dict:
    settings = get_settings()
    hermes = await probe_hermes_api(settings)
    return {
        "ok": bool(hermes["reachable"]),
        "hermes_api": hermes,
        "session_id": settings.session_id,
        "ts": time.time(),
    }


@app.get("/api/catalog")
async def catalog() -> dict:
    """表情/动作/特效/倾角白名单（唯一来源 app/catalog.py）。"""
    return catalog_dict()


# 静态站点放最后挂载，避免 "/" 抢先匹配 /api/*。
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
