# Qwen4-35B-A3B 本地部署与交接文档

| 项 | 内容 |
|---|---|
| 文档日期 | 2026-12-20（初始交接 00:22；13:45 更新：修复启动失败、重标定显存口径、新增 MTP 开关与自动回退、新大屏截图） |
| 部署目标机器 | `<SERVER_IP>`（hostname `<HOSTNAME>`），Ubuntu 22.04.5 LTS，内网 |
| 登录账号 | `<USER>`（免密 SSH 已配置；`sudo` 需要密码，本次部署**全程未用 sudo**） |
| 交付人 | WorkBuddy（远程 SSH 直接完成部署、验证与面板开发） |
| 配套文档 | `部署说明.md`：日常运维、参数细节与踩坑的速查手册；本文为**完整的流程与交接主文档** |

> 阅读顺序建议：先看第一~二节建立全貌 → 要**重装/复刻**看第六节 → 要**接手运维**看第七~十节 → 要**改可视化**看第八节。
>
> **脱敏说明**：本文为交接/分享版本，已做隐私脱敏——`<SERVER_IP>` = 服务器内网地址，`<HOSTNAME>` = 主机名，`<USER>` = 部署账号（`/home/<USER>` 为其主目录），`<OTHER_USER>` = 同机另一账号，`<LITELLM_MASTER_KEY>` / `<LLAMA_INTERNAL_KEY>` = 密钥占位符。真实值只保存在服务器登录信息与 `/data/qwen4/env`（600 权限）中，本文不出现明文；代码块中的占位符请替换为真实值后再执行。

---

## 一、背景与需求

原始诉求：

1. 服务器配一张 **RTX 4090D 48G**（魔改 48G 版，系统识别 49140 MiB），想跑当时最新的开源模型 **Qwen4-35B-A3B**（2026-12-04 发布，Apache-2.0）。
2. 仅本人使用，但会出现**多路并发**请求；**上下文 300K–500K 起步，最高希望到 1M**（对标 DeepSeek-V4-Flash / GPT-6.3 Astra 的 1M 级窗口）。
3. 需要**图片理解**（视频暂缓，后续以抽帧方式补）。
4. 要一把 **API Key + 接口**，能直接接 **Claude Code**（Anthropic 协议）和 **WorkBuddy**（OpenAI 兼容协议）。
5. 7×24 常驻、服务器不关机、内网访问。
6. 需要一个**本地化的可视化控制台**：监控（对标主流本地推理面板：GPU/显存/吞吐/温度/功耗/请求记录/上下文）+ 可调参数（上下文、并发、KV 精度、思考强度等）+ 启停服务。

---

## 二、最终交付一览（现在有什么）

### 2.1 访问入口（均在 <SERVER_IP> 内网）

| 入口 | 地址 | 用途 |
|---|---|---|
| 控制台面板 | **http://<SERVER_IP>:3080** | 浏览器打开，监控 + 调参 + 启停 + 日志（中文，无外网依赖） |
| OpenAI 兼容网关 | **http://<SERVER_IP>:4000/v1** | WorkBuddy / 任意 OpenAI SDK；模型名 `qwen4-35b-a3b` |
| Anthropic 协议网关 | **http://<SERVER_IP>:4000** | Claude Code，走 `/v1/messages`（含 SSE 流式） |
| API Key（两套共用） | `<LITELLM_MASTER_KEY>`（占位符） | 真实值从服务器 `/data/qwen4/env` 的 `LITELLM_MASTER_KEY` 读取；本文不写明文，请勿把真实值写回文档 |
| 模型别名 | `qwen4-35b-a3b`；`claude-sonnet-4-5`、`claude-sonnet-4-5-20250929`、`claude-haiku-4-5` | 后三个自动映射到同一模型，兼容硬编码 Claude 模型名的客户端 |

**Claude Code**：

```bash
# 先把占位符替换为真实值：<SERVER_IP> 为服务器内网 IP；<LITELLM_MASTER_KEY> 取自服务器 /data/qwen4/env
export ANTHROPIC_BASE_URL='http://<SERVER_IP>:4000'
export ANTHROPIC_AUTH_TOKEN='<LITELLM_MASTER_KEY>'
export ANTHROPIC_MODEL=qwen4-35b-a3b
export ANTHROPIC_SMALL_FAST_MODEL=qwen4-35b-a3b
claude
```

**WorkBuddy**：自定义模型（OpenAI 兼容）→ Base URL `http://<SERVER_IP>:4000/v1`、上面同一把 Key、模型名 `qwen4-35b-a3b`。

### 2.2 运行中的服务（systemd --user，均已 enable，崩溃自动重启，开机/重新登录自启）

| 服务 | 作用 | 监听 | 日志 |
|---|---|---|---|
| `qwen4-llama` | llama.cpp 的 `llama-server`，真正加载模型推理 | `127.0.0.1:18080`（仅本机） | `/data/qwen4/logs/llama.log` |
| `qwen4-gateway` | LiteLLM 网关：鉴权、协议转换（OpenAI + Anthropic）、模型别名、请求回调记录 | `0.0.0.0:4000` | `journalctl --user -u qwen4-gateway -f` |
| `qwen4-panel` | 控制台后端（FastAPI + uvicorn），并托管单页前端 | `0.0.0.0:3080` | `/data/qwen4/logs/panel.log` |

### 2.3 数据与文件（全部在 `/data/qwen4`，约 37 GB；`/data` 剩余 3.3 TB）

| 路径 | 内容 |
|---|---|
| `llama.cpp/` | llama.cpp 源码与编译产物 `build/bin/llama-server` |
| `models/UD-Q4_K_XL/` | 模型两个分片：`...00001-of-00002.gguf`（24.72 GB，主干）与 `...00002-of-00002.gguf`（11.52 GB，含 engram 表） |
| `models/mmproj-BF16.gguf` | 视觉编码器（0.90 GB） |
| `venv/` | Python 3.13 虚拟环境（cmake、huggingface_hub、modelscope、litellm[proxy] 等） |
| `env` | 两把密钥（600 权限）：`LLAMA_INTERNAL_KEY`、`LITELLM_MASTER_KEY` |
| `serve.conf` | 面板可改的运行参数（见 6.4） |
| `start_llama.sh` | 启动包装：读 `serve.conf` + 探测空闲显存 → 选长档/兜底小档 → exec llama-server |
| `litellm/config.yaml` | 网关模型映射、别名、`model_info`、回调注册 |
| `litellm/qwen4_logger.py` | LiteLLM 自定义回调，逐条写请求记录 |
| `panel/app.py`、`panel/index.html` | 控制台后端与单文件前端 |
| `deploy_qwen4.sh` / `run.sh` | 一键部署脚本（同一份，后者已去 CRLF） |
| `logs/llama.log` | 启动记录（首行 = 档位）+ 推理日志 |
| `logs/requests.jsonl` | 最近请求记录（JSONL，一次请求一行） |
| `logs/panel.log` | 控制台后端日志 |

### 2.4 当前运行档位（2026-12-20 13:40 更新，重要）

- **现在实际生效：长档 `4 槽 × 320K = 1,310,720`（总 1.25M）**，KV `q8_0`，engram 放 CPU 内存，**MTP 关闭**。实测显存占用 **45,720 MiB（44.6 GiB）/ 48 GiB**，启动约 6 秒恢复健康，并已实测对话成功。
- **为什么关 MTP**：这是 48G 单卡装下 4 槽 × 320K 的唯一可行组合。开 MTP 会再多占约 8 GiB（草稿模型 0.84 + 草稿 KV/索引 ~3.2 + 每槽 1 GiB 计算缓冲），实测 4×320K + MTP 真实需求约 52 GiB，必然启动失败（根因详见第七节 #17）。
- **历史经过（给交接者）**：00:22 时 `<OTHER_USER>` 的 `train.py` 仍占显存，只能跑兜底小档 `2 槽 × 128K`；后来 `train.py` 退出，再点启动时旧默认的 `4×320K + MTP 开` 真实需求超出 48G → llama.cpp 启动即 OOM/abort，systemd 每 5s 重启一次，表现为「关掉后启动不起来」。现已修复：显存估算按实测重标定、新增 MTP 开关、默认改 4×320K 关 MTP、启动包装加入「长档失败自动回退兜底小档」。
- **实测对照**：`1 槽 × 512K + MTP 开` 实测 34,362 MiB 可用（曾临时使用）；`4 槽 × 320K + MTP 关` 实测 45,720 MiB 可用（当前）。其他组合（1×1M 估 43.7 GiB、2×512K 估 45.8 GiB、4×512K q4_0 关 MTP 估 43.8 GiB、4×128K MTP 开 估 41.7 GiB）由同一套实测标定公式推算，尚未逐一实跑；保存前看面板预演数字，>46.5 GiB 会直接拒绝。
- **怎么切档**：面板「参数配置」点情景预设 → 看显存预演 → 「保存并重启模型服务」，约 6–10 秒恢复。若某档启动 30 秒内因显存不足退出，`start_llama.sh` 自动回退到兜底小档并在 `llama.log` 记一行 `start_llama: 长档启动失败…自动回退兜底小档` 与 `(fallback from long)`，不会陷入崩溃重启循环（13:39 实测：坏配置 5 秒崩溃 → 11 秒后短档健康）。
- **看实际档位**：`grep start_llama /data/qwen4/logs/llama.log | tail -1`（或面板左上「当前档位」），`mode=long slots=4 per_slot=327680 total_ctx=1310720 … mtp=0` 即当前状态。

---

## 三、硬件环境与软件基线

