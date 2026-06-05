"""
translator.py — AI 翻译与清洗模块
翻译引擎优先级（全免费，自动故障切换）：
  1. Google Translate（deep-translator，无需 Key）
  2. DeepL Free API（需免费 Key，50万字符/月）
  3. MyMemory API（无需 Key，1000词/天）

特性：
  - 严格保留 HTML 标签结构（通过 html_parser 模块）
  - 批量翻译优化（减少 API 调用次数）
  - 自动故障切换
  - 翻译记忆库支持（提高一致性、节省 API 调用）
"""
import logging
import re
import time
from typing import Optional

from utils.html_parser import translate_html
from config import settings
from utils.stats_tracker import add_usage
import translation_memory as tm

logger = logging.getLogger(__name__)


class TranslationUnavailableError(RuntimeError):
    """Raised when no translation provider can produce usable output."""

    def __init__(self, message: str, *, attempts: Optional[list[dict]] = None, field: Optional[str] = None):
        super().__init__(message)
        self.attempts = attempts or []
        self.field = field


def _short_error(error: Exception, limit: int = 240) -> str:
    message = str(error) or error.__class__.__name__
    message = " ".join(message.split())
    return message[:limit] + ("..." if len(message) > limit else "")

# deep-translator 支持的 Google 语言代码映射
# 部分语言代码与 Shopify 不同，需要转换
LOCALE_MAP = {
    "zh-CN": "zh-CN",
    "zh-TW": "zh-TW",
    "pt-BR": "pt",
    "pt-PT": "pt",
    "nb": "no",    # 挪威语
    "da": "da",
    "sv": "sv",
    "fi": "fi",
    "pl": "pl",
    "cs": "cs",
    "sk": "sk",
    "ro": "ro",
    "hr": "hr",
    "sl": "sl",
    "bg": "bg",
    "uk": "uk",
    "ur": "ur",
    "bn": "bn",
    "hi": "hi",
    "id": "id",
    "vi": "vi",
    "ko": "ko",
    "ar": "ar",
    "nl": "nl",
    "el": "el",
    "mt": "mt",
}


def _shopify_locale_to_google(locale: str) -> str:
    """将 Shopify locale 代码转为 Google Translate 语言代码"""
    return LOCALE_MAP.get(locale, locale)


# ─────────────────────────────────────────────
# 翻译引擎实现
# ─────────────────────────────────────────────

def _translate_via_google(texts: list[str], target_locale: str) -> list[str]:
    """
    引擎1：Google Translate（deep-translator）
    完全免费，无需 API Key
    批量模式：将多段文本合并用分隔符拼接，一次请求完成，大幅提速
    """
    from deep_translator import GoogleTranslator

    target = _shopify_locale_to_google(target_locale)
    translator = GoogleTranslator(source="auto", target=target)

    # 过滤空文本，记录位置
    non_empty = [(i, t) for i, t in enumerate(texts) if t.strip()]
    results = list(texts)  # 先复制原始列表

    if not non_empty:
        return results

    # 短文本批量合并（用不可见分隔符）
    SEPARATOR = " ||| "
    batch = []
    batch_indices = []
    batch_len = 0

    def translate_required(text: str) -> str:
        translated = translator.translate(text)
        if translated is None:
            raise TranslationUnavailableError("Google Translate returned no output")
        return translated

    def flush_batch():
        if not batch:
            return
        combined = SEPARATOR.join(batch)
        try:
            translated_combined = translate_required(combined)
            parts = translated_combined.split(SEPARATOR)
            # 对齐长度
            if len(parts) != len(batch):
                # 分隔符被翻译破坏，逐条翻译
                parts = [translate_required(t) for t in batch]
        except Exception as batch_error:
            # 批量失败时降级为逐条翻译
            try:
                parts = [translate_required(text) for text in batch]
            except Exception as item_error:
                raise TranslationUnavailableError("Google Translate failed") from item_error
            logger.debug("Batch translation failed, individual requests succeeded: %s", batch_error)
        for idx, translated in zip(batch_indices, parts):
            results[idx] = translated.strip()
        time.sleep(0.3)

    for i, text in non_empty:
        if len(text) > 4500:
            # 长文本单独处理
            flush_batch()
            batch, batch_indices, batch_len = [], [], 0
            chunks = _split_text(text, 4500)
            translated_chunks = []
            for chunk in chunks:
                translated_chunks.append(translate_required(chunk))
                time.sleep(0.2)
            results[i] = "".join(translated_chunks)
        elif batch_len + len(text) + len(SEPARATOR) > 4000:
            flush_batch()
            batch, batch_indices, batch_len = [text], [i], len(text)
        else:
            batch.append(text)
            batch_indices.append(i)
            batch_len += len(text) + len(SEPARATOR)

    flush_batch()

    # 统计 Google Translate 处理的总字符数
    total_chars = sum(len(t) for _, t in non_empty)
    add_usage("google_chars", total_chars)

    return results


