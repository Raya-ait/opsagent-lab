# 在 VMware Linux 虚拟机中部署

现有版本可以整套部署到 VMware 中的 Linux 虚拟机，不需要 VMware API 或嵌套虚拟化：Docker Engine 直接使用 Linux 虚拟机的内核。Windows 上负责开发与浏览器访问，虚拟机运行演示服务、平台、Prometheus 与 Alertmanager。

这表示“平台部署在虚拟机”。若希望 Agent 直接排查虚拟机的 CPU、磁盘、systemd 或其他容器，还需要增加对应的采集工具；现有三个工具只读取演示服务的 HTTP 接口。

## 1. 确认虚拟机环境

建议先使用已有的 Linux 虚拟机，实验资源可从 2 核、4 GB 内存、20 GB 可用磁盘开始，实际需求取决于镜像和数据。Windows 到虚拟机的 SSH 需要连通。

在虚拟机终端查看：

```bash
cat /etc/os-release
ip -br addr
docker version
docker compose version
```

IP 选择 VMware 虚拟网卡的地址，而不是 `lo` 或 Docker 网桥地址。NAT 通常适合宿主机访问与虚拟机联网；桥接也可使用。仅主机模式默认没有直接联网能力，拉取镜像与请求外部模型前需要另行配置网络。具体以 SSH 是否连通为准。

在 Windows PowerShell 验证，替换为实际用户名和 IP：

```powershell
ssh 用户名@虚拟机IP
```

如果 Docker 或 SSH 尚未安装，先按虚拟机的发行版配置，再进行以下步骤。

## 2. 传输项目

在 Windows 项目目录执行下面的打包命令。归档只包含源码、配置与文档，不包含本地 `.env`、事件数据库或评估报告。`tar --exclude` 排除 Python 缓存。

```powershell
tar --exclude=__pycache__ -czf opsagent-vm.tar.gz Dockerfile compose.yaml compose.vm.yaml .dockerignore .env.example opsagent monitoring nginx deploy scripts tests README.md docs
scp .\opsagent-vm.tar.gz 用户名@虚拟机IP:~/
```

在虚拟机中创建一个独立目录并解压：

```bash
mkdir -p ~/opsagent-lab
tar -xzf ~/opsagent-vm.tar.gz -C ~/opsagent-lab
cd ~/opsagent-lab
cp .env.example .env
```

如果已经存在 `.env`，保留现有配置，不要重复覆盖。默认先采用 `AGENT_MODE=replay`，完成连通性验证后再配置真实模型。

## 3. 启动与检查

```bash
docker compose config --quiet
docker compose up --build -d
docker compose ps
curl --fail http://127.0.0.1:8000/health
```

使用 `config --quiet` 检查配置，避免在屏幕输出完整展开后的模型密钥。首次启动需要虚拟机能拉取镜像。服务地址、端口与数据卷不需要为 VMware 修改。

Rocky Linux / RHEL 启用 SELinux 时，配置文件挂载需要容器可访问的标签。Compose 已为监控配置添加 `:ro,Z`，由 Docker 为这些项目文件设置专用容器标签，无需关闭 SELinux。

如果 Docker Hub 无法连接，可在项目 `.env` 中单独指定 `PYTHON_IMAGE`、`PROMETHEUS_IMAGE`、`ALERTMANAGER_IMAGE`。例如监控组件可以使用官方 `quay.io/prometheus/prometheus:v3.2.1` 与 `quay.io/prometheus/alertmanager:v0.28.1`。Python 基础镜像应选择你能访问的镜像来源，并记录实际摘要；无需修改 Docker 全局镜像源。

如启动失败：

```bash
docker compose logs --tail 80 opsagent demo-api prometheus alertmanager
```

Compose 默认将端口发布到**虚拟机自己的 `127.0.0.1`**，所以直接在 Windows 访问 `http://虚拟机IP:8000` 不会连通。下一步通过 SSH 转发访问，无需修改端口绑定。

## 4. Windows 浏览器访问

在 Windows PowerShell 新开终端，替换用户名与 IP，并保持此终端运行：

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:8000 -L 127.0.0.1:19090:127.0.0.1:9090 -L 127.0.0.1:19093:127.0.0.1:9093 用户名@虚拟机IP
```

| Windows 访问地址 | 虚拟机中的目标 |
| --- | --- |
| http://127.0.0.1:18000 | OpsAgent 平台 :8000 |
| http://127.0.0.1:19090 | Prometheus :9090 |
| http://127.0.0.1:19093 | Alertmanager :9093 |

使用 18000 避免与 Windows 上已启动的本地演示 :8000 冲突。SSH 终端 Ctrl+C 会停止转发，虚拟机中的容器继续运行。转发命令需要 Windows 安装 OpenSSH 客户端。

## 5. 验收

1. 在 Windows 的 :18000 页面确认模式为离线规则基线。
2. 注入 503，不点击手动检测，观察 Prometheus target、告警和 `source=alertmanager` 的事件。告警需等待采集窗口与持续时间。
3. 在页面查看证据，确认实验恢复预案，观察新的业务请求验证。
4. 在虚拟机中运行自动测试与评估。测试脚本需要 Python 3.11+；Docker 镜像已自带 Python，可直接借用平台容器：

```bash
docker compose exec opsagent python --version
```

若虚拟机已装 Python 3.11+，在项目目录执行：

```bash
python3 -m unittest discover -s tests -v
python3 scripts/evaluate.py --runs 2 --output reports/vm-replay.json
```

修改过令牌时，先在当前终端设置对应的 `OPS_TOKEN`。评估应在没有同类未关闭事件时执行。评估脚本会自动确认本地实验预案。

5. 在虚拟机 `.env` 配置模型，重建对应服务，再运行一份独立的模型评估：

```bash
docker compose up -d opsagent
```

修改环境变量后，Compose 会按新配置重新创建平台容器。模型请求由虚拟机内的容器发出，因此容器需要能访问服务商。`LLM_BASE_URL` 中的 `127.0.0.1` 指容器本身，不能用它指代 Windows 上的模型服务。

停止实验：`docker compose down`，事件数据卷保留。

## 启用已实现的主机与 Nginx 扩展

在 `/root/opsagent-lab` 执行：

```bash
bash scripts/install_vm_host.sh
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab up -d --build --wait
```

这会启用本项目的 systemd 主机采集服务和第五个容器 `nginx-web`，以专用 Unix 套接字连接平台。当前 VMware 环境已完成该步骤，操作与验收见 [部署结果](VMWARE_STATUS.md)。

## 后续：扩展到其他主机或服务

如果选择“平台在 Windows，目标在虚拟机”，可以增加 SSH 采集适配器，以固定命令提供主机负载、磁盘、指定服务状态与日志。接入真实服务之前，还应替换当前清除故障开关的实验预案，并补上服务身份、告警映射及新的恢复验证。

当前已经接入这台虚拟机的主机指标与本项目 Nginx。若需要接入其他机器，可另外实现 SSH 采集适配器，并保留目标白名单、证据校验与独立恢复验证。
