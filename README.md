# OpsAgent Lab

**一个把「监控告警 → 自动取证 → 人工审批 → 执行恢复 → 业务验证」整条链路跑通的运维实验平台。**

Python 标准库实现的轻量 Agent，配合 Prometheus + Alertmanager + Docker Compose，在一台 Rocky Linux 虚拟机上真实运行：真主机指标、真容器状态、真 Nginx 日志、真 HTTP 探测，不是 mock。

[![Python workflow tests](https://github.com/Raya-ait/opsagent-lab/actions/workflows/test.yml/badge.svg)](https://github.com/Raya-ait/opsagent-lab/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.13-3776ab)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ed)

![平台首页](docs/images/dashboard.png)

---

## 为什么做这个

大多数「运维项目」停在「装了个 Prometheus 看板」。但值班时真正难的不是看见指标变红，而是：

- 告警响了，**到底该看哪几条信息**才能定位？
- 定位完之后，**谁批准、执行什么、有没有执行两次**？
- 执行完了，**凭什么说它恢复了**——容器起来了就算好吗？

这个项目就针对这三个问题：把告警接入事件、自动采集四类证据、把恢复动作锁在人工审批之后、再用真实业务请求验证结果。**平台默认是规则基线（`replay`），不是"AI 一键修故障"的营销 Demo。**

---

## 架构与数据流

```mermaid
flowchart LR
    D["demo-api<br/>故障注入 + /metrics"] --> P["Prometheus<br/>10 条告警规则"]
    P --> A["Alertmanager<br/>分组 / 抑制 / Webhook"]
    A -->|"Bearer Token"| S["OpsAgent 平台<br/>事件去重 + 状态机"]
    S --> T["取证工具<br/>主机 / 容器 / 日志 / HTTP"]
    T --> S
    S --> H["人工审阅证据与预案"]
    H --> R["固定实验预案<br/>（仅本项目 Nginx）"]
    R --> V["连续 3 次业务请求验证"]
    V --> DB[("SQLite<br/>incidents / events")]
    S --> F["飞书告警卡片<br/>签名 + 去重 + 重试"]
```

**两条独立的指标路径，不要混淆：**

| 路径 | 数据来源 | 用途 |
| --- | --- | --- |
| 监控告警 | Prometheus 每 5s 抓 `/metrics`，30s rate 窗口 | 触发事件，`for: 10s` 过滤瞬时毛刺 |
| 手动取证 | Agent 直接发 5 次真实 HTTP 请求 | 小样本实验，不等 Prometheus，**不能当生产 SLI** |

---

## 快速开始

### 方式一：本机 Python（最快，无主机采集）

要求 Python 3.11+，无需 Docker：

```bash
python scripts/run_local.py
# 打开 http://127.0.0.1:8000
```

页面会明确显示「未配置采集」——本机模式只有演示应用，没有主机与 Nginx 数据。

### 方式二：Docker Compose（完整监控链路）

```bash
cp .env.example .env        # 按需改令牌
docker compose up -d --build
docker compose ps
```

| 服务 | 地址 | 说明 |
| --- | --- | --- |
| 平台 | http://127.0.0.1:8000 | 网页 + API |
| 演示应用 | http://127.0.0.1:8001 | 可注入 503 / 延迟 / 404 |
| Prometheus | http://127.0.0.1:9090 | 指标与规则状态 |
| Alertmanager | http://127.0.0.1:9093 | 告警分组与静默 |

所有端口只绑定 `127.0.0.1`。

### 方式三：虚拟机 + 真实主机采集（本项目实际验证环境）

`compose.vm.yaml` 是叠加层，**必须和 `compose.yaml` 一起用**，否则主机监控与 Nginx 探测会静默失效（容器 healthy 但页面显示"未配置采集"——这是我踩过的坑，`Makefile` 就是为此写的）。

```bash
bash scripts/install_vm_host.sh     # 安装 systemd 主机采集服务
make up                             # 自动叠加 compose.vm.yaml
make ps && make health
```

`Makefile` 会自动检测 `compose.vm.yaml` 是否存在并叠加，等价于：

```bash
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab up -d --build
```

常见命令：`make help / up / down / restart / ps / logs / health / test / local`。

---

## 告警规则（10 条，三层覆盖）

| 层级 | 告警 | 触发条件 | for |
| --- | --- | --- | --- |
| 应用 | `DemoHighErrorRate` | 5xx 比例 > 20%（30s 窗口） | 10s |
| 应用 | `DemoHighLatency` | 平均耗时 > 600ms（30s 窗口） | 10s |
| 应用 | `DemoHighNotFoundRate` | 业务 404 比例 > 20%，**且 30s 内请求 ≥ 20** | 10s |
| 应用 | `DemoUnreachable` | `up{job="demo-api"} == 0` | 10s |
| 主机 | `HostHighCPU` | `ops_host_cpu_percent > 80` | 60s |
| 主机 | `HostHighMemory` | `ops_host_memory_used_percent > 90` | 60s |
| 主机 | `HostDiskAlmostFull` | `ops_host_disk_used_percent > 85` | 60s |
| 主机 | `HostCollectorDown` | 采集失败且采集器已启用 | 30s |
| Nginx | `NginxStopped` | `ops_nginx_running == 0` 且采集成功 | 10s |
| Nginx | `NginxHTTPDown` | HTTP 不通但容器仍在运行 | 10s |

几个刻意的取舍：

- **`clamp_min(分母, 0.001)`**：凌晨没流量时 `rate()` 分母为 0，避免算出 `NaN` 让规则永远不触发。
- **低流量门槛**：404 规则加了「30s 内请求 ≥ 20」，否则一次爬虫扫目录就能刷出告警。
- **`for: 10s`**：瞬时抖动不该叫人起床；主机类指标则放宽到 60s，因为 CPU 尖峰本来就常见。
- **主机资源告警不自动处置**：只做取证 + 转人工，不执行清磁盘、杀进程这类破坏性动作。

---

## 事件状态机与恢复正确性

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> INVESTIGATING
    INVESTIGATING --> AWAITING_APPROVAL
    INVESTIGATING --> NEEDS_REVIEW
    AWAITING_APPROVAL --> EXECUTING
    EXECUTING --> VERIFYING
    VERIFYING --> RESOLVED
    VERIFYING --> VERIFY_FAILED
    NEEDS_REVIEW --> INVESTIGATING
    RESOLVED --> [*]
```

恢复这件事，最容易出的不是"修不好"，而是**修错、修重、修完了其实没修好**。所以做了四道锁：

1. **原子领取执行权**：审批确认时用 `BEGIN IMMEDIATE` 更新状态，只有抢到的那次请求能执行，重复点击不会执行两遍。
2. **证据 5 分钟过期**：审批时依据的证据是 5 分钟前的，就得重新取证——现实可能已经变了。
3. **执行前重新采样**：故障类型变了转人工；故障自己好了，记录后直接关闭，**不执行预案**。
4. **业务级验证，不认 `/health`**：执行后连发 3 次真实业务请求，全部成功才算恢复。`/health` 通只说明进程活着。

---

## 一次真实的 bug：告警被静默吞掉

项目上线几天后，我注入 503，页面却始终没有新事件。

排查下来是去重逻辑写错了：原实现按 `服务:告警名` 生成 fingerprint，命中「未关闭的同名事件」就直接 `return`，**不写审计、不更新 `updated_at`、不重新诊断**。结果六天前一个卡在 `VERIFY_FAILED` 的事件把所有后续同类告警全部吃掉了——监控看着是绿的，实际什么都收不到。

```python
# 修复前：命中即返回，静默吞告警
if existing:
    return {"created": False}

# 修复后
if existing:
    if _is_stale(existing.updated_at, STALE_HOURS=2):
        reset_to_NEW(); audit("incident_reopened")
        return {"created": True}      # 触发重新诊断
    audit("alert_repeated"); touch(updated_at)
    return {"created": False}
```

修复后用临时库跑了三个场景（新建 / 立即合并 / 陈旧重开）验证，再把同样的 503 注入打进去，`incident_reopened` 事件出现，状态正常推进到 `AWAITING_APPROVAL`。

**这个 bug 教我的事**：告警系统最危险的失败不是"误报"，是"该报的时候没报"。所以去重不能只看"有没有同名事件"，还得看"它停在那儿多久了"。

---

## 失败时怎么处理

| 情况 | 行为 |
| --- | --- |
| 模型接口报错 / 输出不合法 / 工具越界 | 事件转 `NEEDS_REVIEW`，**不会悄悄退回规则模式糊弄过去** |
| 证据不足 | 拒绝执行，保留取证入口 |
| 执行中进程被中断 | 转人工检查，不自动重试预案 |
| Nginx 预案前提不满足 | 容器必须属于本项目、已停止、无 OOM 记录，否则不执行 |
| Alertmanager 发 `resolved` | **不直接关闭事件**，业务恢复要单独验证 |

---

## 项目结构

```
opsagent/
  server.py       HTTP API 与网页入口（标准库 http.server）
  service.py      事件编排、执行前检查、执行与验证
  agent.py        模型适配、工具调用循环、预算与输出校验
  store.py        SQLite 状态、原子领取、去重与审计
  demo.py         可控故障注入、请求指标、结构化日志
  host_agent.py   主机指标、项目容器、固定 Nginx 预案（systemd 托管）
  host_client.py  带令牌的 Unix socket 客户端
  feishu.py       飞书卡片、签名、去重队列与重试
  mcp.py          7 个只读 MCP 工具，供 WorkBuddy 等客户端调用
  static/         单页前端（原生 JS，无构建步骤）
monitoring/       Prometheus / Alertmanager 配置与 10 条规则
deploy/           systemd 采集服务单元、MCP 配置模板
scripts/          本机启动、VM 安装、告警验收、离线评估
tests/            57 项单元测试
docs/             部署、配置、验证与设计说明
```

## 安全边界

- **应用容器不挂载 Docker socket**，容器启停只能走宿主机上的采集服务 + 带令牌的 Unix socket。
- 采集器只能对**带本项目标签**的既有 `nginx-web` 容器做固定启停，不能执行任意命令、不能操作别的容器。
- Webhook 用 Bearer Token 认证；操作接口要求令牌；模型密钥只在服务端读取，不写进网页、日志和审计。
- `.env`、数据库、虚拟机密钥全部在 `.gitignore` 中。

---

## 测试与验证

```bash
python -m unittest discover -s tests -v
# Ran 57 tests ... OK (skipped=1)   ← Windows 跳过 Unix socket 用例
```

CI 在 GitHub Actions 上跑 Python 3.11 / 3.13 双版本（`.github/workflows/test.yml`）。

真实的端到端验收脚本：

```bash
python scripts/verify_alertmanager.py                       # 503 走真实 Alertmanager Webhook
python scripts/verify_alertmanager.py --scenario nginx      # 停真实 Nginx，验监控与恢复
python scripts/evaluate.py --runs 2 --output reports/evaluation.json
```

---

## 边界与未完成

写清楚这些，比吹功能更有用：

- **网页默认 `replay`（固定规则基线），没有调用模型**；`llm` 模式需要自己配 API Key。AI 分析能力在 WorkBuddy 的 MCP 通路上验证过，网页侧模型适配器尚未配置。
- 只有两个状态的白盒实验样本，**没有人工排障对照组**，因此不宣称任何 MTTR 降幅——那需要真实工单和失败样本。
- 单机 SQLite、共享令牌认证、HTTP 服务为 Python 标准库实现，**不是生产架构**，定位是教学与验证。
- 自动恢复只覆盖「本项目的 Nginx 停止」这一种固定预案；其余一律转人工。

## 文档

| 文档 | 内容 |
| --- | --- |
| [功能使用清单](docs/FEATURE_GUIDE.md) | 每个功能怎么点、阈值多少 |
| [VMware 部署](docs/VMWARE_DEPLOY.md) | 虚拟机与 systemd 采集服务部署步骤 |
| [飞书告警配置](docs/FEISHU_SETUP.md) | 自定义机器人、签名、去重 |
| [WorkBuddy MCP 接入](docs/WORKBUDDY_SETUP.md) | 7 个只读工具怎么接 |
| [验证记录](docs/VALIDATION.md) | 每轮验收做了什么、结果如何 |
| [阈值实验](docs/THRESHOLD_PREDICTION.md) | 阈值怎么定的、误报怎么调 |

---

在虚拟机里从零搭起来、一路踩坑到跑通真实告警与恢复，最大的收获不是写了多少行代码，而是**开始怀疑每个"看起来正常"的信号**：healthy 不等于功能完整，`/health` 通了不等于业务恢复，告警变绿也不等于用户能用。
