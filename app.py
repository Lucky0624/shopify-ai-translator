# -*- coding: utf-8 -*-
"""
app.py — FastAPI Web 控制面板后端
启动命令：python app.py
访问地址：http://localhost:8080
"""
import json
import csv
import uuid
import asyncio
import logging
import sys
import io
import ipaddress
import os
import secrets
import socket
import urllib.request
import urllib.error
import webbrowser
from collections import Counter, defaultdict
from typing import Optional

# 强制 UTF-8；windowed 打包模式下为依赖库提供空输出流。
HAS_CONSOLE = sys.stdout is not None
if sys.stdout is not None and hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
else:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is not None and hasattr(sys.stderr, "buffer"):
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
else:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

if getattr(sys, "frozen", False):
    # Keep user-owned configuration and data next to the packaged executable.
    os.chdir(os.path.dirname(sys.executable))

from fastapi import FastAPI, HTTPException, Depends, Header, Request, Query
from fastapi.responses import HTMLResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
import uvicorn

from config import settings
from config import store_manager
from shopify_sync import ShopifyClient
from engine import TranslationJob
from database import db
import seo_glossary
import translation_memory as tm

def get_resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        # PyInstaller creates a temp folder and stores path in _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")

    return os.path.join(base_path, relative_path)

# ─────────────────────────────────────────────
# 日志
# ─────────────────────────────────────────────
os.makedirs("logs", exist_ok=True)
log_handlers = [logging.FileHandler("logs/web-panel.log", encoding="utf-8")]
if HAS_CONSOLE:
    log_handlers.append(logging.StreamHandler(sys.stdout))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=log_handlers,
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# FastAPI 应用
# ─────────────────────────────────────────────
app = FastAPI(title="Shopify AI Translator", version="1.0.0")

# 挂载静态文件目录
static_dir = get_resource_path("web/static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# 内存中的任务存储（仅用于运行中的任务，历史任务从数据库读取）
jobs: dict[str, TranslationJob] = {}
MAX_JOBS = 20
APP_ID = "ShopifyAI-Translator"
DASHBOARD_URL = "http://127.0.0.1:8080"
RETRYABLE_JOB_STATUSES = {"error", "stopped", "interrupted"}
SUPPORTED_RESOURCE_TYPES = {
    "PRODUCT", "COLLECTION", "PAGE", "BLOG", "ARTICLE", "SHOP_POLICY", "MENU"
}


def recover_interrupted_jobs() -> int:
    """Recover tasks only in the process that will own the web server."""
    interrupted_jobs = db.mark_unfinished_jobs_interrupted()
    backfilled_jobs = db.backfill_stopped_job_summaries()
    if interrupted_jobs:
        logger.warning("Marked %s previously unfinished job(s) as interrupted", interrupted_jobs)
    if backfilled_jobs:
        logger.info("Updated stopped-task summaries for %s historical job(s)", backfilled_jobs)
    return interrupted_jobs


def existing_dashboard_is_running() -> bool:
    """Identify an existing translator server before attempting to bind its port."""
    try:
        with urllib.request.urlopen(f"{DASHBOARD_URL}/api/health", timeout=0.8) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return payload.get("app") == APP_ID and payload.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def port_is_available(host: str = "127.0.0.1", port: int = 8080) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def show_startup_error(message: str) -> None:
    """Surface startup failures even when the packaged app has no console."""
    logger.error(message)
    if getattr(sys, "frozen", False) and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "Shopify Translator", 0x10)
    elif sys.stderr is not None:
        print(message, file=sys.stderr)


