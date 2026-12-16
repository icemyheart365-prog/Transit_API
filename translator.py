#!/usr/bin/env python3
"""给交互式入口（transit_shell.py）用的、极简的 JSON 翻译表。

文案放在 i18n/<lang>.json 里，是扁平的 key -> 模板 字符串，模板用
str.format 占位符（如 "{minutes} 分钟"）。缺键不报错，而是回退到默认语言，
因为翻译表只影响界面文字，不应该让一次漏翻变成程序崩溃。

约定：
- 语言选择页是硬编码英文（它在语言选定之前显示，用户可能看不懂其他语言）。
- 每个语言包头部的 ``i18n`` 键是该语言的显示名（格式 ``目标语言 (英语)``），选择列表的 ``{name}`` 取它的值。
- 启用哪些语言由 ``config.json`` 的 ``"i18n": {"en_ca": 1, "zh_cn": False}`` 决定：
  ``1`` 启用，``False`` 禁用。选择页只列出启用的语言，按登记的先后顺序排列。
- 没有任何语言启用时，退回默认语言。
- 硬编码的默认/首选语言都用英语：``DEFAULT_LANG`` 是 "en_ca"。
"""

import json
from pathlib import Path

I18N_DIR = Path(__file__).resolve().parent / "i18n"
# 英语排第一：见上面的约定 1。
SUPPORTED_LANGS = ("en_ca", "zh_cn")
DEFAULT_LANG = "en_ca"

_cache = {}


class TranslationError(Exception):
    pass


def available_langs():
    return SUPPORTED_LANGS


def language_name(lang):
    """语言包头部的 "i18n" 键：选择列表里 {name} 的显示名，例如 "简体中文 (Chinese Simplified)"。"""
    return load_catalog(lang)["i18n"]


def _is_enabled(flag):
    return flag is True or (type(flag) is int and flag == 1)


def enabled_languages(registry):
    """按登记表的先后顺序返回启用的语言；没有启用的就退回默认语言。"""
    langs = [lang for lang, flag in registry.items() if lang in SUPPORTED_LANGS and _is_enabled(flag)]
    return langs or [DEFAULT_LANG]


def load_catalog(lang):
    if lang in _cache:
        return _cache[lang]
    if lang not in SUPPORTED_LANGS:
        raise TranslationError(f"Unsupported language: {lang!r}")
    path = I18N_DIR / f"{lang}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise TranslationError(f"Missing translation file: {path.name}") from exc
    except (OSError, ValueError) as exc:
        raise TranslationError(f"Could not read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise TranslationError(f"{path.name} must be a JSON object")
    _cache[lang] = data
    return data


def check_parity():
    """两个语言包的键集合必须完全一致，否则切换语言时会悄悄漏字。"""
    catalogs = {lang: load_catalog(lang) for lang in SUPPORTED_LANGS}
    reference = set(catalogs[DEFAULT_LANG])
    for lang, catalog in catalogs.items():
        if lang == DEFAULT_LANG:
            continue
        missing = sorted(reference - set(catalog))
        extra = sorted(set(catalog) - reference)
        if missing or extra:
            raise TranslationError(
                f"{lang}.json and {DEFAULT_LANG}.json do not match: "
                f"missing={missing or 'none'} extra={extra or 'none'}"
            )


class Translator:
    """绑定到一种语言的可调用翻译器：``t("key", name=...)``。"""

    def __init__(self, lang=DEFAULT_LANG):
        self.lang = lang if lang in SUPPORTED_LANGS else DEFAULT_LANG
        self._catalog = load_catalog(self.lang)
        self._fallback = load_catalog(DEFAULT_LANG) if self.lang != DEFAULT_LANG else self._catalog

    def __call__(self, translation_key, **kwargs):
        # 参数不能叫 "key"：好几个模板本身就有一个叫 key 的占位符（站点号、
        # 线路 key……），调用方会很自然地写 t("variant_header", key=...)，
        # 这会和位置参数 "key" 冲突（TypeError: multiple values for 'key'）。
        template = self._catalog.get(translation_key)
        if template is None:
            template = self._fallback.get(translation_key, translation_key)
        if not isinstance(template, str):
            return translation_key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return template
