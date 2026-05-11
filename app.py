# -*- coding: utf-8 -*-
"""
app.py — FastAPI Web 控制面板后端
启动命令：python app.py
访问地址：http://localhost:8080
"""
import json
import uuid
import asyncio
import logging
import sys
import io
from datetime import datetime
from typing import Optional

# 强制 UTF-8
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from fastapi import FastAPI, HTTPException, Depends, Header, Request, Query
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn

from config import settings
from config import store_manager
from shopify_sync import ShopifyClient
from engine import TranslationJob

# ─────────────────────────────────────────────
# 日志
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# FastAPI 应用
# ─────────────────────────────────────────────
app = FastAPI(title="Shopify AI Translator", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载静态文件目录
app.mount("/static", StaticFiles(directory="web/static"), name="static")

# 内存中的任务存储（最多保留 20 个）
jobs: dict[str, TranslationJob] = {}
MAX_JOBS = 20


# ─────────────────────────────────────────────
# 鉴权依赖
# ─────────────────────────────────────────────
async def verify_key(x_admin_key: Optional[str] = Header(default=None)):
    """X-Admin-Key 请求头校验"""
    key = x_admin_key or ""
    if key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    return True


# ─────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    """返回前端控制面板页面"""
    with open("web/index.html", encoding="utf-8") as f:
        return f.read()


@app.get("/api/store-info")
async def store_info(domain: str = Query(None)):
    """获取指定店铺信息和语言列表"""
    try:
        settings.validate()
        
        # 如果没有传 domain，取第一个 store
        if not domain:
            stores = store_manager.get_all_stores()
            if not stores:
                raise ValueError("请先在设置中添加 Shopify 店铺")
            domain = stores[0]["domain"]
            
        store_cfg = store_manager.get_store(domain)
        if not store_cfg:
            raise ValueError(f"未找到店铺 {domain} 的配置")
            
        client = ShopifyClient(
            domain=store_cfg["domain"],
            token=store_cfg["token"],
            api_version=store_cfg["api_version"]
        )
        
        source_locale, target_locales_dict = client.get_shop_locales()
        target_locales = [{"code": k, "name": v} for k, v in target_locales_dict.items()]
        
        return {
            "domain": store_cfg["domain"],
            "api_version": store_cfg["api_version"],
            "source_locale": source_locale,
            "target_locales": target_locales,
            "seo_default": settings.ENABLE_SEO_REWRITE,
            "admin_key_set": bool(settings.ADMIN_KEY),
            "gemini_key_set": bool(settings.GEMINI_API_KEY),
            "groq_key_set": bool(settings.GROQ_API_KEY),
        }
    except Exception as e:
        logger.error(f"Store Info Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class JobConfig(BaseModel):
    store_domain: str                # 明确指定是对哪个店铺发起的任务
    enable_seo: bool = False
    locales: list[str] = []          # 空列表=全部语言
    resource_types: list[str] = []   # 翻译资源类型：PRODUCT, ARTICLE, PAGE, BLOG
    product_ids: list[str] = []      # 空列表=全部
    skip_seo_ids: list[str] = []
    limit: Optional[int] = None
    dry_run: bool = False
    force_translate: bool = False    # 是否强制覆盖现有翻译
    admin_key: str = ""              # 前端传入的鉴权 Key

class SettingsUpdate(BaseModel):
    SHOPIFY_STORE_DOMAIN: Optional[str] = None
    SHOPIFY_ACCESS_TOKEN: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    GROQ_API_KEY: Optional[str] = None
    DEEPL_API_KEY: Optional[str] = None
    ADMIN_KEY: Optional[str] = None
    admin_key: str = "" # 用于鉴权

@app.get("/api/settings")
async def get_settings(x_admin_key: str = Header(default="")):
    """获取当前配置（敏感信息打码）"""
    if x_admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    
    def mask(s):
        if not s: return ""
        if len(s) <= 8: return "*" * len(s)
        return s[:4] + "*" * (len(s)-8) + s[-4:]

    return {
        "SHOPIFY_STORE_DOMAIN": settings.SHOPIFY_STORE_DOMAIN,
        "SHOPIFY_ACCESS_TOKEN": mask(settings.SHOPIFY_ACCESS_TOKEN),
        "GEMINI_API_KEY": mask(settings.GEMINI_API_KEY),
        "GROQ_API_KEY": mask(settings.GROQ_API_KEY),
        "DEEPL_API_KEY": mask(settings.DEEPL_API_KEY),
        "ADMIN_KEY": settings.ADMIN_KEY
    }

@app.post("/api/settings")
async def update_settings(updates: SettingsUpdate):
    """更新配置并写回 .env"""
    if updates.admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    
    data = updates.dict(exclude_unset=True)
    data.pop("admin_key", None)
    
    # 过滤掉空值或打码的值（如果用户没修改的话）
    actual_updates = {}
    for k, v in data.items():
        if v and not v.startswith("*") and not ("*" in v and len(v) > 5):
            actual_updates[k] = v
            
    if actual_updates:
        try:
            settings.update_env(actual_updates)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to update .env: {e}")
            
    return {"status": "success", "updated_keys": list(actual_updates.keys())}


# ================== Store Management APIs ==================

class StoreConfig(BaseModel):
    domain: str
    token: str
    api_version: str = "2025-01"
    admin_key: str

@app.get("/api/stores")
async def list_stores():
    stores = store_manager.get_all_stores()
    # Mask token for security
    for s in stores:
        s["token"] = s["token"][:10] + "*" * 20
    return {"stores": stores}

@app.post("/api/stores")
async def add_or_update_store(store: StoreConfig):
    if store.admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    success = store_manager.add_or_update_store(store.domain, store.token, store.api_version)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save store")
    return {"status": "success"}

@app.delete("/api/stores/{domain}")
async def delete_store(domain: str, x_admin_key: str = Header(default="")):
    if x_admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    success = store_manager.delete_store(domain)
    if not success:
        raise HTTPException(status_code=404, detail="Store not found")
    return {"status": "success"}

# ==========================================================

@app.get("/api/usage/deepl")
async def get_deepl_usage(x_admin_key: str = Header(default="")):
    """获取 DeepL API 字符使用量"""
    if x_admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
        
    if not settings.DEEPL_API_KEY:
        return {"configured": False}
        
    import requests
    try:
        resp = requests.get(
            "https://api-free.deepl.com/v2/usage",
            headers={"Authorization": f"DeepL-Auth-Key {settings.DEEPL_API_KEY}"},
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "configured": True,
            "character_count": data.get("character_count", 0),
            "character_limit": data.get("character_limit", 500000)
        }
    except Exception as e:
        logger.error(f"Failed to fetch DeepL usage: {e}")
        return {"configured": True, "error": str(e)}


@app.get("/api/usage/stats")
async def get_usage_stats(x_admin_key: str = Header(default="")):
    """获取所有引擎的本地统计消耗额度"""
    if x_admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    
    from utils.stats_tracker import get_all_usage
    stats = get_all_usage()
    return stats


@app.post("/api/jobs")
async def create_job(config: JobConfig):
    """创建并启动翻译任务"""
    # 鉴权
    if config.admin_key != settings.ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")

    if not config.store_domain:
        raise HTTPException(status_code=400, detail="store_domain is required")
        
    store_cfg = store_manager.get_store(config.store_domain)
    if not store_cfg:
        raise HTTPException(status_code=404, detail="Store configuration not found")

    job_id = str(uuid.uuid4())[:8]
    
    # 注入该任务所需要的专属 store token
    job_cfg_dict = config.dict()
    job_cfg_dict["store_token"] = store_cfg["token"]
    job_cfg_dict["store_api_version"] = store_cfg["api_version"]

    job = TranslationJob(job_id=job_id, config=job_cfg_dict)
    job.status = "running"
    job.logs = []

    # 存储任务
    jobs[job_id] = job
    if len(jobs) > MAX_JOBS:
        oldest = list(jobs.keys())[0]
        del jobs[oldest]

    # 在后台线程启动翻译（不阻塞 SSE 流）
    job.run(callback=None)  # SSE 通过轮询 job.logs 获取进度

    logger.info(f"Job {job_id} started: {config.dict()}")
    return {"job_id": job_id, "status": "started"}


@app.get("/api/jobs/{job_id}/stream")
async def job_stream(job_id: str, request: Request):
    """
    SSE 流：实时推送翻译进度
    前端通过 EventSource 订阅
    """
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")

    job = jobs[job_id]

    async def event_generator():
        sent_idx = 0
        while True:
            # 检查客户端是否断开
            if await request.is_disconnected():
                break

            # 推送新的日志条目
            current_logs = job.logs
            new_entries = current_logs[sent_idx:]
            for entry in new_entries:
                yield f"data: {json.dumps(entry)}\n\n"
                sent_idx += 1

            # 任务结束
            if job.status in ("done", "error", "stopped"):
                yield f"data: {json.dumps({'type': 'stream_end', 'status': job.status})}\n\n"
                break

            await asyncio.sleep(0.3)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/jobs/{job_id}/stop")
async def stop_job(job_id: str):
    """手动停止任务"""
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    job = jobs[job_id]
    job.stop()
    return {"status": "success", "message": "Job stopping..."}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    """获取任务详情"""
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    job = jobs[job_id]
    return {
        "job_id": job_id,
        "status": job.status,
        "progress": job.progress,
        "summary": job.summary,
        "error": job.error,
    }


@app.get("/api/jobs")
async def list_jobs():
    """获取所有任务历史"""
    result = []
    for jid, job in reversed(list(jobs.items())):
        result.append({
            "job_id": jid,
            "status": job.status,
            "config": {
                "enable_seo": job.config.get("enable_seo"),
                "locales": job.config.get("locales"),
                "limit": job.config.get("limit"),
                "dry_run": job.config.get("dry_run"),
            },
            "summary": job.summary,
        })
    return result


# ─────────────────────────────────────────────
# 启动
# ─────────────────────────────────────────────
if __name__ == "__main__":
    import os
    os.makedirs("web/static", exist_ok=True)
    os.makedirs("logs", exist_ok=True)
    print("=" * 50)
    print("  Shopify AI Translator - Web Panel")
    print(f"  Store: {settings.SHOPIFY_STORE_DOMAIN}")
    print(f"  Open: http://localhost:8080")
    print("=" * 50)
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning")
