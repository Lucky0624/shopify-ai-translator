import json
import os
import re
import threading
import logging

from config import settings
from utils.crypto import encrypt_token, decrypt_token

logger = logging.getLogger(__name__)

STORES_FILE = "data/stores.json"
_lock = threading.RLock()
ENCRYPTION_VERSION = 2


def _normalize_domain(domain: str) -> str:
    normalized = (domain or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", normalized):
        raise ValueError("店铺域名必须为有效的 *.myshopify.com 域名")
    return normalized


def _normalize_api_version(api_version: str) -> str:
    version = (api_version or settings.DEFAULT_SHOPIFY_API_VERSION).strip()
    if not re.fullmatch(r"\d{4}-\d{2}", version):
        raise ValueError("Shopify API 版本格式必须为 YYYY-MM")
    if version < settings.MIN_SUPPORTED_SHOPIFY_API_VERSION:
        raise ValueError(
            f"Shopify API 版本不得早于 {settings.MIN_SUPPORTED_SHOPIFY_API_VERSION}"
        )
    return version


def _migrate_from_env():
    """如果是首次运行，将 .env 中的单店铺数据迁移到 stores.json"""
    if os.path.exists(STORES_FILE):
        return

    os.makedirs(os.path.dirname(STORES_FILE), exist_ok=True)
    initial_stores = []

    domain = getattr(settings, "SHOPIFY_STORE_DOMAIN", "")
    token = getattr(settings, "SHOPIFY_ACCESS_TOKEN", "")
    api_version = getattr(settings, "SHOPIFY_API_VERSION", settings.DEFAULT_SHOPIFY_API_VERSION)

    if domain and token:
        try:
            if api_version < settings.MIN_SUPPORTED_SHOPIFY_API_VERSION:
                api_version = settings.DEFAULT_SHOPIFY_API_VERSION
            initial_stores.append({
                "domain": _normalize_domain(domain),
                "token": encrypt_token(token),
                "api_version": _normalize_api_version(api_version),
                "encrypted": True,
                "encryption_version": ENCRYPTION_VERSION,
            })
        except ValueError as exc:
            logger.error("无法迁移 .env 中的店铺配置: %s", exc)

    if _save_raw_stores(initial_stores):
        logger.info("成功将 .env 店铺数据迁移到 %s", STORES_FILE)
    else:
        logger.error("迁移店铺数据失败")

def _read_raw_stores() -> list[dict]:
    """读取原始店铺数据（token 保持原样，不自动解密）"""
    if not os.path.exists(STORES_FILE):
        return []
    try:
        with open(STORES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("stores", [])
    except Exception as e:
        logger.error(f"读取店铺文件失败: {e}")
        return []


def _save_raw_stores(stores: list[dict]) -> bool:
    """保存原始店铺数据（token 保持原样，不自动加密）"""
    with _lock:
        temp_file = f"{STORES_FILE}.tmp"
        try:
            os.makedirs(os.path.dirname(STORES_FILE), exist_ok=True)
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump({"stores": stores}, f, indent=2)
            os.replace(temp_file, STORES_FILE)
            return True
        except Exception as e:
            logger.error(f"保存店铺失败: {e}")
            if os.path.exists(temp_file):
                os.remove(temp_file)
            return False


def _decrypt_store(store: dict) -> dict:
    """解密单个店铺的 token"""
    if store.get("encrypted", False) and store.get("token"):
        store["token"] = decrypt_token(store["token"])
    return store


def migrate_stored_data() -> dict:
    """Encrypt legacy plaintext tokens and upgrade unsupported API versions."""
    with _lock:
        stores = _read_raw_stores()
        encrypted_count = 0
        version_count = 0
        changed = False

        for store in stores:
            token = store.get("token", "")
            if token and not store.get("encrypted", False):
                store["token"] = encrypt_token(token)
                store["encrypted"] = True
                store["encryption_version"] = ENCRYPTION_VERSION
                encrypted_count += 1
                changed = True
            elif token and store.get("encrypted", False) and store.get("encryption_version") != ENCRYPTION_VERSION:
                store["token"] = encrypt_token(decrypt_token(token))
                store["encryption_version"] = ENCRYPTION_VERSION
                encrypted_count += 1
                changed = True

            api_version = store.get("api_version", "")
            if not api_version or api_version < settings.MIN_SUPPORTED_SHOPIFY_API_VERSION:
                store["api_version"] = settings.DEFAULT_SHOPIFY_API_VERSION
                version_count += 1
                changed = True

        if changed and not _save_raw_stores(stores):
            raise RuntimeError("无法迁移店铺凭据配置")

        return {"encrypted_tokens": encrypted_count, "upgraded_api_versions": version_count}


def get_all_stores() -> list[dict]:
    """返回所有店铺配置的列表（token 自动解密）"""
    with _lock:
        stores = _read_raw_stores()
        return [_decrypt_store(s.copy()) for s in stores]


def get_store(domain: str) -> dict | None:
    """根据 domain 获取特定店铺配置（token 自动解密）"""
    domain = _normalize_domain(domain)
    stores = get_all_stores()
    for s in stores:
        if _normalize_domain(s["domain"]) == domain:
            return s
    return None


def add_or_update_store(domain: str, token: str, api_version: str = settings.DEFAULT_SHOPIFY_API_VERSION) -> bool:
    """添加或更新店铺（token 自动加密）"""
    domain = _normalize_domain(domain)
    api_version = _normalize_api_version(api_version)
    token = (token or "").strip()
    if not token:
        raise ValueError("Shopify token 不能为空")
    with _lock:
        stores = _read_raw_stores()
        updated = False
        for s in stores:
            if s["domain"] == domain:
                s["token"] = encrypt_token(token)
                s["encrypted"] = True
                s["encryption_version"] = ENCRYPTION_VERSION
                if api_version:
                    s["api_version"] = api_version
                updated = True
                break

        if not updated:
            stores.append({
                "domain": domain,
                "token": encrypt_token(token),
                "api_version": api_version,
                "encrypted": True,
                "encryption_version": ENCRYPTION_VERSION,
            })

        return _save_raw_stores(stores)


_migrate_from_env()
_migration_result = migrate_stored_data()
if any(_migration_result.values()):
    logger.info("店铺配置迁移完成: %s", _migration_result)


def delete_store(domain: str) -> bool:
    """删除店铺"""
    with _lock:
        stores = _read_raw_stores()
        original_len = len(stores)
        stores = [s for s in stores if s["domain"] != domain]

        if len(stores) == original_len:
            return False

        return _save_raw_stores(stores)
