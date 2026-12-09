# Agent Mission Control · AI 任务指挥中心

实时监控 **DeepSeek Harness (DSH)** 多项目 AI Agent 工作进度的手机/桌面仪表盘。

一个暗色风格的实时任务指挥面板，直接读取 DSH 本地会话日志，实时展示每个项目的 AI 会话状态、执行轨迹、文件变更与 Token 消耗，并支持**手机远程查看**。

![dark theme](https://img.shields.io/badge/theme-dark%20mission%20control-0a0d13)
![license](https://img.shields.io/badge/license-MIT-green)

---

## ✨ 功能特性

- **真实数据源**：直接解析 `~/.dsh/sessions/**/session.v4.jsonl(.zstd)`，无需侵入 DSH
- **实时推送**：后端 SSE（Server-Sent Events）+ 文件变化轮询，2 秒内自动刷新
- **多项目聚合**：按项目目录（cwd）自动分组，每个项目一个「Agent」卡片
- **任务看板**：进行中 / 已完成 双栏，卡片显示标题、Token、耗时、进度
- **执行轨迹**：真实还原 Agent 的「思考 / 读取 / 编辑 / 执行 / 回复」时间线
- **文件变更**：从 write/edit 工具参数统计每个文件的 +N/-M
- **Token 统计**：今日消耗、费用估算、配额仪表条、吞吐面积图
- **移动端适配**：响应式布局，手机浏览器直接可用
- **远程查看**：可配合 Tailscale 组成加密内网（推荐），安全不暴露公网

---

## 🖼 界面预览

- 左侧：项目 Agent 列表 + 今日配额
- 中部：统计卡、任务看板、Token 吞吐图、任务分布环图、实时活动流
- 右侧：任务详情（进度环、执行轨迹、文件变更）

---

## 🚀 快速开始

### 1. 环境要求

- Python 3.9+
- DeepSeek Harness（已产生 `~/.dsh/sessions` 会话日志）

### 2. 安装依赖

```bash
python -m pip install zstandard
```

### 3. 启动

```bash
python server.py 8866
```

浏览器打开：`http://127.0.0.1:8866/`

> **安全默认**：不设置令牌时，服务仅绑定 `127.0.0.1`（只本机可访问），不暴露到局域网。

### 4. 手机局域网 / 远程访问（需访问令牌）

默认只在本机可访问。要局域网/远程访问，必须设置访问令牌（此时绑定 `0.0.0.0` 并要求认证）：

```bash
# 方式一：环境变量
AMC_TOKEN=你的令牌 python server.py 8866

# 方式二：位置参数
python server.py 8866 你的令牌
```

访问地址（携带 token）：

```
http://<电脑IP>:8866/?token=你的令牌
```

所有数据接口（`/api/snapshot`、`/api/stream`）未携带正确 token 时返回 401。

查电脑局域网 IP：

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254*' }
```

---

## 📱 远程查看（推荐：Tailscale 加密内网 + 令牌双重防护）

公网直连不安全（数据会暴露）。推荐用 Tailscale 组成端到端加密内网：

1. 电脑与手机都安装 [Tailscale](https://tailscale.com/) 并登录同一账号
2. 电脑端查看分配的固定 IP：`tailscale ip -4`
3. 手机浏览器访问 `http://<该IP>:8866/?token=你的令牌`

这样只有你自己账号下的设备能访问，公网扫描不到；叠加访问令牌后，即使内网里有人也读不到数据。

> ⚠️ 不建议使用 Cloudflare 快速隧道等裸公网方案暴露会话数据。

---

## 🔌 API

| 端点 | 说明 |
|---|---|
| `GET /api/snapshot` | 全量快照（agents / tasks / stats） |
| `GET /api/stream` | SSE 实时推送，事件 `snapshot` |

---

## 📁 项目结构

```
agent-mission-control/
├── server.py                    # 后端：解析会话日志 + SSE 推送 + 静态服务
├── agent-mission-control.html   # 前端页面（含全部样式）
├── assets/
│   ├── dashboard.js             # 渲染逻辑（消费 window.MCLive）
│   ├── live-source.js           # SSE 客户端
│   └── charts.js                # ECharts 图表
└── _shared/
    ├── js/echarts.min.js        # 本地 ECharts
    └── fonts/                   # 本地字体
```

---

## 🧭 数据解析说明

`server.py` 扫描 `~/.dsh/sessions/` 下每个项目目录，对每个会话的 `session.v4.jsonl.zstd` 做 zstd 流式解压，按事件类型提取：

| 事件类型 | 用途 |
|---|---|
| `session` | 会话头（id / cwd / 创建时间） |
| `turn/start` / `turn/end` | 判定 running / done 状态 |
| `assistant/message` | 思考轨迹 + Token 估算 |
| `tool/call` | 按工具映射为 读取/编辑/执行 轨迹 |
| `job/registered` / `job/settled` | 活动流命令记录 |
| `session/title` | 会话标题 |

---

## ⚖️ 许可

MIT License，详见 [LICENSE](LICENSE)。
