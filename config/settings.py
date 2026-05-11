"""
config/settings.py — 全局配置加载
从 .env 文件读取所有配置项，提供类型转换与默认值
"""
import os
from dotenv import load_dotenv

load_dotenv()

# ---------- Shopify ----------
SHOPIFY_STORE_DOMAIN: str = os.getenv("SHOPIFY_STORE_DOMAIN", "")
SHOPIFY_ACCESS_TOKEN: str = os.getenv("SHOPIFY_ACCESS_TOKEN", "")
SHOPIFY_API_VERSION: str = os.getenv("SHOPIFY_API_VERSION", "2024-01")
# 不再使用全局 API_URL 和 HEADERS，改为在 ShopifyClient 中动态初始化

# ---------- AI API Keys ----------
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
DEEPL_API_KEY: str = os.getenv("DEEPL_API_KEY", "")

# ---------- 管理员鉴权 ----------
ADMIN_KEY: str = os.getenv("ADMIN_KEY", "ADMIN_KEY")

# ---------- 功能开关 ----------
ENABLE_SEO_REWRITE: bool = os.getenv("ENABLE_SEO_REWRITE", "true").lower() == "true"
SKIP_UNPUBLISHED: bool = os.getenv("SKIP_UNPUBLISHED", "true").lower() == "true"

# ---------- 性能调优 ----------
REQUEST_DELAY: float = float(os.getenv("REQUEST_DELAY", "0.5"))
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

# ---------- 翻译批次大小 ----------
# Shopify GraphQL 每次最多拉取的产品数量
PRODUCTS_PER_PAGE: int = int(os.getenv("PRODUCTS_PER_PAGE", "10"))

def validate():
    """启动时校验必填配置 (Shopify配置已移至 store_manager)"""
    pass

def update_env(updates: dict):
    """更新 .env 文件并刷新内存变量"""
    import dotenv
    env_path = ".env"
    
    # 如果文件不存在，创建一个空的
    if not os.path.exists(env_path):
        open(env_path, "w", encoding="utf-8").close()

    # 写入文件
    for key, value in updates.items():
        if value is not None:
            dotenv.set_key(env_path, key, str(value))
    
    # 重新加载环境变量
    load_dotenv(override=True)
    
    # 更新当前模块的全局变量
    global SHOPIFY_STORE_DOMAIN, SHOPIFY_ACCESS_TOKEN, SHOPIFY_API_VERSION
    global GEMINI_API_KEY, GROQ_API_KEY, DEEPL_API_KEY, ADMIN_KEY
    
    SHOPIFY_STORE_DOMAIN = os.getenv("SHOPIFY_STORE_DOMAIN", "")
    SHOPIFY_ACCESS_TOKEN = os.getenv("SHOPIFY_ACCESS_TOKEN", "")
    SHOPIFY_API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2024-01")
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
    DEEPL_API_KEY = os.getenv("DEEPL_API_KEY", "")
    ADMIN_KEY = os.getenv("ADMIN_KEY", "ADMIN_KEY")
