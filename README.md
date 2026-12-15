# Winnipeg Transit 公交查询工具

基于 [Open Data Web Service API v4](https://api.winnipegtransit.com/home/api/v4) 的查询工具，
有命令行和交互式菜单两种入口。

## 安装

```bash
pip install -r requirements.txt
```

在 `transit.py` 同目录创建 `config.json`（已被 Git 忽略，请勿提交）：

```json
{"api_key": "你的 API key"}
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

## 代码结构

| 文件 | 作用 |
|---|---|
| `transitcore.py` | 数据层：读配置、调 API、解析数据。不打印、不认识语言。 |
| `render_common.py` | 两个入口共用、和语言无关的 rich 渲染（线路徽章、站点表格）。 |
| `transit.py` | 命令行入口：argparse + 固定中文文案。 |
| `transit_shell.py` | 交互式菜单入口：常驻循环、读键盘、多语言。 |
| `translator.py` / `i18n/*.json` | 交互式入口用的翻译表。 |
| `ui_common.py` | 交互式入口的通用输入协议（确认、选择、按任意键继续），不涉及具体文案。 |

已知限制：`TransitError` 的错误信息目前仍然是写死的中文（这是最早就有的设计，
这次没有改），所以交互式入口切到英文时，遇到报错仍会看到一句中文。

## 测试

```bash
python3 -m unittest
```
