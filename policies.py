"""Policies 策略树与管理员密码记录（都存在 config.json 里，类似注册表的键/子键）。

结构（和 config.json 里的实际写法一致）::

    "Policies": {
      "EnableLog": 0,                 # 查询日志：0 不启用（默认），1 启用
      "DisableExit": 0,               # 1 = 禁止用菜单 0 / Ctrl+D 退出
      "DisableMemorandum": 0          # 预留
    },
    "admin": {
      "<项名>": "pbkdf2-sha256$<迭代次数>$<盐 hex>$<哈希 hex>"   # 管理员密码记录
    }

开关值模拟注册表 DWORD：0 = 不启用，1 = 启用。
顶层 ``admin`` 下只有格式合法的哈希才算密码记录；空字符串等占位值不算。

密码算法：SHA-256 为基础的 PBKDF2-HMAC，每条记录独立随机盐。
相比裸 SHA-256 + 盐，PBKDF2 通过大量迭代让暴力破解变慢。
"""

import hashlib
import hmac
import secrets

ROOT = "Policies"          # 开关所在的对象
ADMIN = "admin"            # 密码记录所在的顶层对象（与 Policies 平级）
ENABLE_LOG = "EnableLog"
DISABLE_EXIT = "DisableExit"
DISABLE_MEMORANDUM = "DisableMemorandum"

# 以下路径都相对于 Policies 对象
ENABLE_LOG_PATH = (ENABLE_LOG,)
DISABLE_EXIT_PATH = (DISABLE_EXIT,)
DISABLE_MEMORANDUM_PATH = (DISABLE_MEMORANDUM,)

SWITCH_DEFAULTS = {
    ENABLE_LOG_PATH: 0,
    DISABLE_EXIT_PATH: 0,
    DISABLE_MEMORANDUM_PATH: 0,
}
RESERVED_NAMES = {ROOT, ADMIN, ENABLE_LOG, DISABLE_EXIT, DISABLE_MEMORANDUM}

PBKDF2_ITERATIONS = 200_000
SALT_BYTES = 16
RECORD_ALGO = "pbkdf2-sha256"


def policies_of(data):
    """取出 Policies 对象；不存在时返回一个新的空 dict（不会写回 data）。"""
    node = data.get(ROOT)
    return node if isinstance(node, dict) else {}


def admin_of(data):
    """取出顶层 admin 对象；不存在时返回一个新的空 dict（不会写回 data）。"""
    node = data.get(ADMIN)
    return node if isinstance(node, dict) else {}


def tree_of(data):
    """管理员界面用的完整视图：{"Policies": {...}, "admin": {...}}。"""
    return {ROOT: policies_of(data), ADMIN: admin_of(data)}


def get_value(data, path, default=0):
    node = policies_of(data)
    for key in path[:-1]:
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict) or path[-1] not in node:
        return default
    return node[path[-1]]


def is_on(data, path):
    """开关是否打开：只有整数 1 算打开（布尔值和字符串都不算）。"""
    value = get_value(data, path)
    return type(value) is int and value == 1


def password_records(data):
    """返回 {项名: 密码记录}，只包含格式合法的哈希。"""
    return {name: value for name, value in admin_of(data).items() if is_record(value)}


def apply_defaults(policies):
    """补齐 Policies 下缺失的开关，但绝不覆盖已经存在的值。返回同一个 dict。"""
    for path, default in SWITCH_DEFAULTS.items():
        node = policies
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node.setdefault(path[-1], default)
    return policies


def leaves(policies, prefix=()):
    """展开成 [(路径元组, 值), ...]，只列叶子节点（非 dict 的值）。"""
    out = []
    for key, value in policies.items():
        path = prefix + (key,)
        if isinstance(value, dict):
            out.extend(leaves(value, path))
        else:
            out.append((path, value))
    return out


def set_value(tree, path, value):
    """path 以 Policies 或 admin 开头，写入 tree 对应的位置。"""
    node = tree
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def delete_value(tree, path):
    node = tree
    for key in path[:-1]:
        node = node.get(key)
        if not isinstance(node, dict):
            return
    node.pop(path[-1], None)


def is_valid_entry_name(name, existing):
    """项名不能为空、不能和已有项重名，也不能占用保留的开关名。"""
    name = (name or "").strip()
    return bool(name) and name not in existing and name not in RESERVED_NAMES


def hash_password(password, iterations=PBKDF2_ITERATIONS, salt=None):
    salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{RECORD_ALGO}${iterations}${salt.hex()}${digest.hex()}"


def _parse_record(record):
    """解析记录为 (迭代次数, 盐, 哈希)；格式不对返回 None，不抛异常。"""
    if not isinstance(record, str):
        return None
    parts = record.split("$")
    if len(parts) != 4 or parts[0] != RECORD_ALGO:
        return None
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected = bytes.fromhex(parts[3])
    except ValueError:
        return None
    if iterations <= 0 or not salt or not expected:
        return None
    return iterations, salt, expected


def is_record(value):
    """是否是一条合法的密码记录（空字符串、占位文字都不是）。"""
    return _parse_record(value) is not None


def verify_password(password, record):
    """检查密码是否匹配某条记录。记录格式不对时返回 False，不抛异常。"""
    parsed = _parse_record(record)
    if parsed is None:
        return False
    iterations, salt, expected = parsed
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)
