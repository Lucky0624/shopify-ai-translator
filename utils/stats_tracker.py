import json
import os
import threading
import logging

logger = logging.getLogger(__name__)

STATS_FILE = "logs/usage_stats.json"
_lock = threading.Lock()

def _load_stats() -> dict:
    if not os.path.exists(STATS_FILE):
        return {
            "google_chars": 0,
            "mymemory_words": 0,
            "gemini_requests": 0,
            "groq_requests": 0
        }
    try:
        with open(STATS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"无法读取统计文件: {e}")
        return {}

def _save_stats(stats: dict):
    try:
        os.makedirs(os.path.dirname(STATS_FILE), exist_ok=True)
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(stats, f, indent=2)
    except Exception as e:
        logger.error(f"无法保存统计文件: {e}")

def add_usage(engine: str, amount: int):
    """
    累加各个引擎的消耗
    engine: 'google_chars', 'mymemory_words', 'gemini_requests', 'groq_requests'
    """
    with _lock:
        stats = _load_stats()
        stats[engine] = stats.get(engine, 0) + amount
        _save_stats(stats)

def get_all_usage() -> dict:
    with _lock:
        return _load_stats()
