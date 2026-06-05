"""
seo_glossary.py — Local SEO glossary storage and matching.

The glossary is intentionally local JSON so the packaged desktop app stays
offline-first and easy to back up with the existing data directory.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Iterable

GLOSSARY_PATH = os.getenv("SEO_GLOSSARY_PATH", "data/seo_glossary.json")
TERM_TYPES = {"core", "brand", "modifier", "forbidden"}
TERM_TYPE_LABELS = {
    "core": "核心词",
    "brand": "品牌词",
    "modifier": "修饰词",
    "forbidden": "禁用词",
}
RESOURCE_ALL = "ALL"
LOCALE_ALL = "ALL"
MAX_PROMPT_TERMS = 30

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _normalize_value(value, default: str = "") -> str:
    return str(value or default).strip()


def _normalize_locale(value) -> str:
    locale = _normalize_value(value, LOCALE_ALL)
    return locale if locale else LOCALE_ALL


def _normalize_resource_type(value) -> str:
    resource_type = _normalize_value(value, RESOURCE_ALL).upper()
    return resource_type if resource_type else RESOURCE_ALL


def _normalize_term_type(value) -> str:
    term_type = _normalize_value(value, "core").lower()
    return term_type if term_type in TERM_TYPES else "core"


def _ensure_file() -> None:
    os.makedirs(os.path.dirname(GLOSSARY_PATH), exist_ok=True)
    if not os.path.exists(GLOSSARY_PATH):
        with open(GLOSSARY_PATH, "w", encoding="utf-8") as f:
            json.dump({"terms": []}, f, ensure_ascii=False, indent=2)


def _load_unlocked() -> list[dict]:
    _ensure_file()
    try:
        with open(GLOSSARY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    terms = data.get("terms", []) if isinstance(data, dict) else []
    return [normalize_term(term) for term in terms if isinstance(term, dict)]


def _save_unlocked(terms: list[dict]) -> None:
    _ensure_file()
    with open(GLOSSARY_PATH, "w", encoding="utf-8") as f:
        json.dump({"terms": terms}, f, ensure_ascii=False, indent=2)


def normalize_term(term: dict) -> dict:
    created_at = term.get("created_at") or _now()
    return {
        "id": _normalize_value(term.get("id")) or str(uuid.uuid4())[:8],
        "term": _normalize_value(term.get("term")),
        "locale": _normalize_locale(term.get("locale")),
        "resource_type": _normalize_resource_type(term.get("resource_type")),
        "term_type": _normalize_term_type(term.get("term_type")),
        "priority": int(term.get("priority") or 50),
        "notes": _normalize_value(term.get("notes")),
        "enabled": bool(term.get("enabled", True)),
        "created_at": created_at,
        "updated_at": term.get("updated_at") or created_at,
    }


def list_terms(
    *,
    locale: str | None = None,
    resource_type: str | None = None,
    enabled_only: bool = False,
) -> list[dict]:
    with _lock:
        terms = _load_unlocked()
    if enabled_only:
        terms = [term for term in terms if term.get("enabled")]
    if locale:
        selected_locale = _normalize_locale(locale)
        terms = [
            term for term in terms
            if term["locale"] in {LOCALE_ALL, selected_locale}
        ]
    if resource_type:
        selected_resource_type = _normalize_resource_type(resource_type)
        terms = [
            term for term in terms
            if term["resource_type"] in {RESOURCE_ALL, selected_resource_type}
        ]
    return sorted(
        terms,
        key=lambda term: (
            term.get("locale") != LOCALE_ALL,
            term.get("resource_type") != RESOURCE_ALL,
            -int(term.get("priority", 0)),
            term.get("term", "").lower(),
        ),
    )


def save_term(payload: dict) -> dict:
    term = normalize_term(payload)
    if not term["term"]:
        raise ValueError("SEO 词不能为空")
    with _lock:
        terms = _load_unlocked()
        existing_index = next(
            (idx for idx, item in enumerate(terms) if item["id"] == term["id"]),
            None,
        )
        if existing_index is not None:
            term["created_at"] = terms[existing_index].get("created_at") or term["created_at"]
            term["updated_at"] = _now()
            terms[existing_index] = term
        else:
            now = _now()
            term["created_at"] = now
            term["updated_at"] = now
            terms.append(term)
        _save_unlocked(terms)
    return term


def delete_term(term_id: str) -> bool:
    with _lock:
        terms = _load_unlocked()
        kept = [term for term in terms if term["id"] != term_id]
        if len(kept) == len(terms):
            return False
        _save_unlocked(kept)
    return True


def get_prompt_terms(locale: str, resource_type: str | None = None) -> dict[str, list[str]]:
    grouped = {term_type: [] for term_type in TERM_TYPES}
    for term in list_terms(locale=locale, resource_type=resource_type, enabled_only=True):
        if len(grouped[term["term_type"]]) >= MAX_PROMPT_TERMS:
            continue
        grouped[term["term_type"]].append(term["term"])
    return grouped


def flatten_terms(grouped_terms: dict[str, Iterable[str]]) -> list[str]:
    values = []
    for terms in grouped_terms.values():
        for term in terms:
            if term not in values:
                values.append(term)
    return values


def extract_used_terms(text: str, grouped_terms: dict[str, Iterable[str]]) -> list[dict]:
    lowered = (text or "").lower()
    used = []
    seen = set()
    for term_type, terms in grouped_terms.items():
        for term in terms:
            key = (term_type, term.lower())
            if key in seen:
                continue
            if term and term.lower() in lowered:
                used.append({
                    "term": term,
                    "term_type": term_type,
                    "term_type_label": TERM_TYPE_LABELS.get(term_type, term_type),
                })
                seen.add(key)
    return used


def glossary_summary(grouped_terms: dict[str, Iterable[str]]) -> str:
    parts = []
    for term_type in ("core", "brand", "modifier", "forbidden"):
        terms = list(grouped_terms.get(term_type) or [])
        if terms:
            parts.append(f"{TERM_TYPE_LABELS.get(term_type, term_type)}: {', '.join(terms)}")
    return "\n".join(parts)
