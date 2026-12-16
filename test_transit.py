import argparse
import json
import tempfile
import traceback
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import requests

import transit
import transit_shell
import transitcore as core
import translator
import ui_common as ui
from translator import (
    DEFAULT_LANG,
    SUPPORTED_LANGS,
    Translator,
    check_parity,
)

FAKE_KEY = "FAKE-KEY-FOR-TESTS"


class KeySafetyTest(unittest.TestCase):
    """transit.py 把这些名字从 transitcore 原样转出，这里仍然按旧路径测试，
    确保两个入口共用的那一份 TransitClient/load_api_key 不会泄露 key。"""

    def assert_no_leak(self, func):
        try:
            func()
        except transit.TransitError:
            self.assertNotIn(FAKE_KEY, traceback.format_exc())
        else:
            self.fail("should raise TransitError")

    def test_network_error_hides_key(self):
        client = transit.TransitClient(FAKE_KEY)
        err = requests.ConnectionError(f"failed: /v4/stops?api-key={FAKE_KEY}")
        with mock.patch.object(client._session, "get", side_effect=err):
            self.assert_no_leak(lambda: client.get("stops.json"))

    def test_http_error_hides_key(self):
        client = transit.TransitClient(FAKE_KEY)
        resp = mock.Mock(status_code=500, text=f"bad {FAKE_KEY}")
        with mock.patch.object(client._session, "get", return_value=resp):
            self.assert_no_leak(lambda: client.get("stops.json"))

    def test_malformed_config_hides_key(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(f'{{"api_key": "{FAKE_KEY}"')
            self.assert_no_leak(lambda: transit.load_api_key(path))


class CliArgParsingTest(unittest.TestCase):
    """transit.py 自己的那层：把 core 的 ValueError 转成 argparse 能用的异常。"""

    def test_time_arg(self):
        self.assertEqual(transit.time_arg("8:05"), "08:05:00")
        self.assertEqual(transit.time_arg("2026-12-15T23:00"), "2026-12-15T23:00:00")
        with self.assertRaises(argparse.ArgumentTypeError):
            transit.time_arg("25:00")

    def test_positive_int(self):
        self.assertEqual(transit.positive_int("5"), 5)
        with self.assertRaises(argparse.ArgumentTypeError):
            transit.positive_int("0")

    def test_cli_rendering_matches_before_the_refactor(self):
        """CLI 的输出文案不应该因为把逻辑搬进 transitcore 而变化。"""
        row = {"cancelled": False, "scheduled": datetime(2026, 1, 1, 8), "estimated": datetime(2026, 1, 1, 8, 10), "bus": {"key": 1}}
        self.assertEqual(transit.status_text(row).plain, "10 min late")
        self.assertEqual(transit.status_text({**row, "bus": {}}).plain, "Scheduled")
        now = datetime(2026, 12, 15, 16, 0)
        self.assertEqual(transit.wait_text(datetime(2026, 12, 15, 17, 5), now), "1 h 5 min")
        self.assertEqual(transit.wait_text(datetime(2026, 12, 15, 15, 59), now), "Passed")
        times = {"start": "2026-12-16T07:51:00", "end": "2026-12-16T08:08:00"}
        self.assertIn("08:00", transit.time_warning(times, "2026-12-16", "08:00", None))
        self.assertIsNone(transit.time_warning(times, "2026-12-16", "07:51", None))


class TransitCoreTest(unittest.TestCase):
    """两个入口共用的纯逻辑：不涉及打印、不涉及语言。"""

    def test_coords(self):
        self.assertEqual(core.parse_coords("49.895,-97.138"), (49.895, -97.138))
        self.assertEqual(core.parse_coords("49.895 -97.138"), (49.895, -97.138))
        self.assertIsNone(core.parse_coords("414 osborne"))
        self.assertIsNone(core.parse_coords("12345"))

    def test_departures_sorted_and_string_booleans(self):
        def stop(cancelled, kind, scheduled, estimated=None):
            t = {"scheduled": scheduled}
            if estimated:
                t["estimated"] = estimated
            return {"cancelled": cancelled, "times": {kind: t}, "bus": {"key": 1}}

        rows = core.collect_departures({"route-schedules": [
            {"route": {"number": "A"}, "scheduled-stops": [
                stop("false", "departure", "2026-12-15T16:00:00", "2026-12-15T16:10:00")]},
            {"route": {"number": "B"}, "scheduled-stops": [
                stop("true", "arrival", "2026-12-15T16:05:00")]},
        ]})
        self.assertEqual([r["route"]["number"] for r in rows], ["B", "A"])
        self.assertEqual([r["cancelled"] for r in rows], [True, False])

    def test_status_kind(self):
        row = {"cancelled": False, "scheduled": datetime(2026, 1, 1, 8), "estimated": datetime(2026, 1, 1, 8, 10), "bus": {"key": 1}}
        self.assertEqual(core.status_kind(row), ("late", 10))
        self.assertEqual(core.status_kind({**row, "scheduled": datetime(2026, 1, 1, 8, 10), "estimated": datetime(2026, 1, 1, 8)}), ("early", 10))
        self.assertEqual(core.status_kind({**row, "estimated": row["scheduled"]}), ("ontime",))
        self.assertEqual(core.status_kind({**row, "bus": {}}), ("scheduled",))
        self.assertEqual(core.status_kind({**row, "cancelled": True}), ("cancelled",))

    def test_wait_kind(self):
        now = datetime(2026, 12, 15, 16, 0)
        self.assertEqual(core.wait_kind(datetime(2026, 12, 15, 17, 5), now), ("hours", 1, 5))
        self.assertEqual(core.wait_kind(datetime(2026, 12, 15, 15, 59), now), ("overdue",))
        self.assertEqual(core.wait_kind(now, now), ("arriving",))
        self.assertEqual(core.wait_kind(datetime(2026, 12, 15, 16, 30), now), ("minutes", 30))

    def test_plan_time_warning(self):
        times = {"start": "2026-12-16T07:51:00", "end": "2026-12-16T08:08:00"}
        day = "2026-12-16"
        self.assertEqual(core.plan_time_warning(times, day, "08:00", None), ("early_departure", "08:00"))
        self.assertIsNone(core.plan_time_warning(times, day, "07:51", None))
        self.assertEqual(core.plan_time_warning(times, day, None, "08:00"), ("late_arrival", "08:00"))
        self.assertIsNone(core.plan_time_warning(times, day, None, "08:08"))

    def test_resolve_endpoint_without_api_call_for_stop_numbers_and_coords(self):
        # 站点号和坐标不需要查地点服务；传 None 当 client 也不会出错，证明没有发请求。
        self.assertEqual(core.resolve_endpoint(None, "10064"), ("stops/10064", None))
        endpoint, note = core.resolve_endpoint(None, "49.895,-97.138")
        self.assertEqual(endpoint, "geo/49.895,-97.138")
        self.assertIsNone(note)

    def test_plan_segments_ride_and_transfer(self):
        segments = [
            {"type": "ride", "times": {"start": "2026-01-01T08:00:00", "end": "2026-01-01T08:10:00"},
             "route": {"number": "F6"}, "variant": {"name": "A"},
             "to": {}},
            {"type": "transfer", "times": {"start": "2026-01-01T08:10:00", "end": "2026-01-01T08:11:00"},
             "from": {"stop": {"key": 1, "name": "X"}}, "to": {"stop": {"key": 1, "name": "X"}}},
        ]
        items = core.plan_segments(segments)
        self.assertEqual(items[0]["type"], "ride")
        self.assertEqual(items[0]["alight_stop"], {"key": 1, "name": "X"})
        self.assertTrue(items[1]["same_stop"])


class TranslatorTest(unittest.TestCase):
    def test_languages_stay_in_sync(self):
        """两个语言包必须有完全一样的键，不然切换语言时会漏字。"""
        check_parity()

    def test_english_is_hardcoded_first(self):
        """任何需要硬编码的默认/首选语言都应该是英语：程序第一次启动、
        还不知道用户想要什么语言时，就是靠这个顺序决定先用哪种语言问人。"""
        self.assertEqual(DEFAULT_LANG, "en_ca")
        self.assertEqual(SUPPORTED_LANGS[0], "en_ca")

    def test_every_catalog_declares_a_language_name(self):
        for lang in SUPPORTED_LANGS:
            self.assertTrue(translator.language_name(lang).strip(), lang)

    def test_picker_lists_only_enabled_languages_in_registry_order(self):
        import io
        import contextlib
        import tempfile
        import config_store
        reg = {"zh_cn": 1, "en_ca": False}  # zh 启用、英文禁用
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"i18n": reg}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch("builtins.input", return_value="1"):
                chosen = transit_shell.select_language(config_path=path)
        self.assertEqual(chosen, "zh_cn")
        self.assertIn("Please select a language:", out.getvalue())
        self.assertIn("1. " + translator.language_name("zh_cn"), out.getvalue())
        self.assertNotIn("English", out.getvalue())

    def test_registration_adds_missing_languages_as_enabled_and_keeps_values(self):
        import tempfile
        import config_store
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"api_key": FAKE_KEY, "i18n": {"zh_cn": False}}), encoding="utf-8")
            registry = config_store.register_languages(SUPPORTED_LANGS, path)
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(registry["zh_cn"], False)   # 已有的值不改
        self.assertEqual(registry["en_ca"], 1)        # 缺失的以启用登记
        self.assertEqual(data["api_key"], FAKE_KEY)   # 其他键保留

    def test_fallback_and_formatting(self):
        t = Translator("en_ca")
        self.assertEqual(t.lang, "en_ca")
        self.assertEqual(t("status_late", minutes=3), "3 min late")
        # 缺键时不报错，而是原样返回 key
        self.assertEqual(t("this_key_does_not_exist"), "this_key_does_not_exist")

    def test_unsupported_lang_falls_back_to_default(self):
        self.assertEqual(Translator("fr_fr").lang, DEFAULT_LANG)

    def test_place_text_omits_empty_parens_for_the_final_destination(self):
        """回归测试：走到行程终点（没有站点）不应该打印出空的 "（）"。"""
        t = Translator("zh_cn")
        self.assertEqual(transit_shell.place_text(t, None), "目的地")
        self.assertEqual(transit_shell.place_text(t, {"name": "X", "key": 1}), "X（1）")

    def test_every_supported_lang_loads(self):
        for lang in SUPPORTED_LANGS:
            Translator(lang)("app_title")

    def test_key_is_a_safe_template_placeholder_name(self):
        """回归测试：几个模板本身有一个叫 key 的占位符（站点/线路的 key），
        调用方自然会写 t("tpl", key=...)；曾经因为 __call__ 的第一个位置参数
        也叫 key 而报 "multiple values for argument 'key'"。"""
        t = Translator("zh_cn")
        self.assertEqual(t("variant_header", name="N", key=123), "开往 N（123）")


class UiCommonTest(unittest.TestCase):
    def test_confirm_yes_no_and_default(self):
        with mock.patch("builtins.input", return_value="y"):
            self.assertTrue(ui.confirm("q?"))
        with mock.patch("builtins.input", return_value="n"):
            self.assertFalse(ui.confirm("q?"))
        with mock.patch("builtins.input", return_value=""):
            self.assertFalse(ui.confirm("q?"))  # 默认 default=False
            self.assertTrue(ui.confirm("q?", default=True))

    def test_ask_choice_reprompts_on_invalid(self):
        with mock.patch("builtins.input", side_effect=["bogus", "a"]):
            seen = []
            result = ui.ask_choice("> ", {"a": 1}, on_invalid=lambda: seen.append(1))
            self.assertEqual(result, 1)
            self.assertEqual(seen, [1])


if __name__ == "__main__":
    unittest.main()
