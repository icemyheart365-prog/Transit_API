import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

import config_store
import oobe
import policies
import terminal
from translator import Translator

FAKE_KEY = "FAKE-KEY-FOR-TESTS"


def temp_config(data=None, raw=None):
    """在临时目录里写一个 config.json，返回 (目录, 路径)。"""
    d = tempfile.TemporaryDirectory()
    path = Path(d.name) / "config.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    elif data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    return d, path


class InvalidKeyReplyTest(unittest.TestCase):
    def test_cli_client_reports_invalid_key_not_generic_500(self):
        import transitcore
        client = transitcore.TransitClient(FAKE_KEY)
        reply = mock.Mock(status_code=500, text="Invalid API Key")
        with mock.patch.object(client._session, "get", return_value=reply):
            with self.assertRaises(transitcore.TransitError) as ctx:
                client.get("statuses.json")
            self.assertIn("api_key", str(ctx.exception))
            self.assertNotIn(FAKE_KEY, str(ctx.exception))


class TerminalDispatchTest(unittest.TestCase):
    def tearDown(self):
        # 把模块状态恢复到未初始化，避免影响其他测试
        terminal._clear = None
        terminal._read_key = None

    def test_calling_before_init_fails_loudly(self):
        with self.assertRaises(RuntimeError):
            terminal.clear_screen()

    def test_os_is_checked_once_at_init(self):
        with mock.patch("os.system") as system:
            terminal.init_terminal("nt")
            terminal.clear_screen()
            self.assertEqual(system.call_args.args[0], "cls")
            terminal.init_terminal("posix")
            terminal.clear_screen()
            self.assertEqual(system.call_args.args[0], "clear")

    def test_ctrl_c_in_raw_mode_becomes_keyboard_interrupt(self):
        self.assertEqual(terminal._check_interrupt("a"), "a")
        with self.assertRaises(KeyboardInterrupt):
            terminal._check_interrupt("\x03")


