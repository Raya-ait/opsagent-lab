# 当前验证记录

日期：2026-11-30（Asia/Shanghai）。环境：Windows、Python 3.13。此记录描述实际执行情况，不代表生产效果。

| 检查 | 结果与范围 |
| --- | --- |
| `python -m unittest discover -s tests -v` | 16 项通过，包含真实本地 HTTP 请求、SQLite 并发去重与恢复失败分支 |
| `python scripts/run_local.py` | 两个独立 Python 服务启动，网页可访问 |
| 本地网页操作 | 离线模式的 503 注入、诊断证据、人工确认与事件关闭实际跑通；浏览器未记录 JavaScript error |
| `python scripts/evaluate.py --runs 2 --output reports/evaluation.json` | 4/4 固定故障分类符合预期，4/4 恢复验证通过，正常服务采样通过；模式为 replay |
| 网页脚本语法 | Node.js 语法检查通过 |
| 真实外部模型 | 尚未联调；单元测试使用测试替身验证工具调用循环，不能算真实模型效果 |
| Docker / Prometheus / Alertmanager | 已在 Rocky Linux 虚拟机中实际部署并通过真实告警链路验收，详见下节 |
| GitHub Actions | 已提供工作流，尚未在远端运行 |

评估的诊断耗时包含手动采样：本次 503 约 0.27–0.30 秒，延迟故障约 4.04–4.26 秒。实验预案自动确认后的完整周期约 0.34–0.45 秒与 6.53–6.72 秒。它们取决于本机和注入延迟，不包含真人审核，也不是生产 MTTR。

后续联调完成后，保留原始结果，再补充模式、模型名称、参数、样本数、失败案例和环境差异。

## VMware 实际部署验收

同日追加验证：Rocky Linux 10.2、Python 3.12.13、Docker 29.10.0、Compose 5.8.0，SELinux 保持 Enforcing。部署目录 `/root/opsagent-lab`，运行模式 `replay`。

- 虚拟机上的 16 项测试全部通过。
- 四个容器正常运行，平台和演示服务通过 Docker 健康检查。
- Windows 通过 SSH 转发可访问平台、Prometheus、Alertmanager；虚拟机页面未记录 JavaScript error。
- 实际注入 503，Prometheus 采集、规则触发、Alertmanager Webhook、取证诊断和恢复验证完整通过；事件来源为 `alertmanager`，最终 `RESOLVED`。本次实验约 24.1 秒，包含监控等待，预案由验收脚本自动确认。
- 在实际容器上另验收 503 与延迟场景各 1 次，2/2 分类符合预期、2/2 恢复通过，正常服务采样通过。
- 原始报告为 `reports/vm-alertmanager.json` 与 `reports/vm-replay.json`。以上均为离线规则基线结果，真实模型仍未联调。

具体访问与管理命令见 [虚拟机部署结果](VMWARE_STATUS.md)。

## 真实主机与 Nginx 扩展验收

2026-11-30：Windows 30 项测试中 29 项通过、1 项 Linux 套接字集成测试跳过；Rocky Linux 上 30 项全部通过。新增测试覆盖 CPU 差值、可用内存、项目标签、容器环境变量过滤、Unix 认证、OOM 转人工、并发确认、无效启动与实际 HTTP 验证。

- 实际采集进程为虚拟机的 `opsagent-host.service`，读取主机 `/proc`、根文件系统和本项目 Docker 状态。
- 页面显示 `rocky10-docker`、4 个逻辑核、约 7.5 GiB 总内存、根分区与五个项目容器。数据每 5 秒刷新。
- `demo-api` 与 `vm-host` 两个 Prometheus target 均为 up。
- 真实 Nginx 停止 → Alertmanager 事件 → 四类证据 → 启动同一容器 → 连续 HTTP 验证通过，报告 `reports/vm-nginx.json`，实验自动确认周期约 23.3 秒。
- 网页停止、排查、人工确认启动与事件关闭也实际走通，当前 Nginx 运行且 HTTP 正常。
- OOM、资源压力等失败边界使用可控测试验证；未通过耗尽真实虚拟机资源进行破坏性验证。真实模型按用户选择稍后配置。
- 宿主 SELinux 为 Enforcing；该 Docker daemon 报告的安全选项为 seccomp 和 cgroupns，没有启用 Docker SELinux 标签隔离。本次未验证开启该隔离后的跨域 Unix 连接。

## 飞书监控告警功能

2026-12-01：新增 14 项飞书测试通过，Linux 全套 44 项通过。覆盖独立 Node.js 签名向量、真实本地 HTTP 模拟接收器、告警/监控恢复、Webhook 去重与提醒间隔、业务错误码、退避重试、重启续发、发送租约、过时告警取消、HTTP 鉴权，以及 resolved 通知不关闭业务事件。

平台容器已更新，网页包含飞书面板，通知状态 API 可访问。默认配置不发送；飞书 URL 和签名只从环境变量读取。机器人需由用户创建并配置，尚未通过真实群测试，未将模拟 HTTP 接收测试当成飞书送达证明。

## WorkBuddy MCP 客户端验收

2026-12-01：Linux 全套 52 项测试通过，最终的 MCP 审计隔离修正另经 8 项 MCP 测试通过；Windows 全套 51 项通过、1 项 Linux 套接字测试跳过。真实 VM 的平台状态、主机、容器、Nginx 日志、HTTP 和事件列表六项只读检查通过。

用户随后在 WorkBuddy 中完成配置，并确认收到真实虚拟机指标和证据编号。本机审计在初始检查之后记录到以下四类成功调用（北京时间 2026-12-01 19:51:49–19:51:58）：

| 工具 | 证据编号 |
| --- | --- |
| `get_host_metrics` | `MCP-252a242369d14c1d` |
| `get_container_status` | `MCP-ee32c412ae364ede` |
| `get_nginx_logs` | `MCP-586392fc423d4a6f` |
| `check_nginx_health` | `MCP-bf5a03db3021427c` |

确认依据为用户反馈与本机 MCP 审计，记录于 `reports/vm-workbuddy-mcp.json`；没有读取 WorkBuddy 私有会话或凭证。模型名称、分析内容正确率和 WorkBuddy 参与的故障排障/恢复复查尚未验收。网页仍为 `replay`，未将外部客户端接通算作网页自动模型诊断接通。
