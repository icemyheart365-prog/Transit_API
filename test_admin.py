import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import admin
import audit
import config_store
import policies
import transit_shell
import transitcore
from translator import Translator

FAKE_KEY = "FAKE-KEY-FOR-TESTS"


def temp_config(data=None):
    d = tempfile.TemporaryDirectory()
    path = Path(d.name) / "config.json"
    if data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    return d, path


class PasswordTest(unittest.TestCase):
    def test_round_trip_and_wrong_password(self):
        record = policies.hash_password("correct horse", iterations=1000)
        self.assertTrue(policies.verify_password("correct horse", record))
        self.assertFalse(policies.verify_password("wrong", record))

    def test_same_password_gets_different_salts(self):
        a = policies.hash_password("pw", iterations=1000)
        b = policies.hash_password("pw", iterations=1000)
        self.assertNotEqual(a, b)
        self.assertTrue(policies.verify_password("pw", a))
        self.assertTrue(policies.verify_password("pw", b))

    def test_record_is_not_plaintext(self):
        self.assertNotIn("secret-pw", policies.hash_password("secret-pw", iterations=1000))

    def test_malformed_records_never_match(self):
        for bad in ("", "plain", "pbkdf2-sha256$x$zz$zz", "other$1$00$00", None, 0, "pbkdf2-sha256$0$00$00"):
            self.assertFalse(policies.verify_password("anything", bad), bad)


class PolicyTreeTest(unittest.TestCase):
    def test_switch_is_on_only_for_integer_one(self):
        for value, expected in ((1, True), (0, False), ("1", False), (True, False), (None, False)):
            data = {"Policies": {"DisableExit": value}}
            self.assertEqual(policies.is_on(data, policies.DISABLE_EXIT_PATH), expected, value)

    def test_password_records_are_only_valid_hashes_under_top_level_admin(self):
        good = policies.hash_password("pw", iterations=1000)
        data = {
            "Policies": {"DisableExit": 0, "alice": good},   # 开关对象里的字符串不算
            "admin": {"alice": good, "defultuser0": "", "junk": "not-a-hash"},
        }
        self.assertEqual(list(policies.password_records(data)), ["alice"])

    def test_empty_placeholder_is_not_a_record(self):
        self.assertFalse(policies.is_record(""))
        self.assertFalse(policies.is_record("pbkdf2-sha256$1$00$"))
        self.assertTrue(policies.is_record(policies.hash_password("pw", iterations=1000)))

    def test_apply_defaults_keeps_existing_values(self):
        pol = {"EnableLog": 1, "DisableExit": 1}
        policies.apply_defaults(pol)
        self.assertEqual(pol["EnableLog"], 1)
        self.assertEqual(pol["DisableExit"], 1)
        self.assertEqual(pol["DisableMemorandum"], 0)

    def test_entry_name_rules(self):
        self.assertFalse(policies.is_valid_entry_name("  ", []))
        self.assertFalse(policies.is_valid_entry_name("alice", ["alice"]))
        self.assertFalse(policies.is_valid_entry_name("DisableExit", []))
        self.assertTrue(policies.is_valid_entry_name("bob", ["alice"]))