def _translate_via_deepl(texts: list[str], target_locale: str) -> list[str]:
    """
    引擎2：DeepL Free API
    需要免费 Key（50万字符/月）
    """
    import requests as req

    if not settings.DEEPL_API_KEY:
        raise ValueError("DEEPL_API_KEY 未配置")

    # DeepL locale 映射
    deepl_locale = target_locale.upper()
    if target_locale == "pt-BR":
        deepl_locale = "PT-BR"
    elif target_locale in ("pt", "pt-PT"):
        deepl_locale = "PT-PT"
    elif target_locale == "zh-CN":
        deepl_locale = "ZH"
    elif target_locale == "en":
        deepl_locale = "EN-US"

    results = []
    for text in texts:
        resp = req.post(
            "https://api-free.deepl.com/v2/translate",
            data={
                "auth_key": settings.DEEPL_API_KEY,
                "text": text,
                "target_lang": deepl_locale,
            },
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        results.append(data["translations"][0]["text"])

    add_usage("deepl_chars", sum(len(text) for text in texts if text.strip()))
    return results


def _translate_via_mymemory(
    texts: list[str], target_locale: str, source_locale: str = "en"
) -> list[str]:
    """
    引擎3：MyMemory API
    完全免费，无需 Key，1000词/天
    """
    import requests as req

    results = []
    for text in texts:
        if not text.strip():
            results.append(text)
            continue
        resp = req.get(
            "https://api.mymemory.translated.net/get",
            params={
                "q": text[:500],
                "langpair": (
                    f"{_shopify_locale_to_google(source_locale or 'en')}|"
                    f"{_shopify_locale_to_google(target_locale)}"
                ),
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        translated = data.get("responseData", {}).get("translatedText", text)
        results.append(translated)

        # 简单按空格拆分估算词数
        words = len(text.split())
        add_usage("mymemory_words", words)

        time.sleep(0.2)

    return results


def _split_text(text: str, max_len: int) -> list[str]:
    """按句子边界分割长文本"""
    if len(text) <= max_len:
        return [text]
    chunks = []
    while text:
        if len(text) <= max_len:
            chunks.append(text)
            break
        split_at = text.rfind(".", 0, max_len)
        if split_at == -1:
            split_at = max_len
        chunks.append(text[:split_at + 1])
        text = text[split_at + 1:].lstrip()
    return chunks


def slugify(text: str) -> str:
    """将文本转换为安全的 URL Handle (SEO 友好)"""
    # 转换为小写
    text = text.lower()
    # 替换各种空格和连接符为单连字符
    text = re.sub(r'[\s_]+', '-', text)
    # 去除所有非字母数字和非连字符的特殊符号 (支持国际字符则可酌情放宽，但 Shopify 推荐纯 ASCII 或连字符)
    # 这里我们允许所有 unicode 字母 (^\W) 除了下划线，或者简单粗暴只留字母数字连字符
    text = re.sub(r'[^\w\-]', '', text)
    # 去除多余连字符
    text = re.sub(r'-+', '-', text)
    # 去除首尾连字符
    return text.strip('-')


# ─────────────────────────────────────────────
# 主翻译入口（自动故障切换）
# ─────────────────────────────────────────────

def translate_texts(
    texts: list[str], target_locale: str, source_locale: Optional[str] = None
) -> list[str]:
    """
    翻译纯文本列表（自动选择可用引擎）

    :param texts: 待翻译文本列表
    :param target_locale: 目标 Shopify locale，如 "es"
    :return: 翻译后文本列表（顺序与输入对应）
    """
    engines = [
        ("Google Translate", _translate_via_google),
    ]
    if settings.DEEPL_API_KEY:
        engines.insert(0, ("DeepL Free", _translate_via_deepl))  # 有 Key 时优先 DeepL
    engines.append((
        "MyMemory",
        lambda values, locale: _translate_via_mymemory(
            values, locale, source_locale or "en"
        ),
    ))

    attempts = []
    for engine_name, engine_fn in engines:
        try:
            logger.debug(f"[{target_locale}] 使用 {engine_name} 翻译 {len(texts)} 段文本")
            return engine_fn(texts, target_locale)
        except Exception as e:
            error_message = _short_error(e)
            attempts.append({"engine": engine_name, "error": error_message})
            logger.warning(f"[{target_locale}] {engine_name} 失败: {e}，尝试下一个引擎...")
            time.sleep(1)

    logger.error(f"[{target_locale}] 所有翻译引擎均失败")
    details = "; ".join(
        f"{attempt['engine']}: {attempt['error']}" for attempt in attempts
    )
    raise TranslationUnavailableError(
        f"[{target_locale}] 所有翻译引擎均失败。{details}",
        attempts=attempts,
    )


def translate_field(
    value: str,
    target_locale: str,
    is_html: bool = False,
    source_locale: Optional[str] = None,
) -> str:
    """
    翻译单个字段（自动判断是否为 HTML）

    :param value: 原始字段值
    :param target_locale: 目标语言
    :param is_html: 是否为 HTML 字段（body_html）
    :return: 翻译后的字段值
    """
    if not value or not value.strip():
        return value

    if is_html:
        # HTML 字段：保全标签后翻译
        return translate_html(
            value,
            lambda texts: translate_texts(texts, target_locale, source_locale),
        )
    else:
        # 纯文本字段：直接翻译
        results = translate_texts([value], target_locale, source_locale)
        return results[0] if results else value


def translate_product_fields(
    content_items: list[dict],
    target_locale: str,
    store_domain: Optional[str] = None,
    source_locale: Optional[str] = None,
) -> dict[str, tuple[str, str]]:
    """
    翻译一个产品的所有可翻译字段

    :param content_items: translatableContent 列表
        [{"key": "title", "value": "...", "digest": "...", "locale": "en"}, ...]
    :param target_locale: 目标语言
    :param store_domain: 店铺域名（用于翻译记忆库）
    :param source_locale: 源语言（用于翻译记忆库）
    :return: {key: (translated_value, digest)} 字典
    """
    results = {}
    HTML_FIELDS = {"body_html"}
    tm_hits = 0
    tm_misses = 0

    for item in content_items:
        key = item["key"]
        value = item["value"]
        digest = item["digest"]
        is_html = key in HTML_FIELDS

        # 获取源语言（如果可用）
        item_source_locale = item.get("locale", source_locale)

        try:
            # 首先尝试从翻译记忆库获取
            translated = None
            if store_domain and not is_html:  # 暂时只对纯文本使用 TM
                translated = tm.get_translation(
                    store_domain=store_domain,
                    source_text=value,
                    target_locale=target_locale,
                    source_locale=item_source_locale
                )
                if translated:
                    tm_hits += 1
                    logger.debug(f"  [{target_locale}] {key}: 从翻译记忆库命中")

            # 如果 TM 没有命中，则实际翻译
            if not translated:
                tm_misses += 1
                translated = translate_field(
                    value,
                    target_locale,
                    is_html=is_html,
                    source_locale=item_source_locale,
                )

                # 如果有店铺域名，保存到翻译记忆库
                if store_domain and not is_html and translated:
                    tm.save_translation(
                        store_domain=store_domain,
                        source_text=value,
                        target_locale=target_locale,
                        translated_text=translated,
                        source_locale=item_source_locale
                    )

            # 如果是 handle (URL 句柄)，强制清洗为 SEO URL
            if key == "handle" and translated:
                translated = slugify(translated)

            results[key] = (translated, digest)
            logger.debug(f"  [{target_locale}] {key}: 翻译完成")
        except TranslationUnavailableError as e:
            logger.error(f"  [{target_locale}] {key}: 翻译失败 - {e}")
            raise TranslationUnavailableError(
                f"[{target_locale}] 字段 {key} 翻译失败: {e}",
                attempts=e.attempts,
                field=key,
            ) from e
        except Exception as e:
            logger.error(f"  [{target_locale}] {key}: 翻译失败 - {e}")
            raise TranslationUnavailableError(
                f"[{target_locale}] 字段 {key} 翻译失败: {_short_error(e)}",
                field=key,
            ) from e

    if tm_hits + tm_misses > 0:
        logger.debug(f"  [{target_locale}] 翻译记忆库: {tm_hits} 命中, {tm_misses} 未命中")

    return results
