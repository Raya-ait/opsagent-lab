# OpsAgent Lab — AI 辅助运维故障诊断实验平台

面向运维开发实习的个人项目：用 Python、Shell、Docker，把真实 Linux 主机采集、Nginx 故障、监控告警、工具取证、人工确认与恢复验证串起来，同时保留 HTTP 503 与延迟注入实验。

这里有两种独立能力：**使用 AI 协助完成运维软件开发**，以及**开发一个能调用运维工具的 AI Agent**。前者需要保留任务拆解、代码审查和测试记录；后者需要接入真实模型后实际演示。

当前完整功能、阈值和操作步骤见 [功能使用清单](docs/FEATURE_GUIDE.md)。

WorkBuddy 已通过 [MCP 接入](docs/WORKBUDDY_SETUP.md) 调用真实虚拟机取证工具；用户确认收到指标和证据编号，本机审计也记录了主机、容器、Nginx 日志与 HTTP 四类成功调用。配置见 `deploy/workbuddy-mcp.json`。AI 分析位于 WorkBuddy 对话中，网页自动诊断模式独立；WorkBuddy 参与的故障排障与恢复复查仍待演示。

## 当前交付与验证边界

- 已实现：本地演示服务、网页、结构化日志与指标、事件去重、SQLite 审计、人工确认预案、恢复验证。
- 已实现：真实虚拟机 CPU、内存、根分区、运行时间与项目容器状态采集；读取真实 Nginx 日志和 HTTP 状态；确认后启动同一 Nginx 容器并验证恢复。
- 已实现：兼容 Chat Completions 工具调用格式的模型适配器，按服务提供 2–4 个只读取证工具、最多 5 轮模型请求和 6 次工具调用。
- 已提供：Docker Compose、Prometheus 告警规则、Alertmanager Webhook、Shell 演示脚本、自动评估脚本。
- 已实现：飞书自定义机器人告警/监控恢复卡片、签名、通知去重、SQLite 发送队列、失败重试和页面测试入口。用户已反馈测试消息发送成功；真实告警与恢复群消息的完整验收仍待确认。创建与配置方法见 [飞书告警配置](docs/FEISHU_SETUP.md)。
- 本次已验证：Linux 上 52 项测试全部通过，含 14 项飞书测试与 8 项 MCP 测试；Windows 51 项通过、1 项 Linux 套接字测试跳过。真实 Nginx 告警链路已跑通，用户已确认飞书测试消息送达；真实告警与恢复群消息的完整验收仍待确认。
- 本次完整服务评估：离线模式下两类故障各 2 次，共 4 次分类与恢复通过，正常服务采样通过；实测报告位于 `reports/evaluation.json`。这是固定实验样本的流程验证。
- **网页默认 `replay` 是固定规则基线，没有调用模型；网页的 `llm` 模式才通过模型 API 诊断。** WorkBuddy 使用独立的 MCP 路径调用工具，已由用户反馈和本机审计确认。
- 已在 VMware 的 Rocky Linux 10.2 中部署五个容器和一个 systemd 主机采集服务，实际跑通 Prometheus → Alertmanager → 取证诊断 → Nginx 启动 → HTTP 验证。网页的模型 API 适配器仍未配置。
- 固定预案包括清除演示故障和启动本项目已停止的 Nginx；主机资源告警、OOM 或容器状态变化转人工处理。

## 访问已部署版本

**本次虚拟机部署已完成。** Windows 可通过已建立的 SSH 转发访问 http://127.0.0.1:18000 ，监控入口与重新连接方法见 [虚拟机部署结果](docs/VMWARE_STATUS.md)。以下命令用于另外启动一份本机演示。

Windows 访问中断时，在本项目目录执行 `.\scripts\start_vm_tunnel.ps1`，会在后台恢复并检查三个 SSH 转发端点。该脚本使用本次部署保存在本机的连接配置与临时密钥。

## 已部署版本：真实虚拟机与 Nginx

刷新平台页面，上方可看到 Linux 虚拟机名称、CPU、内存、根分区、运行时间，以及五个项目容器的真实状态。

1. 点击“停止项目 Nginx（实验）”，实际停止该项目的 Nginx 容器。
2. 点击“排查 Nginx”立即取证，或等待监控自动生成 `NginxStopped` 事件。
3. 检查四类证据：主机指标、容器状态、真实日志、HTTP 探测。
4. 点击“确认启动 Nginx 并验证”，应恢复为容器运行、HTTP 正常，事件 `RESOLVED`。

