"""
utils/rate_limiter.py — Shopify API 限流控制
Shopify GraphQL 使用令牌桶算法：桶容量 1000，每秒恢复 50 点
超出限制时响应头会包含 X-Shopify-Shop-Api-Call-Limit
"""
import time
import logging

logger = logging.getLogger(__name__)


class ShopifyRateLimiter:
    """
    基于响应头的 Shopify 限流控制器
    - 当接近限制时自动暂停
    - 检测 429 响应并等待
    """

    def __init__(self, base_delay: float = 0.5):
        self.base_delay = base_delay  # 每次请求后的基础延迟（秒）
        self._last_call_limit: str = ""

    def wait(self):
        """请求前等待基础延迟"""
        time.sleep(self.base_delay)

    def handle_response(self, response) -> bool:
        """
        处理响应头，检测限流状态
        :return: True 表示正常，False 表示被限流需要重试
        """
        # 处理 429 Too Many Requests
        if response.status_code == 429:
            retry_after = int(response.headers.get("Retry-After", 10))
            logger.warning(f"⚠️  Shopify 限流 (429)，等待 {retry_after}s 后重试...")
            time.sleep(retry_after)
            return False

        # 检查令牌桶使用情况（REST API 响应头）
        call_limit = response.headers.get("X-Shopify-Shop-Api-Call-Limit", "")
        if call_limit:
            self._last_call_limit = call_limit
            try:
                used, total = map(int, call_limit.split("/"))
                usage_ratio = used / total
                if usage_ratio > 0.8:
                    wait_time = 2.0
                    logger.warning(f"⚠️  API 使用率 {call_limit}，暂停 {wait_time}s...")
                    time.sleep(wait_time)
                elif usage_ratio > 0.6:
                    time.sleep(1.0)
            except ValueError:
                pass

        # 检查 GraphQL throttle 扩展字段
        return True

    def handle_graphql_cost(self, extensions: dict):
        """
        处理 GraphQL 响应中的 cost 字段
        Shopify GraphQL 每个查询会消耗 cost 点数
        """
        if not extensions:
            return
        throttle = extensions.get("cost", {}).get("throttleStatus", {})
        currently_available = throttle.get("currentlyAvailable", 1000)
        restore_rate = throttle.get("restoreRate", 50)

        if currently_available < 200:
            wait_time = (200 - currently_available) / restore_rate
            logger.warning(
                f"⚠️  GraphQL 积分不足 ({currently_available})，等待 {wait_time:.1f}s..."
            )
            time.sleep(wait_time)


# 全局单例
rate_limiter = ShopifyRateLimiter()
