# -*- coding: utf-8 -*-
"""
engine.py — 翻译核心引擎（解耦版）
支持 CLI 和 Web 两种调用方式，通过 callback 推送进度
"""
import logging
import time
import threading
from typing import Callable, Optional

from config import settings
from shopify_sync import ShopifyClient
from translator import translate_product_fields
from seo_optimizer import seo_rewrite_product

logger = logging.getLogger(__name__)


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

    def stop(self):
        """停止任务"""
        if self.status == "running":
            self.status = "stopped"

    def emit(self, event_type: str, data: dict, callback: Callable = None):
        """记录日志并推送事件"""
        entry = {"type": event_type, **data}
        self.logs.append(entry)
        if callback:
            callback(entry)

    def run(self, callback: Callable = None):
        """在后台线程中执行翻译任务"""
        self._thread = threading.Thread(
            target=self._execute, args=(callback,), daemon=True
        )
        self._thread.start()

    def _execute(self, callback: Callable = None):
        self.status = "running"
        cfg = self.config
        store_domain = cfg.get("store_domain")
        store_token = cfg.get("store_token")
        store_api_version = cfg.get("store_api_version", "2024-01")
        
        if not store_domain or not store_token:
            self.status = "error"
            self.error = "Missing store credentials in job config"
            self.emit("error", {"message": self.error}, callback)
            return

        client = ShopifyClient(store_domain, store_token, store_api_version)

        enable_seo = cfg.get("enable_seo", False)
        filter_locales = set(cfg.get("locales", []))
        filter_product_ids = set(str(x) for x in cfg.get("product_ids", []))
        skip_seo_ids = set(str(x) for x in cfg.get("skip_seo_ids", []))
        resource_types = cfg.get("resource_types", ["PRODUCT"])
        limit = cfg.get("limit")
        dry_run = cfg.get("dry_run", False)
        force_translate = cfg.get("force_translate", False)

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
            processed = 0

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

                    self.emit("product_start", {
                        "product_id": numeric_id,
                        "handle": handle,
                        "domain": store_domain,
                        "processed": processed,
                        "message": f"正在处理 {res_type} {numeric_id} ({processed})..."
                    }, callback)

                    locales_success = []
                    locales_failed = []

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
                            locales_success.append(locale)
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

                            # 翻译
                            translations = translate_product_fields(items_to_translate, locale)

                            # SEO 重写
                            if enable_seo and numeric_id not in skip_seo_ids:
                                self.emit("log", {
                                    "message": f"  [{locale}] 正在进行 AI SEO 关键词重写...",
                                    "product_id": numeric_id,
                                    "locale": locale,
                                }, callback)
                                translations = seo_rewrite_product(translations, locale)

                            # 写回 Shopify
                            if not dry_run:
                                success = client.register_translations(resource_id, locale, translations)
                                if success:
                                    locales_success.append(locale)
                                    total_success += 1
                                else:
                                    locales_failed.append(locale)
                                    total_failed += 1
                            else:
                                locales_success.append(locale)
                                total_success += 1

                        except Exception as e:
                            logger.error(f"Error: {resource_id} [{locale}]: {e}")
                            locales_failed.append(locale)
                            total_failed += 1
                            self.emit("log", {
                                "message": f"  [{locale}] 错误: {e}",
                                "level": "error",
                                "product_id": numeric_id,
                                "handle": handle,
                                "domain": store_domain,
                                "locale": locale,
                            }, callback)
                    self.emit("product_done", {
                        "product_id": numeric_id,
                        "handle": handle,
                        "domain": store_domain,
                        "success": locales_success,
                        "failed": locales_failed,
                        "message": f"{res_type} {numeric_id}: {len(locales_success)} 成功, {len(locales_failed)} 失败",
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
                "seo_enabled": enable_seo,
                "dry_run": dry_run,
            }
            if self.status != "stopped":
                self.status = "done"

            self.emit("complete", {
                "summary": self.summary,
                "message": "翻译任务已全部完成！" if self.status == "done" else "任务已手动停止"
            }, callback)

        except Exception as e:
            self.status = "error"
            self.error = str(e)
            self.emit("error", {"message": f"严重错误: {e}"}, callback)
            logger.exception("Translation job failed")
