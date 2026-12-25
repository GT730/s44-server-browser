# S44 Server Browser

Squad 44 服务器浏览器：自己采集 A2S 数据，展示实时服务器列表与在线人数历史。

**在线演示**：<https://server.gt730.top:9445/>

不是第三方服务器列表的转发壳。采集器直接通过 UDP 查询 Squad 44 服务器的 A2S_INFO / A2S_RULES / A2S_PLAYER，自己存快照和历史库，前端和 API 都是这个仓库里的代码。

## 功能

- 每 30 秒采集一次：在线状态、人数、地图、队列、延迟、游戏版本、地区
- 每 60 秒写一份 SQLite 历史样本，默认保留 120 天
- 服务器列表每 10 秒刷新；支持搜索、排序、筛选、收藏
- 在线人数历史：1h / 6h / 12h / 24h / 3d / 7d / 1mo 和自定义日期
- 单服详情、全体在线人数曲线、PNG 图片导出、CSV 数据导出
- WebSocket 客户端测延迟、手动添加服务器到目录
- 通过 Steam IGameServersService 自动发现新服（可选）
- IP 离线地理归属（ip2region），不调用外部定位 API
- 浅色 / 深色主题，无构建步骤、无 CDN 依赖

## 架构

```text
Squad44 服务器  <--UDP A2S--  collector.py  --写-->  servers.json / s44.db / srv_state.json
                                   ^
Steam Web API --discovery.py--> discovered.full.list / discovered.cur.json
                                   |
浏览器 -> nginx -> frontend/ (index.html + app.js + style.css)
                 \-> /api/*, /ws -> relay.py (127.0.0.1:7899) -> servers.json / s44.db
```

- **collector.py**：A2S 采集 + 历史写入；离线服务器会自动降频，连续离线 7 天移入 dead 池，不删除数据
- **relay.py**：aiohttp API 与 WebSocket，默认只监听 127.0.0.1:7899
- **discovery.py**：从 Steam 获取 Squad 44 全量服务器目录，只增不删地合并进 discovered.full.list
- **geo_helper.py + ip2region**：本地读取 IP 归属库，xdb 缺失时降级为“未知”
- **frontend**：原生 JS 前端；图表用本地 vendor 目录里的 Chart.js 与日期适配器

## 目录

```text
backend/
  collector.py           A2S 采集器
  relay.py               HTTP / WebSocket API
  discovery.py           Steam 服务器发现
  discover_runner.py     每小时跑 discovery 的守护循环（可选）
  geo_helper.py          IP 归属
  ip2region/             IP 查询实现
  ip2region_v4.xdb       IP 数据（约 11 MB）
  servers.dir             手动维护的服务器种子列表
  discovered.full.list    Steam 发现合并清单（示例数据）
  discovered.cur.json     最近一次发现快照（示例）
  servers.json            采集快照示例（collector 会覆盖）
frontend/
  index.html  style.css  app.js
  vendor/       Chart.js 4.4.7 / chartjs-adapter-date-fns 3.0.0
deploy/nginx.conf.example
licenses/
```

## 快速开始（Windows）

要求：Python 3.11+（推荐 3.12），可访问对方服务器的 UDP 出站网络。

```powershell
cd s44-server-browser
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 可选：自动发现更多服务器。没有 key 可以跳过，collector 会使用仓库内的目录示例
$env:STEAM_API_KEY = "你的 Steam Web API Key"
python backend\discovery.py

# 终端 1：开始采集（30s 一轮，会生成/覆盖 servers.json 和 s44.db）
python backend\collector.py

# 终端 2：启动 API（默认 127.0.0.1:7899）
python backend\relay.py
```

`backend/steam_key.txt` 也受支持（已加入 .gitignore，不会被提交）。没有 Steam API Key 不影响 collector 使用现有目录。

前端不包含 API 地址前缀，API 和页面要放在同一个源下。用仓库的 nginx 示例把 `frontend/` 和 `relay.py` 接起来：

```bash
# 把示例中的 root / proxy_pass 改成自己的绝对路径，并在 nginx.conf 的 http {} 里 include 它，然后执行 nginx -t
```