| 项 | 实际情况 | 对部署的影响 |
|---|---|---|
| 操作系统 | Ubuntu 22.04.5 LTS，内核 6.8.0-149-generic，x86_64 | 常规 apt/编译环境 |
| GPU | NVIDIA GeForce RTX 4090 D，**49140 MiB**（48G 魔改），驱动 500.178.04 | 显存可用约 47–48 GiB，是所有参数的硬约束 |
| GPU 架构 | Ada（sm_89） | 编译必须 `-DCMAKE_CUDA_ARCHITECTURES=89` |
| CUDA | 运行时 13.0（驱动支持）；**工具链 12.4** 在 `/usr/local/cuda-12.4`；`/usr/bin/nvcc` 是旧的 **11.5（不支持 sm_89，别用）** | 必须显式指定 `/usr/local/cuda-12.4/bin/nvcc` |
| CPU / 内存 | i9-14900KF（24 核）/ 62 GiB，swap 95 GiB 未用 | 编译快；engram 表放内存绰绰有余 |
| 磁盘 | `/` 467G（可用 266G）；`/home` 775G（**仅剩 17G，别放东西**）；`/data` 3.7T（可用 3.3T） | 模型与一切产物都放 `/data/qwen4` |
| 账号权限 | `<USER>`（sudo 需密码、在 docker 组）；`/data` 为 777 | 全程 `systemd --user` + 用户目录配置，**不需要 sudo** |
| Python | conda Python 3.13.2（`/home/<USER>/miniconda3/bin/python3`，可用 venv）；系统 `/usr/bin/python3` 3.10 **缺 ensurepip** | 用 conda 的 Python 建 venv |
| 其他工具 | gcc/g++ 11.4、make、git、docker 29.6（未使用） | 编译 llama.cpp 够用 |
| 网络 | 服务器出口带宽上限约 **15.5 MB/s（~130 Mbps）**；`github.com:443` 连不上；`codeload.github.com` 可用；`huggingface.co` 时断时续；`hf-mirror.com` 会因 egress 限额限流；**`modelscope.cn` 稳定可用**；PyPI 可用 | 源码走 codeload，模型走魔搭，下载约 40 分钟 |

其他备注：`8080` 端口被别的用户进程占用且无 sudo 杀不掉（与本项目无关），所以 llama-server 用 `18080`；`/home/<USER>` 下留有一些早期 conda 环境和无关目录，不要动。

---

## 四、总体架构

```
 Claude Code ──(Anthropic /v1/messages, SSE)──┐
                                              ├─► LiteLLM 网关 :4000 ──► llama-server 127.0.0.1:18080 ──► Qwen4-35B-A3B
 WorkBuddy / 任意 OpenAI 客户端 ──(/v1/chat/completions)┘   (鉴权 · 协议转换 · 别名 · 回调)   (GGUF + mmproj + MTP)        │
                                                                                                                  │
 浏览器 ──► 控制台 qwen4-panel :3080 (FastAPI + 单页 HTML/JS) ──读──► nvidia-smi / /proc / llama /metrics(需内部key)
                                              │                    requests.jsonl / llama.log / serve.conf
                                              └──写──► serve.conf ──► systemctl --user restart qwen4-llama ──► start_llama.sh
                                                        （探测空闲显存自动选长档/兜底小档，再 exec llama-server）
```

要点：

- **外部只暴露 4000 与 3080**；llama-server 只听 `127.0.0.1:18080`，带独立的 `LLAMA_INTERNAL_KEY`，不直接对外。
- 网关只认一把 `LITELLM_MASTER_KEY`；同时兼容 OpenAI 与 Anthropic 两套协议（含流式），便于同一个 key 喂给两类客户端。
- 每次经网关的请求（OpenAI 或 Anthropic、流式或非流式）都会写一行到 `logs/requests.jsonl`，面板的「最近请求 / 累计 Token」就来自这里。
- 所有服务跑在 `<USER>` 的 `systemd --user` 下（`loginctl enable-linger <USER>` 已开，`default.target.wants` 里均已 enable），所以**没登录、机器重启后也会自动起来**，且不依赖 root。
- 配置单一事实来源：`serve.conf`（面板写、`start_llama.sh` 读）；改完重启 `qwen4-llama` 生效。

---

## 五、关键选型与「为什么」（给后来人避免走弯路）

### 5.1 模型事实：别被「35B」骗了

Qwen4-35B-A3B（Qwen4 系列首个开源模型，2026-12-04，Apache-2.0，魔搭/HF 同名 `Qwen/Qwen4-35B-A3B`）：

- 原生多模态（文本 / 图像 / 视频入，文本出）、原生 **1,048,576** 上下文、MoE 35B 总参 / 约 3B 激活（256 专家，路由 8 + 1 共享）、40 层（10 × (3×Gated DeltaNet 线性注意力 → MoE) → 1 × Qwen 稀疏注意力 → MoE）。
- **检查点实际约 57B 参数** = 35B 主干 + **~20B n-gram 嵌入表（engram，挂在第 2 层）** + ~2B MTP 投机解码头。按 35B 估显存会少算近一半：BF16 约 114–119 GB，FP8 约 63 GB，单卡都放不下。
- 思考强度 4 档：**off / low / high（默认）/ xhigh**；官方最大输出：非思考 128K、思考 256K（CoT 上限 256K）；上下文 1M（思考最大输入 983K、非思考 991K）。
- 官方发布时间/技术参数之后如有更新，以魔搭/HF 模型卡为准；本地行为已按 2026-12 版本实测。

### 5.2 为什么是 llama.cpp + 这个 GGUF（唯一现实解）

- 48G 单卡：BF16/FP8 装不下；Q8_K_XL（40.5G）装下也几乎没 KV 空间；量化的现实区间是 Q4~Q6。
- 最终选 **Unsloth 动态量化 GGUF `UD-Q4_K_XL`**（魔搭 `unsloth/Qwen4-35B-A3B-GGUF`）：两个分片共 36.24 GB + 视觉编码器 `mmproj-BF16.gguf` 0.90 GB；相对 BF16 Top-1 一致率约 93%、困惑度约 +3.5%；**它内置对 engram 的友好处理**（普通 4bit 会把 engram 一起压坏，社区实测掉点，必须选 UD-* 这类动态量化）。
- **engram 放 CPU 内存**（`-ot per_layer_token_embd=CPU`）：权重主干约 23.9 GiB 驻显存，省出 ~10.7 GiB；62 GiB 内存足够。这样 GPU 留给 KV cache，是 1M 上下文能落地的关键。
- **KV cache 用 `q8_0`**（`-ctk q8_0 -ctv q8_0`）：主 KV 约 11 KB/token + 稀疏注意力索引器约 2.7 KB/token（合计约 13.3 KB/token，f16 为 24.8 KB/token）；几乎无损。混合注意力（10 层全注意力 + 30 层线性注意力）让 KV 本身就小。面板另提供 `q8_0+q4_0`、`q4_0`、`f16` 可选。
- **MTP 投机解码**（`--spec-type draft-mtp --spec-draft-n-max 2`）：生成约 +25% 加速（接受率实测 ~0.64），但**不是免费的**——实测额外占用：草稿模型 ~0.84 GiB + 草稿 KV/索引器（f16）~2.5 KB/token（1.31M 上下文下 ~3.1 GiB）+ 每槽再 1 GiB 计算缓冲（4 槽共 4 GiB），合计 4 槽 × 320K 时约 **8 GiB**。因此 `serve.conf` 提供 `MTP=1/0` 开关：**4 槽 × 320K 必须关（`MTP=0`）**，单会话 1M / 2×512K 等可开。脚本按 `--help` 自动探测该版本是否带 `--spec-type`。
- 其它 llama-server 参数：`-fa on`（Flash Attention，KV 量化必需）、`--jinja`（聊天模板/工具调用/多模态）、`--metrics`（供面板读吞吐）、`--mmproj mmproj-BF16.gguf`（视觉）。

### 5.3 为什么加一层 LiteLLM 网关

- llama-server 只提供 OpenAI 协议；**Claude Code 要的是 Anthropic 协议（`/v1/messages`，还带 SSE 流式）**。LiteLLM 网关做协议转换 + 统一鉴权（一把 key）+ 模型别名（`claude-sonnet-4-5` 等映射到本地模型）+ `model_info`（对外报告 1M 窗口 / 256K 输出上限 / 支持视觉、工具、推理）+ 自定义回调写请求日志。
- 额外好处：以后想加云端模型做 fallback 或多模型路由，只改网关配置即可，客户端不用动。

### 5.4 为什么不用 vLLM / SGLang

- 它们在 48G 单卡上通常要求 FP8（63 GB 装不下）或额外做 AWQ/Int4 适配；而当前 llama.cpp 路线同时具备：多模态（mmproj）、MTP、engram 可卸载、GGUF 量化、成熟 `llama-server` API + `/metrics`，是 48G 单卡唯一全套齐活的方案。单用户少量并发的场景也用不满 vLLM 的连续批处理优势。

### 5.5 为什么「无 sudo、systemd --user」

- 机器上 `<USER>` 的 sudo 需要密码，无法自动化；`/data` 777 可写、`loginctl enable-linger` 可以普通用户设置（已设）。全部产物放 `/data/qwen4`、服务跑在用户级 systemd，等价于系统服务的常驻/自启/自动重启能力。
- 代价：本机的 `systemctl --user` 有个怪癖——**成功执行也返回退出码 1 且无输出**（systemd 249 环境问题）。所以脚本、面板、文档里全部**不依赖退出码，而是轮询 `is-active` 的输出文本判断状态**（见第七节）。

---

## 六、从零部署流程（给下一位的复刻指南）

> 结论先行：一份 `deploy_qwen4.sh` 就能把中间 1–7 步全干完。下面先给「最短路径」，再逐步解释每步在做什么、为什么，便于排障或手工操作。

### 6.0 最短路径