# ─────────────────────────────────────────────
# 鉴权依赖
# ─────────────────────────────────────────────
async def verify_key(x_admin_key: Optional[str] = Header(default=None)):
    """X-Admin-Key 请求头校验"""
    try:
        settings.validate_web_security()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not x_admin_key or not secrets.compare_digest(x_admin_key, settings.ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Invalid ADMIN_KEY")
    return True


def is_loopback_request(request: Request) -> bool:
    """Allow credential bootstrap only from the local machine."""
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


# ─────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    """返回前端控制面板页面"""
    index_path = get_resource_path("web/index.html")
    with open(index_path, encoding="utf-8") as f:
        return f.read()


@app.get("/api/health")
async def health():
    """Public liveness check used only to reuse an already running local panel."""
    return {"app": APP_ID, "status": "ok"}


@app.get("/api/store-info")
async def store_info(domain: str = Query(None), _: bool = Depends(verify_key)):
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
            "admin_key_set": settings.has_valid_admin_key(),
            "openai_key_set": bool(settings.OPENAI_API_KEY),
            "gemini_key_set": bool(settings.GEMINI_API_KEY),
            "groq_key_set": bool(settings.GROQ_API_KEY),
            "seo_ai_provider": settings.SEO_AI_PROVIDER,
        }
    except Exception as e:
        logger.error(f"Store Info Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class JobConfig(BaseModel):
    store_domain: str                # 明确指定是对哪个店铺发起的任务
    enable_seo: bool = False
    locales: list[str] = Field(default_factory=list)          # 空列表=全部语言
    resource_types: list[str] = Field(default_factory=lambda: ["PRODUCT"])
    product_ids: list[str] = Field(default_factory=list)      # 空列表=全部
    skip_seo_ids: list[str] = Field(default_factory=list)
    limit: Optional[int] = Field(default=None, ge=1)
    dry_run: bool = False
    force_translate: bool = False    # 是否强制覆盖现有翻译

    @field_validator("resource_types")
    @classmethod
    def validate_resource_types(cls, values: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(value.strip().upper() for value in values if value.strip()))
        if not normalized:
            raise ValueError("请至少选择一种翻译内容类型")
        unsupported = sorted(set(normalized) - SUPPORTED_RESOURCE_TYPES)
        if unsupported:
            raise ValueError(f"不支持的翻译内容类型: {', '.join(unsupported)}")
        return normalized

class SettingsUpdate(BaseModel):
    SHOPIFY_STORE_DOMAIN: Optional[str] = None
    SHOPIFY_ACCESS_TOKEN: Optional[str] = None
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_MODEL: Optional[str] = None
    SEO_AI_PROVIDER: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    GROQ_API_KEY: Optional[str] = None
    DEEPL_API_KEY: Optional[str] = None
    ADMIN_KEY: Optional[str] = None


class AdminKeySetup(BaseModel):
    admin_key: str


class SeoGlossaryTerm(BaseModel):
    id: Optional[str] = None
    term: str
    locale: str = "ALL"
    resource_type: str = "ALL"
    term_type: str = "core"
    priority: int = 50
    notes: str = ""
    enabled: bool = True


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "*" * (len(value) - 8) + value[-4:]


@app.get("/api/setup/status")
async def setup_status():
    """Expose only whether first-run password setup is required."""
    return {"needs_admin_key_setup": not settings.has_valid_admin_key()}


@app.post("/api/setup/admin-key")
async def setup_admin_key(payload: AdminKeySetup, request: Request):
    """Create the first management password from the local dashboard only."""
    if not is_loopback_request(request):
        raise HTTPException(status_code=403, detail="首次设置仅允许在本机完成")
    if settings.has_valid_admin_key():
        raise HTTPException(status_code=409, detail="管理密码已设置，请登录后在系统配置中修改")
    try:
        settings.validate_admin_key_value(payload.admin_key)
        settings.update_env({"ADMIN_KEY": payload.admin_key})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to save ADMIN_KEY: {exc}") from exc
    return {"status": "success"}


@app.get("/api/settings")
async def get_settings(_: bool = Depends(verify_key)):
    """获取当前配置（敏感信息打码）"""
    return {
        "SHOPIFY_STORE_DOMAIN": settings.SHOPIFY_STORE_DOMAIN,
        "SHOPIFY_ACCESS_TOKEN": mask_secret(settings.SHOPIFY_ACCESS_TOKEN),
        "OPENAI_API_KEY": mask_secret(settings.OPENAI_API_KEY),
        "OPENAI_MODEL": settings.OPENAI_MODEL,
        "SEO_AI_PROVIDER": settings.SEO_AI_PROVIDER,
        "GEMINI_API_KEY": mask_secret(settings.GEMINI_API_KEY),
        "GROQ_API_KEY": mask_secret(settings.GROQ_API_KEY),
        "DEEPL_API_KEY": mask_secret(settings.DEEPL_API_KEY),
        "ADMIN_KEY": mask_secret(settings.ADMIN_KEY)
    }

@app.post("/api/settings")
async def update_settings(updates: SettingsUpdate, _: bool = Depends(verify_key)):
    """更新配置并写回 .env"""
    data = updates.dict(exclude_unset=True)

    secret_keys = {
        "SHOPIFY_ACCESS_TOKEN",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "DEEPL_API_KEY",
        "ADMIN_KEY",
    }
    # 过滤空值以及前端回传的原打码值；新密码可以合法包含 "*"。
    actual_updates = {}
    for k, v in data.items():
        if v and not (k in secret_keys and v == mask_secret(getattr(settings, k, ""))):
            actual_updates[k] = v

    candidate_admin_key = actual_updates.get("ADMIN_KEY")
    if candidate_admin_key:
        try:
            settings.validate_admin_key_value(candidate_admin_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    candidate_provider = actual_updates.get("SEO_AI_PROVIDER")
    if candidate_provider and candidate_provider.lower() not in {"auto", "openai", "gemini", "groq"}:
        raise HTTPException(status_code=400, detail="SEO 引擎只能为 auto/openai/gemini/groq")

    if actual_updates:
        try:
            settings.update_env(actual_updates)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to update .env: {e}")

    return {"status": "success", "updated_keys": list(actual_updates.keys())}


@app.get("/api/seo-glossary")
async def list_seo_glossary(
    locale: Optional[str] = None,
    resource_type: Optional[str] = None,
    _: bool = Depends(verify_key),
):
    return {
        "terms": seo_glossary.list_terms(locale=locale, resource_type=resource_type),
        "term_types": seo_glossary.TERM_TYPE_LABELS,
    }


@app.post("/api/seo-glossary")
async def save_seo_glossary_term(term: SeoGlossaryTerm, _: bool = Depends(verify_key)):
    try:
        saved = seo_glossary.save_term(term.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", "term": saved}


@app.delete("/api/seo-glossary/{term_id}")
async def delete_seo_glossary_term(term_id: str, _: bool = Depends(verify_key)):
    if not seo_glossary.delete_term(term_id):
        raise HTTPException(status_code=404, detail="SEO term not found")
    return {"status": "success"}


# ================== Store Management APIs ==================

class StoreConfig(BaseModel):
    domain: str
    token: str
    api_version: str = settings.DEFAULT_SHOPIFY_API_VERSION

@app.get("/api/stores")
async def list_stores(_: bool = Depends(verify_key)):
    stores = store_manager.get_all_stores()
    # Mask token for security
    for s in stores:
        s["token"] = "********" if s.get("token") else ""
    return {"stores": stores}

@app.post("/api/stores")
async def add_or_update_store(store: StoreConfig, _: bool = Depends(verify_key)):
    try:
        success = store_manager.add_or_update_store(store.domain, store.token, store.api_version)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save store")
    return {"status": "success"}

@app.delete("/api/stores/{domain}")
async def delete_store(domain: str, _: bool = Depends(verify_key)):
    active_job = get_active_store_job(domain)
    if active_job:
        raise HTTPException(status_code=409, detail=f"店铺仍有运行中的任务 #{active_job}，请先停止任务")
    success = store_manager.delete_store(domain)
    if not success:
        raise HTTPException(status_code=404, detail="Store not found")
    return {"status": "success"}

# ==========================================================

def get_active_store_job(store_domain: str) -> Optional[str]:
    domain = (store_domain or "").lower()
    for job_id, job in jobs.items():
        if (
            job.status in {"pending", "running"}
            and (job.config.get("store_domain") or "").lower() == domain
        ):
            return job_id
    return None


@app.get("/api/usage/deepl")
async def get_deepl_usage(_: bool = Depends(verify_key)):
    """获取 DeepL API 字符使用量"""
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
async def get_usage_stats(_: bool = Depends(verify_key)):
    """获取所有引擎的本地统计消耗额度"""
    from utils.stats_tracker import get_all_usage
    stats = get_all_usage()
    return stats


@app.post("/api/jobs")
async def create_job(config: JobConfig, _: bool = Depends(verify_key)):
    """创建并启动翻译任务"""
    if not config.store_domain:
        raise HTTPException(status_code=400, detail="store_domain is required")

    try:
        store_cfg = store_manager.get_store(config.store_domain)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not store_cfg:
        raise HTTPException(status_code=404, detail="Store configuration not found")
    if config.enable_seo and not (settings.OPENAI_API_KEY or settings.GEMINI_API_KEY or settings.GROQ_API_KEY):
        raise HTTPException(status_code=400, detail="启用 SEO 重写前请先配置 OpenAI、Gemini 或 Groq API Key")
    active_job = get_active_store_job(store_cfg["domain"])
    if active_job:
        raise HTTPException(status_code=409, detail=f"该店铺已有运行中的任务 #{active_job}")

    job_id = str(uuid.uuid4())[:8]

    # 注入该任务所需要的专属 store token
    job_cfg_dict = config.model_dump()
    job_cfg_dict["store_token"] = store_cfg["token"]
    job_cfg_dict["store_api_version"] = store_cfg["api_version"]

    job = TranslationJob(job_id=job_id, config=job_cfg_dict)

    # 存储任务
    jobs[job_id] = job
    if len(jobs) > MAX_JOBS:
        oldest = list(jobs.keys())[0]
        # 仅移除内存中的引用，数据库中依然保留
        del jobs[oldest]

    # 在后台线程启动翻译（不阻塞 SSE 流）
    job.run(callback=None)  # SSE 通过轮询 job.logs 获取进度

    logger.info("Job %s started for store %s", job_id, config.store_domain)
    return {"job_id": job_id, "status": "started"}


@app.get("/api/jobs/{job_id}/stream")
async def job_stream(job_id: str, request: Request, _: bool = Depends(verify_key)):
    """
    SSE 流：实时推送翻译进度
    前端通过带认证请求头的流式 fetch 订阅
    """
    # 首先从内存中查找，若不存在则从数据库获取历史日志
    job = jobs.get(job_id)
    db_job = db.get_job(job_id)

    if not job and not db_job:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_generator():
        sent_idx = 0

        # 如果任务已完成或仅在数据库中存在，发送历史日志并结束
        if not job or job.status in ("done", "error", "stopped"):
            # 获取数据库中的历史日志
            if db_job:
                db_logs = db.get_job_logs(job_id)
                for entry in db_logs:
                    yield f"data: {json.dumps(entry)}\n\n"

                # 发送结束信号
                yield f"data: {json.dumps({'type': 'stream_end', 'status': db_job['status']})}\n\n"
            return

        # 实时推送运行中的任务日志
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
async def stop_job(job_id: str, _: bool = Depends(verify_key)):
    """手动停止任务"""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.stop()
    return {"status": "success", "message": "Job stopping..."}


@app.post("/api/shutdown")
async def shutdown_app(
    request: Request,
    x_admin_key: Optional[str] = Header(default=None),
):
    """Shut down the local packaged app when no write task is active."""
    if not is_loopback_request(request):
        raise HTTPException(status_code=403, detail="仅允许从本机退出软件")
    if settings.has_valid_admin_key():
        await verify_key(x_admin_key)
    if any(job.status in {"pending", "running"} for job in jobs.values()):
        raise HTTPException(status_code=409, detail="仍有运行中的任务，请先停止任务后再退出软件")

    tm.flush_all()
    db.flush()

    def exit_after_response():
        import time
        time.sleep(0.3)
        os._exit(0)

    import threading
    threading.Thread(target=exit_after_response, daemon=True).start()
    return {"status": "shutting_down"}


@app.post("/api/jobs/{job_id}/retry")
async def retry_job(job_id: str, _: bool = Depends(verify_key)):
    """Resume an incomplete task using its original non-secret settings."""
    previous = db.get_job(job_id)
    if not previous:
        raise HTTPException(status_code=404, detail="Job not found")
    if previous["status"] not in RETRYABLE_JOB_STATUSES:
        raise HTTPException(status_code=409, detail="仅失败、已停止或已中断的任务可以续跑")

    persisted = previous["config"]
    config_values = {
        name: persisted[name]
        for name in JobConfig.model_fields
        if name in persisted
    }
    try:
        config = JobConfig(**config_values)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"原任务配置无法继续使用: {exc}") from exc
    return await create_job(config, True)


def safe_csv_cell(value) -> str:
    """Protect exported reports from spreadsheet formula execution."""
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def format_failure_reasons(summary: dict) -> str:
    reasons = summary.get("failure_reasons") or {}
    if not reasons:
        return ""
    return "；".join(f"{name}: {count}" for name, count in reasons.items())


def format_usage_summary(usage: Optional[dict]) -> str:
    if usage is None:
        return "旧任务未记录"
    parts = []
    if usage.get("google_chars"):
        parts.append(f"Google {usage['google_chars']} 字符")
    if usage.get("deepl_chars"):
        parts.append(f"DeepL {usage['deepl_chars']} 字符")
    if usage.get("mymemory_words"):
        parts.append(f"MyMemory {usage['mymemory_words']} 词")
    if usage.get("gemini_requests"):
        parts.append(f"Gemini {usage['gemini_requests']} 次")
    if usage.get("groq_requests"):
        parts.append(f"Groq {usage['groq_requests']} 次")
    if usage.get("openai_requests"):
        parts.append(f"OpenAI {usage['openai_requests']} 次")
    return "；".join(parts) if parts else "无新增用量"


def failure_identity(failure: dict) -> tuple:
    return (
        failure.get("resource_type"),
        failure.get("product_id"),
        failure.get("locale"),
        failure.get("field"),
        failure.get("stage"),
        failure.get("category"),
        failure.get("reason"),
    )


def collect_failure_details(logs: list[dict]) -> list[dict]:
    failures = []
    seen = set()
    for entry in logs:
        detail = entry.get("data") or {}
        candidates = []
        if detail.get("failure"):
            candidates.append(detail["failure"])
        candidates.extend(detail.get("failure_details") or [])
        for failure in candidates:
            identity = failure_identity(failure)
            if identity in seen:
                continue
            seen.add(identity)
            failures.append(failure)
    return failures


def build_preview_url(domain: str | None, handle: str | None, locale: str | None, resource_type: str | None) -> str:
    if not domain or not handle or not locale:
        return ""
    paths = {
        "PRODUCT": "/products/",
        "COLLECTION": "/collections/",
        "PAGE": "/pages/",
        "ARTICLE": "/blogs/",
        "BLOG": "/blogs/",
        "SHOP_POLICY": "/policies/",
        "MENU": "/",
    }
    path = paths.get(resource_type or "PRODUCT", "/products/")
    return f"https://{domain}/{locale}{path}{handle}"


def compact_counter(counter: Counter) -> list[dict]:
    return [
        {"name": name, "count": count}
        for name, count in counter.most_common()
    ]


def build_job_analysis(report_job: dict, logs: Optional[list[dict]] = None) -> dict:
    logs = logs if logs is not None else db.get_job_logs(report_job["job_id"], limit=10000)
    config = report_job["config"]
    summary = report_job.get("summary") or {}
    usage = report_job.get("usage")
    failures = collect_failure_details(logs)

    failure_by_target = defaultdict(list)
    for failure in failures:
        failure_by_target[(
            failure.get("resource_type"),
            failure.get("product_id"),
            failure.get("locale"),
        )].append(failure)

    rows = []
    status_counts = Counter()
    resource_counts = Counter()
    locale_counts = defaultdict(Counter)
    failure_reasons = Counter(summary.get("failure_reasons") or {})
    seo_terms_counter = Counter(summary.get("seo_terms_used") or {})

    def append_outcome(entry: dict, detail: dict, locale: str, status: str, failure: Optional[dict] = None) -> None:
        resource_type = detail.get("resource_type")
        resource_id = detail.get("product_id")
        dry_run = bool(detail.get("dry_run"))
        status_label_map = {
            "success": "演练成功" if dry_run else "写回成功",
            "failed": "失败",
            "skipped": "已跳过",
            "interrupted": "中断",
        }
        status_counts[status] += 1
        resource_counts[resource_type or "UNKNOWN"] += 1
        if locale:
            locale_counts[locale][status] += 1
        rows.append({
            "time": entry.get("created_at"),
            "status": status,
            "status_label": status_label_map.get(status, status),
            "resource_type": resource_type,
            "resource_id": resource_id,
            "handle": detail.get("handle"),
            "domain": detail.get("domain"),
            "locale": locale,
            "dry_run": dry_run,
            "preview_url": build_preview_url(
                detail.get("domain"),
                detail.get("handle"),
                locale,
                resource_type,
            ),
            "failure": failure,
        })

    for entry in logs:
        if entry.get("type") != "product_done":
            continue
        detail = entry.get("data") or {}
        for locale in detail.get("success") or []:
            append_outcome(entry, detail, locale, "success")
        for locale in detail.get("skipped") or []:
            append_outcome(entry, detail, locale, "skipped")
        for locale in detail.get("interrupted") or []:
            append_outcome(entry, detail, locale, "interrupted")
        for locale in detail.get("failed") or []:
            failure = next(iter(failure_by_target.get((
                detail.get("resource_type"),
                detail.get("product_id"),
                locale,
            ), [])), None)
            append_outcome(entry, detail, locale, "failed", failure)

    for entry in logs:
        detail = entry.get("data") or {}
        for term in detail.get("seo_terms_used") or []:
            name = term.get("term")
            if name:
                seo_terms_counter[name] += 1

    if not rows and failures:
        for failure in failures:
            status_counts["failed"] += 1
            resource_counts[failure.get("resource_type") or "UNKNOWN"] += 1
            if failure.get("locale"):
                locale_counts[failure["locale"]]["failed"] += 1
            rows.append({
                "time": None,
                "status": "failed",
                "status_label": "失败",
                "resource_type": failure.get("resource_type"),
                "resource_id": failure.get("product_id"),
                "handle": failure.get("handle"),
                "domain": None,
                "locale": failure.get("locale"),
                "dry_run": bool(summary.get("dry_run")),
                "preview_url": "",
                "failure": failure,
            })

    if not failure_reasons and failures:
        failure_reasons.update(failure.get("category") or "未知错误" for failure in failures)

    translation_chars = 0
    ai_requests = 0
    if usage:
        translation_chars = int(usage.get("google_chars", 0)) + int(usage.get("deepl_chars", 0))
        ai_requests = (
            int(usage.get("gemini_requests", 0))
            + int(usage.get("groq_requests", 0))
            + int(usage.get("openai_requests", 0))
        )

    locale_breakdown = []
    for locale, counts in sorted(locale_counts.items()):
        total = sum(counts.values())
        locale_breakdown.append({
            "locale": locale,
            "success": counts.get("success", 0),
            "failed": counts.get("failed", 0),
            "skipped": counts.get("skipped", 0),
            "interrupted": counts.get("interrupted", 0),
            "total": total,
        })

    return {
        "job_id": report_job["job_id"],
        "store_domain": report_job["store_domain"],
        "status": report_job["status"],
        "created_at": report_job["created_at"],
        "updated_at": report_job["updated_at"],
        "config": {
            "enable_seo": config.get("enable_seo"),
            "locales": config.get("locales"),
            "resource_types": config.get("resource_types"),
            "limit": config.get("limit"),
            "dry_run": config.get("dry_run"),
            "force_translate": config.get("force_translate"),
        },
        "summary": summary,
        "usage": usage,
        "usage_summary": format_usage_summary(usage),
        "totals": {
            "processed": summary.get("products_processed", 0),
            "success": summary.get("total_success", status_counts.get("success", 0)),
            "failed": summary.get("total_failed", status_counts.get("failed", 0)),
            "skipped": summary.get("total_skipped", status_counts.get("skipped", 0)),
            "interrupted": summary.get("resources_interrupted", status_counts.get("interrupted", 0)),
            "translation_chars": translation_chars,
            "mymemory_words": int(usage.get("mymemory_words", 0)) if usage else 0,
            "ai_requests": ai_requests,
        },
        "status_counts": dict(status_counts),
        "resource_breakdown": compact_counter(resource_counts),
        "locale_breakdown": locale_breakdown,
        "failure_reasons": dict(failure_reasons),
        "failure_details": failures,
        "seo_terms_used": dict(seo_terms_counter),
        "result_rows": rows,
    }


def csv_response(output: io.StringIO, filename: str) -> Response:
    content = "\ufeff" + output.getvalue()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/jobs/{job_id}/report.csv")
async def download_job_report(job_id: str, _: bool = Depends(verify_key)):
    """Download a task summary and event log without persisted credentials."""
    db.flush()
    report_job = db.get_job(job_id)
    if not report_job:
        raise HTTPException(status_code=404, detail="Job not found")

    logs = db.get_job_logs(job_id, limit=10000)
    analysis = build_job_analysis(report_job, logs)
    config = report_job["config"]
    summary = analysis["summary"]
    usage = analysis["usage"]
    output = io.StringIO(newline="")
    writer = csv.writer(output)

    metadata = [
        ("任务 ID", report_job["job_id"]),
        ("店铺", report_job["store_domain"]),
        ("状态", report_job["status"]),
        ("创建时间", report_job["created_at"]),
        ("更新时间", report_job["updated_at"]),
        ("目标语言", ", ".join(config.get("locales") or ["全部已发布语言"])),
        ("内容类型", ", ".join(config.get("resource_types") or ["PRODUCT"])),
        ("SEO 重写", "开启" if config.get("enable_seo") else "关闭"),
        ("演练模式", "是" if config.get("dry_run") else "否"),
        ("处理资源数", summary.get("products_processed", "")),
        ("成功次数", summary.get("total_success", "")),
        ("失败次数", summary.get("total_failed", "")),
        ("失败原因汇总", format_failure_reasons(summary)),
        ("跳过次数", summary.get("total_skipped", "")),
        ("中断资源数", summary.get("resources_interrupted", "")),
        ("任务用量记录", "已记录" if usage is not None else "旧任务未记录"),
        ("Google 翻译字符数", usage.get("google_chars", 0) if usage is not None else ""),
        ("DeepL 翻译字符数", usage.get("deepl_chars", 0) if usage is not None else ""),
        ("MyMemory 翻译词数", usage.get("mymemory_words", 0) if usage is not None else ""),
        ("Gemini SEO 请求数", usage.get("gemini_requests", 0) if usage is not None else ""),
        ("Groq SEO 请求数", usage.get("groq_requests", 0) if usage is not None else ""),
        ("OpenAI SEO 请求数", usage.get("openai_requests", 0) if usage is not None else ""),
        ("本次使用 SEO 词", format_failure_reasons({"failure_reasons": analysis["seo_terms_used"]})),
        ("错误", report_job.get("error") or ""),
    ]
    for key, value in metadata:
        writer.writerow([safe_csv_cell(key), safe_csv_cell(value)])

    writer.writerow([])
    writer.writerow(["语言维度汇总"])
    writer.writerow(["语言", "成功", "失败", "跳过", "中断", "合计"])
    if analysis["locale_breakdown"]:
        for row in analysis["locale_breakdown"]:
            writer.writerow([
                safe_csv_cell(row["locale"]),
                safe_csv_cell(row["success"]),
                safe_csv_cell(row["failed"]),
                safe_csv_cell(row["skipped"]),
                safe_csv_cell(row["interrupted"]),
                safe_csv_cell(row["total"]),
            ])
    else:
        writer.writerow(["暂无语言明细", "", "", "", "", ""])

    writer.writerow([])
    writer.writerow(["成功/失败/跳过明细"])
    writer.writerow(["时间", "状态", "资源类型", "资源 ID", "Handle", "语言", "预览链接", "失败分类", "失败原因", "处理建议"])
    for row in analysis["result_rows"]:
        failure = row.get("failure") or {}
        writer.writerow([
            safe_csv_cell(row.get("time")),
            safe_csv_cell(row.get("status_label")),
            safe_csv_cell(row.get("resource_type")),
            safe_csv_cell(row.get("resource_id")),
            safe_csv_cell(row.get("handle")),
            safe_csv_cell(row.get("locale")),
            safe_csv_cell(row.get("preview_url")),
            safe_csv_cell(failure.get("category")),
            safe_csv_cell(failure.get("reason")),
            safe_csv_cell(failure.get("advice")),
        ])

    writer.writerow([])
    writer.writerow(["时间", "事件", "消息", "资源类型", "资源 ID", "语言", "失败阶段", "失败分类", "失败原因", "处理建议"])
    for entry in logs:
        detail = entry.get("data") or {}
        failure = detail.get("failure") or {}
        writer.writerow([
            safe_csv_cell(entry.get("created_at")),
            safe_csv_cell(entry.get("type")),
            safe_csv_cell(entry.get("message")),
            safe_csv_cell(detail.get("resource_type")),
            safe_csv_cell(detail.get("product_id")),
            safe_csv_cell(detail.get("locale")),
            safe_csv_cell(failure.get("stage_label")),
            safe_csv_cell(failure.get("category")),
            safe_csv_cell(failure.get("reason")),
            safe_csv_cell(failure.get("advice")),
        ])

    failures = analysis["failure_details"]
    if failures:
        writer.writerow([])
        writer.writerow(["失败明细"])
        writer.writerow(["资源类型", "资源 ID", "语言", "字段", "失败阶段", "失败分类", "失败原因", "处理建议", "引擎尝试"])
        for failure in failures:
            attempts = failure.get("attempts") or []
            attempt_text = "；".join(
                f"{attempt.get('engine')}: {attempt.get('error')}" for attempt in attempts
            )
            writer.writerow([
                safe_csv_cell(failure.get("resource_type")),
                safe_csv_cell(failure.get("product_id")),
                safe_csv_cell(failure.get("locale")),
                safe_csv_cell(failure.get("field")),
                safe_csv_cell(failure.get("stage_label")),
                safe_csv_cell(failure.get("category")),
                safe_csv_cell(failure.get("reason")),
                safe_csv_cell(failure.get("advice")),
                safe_csv_cell(attempt_text),
            ])

    return csv_response(output, f"translation-report-{job_id}.csv")


@app.get("/api/jobs/{job_id}/failures.csv")
async def download_failure_report(job_id: str, _: bool = Depends(verify_key)):
    """Download only actionable failure rows for troubleshooting."""
    db.flush()
    report_job = db.get_job(job_id)
    if not report_job:
        raise HTTPException(status_code=404, detail="Job not found")

    analysis = build_job_analysis(report_job, db.get_job_logs(job_id, limit=10000))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["失败清单"])
    writer.writerow(["任务 ID", safe_csv_cell(report_job["job_id"])])
    writer.writerow(["店铺", safe_csv_cell(report_job["store_domain"])])
    writer.writerow(["状态", safe_csv_cell(report_job["status"])])
    writer.writerow(["失败原因汇总", safe_csv_cell(format_failure_reasons({"failure_reasons": analysis["failure_reasons"]}))])
    writer.writerow([])
    writer.writerow(["资源类型", "资源 ID", "Handle", "语言", "字段", "失败阶段", "失败分类", "失败原因", "处理建议", "引擎尝试"])
    failures = analysis["failure_details"]
    if not failures:
        writer.writerow(["无失败记录", "", "", "", "", "", "", "", "", ""])
    for failure in failures:
        attempts = failure.get("attempts") or []
        attempt_text = "；".join(
            f"{attempt.get('engine')}: {attempt.get('error')}" for attempt in attempts
        )
        writer.writerow([
            safe_csv_cell(failure.get("resource_type")),
            safe_csv_cell(failure.get("product_id")),
            safe_csv_cell(failure.get("handle")),
            safe_csv_cell(failure.get("locale")),
            safe_csv_cell(failure.get("field")),
            safe_csv_cell(failure.get("stage_label")),
            safe_csv_cell(failure.get("category")),
            safe_csv_cell(failure.get("reason")),
            safe_csv_cell(failure.get("advice")),
            safe_csv_cell(attempt_text),
        ])
    return csv_response(output, f"translation-failures-{job_id}.csv")


@app.get("/api/jobs/{job_id}/delivery.csv")
async def download_delivery_report(job_id: str, _: bool = Depends(verify_key)):
    """Download a client-facing delivery report without internal provider errors."""
    db.flush()
    report_job = db.get_job(job_id)
    if not report_job:
        raise HTTPException(status_code=404, detail="Job not found")

    analysis = build_job_analysis(report_job, db.get_job_logs(job_id, limit=10000))
    config = analysis["config"]
    totals = analysis["totals"]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["客户交付报告"])
    writer.writerow(["店铺", safe_csv_cell(report_job["store_domain"])])
    writer.writerow(["任务 ID", safe_csv_cell(report_job["job_id"])])
    writer.writerow(["任务状态", safe_csv_cell(report_job["status"])])
    writer.writerow(["创建时间", safe_csv_cell(report_job["created_at"])])
    writer.writerow(["更新时间", safe_csv_cell(report_job["updated_at"])])
    writer.writerow(["目标语言", safe_csv_cell(", ".join(config.get("locales") or ["全部已发布语言"]))])
    writer.writerow(["内容类型", safe_csv_cell(", ".join(config.get("resource_types") or ["PRODUCT"]))])
    writer.writerow([])
    writer.writerow(["交付汇总"])
    writer.writerow(["处理资源数", safe_csv_cell(totals["processed"])])
    writer.writerow(["成功交付语言项", safe_csv_cell(totals["success"])])
    writer.writerow(["已跳过已有最新译文", safe_csv_cell(totals["skipped"])])
    writer.writerow(["需复核语言项", safe_csv_cell(totals["failed"] + totals["interrupted"])])
    writer.writerow(["使用 SEO 词", safe_csv_cell(format_failure_reasons({"failure_reasons": analysis["seo_terms_used"]}))])
    writer.writerow(["交付说明", "成功交付表示已写回 Shopify；跳过表示 Shopify 中已有最新译文；需复核项建议修复后续跑。"])
    writer.writerow([])
    writer.writerow(["交付明细"])
    writer.writerow(["状态", "资源类型", "资源 ID", "Handle", "语言", "线上预览链接", "客户备注"])
    if not analysis["result_rows"]:
        writer.writerow(["暂无明细", "", "", "", "", "", ""])
    for row in analysis["result_rows"]:
        status = row.get("status")
        if status == "failed":
            note = "未交付，需复核后续跑"
        elif status == "interrupted":
            note = "任务中断，需续跑"
        elif status == "skipped":
            note = "已有最新译文，未重复写回"
        else:
            note = "已交付"
        writer.writerow([
            safe_csv_cell(row.get("status_label")),
            safe_csv_cell(row.get("resource_type")),
            safe_csv_cell(row.get("resource_id")),
            safe_csv_cell(row.get("handle")),
            safe_csv_cell(row.get("locale")),
            safe_csv_cell(row.get("preview_url") if status in {"success", "skipped"} else ""),
            safe_csv_cell(note),
        ])
    return csv_response(output, f"customer-delivery-{job_id}.csv")