主机 CPU >80%、内存 >90%、根分区 >85% 持续 60 秒时触发资源告警。此类告警只做取证与人工处理，不执行清理磁盘或终止进程等操作。CPU 是主机 `/proc/stat` 的约 1 秒差值；内存使用率基于 `MemAvailable`，不等于简单的“非空闲内存”。

首次部署真实主机扩展时，在 Linux VM 的 `/root/opsagent-lab` 执行：

```bash
bash scripts/install_vm_host.sh
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab up -d --build --wait
```

采集器运行在虚拟机宿主系统，通过带令牌的专用 Unix 套接字向应用提供固定接口。应用容器不挂载 Docker socket；采集器仅能对带本项目与服务标签的既有 `nginx-web` 容器执行固定启动/停止动作。专用 token 存在虚拟机配置中，不返回给网页或模型。

## 本机 Python 演示

以下本机 Python 演示不启用主机采集，页面会明确显示“未配置采集”。

要求 Python 3.11+。在项目根目录执行：

```bash
python scripts/run_local.py
```

打开 http://127.0.0.1:8000 。默认操作令牌为 `local-ops-token`，网页不填写时使用该演示值。

1. 点击“注入 HTTP 503”或“注入延迟”。
2. 点击“采样并触发诊断”，等待 `AWAITING_APPROVAL`。
3. 检查诊断的 `mode`、证据 E1/E2/E3、推荐动作与审计记录。
4. 点击“确认清除注入故障并验证”，应进入 `RESOLVED`。
5. 如果进入 `NEEDS_REVIEW`，可重新取证；人工复位后，点击“人工处理后验证关闭”。

Ctrl+C 停止两个服务。SQLite 存在 `data/incidents.db`，重启保留历史。被中断的调查或执行会转人工检查，不自动重复执行预案。

直接启动两个进程也可以：`python -m opsagent.demo` 和 `python -m opsagent.server`。

## 接入真实模型

复制 `.env.example` 为 `.env`，填写：

```dotenv
AGENT_MODE=llm
LLM_BASE_URL=https://你的服务商地址/v1
LLM_API_KEY=你的API密钥
LLM_MODEL=支持tools工具调用的模型名称
```

`LLM_BASE_URL` 应包含服务商要求的基础路径，程序会在其后拼接 `/chat/completions`。模型和服务商必须支持这一接口格式及 `tools`。重启服务后，网页显示“LLM Agent · 真实模型”。

模型会收到所选服务的告警、采集指标和日志证据。密钥只在服务端读取，不写入网页和审计。模型接口出错、工具越界、证据不全、输出不合法时，事件转 `NEEDS_REVIEW`，不会悄悄切回规则模式。

本地启动脚本读取 `.env`；直接 `python -m ...` 和评估脚本只读取进程环境变量。`.env` 已被 Git 忽略。

## Docker 与真实告警链路

也可以整套运行在 VMware 的 Linux 虚拟机中，Windows 通过 SSH 转发访问；具体步骤见 [VMware 部署说明](docs/VMWARE_DEPLOY.md)。

安装并启动 Docker 后：

```bash
docker compose config
docker compose up --build -d
docker compose ps
```

访问平台 :8000、演示服务 :8001、Prometheus :9090、Alertmanager :9093，所有宿主机端口仅绑定 `127.0.0.1`。停止时执行 `docker compose down`，保留事件数据卷。

```mermaid
flowchart LR
    D[演示服务与故障注入] --> P[Prometheus]
    P --> A[Alertmanager]
    A --> I[告警接入与事件去重]
    I --> G[Agent 或离线基线]
    G --> T[指标 / 日志 / 健康工具]
    T --> G
    G --> H[人工审阅诊断与证据]
    H --> R[固定实验预案]
    R --> V[新业务请求验证]
    V --> S[SQLite 审计与事件状态]
```

Compose 启动时演示服务持续生成低频请求。注入故障后不点击“采样并触发诊断”，等待 Prometheus 采集、规则持续 10 秒和 Alertmanager 分组等待，观察 `source=alertmanager` 的事件。通常需要几十秒，具体以监控页面为准。

默认 Webhook 令牌在 `monitoring/webhook-token` 中。修改 `OPS_TOKEN` 时，同步修改此文件并重启 Alertmanager。它是本地实验凭据。