class AuditTest(unittest.TestCase):
    def test_nothing_logged_when_query_logging_off(self):
        d, path = temp_config({"Policies": {"EnableLog": 0}})
        with d, tempfile.TemporaryDirectory() as logs:
            with mock.patch.object(audit, "LOG_DIR", Path(logs)):
                self.assertFalse(audit.log_api_call("stops/1.json", {}, 200, "{}", FAKE_KEY, config_path=path))
            self.assertFalse((Path(logs) / audit.API_LOG_NAME).exists())

    def test_query_log_records_details_and_hides_key(self):
        d, path = temp_config({"Policies": {"EnableLog": 1}})
        body = f"reply mentions {FAKE_KEY} in text"
        with d, tempfile.TemporaryDirectory() as logs:
            with mock.patch.object(audit, "LOG_DIR", Path(logs)):
                audit.log_api_call("stops/10064.json", {"x": 1}, 200, body, FAKE_KEY, config_path=path)
                text = (Path(logs) / audit.API_LOG_NAME).read_text(encoding="utf-8")
        self.assertNotIn(FAKE_KEY, text)
        record = json.loads(text.strip())
        self.assertEqual(record["path"], "stops/10064.json")
        self.assertEqual(record["status"], 200)
        self.assertEqual(record["params"], {"x": 1})
        self.assertIn("reply mentions *** in text", record["body"])
        self.assertIn("time", record)

    def test_long_body_is_truncated_and_marked(self):
        d, path = temp_config({"Policies": {"EnableLog": 1}})
        with d, tempfile.TemporaryDirectory() as logs:
            with mock.patch.object(audit, "LOG_DIR", Path(logs)):
                audit.log_api_call("x.json", {}, 200, "a" * (audit.MAX_BODY_CHARS + 10), FAKE_KEY, config_path=path)
                record = json.loads((Path(logs) / audit.API_LOG_NAME).read_text(encoding="utf-8"))
        self.assertTrue(record["body_truncated"])
        self.assertEqual(len(record["body"]), audit.MAX_BODY_CHARS)

    def test_client_hook_receives_params_without_key(self):
        seen = []
        client = transitcore.TransitClient(FAKE_KEY, on_response=lambda *args: seen.append(args))
        reply = mock.Mock(status_code=200, text="{}")
        reply.json.return_value = {}
        with mock.patch.object(client._session, "get", return_value=reply):
            client.get("stops.json", lat=49.9)
        path, params, status, body, secret = seen[0]
        self.assertEqual(params, {"lat": 49.9})
        self.assertEqual(secret, FAKE_KEY)
        self.assertEqual(status, 200)

    def test_login_log_is_always_written(self):
        with tempfile.TemporaryDirectory() as logs:
            with mock.patch.object(audit, "LOG_DIR", Path(logs)):
                audit.log_login("alice", "login_ok")
                audit.log_login(None, "login_failed")
                lines = audit.read_tail(audit.LOGIN_LOG_NAME)
        self.assertEqual(json.loads(lines[0])["entry"], "alice")
        self.assertEqual(json.loads(lines[1])["event"], "login_failed")


class AdminFlowTest(unittest.TestCase):
    def setUp(self):
        self.t = Translator("en_ca")
        self.logs = tempfile.TemporaryDirectory()
        self.log_patch = mock.patch.object(audit, "LOG_DIR", Path(self.logs.name))
        self.log_patch.start()

    def tearDown(self):
        self.log_patch.stop()
        self.logs.cleanup()

    def test_first_run_creates_password_entry(self):
        d, path = temp_config({"api_key": FAKE_KEY})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["alice"]), \
                mock.patch("getpass.getpass", side_effect=["s3cret", "s3cret"]):
            name = admin.create_password(self.t, path)
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
            self.assertEqual(name, "alice")
            self.assertTrue(policies.verify_password("s3cret", data["admin"]["alice"]))
            self.assertNotIn("s3cret", raw)
            self.assertEqual(data["api_key"], FAKE_KEY)  # 其他键保持不变
            self.assertEqual(json.loads(audit.read_tail(audit.LOGIN_LOG_NAME)[0])["event"], "password_created")

    def test_mismatched_passwords_are_asked_again(self):
        d, path = temp_config({})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["bob"]), \
                mock.patch("getpass.getpass", side_effect=["one", "two", "same", "same"]):
            admin.create_password(self.t, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(policies.verify_password("same", data["admin"]["bob"]))

    def test_login_accepts_any_matching_entry_and_logs_it(self):
        d, path = temp_config({"admin": {
            "alice": policies.hash_password("pw-a", iterations=1000),
            "bob": policies.hash_password("pw-b", iterations=1000),
        }})
        with d, mock.patch("builtins.print"), \
                mock.patch("getpass.getpass", side_effect=["nope", "pw-b"]):
            self.assertEqual(admin.login(self.t, path), "bob")
        lines = [json.loads(x) for x in audit.read_tail(audit.LOGIN_LOG_NAME)]
        self.assertEqual([(r["event"], r["entry"]) for r in lines],
                         [("login_failed", None), ("login_ok", "bob")])

    def test_edit_switch_to_one_and_delete(self):
        d, path = temp_config({"Policies": {"EnableLog": 0, "DisableExit": 0}})
        with d, mock.patch("builtins.print"):
            with mock.patch("builtins.input", side_effect=["Policies/EnableLog", "1"]):
                admin.edit_policies(self.t, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["Policies"]["EnableLog"], 1)
            with mock.patch("builtins.input", side_effect=["Policies/DisableExit", "d"]):
                admin.edit_policies(self.t, path)
            self.assertNotIn("DisableExit", json.loads(path.read_text(encoding="utf-8"))["Policies"])

    def test_placeholder_admin_entry_can_be_given_a_password(self):
        d, path = temp_config({"admin": {"defultuser0": ""}})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["admin/defultuser0", "p"]), \
                mock.patch("getpass.getpass", side_effect=["pw9", "pw9"]):
            admin.edit_policies(self.t, path)
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(policies.verify_password("pw9", data["admin"]["defultuser0"]))

    def test_invalid_switch_value_is_rejected(self):
        d, path = temp_config({"Policies": {"EnableLog": 0}})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["Policies/EnableLog", "yes"]):
            admin.edit_policies(self.t, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["Policies"]["EnableLog"], 0)