class ConfigStoreTest(unittest.TestCase):
    def test_oobe_status_accepts_only_non_negative_ints(self):
        self.assertEqual(config_store.oobe_status({"OOBE_status": 0}), 0)
        self.assertEqual(config_store.oobe_status({"OOBE_status": 3}), 3)
        for bad in ("0", True, False, -1, 1.0, None):
            self.assertIsNone(config_store.oobe_status({"OOBE_status": bad}), bad)
        self.assertIsNone(config_store.oobe_status({}))

    def test_gate_passes_only_when_done_or_forced(self):
        d, path = temp_config({"OOBE_status": 0})
        with d:
            config_store.check_oobe_gate(path=path)  # 0 放行
        d, path = temp_config({"OOBE_status": 2})
        with d:
            with self.assertRaises(config_store.OobeGateError) as ctx:
                config_store.check_oobe_gate(path=path)
            self.assertEqual(ctx.exception.status, 2)
            config_store.check_oobe_gate(force=True, path=path)  # -F 放行
        d, path = temp_config({"api_key": FAKE_KEY})  # 没有 OOBE_status 键
        with d:
            with self.assertRaises(config_store.OobeGateError) as ctx:
                config_store.check_oobe_gate(path=path)
            self.assertIsNone(ctx.exception.status)

    def test_gate_blocks_when_config_missing(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(config_store.OobeGateError):
                config_store.check_oobe_gate(path=Path(d) / "config.json")

    def test_write_keeps_other_keys_and_stores_int(self):
        d, path = temp_config({"api_key": FAKE_KEY, "base_url": "x"})
        with d:
            config_store.write_config({config_store.STATUS_KEY: 0}, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["api_key"], FAKE_KEY)
            self.assertEqual(data["base_url"], "x")
            self.assertIs(type(data["OOBE_status"]), int)
            self.assertEqual(data["OOBE_status"], 0)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_written_config_is_private(self):
        d, path = temp_config({"api_key": FAKE_KEY})
        with d:
            config_store.write_config({config_store.STATUS_KEY: 1}, path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_config_is_not_overwritten(self):
        d, path = temp_config(raw='{"api_key": "' + FAKE_KEY)  # 故意写坏
        with d:
            with self.assertRaises(config_store.ConfigError) as ctx:
                config_store.write_config({config_store.STATUS_KEY: 1}, path)
            self.assertNotIn(FAKE_KEY, str(ctx.exception))
            self.assertIn(FAKE_KEY, path.read_text(encoding="utf-8"))

    def test_read_api_key_ignores_blank(self):
        d, path = temp_config({"api_key": "   "})
        with d:
            self.assertIsNone(config_store.read_api_key(path))
        d, path = temp_config({"api_key": f"  {FAKE_KEY}\n"})
        with d:
            self.assertEqual(config_store.read_api_key(path), FAKE_KEY)


class ApiKeyCheckTest(unittest.TestCase):
    def fake_response(self, status, text=""):
        return mock.Mock(status_code=status, text=text)

    def test_accepted(self):
        with mock.patch.object(requests, "get", return_value=self.fake_response(200, "{}")):
            self.assertTrue(oobe.check_api_key(FAKE_KEY))

    def test_real_invalid_key_reply_is_rejection_not_error(self):
        # 实测的无效 key 回复：HTTP 500 + "Invalid API Key"，必须当作“被拒绝”而不是未知错误
        reply = self.fake_response(500, "Invalid API Key")
        with mock.patch.object(requests, "get", return_value=reply):
            self.assertFalse(oobe.check_api_key(FAKE_KEY))

    def test_403_is_rejection(self):
        with mock.patch.object(requests, "get", return_value=self.fake_response(403, "")):
            self.assertFalse(oobe.check_api_key(FAKE_KEY))

    def test_other_server_error_is_unknown(self):
        with mock.patch.object(requests, "get", return_value=self.fake_response(500, "boom")):
            with self.assertRaises(oobe.KeyCheckError):
                oobe.check_api_key(FAKE_KEY)

    def test_network_error_message_does_not_leak_key(self):
        err = requests.ConnectionError(f"failed: https://x/v4/statuses.json?api-key={FAKE_KEY}")
        with mock.patch.object(requests, "get", side_effect=err):
            with self.assertRaises(oobe.KeyCheckError) as ctx:
                oobe.check_api_key(FAKE_KEY)
            self.assertNotIn(FAKE_KEY, str(ctx.exception))

    def test_key_format(self):
        self.assertTrue(oobe.looks_like_key("abc123"))
        self.assertFalse(oobe.looks_like_key(""))
        self.assertFalse(oobe.looks_like_key("ab c"))


class ApiKeyStageTest(unittest.TestCase):
    def setUp(self):
        self.t = Translator("en_ca")

    def test_valid_saved_key_is_confirmed_without_prompt_or_rewrite(self):
        d, path = temp_config({"api_key": FAKE_KEY})
        secret = mock.Mock(side_effect=AssertionError("should not prompt"))
        out = []
        with d, mock.patch.object(oobe, "check_api_key", return_value=True), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))), \
                mock.patch.object(config_store, "write_config") as write:
            self.assertTrue(oobe.stage_api_key(self.t, path, read_secret=secret))
            write.assert_not_called()
        secret.assert_not_called()
        self.assertEqual(out, [self.t("key_verified")])

    def test_invalid_saved_key_falls_back_to_prompt(self):
        d, path = temp_config({"api_key": FAKE_KEY})
        secret = mock.Mock(return_value="NEW-FAKE-KEY")
        with d, mock.patch.object(oobe, "check_api_key", side_effect=[False, True]), \
                mock.patch("builtins.print"):
            self.assertTrue(oobe.stage_api_key(self.t, path, read_secret=secret))
            data = json.loads(path.read_text(encoding="utf-8"))
        secret.assert_called_once()
        self.assertEqual(data["api_key"], "NEW-FAKE-KEY")

    def test_missing_key_prompts_and_saves_on_success(self):
        d, path = temp_config({})
        secret = mock.Mock(return_value=FAKE_KEY)
        with d, mock.patch.object(oobe, "check_api_key", return_value=True), \
                mock.patch("builtins.print"):
            self.assertTrue(oobe.stage_api_key(self.t, path, read_secret=secret))
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["api_key"], FAKE_KEY)


