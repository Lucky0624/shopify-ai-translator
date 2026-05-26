# -*- coding: utf-8 -*-
"""
Translation Memory (TM) 模块
用于存储和复用已翻译内容，提高一致性并节省 API 调用
使用内存缓存 + 延迟写入策略，避免频繁的文件 I/O
"""
import json
import os
import hashlib
import threading
import time
from typing import Optional, Dict, Any
from collections import OrderedDict

DATA_DIR = "data"
_lock = threading.Lock()

_cache: Dict[str, OrderedDict] = {}
_dirty: Dict[str, bool] = {}
_last_save: Dict[str, float] = {}
_SAVE_INTERVAL = 5.0


def _get_tm_path(store_domain: str) -> str:
    safe_name = hashlib.md5(store_domain.encode()).hexdigest()
    return os.path.join(DATA_DIR, f"tm_{safe_name}.json")


def _load_tm(store_domain: str) -> OrderedDict:
    if store_domain in _cache:
        return _cache[store_domain]
    path = _get_tm_path(store_domain)
    if not os.path.exists(path):
        data = OrderedDict()
        data["__meta__"] = {"version": 1}
        _cache[store_domain] = data
        return data
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        data = OrderedDict(raw)
        _cache[store_domain] = data
        return data
    except Exception as e:
        print(f"Error loading TM: {e}")
        data = OrderedDict()
        data["__meta__"] = {"version": 1}
        _cache[store_domain] = data
        return data


def _save_tm(store_domain: str, tm: OrderedDict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = _get_tm_path(store_domain)
    try:
        serializable = dict(tm)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(serializable, f, ensure_ascii=False, indent=2)
        _dirty[store_domain] = False
        _last_save[store_domain] = time.time()
    except Exception as e:
        print(f"Error saving TM: {e}")


def _maybe_flush(store_domain: str, tm: OrderedDict, force: bool = False) -> None:
    if force or _dirty.get(store_domain, False):
        last = _last_save.get(store_domain, 0)
        if force or (time.time() - last) >= _SAVE_INTERVAL:
            _save_tm(store_domain, tm)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


def get_translation(
    store_domain: str,
    source_text: str,
    target_locale: str,
    source_locale: Optional[str] = None
) -> Optional[str]:
    if not source_text or not source_text.strip():
        return None
    with _lock:
        tm = _load_tm(store_domain)
        text_hash = _hash_text(source_text)
        entry = tm.get(text_hash)
        if entry and isinstance(entry, dict):
            if target_locale in entry:
                if source_locale and entry.get("_source_locale") != source_locale:
                    return None
                return entry[target_locale]
    return None


def save_translation(
    store_domain: str,
    source_text: str,
    target_locale: str,
    translated_text: str,
    source_locale: Optional[str] = None
) -> None:
    if not source_text or not translated_text:
        return
    with _lock:
        tm = _load_tm(store_domain)
        text_hash = _hash_text(source_text)

        if text_hash not in tm or not isinstance(tm.get(text_hash), dict):
            tm[text_hash] = {
                "_source_text": source_text,
                "_source_locale": source_locale,
                "_created_at": _get_timestamp(),
                "_usage_count": 0
            }

        tm[text_hash][target_locale] = translated_text
        tm[text_hash]["_updated_at"] = _get_timestamp()
        tm[text_hash]["_usage_count"] = tm[text_hash].get("_usage_count", 0) + 1
        _dirty[store_domain] = True
        _maybe_flush(store_domain, tm)


def flush_all() -> None:
    with _lock:
        for store_domain, tm in _cache.items():
            _maybe_flush(store_domain, tm, force=True)


def get_stats(store_domain: str) -> Dict[str, Any]:
    with _lock:
        tm = _load_tm(store_domain)
        translations = {k: v for k, v in tm.items() if not k.startswith("__")}
        total_entries = len(translations)
        locale_counts = {}
        for entry in translations.values():
            if isinstance(entry, dict):
                for key in entry.keys():
                    if not key.startswith("_"):
                        locale_counts[key] = locale_counts.get(key, 0) + 1
        total_usages = sum(
            entry.get("_usage_count", 0)
            for entry in translations.values()
            if isinstance(entry, dict)
        )
        return {
            "total_entries": total_entries,
            "locale_counts": locale_counts,
            "total_usages": total_usages,
        }


def _get_timestamp() -> str:
    from datetime import datetime
    return datetime.utcnow().isoformat() + "Z"


def clear_translation_memory(store_domain: str) -> None:
    with _lock:
        path = _get_tm_path(store_domain)
        if os.path.exists(path):
            os.remove(path)
        _cache.pop(store_domain, None)
        _dirty.pop(store_domain, None)
        _last_save.pop(store_domain, None)
