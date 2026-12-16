# Winnipeg Transit 公交查询工具

基于 [Open Data Web Service API v4](https://api.winnipegtransit.com/home/api/v4) 的查询工具，
有命令行和交互式菜单两种入口。

## 安装（安装向导）

```bash
python3 oobe.py
```

向导会依次：检查环境并测试能否连上 API → 安装依赖（缺依赖时才会用 pip，需要确认）→
校验并保存 API key（没有 key 或 key 无效会反复要求输入，输入时屏幕不显示任何字符）→
在 `config.json` 里写入策略开关 `Policies -> DisableExit / DisableMemorandum / EnableLog`（值 `0` 不启用、`1` 启用，默认 `0`）→ 写入完成标记。

向导的进度记在 `config.json` 的 `OOBE_status` 里：正整数表示正在进行第几步，
中途断掉（断网、Ctrl+C、pip 失败……）再次运行会从那一步继续；`0` 表示已完成。

`config.json`（已被 Git 忽略，请勿提交）由向导生成，也可以手动创建：

```json
{"api_key": "你的 API key", "OOBE_status": 0}
```

`transit_shell.py` 启动时会检查 `OOBE_status`：不是 `0` 就拒绝启动，提示先运行向导。
确实要跳过检查，加 `-F` / `--force`：

```bash
python3 transit_shell.py -F
```

## 用法

有两个入口，共用同一份数据/业务逻辑（`transitcore.py`），只是界面不同：

### 命令行（`transit.py`）——一次性跑完就退出，适合脚本和自动化

```bash
python3 transit.py next 10064                  # 实时到站
python3 transit.py next 10064 -r F6 --start 08:00 --end 09:00
python3 transit.py stops osborne               # 搜索站点
python3 transit.py near 414 osborne -d 400     # 附近站点（地址、地名或坐标）
python3 transit.py routes --stop 10064         # 经过某站的线路
python3 transit.py route BLUE --stops          # 线路方向和站点
python3 transit.py plan "414 osborne" 10638 --arrive 17:30
python3 transit.py alerts --full               # 服务公告
python3 transit.py status                      # 系统状态
```

### 交互式菜单（`transit_shell.py`）——常驻、按菜单选功能，支持中英文

```bash
python3 transit_shell.py
```

启动时选语言，之后随时可以在菜单里按 `L` 切换。按 `0` 或 Ctrl+D 退出都会先确认。
界面文案在 `i18n/zh_cn.json` 和 `i18n/en_ca.json` 里，要加新语言就照着建一份同样
键名的 JSON。

时间均为温尼伯当地时间。API 限制每个 key 每分钟 100 次请求。

## 策略与管理员界面

`config.json` 里有两个嵌套对象（类似注册表）：开关放在 `Policies` 里，密码记录放在与它平级的 `admin` 里：

```json
"Policies": {
  "EnableLog": 0,
  "DisableExit": 0,
  "DisableMemorandum": 0
},
"admin": {
  "<项名>": "pbkdf2-sha256$200000$<盐>$<哈希>"
}
```

开关值 `0` 不启用、`1` 启用，默认 `0`。`admin` 下只有格式合法的哈希才算密码记录
（PBKDF2-HMAC-SHA256，每条独立盐，只保存哈希）；空字符串等占位值不算。

- **进入管理员界面**：在 `transit_shell.py` 主菜单输入 `91781367`。没有密码记录时要求创建一条，
  有的话输入任意一条已有密码即可。每次登录（成功或失败）都记入 `logs/admin_login.log`。
- **管理员界面**可以修改 `Policies` 下的开关和 `admin` 下的密码、查看两份日志、新增密码。
- **`EnableLog`**：为 `1` 时，每次 API 请求都记入 `logs/api_query.log`（时间、路径、参数、状态码、
  返回内容）。API key 不会写入日志。
- **`Policies/DisableExit`**：为 `1` 时，主菜单的 `0` 和 Ctrl+D 退出都被禁用。非交互输入（管道）下 EOF 会直接退出，否则会死循环。

`logs/` 已加入 `.gitignore`。

## 代码结构

| 文件 | 作用 |
|---|---|
| `transitcore.py` | 数据层：读配置、调 API、解析数据。不打印、不认识语言。 |
| `render_common.py` | 两个入口共用、和语言无关的 rich 渲染（线路徽章、站点表格）。 |
| `transit.py` | 命令行入口：argparse + 固定中文文案。 |
| `transit_shell.py` | 交互式菜单入口：常驻循环、读键盘、多语言。 |
| `translator.py` / `i18n/*.json` | 交互式入口用的翻译表。 |
| `ui_common.py` | 交互式入口的通用输入协议（确认、选择、按任意键继续），不涉及具体文案。 |
| `terminal.py` | 指令调度层：清屏、读单个按键。操作系统类型在脚本启动时判断一次，之后不再判断。 |
| `config_store.py` | `config.json` 的读写（只改自己的键）和 `OOBE_status` 闸门。 |
| `oobe.py` | 安装向导，见上面"安装"一节。 |
| `policies.py` | `Policies` 策略树（开关读写、默认值）和密码哈希/校验。 |
| `audit.py` | 查询日志（EnableLog）和管理员登录日志。 |
| `admin.py` | 管理员界面（独立脚本），从主菜单输入 `91781367` 进入。 |

已知限制：`TransitError` 的错误信息目前仍然是写死的中文（这是最早就有的设计，
这次没有改），所以交互式入口切到英文时，遇到报错仍会看到一句中文。

## 测试

```bash
python3 -m unittest
```
