import json
import os
import threading
import logging

from config import settings

logger = logging.getLogger(__name__)

STORES_FILE = "data/stores.json"
_lock = threading.RLock()

def _migrate_from_env():
    """如果是首次运行，将 .env 中的单店铺数据迁移到 stores.json"""
    if os.path.exists(STORES_FILE):
        return

    os.makedirs(os.path.dirname(STORES_FILE), exist_ok=True)
    initial_stores = []
    
    domain = getattr(settings, "SHOPIFY_STORE_DOMAIN", "")
    token = getattr(settings, "SHOPIFY_ACCESS_TOKEN", "")
    api_version = getattr(settings, "SHOPIFY_API_VERSION", "2025-01")
    
    if domain and token:
        initial_stores.append({
            "domain": domain,
            "token": token,
            "api_version": api_version
        })
        
    try:
        with open(STORES_FILE, "w", encoding="utf-8") as f:
            json.dump({"stores": initial_stores}, f, indent=2)
        logger.info(f"✅ 成功将 .env 店铺数据迁移到 {STORES_FILE}")
    except Exception as e:
        logger.error(f"迁移店铺数据失败: {e}")

# 在模块加载时自动执行迁移
_migrate_from_env()

def get_all_stores() -> list[dict]:
    """返回所有店铺配置的列表"""
    with _lock:
        if not os.path.exists(STORES_FILE):
            return []
        try:
            with open(STORES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("stores", [])
        except Exception as e:
            logger.error(f"读取店铺文件失败: {e}")
            return []

def get_store(domain: str) -> dict | None:
    """根据 domain 获取特定店铺配置"""
    stores = get_all_stores()
    for s in stores:
        if s["domain"] == domain:
            return s
    return None

def add_or_update_store(domain: str, token: str, api_version: str = "2025-01") -> bool:
    """添加或更新店铺"""
    with _lock:
        stores = get_all_stores()
        updated = False
        for s in stores:
            if s["domain"] == domain:
                s["token"] = token
                if api_version:
                    s["api_version"] = api_version
                updated = True
                break
                
        if not updated:
            stores.append({
                "domain": domain,
                "token": token,
                "api_version": api_version
            })
            
        try:
            with open(STORES_FILE, "w", encoding="utf-8") as f:
                json.dump({"stores": stores}, f, indent=2)
            return True
        except Exception as e:
            logger.error(f"保存店铺失败: {e}")
            return False

def delete_store(domain: str) -> bool:
    """删除店铺"""
    with _lock:
        stores = get_all_stores()
        original_len = len(stores)
        stores = [s for s in stores if s["domain"] != domain]
        
        if len(stores) == original_len:
            return False # 没找到
            
        try:
            with open(STORES_FILE, "w", encoding="utf-8") as f:
                json.dump({"stores": stores}, f, indent=2)
            return True
        except Exception as e:
            logger.error(f"删除店铺失败: {e}")
            return False
