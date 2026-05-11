"""
utils/retry.py — 指数退避重试装饰器
基于 tenacity 封装，统一处理网络错误、API 限流
"""
import logging
from functools import wraps
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)
import requests

logger = logging.getLogger(__name__)


def shopify_retry(max_attempts: int = 3):
    """
    用于 Shopify API 调用的重试装饰器
    - 遇到网络错误或 429 限流时自动重试
    - 指数退避：1s → 2s → 4s
    """
    return retry(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=1, min=1, max=16),
        retry=retry_if_exception_type((requests.exceptions.RequestException, ConnectionError)),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )


def ai_retry(max_attempts: int = 3):
    """
    用于 AI API 调用的重试装饰器
    - 遇到限流（429）、网络错误时自动重试
    - 退避更慢，避免 Gemini 免费 API 限流
    """
    return retry(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=2, min=2, max=30),
        retry=retry_if_exception_type((requests.exceptions.RequestException, ConnectionError, Exception)),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