```bash
# 前提（一次性）：用 <USER> 登录，确保 linger 已开；放好文件
loginctl enable-linger '<USER>'          # 若尚未开启（本机已开）；<USER> 替换为部署账号名
# 把仓库里这些文件放到服务器（例如 scp）：
#   panel/app.py      -> /data/qwen4/panel/app.py
#   panel/index.html  -> /data/qwen4/panel/index.html
#   panel/qwen4_logger.py -> /data/qwen4/litellm/qwen4_logger.py
#   deploy_qwen4.sh   -> /data/qwen4/deploy_qwen4.sh
mkdir -p /data/qwen4/panel /data/qwen4/litellm /data/qwen4/logs
tr -d '\r' < /data/qwen4/deploy_qwen4.sh > /data/qwen4/run.sh
chmod +x /data/qwen4/run.sh
bash -n /data/qwen4/run.sh && echo OK

# 运行前确认：18080/4000/3080 未被占用；空闲显存 ≥ 42 GiB（否则会启用兜底小档）
nvidia-smi --query-gpu=memory.free --format=csv,noheader
ss -ltn | grep -E ':(18080|4000|3080)\b' || echo ports free

# 一键部署（前台跑约 5–10 分钟编译 + 视网速下载；也可放在 systemd-run 里后台跑，见 6.9）
bash /data/qwen4/run.sh
```

脚本结束会打印 API Key、两套协议的 Base URL 与运维命令。**面板文件必须先就位**：脚本不会生成面板代码，它只在检测到 `/data/qwen4/panel/app.py` 时注册并启动 `qwen4-panel`。

### 6.1 第 1 步：环境预检（脚本 step 1/7）

核对 `nvidia-smi`、`/data` 可写与剩余空间（≥60 GB）、`git`/`nvcc`/`g++`/`make`、端口 18080/4000/3080 空闲、并打印当前空闲显存与将采用的档位。**注意**：重跑脚本前必须先停掉三个服务，否则端口被自己占用会中止：

```bash
systemctl --user stop qwen4-llama qwen4-gateway qwen4-panel
```

**CUDA 选择是本机最大的坑**：脚本会自动挑 `/usr/local/cuda-12.4/bin/nvcc`（12.4，支持 sm_89），并在配置时传 `-DCUDAToolkit_ROOT=/usr/local/cuda-12.4`；绝不能落到 `/usr/bin/nvcc`（11.5，直接报 `Unsupported gpu architecture 'compute_89'`）。

### 6.2 第 2 步：Python 虚拟环境（script step 2/7）

- 用 `/home/<USER>/miniconda3/bin/python3`（3.13，自带 ensurepip）建 `/data/qwen4/venv`（系统 3.10 缺 `python3-venv`，建 venv 会失败）。
- 安装：`cmake`（构建 llama.cpp 用）、`huggingface_hub[cli]`（备用下载通道）、`modelscope`（主下载通道）、`litellm[proxy]`（网关，同时带入 fastapi/uvicorn 给面板用）。
- 出现 `huggingface-hub ... does not provide the extra 'cli'` 警告可忽略。
- 全部在 venv 里，不动系统 Python、不动 conda base。

### 6.3 第 3 步：编译 llama.cpp（script step 3/7）

- `github.com:443` 在本机被中断（`GnuTLS recv error`），脚本先尝试 `git clone` 60 秒，失败即改用 **codeload tarball**（`https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/heads/master`）解压到 `/data/qwen4/llama.cpp`。
- CMake 关键参数：`-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 -DCMAKE_CUDA_COMPILER=<nvcc12.4> -DCUDAToolkit_ROOT=/usr/local/cuda-12.4 -DLLAMA_CURL=OFF -DGGML_CCACHE=OFF -DCMAKE_BUILD_TYPE=Release`，目标 `llama-server`（`-j$(nproc)`，约 3–5 分钟，产物 `build/bin/llama-server`）。
- `LLAMA_CURL=OFF` 避免依赖 libcurl 开发包；下载模型不靠 llama-server 自带的 `-hf`。
- 想手工编译时直接看脚本里的这 10 行即可。

### 6.4 第 4 步：模型下载与校验（script step 4/7）

- 通道优先级：**魔搭**（`unsloth/Qwen4-35B-A3B-GGUF`）→ 失败才退回 HF 镜像。本机 `huggingface.co` 时断时续、`hf-mirror.com` 被限流，只有魔搭稳定。
- 需要 3 个文件（约 37 GB），与官方值对账：

| 文件 | 大小（字节） | sha256（= 魔搭/HF 官方 LFS oid） |
|---|---|---|
| `UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf` | 24,719,106,144 | `df7f699db92f4950ec820c89925eb40d912ea6a4c3f0388610b37ffe8a9421e6` |
| `UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf` | 11,520,258,240 | `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4` |
| `mmproj-BF16.gguf` | 902,822,144 | `db3ccef727493272bd338ca87a3e186caaf5fe442118de1c561f7e07ac15a70e` |

- 下载后务必 `sha256sum` 对账（值也能从魔搭 API `.../repo/files?Revision=master&Root=UD-Q4_K_XL` 查到）。
- 出口带宽只有 ~15.5 MB/s，**关掉并发也没用**（并行不增总带宽），全部下完约 40 分钟。
- 本次实测遇到的两个下载坑（已总结在第七节）：curl `--retry` 会把同一 Range 重发并追加导致文件变长；魔搭 CLI 断点续传在长跑中会产生"大小对但内容坏"的分片。**若重下：用简单顺序续传（每个 Range 请求不带 curl 内置重试，按文件实际大小推进起始偏移），最后全量 sha256 校验为准。**

### 6.5 第 5 步：运行参数、启动包装与密钥（script step 5/7）

**`serve.conf`**（面板写入；`start_llama.sh` 读取）：

```ini
CTX_PER_SLOT=327680        # 每槽上下文（最高 1048576）— 当前实测生效值
PARALLEL=4                 # 并发槽位（总上下文 = 两者相乘）— 当前实测生效值
KV_TYPE=q8_0               # q8_0 | q8_0+q4_0 | q4_0 | f16
ENGRAM=cpu                 # cpu：engram 表放内存（省显存，推荐） | gpu
MTP=1                      # MTP 投机解码：1 开 / 0 关（多占约 8 GiB；4×320K 必须 0 — 当前实测生效值 0）
REASONING=auto             # 思考模式：auto | on | off
REASONING_EFFORT=default   # 思考强度：default | low | high | xhigh | off（Qwen4 模板仅接受这些）
REASONING_BUDGET=-1        # 思考 token 预算：-1 不限 | 0 立即结束 | 正整数
MAX_OUTPUT=-1              # 默认最大输出（-n，请求未带 max_tokens 时）：-1 不限 | 正整数
SHORT_CTX_PER_SLOT=131072  # 兜底小档：每槽上下文
SHORT_PARALLEL=2           # 兜底小档：槽位
MIN_FREE_FOR_LONG=42000    # 空闲显存 ≥ 此值（MiB）用长档候选，否则直接用兜底小档
```

> 新装默认是稳妥档 `CTX_PER_SLOT=524288, PARALLEL=1, MTP=1`（1 槽×512K，实测 ~33.5 GiB）；本机当前已被调到 `4×320K, MTP=0`（见 2.4）。

**`start_llama.sh` 的逻辑**（systemd 的 ExecStart 就是它）：

1. `source serve.conf`（各键都有缺省值，新增键无需手工补）；
2. `nvidia-smi` 查空闲显存；
3. 空闲 ≥ `MIN_FREE_FOR_LONG` → 首选**长档**（`-c = CTX_PER_SLOT × PARALLEL`、`-np = PARALLEL`）；否则直接用**兜底小档**（`SHORT_*`）；
4. `build_args` 组装参数数组：`KV_TYPE` → `-ctk/-ctv`；`ENGRAM=cpu` → `-ot per_layer_token_embd=CPU`；`MTP=1` 时才并入 `--spec-type draft-mtp --spec-draft-n-max 2`；附加思考四参数 `-rea / --reasoning-effort / --reasoning-budget / -n`；
5. 写一行 `start_llama: free=… mode=… slots=… per_slot=… total_ctx=… kv=… engram=… mtp=… rea=…`（**面板从这行解析「实际生效档位」**）；
6. **启动 + 30 秒内失败自动回退**：长档以子进程启动并 `wait`；若 30 秒内非零退出（典型是显存不足的 abort/OOM），记 `长档启动失败…自动回退兜底小档` 并用短档参数再 `exec`，同时补写一行 `mode=short … (fallback from long)` 让面板显示真实档位；正常运行时 wrapper 陪跑到服务停止；
7. 传给 llama-server 的参数：`-m <00001分片> --mmproj <mmproj> --alias qwen4-35b-a3b --host 127.0.0.1 --port 18080 --api-key <LLAMA_INTERNAL_KEY> -ngl 999 -fa on --jinja --metrics [-spec…] -c … -np … [KV][ENGRAM][思考参数]`。

> 只有第一个分片（`00001`）传给 `-m`；第二个分片（engram）由 llama.cpp 自动按同目录分片机制加载/卸载。

**`env`**（第一次由脚本用 `openssl rand -hex 16` 生成，600 权限，已存在则不动）：

```
LLAMA_INTERNAL_KEY=sk-internal-…   # llama-server 内部 key，面板读 /metrics 也用它
LITELLM_MASTER_KEY=sk-qwen4-…      # 对外唯一 API Key
```

> 换 key：改这两行 → `systemctl --user restart qwen4-llama qwen4-gateway` → 通知客户端更新 `LITELLM_MASTER_KEY`（并重启面板以刷新 /api/live 里对 llama 的采集）。