@app.get("/api/jobs/{job_id}/analysis")
async def get_job_analysis(job_id: str, _: bool = Depends(verify_key)):
    """Return structured job details for dashboard visualization."""
    db.flush()
    report_job = db.get_job(job_id)
    if not report_job:
        raise HTTPException(status_code=404, detail="Job not found")
    return build_job_analysis(report_job, db.get_job_logs(job_id, limit=10000))


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str, _: bool = Depends(verify_key)):
    """获取任务详情"""
    db.flush()
    job = jobs.get(job_id)
    if job:
        return {
            "job_id": job_id,
            "status": job.status,
            "progress": job.progress,
            "summary": job.summary,
            "usage": db.get_job_usage(job_id),
            "error": job.error,
        }

    db_job = db.get_job(job_id)
    if db_job:
        return {
            "job_id": db_job["job_id"],
            "status": db_job["status"],
            "progress": db_job["progress"],
            "summary": db_job["summary"],
            "usage": db_job["usage"],
            "error": db_job["error"],
        }

    raise HTTPException(status_code=404, detail="Job not found")


@app.get("/api/jobs")
async def list_jobs(_: bool = Depends(verify_key)):
    """获取所有任务历史（优先从数据库获取）"""
    db.flush()
    db_jobs = db.list_jobs(MAX_JOBS)
    result = []

    job_ids_in_db = set(j["job_id"] for j in db_jobs)
    for jid, job in reversed(list(jobs.items())):
        if jid not in job_ids_in_db:
            db_jobs.append({
                "job_id": jid,
                "store_domain": job.config.get("store_domain"),
                "config": job.config,
                "status": job.status,
                "progress": job.progress,
                "total": job.total,
                "summary": job.summary,
                "usage": db.get_job_usage(jid),
                "error": job.error,
                "created_at": None,
                "updated_at": None
            })

    db_jobs.sort(key=lambda x: x["created_at"] or "", reverse=True)

    for job_data in db_jobs[:MAX_JOBS]:
        result.append({
            "job_id": job_data["job_id"],
            "store_domain": job_data["store_domain"],
            "status": job_data["status"],
            "config": {
                "enable_seo": job_data["config"].get("enable_seo"),
                "locales": job_data["config"].get("locales"),
                "resource_types": job_data["config"].get("resource_types"),
                "limit": job_data["config"].get("limit"),
                "dry_run": job_data["config"].get("dry_run"),
                "force_translate": job_data["config"].get("force_translate"),
            },
            "summary": job_data["summary"],
            "usage": job_data.get("usage"),
            "error": job_data["error"],
            "created_at": job_data["created_at"],
            "updated_at": job_data["updated_at"],
        })
    return result


# ─────────────────────────────────────────────
# 启动
# ─────────────────────────────────────────────
if __name__ == "__main__":
    os.makedirs("web/static", exist_ok=True)
    os.makedirs("logs", exist_ok=True)
    should_open_browser = os.getenv("TRANSLATOR_OPEN_BROWSER", "true").lower() == "true"

    if existing_dashboard_is_running():
        logger.info("软件已在运行，正在打开现有管理面板")
        if should_open_browser:
            webbrowser.open(DASHBOARD_URL)
        sys.exit(0)

    if not port_is_available():
        show_startup_error(
            "无法启动：本机端口 8080 已被其他程序占用。\n"
            "请关闭占用程序后重新打开翻译软件。"
        )
        sys.exit(1)

    recover_interrupted_jobs()
    logger.info("Shopify AI Translator panel starting at %s", DASHBOARD_URL)

    # 自动打开浏览器
    def open_browser():
        try:
            # 稍等片刻确保服务已启动
            import time
            time.sleep(1.5)
            webbrowser.open(DASHBOARD_URL)
        except:
            pass

    if should_open_browser:
        import threading
        threading.Thread(target=open_browser, daemon=True).start()

    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
