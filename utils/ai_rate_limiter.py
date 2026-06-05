# -*- coding: utf-8 -*-
"""
utils/ai_rate_limiter.py — AI API 速率限制器
智能管理 Gemini、Groq 等 AI 引擎的请求频率
使用滑动窗口算法，锁外 sleep 避免阻塞其他线程
"""
import time
import threading
import logging
from collections import deque
from typing import Optional

logger = logging.getLogger(__name__)


class AIRateLimiter:
    def __init__(
        self,
        requests_per_minute: int = 15,
        requests_per_day: Optional[int] = None,
        name: str = "default"
    ):
        self.name = name
        self.rpm = requests_per_minute
        self.requests_per_day = requests_per_day
        self._request_times = deque(maxlen=requests_per_minute * 2)
        self._day_request_count = 0
        self._day_reset_time = time.time() + 86400
        self._lock = threading.Lock()

    def _clean_old_requests(self):
        now = time.time()
        cutoff = now - 60
        while self._request_times and self._request_times[0] < cutoff:
            self._request_times.popleft()

    def _check_day_reset(self):
        now = time.time()
        if now > self._day_reset_time:
            self._day_request_count = 0
            self._day_reset_time = now + 86400

    def wait(self) -> float:
        wait_time = 0
        with self._lock:
            self._clean_old_requests()
            self._check_day_reset()

            if self.requests_per_day and self._day_request_count >= self.requests_per_day:
                wait_time = max(0, self._day_reset_time - time.time())
                logger.warning(f"⚠️  {self.name} 达到每日限制，等待 {wait_time:.1f}s...")

            elif len(self._request_times) >= self.rpm:
                oldest_request = self._request_times[0]
                wait_time = max(0, 60 - (time.time() - oldest_request))
                if wait_time > 0:
                    logger.debug(f"⏳  {self.name} 速率限制，等待 {wait_time:.2f}s...")

            self._request_times.append(time.time() + wait_time)
            self._day_request_count += 1

        if wait_time > 0:
            time.sleep(wait_time)

        return wait_time

    def handle_429(self, retry_after: Optional[int] = None):
        wait_time = retry_after if retry_after else int(60 / self.rpm * 2)
        logger.warning(f"⚠️  {self.name} 429 限制，等待 {wait_time:.1f}s...")
        time.sleep(wait_time)


gemini_limiter = AIRateLimiter(requests_per_minute=15, name="Gemini")
groq_limiter = AIRateLimiter(requests_per_minute=100, requests_per_day=14400, name="Groq")
deepl_limiter = AIRateLimiter(requests_per_minute=60, name="DeepL")
openai_limiter = AIRateLimiter(requests_per_minute=30, name="OpenAI")