class DependencyStageTest(unittest.TestCase):
    def test_skips_pip_when_modules_already_importable(self):
        t = Translator("en_ca")
        with mock.patch.object(oobe, "missing_modules", return_value=[]), \
                mock.patch("subprocess.run") as run, mock.patch("builtins.print"):
            self.assertTrue(oobe.stage_dependencies(t))
            run.assert_not_called()

    def test_declined_pip_stops_the_stage(self):
        t = Translator("en_ca")
        with mock.patch.object(oobe, "missing_modules", return_value=["rich"]), \
                mock.patch.object(oobe.ui, "confirm", return_value=False), \
                mock.patch("subprocess.run") as run, mock.patch("builtins.print"):
            self.assertFalse(oobe.stage_dependencies(t))
            run.assert_not_called()


class PolicyStageTest(unittest.TestCase):
    def test_writes_nested_policy_keys_into_config(self):
        t = Translator("en_ca")
        d, path = temp_config({"api_key": FAKE_KEY})
        with d, mock.patch("builtins.print"):
            self.assertTrue(oobe.stage_policies(t, path))
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["api_key"], FAKE_KEY)
            self.assertEqual(data["Policies"]["EnableLog"], 0)
            self.assertEqual(
                data["Policies"],
                {"EnableLog": 0, "DisableExit": 0, "DisableMemorandum": 0},
            )
            self.assertIs(type(data["Policies"]["DisableExit"]), int)
            self.assertEqual(data["admin"], {})  # 顶层 admin 占位，没有密码记录
            # 没有在磁盘上创建任何 Policies 文件夹
            self.assertFalse((path.parent / "Policies").exists())

    def test_keeps_existing_switches_untouched(self):
        t = Translator("en_ca")
        existing = {"Policies": {"DisableExit": 1}, "admin": {"alice": "keep-me"}}
        d, path = temp_config(existing)
        with d, mock.patch("builtins.print"):
            oobe.stage_policies(t, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["Policies"]["DisableExit"], 1)
            self.assertIn("DisableMemorandum", data["Policies"])
            self.assertEqual(data["admin"], {"alice": "keep-me"})  # 已有的密码记录原样保留


class RunFlowTest(unittest.TestCase):
    def setUp(self):
        self.t = Translator("en_ca")

    def test_done_status_only_offers_launch(self):
        d, path = temp_config({"OOBE_status": 0, "api_key": FAKE_KEY})
        with d, mock.patch("builtins.print"), \
                mock.patch.object(oobe.ui, "confirm", return_value=False) as confirm, \
                mock.patch.object(oobe, "build_stages") as stages:
            self.assertEqual(oobe.run(self.t, config_path=path, base_dir=path.parent), 0)
            stages.assert_not_called()
            confirm.assert_called_once()

    def test_failure_leaves_status_at_failed_step_and_resumes_there(self):
        d, path = temp_config({"api_key": FAKE_KEY})
        with d:
            base = path.parent
            # 第 2 步（依赖）失败：状态应停在 2
            fake = {1: lambda: True, 2: lambda: False, 3: lambda: True, 4: lambda: True, 5: lambda: True}
            with mock.patch.object(oobe, "build_stages", return_value=fake), mock.patch("builtins.print"):
                self.assertEqual(oobe.run(self.t, config_path=path, base_dir=base), 1)
            self.assertEqual(config_store.read_oobe_status(path), 2)

            # 再次运行：从第 2 步开始（第 1 步不再执行）
            calls = []
            fake = {n: (lambda n=n: calls.append(n) or True) for n in range(1, 6)}
            with mock.patch.object(oobe, "build_stages", return_value=fake), \
                    mock.patch("builtins.print"), \
                    mock.patch.object(oobe.ui, "confirm", return_value=False):
                self.assertEqual(oobe.run(self.t, config_path=path, base_dir=base), 0)
            self.assertEqual(calls, [2, 3, 4, 5])
            self.assertEqual(config_store.read_oobe_status(path), 0)
            self.assertIs(type(json.loads(path.read_text(encoding="utf-8"))["OOBE_status"]), int)


if __name__ == "__main__":
    unittest.main()
