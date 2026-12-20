# llama-infer-stack

在一张消费级 GPU 上把开源大模型部署成「**一键部署 + 双协议网关 + 可视化控制台**」的本地推理服务栈。

当前实例：**Qwen4-35B-A3B**（35B MoE / A3B 激活，GGUF UD-Q4_K_XL 量化）跑在 **RTX 4090D 48G** 上，支持最高 **1M 级上下文**、图片理解、工具调用，7×24 常驻。

![控制台面板](docs/img/panel-monitor.png)

## 架构

```
客户端 (Claude Code / OpenAI SDK / 任意工具)
        │  Anthropic 协议 + OpenAI 协议（共用一把 Key）
        ▼
LiteLLM 网关 :4000  ──鉴权 / 协议转换 / 模型别名 / 请求记录回调
        │
        ▼
llama-server :18080（仅 127.0.0.1，独立内部 Key）
        │
        ▼
Qwen4-35B-A3B GGUF + mmproj 视觉模块
        ▲
        │ 监控/调参/启停
控制台面板 :3080 (FastAPI + 原生 HTML/JS，无外网依赖)
```

- 全部组件**无需 sudo**：装在 `/data/qwen4`，用 `systemd --user` 常驻（`loginctl enable-linger`，不登录也运行、重启自启、崩溃自动拉起）。
- 对外只暴露网关 :4000 与面板 :3080；推理进程只听本机回环，带独立内部 Key。
- 启动包装按**空闲显存自动选档**：显存充足走长上下文档，不足自动落到兜底小档；长档启动 30 秒内失败会自动回退，避免崩溃-重启循环。

## 功能一览

### 一键部署（`deploy_qwen4.sh`）
7 步完成：环境预检（显存/磁盘/CUDA/端口）→ venv + 依赖 → 编译 llama.cpp（CUDA, sm_89）→ 下载模型（魔搭优先，HF 镜像兜底，sha256 校验）→ 生成密钥与网关配置 → 写入 systemd --user 服务 → 启动验证并输出客户端接入信息。

### 控制台面板（`panel/`）
- **监控总览**：解码/预填充速度、GPU 利用率、显存、温度、功耗、CPU、系统内存、累计请求与 Token；实时曲线（2 秒采样）；上下文与槽位占用（环形图）；最近请求列表（点击弹详情）。
- **请求记录**：全部历史分页浏览，按状态筛选、关键字搜索；详情含 Token 明细、TTFT、速度、消息数、内容预览与原始 JSON。
- **Token 统计**：今日/昨日/近 7·30 天/累计；堆叠柱、24 小时分布、组成环形图、模型分布、Top 消耗请求。
- **参数配置**：每槽上下文（最高 1M）、并发槽位、KV cache 精度（q8_0 / q8_0+q4_0 / q4_0 / f16）、engram 位置、思考模式/强度/预算、默认最大输出；带**显存预估与安全线校验**（超限拒绝保存），「保存并重启」一步生效；支持情景预设一键填参。
- **运行日志**：llama-server / 面板后端 / 网关三种日志，自动刷新。

### 网关（LiteLLM）
- OpenAI 兼容 + Anthropic 协议（`/v1/messages` 含 SSE 流式），一把 Key 全端通用。
- 内置 `claude-sonnet-4-5` 等别名，兼容硬编码 Claude 模型名的客户端。
- 自定义回调 `qwen4_logger.py`：每请求落 `logs/requests.jsonl`（用量/耗时/缓存命中/思考 tokens/内容预览），并做 reasoning_effort 兼容映射（`none→off`、`minimal→low`、`medium→high`、`max→xhigh`）。
- 可用环境变量 `QWEN4_REQ_PREVIEW=0` 关闭对话内容预览（只记用量）。

## 仓库结构

```
├── deploy_qwen4.sh        # 一键部署脚本（幂等，可重跑）
├── panel/
│   ├── app.py             # 控制台后端（FastAPI）
│   ├── index.html         # 控制台前端（单页，原生 HTML/JS）
│   └── qwen4_logger.py    # 网关自定义回调（请求记录）
├── docs/
│   ├── docs-deploy.md     # 部署说明：运维速查、参数细节、踩坑记录
│   ├── docs-handover.md   # 交接主文档：完整流程、架构、验证清单
│   └── img/               # 面板实拍图
└── README.md
```

## 快速开始（服务器端）

> 前置：Ubuntu 22.04、NVIDIA 驱动已装、CUDA 12+、可出外网、`/data` 可写、磁盘 ≥ 60GB 空闲。

```bash
bash deploy_qwen4.sh
# 可选环境变量：
#   QUANT=UD-Q4_K_XL   量化档位
#   CTX_SIZE=524288    总上下文
#   PARALLEL=1         并发槽位
```

部署完成后脚本会打印：面板地址、网关 Base URL、API Key 与两种客户端的接入命令。

## 客户端接入

**OpenAI 兼容**（任意 SDK / 工具）：
Base URL `http://<SERVER>:4000/v1`，API Key 用部署时生成的 Key（存于服务器 `/data/qwen4/env`），模型 `qwen4-35b-a3b`。

**Claude Code**（Anthropic 协议）：
```bash
export ANTHROPIC_BASE_URL='http://<SERVER>:4000'
export ANTHROPIC_AUTH_TOKEN='<你的 Key>'
export ANTHROPIC_MODEL=qwen4-35b-a3b
export ANTHROPIC_SMALL_FAST_MODEL=qwen4-35b-a3b
claude
```

## 安全说明

- 本仓库**不包含任何密钥**：所有 Key 在部署时随机生成，只存于服务器 `/data/qwen4/env`（600 权限）。
- 文档中的 `<SERVER_IP>` / `<USER>` / `<LITELLM_MASTER_KEY>` 等均为占位符。
- 面板与网关默认监听 `0.0.0.0`，仅靠内网边界保护；**对外网暴露前必须加反代/鉴权/TLS**。

## 许可

代码部分以 [MIT](LICENSE) 发布；模型权重（Qwen4-35B-A3B GGUF）遵循其上游许可（Apache-2.0），本仓库不分发模型文件。