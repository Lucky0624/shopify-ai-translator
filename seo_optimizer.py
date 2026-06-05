"""
seo_optimizer.py — SEO 与营销重写模块
使用 OpenAI / Gemini / Groq 对翻译后内容进行 SEO 优化重写：
  - 强制将长尾词替换为目标市场高搜索量行业大词
  - Meta Title ≤ 60 字符，Meta Description ≤ 160 字符
  - 保留 HTML 结构（body_html 字段）
  - 优先使用本机 SEO 词库中的核心词、品牌词和修饰词
  - 避免使用词库中的禁用词

备用引擎：Groq（Llama 3.3 70B，免费，14400次/天）
"""
import logging
import time
from typing import Optional

from config import settings
from seo_glossary import extract_used_terms, get_prompt_terms, glossary_summary
from utils.stats_tracker import add_usage
from utils.ai_rate_limiter import gemini_limiter, groq_limiter, openai_limiter

logger = logging.getLogger(__name__)

# SEO 重写字段范围（title 和 meta 字段）
# body_html 默认不做 SEO 重写（保留翻译结果），可按需开启
SEO_REWRITE_FIELDS = {"title", "meta_title", "meta_description"}


# ─────────────────────────────────────────────
# Prompt 模板
# ─────────────────────────────────────────────

def _build_seo_prompt(
    field_key: str,
    translated_text: str,
    target_locale: str,
    language_name: str,
    glossary_text: str = "",
) -> str:
    """构建 SEO 重写 Prompt"""

    constraints = {
        "title": "标题优化：≤ 70 字符，包含1-2个行业高搜索量大词，去除冗余长尾描述词",
        "meta_title": "SEO 标题标签：严格 ≤ 60 字符，必须包含最重要的行业大词",
        "meta_description": "SEO 描述标签：严格 ≤ 160 字符，自然嵌入 2-3 个行业大词，有吸引力",
        "body_html": "产品描述：保留原有 HTML 标签结构，在关键段落自然植入行业大词，提升 SEO 密度",
    }

    constraint = constraints.get(field_key, "优化文本使其更适合 SEO")

    glossary_rules = ""
    if glossary_text:
        glossary_rules = f"""

本次可用 SEO 词库：
{glossary_text}

词库使用规则：
- 核心词、品牌词、修饰词：在自然、不堆砌的前提下优先使用。
- 禁用词：不要出现在最终文案中。
- 如果词库词与语法冲突，可以做轻微单复数或大小写变化，但不要改变含义。"""

    return f"""你是一名专业的多语言电商 SEO 文案专家。

任务：对以下{language_name}产品文案进行 SEO 重写。

核心要求：
1. 必须用目标市场（{language_name}）中搜索量最高的行业"大词"（High-volume keywords）替换原有的长尾描述词
2. 用自然流畅的{language_name}重写，不要机器翻译腔
3. {constraint}
4. 只返回重写后的文本，不要任何解释或标注
{glossary_rules}

原文（已翻译为{language_name}）：
{translated_text}

重写后的{language_name}文案（直接输出，不要引号或多余格式）："""


LOCALE_TO_LANGUAGE = {
    "ar": "阿拉伯语", "bg": "保加利亚语", "de": "德语", "ru": "俄语",
    "fr": "法语", "ko": "韩语", "nl": "荷兰语", "mt": "马耳他语",
    "bn": "孟加拉语", "pt-BR": "巴西葡萄牙语", "pt": "葡萄牙语",
    "ur": "乌尔都语", "uk": "乌克兰语", "es": "西班牙语", "el": "希腊语",
    "it": "意大利语", "hi": "印地语", "id": "印度尼西亚语", "vi": "越南语",
    "en": "英语", "zh-CN": "简体中文", "zh-TW": "繁体中文",
    "ja": "日语", "th": "泰语", "pl": "波兰语",
}


# ─────────────────────────────────────────────
# AI 引擎实现
# ─────────────────────────────────────────────

