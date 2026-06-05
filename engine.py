# -*- coding: utf-8 -*-
"""
engine.py — 翻译核心引擎（解耦版）
支持 CLI 和 Web 两种调用方式，通过 callback 推送进度
"""
import logging
import re
import time
import threading
from typing import Callable, Optional

from config import settings
from shopify_sync import ShopifyClient
from translator import TranslationUnavailableError, translate_product_fields
from seo_optimizer import seo_rewrite_product
from database import db
from utils.stats_tracker import bind_job_usage, unbind_job_usage
import translation_memory as tm

logger = logging.getLogger(__name__)

FAILURE_STAGE_LABELS = {
    "translation": "翻译引擎",
    "seo": "SEO 重写",
    "shopify_write": "Shopify 写回",
    "job": "任务执行",
}

SECRET_PATTERNS = [
    (re.compile(r"shpat_[A-Za-z0-9_\-]+"), "shpat_***"),
    (re.compile(r"AIza[A-Za-z0-9_\-]+"), "AIza***"),
    (re.compile(r"gsk_[A-Za-z0-9_\-]+"), "gsk_***"),
    (re.compile(r"sk-[A-Za-z0-9_\-]+"), "sk-***"),
]


def sanitize_error_message(value, limit: int = 600) -> str:
    message = str(value) if value is not None else "未知错误"
    message = " ".join(message.split())
    for pattern, replacement in SECRET_PATTERNS:
        message = pattern.sub(replacement, message)
    return message[:limit] + ("..." if len(message) > limit else "")


def classify_failure(stage: str, message: str, error: Exception | None = None) -> tuple[str, str]:
    text = (message or "").lower()
    if isinstance(error, TranslationUnavailableError) or "所有翻译引擎均失败" in message:
        return "翻译引擎不可用", "查看失败明细中的各引擎错误；可稍后重试，或配置 DeepL / 检查网络代理。"
    if any(token in text for token in ("401", "unauthorized", "invalid api key", "invalid access token")):
        return "认证失败", "检查 Shopify token 或第三方 API Key 是否正确，并在系统配置中重新保存。"
    if any(token in text for token in ("403", "forbidden", "access denied", "write_translations", "read_translations")):
        return "权限不足", "确认 Shopify App 已授予 read_translations / write_translations 以及对应资源读取权限。"
    if any(token in text for token in ("429", "too many requests", "rate limit", "rate_limit", "resource_exhausted", "quota")):
        return "限流或额度不足", "等待一段时间后续跑；必要时降低任务范围或配置备用翻译服务。"
    if any(token in text for token in ("timeout", "timed out")):
        return "网络超时", "检查网络连接/代理，或稍后通过历史记录续跑失败任务。"
    if any(token in text for token in ("connection", "network", "dns", "name resolution", "remote end closed")):
        return "网络连接异常", "检查本机网络、代理和防火墙是否允许访问 Shopify 与翻译服务。"
    if "digest" in text:
        return "内容摘要过期", "Shopify 内容可能已变化；续跑会重新拉取最新 digest 后再写回。"
    if any(token in text for token in ("locale", "language", "target_lang", "unsupported")):
        return "语言不支持或语言代码错误", "检查目标语言是否已在 Shopify 发布，或尝试配置 DeepL/其他翻译引擎。"
    if stage == "shopify_write" or "graphql" in text:
        return "Shopify API 错误", "查看报告中的 Shopify 错误详情，确认权限、资源状态和 API 版本。"
    return "未知错误", "查看完整报告中的错误文本；如果重复出现，可以把该条错误发给我继续定位。"


def build_failure_detail(
    *,
    stage: str,
    resource_type: str | None,
    product_id: str | None,
    handle: str | None,
    locale: str | None,
    error,
) -> dict:
    message = sanitize_error_message(error)
    category, advice = classify_failure(stage, message, error if isinstance(error, Exception) else None)
    attempts = getattr(error, "attempts", None) or []
    return {
        "stage": stage,
        "stage_label": FAILURE_STAGE_LABELS.get(stage, stage),
        "category": category,
        "reason": message,
        "advice": advice,
        "resource_type": resource_type,
        "product_id": product_id,
        "handle": handle,
        "locale": locale,
        "field": getattr(error, "field", None),
        "attempts": attempts,
    }