### 6.6 第 6 步：网关配置与请求日志回调（script step 5/7 续）

`/data/qwen4/litellm/config.yaml` 要点：

- `model_list`：`qwen4-35b-a3b` + 3 个 `claude-*` 别名，全部指向 `openai/qwen4-35b-a3b`、`api_base=http://127.0.0.1:18080/v1`、`api_key=os.environ/LLAMA_INTERNAL_KEY`；每个都带 `model_info`（主模型 `max_input_tokens=1048576, max_output_tokens=262144`；Claude 别名 `1048576 / 131072`；`supports_vision/function_calling/reasoning=true`）。
- `litellm_settings`：`drop_params: true`（llama-server 不支持的 OpenAI 参数自动丢掉，避免 400）、`request_timeout: 600`、`callbacks: ["qwen4_logger.proxy_handler_instance"]`。
- `general_settings`：`master_key: os.environ/LITELLM_MASTER_KEY`（对外鉴权）。
- `qwen4_logger.py`：继承 LiteLLM `CustomLogger`，在 `async_log_success_event/async_log_failure_event` 里把每次请求的 `ts / status / model / prompt_tokens / completion_tokens / total_tokens / duration_s / ttft_s / stream / call_type / error` 追加写 `logs/requests.jsonl`（用 `response_obj.usage`，取不到时回退 `standard_logging_object`；流式/非流式、OpenAI/Anthropic 均覆盖）。同一回调还实现 `async_pre_call_hook` / `async_pre_call_deployment_hook`，把主流客户端 GPT 风格的推理强度自动映射成 Qwen4 模板认可的档位：`none→off`、`minimal→low`、`medium→high`、`max→xhigh`（覆盖 `reasoning_effort`、`output_config.effort`、`thinking.effort` 字段），避免客户端传 `medium` 等被模板以 400 拒绝（实测 medium/minimal/max/none 及流式均 200）。

### 6.7 第 7 步：控制台部署（script step 6/7 的 `qwen4-panel.service` + 文件）

- 文件：`/data/qwen4/panel/app.py`（FastAPI 后端，端口 3080）、`/data/qwen4/panel/index.html`（单文件前端，无任何外网 CDN 依赖）。
- 服务 unit 关键点：`WorkingDirectory=/data/qwen4/panel`、`EnvironmentFile=/data/qwen4/env`（读密钥，后端调 llama `/metrics` 要带 `LLAMA_INTERNAL_KEY`）、`Environment=XDG_RUNTIME_DIR=/run/user/1001`（执行 `systemctl --user` 需要）、`ExecStart=/data/qwen4/venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 3080`。
- 依赖的包（`fastapi`、`uvicorn`）随 `litellm[proxy]` 已在 venv 中，无需另装。

### 6.8 第 8 步：三个 systemd --user 服务与启动验收（script step 6–7）

unit 文件在 `~/.config/systemd/user/`：`qwen4-llama.service`（ExecStart=`start_llama.sh`，日志 append 到 `llama.log`）、`qwen4-gateway.service`（`litellm --config … --host 0.0.0.0 --port 4000`，`PYTHONPATH=/data/qwen4/litellm`）、`qwen4-panel.service`。均 `Restart=always`、`RestartSec=5`、`LimitNOFILE=65535`、`WantedBy=default.target`。

脚本随后：enable 三个服务 → 重启 llama → 轮询 `/health` 至 200（首次加载约 6–15 秒，最多等 180 秒）→ 重启 gateway → 轮询 `/v1/models` 至 200 → 重启 panel → 轮询 `:3080/` 至 200 → 打印 Key 与连接信息。

**验收清单（本次逐项实测通过，重装后建议照做）**：

1. `systemctl --user is-active qwen4-llama qwen4-gateway qwen4-panel` 三行 `active`；
2. `curl 127.0.0.1:18080/health` → 200；`curl 127.0.0.1:3080/` → 200；
3. `GET :4000/v1/models`（带 `Authorization: Bearer <master key>`）→ 4 个模型且 `max_input_tokens` 为 1048576/262144；
4. 文本对话（OpenAI 格式，经网关）→ 正常回复且 usage 正常；
5. Anthropic 非流式 + **SSE 流式**（`stream:true`，事件序列 `message_start → content_block_start → content_block_delta… → message_stop`）；
6. 视觉：发一张纯红 PNG（`image_url` data URL）问颜色 → 答「红色」；
7. 工具调用：带 `tools` 问北京天气 → 返回 `tool_calls: get_weather(city=北京)`、`finish_reason=tool_calls`；
8. `tail -2 /data/qwen4/logs/requests.jsonl` 有对应记录（OpenAI / Anthropic / 流式都有）；
9. 面板：`GET /api/live` 各字段有值；`POST /api/config/preview` 能预演；`POST /api/config`（apply）后约 6–10 秒恢复健康；`POST /api/service` 启停/重启/停网关均返回 `ok:true`；
10. 浏览器/本机打开 `http://<SERVER_IP>:3080` 出现面板，数据每 2 秒刷新。

### 6.9 后台运行与重跑

- 想在 SSH 断开后继续跑脚本，可借 systemd 临时单元（本次就是这样跑的）：

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
: > /data/qwen4/logs/deploy.log
systemd-run --user --unit=qwen4-deploy --collect \
  --property=StandardOutput=append:/data/qwen4/logs/deploy.log \
  --property=StandardError=append:/data/qwen4/logs/deploy.log \
  /bin/bash /data/qwen4/run.sh
```

- **重跑是幂等的**：已有的 venv、编译产物 `llama-server`、模型文件、`env`、`serve.conf` 都会跳过，只重建 `start_llama.sh`、`config.yaml`、unit 文件并重启服务。重跑前先停三个服务释放端口；重跑不会覆盖 `serve.conf` 里已有的调参（新字段用默认值补齐）。
- 换量化档位：改 `QUANT=UD-Q5_K_XL`（或 `UD-Q6_K`）后重跑；会去魔搭下新目录并切 `-m` 路径（旧档文件保留，注意磁盘）。当前不变建议保持 `UD-Q4_K_XL`。

---

## 七、踩坑与对策记录（重装前务必读）

| # | 现象 | 根因 | 对策（已固化在脚本/面板） |
|---|---|---|---|
| 1 | `python3 -m venv` 报 `ensurepip is not available` | 系统 Python 3.10 没装 `python3.10-venv` | 用 `~/miniconda3/bin/python3`（3.13）建 venv |
| 2 | CMake 报 `nvcc fatal: Unsupported gpu architecture 'compute_89'` | `/usr/bin/nvcc` 是 CUDA **11.5**（不支持 Ada sm_89） | 显式用 `/usr/local/cuda-12.4/bin/nvcc` + `-DCMAKE_CUDA_ARCHITECTURES=89` + `-DCUDAToolkit_ROOT=/usr/local/cuda-12.4` |
| 3 | `git clone github.com` 报 GnuTLS 中断 | 服务器到 github.com:443 不通 | 改用 `codeload.github.com` 的 tar.gz（脚本自动回退） |
| 4 | 从 HF 下载失败/卡住 | huggingface.co 时断时续；hf-mirror 触发 egress 限流 | 模型从**魔搭**下载（`unsloth/Qwen4-35B-A3B-GGUF`）；并做 sha256 对账 |
| 5 | 下载完文件变大/内容坏（大小不对或大小对但 sha 不对） | ① curl 加 `--retry` 时会把同一 Range 重新请求并**追加**多份字节；② 断点续传的偏移在长跑错乱 | 分块顺序续传（curl 不带 `--retry`，每轮按本地文件大小推进 `start+cur`），最后 `sha256sum` 对齐官方 oid 才落盘 |
| 6 | 脚本预检报 `端口 8080 已被占用` | 8080 被其他用户进程占用，无 sudo 无法结束 | llama-server 改用 `18080`；`4000`/`3080` 空闲 |
| 7 | `systemctl --user …` 明明成功、`$?` 却为 1，且无输出 | 本机 systemd 249 的异常行为 | 所有脚本/后端均改判 `is-active` 的**文本输出**，并轮询状态来确认结果；否则在 `set -e` 下会误判失败 |
| 8 | `run.sh` 第一次在 `systemd-run` 里跑到 step 7 就停 | 上一条：`is-active --quiet` 永远非零被当成失败 | 已把 `--quiet` 判断改为比较输出；并给 `restart/daemon-reload/enable` 加 `|| true` |
| 9 | 面板重启/保存参数后返回 `ok:false` 但实际生效 | 同上：提交 `systemctl` 的退出码不可靠 | 面板后端改为「执行动作 → 轮询 `is-active` 文本到目标状态 → 据此返回结果」 |
| 10 | `-c 4 槽 × 320K` 在 24G/48G 上 OOM 或余量太小 | Qwen4「35B」实际含 57B（20B engram + 2B MTP）；KV 也在吃显存 | engram 放 CPU（`-ot per_layer_token_embd=CPU`）；KV 用 `q8_0` 并可降 `q4_0`；面板按公式预估 + 46.5 GiB 安全线拦截 |
| 11 | 想过把 KV 也量化到 4bit | llama.cpp 的 KV 量化档位是独立的（不是权重 4bit）；K 比 V 敏感 | 面板提供 `q8_0 / q8_0+q4_0 / q4_0 / f16` 四档并实测；默认 `q8_0`，要 2M 以上总上下文再上 `q4_0` |
| 12 | 传 `--reasoning-effort medium/max` 启动即报错 | Qwen4 的聊天模板只接受 `xhigh/high/low/off` | 面板只提供 `default/low/high/xhigh/off` 五档（`default` 即模板默认 high） |
| 13 | 其他用户的 `train.py` 长期占用 ~17 GB 显存 | 不是我们的进程，无 sudo 杀不了 | `start_llama.sh` 探测空闲显存 < 42 GiB 自动启用「兜底小档 2×128K」；显存释放后重启自动切长档 |
| 14 | `llama-server /metrics` 取不到（面板显示 0） | 加了 `--api-key` 后 `/metrics` 也要带内部 key，且指标前缀是 `llamacpp:` 不是 `llama_` | 面板后端带 `LLAMA_INTERNAL_KEY` 请求，并按 `llamacpp:` 名称解析 |
| 15 | 面板 `systemctl` 动作在 unit 环境里失败（早期） | 面板 unit 没带 `EnvironmentFile=/data/qwen4/env` 与 `XDG_RUNTIME_DIR` | 已补进 `qwen4-panel.service`，并确认重启面板后正常 |
| 16 | 客户端（OpenAI 风格）传 `reasoning_effort=medium` 被网关返回 400：`reasoning_effort "medium" is not supported by the chat template, supported levels: low, high, xhigh`（大屏"最近请求"里出现多条红色失败） | Qwen4 模板只认 4 档（off/low/high/xhigh），而 WorkBuddy / GPT 风格客户端习惯发 medium/minimal/max | 网关回调加推理强度映射钩子：`none→off`、`minimal→low`、`medium→high`、`max→xhigh`（覆盖 `reasoning_effort` / `output_config.effort` / `thinking.effort`）；实测 medium/minimal/max/none 与流式全部 200 |
| 17 | **13:29 关掉服务后再点启动起不来**：llama-server 5 秒即 `Aborted (core dumped)`，systemd 每 5s 崩溃重启，面板一直显示加载中/已停止 | 旧默认为 `4×320K + MTP 开`。`python train.py` 退出后空闲显存变 48 GiB，启动包装选长档；但真实需求约 **52.4 GiB**：主干 23.3 + 主 KV 13.6 + **稀疏索引器 KV 3.4** + 线性注意力状态 0.27 + 计算缓冲 4.1 + **MTP 草稿模型 0.86 + 草稿 KV/索引 3.2 + 草稿计算缓冲 4.1** + 视觉编码器 0.86。llama.cpp 自己的 fit 投影也有 47.9 GiB，触发 `failed to fit … n_gpu_layers already set to 999, abort`，NaN 后 `cudaMalloc 860.98 MiB failed` → `GGML_ASSERT(buffer)` abort。旧面板估算只算了权重+KV+1.3 GiB，严重低估 | ① 显存估算按实测重标定（计入索引器 KV、MTP 草稿、每槽计算缓冲）；② 新增 `MTP=1/0` 开关（关掉省约 8 GiB）；③ `start_llama.sh` 加「长档 30 秒内失败自动回退兜底小档」，不再崩溃循环；④ 默认/当前配置改为 **4×320K + `MTP=0`**（实测 45,720 MiB，6 秒就绪 ✅）。13:39 用坏配置复测：长档 5s 崩溃 → 自动回退短档 → 11s 后健康 |

---

## 八、可视化控制台（做了什么、能力边界；不涉及实现细节）

### 8.1 定位

一个**完全本地化、零外网依赖**的中文推理控制台，入口 `http://<SERVER_IP>:3080`，单页五页签：**监控总览 / 请求记录 / Token 统计 / 参数配置 / 运行日志**（支持 `?tab=monitor|requests|tokens|config|logs` 直链，日志页可加 `&log=llama|panel|gateway`）。UI 设计参照主流本地推理面板（如 Strata）的信息结构：状态栏 + 指标卡 + 实时曲线 + 资源占用环 + 最近请求表；数据全部来自本机真实采集，不是 mock。