class MenuPauseTest(unittest.TestCase):
    def setUp(self):
        self.t = Translator("en_ca")

    def test_backing_out_of_edit_does_not_ask_for_a_keypress(self):
        d, path = temp_config({"Policies": {"EnableLog": 0}})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["1", "", "0"]), \
                mock.patch.object(admin.ui, "safe_pause") as pause:
            admin.admin_menu(self.t, path)
        pause.assert_not_called()

    def test_ctrl_c_at_admin_menu_returns_to_menu_instead_of_exiting(self):
        d, path = temp_config({"Policies": {"EnableLog": 0}})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=[KeyboardInterrupt, "0"]):
            admin.admin_menu(self.t, path)  # 不抛异常，正常由 "0" 退出

    def test_completed_edit_still_waits_for_a_keypress(self):
        d, path = temp_config({"Policies": {"EnableLog": 0}})
        with d, mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["1", "Policies/EnableLog", "1", "0"]), \
                mock.patch.object(admin.ui, "safe_pause") as pause:
            admin.admin_menu(self.t, path)
        pause.assert_called_once()


class ChildInterruptTest(unittest.TestCase):
    def test_parent_ignores_ctrl_c_only_while_child_runs(self):
        import signal
        import terminal
        seen = {}

        def fake_call(cmd, **kwargs):
            seen["during"] = signal.getsignal(signal.SIGINT)
            return 7

        before = signal.getsignal(signal.SIGINT)
        with mock.patch("subprocess.call", side_effect=fake_call):
            self.assertEqual(terminal.run_child(["x"]), 7)
        self.assertEqual(seen["during"], signal.SIG_IGN)
        self.assertEqual(signal.getsignal(signal.SIGINT), before)


class ExitSwitchTest(unittest.TestCase):
    def test_exit_disabled_only_when_disable_exit_is_one(self):
        d, path = temp_config({"Policies": {"DisableExit": 1}})
        with d:
            self.assertTrue(transit_shell.exit_disabled(path))
        d, path = temp_config({"Policies": {"DisableExit": 0}})
        with d:
            self.assertFalse(transit_shell.exit_disabled(path))
        d, path = temp_config(None)  # 没有配置文件
        with d:
            self.assertFalse(transit_shell.exit_disabled(path))


class CtrlDTest(unittest.TestCase):
    def setUp(self):
        self.t = Translator("en_ca")

    def test_ctrl_d_is_blocked_when_disable_exit_is_one(self):
        with mock.patch.object(transit_shell, "exit_disabled", return_value=True), \
                mock.patch.object(transit_shell, "confirm_exit") as confirm, \
                mock.patch.object(transit_shell.ui, "safe_pause") as pause, \
                mock.patch.object(transit_shell.sys.stdin, "isatty", return_value=True), \
                mock.patch("builtins.print"):
            transit_shell.handle_eof(self.t)
        confirm.assert_not_called()
        pause.assert_called_once()

    def test_ctrl_d_asks_to_exit_when_not_disabled(self):
        with mock.patch.object(transit_shell, "exit_disabled", return_value=False), \
                mock.patch.object(transit_shell, "confirm_exit") as confirm:
            transit_shell.handle_eof(self.t)
        confirm.assert_called_once()

    def test_non_interactive_stdin_does_not_loop_forever(self):
        with mock.patch.object(transit_shell, "exit_disabled", return_value=True), \
                mock.patch.object(transit_shell.sys.stdin, "isatty", return_value=False), \
                mock.patch("builtins.print"):
            with self.assertRaises(SystemExit):
                transit_shell.handle_eof(self.t)


if __name__ == "__main__":
    unittest.main()
