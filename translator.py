#!/usr/bin/env python3
"""给交互式入口（transit_shell.py）用的、极简的 JSON 翻译表。

文案放在 i18n/<lang>.json 里，是扁平的 key -> 模板 字符串，模板用
str.format 占位符（如 "{minutes} 分钟"）。缺键不报错，而是回退到默认语言，
因为翻译表只影响界面文字，不应该让一次漏翻变成程序崩溃。

两条约定，加新语言时也要守住（``check_parity`` / ``check_language_picker_is_bilingual``
在测试里会检查，但人读源码时也应该一眼看懂）：

1. 任何需要硬编码的默认/首选语言，都用英语——``SUPPORTED_LANGS`` 的第一项、
   ``DEFAULT_LANG``都是 "en_ca"。程序第一次启动、还不知道用户想要什么语言
   的时候，就是靠这个硬编码顺序决定先用哪种语言问“请选择语言”。
2. 非英语的语言包里，``select_language_title`` 这一条必须包含英文原文
   （照抄 en_ca.json 里的那句就行）。这一条文字本身就是在"语言选定之前"
   显示的——用户此时可能根本看不懂界面默认选中的那种语言，所以这一句必须
   让看不懂的人也能对上号，知道自己要在选菜单里找"English"。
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


def lang_label(t, lang):
    """语言名称从翻译表取（each language file names both languages in its own language）。"""
    return t(f"language_name_{lang}")  # 两份翻译表的键一致（见 check_parity）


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


def check_language_picker_is_bilingual():
    """非英语语言包的 select_language_title 必须包含英文原文（见模块顶部的约定 2）。

    这一条是在用户选定语言*之前*显示的，默认又是英语——所以非英语的版本必须
    让完全看不懂英语界面的人，也能从这一行里认出"这是在问我语言"，并对应到
    菜单里的英文选项上。不这样做，第一次启动时选错语言的人可能连怎么切都
    看不懂。
    """
    english = load_catalog("en_ca")["select_language_title"]
    for lang in SUPPORTED_LANGS:
        if lang == "en_ca":
            continue
        text = load_catalog(lang)["select_language_title"]
        if english not in text:
            raise TranslationError(
                f"select_language_title in {lang}.json must contain the English text {english!r}; "
                f"it is {text!r}"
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
