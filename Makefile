# OpsAgent Lab 常用命令
#
# 虚拟机（完整功能）用 make，本机（无主机采集）用 make local。
# 运行 `make` 或 `make help` 查看全部命令。

# compose.vm.yaml 是本项目的虚拟机扩展层（主机采集 socket、采集令牌、Nginx 容器）。
# 它存在时必须叠加，否则主机监控与 Nginx 探测会静默失效。
COMPOSE_FILES = $(shell test -f compose.vm.yaml && echo "-f compose.yaml -f compose.vm.yaml" || echo "-f compose.yaml")
COMPOSE = docker compose $(COMPOSE_FILES) -p opsagent-lab

# 平台端口：虚拟机内是 8000，通过 SSH 隧道访问时是 18000。
PORT ?= 8000

.PHONY: help up build down restart ps logs logs-demo test health local clean

help:
	@echo "OpsAgent Lab 常用命令"
	@echo ""
	@echo "  部署（虚拟机）"
	@echo "    make up        完整重建并启动（改代码后用这个）"
	@echo "    make build     只重建镜像，不启动容器"
	@echo "    make down      停止并移除容器（保留数据卷）"
	@echo "    make restart   重启平台容器（改了 .env 用这个）"
	@echo ""
	@echo "  观察"
	@echo "    make ps        查看容器状态"
	@echo "    make logs      跟踪平台日志"
	@echo "    make logs-demo 跟踪演示服务日志"
	@echo "    make health    检查平台健康状态"
	@echo ""
	@echo "  验证"
	@echo "    make test      运行全部单元测试"
	@echo "    make local     本机模式启动（无主机采集、无 Nginx 探测）"
	@echo ""
	@echo "  提示：通过 SSH 隧道访问时用 make health PORT=18000"

up:
	$(COMPOSE) up -d --build

build:
	$(COMPOSE) build

down:
	$(COMPOSE) down

restart:
	$(COMPOSE) restart opsagent

ps:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs -f --tail=50 opsagent

logs-demo:
	$(COMPOSE) logs -f --tail=50 demo-api

test:
	python -m unittest discover -s tests

health:
	@curl -s -m 5 "http://127.0.0.1:$(PORT)/health" || echo "平台未响应，检查容器状态：make ps"

local:
	python scripts/run_local.py
