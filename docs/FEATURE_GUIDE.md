# 功能清单与使用方法

状态更新：2026-12-06。真实主机、Nginx、监控、飞书与 WorkBuddy 的虚拟机验收记录来自此前实际操作；本清单没有重新检查当天虚拟机是否在线。新增 demo-api 业务 404 功能已完成本地实现和 5 项测试，尚未部署至虚拟机，Prometheus / Alertmanager 的真实 404 触发链路待验收。

## 入口

| 服务 | Windows 地址 | 用途 |
| --- | --- | --- |
| OpsAgent 平台 | http://127.0.0.1:18000 | 状态查看、故障实验、诊断证据、人工确认、飞书记录 |
| Prometheus | http://127.0.0.1:19090 | 指标查询、采集目标和告警规则 |
| Alertmanager | http://127.0.0.1:19093 | 当前告警、分组和通知路由 |

平台操作令牌使用虚拟机 `.env` 的 `OPS_TOKEN`，实验默认值为 `local-ops-token`。服务运行在 `192.168.159.143` 的 Linux VM，Windows 地址通过 SSH 转发访问。

WorkBuddy 可通过 [只读 MCP 接入](WORKBUDDY_SETUP.md) 实时查询主机、容器、Nginx 日志与健康状态，在对话中生成 AI 分析。网页的 `AGENT_MODE` 与这条接法独立，配置和验收方法见上述文档。

## 监控功能与阈值

| 功能 | 数据来源与使用方式 | 告警条件 |
| --- | --- | --- |
| CPU 使用率 | 平台上方实时卡片；宿主 `/proc/stat` 约 1 秒差值 | >80%，持续 60 秒 |
| 内存使用率 | 平台实时卡片；使用 `MemAvailable` 计算 | >90%，持续 60 秒 |
| 根分区容量 | 平台实时卡片；实际 Linux 根分区 `/` | >85%，持续 60 秒 |
| 主机运行时间 | 平台实时卡片，单位小时 | 仅展示，未设置告警 |
| 项目容器 | 状态表展示 running/exited、退出码和 OOM | 其他容器只展示；Nginx 有专门告警 |
| Nginx 容器停止 | 实际读取本项目 Docker 容器状态 | 停止持续 10 秒 |
| Nginx HTTP 异常 | 实际请求 `/health` | 容器仍运行但 HTTP 失败，持续 10 秒 |
| 主机采集异常 | 检查已启用采集器是否提供主机数据 | 不可用持续 30 秒 |
| 演示应用错误率 | Prometheus 30 秒 rate 窗口 | HTTP 5xx 比例 >20%，持续 10 秒 |
| 演示应用延迟 | Prometheus 30 秒窗口的平均请求耗时 | >600 ms，持续 10 秒 |
| 演示应用采集不可达 | Prometheus 的 demo-api target | up=0，持续 10 秒 |
| 业务 404 占比（本地新增） | 仅 demo-api `/work`，状态码 Counter；排除健康检查、管理接口及其他路径 | 30 秒内 404 占比 >20%，窗口内至少 20 次请求，持续 10 秒；真实规则触发待验收 |

页面和 Prometheus 每 5 秒刷新/采集；还需要规则评估、Alertmanager 初始分组等待约 5 秒和网络发送，因此触发时间不会恰好等于表中的持续时间。

当前只监控虚拟机根分区；磁盘读写 IOPS、SMART、inode 和其他挂载点尚未接入。CPU、内存、磁盘告警进入人工排查，没有自动清理磁盘或终止进程。

## 操作功能

| 功能 | 如何使用 |
| --- | --- |
| Nginx 实验 | 点击“停止项目 Nginx（实验）”，会真实停止本项目的容器 |
| Nginx 立即诊断 | 点击“排查 Nginx”，查看主机指标、容器状态、真实日志、HTTP 探测四类证据 |
| Nginx 恢复预案 | 事件等待确认后点击“确认启动 Nginx 并验证”；只启动本项目已停止且无 OOM 记录的容器 |
| 503 注入 | “应用故障演示”里点击“注入 HTTP 503”，再采样诊断或等待真实监控 |
| 延迟注入 | 点击“注入延迟”，再采样诊断或等待监控；实际演示延迟约 800 ms |
| 业务 404 注入（本地新增） | 点击“注入业务 HTTP 404”，手动采样进入 `NEEDS_REVIEW`；复位实验后再验证关闭，不提供自动恢复预案 |
| 应用恢复预案 | 查看证据后点击“确认清除注入故障并验证” |
| 手动复位 | “实验复位”清除应用故障；“手动启动 Nginx”启动真实 Nginx。之后可对事件执行“人工处理后验证关闭” |
| 重新调查 | 点击“重新取证诊断”，刷新证据；恢复审批所用证据超过 5 分钟时需要此操作 |
| 飞书测试 | 在飞书通知区点击“发送一条飞书测试消息”，该操作会向配置的群发送测试卡片 |
| 飞书记录 | 查看等待发送、发送中、等待重试、已送达、发送失败和已取消状态 |
| 飞书失败重试 | 修正机器人配置后，对失败记录点击“重试”；过时的已恢复告警不能重发 |
| 事件记录 | 点击事件列表，查看诊断、证据编号、执行前检查、预案和恢复探测时间线 |
| 告警去重 | 同一服务、同一告警名的未关闭事件自动合并 |
| 重复确认控制 | 同一事件通过原子状态领取执行权，并发点击不会重复执行同一预案 |
| 中断处理 | 平台重启时，正在调查/执行的事件转人工检查，不自动重跑预案 |

飞书持续告警默认每 600 秒最多提醒一次；暂时网络或服务错误最多发送 5 次。飞书的绿色“监控恢复”来自 Prometheus，业务是否已经恢复仍以平台的探测结果为准。

