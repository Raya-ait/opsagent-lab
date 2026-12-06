# VMware 部署结果与日常使用

## 当前运行位置

| 项目 | 实际配置 |
| --- | --- |
| 虚拟机 | `192.168.159.143` |
| 系统 | Rocky Linux 10.2，SELinux Enforcing |
| 部署目录 | `/root/opsagent-lab` |
| Docker / Compose | 29.10.0 / 5.8.0 |
| Compose 项目名 | `opsagent-lab` |
| 容器 | opsagent、demo-api、prometheus、alertmanager、nginx-web |
| 宿主采集 | `opsagent-host.service`，带令牌的项目专用 Unix 套接字 |
| 当前诊断模式 | `replay`，离线规则基线 |

## Windows 访问入口

本次已建立 SSH 端口转发，并实际验证下列三个地址：

- 平台：http://127.0.0.1:18000
- Prometheus：http://127.0.0.1:19090
- Alertmanager：http://127.0.0.1:19093

平台操作令牌为 `.env` 中的 `OPS_TOKEN`，本次使用演示值 `local-ops-token`。页面不填时采用此默认值。

如果页面无法打开，先在 Windows 的项目目录运行重连脚本：

```powershell
.\scripts\start_vm_tunnel.ps1
```

脚本使用本机保存的项目专用密钥，独立启动隐藏的 SSH 进程，验证三个服务后返回；关闭启动它的 PowerShell 窗口不影响这个后台进程。进程信息与错误日志分别保存在本机 `data/vm-tunnel-process.json`、`data/vm-tunnel.stderr.log`。虚拟机关闭或网络中断后，需要重新连接；脚本不安装开机任务。

若临时密钥已到期，可以使用平常的 SSH 密码登录，执行下面命令并保留该终端：

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:8000 -L 127.0.0.1:19090:127.0.0.1:9090 -L 127.0.0.1:19093:127.0.0.1:9093 root@192.168.159.143
```

这个命令可以使用你平常的 SSH 密码登录。本次自动部署另用了本项目的临时密钥，经用户续期后，新登录授权到期时间为北京时间 **2026-12-02 18:16:51**；到期不停止虚拟机中的容器，也不影响你平常的登录方式。

宿主机和虚拟机之间的 SSH 流量经过 VMware 网卡，Windows 来源地址是 `192.168.159.1`。项目端口只发布到虚拟机自身的 `127.0.0.1`，当前没有开放直接通过 `http://192.168.159.143:8000` 访问。

## 运行与管理

在虚拟机 root 终端执行：

```bash
cd /root/opsagent-lab
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab ps
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab logs --tail 80 opsagent nginx-web
systemctl status opsagent-host.service --no-pager
```

停止：`docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab down`，保留事件数据卷。重新启动：`docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab up -d`。主机采集服务已启用开机启动；停止它可执行 `systemctl stop opsagent-host.service`。

模型配置位于虚拟机 `/root/opsagent-lab/.env`。填好 `AGENT_MODE=llm`、`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 后，执行 `docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab up -d opsagent` 重新创建平台容器，再验证真实模型工具调用。本次按用户选择暂不配置模型。

## 已完成的验收

- 52 项 Linux 测试通过，含 14 项飞书测试与 8 项 MCP 测试，命令：`python3 -m unittest discover -s tests -v`。
- 五个容器正常运行，主机采集服务 active。
- Prometheus target 为 up，三个 Windows 访问入口正常。
- 真实告警链路通过：`python3 scripts/verify_alertmanager.py`，报告为 `reports/vm-alertmanager.json`。
- 两类故障各验收 1 次通过：`python3 scripts/evaluate.py --runs 1 --output reports/vm-replay.json`。
- Nginx 自动监控告警、取证与同一容器恢复通过，报告 `reports/vm-nginx.json`；网页的停止、排查和确认启动也已走通。
- 最终主机验收报告为 `reports/vm-host.json`，确认页面内存、CPU 核数与根分区容量和虚拟机系统一致。
- 本次 Nginx 验收事件均已关闭。原有演示事件保留，不在升级中自动清除。

## 新版页面如何使用

飞书告警接入与机器人创建步骤见 [飞书配置说明](FEISHU_SETUP.md)。默认不发送；填写虚拟机 `.env` 后更新平台容器，并在页面点击“发送一条飞书测试消息”验证。

刷新平台页面，先看“虚拟机实时状态”与“项目容器”。“停止项目 Nginx（实验）”会实际停止 Nginx；“排查 Nginx”会读取主机指标、容器状态、日志和 HTTP 证据。事件等待确认后，点击“确认启动 Nginx 并验证”。同样可以只停止服务，等待 Prometheus / Alertmanager 自动触发告警。

Nginx 在虚拟机内的地址为 `http://127.0.0.1:8081/health`。当前 Windows SSH 转发不包含这个端口，平台已经代为进行 HTTP 探测。

实际使用的镜像配置只写入该项目的 `.env`：Python 和 Prometheus 使用本机原有镜像来源同域的华为云代理，并记录了摘要；Alertmanager 使用 Prometheus 官方 Quay 镜像。SELinux 配置挂载使用 `:ro,Z`。更完整的流程见 [部署步骤](VMWARE_DEPLOY.md)。

WorkBuddy 已通过 [MCP 接入](WORKBUDDY_SETUP.md) 读取真实虚拟机指标、容器、Nginx 日志与 HTTP 状态；用户反馈与本机调用审计已确认首次客户端调用。AI 分析位于 WorkBuddy，网页的模型 API 仍待配置。尚未测量模型诊断效果，也未验收 WorkBuddy 参与的完整故障排障与恢复复查。
