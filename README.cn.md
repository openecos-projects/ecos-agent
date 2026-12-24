# ecos-agent

[English](README.md) · [本地自动调参](docs/local-tuning.cn.md) · [工具清单](docs/mcp-tools.md) · [安全边界](SECURITY.md) · [迁移指南](docs/migration-from-ecc.md)

`ecos-agent` 为 OpenECOS 工程和 ECC 云服务提供无界面的 MCP 入口。可以在
IDE 中读取 RTL、检查时序报告、派生候选工作区并比较结果，再由用户确认是否采纳。
运行时只需要 Python 3.11 及以上版本的标准库。本地执行主要支持 Linux。
后端实现、前端检查、仿真各自调用独立安装的命令行工具。

## 安装与自检

在源码仓库中可以直接运行以下命令。把工程路径换成可信的本地目录。

```bash
uv sync --locked
uv run ecos-agent doctor
uv run ecos-agent probe --json
uv run ecos-agent config claude-code --mode local --project /path/to/project
```

正式发布后可按环境选择安装方式。前两条命令需要 PyPI 上已有对应版本，
也可以用 pip 安装本地 wheel。使用发布包前请核对 SHA256SUMS。

```bash
uvx ecos-agent@0.1.0 --version
python3 -m pip install ecos-agent==0.1.0
python3 -I /opt/ecos/ecos-agent.pyz --version
nix run github:openecos-projects/ecos-agent -- --version
```

没有合适 Python 的 Linux x86_64（glibc >= 2.34）主机可解压完整的 onedir 包，保留
`_internal` 目录并执行 `ecos-agent/ecos-agent`。需要在 IDE 中长期使用或后台调参时，
请把程序放到持久目录中，避免引用 AppImage 的临时挂载点。

## 启动和配置

```bash
ecos-agent mcp --mode local --project /path/to/project --policy read-only
ecos-agent mcp --mode local --project /path/to/project --policy candidate --ecc-bin /opt/ecc/bin/ecc
ecos-agent mcp --mode cloud --cloud-url https://factory.openecos.com/eda --token-env ECC_API_TOKEN
ecos-agent mcp --probe-tools
```

stdio 启动后等待客户端写入 JSON-RPC 请求。先发送 `initialize` 再调用
`tools/list`。协议名固定为 `ecc-mcp`，兼容命令 `ecc-mcp` 直接接收上述 mcp 参数。
也可以运行 `python3 -m ecos_agent mcp`。在终端可用以下命令确认握手。

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}' | ecos-agent mcp
```

建议先调用 `ecc_capabilities` 和 `ecc_project_info`，使用返回的准确工作区 ID。
如果结果带有 `truncated`，请缩小范围后重读。文件编辑前先取得完整文件的
`contentSha256`，以 `baseSha256` 提交变更并先预览。缺少 ECC 时仍可查看源文件、
检查 VCD、使用已安装的独立 RTL 工具或连接云端。

## Studio 与 Web 接入

Studio 主进程解析启动路径，调用 `probe --json` 核对 `schemaVersion`、
`contractMajor` 和 `contractDigest`，按需设置 `ECOS_ECC_BIN`、`ECOS_FE_CLI` 和
`ECOS_SLANG`。内部注册键继续使用 `ecc`，保持原有权限规则。桌面长任务由
`ecos-ai-runner` 负责。参见 [Studio 接入](docs/integration-ecos-studio.md)。

Web 优先直连服务端的 HTTP MCP。将令牌写入客户端的安全存储或环境变量，
配置输出只引用变量名。公开注册键为 `ecos-ecc`，Codex 使用 `ecos_ecc`。

```bash
ecos-agent config codex --mode cloud --transport http --cloud-url https://factory.openecos.com/eda
ecos-agent config cursor --mode cloud --transport stdio --cloud-url https://factory.openecos.com/eda
ecos-agent config claude-code --mode local --project /path/to/project
```

参见 [Web 契约同步](docs/integration-ecc-web.md) 和 [ECC-FE 扩展](docs/integration-ecc-fe.md)。

## 架构与权限

```mermaid
flowchart LR
  Client[Studio 或 IDE] --> CLI[命令行与装配]
  CLI --> MCP[协议与工具注册]
  Contract[契约 v1] --> MCP
  Contract --> Books[手册与提示词]
  Books --> MCP
  MCP --> Guard[参数校验与策略]
  Guard --> Local[本地适配器]
  Guard --> Cloud[云端 REST]
  Guard --> Sessions[有界会话]
  Sessions --> Local
  Local --> Runtime[文件保护与子进程]
  Runtime --> Engines[ECC / ECC-FE / RTL 工具]
  Cloud --> Web[ECC Web]
  Client -->|HTTP MCP| Web
```

契约 v1.2.0 提供 31 个核心工具、2 个可选工具和 9 份手册。默认策略为
`read-only`。隔离试验使用 `candidate`，写源文件和采纳参数需要
`workspace-write`。宿主策略和云端令牌权限可进一步收紧权限。工程中的
`.ecc_agent_tuning/` 保存调参回执，`.ecc-agent-sim/` 保存仿真证据。
外部仿真器可以执行工程输入，处理不可信 RTL 时请采用容器隔离、资源限制和
只读 PDK 挂载。详见[安全策略](docs/security-policy.md)。

## 本地自动调参

先用 `ecc_project_info` 获取基线工作区 ID，再以 `candidate` 策略调用
`ecc_tune_session`，指定目标、候选数量和时间预算。默认的 `balanced` 模式下，
基线已达标就不会创建候选。核对 `stopReason` 和 `bestGoalSatisfied` 后再评审候选。
[本地调参指南](docs/local-tuning.cn.md)介绍了 ICS55 v2 核心利用率策略、
断线后找回会话的方法和采纳前的预览步骤。

## 开发与验证

```bash
uv run ruff format --check src tests scripts
uv run ruff check src tests scripts
uv run basedpyright
uv run pytest
uv run ecos-agent contract check
uv run ecos-agent contract export --output /path/to/snapshot.json
uv build
python3 scripts/build_zipapp.py
uv run pyinstaller packaging/ecos-agent.spec
tar -C dist -czf dist/ecos-agent-linux-x86_64.tar.gz ecos-agent
python3 scripts/build_release.py
(cd dist && sha256sum --check SHA256SUMS)
```

真实集成测试通过 `ECOS_TEST_ECC_BIN` 和 `ECOS_TEST_FE_CLI` 指定程序。
安装 slang、Verilator、Icarus 后可以运行对应的 RTL 用例。契约修改请遵循
[单源维护流程](contracts/README.md)。另见[版本兼容表](docs/compatibility.md)、
[代码来源](docs/provenance.md)和 [Apache-2.0 许可证](LICENSE)。