## 建议先练习的三个流程

### 真实 Nginx 排障

停止项目 Nginx → 等待飞书告警或点击排查 → 查看四类证据 → 确认启动预案 → 检查连续三次 HTTP 成功与事件 RESOLVED → 等待飞书监控恢复。

### 演示应用错误

注入 HTTP 503 → 采样并触发诊断 → 查看错误率与结构化日志 → 确认清除故障并验证 → 检查业务请求恢复正常。

### 演示应用延迟

注入延迟 → 手动采样立即诊断，或等待监控窗口积累 → 查看耗时证据 → 确认恢复。手动诊断使用最近 5 次请求的采样 p95，Prometheus 告警使用 30 秒窗口的平均耗时，两者含义不同。

## Prometheus 查询示例

打开 Prometheus，将下面任一表达式输入查询框：

```promql
ops_host_cpu_percent
ops_host_memory_used_percent
ops_host_disk_used_percent
ops_host_uptime_seconds
ops_nginx_running
ops_nginx_http_up
ops_host_collection_success
```

通过 Targets 页面查看 `demo-api` 与 `vm-host` 是否 up，通过告警页面查看规则的 inactive/pending/firing 状态。Alertmanager 主要用于查看当前告警；本项目的固定恢复预案从 OpsAgent 平台操作。

## 自动化验证

在虚拟机项目目录执行：

```bash
cd /root/opsagent-lab
python3 -m unittest discover -s tests -v
```

以下命令会真实注入故障并自动确认实验预案，应在没有同类未关闭事件时运行：

```bash
python3 scripts/evaluate.py --runs 1 --output reports/evaluation.json
python3 scripts/verify_alertmanager.py --scenario nginx --output reports/vm-nginx.json
```

启用了飞书时，这些故障也可能触发群告警。修改过操作令牌，需要在当前终端设置对应的 `OPS_TOKEN`。报告记录实验结果，没有真人排障对照，不作为生产 MTTR 改善证明。

## 连接中断

在 Windows 本项目目录运行 `./scripts/start_vm_tunnel.ps1`，恢复后台 SSH 转发。临时密钥到期后的密码连接方式见 [虚拟机说明](VMWARE_STATUS.md)。

## 目前的 AI 能力状态

网页自动诊断仍使用 `replay` 离线规则。独立的 WorkBuddy MCP 接入已成功，用户确认收到真实虚拟机指标和证据编号，本机审计也确认四类取证工具调用。WorkBuddy 的分析位于客户端，尚未写回网页事件，WorkBuddy 参与的完整 Nginx 排障与恢复复查仍待验收。网页的 Chat Completions 模型 API 适配器已实现、测试替身通过，但尚未配置真实模型。

MCP 共提供 7 个只读工具：

| 工具 | 能力 |
| --- | --- |
| `get_platform_status` | 查询平台配置、采集器是否启用及网页诊断模式 |
| `get_host_metrics` | 查询真实 Linux 主机 CPU、内存、根分区、运行时间 |
| `get_container_status` | 查询项目容器状态、退出码与 OOM |
| `get_nginx_logs` | 新读取最近 30 行真实 Nginx 容器日志 |
| `check_nginx_health` | 从虚拟机内发起一次真实 Nginx HTTP 探测 |
| `list_incidents` | 查询最近最多 50 个事件摘要 |
| `get_incident` | 按事件 ID 读取历史诊断、证据与审计 |

MCP 没有执行 Shell、容器启停或批准预案的工具。网页模型适配器的 5 轮请求 / 6 次工具调用限制不控制外部 WorkBuddy 会话。

用户已经反馈飞书测试消息发送成功；真实告警与恢复两类群消息仍需要完整确认。操作与签名设置见 [飞书说明](FEISHU_SETUP.md)。

## 事件、权限与部署能力

- SQLite 保存事件、诊断、证据、状态变更、恢复验证与飞书通知发送队列；重启保留数据。
- 以服务和告警名合并未关闭事件，原子领取同一事件的执行权，证据超过 5 分钟要求重新取证。
- 网页 POST API 使用操作令牌；宿主采集器使用独立令牌与 Unix 套接字。应用不挂载 Docker socket。
- 固定 Nginx 预案只操作具有本项目标签的既有容器；OOM 与不符合条件的状态转人工。
- Docker Compose 部署 5 个容器，systemd 管理真实主机采集器，Windows 使用 SSH 转发访问；提供重连脚本。
- Nginx 日志作为独立诊断证据读取，当前没有 Nginx 日志转 Prometheus 状态码指标的采集器；Nginx 与 demo-api 是两个独立实验服务。

## 测试与学习实验

2026-12-06：Windows 完整运行 57 项 Python 测试，其中 56 项通过，1 项 Linux 套接字测试跳过。此前 Linux 已验收 52 项；新增 404 的 5 项尚未在虚拟机运行。新增页面脚本的 Node.js 语法检查通过。

- `scripts/evaluate.py`：重复验证 503 与延迟分类、实验恢复与业务请求，生成 JSON 报告。
- `scripts/verify_alertmanager.py`：支持 demo、nginx 和新增 not-found 场景；not-found 的完整监控链路仍待运行验收。
- `scripts/predict_change.py`：先保存预测，在隔离源码副本中把手动 5xx 阈值从 20% 改为 80%，用 5 次真实本地 HTTP 请求验证 40% 错误率会漏报；原文件保持不变。本次已通过。
- `monitoring/alerts_test.yml`：提供 404 的持续时间、低流量、20% 边界与零流量规则用例；promtool 尚未运行。
- `scripts/verify_training_pipeline.py`：提供独立本地 Prometheus / Alertmanager / 临时 SQLite 实验入口，需要先准备监控可执行文件；当前尚未跑通验收。