只做本地预览时可临时用 `python -m http.server 8080 --directory frontend`，但页面里的 `/api/*` 不会命中，需要自己加代理。

## 配置

### 环境变量

| 变量 | 默认 | 用途 |
|---|---|---:|
| `STEAM_API_KEY` | 无 | discovery.py 的 Steam Web API Key；也可写到 `backend/steam_key.txt` |
| `S44_RELAY_HOST` | `127.0.0.1` | relay 监听地址；**不要改成公网地址**，由 nginx 反代 |
| `S44_RELAY_PORT` | `7899` | relay 监听端口 |
| `S44_VERIFY_IPPORT` | 演示服 IP:7780 | build_verify 使用的 A2S 校验目标 |
| `S44_ROSTER_IPPORT` | 演示服 IP:7780 | 在服名单接口允许的服务器 |
| `S44_ROSTER_FILE` | 仓库父目录的 s44miku/roster.json | 可选的名单 JSON 文件 |

### 站点相关值

`frontend/app.js` 顶部附近有两个演示站专用值，部署给别人看时按需改：

- `DOMAIN = "gt730.top"`：收藏/关注功能的 cookie 域
- `CALC_URL = "https://psmc.gt730.top/"`：配套的 PSMC 迫击炮计算器
- `ROSTER_IPPORT` / `A2S_IPPORT`：在服名单与 A2S 校验对应的服务器 IP

`frontend/index.html` 顶部有 “⌂ 导航” 按钮指向 `https://www.gt730.top/`，不需要可直接删除。

## 数据文件

| 文件 | 说明 |
|---|---|
| `servers.json` | 最新服务器快照，前端 /api/servers 直接读它；collector 原子覆盖 |
| `s44.db` | SQLite，一张 `server_log` 表（bucket, ip, game_port, ...）；不提交到仓库 |
| `discovered.full.list` | Steam 发现的合并目录（IP:端口 # 名称），只增不删 |
| `discovered.cur.json` | 最近一次 Steam 发现快照，用于判断某台是否重新出现 |
| `srv_state.json` | 离线计数 / dead 判定状态；不提交到仓库 |
| `discovery_snap/` | 每次发现产生的时间戳快照，默认保留 90 天 |
| `server_log` 保留 | collector 默认删除 120 天前的记录 |

## API 速查

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/servers` | 最新 servers.json（原样透传） |
| GET | `/api/s44/stats?ip=…&gp=…&timespan=b1h` | 单服历史人数 / 延迟 |
| GET | `/api/s44/total?timespan=b1h` | 全服在线人数曲线 |
| GET | `/api/s44/stats-csv?ip=…&gp=…&timespan=b1h` | CSV 导出 |
| GET | `/api/s44/chart-image?ip=…&gp=…&timespan=b1h` | 服务端生成的 PNG 图表 |
| GET | `/api/s44/roster?ip=…&gp=…` | 可选的在服名单 |
| WS | `/ws` | 客户端测延迟 / 添加服务器到目录 |

timespan 可选：`b1h` `b6h` `b12h` `b1d` `b3d` `b7d` `b1mo`；也可以传起止时间（详见 relay.py）。

## 已知限制

- UDP A2S 需要能直接访问游戏服务器的查询端口；本机防火墙/网络需允许出站 UDP
- 使用 2026 年版本的 Squad 44 服务器协议实测；其他版本或模组服的字段可能不同
- `chart-image` 的中文字体路径是按 Windows（msyh.ttc / simhei.ttf）写的，Linux 部署需改 `_load_zh_font()`
- 收藏关注、在服名单、PSMC 联动是 GT730 演示站的功能，可按站点需要保留或移除
- 页面所有 API 调用都是同源相对路径；反代时请把 `/api/` 和 `/ws` 都转给 relay

## 许可

代码以 [MIT License](LICENSE) 发布。Chart.js、chartjs-adapter-date-fns、ip2region 等第三方组件按各自许可证分发，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本项目与 Offworld Industries、Squad 44 官方无关。