**两条指标路径不要混淆：** Prometheus 使用 30 秒 rate 窗口，延迟规则使用平均耗时；Agent 工具直接读取演示服务最近 5 次业务请求的错误率和采样 p95。后者用于小规模实验，不能当作生产 SLI。手动采样会发出 5 次真实 HTTP 请求，无需等待 Prometheus。

## Agent、状态和预案边界

- 服务白名单为 `demo-api`、`vm-host`、`nginx-web`。工具按服务限定；Agent 不能执行 Shell 或选择任意 URL。
- 诊断必须引用实际证据 ID。Nginx 启动预案需要主机、容器、日志、HTTP 四类证据，容器必须属于本项目、已停止且没有 OOM 记录；自然语言根因判断仍需人工审核。
- 同一服务、同一告警名的未关闭事件会合并。不同告警名可以生成不同事件。
- 确认时原子领取执行权，避免同一事件并发重复执行；证据超过 5 分钟时要求重新调查。
- 执行前重新采样。故障类型变化转人工；故障已自行消失则记录后直接关闭，不执行预案。
- 执行后检查 3 次新的业务请求与进程健康。`/health` 正常不等于业务已恢复。
- Alertmanager 的 `resolved` 通知不会直接关闭事件；业务恢复需要单独验证。

主要状态：`NEW → INVESTIGATING → AWAITING_APPROVAL → EXECUTING → VERIFYING → RESOLVED`。异常分支为 `NEEDS_REVIEW` 或 `VERIFY_FAILED`。

## 测试与可复现评估

```bash
python -m unittest discover -s tests -v
```

服务运行时，在另一个终端执行：

```bash
python scripts/evaluate.py --runs 2 --output reports/evaluation.json
```

脚本会自动注入两种故障、等待诊断、**自动确认本地实验预案**、验证恢复，再检查正常服务。修改过令牌时，需要先给当前终端设置 `OPS_TOKEN`。脚本开始前应关闭同类未完成事件。

Docker 监控链路可另外执行 `python scripts/verify_alertmanager.py`：它只注入 503 并等待真实 Alertmanager Webhook，不调用手动检测接口。本次虚拟机验收已通过，结果在 `reports/vm-alertmanager.json`；两类故障的虚拟机验收在 `reports/vm-replay.json`。

真实 Nginx 验收：`python3 scripts/verify_alertmanager.py --scenario nginx --output reports/vm-nginx.json`。它会停止本项目 Nginx，等待真实告警，并自动确认该实验的启动预案。本次已通过，约 23.3 秒；这是监控与恢复流程耗时，没有人工 MTTR 对照，也没有使用真实模型。最终主机数据、五个容器与网页恢复核对记录在 `reports/vm-host.json`。

报告包含模式、实际模型诊断是否成功产生、故障分类准确率、恢复成功率、诊断耗时和实验闭环耗时。样本来自两种固定故障，样本量很小。没有人工排障对照，不能由此宣称 MTTR 降低或真实根因准确率提升。分别在 `replay` 与 `llm` 模式运行，并保留失败样本，才能讨论模型是否带来额外收益。

## 代码与学习入口

| 文件 | 作用 |
| --- | --- |
| `opsagent/agent.py` | 模型适配、工具循环、预算和诊断校验 |
| `opsagent/service.py` | 事件编排、恢复前检查、执行与验证 |
| `opsagent/store.py` | SQLite 状态、去重和审计 |
| `opsagent/demo.py` | 可控故障、请求指标、结构化日志 |
| `opsagent/host_agent.py` | Linux 主机数据、项目容器、固定 Nginx 预案 |
| `opsagent/host_client.py` | 带令牌的 Unix 套接字客户端 |
| `compose.vm.yaml` / `deploy/` | 真实 VM 的 Nginx 与 systemd 采集服务 |
| `opsagent/server.py` | 本地 HTTP API 与网页入口 |
| `monitoring/` | Prometheus 和 Alertmanager 配置 |
| `tests/test_workflow.py` | 故障闭环与失败路径测试 |
| `tests/test_host.py` | 主机采样、Nginx 启动、OOM 与认证边界测试 |

一周安排见 [七天计划](docs/SEVEN_DAY_PLAN.md)，开发过程记录见 [AI 协作记录](docs/AI_WORKFLOW.md)，简历与面试准备见 [面试说明](docs/INTERVIEW.md)。

这是本地实验的工程起点。采用 Python 标准库降低第一周的环境成本；HTTP 服务、日志存储、认证与任务队列均未按生产规模设计。