![Qwen4 控制台 · 监控总览大屏（2026-12-20 13:40 实拍）](docs/img/panel-monitor.png)

*图 1：控制台「监控总览」大屏实拍（1560×1500，2026-12-20 13:40 抓拍）。此时已是修复后的最终档「长上下文档 · 4 槽 × 320K · 总 1.25M · KV q8_0 · engram CPU」，显存 44.6 / 48.0 GiB、可用 3.3 GiB。左侧导航与模型信息；右上服务状态与启停按钮；第一排 6 张核心指标卡、第二排 4 张辅助卡；中部近 5 分钟实时曲线；下部「上下文与槽位」与「最近请求」。图中的累计「失败 10 次」是早期客户端传 `reasoning_effort=medium` 被模板拒绝留存的真实记录，该问题已在网关侧修复（见 6.6 与第七节 #16）；近期请求均为「完成」。*

### 8.2 可视化了哪些内容（大屏区块详解）

**大屏区块速览（从上到下、从左到右）**

| 大屏区块 | 展示了什么 | 想让人一眼判断什么 |
|---|---|---|
| 顶部状态条 | 推理服务状态灯（运行中/加载中/已停止）、网关状态灯、时钟 | 服务活着吗、网关通吗 |
| 模型状态栏 | 状态文字 + 当前档位行（长档/小档 · 槽位×每槽 · 总上下文 · KV 精度 · engram 位置）+ 4 个按钮（启动 / 关闭 / 重启 / 重启网关） | 现在跑的是哪个档、要不要切档、出问题在哪重启 |
| 6 张核心指标卡 | 解码 tok/s（瞬时+平均+累计）、预填充 tok/s（瞬时+平均+累计）、GPU 利用率 %、显存 used/total GiB（+进度条）、GPU 温度 °C（+风扇%/SM 频率）、功耗 W（+上限） | 推理快不快、卡热不热、显存余量 |
| 4 张辅助卡 | CPU %、系统内存 used/total GiB、累计请求（含失败数）、累计 Token（提示+输出） | 系统压力、用量规模、失败情况 |
| 实时曲线 | 近 5 分钟 3 条线：GPU 利用率 %（绿）、显存 %（蓝）、解码 tok/s（紫，右轴） | 负载起伏、吞吐与显存随时间变化 |
| 上下文与槽位 | 环形图=槽位占用率；列表=当前档位 / 总上下文 / 每槽 / KV 精度与槽位 / engram 位置 / 提示词缓存命中率 / 处理中·排队 | 并发是否打满、上下文与 KV 配置、缓存是否生效 |
| 最近请求表 | 最近 8 条：时间、状态（完成/失败）、提示 tokens、输出 tokens、速度 tok/s、耗时 s；点击行看详情，「查看全部 →」进请求记录页 | 每条请求的规模、延迟、吞吐与成败 |

**① 监控总览**（更细的字段说明）

- **模型状态栏**：运行中 / 加载中 / 已停止 + 当前档位摘要（长上下文档/兜底小档、槽位数×每槽上下文、总上下文、KV 精度、engram 位置）；操作按钮：**启动模型服务 / 关闭模型服务 / 重启 / 重启网关**；右上角两枚状态灯（推理服务、网关）与当前时钟。
- **6 张核心指标卡**：解码速度（瞬时 tok/s，附平均 tok/s 与累计生成 tokens）、预填充速度（瞬时 tok/s，附平均与累计 prompt tokens）、GPU 利用率（%）、显存占用（已用/总量 GiB + 进度条）、GPU 温度（°C，附风扇%、SM 频率）、功耗（W，附上限）。
- **4 张辅助卡**：CPU 占用（%）、系统内存（已用/总量 GiB，标注 engram 放这里时的用途）、累计请求数（含失败数）、累计 Token（提示+输出）。
- **实时曲线**：近 5 分钟三条线（每 2 秒采样、浏览器内存保留 150 个点）：GPU 利用率 %、显存占用 %、解码 tok/s（右侧 Y 轴自适应）。
- **上下文与槽位**：环形图 = **槽位占用率**（处理中请求数 / 总槽位数）；列表：当前档位、总上下文、每槽上下文、KV cache 精度与槽位数、engram 位置、**提示词缓存命中率**（缓存命中 tokens / 总 prompt tokens，来自服务端计数）、处理中/排队数。
- **最近请求表**（最近 8 条，5 秒刷新）：时间、状态（完成/失败）、提示 tokens、输出 tokens、速度（输出/耗时 tok/s）、耗时（秒）；点击任意行弹出详情，点「查看全部 →」跳到请求记录页。数据来自网关回调写的 `requests.jsonl`，无论 OpenAI/Anthropic/流式都会出现。

**② 参数配置**