class TranslationJob:
    """翻译任务状态管理"""

    def __init__(self, job_id: str, config: dict):
        self.job_id = job_id
        self.config = config
        self.status = "pending"   # pending / running / done / error
        self.progress = 0
        self.total = 0
        self.logs = []
        self.summary = {}
        self.error = None
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._stop_requested = False

        # Persist only non-secret job metadata; credentials stay in memory.
        store_domain = config.get("store_domain", "unknown")
        stored_config = {
            key: value for key, value in config.items()
            if key not in {"store_token", "admin_key"}
        }
        db.create_job(job_id, store_domain, stored_config)

    def stop(self):
        """停止任务"""
        with self._state_lock:
            if self.status in {"pending", "running"}:
                self._stop_requested = True
                self.status = "stopped"
                db.update_job_status(self.job_id, "stopped")

    def emit(self, event_type: str, data: dict, callback: Callable = None):
        """记录日志并推送事件"""
        entry = {"type": event_type, **data}
        self.logs.append(entry)

        # 持久化日志到数据库
        message = data.get("message", "")
        log_data = {k: v for k, v in data.items() if k != "message"}
        db.add_log(self.job_id, event_type, message, log_data)

        if callback:
            callback(entry)

    def run(self, callback: Callable = None):
        """在后台线程中执行翻译任务"""
        self._thread = threading.Thread(
            target=self._execute, args=(callback,), daemon=True
        )
        self._thread.start()

    def _execute(self, callback: Callable = None):
        with self._state_lock:
            if self._stop_requested:
                db.flush()
                return
            self.status = "running"
            db.update_job_status(self.job_id, "running")

        cfg = self.config
        store_domain = cfg.get("store_domain")
        store_token = cfg.get("store_token")
        store_api_version = cfg.get("store_api_version", settings.DEFAULT_SHOPIFY_API_VERSION)

        if not store_domain or not store_token:
            self.status = "error"
            self.error = "Missing store credentials in job config"
            db.update_job_status(self.job_id, "error", error=self.error)
            self.emit("error", {"message": self.error}, callback)
            db.flush()
            return

        client = ShopifyClient(store_domain, store_token, store_api_version)

        enable_seo = cfg.get("enable_seo", False)
        filter_locales = set(cfg.get("locales", []))
        filter_product_ids = set(str(x) for x in cfg.get("product_ids", []))
        skip_seo_ids = set(str(x) for x in cfg.get("skip_seo_ids", []))
        resource_types = cfg.get("resource_types") or ["PRODUCT"]
        limit = cfg.get("limit")
        dry_run = cfg.get("dry_run", False)
        force_translate = cfg.get("force_translate", False)
        usage_token = bind_job_usage(
            lambda metric, amount: db.add_job_usage(self.job_id, metric, amount)
        )

        try:
            # 获取语言列表
            self.emit("log", {"message": f"正在获取店铺 {store_domain} 的语言列表..."}, callback)
            source_locale, all_target_locales = client.get_shop_locales()

            # 由于 get_shop_locales 现在的返回值变成了 target_locales_dict，我们取它的 keys
            all_target_locales_keys = list(all_target_locales.keys())

            target_locales = (
                [l for l in all_target_locales_keys if l in filter_locales]
                if filter_locales else all_target_locales_keys
            )

            self.emit("locales", {
                "source": source_locale,
                "targets": target_locales,
                "message": f"找到 {len(target_locales)} 种目标语言: {', '.join(target_locales)}"
            }, callback)

            total_success = 0
            total_failed = 0
            total_skipped = 0
            resources_interrupted = 0
            failure_details = []
            failure_reasons = {}
            seo_terms_used = {}
            processed = 0

            def record_failure(failure: dict) -> None:
                failure_details.append(failure)
                category = failure["category"]
                failure_reasons[category] = failure_reasons.get(category, 0) + 1

            # 遍历请求的所有资源类型
            for res_type in resource_types:
                if self.status == "stopped": break
                self.emit("log", {"message": f"--- 开始处理资源类型: {res_type} ---"}, callback)

                for node in client.iter_translatable_resources(res_type, target_locales):
                    if self.status == "stopped": break
                    resource_id = node["resourceId"]
                    numeric_id = resource_id.split("/")[-1]
                    handle = node.get("handle")
                    content_items = node["translatableContent"]

                    # 产品 ID 过滤逻辑
                    if filter_product_ids and numeric_id not in filter_product_ids:
                        continue

                    processed += 1
                    self.progress = processed
                    db.update_job_status(self.job_id, self.status, progress=processed)

                    self.emit("product_start", {
                        "product_id": numeric_id,
                        "handle": handle,
                        "domain": store_domain,
                        "resource_type": res_type,
                        "processed": processed,
                        "message": f"正在处理 {res_type} {numeric_id} ({processed})..."
                    }, callback)

                    locales_success = []
                    locales_failed = []
                    locales_skipped = []
                    locales_interrupted = []
                    locale_failure_details = []

                    for locale in target_locales:
                        if self.status == "stopped": break
                        alias_name = locale.replace("-", "_")
                        existing_translations = node.get(alias_name, [])

                        # 差量过滤逻辑
                        items_to_translate = []
                        skipped_count = 0

                        if force_translate:
                            items_to_translate = content_items
                        else:
                            # 判断该 key 是否已翻译且未过期
                            for item in content_items:
                                key = item["key"]
                                # 寻找现有的翻译状态
                                existing_status = next((t for t in existing_translations if t["key"] == key), None)

                                if existing_status and not existing_status.get("outdated"):
                                    skipped_count += 1
                                else:
                                    items_to_translate.append(item)

                        if not items_to_translate:
                            self.emit("log", {
                                "message": f"  [{locale}] 跳过 (所有 {skipped_count} 个字段已是最新)",
                                "product_id": numeric_id,
                                "handle": handle,
                                "domain": store_domain,
                                "locale": locale,
                            }, callback)
                            locales_skipped.append(locale)
                            total_skipped += 1
                            continue

                        try:
                            msg = f"  [{locale}] 正在翻译 {len(items_to_translate)} 个字段..."
                            if skipped_count > 0:
                                msg += f" (已跳过 {skipped_count} 个)"

                            self.emit("log", {
                                "message": msg,
                                "product_id": numeric_id,
                                "locale": locale,
                            }, callback)

                            # 翻译（带翻译记忆库支持）
                            translations = translate_product_fields(
                                items_to_translate,
                                locale,
                                store_domain=store_domain,
                                source_locale=source_locale
                            )

                            if self.status == "stopped":
                                break

                            # SEO 重写
                            if enable_seo and numeric_id not in skip_seo_ids:
                                self.emit("log", {
                                    "message": f"  [{locale}] 正在进行 AI SEO 关键词重写...",
                                    "product_id": numeric_id,
                                    "locale": locale,
                                }, callback)
                                translations, seo_metadata = seo_rewrite_product(
                                    translations,
                                    locale,
                                    resource_type=res_type,
                                    return_metadata=True,
                                )
                                used_terms = seo_metadata.get("used_terms") or []
                                for term in used_terms:
                                    name = term.get("term")
                                    if not name:
                                        continue
                                    seo_terms_used[name] = seo_terms_used.get(name, 0) + 1
                                if used_terms:
                                    self.emit("log", {
                                        "message": (
                                            f"  [{locale}] SEO 词库命中: "
                                            + ", ".join(term["term"] for term in used_terms)
                                        ),
                                        "level": "seo",
                                        "product_id": numeric_id,
                                        "handle": handle,
                                        "domain": store_domain,
                                        "resource_type": res_type,
                                        "locale": locale,
                                        "seo_terms_used": used_terms,
                                    }, callback)

                            if self.status == "stopped":
                                break

                            # 写回 Shopify
                            if not dry_run:
                                success = client.register_translations(resource_id, locale, translations)
                                if success:
                                    locales_success.append(locale)
                                    total_success += 1
                                else:
                                    failure = build_failure_detail(
                                        stage="shopify_write",
                                        resource_type=res_type,
                                        product_id=numeric_id,
                                        handle=handle,
                                        locale=locale,
                                        error=client.last_error or "Shopify 写回失败，但未返回详细错误。",
                                    )
                                    record_failure(failure)
                                    locale_failure_details.append(failure)
                                    locales_failed.append(locale)
                                    total_failed += 1
                                    self.emit("log", {
                                        "message": (
                                            f"  [{locale}] 写回失败: "
                                            f"{failure['category']} - {failure['reason']}；建议：{failure['advice']}"
                                        ),
                                        "level": "error",
                                        "product_id": numeric_id,
                                        "handle": handle,
                                        "domain": store_domain,
                                        "resource_type": res_type,
                                        "locale": locale,
                                        "failure": failure,
                                    }, callback)
                            else:
                                locales_success.append(locale)
                                total_success += 1

                        except Exception as e:
                            stage = "translation" if isinstance(e, TranslationUnavailableError) else "job"
                            failure = build_failure_detail(
                                stage=stage,
                                resource_type=res_type,
                                product_id=numeric_id,
                                handle=handle,
                                locale=locale,
                                error=e,
                            )
                            record_failure(failure)
                            locale_failure_details.append(failure)
                            logger.error("Error: %s [%s]: %s", resource_id, locale, e)
                            locales_failed.append(locale)
                            total_failed += 1
                            self.emit("log", {
                                "message": (
                                    f"  [{locale}] 失败: "
                                    f"{failure['category']} - {failure['reason']}；建议：{failure['advice']}"
                                ),
                                "level": "error",
                                "product_id": numeric_id,
                                "handle": handle,
                                "domain": store_domain,
                                "resource_type": res_type,
                                "locale": locale,
                                "failure": failure,
                            }, callback)
                    if self.status == "stopped":
                        finished_locales = set(locales_success + locales_failed + locales_skipped)
                        locales_interrupted = [
                            locale for locale in target_locales
                            if locale not in finished_locales
                        ]
                        if locales_interrupted:
                            resources_interrupted += 1

                    self.emit("product_done", {
                        "product_id": numeric_id,
                        "handle": handle,
                        "domain": store_domain,
                        "resource_type": res_type,
                        "dry_run": dry_run,
                        "success": locales_success,
                        "failed": locales_failed,
                        "skipped": locales_skipped,
                        "interrupted": locales_interrupted,
                        "failure_details": locale_failure_details,
                        "message": (
                            f"{res_type} {numeric_id}: {len(locales_success)} "
                            f"{'演练成功' if dry_run else '成功'}, "
                            f"{len(locales_failed)} 失败, {len(locales_skipped)} 跳过, "
                            f"{len(locales_interrupted)} 中断"
                        ),
                    }, callback)

                    if limit and processed >= limit:
                        break

                if limit and processed >= limit:
                    self.emit("log", {
                        "message": f"已达到 {limit} 个项目的限制，停止执行。"
                    }, callback)
                    break

            if self.status == "stopped":
                self.emit("log", {"message": "🛑 任务已被手动停止。"}, callback)

            self.summary = {
                "products_processed": processed,
                "languages": len(target_locales),
                "total_success": total_success,
                "total_failed": total_failed,
                "total_skipped": total_skipped,
                "resources_interrupted": resources_interrupted,
                "failure_reasons": failure_reasons,
                "failure_samples": failure_details[:50],
                "seo_terms_used": seo_terms_used,
                "seo_enabled": enable_seo,
                "dry_run": dry_run,
                "usage": db.get_job_usage(self.job_id) or {},
            }
            if self.status != "stopped":
                self.status = "done"

            self.emit("complete", {
                "summary": self.summary,
                "status": self.status,
                "message": "翻译任务已全部完成！" if self.status == "done" else "任务已手动停止"
            }, callback)

            # 更新最终状态
            db.update_job_status(self.job_id, self.status, progress=processed, summary=self.summary)

        except Exception as e:
            self.status = "error"
            self.error = str(e)
            failure = build_failure_detail(
                stage="job",
                resource_type=None,
                product_id=None,
                handle=None,
                locale=None,
                error=e,
            )
            self.summary = {
                "failure_reasons": {failure["category"]: 1},
                "failure_samples": [failure],
                "usage": db.get_job_usage(self.job_id) or {},
            }
            db.update_job_status(self.job_id, "error", summary=self.summary, error=self.error)
            self.emit("error", {
                "message": f"严重错误: {failure['category']} - {failure['reason']}；建议：{failure['advice']}",
                "failure": failure,
            }, callback)
            logger.exception("Translation job failed")
        finally:
            unbind_job_usage(usage_token)
            tm.flush_all()
            db.flush()
