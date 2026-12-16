"""日志模块。

- 查询日志（``logs/api_query.log``）：仅当 ``Policies/EnableLog`` 为 1 时，
  每一次 API 请求都记一行 JSON，包括时间、请求路径和参数、HTTP 状态码、返回内容。
  API key 在写入前会被替换成 ``***``，任何情况下都不写入日志。
- 登录日志（``logs/admin_login.log``）：管理员每次登录（成功、失败）、
  每次创建密码都会记录，不受 EnableLog 影响。只记项名，从不记密码本身。

日志目录在 ``logs/``，已加入 .gitignore。
"""

import json
import sys
from datetime import datetime

import config_store
import policies
from transitcore import CONFIG_PATH

LOG_DIR = CONFIG_PATH.parent / "logs"
API_LOG_NAME = "api_query.log"
LOGIN_LOG_NAME = "admin_login.log"
MAX_BODY_CHARS = 65536  # 返回内容超过这个长度会被截断，并标记 body_truncated
REDACTED = "***"


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _append(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _safe_append(path, record):
    try:
        _append(path, record)
    except OSError as exc:
        # A failed log write should not interrupt the query, but the user should know
        print(f"Warning: could not write log {path.name} ({type(exc).__name__})", file=sys.stderr)


def query_logging_enabled(config_path=None):
    try:
        data = config_store.read_config(config_path or CONFIG_PATH)
    except config_store.ConfigError:
        return False
    return policies.is_on(data, policies.ENABLE_LOG_PATH)


def log_api_call(path, params, status, body, secret, config_path=None):
    """记录一次 API 请求（仅 EnableLog 为 1 时）。返回是否写入。

    secret 是 API key：它会从返回内容里被替换掉，params 里的 api-key 也会被替换。
    """
    if not query_logging_enabled(config_path):
        return False
    safe_params = {k: (REDACTED if k == "api-key" else v) for k, v in (params or {}).items()}
    text = body or ""
    if secret:
        text = text.replace(secret, REDACTED)
    record = {
        "time": _now(),
        "method": "GET",
        "path": path,
        "params": safe_params,
        "status": status,
        "body": text[:MAX_BODY_CHARS],
        "body_truncated": len(text) > MAX_BODY_CHARS,
    }
    _safe_append(LOG_DIR / API_LOG_NAME, record)
    return True


def log_login(entry, event):
    """记录管理员登录/创建密码事件。event 取 login_ok、login_failed、password_created。"""
    record = {"time": _now(), "event": event, "entry": entry}
    _safe_append(LOG_DIR / LOGIN_LOG_NAME, record)


def read_tail(log_name, lines=50):
    path = LOG_DIR / log_name
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return text.splitlines()[-lines:]