- **能力对标卡**：Qwen4-35B-A3B（本地）vs DeepSeek-V4-Flash vs GPT-6.3 Astra 的横向表（上下文窗口、最大输出、思考控制、输入模态、工具调用、结构化输出、缓存等），以及本机支持什么、不支持什么（如视频、音频的现状）。
- **情景预设**（一键填好下面各选择框，仅预演，不落盘不改服务）：**稳妥 1 槽×512K**（≈35.5 GiB）、**单会话 1 槽×1M**（MTP 开，≈43.7 GiB）、**双并发 2 槽×512K**（总 1M，≈45.8 GiB）、**四并发 4 槽×320K**（需关 MTP，≈46.0 GiB，实测 45,720 MiB ✅）、**四并发 4 槽×128K**（MTP 开，≈41.7 GiB）。点选后立即显示总上下文与显存预估、是否落在安全线（>46.5 GiB 标红）。
- **单项可调**：
  - 每槽上下文：64K/128K/256K/320K/384K/512K/768K/**1M**（并支持写入任意 4096 倍数的自定义值）；
  - 并发槽位：1–4（后端可到 8）；
  - KV cache 精度：`q8_0` / `q8_0+q4_0`（K 高精度、V 减半）/ `q4_0` / `f16`；
  - engram 位置：CPU 内存 / GPU；
  - **MTP 投机解码**：开（约 +25% 速度，多占约 8 GiB）/ 关（省约 8 GiB，4 槽×320K 必须关）；
  - 思考模式：auto / on / off；思考强度：default / low / high / xhigh / off；思考预算：不限 / 0 / 8K / 32K / 128K / 256K；默认最大输出：不限 / 32K / 64K / 128K / 256K。
- **显存预估与校验（13:40 起按实测重标定）**：权重 + 主 KV/索引器（总上下文 × 24.8 KB/token × KV 档位系数）+ MTP 草稿（权重 0.84 GiB + 2.5 KB/token，仅 MTP 开时）+ 计算缓冲/循环状态（每槽 1 GiB，MTP 开再 +1 GiB）+ 0.5 GiB 杂项；超过 **46.5 GiB 安全线**直接标红并拒绝保存（并给出可执行调整建议）。任何选择变化都会自动预演（不写配置、不重启）。
- **保存并重启模型服务**：写 `serve.conf` → 重启 `qwen4-llama` → 自动跳回监控页并刷新状态。重启后约 6–10 秒恢复（模型加载中显示「加载中」）。
- 读配置/重载按钮：丢弃页面未保存改动，回到服务端当前 `serve.conf`。

**③ 运行日志**：下拉三选一——`llama-server 日志`（模型加载 / 推理 / CUDA 报错 / 启动与回退记录）、`控制台后端日志（操作记录）`（`panel.log`：面板启动、启停模型/网关、保存配置、重启结果、被拒的配置校验——即“操作流水”，由后端日志器写入；早期为空是因为 uvicorn 只输出 warning 且无操作日志，已修复）、`网关日志（journalctl）`（`journalctl --user -u qwen4-gateway` 最近记录，含每条转发请求与错误）。显示最近 160 行，支持手动刷新、2.5 秒自动刷新与直达参数 `&log=`；下拉下方有一行说明当前日志是什么。

**④ 请求记录（独立页签，2026-12-20 新增）**

- **分页浏览全部历史请求**：每页 10 / 15 / 30 / 50 条可选（默认 15），底部「上一页 / 页码（当前页附近 ±2 页 + 首尾）/ 下一页」与「第 p / P 页」。
- **筛选与搜索**：状态下拉（全部 / 仅成功 / 仅失败）+ 关键字搜索（匹配模型、预览、错误信息、客户端等全部字段，350ms 防抖，重置到第 1 页）；右上角汇总「全部 N 条（成功 x · 失败 y）· 筛选出 M 条」。
- **表格列**：时间（含日期）、状态、模型、提示 / 输出 / 合计 / 缓存 tokens、速度、耗时、流式、调用类型、内容预览（40 字摘要）、「详情」。
- **请求详情弹窗**（点任意行或「详情」，Esc / 点遮罩 / 关闭按钮退出）：22 个字段分三列——时间、状态、模型、模型组/别名、调用类型、请求 ID、提示/输出/合计/缓存命中/思考 tokens、耗时、TTFT、平均生成速度、流式、结束原因、max_tokens、temperature、reasoning_effort、消息条数、客户端 User-Agent、是否有错误；下方依次是错误信息、输入预览（最后一条消息，截断）、思考内容预览、输出预览（截断），以及可展开的原始记录 JSON。
- 旧记录（升级前写入的 49 条左右）没有新增字段，界面如实显示「—」；详情通过「原始记录 JSON」永远能看到该行实际存了什么。

**⑤ Token 统计（独立页签，2026-12-20 新增）**

- **时间维度**：按服务器本地自然日统计；顶部 8 张卡——今日总 Token（并给出较昨日 ±% / 昨日值）、今日请求（成功/失败、昨日请求数）、今日平均每请求（附平均耗时）、历史累计 Token（累计请求/失败）、今日输入（占今日比例、近 7 天输入）、今日输出（同）、今日缓存命中率（命中 tokens / 提示 tokens）、参考云端费用（今日 / 累计，按 Qwen4 云端输入 ¥0.4、输出 ¥2.4 每百万 tokens 估算，仅作对比参考，本地实际只耗电）。
- **图表**：①「每日 Token 趋势」堆叠柱（提示蓝 + 输出绿；近 7 / 14 / 30 天可切换，悬停显示该日提示/输出/合计与请求数）；②「今日各小时分布」24 根堆叠柱（按请求完成时间的小时分桶，悬停同明细）；③「今日 Token 组成」环形图（提示未命中缓存 / 提示缓存命中 / 输出三色 + 图例数值与占比 + 今日提示/输出汇总）；④「模型分布」表（累计：请求、失败、提示、输出、合计、缓存）；⑤「今日消耗最大的请求」Top 8（点击行看详情）。
- 数据范围：`requests.jsonl` 全量（最多最近 20 万行 / 64 MB，超出则只统计尾部）；每次请求新增的 `cached_tokens` 由网关回调从 usage 明细采集，旧记录缺失按 0 计、界面会提示「旧记录未采集缓存命中」。

### 8.3 怎么可视化的（采集 → 计算 → 呈现 → 交互）

整套可视化是「**本机采集 → 后端计算/汇总 → 浏览器渲染 → 反向控制**」的闭环，全部在服务器本机完成，不依赖外网、第三方监控系统或图表库：

**① 采集（5 类来源，各取所长）**

| 数据类别 | 采集方式 | 节奏 |
|---|---|---|
| 硬件状态 | `nvidia-smi --query-gpu=… --format=csv`（一趟拿到名称/利用率/显存/温度/功耗/风扇/频率/显存总量）；`/proc/stat` 差值算 CPU%；`/proc/meminfo` 算内存 | 前端每 2 秒请求 `/api/live`，后端即时采集 |
| 推理指标 | llama-server 的 Prometheus 文本接口 `/metrics`（需带内部 key）：累计生成/提示 tokens、缓存命中 tokens、平均吞吐 gauge、处理中/排队数等 | 同上，每次 `/api/live` 实时读取 |
| 进程/服务状态 | `systemctl --user is-active …` 的**输出文本**（不依赖退出码）+ `:18080/health` | 同上 |
| 业务记录 | LiteLLM 自定义回调（`qwen4_logger.py`）把每次成功/失败请求追加为一行 JSON 到 `requests.jsonl`：用量、缓存/思考 token、耗时、TTFT、结束原因、采样参数、推理强度、消息数、输入/输出/思考预览（截断）、客户端 UA | 写入即时（异步回调约 1–3 秒落盘）；监控页 5 秒刷新、请求记录页进入/刷新时读、Token 统计页进入与 15 秒刷新 |
| 配置与日志 | 读 `serve.conf`；正则解析 `llama.log` 最后一条 `start_llama:` 行得到**实际生效档位**；日志页读 `llama.log`、`panel.log`（面板自身操作日志：启动、启停、保存配置、被拒校验），网关日志走 `journalctl --user -u qwen4-gateway` | 随 `/api/live`（2 秒）或日志页单独刷新（2.5 秒） |
| 请求记录分页/详情 | 后端一次读入并解析 `requests.jsonl`（按文件 mtime+size 缓存），倒序后按状态筛选、全文关键字过滤、切片分页；每行完整字段直接随列表返回，详情弹窗不再发第二次请求 | 进入/刷新请求记录页、筛选/搜索/翻页时请求 `/api/requests?page=&page_size=&status=&q=` |
| Token 统计聚合 | 后端遍历 `requests.jsonl`，按本地自然日分桶（今日/昨日/近 7·30 天/累计）、24 小时分桶（今日）、按模型分组，并算平均每请求、缓存命中率、参考云端费用、今日 Top 8 | 进入 Token 统计页、切换 7/14/30 天、点刷新或 15 秒定时刷新时请求 `/api/tokens?days=` |

**② 计算（从原始读数变成看得懂的指标）**

- **瞬时速度**：两次采样之间 `Δtokens / Δ秒`（解码看生成 tokens，预填充看提示 tokens）；服务器自己维护的平均吞吐直接取 `/metrics` 里的 gauge——瞬时看当前快慢，平均看整体水平。
- **缓存命中率** = `prompt_tokens_cached_total / prompt_tokens_total`（累计口径）。
- **显存预估（2026-12-20 13:40 按实测重标定）** = 权重（主权重 + 视觉模块 + 若 engram 放 GPU 则加 engram 分片）+ **主 KV 与稀疏索引器**（总上下文 × 24.8 KB/token × KV 档位均值系数；q8_0≈0.55、q4_0≈0.30）+ **MTP 草稿**（仅在 MTP 开时：草稿权重 0.84 GiB + 总上下文 × 2.5 KB/token）+ **计算缓冲与循环状态**（每槽 1 GiB；MTP 开时每槽再加 1 GiB）+ 0.5 GiB 杂项；与 **46.5 GiB 安全线**比较。系数来自 13:36–13:38 的 `-lv 4` 内存明细与真实进程占用：该公式对已验证两档的预测（1×512K：35.5 GiB，实际 33.5；4×320K 关 MTP：46.0 GiB，实际 44.6）均略偏保守；而旧公式（只算权重+KV+1.3 GiB）会把 4×320K+MTP 低估为 38.9 GiB，已废弃。
- **当前档位**：不读期望配置，而解析日志里最近一次启动真实使用的 `mode/slots/per_slot/total_ctx`——「面板显示的档位」一定等于「进程实际在跑的档位」。
- **环形图占比**：`处理中请求数 / 槽位总数`（当前数据源没有逐 token 的 KV 占用率指标，所以如实标成「槽位占用」而不是「KV 占用」）。
- **最近请求速度**：`completion_tokens / duration_s`（前端由记录直接算）。
- **累计请求 / Token / 失败数**：对 `requests.jsonl` 全量（尾部最多 20 万行 / 64 MB）逐行求和，结果随文件 mtime 缓存，避免每次 2 秒轮询都重解析。
- **请求详情字段口径**：提示/输出/合计/缓存命中/思考 tokens 来自网关响应的 usage；平均生成速度 = 输出 tokens / 耗时；TTFT 取首个 token 时间 − 请求开始时间（非流式可能为空）；`cached_tokens` 取自 `prompt_tokens_details.cached_tokens`（旧记录缺失显示「—」）。
- **Token 统计口径**：按服务器本地时区自然日切分（今日 = 00:00 起的请求完成时间）；「今日较昨日 %」=（今日总 − 昨日总）/ 昨日总；平均每请求 = 总 tokens / 请求数；缓存命中率 = 命中 tokens / 提示 tokens；参考费用 = 提示 tokens/1e6 × ¥0.4 + 输出 tokens/1e6 × ¥2.4（Qwen4 云端标价，仅对比用）。
- **每日/小时柱状图**：堆叠柱 = 提示（蓝）+ 输出（绿），Y 轴取「1/2/5×10ⁿ」好读刻度；悬停按鼠标 x 落在哪个柱区间高亮对应日期/小时并显示明细；近 N 天横轴自适应跳标签（约 8 个以内），无数据的日期保留零柱以便看连续趋势。

**③ 呈现（大屏的视觉编码）**

- 深色主题、单页五页签（监控总览 / 请求记录 / Token 统计 / 参数配置 / 运行日志），左窄导航 + 右内容区；原生 HTML/CSS/JS + Canvas 手绘，无任何 CDN 或前端框架，内网可用且加载快。
- 请求记录用「筛选条 + 表格 + 分页器 + 行内详情链接」，点击任意行（整行 hover 高亮）弹出居中详情卡：三列字段网格 + 预览块 + 可折叠原始 JSON；弹窗支持点遮罩 / Esc / 关闭按钮退出。
- Token 统计用「8 张 KPI 卡（今日/累计对比）+ 每日堆叠柱 + 今日小时柱 + 组成环形图 + 模型表 + 今日 Top 请求表」，全部 Canvas 手绘并与现有深色主题同一套配色（提示蓝、输出绿、缓存青）；表格行同样可点开详情。
- 指标用「数字 + 单位 + 说明」卡片网格（6 核心 + 4 辅助）；显存/GPU/温度/功耗/CPU/内存配 4px 细进度条，超阈值自动绿→黄/红。
- 曲线是双 Y 轴折线（左轴 0–100% 给利用率/显存，右轴自适应给 tok/s），带半透明渐变面积衬底；浏览器内存保留 150 个采样点（2 秒 × 150 = 5 分钟）。
- 环形图用 Canvas 画 150×150 环，颜色随占用率变化（绿→黄→红），中心显示百分比、下方标注「槽位占用」。
- 状态一律「圆点 + 文字」双编码（绿=运行中 / 黄=加载中 / 红=停止或异常），不只靠颜色。
- 信息层级：状态与操作在顶部最显眼，其次宏观指标卡，再往下曲线，最下面资源占用环 + 请求明细。

**④ 交互（不只是看，还能动手）**

- 启停/重启：顶部按钮 → 后端执行 `systemctl --user <start|stop|restart>` → **轮询 `is-active` 文本到目标状态**才回报成功（规避本机 systemctl 退出码怪癖）→ 前端提示并自动刷新；模型重启后约 6–10 秒恢复。
- 参数配置：「改选择」只调 `/api/config/preview` 预演（不落盘、不重启）；「保存并重启」才写 `serve.conf` → 重启 llama → 自动跳回监控页；任何选择变化 120ms 后自动预演，显存估算与安全线实时更新，超线直接标红。
- 错误与边界：后端对非法参数返回明确中文原因（如「每槽上下文需在 16K ~ 1M 之间」「估算显存 54.0 GiB 超过 46.5 GiB 安全线（实测标定口径：含索引器 KV / MTP 草稿 / 计算缓冲）…」），同时把这次被拒写入 `panel.log`；前端右下角浮层提示条 3 秒自动消失。
- 请求检索：状态切换/每页条数立即可用；搜索框 350ms 防抖；筛选/搜索自动回到第 1 页；翻页只请求当前页数据；空结果显示「没有符合条件的请求记录」。
- 日志页：切换下拉即刷新并在下方显示该日志说明；`?tab=logs&log=panel` 可直达；日志为空时显示「暂无日志：该服务尚无输出」而不是空白。
- 断连兜底：后端不可达时状态灯变红并提示「无法连接控制台后端」，页面不白屏。

**一句话总结**：**采集**靠 nvidia-smi、`/metrics`、systemctl、回调日志、配置/日志文件五个本机来源；**计算**把原始计数变成瞬时/平均吞吐、命中率、显存预估、实际档位；**呈现**用卡片 + 双轴曲线 + 环形 + 表格 + 状态灯组成一屏大屏；**交互**用「预演 → 保存 → 重启 → 状态轮询」把看板变成能直接调参、启停的控制台。

### 8.4 数据来源与口径（细表：每一项从哪来）

| 面板信息 | 来源 | 口径 / 注意 |
|---|---|---|
| GPU 利用率、显存、温度、功耗、风扇、SM 频率、显存总量 | `nvidia-smi --query-gpu=…` CSV 输出 | 每 2 秒取一次；`[N/A]` 容错 |
| CPU % | `/proc/stat` 两次差值 | 每次 `/api/live` 调一次，依赖两次调用间差值，第一次为 0 |
| 系统内存 | `/proc/meminfo`（MemTotal、MemAvailable） | 已用 = 总 − 可用 |
| 解码/预填充瞬时速度、平均值、缓存命中率、请求计数 | llama-server `/metrics`（Prometheus 文本） | **需带 `Authorization: Bearer $LLAMA_INTERNAL_KEY`**；指标前缀 `llamacpp:`：`tokens_predicted_total`、`prompt_tokens_total`、`prompt_tokens_cached_total`、`requests_processing`、`requests_deferred`、`predicted_tokens_seconds`（服务端算的平均解码吞吐）、`prompt_tokens_seconds` 等；瞬时速度 = 两次采样差值/时间差 |
| 当前实际档位（mode/slots/per_slot/total_ctx） | `logs/llama.log` 最近一条 `start_llama:` 行 | 正则解析；这是**实际生效值**，与 `serve.conf`（期望配置）区分开 |
| 最近请求、累计请求/Token、失败数 | `logs/requests.jsonl`（LiteLLM 回调） | 一条 JSON 一行；最近列表读文件尾部约 0.6 MB（取最后 n 条），累计统计读尾部最多约 20 MB（上限 10 万行） |
| 服务是否在跑、状态灯 | `systemctl --user is-active …` 的**输出文本** | 不信任退出码（本机怪癖）；llama 健康另看 `:18080/health` 是否 200 |
| 启动/停止/重启/保存后重启 | `systemctl --user <action> …` + 轮询状态 | 判定以轮询到的最终状态为准；超时 10–12 秒 |
| 参数读写 | `/data/qwen4/serve.conf` | 键值文件，注释以 `#`；新键缺省用后端默认值补齐 |
| 模型文件信息（权重/engram/mmproj 大小，用于显存估算） | `models/` 下文件的实际 `stat` 大小 | 最后一个分片视为 engram；主权重 = 其余分片之和 |
| 日志页 | llama/panel 用 `tail_file` 读文件尾部；网关用 `journalctl --user -u qwen4-gateway -n N --no-pager -o short-iso` | llama：`logs/llama.log`；面板：`logs/panel.log`（后端 `plog()` 写入的操作流水 + uvicorn 错误输出）；网关：systemd journal |
| 请求记录（分页/筛选/搜索） | `/api/requests` 读全量 `requests.jsonl`（缓存）→ 倒序 → 状态过滤 → 关键字匹配整行 JSON → 分页切片；响应含 total/pages/ok_total/error_total/totals | 每行带完整字段（含预览与客户端），详情弹窗直接渲染，不再请求后端 |
| Token 统计 | `/api/tokens?days=N` 对同一份请求记录做多桶聚合：今日/昨日/近7天/近30天/累计、每日数组、今日 24 小时数组、按模型分组、今日 Top 8；费用按公开参考价折算 | 日界线用服务器本地时区；旧记录缺 `cached_tokens` 按 0 计；最多统计最近 20 万行/64 MB |
| 面板操作日志 | 后端 `plog()` 写入时间戳 + 级别 + 中文描述：启动、服务启停（含最终状态/失败 stderr 摘要）、配置保存（关键参数 + 估算）、被拒的超线/非法配置 | 日志文件 `logs/panel.log`；日志页选「控制台后端日志（操作记录）」查看 |

### 8.5 后端接口一览（给想继续扩展的人）

| 方法/路径 | 作用 |
|---|---|
| `GET /` | 返回单页前端 |
| `GET /api/live` | 一次返回全部实时数据：时间戳、两服务状态、GPU、系统、指标、档位、配置、显存估算、累计计数 |
| `GET /api/requests?page=1&page_size=15&status=all\|ok\|error&q=关键字` | 分页请求记录（新的在前）；返回 `rows/total/page/page_size/pages/all_total/ok_total/error_total/totals`；每行含完整请求字段 |
| `GET /api/tokens?days=14`（7–60） | Token 统计聚合：`today_stats/yesterday_stats/last7/last30/all/daily/hourly/models/top_today/cost_ref/cost_note` |
| `GET /api/logs?name=llama\|panel\|gateway&lines=160` | 日志尾部纯文本（gateway 走 journalctl） |
| `POST /api/service` | `{name: llama\|gateway, action: start\|stop\|restart}`，按状态轮询返回 `ok`，并写面板日志 |
| `GET /api/config` | 当前 `serve.conf` + 显存估算 + 实际档位 |
| `POST /api/config/preview` | 同上但**不落盘**（校验 + 估算），供前端实时预演；不合法返回 400 与原因 |
| `POST /api/config` | 校验 → 写 `serve.conf` →（`apply:true` 时）重启 llama；超 46.5 GiB 安全线返回 400，接受/拒绝都会写面板日志 |
| `/docs` | FastAPI 自带接口文档（排障时方便直接试） |

> 控制台没有登录鉴权、也不设 Cookie——设计前提是**只在内网用**。若要让更多人或外网访问，请在前面加反向代理 + Basic Auth/HTTPS，或只放行 4000（客户端用 Key）。面板字符串里的 `service` 只允许 `llama|gateway`，不会接受任意 unit 名。

### 8.6 已知边界与可扩展方向（现状如此，按需再做）

- **只看当前 `/api/live` 的瞬时值**：曲线历史在前端内存里，刷新页面或重启浏览器即清空；没有时序落库。需要历史曲线时可接 Prometheus/Grafana（llama-server 自带 `/metrics`，面板后端代码里已有解析可复用）。
- **环形图是「槽位占用率」**：当前 llama.cpp 该版本 `/metrics` 没有暴露 kv_cache_used_ratio / 已用 tokens；若需要精确 KV 占用，需要新版 llama.cpp 提供相应指标或解析日志。上下文总量/每槽/档位已如实显示。
- **视频理解未接**：视觉目前是图片（OpenAI `image_url` / Anthropic `image` 块，经网关转换，已实测）。视频后续只需在客户端或本地用 ffmpeg 抽帧成多张图传入，链路无需改。
- **没有多用户/配额**：只有一把客户端 Key；需要分用户计费/限流时在 LiteLLM 侧加 virtual keys 即可（面板无需改）。
- **日志页无关键字过滤/下载**：只有尾部滚动与自动刷新（现已支持 llama / 面板操作 / 网关三种来源）。
- **预览的隐私边界**：请求详情里的输入/输出/思考预览是**截断保存**（200/240 字）到本机 `requests.jsonl` 的，只在服务器本机；面板无鉴权，同内网能打开 3080 的人都能看到。如不希望落任何对话内容，可设 `QWEN4_REQ_PREVIEW=0` 后重启网关（只记用量/参数，不存预览）；旧记录本身也缺新字段，属正常。
- **请求记录无数据库/无逐条唯一索引**：分页基于读取文件倒序切片（最多 20 万行/64 MB），请求 ID 只有升级后新记录才有；旧记录详情里看不到内容预览、缓存等新字段，只看得到「原始记录 JSON」里的原字段。
- **Token 统计的「参考云端费用」非真实账单**：按公开单价折算，仅供对比本地自建节省多少；不等于任何云端账户的实际计费。
- **网关日志条数**依赖 systemd journal 本身保留策略；若 journal 被清理，旧日志不可回溯。
- **字体/图标全本地**：不依赖外网 CDN，适合内网环境；新增图表需求按现有 canvas 手绘即可（无图表库依赖）。

### 8.7 怎么改（不贴代码，只讲改哪里）

- 加一个监控指标：后端 `GET /api/live` 里多吐一个字段（来源 `/metrics` 或 `nvidia-smi`），前端在指标网格里加一张卡并给它赋 ID，2 秒轮询会自动刷新；若要曲线，把值 push 进前端内存数组并画一笔。
- 改预设/可选档位：前端配置页的下拉选项与 `SCENES` 映射表、后端 `DEFAULTS` / 校验白名单、`start_llama.sh` 的参数映射（仅新参数需要动这里）三处一一对应即可；改完 `systemctl --user restart qwen4-panel`（或 `qwen4-llama`）生效。
- 加一个后端接口：在 `panel/app.py` 加路由即可（FastAPI，自动进 `/docs`）；面板走 3080 端口、不占外部服务。

---

## 九、常用运维手册（均无需 sudo）

```bash
# 状态 / 控制
systemctl --user status qwen4-llama qwen4-gateway qwen4-panel
systemctl --user restart qwen4-llama        # 显存变化 / 改完 serve.conf 后（会自动选长档/小档）
systemctl --user restart qwen4-gateway
systemctl --user restart qwen4-panel

# 日志
tail -f /data/qwen4/logs/llama.log          # 首行 start_llama: 记录每次启动的档位
tail -f /data/qwen4/logs/panel.log          # 控制台后端操作日志（启停/保存配置/被拒校验）
tail -f /data/qwen4/logs/requests.jsonl     # 每次请求（tokens/耗时/模型/状态/详细信息）
journalctl --user -u qwen4-gateway -n 100 --no-pager
curl -s -H "Authorization: Bearer $(grep LLAMA_INTERNAL_KEY /data/qwen4/env | cut -d= -f2)" \
     http://127.0.0.1:18080/slots            # 看每个槽位的 n_ctx 是否为目标值

# 手动切档（不一定走面板）
sed -i 's/^CTX_PER_SLOT=.*/CTX_PER_SLOT=1048576/; s/^PARALLEL=.*/PARALLEL=1/' /data/qwen4/serve.conf
systemctl --user restart qwen4-llama
```

客户端自测模板见 6.8 / `部署说明.md`。**键池**：`/data/qwen4/env` 里只有两把 key——`LITELLM_MASTER_KEY` 给客户端；`LLAMA_INTERNAL_KEY` 是内部用，不要发给客户端。

---

## 十、已知限制与后续建议

1. **显存余量很紧**：当前 4 槽×320K + MTP 关 实测占用 45,720 MiB / 48 GiB 卡（可用余量约 2.8 GiB）。若同机再出现 `train.py` 之类占显存任务：空闲 < 42000 MiB 时启动包装直接走兜底小档；若只是略不足，长档 30 秒内崩溃会自动回退短档，不会再「起不来」。改档前先看面板显存预演。未逐一实跑的组合（1×1M、2×512K、4×512K q4_0 等）以预演数字为准，首次启用建议在空载时试一次；13:39 已实测「坏配置→自动回退短档 11 秒恢复健康」。
2. **无鉴权**：面板 3080 与网关 4000 都监听 `0.0.0.0`，仅靠内网边界保护；对外网暴露前必须加反代/鉴权/TLS。没有任何服务使用 sudo，密码不会被用到。
3. **单卡 48G 是硬上限**：4 槽×320K（1.25M 总）+ MTP 关 已实测可用（45.7 GiB）；1 槽×1M + MTP 开 估 43.7 GiB；2×512K + MTP 开 估 45.8 GiB（临界）；4×320K + MTP 开会到 ~54 GiB 被拒（这就是 13:29 起不来的原因）。更大并发/上下文需 `q4_0` KV（4×512K q4_0 关 MTP 估 43.8 GiB，未实跑、质量略降）或换卡。
4. **模型版本漂移**：本文所有规格基于 2026-12-04 版 Qwen4-35B-A3B；魔搭/HF 上游更新后请重查文件大小与 sha256 再替换，并重跑 `run.sh`（会跳过已有文件，需手动清同名旧分片）。
5. **长驻进程无自动清理**：`qwen4-llama` 的 prompt cache 放在内存/默认目录；面板无历史库，`requests.jsonl` 只增不减（当前量级很小，长期可加 logrotate）。
6. **后续可选**：视频抽帧接入；Prometheus/Grafana 时序监控；LiteLLM virtual keys 做多用户配额；把控制台放到 nginx 后面加密码；给 `serve.conf` 加多套 profile 切换（如「编程档/长文档档」）。

---

## 十一、交接核对清单

- [ ] 打开 `http://<SERVER_IP>:3080`，监控页有实时数据（GPU/显存/服务灯绿色），无「无法连接」。
- [ ] 用 Key `<LITELLM_MASTER_KEY>` 调 `http://<SERVER_IP>:4000/v1/models`（OpenAI 格式）返回 4 个模型；`/v1/chat/completions` 与 `/v1/messages` 均可通（后者可试 `stream:true`）。
- [ ] `nvidia-smi` 能看到 `llama-server` 进程，`curl 127.0.0.1:18080/health` = 200。
- [ ] `cat /data/qwen4/env` 能拿到两把 Key；`cat /data/qwen4/serve.conf` 看到当前参数；`tail -3 /data/qwen4/logs/llama.log` 第一行确认当前档位。
- [ ] 知道当前是**长档 4 槽 × 320K（MTP 关，实测 45.7 GiB）**，兜底小档是 2 槽 × 128K；知道切档走面板预设+预演，以及「长档 30 秒内失败会自动回退短档」的机制（第七节 #17）。
- [ ] 面板参数页改一次参数并保存，6–10 秒后服务恢复（验证控制通路没坏）；保存后看 `llama.log` 最后一条 `start_llama:` 确认实际档位。
- [ ] 读完 `部署说明.md`（更细的参数/运维速查）与本文档第八节（可视化边界）。
- [ ] 不把 `/data/qwen4/env` 与文档里的 Key 外传；如需轮换按 6.5 末尾步骤。

---

### 附：文件与产出索引（工作区内）

| 文件 | 说明 |
|---|---|
| `Qwen4部署与交接文档.md` | 本文档 |
| `部署说明.md` | 运维/参数/排障速查（含 Parameter 细节、KV 四档实测、模型能力对标表） |
| `deploy_qwen4.sh` | 一键部署脚本（服务器上为 `/data/qwen4/run.sh`） |
| `panel/app.py` | 控制台后端（FastAPI） |
| `panel/index.html` | 控制台单页前端（无外网依赖） |
| `panel/qwen4_logger.py` | LiteLLM 回调：请求记录 + 推理强度映射（服务器上在 `/data/qwen4/litellm/`） |
| `docs/img/panel-monitor.png` | 控制台「监控总览」大屏实拍图（本文 8.1 引用） |
