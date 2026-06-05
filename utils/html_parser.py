"""
utils/html_parser.py — HTML 标签安全提取与还原工具
核心策略：将 HTML 中的文本节点替换为占位符，翻译后恢复
确保所有 HTML 标签、属性、DOM 结构完整保留
"""
import re
from html import escape
from bs4 import BeautifulSoup

# 占位符格式：不含任何翻译引擎会误处理的特殊字符
PLACEHOLDER_PATTERN = "§{idx}§"
SKIP_CONTENT_TAGS = {"script", "style", "noscript"}


def extract_texts(html: str) -> tuple[list[str], str]:
    """
    从 HTML 中提取所有文本节点，替换为占位符
    
    :param html: 原始 HTML 字符串
    :return: (texts_list, templated_html)
        - texts_list: 按顺序提取的纯文本列表（需要翻译）
        - templated_html: 将文本替换为占位符后的 HTML 模板
    """
    if not html or not html.strip():
        return [], html

    # 判断是否包含 HTML 标签
    if not re.search(r"<[^>]+>", html):
        # 纯文本，直接返回
        return [html], PLACEHOLDER_PATTERN.format(idx=0)

    soup = BeautifulSoup(html, "lxml")
    texts = []
    idx = 0

    def replace_text_node(node):
        nonlocal idx
        # 只处理直接文本节点（NavigableString）
        from bs4 import NavigableString, Tag
        for child in list(node.children):
            if isinstance(child, NavigableString):
                text = str(child)
                stripped = text.strip()
                if stripped:  # 忽略纯空白节点
                    texts.append(stripped)
                    placeholder = PLACEHOLDER_PATTERN.format(idx=idx)
                    # 保留原始空白前缀/后缀
                    prefix = text[: len(text) - len(text.lstrip())]
                    suffix = text[len(text.rstrip()) :]
                    child.replace_with(f"{prefix}{placeholder}{suffix}")
                    idx += 1
            elif isinstance(child, Tag):
                if child.name not in SKIP_CONTENT_TAGS:
                    replace_text_node(child)

    # 从 body 开始处理（lxml 会自动添加 html/body 标签）
    body = soup.find("body")
    if body:
        replace_text_node(body)
        # 提取 body 内容，去掉 lxml 添加的外层标签
        result = body.decode_contents()
    else:
        replace_text_node(soup)
        result = str(soup)

    return texts, result


def restore_html(template: str, translated_texts: list[str]) -> str:
    """
    将翻译后的文本还原回 HTML 模板
    
    :param template: 含占位符的 HTML 模板
    :param translated_texts: 翻译后的文本列表（与 extract_texts 返回的顺序一致）
    :return: 完整的翻译后 HTML
    """
    result = template
    for idx, text in enumerate(translated_texts):
        placeholder = PLACEHOLDER_PATTERN.format(idx=idx)
        result = result.replace(placeholder, escape(text, quote=False), 1)
    return result


def translate_html(html: str, translate_fn) -> str:
    """
    便捷函数：完整处理 HTML 翻译流程
    
    :param html: 原始 HTML
    :param translate_fn: 接受 str 列表，返回翻译后 str 列表的函数
    :return: 翻译后 HTML（保留所有标签）
    """
    if not html or not html.strip():
        return html

    texts, template = extract_texts(html)
    if not texts:
        return html

    translated = translate_fn(texts)
    if len(translated) != len(texts):
        raise ValueError("HTML 翻译结果数量与源文本节点数量不一致")
    return restore_html(template, translated)