def _rewrite_via_openai(prompt: str) -> str:
    """
    引擎1：OpenAI Responses API
    默认模型由 OPENAI_MODEL 控制。
    """
    from openai import OpenAI

    if not settings.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY 未配置")

    openai_limiter.wait()
    client = OpenAI(api_key=settings.OPENAI_API_KEY)
    response = client.responses.create(
        model=settings.OPENAI_MODEL or "gpt-5.2",
        input=[
            {
                "role": "developer",
                "content": (
                    "你是电商 SEO 文案改写引擎。必须只输出改写后的文本，"
                    "不要解释、不要 Markdown、不要 JSON。"
                ),
            },
            {"role": "user", "content": prompt},
        ],
    )
    add_usage("openai_requests", 1)
    return (response.output_text or "").strip()


def _rewrite_via_gemini(prompt: str) -> str:
    """
    引擎1：Google Gemini 3.5 Flash（Google Gen AI SDK）
    15 RPM，1M TPM/天
    """
    from google import genai
    from google.genai import types

    if not settings.GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY 未配置")

    gemini_limiter.wait()

    def generate() -> str:
        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-3.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=512,
                thinking_config=types.ThinkingConfig(thinking_level="low"),
            ),
        )
        add_usage("gemini_requests", 1)
        return response.text.strip()

    try:
        return generate()
    except Exception as e:
        err_str = str(e).lower()
        if "429" in err_str or "resource_exhausted" in err_str or "rate limit" in err_str:
            gemini_limiter.handle_429()
            return generate()
        raise


def _rewrite_via_groq(prompt: str) -> str:
    """
    引擎2：Groq（Llama 3.3 70B，免费备用）
    14,400 次请求/天
    """
    from groq import Groq

    if not settings.GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY 未配置")

    groq_limiter.wait()

    try:
        client = Groq(api_key=settings.GROQ_API_KEY)
        completion = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=512,
        )
        add_usage("groq_requests", 1)
        return completion.choices[0].message.content.strip()
    except Exception as e:
        err_str = str(e).lower()
        if "429" in err_str or "rate_limit" in err_str:
            groq_limiter.handle_429()
            client = Groq(api_key=settings.GROQ_API_KEY)
            completion = client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=512,
            )
            add_usage("groq_requests", 1)
            return completion.choices[0].message.content.strip()
        raise


def _configured_engines() -> dict[str, tuple[str, callable]]:
    engines = {}

    if settings.OPENAI_API_KEY:
        engines["openai"] = ("OpenAI Responses", _rewrite_via_openai)
    if settings.GEMINI_API_KEY:
        engines["gemini"] = ("Gemini 3.5 Flash", _rewrite_via_gemini)
    if settings.GROQ_API_KEY:
        engines["groq"] = ("Groq Llama 3.3", _rewrite_via_groq)
    return engines


def _rewrite_with_fallback(prompt: str) -> tuple[Optional[str], Optional[str]]:
    """自动故障切换或按 SEO_AI_PROVIDER 指定单一引擎。"""
    configured = _configured_engines()
    provider = (settings.SEO_AI_PROVIDER or "auto").lower()

    if provider != "auto":
        engine = configured.get(provider)
        engines = [engine] if engine else []
    else:
        engines = [
            configured[name]
            for name in ("openai", "gemini", "groq")
            if name in configured
        ]

    if not engines:
        logger.warning("⚠️  未配置可用 SEO 重写 AI Key（OpenAI / Gemini / Groq），跳过 SEO 重写")
        return None, None

    for engine_name, engine_fn in engines:
        try:
            result = engine_fn(prompt)
            logger.debug(f"  SEO 重写引擎: {engine_name}")
            return result, engine_name
        except Exception as e:
            logger.warning(f"  {engine_name} 失败: {e}，尝试备用引擎...")
            time.sleep(2)

    return None, None


