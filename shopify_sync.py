"""
shopify_sync.py — Shopify 数据交互模块
负责：
  1. 查询店铺已启用语言列表 (shopLocales)
  2. 分页拉取可翻译产品数据 (translatableResources)
  3. 将翻译结果写回 Shopify (translationsRegister)
"""
import logging
import time
import requests
from typing import Generator

from config import settings
from utils.rate_limiter import rate_limiter

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
# GraphQL Queries & Mutations
# ─────────────────────────────────────────────

GQL_SHOP_LOCALES = """
query GetShopLocales {
  shopLocales {
    locale
    name
    primary
    published
  }
}
"""

def build_translatable_resources_query(target_locales: list[str]) -> str:
    """动态构建 GraphQL 查询，一次性拉取多种语言的现有翻译状态"""
    aliases = ""
    for loc in target_locales:
        # GraphQL 别名不能包含中划线，所以把 pt-BR 转换成 pt_BR
        alias_name = loc.replace("-", "_")
        aliases += f'        {alias_name}: translations(locale: "{loc}") {{ key outdated }}\n'

    return f"""
    query GetTranslatableResources($resourceType: TranslatableResourceType!, $after: String) {{
      translatableResources(resourceType: $resourceType, first: {settings.PRODUCTS_PER_PAGE}, after: $after) {{
        edges {{
          node {{
            resourceId
            translatableContent {{
              key
              value
              digest
              locale
            }}
    {aliases}
          }}
        }}
        pageInfo {{
          hasNextPage
          endCursor
        }}
      }}
    }}
    """

GQL_REGISTER_TRANSLATIONS = """
mutation RegisterTranslations($resourceId: ID!, $translations: [TranslationInput!]!) {
  translationsRegister(resourceId: $resourceId, translations: $translations) {
    translations {
      key
      value
      locale
    }
    userErrors {
      field
      message
    }
  }
}
"""


# ─────────────────────────────────────────────
# 核心函数
# ─────────────────────────────────────────────

class ShopifyClient:
    """封装单一店铺的 Shopify GraphQL 客户端"""
    def __init__(self, domain: str, token: str, api_version: str = settings.DEFAULT_SHOPIFY_API_VERSION):
        self.domain = domain
        self.api_url = f"https://{domain}/admin/api/{api_version}/graphql.json"
        self.headers = {
            "Content-Type": "application/json",
            "X-Shopify-Access-Token": token,
        }
        self.last_error = None

    def _gql_request(self, query: str, variables: dict = None) -> dict:
        """执行 GraphQL 请求（带限流控制和错误处理）"""
        rate_limiter.wait()

        payload = {"query": query}
        if variables:
            payload["variables"] = variables

        for attempt in range(1, settings.MAX_RETRIES + 1):
            try:
                resp = requests.post(
                    self.api_url,
                    json=payload,
                    headers=self.headers,
                    timeout=30,
                )

                if not rate_limiter.handle_response(resp):
                    continue

                resp.raise_for_status()
                data = resp.json()

                extensions = data.get("extensions", {})
                rate_limiter.handle_graphql_cost(extensions)

                if "errors" in data:
                    errors = data["errors"]
                    logger.error(f"GraphQL 错误 ({self.domain}): {errors}")
                    raise RuntimeError(f"GraphQL 错误: {errors}")

                return data.get("data", {})

            except requests.exceptions.RequestException as e:
                if attempt < settings.MAX_RETRIES:
                    wait = 2 ** attempt
                    logger.warning(f"[{self.domain}] 请求失败 (第{attempt}次)，{wait}s 后重试: {e}")
                    time.sleep(wait)
                else:
                    raise

    def get_shop_locales(self) -> tuple[str, dict[str, str]]:
        """获取店铺语言配置"""
        data = self._gql_request(GQL_SHOP_LOCALES)
        locales = data.get("shopLocales", [])

        source_locale = None
        target_locales = {}

        for loc in locales:
            if loc.get("primary"):
                source_locale = loc["locale"]
            else:
                if settings.SKIP_UNPUBLISHED and not loc.get("published"):
                    continue
                target_locales[loc["locale"]] = loc.get("name", loc["locale"])

        return source_locale, target_locales

    def iter_translatable_resources(self, resource_type: str, target_locales: list[str]) -> Generator[dict, None, None]:
        """分页拉取某类资源"""
        cursor = None
        page = 1
        query = build_translatable_resources_query(target_locales)

        while True:
            variables = {"resourceType": resource_type}
            if cursor:
                variables["after"] = cursor

            data = self._gql_request(query, variables)

            resources = data.get("translatableResources", {})
            edges = resources.get("edges", [])
            page_info = resources.get("pageInfo", {})

            for edge in edges:
                node = edge.get("node", {})
                node["translatableContent"] = [
                    item for item in node.get("translatableContent", [])
                    if item.get("value")
                ]
                if node["translatableContent"]:
                    yield node

            if not page_info.get("hasNextPage"):
                break

            cursor = page_info.get("endCursor")
            page += 1

    def register_translations(
        self,
        resource_id: str,
        locale: str,
        translations: dict[str, tuple[str, str]],
    ) -> bool:
        """将翻译结果写回 Shopify"""
        translation_inputs = []
        for key, (value, digest) in translations.items():
            if value:
                translation_inputs.append({
                    "key": key,
                    "value": value,
                    "locale": locale,
                    "translatableContentDigest": digest,
                })

        if not translation_inputs:
            return True

        variables = {
            "resourceId": resource_id,
            "translations": translation_inputs,
        }

        data = self._gql_request(GQL_REGISTER_TRANSLATIONS, variables)
        result = data.get("translationsRegister", {})
        user_errors = result.get("userErrors", [])

        if user_errors:
            self.last_error = "; ".join(
                f"{err.get('field') or 'translation'}: {err.get('message') or err}"
                for err in user_errors
            )
            for err in user_errors:
                logger.error(f"[{self.domain}] 推送错误 [{locale}] {resource_id}: {err}")
            return False

        self.last_error = None
        return True
