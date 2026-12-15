# Winnipeg Transit 公交查询工具

基于 [Open Data Web Service API v4](https://api.winnipegtransit.com/home/api/v4) 的命令行工具。

## 安装

```bash
pip install -r requirements.txt
```

在 `transit.py` 同目录创建 `config.json`（已被 Git 忽略，请勿提交）：

```json
{"api_key": "你的 API key"}
```

## 用法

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

时间均为温尼伯当地时间。API 限制每个 key 每分钟 100 次请求。

## 测试

```bash
python3 -m unittest
```