# ─────────────────────────────────────────────
# 主 SEO 重写入口
# ─────────────────────────────────────────────

def seo_rewrite_field(
    field_key: str,
    translated_text: str,
    target_locale: str,
    grouped_terms: Optional[dict] = None,
    return_metadata: bool = False,
):
    """
    对单个字段进行 SEO 重写

    :param field_key: 字段名（title/meta_title/meta_description/body_html）
    :param translated_text: 已翻译的文本
    :param target_locale: 目标语言 locale
    :return: SEO 优化后的文本（失败时返回原翻译文本）
    """
    if not translated_text or not translated_text.strip():
        if return_metadata:
            return translated_text, {
                "field": field_key,
                "engine": None,
                "used_terms": [],
                "available_terms": grouped_terms or {},
            }
        return translated_text

    language_name = LOCALE_TO_LANGUAGE.get(target_locale, target_locale)
    grouped_terms = grouped_terms or {}
    prompt = _build_seo_prompt(
        field_key,
        translated_text,
        target_locale,
        language_name,
        glossary_summary(grouped_terms),
    )
    metadata = {
        "field": field_key,
        "engine": None,
        "used_terms": [],
        "available_terms": grouped_terms,
    }

    try:
        result, engine_name = _rewrite_with_fallback(prompt)
        if result:
            metadata["engine"] = engine_name
            # 简单后处理：去掉首尾引号
            result = result.strip('"\'""''')

            # Meta 字段长度截断保障
            if field_key == "meta_title" and len(result) > 60:
                result = result[:57] + "..."
                logger.debug(f"  meta_title 超长，已截断至60字符")
            elif field_key == "meta_description" and len(result) > 160:
                result = result[:157] + "..."
                logger.debug(f"  meta_description 超长，已截断至160字符")

            metadata["used_terms"] = extract_used_terms(result, grouped_terms)
            if return_metadata:
                return result, metadata
            return result
    except Exception as e:
        logger.error(f"  SEO 重写失败 [{field_key}/{target_locale}]: {e}")

    if return_metadata:
        return translated_text, metadata
    return translated_text  # 失败时返回翻译原文


def seo_rewrite_product(
    translations: dict[str, tuple[str, str]],
    target_locale: str,
    enable_body_seo: bool = False,
    resource_type: Optional[str] = None,
    return_metadata: bool = False,
):
    """
    对产品所有字段进行 SEO 重写

    :param translations: {key: (translated_value, digest)} 翻译结果
    :param target_locale: 目标语言
    :param enable_body_seo: 是否对 body_html 也做 SEO 重写（默认关闭）
    :return: SEO 重写后的 {key: (rewritten_value, digest)}
    """
    rewritten = {}
    grouped_terms = get_prompt_terms(target_locale, resource_type)
    metadata = {
        "locale": target_locale,
        "resource_type": resource_type,
        "fields": [],
        "used_terms": [],
        "available_terms": grouped_terms,
    }
    seen_terms = set()

    for key, (value, digest) in translations.items():
        should_rewrite = (
            key in SEO_REWRITE_FIELDS or
            (key == "body_html" and enable_body_seo)
        )

        if should_rewrite:
            logger.debug(f"  SEO 重写: {key} [{target_locale}]")
            rewritten_value, field_meta = seo_rewrite_field(
                key,
                value,
                target_locale,
                grouped_terms=grouped_terms,
                return_metadata=True,
            )
            rewritten[key] = (rewritten_value, digest)
            metadata["fields"].append(field_meta)
            for term in field_meta.get("used_terms") or []:
                identity = (term.get("term_type"), term.get("term"))
                if identity in seen_terms:
                    continue
                seen_terms.add(identity)
                metadata["used_terms"].append(term)
            # 不再需要硬编码延迟，因为我们使用了智能速率限制器
        else:
            rewritten[key] = (value, digest)

    if return_metadata:
        return rewritten, metadata
    return rewritten
