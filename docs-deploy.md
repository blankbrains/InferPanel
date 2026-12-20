# Qwen4-35B-A3B 部署说明（RTX 4090D 48G · 服务器 <SERVER_IP>）

> 已由 WorkBuddy 通过 SSH 直接部署并逐项验证。全部组件**无需 sudo**：装在 `/data/qwen4`，用 `systemd --user` 常驻（`loginctl enable-linger <USER>` 已开，不登录也运行、重启后自启）。
>
> **脱敏说明**：本文件已脱敏——`<SERVER_IP>` 为服务器内网地址、`<HOSTNAME>` 为主机名、`<USER>` 为部署账号、`<OTHER_USER>` 为同机另一账号、`<LITELLM_MASTER_KEY>` 为密钥占位符；真实值仅存于服务器 `/data/qwen4/env`，本文不含明文（代码块里的占位符请先替换再执行）。

## 一、访问入口（内网）

| 入口 | 地址 | 说明 |
|---|---|---|
| **控制台面板** | http://<SERVER_IP>:3080 | 浏览器直接打开（已确认 Windows 本机可达，HTTP 200） |
| **网关（OpenAI 兼容）** | http://<SERVER_IP>:4000/v1 | WorkBuddy 等客户端用 |
| **网关（Anthropic 协议）** | http://<SERVER_IP>:4000 | Claude Code 用，路径 `/v1/messages` |
| **API Key** | `<LITELLM_MASTER_KEY>`（占位符） | 真实值见 `/data/qwen4/env` 里的 `LITELLM_MASTER_KEY`（两套协议共用这一把） |
| 模型名 | `qwen4-35b-a3b` | 另内置 `claude-sonnet-4-5` / `claude-sonnet-4-5-20250929` / `claude-haiku-4-5` 别名 |

内部 llama-server 只听 `127.0.0.1:18080`，带独立内部 key（`LLAMA_INTERNAL_KEY`），不对外暴露。
（8080 被机器上别的用户进程占用，故改用 18080；4000/3080 均为内网开放。）

## 二、客户端配置

**WorkBuddy（OpenAI 兼容）**：Base URL `http://<SERVER_IP>:4000/v1`，API Key 用 `<LITELLM_MASTER_KEY>`（见 `/data/qwen4/env`），模型 `qwen4-35b-a3b`。

**Claude Code（Anthropic 协议）**：

```bash
# 先把占位符替换为真实值：<SERVER_IP> 为服务器内网 IP；<LITELLM_MASTER_KEY> 取自服务器 /data/qwen4/env
export ANTHROPIC_BASE_URL='http://<SERVER_IP>:4000'
export ANTHROPIC_AUTH_TOKEN='<LITELLM_MASTER_KEY>'
export ANTHROPIC_MODEL=qwen4-35b-a3b
export ANTHROPIC_SMALL_FAST_MODEL=qwen4-35b-a3b
claude
```

自测：

```bash
curl -s 'http://<SERVER_IP>:4000/v1/chat/completions' \
  -H "Authorization: Bearer <LITELLM_MASTER_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen4-35b-a3b","messages":[{"role":"user","content":"你好"}]}'
```

## 三、控制台面板（:3080，本地化中文）

类似 Strata 的本地推理控制台，全自研（FastAPI + 原生 HTML/JS，无外网依赖）：

- **监控总览**：模型状态/健康、`启动/关闭/重启` 模型服务、`重启网关`；6 张实时卡（解码 tok/s、预填充 tok/s、GPU 利用率、显存 used/total、GPU 温度、功耗）+ 第二排（CPU、系统内存、累计请求、累计 Token）；**实时曲线**（最近 5 分钟 GPU 利用率 / 显存 % / 解码 tok/s，2 秒采样）；**上下文与槽位**（当前档位、总/每槽上下文、KV 精度、engram 位置、提示词缓存命中率、处理中/排队，环形图=槽位占用）；**最近请求**（最近 8 条：时间、状态、提示/输出 token、速度、耗时；点击任意行弹详情，「查看全部 →」进入请求记录页）。
- **请求记录**（独立页签）：全部历史请求分页浏览（每页 10/15/30/50 条，上一页/页码/下一页）；可按状态（全部/仅成功/仅失败）筛选、按模型/预览/错误/客户端关键字搜索；列：时间、状态、模型、提示/输出/合计/缓存 tokens、速度、耗时、流式、类型、预览。**点击任意行或「详情」弹出请求详情**：时间、状态、模型/别名、请求 ID、调用类型、Token 明细（提示/输出/合计/缓存命中/思考）、耗时、TTFT、平均速度、流式、结束原因、max_tokens、temperature、reasoning_effort、消息条数、客户端、错误信息、输入/输出/思考内容预览（截断）与原始 JSON。
- **Token 统计**（独立页签）：按本地自然日统计今日 / 昨日对比 / 近 7·30 天 / 历史累计。8 张卡：今日总 Token（较昨日 %）、今日请求、今日平均每请求、历史累计 Token、今日输入、今日输出、今日缓存命中率、参考云端费用（按 Qwen4 云端 ¥0.4/¥2.4 每百万 token 估算，仅参考）。图表：每日 Token 堆叠柱（提示+输出，近 7/14/30 天，悬停明细）、今日 24 小时分布、今日组成环形图（未命中提示 / 缓存命中 / 输出）、模型分布表、今日消耗最大请求 Top 8（可点开详情）。
- **参数配置**：每槽上下文（64K/128K/256K/320K/384K/512K + 快捷按钮）、并发槽位（1~4）、**KV 精度 4 档**（`q8_0` / `q8_0+q4_0`（K q8_0 + V q4_0）/ `q4_0` / `f16`）、engram 位置（CPU/GPU）；带**显存预估与安全线校验**（>46.5 GiB 拒绝）；「保存并重启模型服务」一步生效。

### KV cache 精度选项（已实测）

注意区分两层：**权重**固定是 `UD-Q4_K_XL`（4bit 混合），**KV cache** 是另一层独立精度，由 `-ctk/-ctv` 控制；llama.cpp 允许 `f32/f16/bf16/q8_0/q5_*/q4_0/q4_1/iq4_nl/f8_e4m3`，面板开放了常用的 4 档（系数相对 f16：q8_0≈0.55、q4_0≈0.30）：

| KV 档位 | 启动参数 | 目标档 4×320K 的 KV 估算 | 合计估算 | 特点 |
|---|---|---|---|---|
| `q8_0`（默认） | `-ctk q8_0 -ctv q8_0` | 13.75 GiB | 38.91 GiB | 几乎无损，推荐 |
| `q8_0+q4_0` | `-ctk q8_0 -ctv q4_0` | 10.63 GiB | 35.79 GiB | K 保持高精度、V 减半省 1/3，折中 |
| `q4_0` | `-ctk q4_0 -ctv q4_0` | 7.50 GiB | 32.66 GiB | 最省（约省 2/3），长文档细节召回可能变差 |
| `f16` | 无 | 24.8 GiB | ~50 GiB | 原始精度，48G 上目标档装不下 |

三种量化档已逐一通过面板 `POST /api/config` 实测（2026-12-19 23:57）：`-ctk/-ctv` 参数正确写入进程命令行、健康检查 200、对话正常返回；短档（2×128K）实测 GPU 占用从 q8_0 的 46959 MiB 降到 q4_0 的 45363 MiB（≈1.6 GiB，按比例推算 4×320K 约省 7 GiB）。K 比 V 更敏感，拿不准时用 `q8_0+q4_0`。当前已恢复默认 `q8_0`；以后想上 `4 槽 × 512K`（~2.1M 总上下文）时，选 `q4_0` 估算仅 37.2 GiB，可作备选。
- **运行日志**：三种来源——**llama-server 日志**（模型加载/推理/CUDA 报错/启动与回退）、**控制台后端日志**（`panel.log`：面板启动、启停服务、保存配置、被拒的配置校验等操作流水）、**网关日志**（`journalctl --user -u qwen4-gateway` 最近记录）；最近 160 行，可自动刷新（2.5 秒）。
- 后端 API：`/api/live`、`/api/requests?page=&page_size=&status=&q=`、`/api/tokens?days=`、`/api/service`、`/api/config`、`/api/config/preview`、`/api/logs?name=llama|panel|gateway`（`/docs` 有 FastAPI 文档）。
- 请求记录字段由网关回调 `qwen4_logger.py` 写入 `requests.jsonl`：原有用量/耗时字段外，新增请求 ID、模型组、缓存命中/思考 tokens、结束原因、max_tokens、temperature、reasoning_effort、消息条数、输入/输出/思考内容预览（截断）、客户端 User-Agent。旧记录缺这些字段会显示「—」。预览可用环境变量 `QWEN4_REQ_PREVIEW=0` 关闭（只记用量不落对话内容，需重启网关生效）。

### 模型能力对标与配置口径（2026-12-20 新增）

面板「参数配置」新增**能力对标卡**与对标旗舰模型命名的开关，口径对齐 DeepSeek-V4-Flash（2026 API：1M 上下文 / 384K 最大输出 / 思考·非思考双模 / JSON / Tool Calls / 前缀续写）与 GPT-6.3 Astra（1.05M 窗口 / 922K 输入 / 128K 最大输出 / low·medium·high·xhigh·max 推理强度 / 图像·音频·视频理解）：

| 能力项 | Qwen4-35B-A3B（本地） | DeepSeek-V4-Flash | GPT-6.3 Astra |
|---|---|---|---|
| 上下文窗口 | 1M（1,048,576） | 1M | 1.05M（最大输入 922K） |
| 最大输出 | 256K（思考）/ 128K（非思考） | 384K | 128K |
| 思考控制 | off/low/high/xhigh（默认 high）+ auto/on/off 模式 | 思考 / 非思考双模 | low/medium/high/xhigh/max（+持续推理） |
| 输入模态 | 文本、图像（本地视频走抽帧） | 文本 | 文本、图像、音频、视频工具 |
| 工具调用 / 结构化 | ✓ / ✓ | ✓ / ✓ JSON | ✓ / ✓ |
| 其他 | 上下文缓存、前缀续写、可微调 | 前缀续写、FIM（非思考） | 缓存、Code interpreter、持久推理 |

**面板新增可配项（写入 serve.conf → start_llama.sh 传给 llama-server）**：

| 配置 | serve.conf 键 | 启动参数 | 可选值 |
|---|---|---|---|
| 每槽上下文（最高 1M） | `CTX_PER_SLOT` | `-c 槽位×每槽` `-np 槽位` | 64K…512K / 768K / **1M（1,048,576）**，或任意 4096 的倍数 |
| 思考模式 | `REASONING` | `-rea` | `auto`（默认）/ `on` / `off`（关闭思考） |
| 思考强度 | `REASONING_EFFORT` | `--reasoning-effort` | `default`（=high）/ `low` / `high` / `xhigh` / `off`（Qwen4 模板只接受这几种，`medium`/`max` 会异常） |
| 思考预算 | `REASONING_BUDGET` | `--reasoning-budget` | `-1` 不限 / `0` 立即结束 / 8K / 32K / 128K / 256K |
| 默认最大输出 | `MAX_OUTPUT` | `-n` | `-1` 不限 / 32K / 64K / 128K / 256K（请求未带 max_tokens 时生效） |

- **情景预设**（面板一键填参并预演显存，不改配置，点保存才重启）：
  - 推荐：4 并发 × 320K（总 1.25M）q8_0 → KV 13.75 GiB，合计 38.91 GiB ✅
  - 单会话 1M：1 槽 × 1M q8_0 → KV 11.0 GiB，合计 **36.16 GiB** ✅
  - 4 并发 × 256K（总 1M）q8_0 → 合计 36.16 GiB ✅
  - 4 并发 × 512K（总 2M）q4_0 → KV 12.0 GiB，合计 37.16 GiB ✅
  - 2 并发 × 1M（总 2M）q4_0 → 合计 37.16 GiB ✅
  - 4 并发 × 1M（总 4M）q4_0 → 49.16 GiB ❌ 被 46.5 GiB 安全线拒绝（实测返回 400）
- **实时预演**：新增 `POST /api/config/preview`（只校验+估算，不落盘），前端任一选择变化 120ms 后自动预演并显示"总上下文 / 权重+KV+开销 = 合计 / 是否在安全线内"。
- **网关侧**：LiteLLM 模型元信息已补齐 —— `/v1/models` 现在报告 `qwen4-35b-a3b: max_input 1048576 / max_output 262144`，`claude-sonnet-4-5` 等别名 `max_input 1048576 / max_output 131072`，并声明 `supports_vision / supports_function_calling / supports_reasoning`（对标两大旗舰的窗口与输出上限）。
- **实测（2026-12-20 00:06）**：`REASONING_EFFORT=low + MAX_OUTPUT=131072` → 命令行 `-rea auto --reasoning-effort low --reasoning-budget -1 -n 131072`，health 200、对话正常；`REASONING=off / effort=off / budget=0` → 对话直接给答案、无 reasoning_content；恢复默认 `auto/default/-1/-1` 后正常带思考。当前运行默认配置，长档（1M 或 4×320K）等 `train.py` 释放显存后重启即自动生效。

## 四、当前档位与显存逻辑（重要）

`start_llama.sh` 启动时读 `/data/qwen4/serve.conf` 并探测空闲显存（2026-12-20 13:45 更新）：

| 档位 | 条件 | 参数 | 实际显存（实测/估算） |
|---|---|---|---|
| **长上下文档（当前生效）** | 空闲 ≥ 42000 MiB | `4 槽 × 320K = 1,310,720`（总 1.25M）、KV `q8_0`、engram CPU、**MTP 关** | **实测 45,720 MiB / 48 GiB ✅**（6.2 秒就绪，13:38 验证并成功对话） |
| **兜底小档** | 空闲 < 42000 MiB | `2 槽 × 128K = 262,144`、KV q8_0、engram CPU | 实测 29,990 MiB ✅（MTP 开）/ 30,044 MiB |

**关于「关掉后启动不起来」的根因（13:29 已修复，第七节 #17）**：`train.py` 退出后空闲显存变成 48 GiB，启动包装选长档；但旧默认是 `4×320K + MTP 开 + 视觉`，真实需求约 **52.4 GiB**（主干 23.3 + 主 KV 13.6 + 稀疏索引器 KV 3.4 + 线性注意力状态 0.3 + 计算缓冲 4.1 + MTP 草稿模型 0.86 + 草稿 KV/索引 3.2 + 草稿计算缓冲 4.1 + 视觉编码器 0.86）→ llama.cpp 先报 `failed to fit params to free device memory: n_gpu_layers already set by user to 999, abort`，随后 `cudaMalloc 860.98 MiB failed: out of memory` / `GGML_ASSERT(buffer)`，进程 `Aborted (core dumped)`，systemd 每 5s 重启 → 面板一直起不来。旧显存估算只算「权重+KV+1.3 GiB」（38.9 GiB），严重低估。

**已做的修复**：① 面板显存估算按实测重标定（新增索引器 KV、MTP 草稿、每槽计算缓冲、循环状态）；② 新增 `MTP=1/0` 开关（关掉省约 8 GiB）；③ `start_llama.sh` 增加「长档 30 秒内失败自动回退兜底小档」；④ 当前配置设为 `4×320K + MTP=0`（即行 1，已验证）。13:39 用坏配置复测：长档 5 秒崩溃 → 自动回退短档 → 11 秒后 health 200。

## 五、模型与校验（全部通过）

| 文件 | 大小 | sha256（= 魔搭/HF 官方 LFS oid） |
|---|---|---|
| `models/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf`（主干） | 24,719,106,144 | `df7f699d…a9421e6` ✅ |
| `models/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf`（engram 表） | 11,520,258,240 | `419b9385…dc4b4` ✅ |
| `models/mmproj-BF16.gguf`（视觉） | 902,822,144 | `db3ccef7…5a70e` ✅ |

来源：魔搭 `unsloth/Qwen4-35B-A3B-GGUF`（Apache-2.0），部署后按官方 sha256 全量校验。

## 六、已完成的验证清单

| 项目 | 结果 |
|---|---|
| llama.cpp 编译（CUDA 12.4，sm_89） | ✅ `llama-server` 正常运行 |
| llama-server `/health` | ✅ 200，已加载 mmproj（视觉）；MTP 是开关（当前关，`MTP=0`） |
| 网关 `/v1/models`（LiteLLM） | ✅ 返回 4 个模型名 |
| OpenAI 对话（经网关） | ✅ 正常回复，51 tokens / 1.56s，解码 47 tok/s、MTP 接受率 0.64（此时 train.py 占着 100% GPU，空闲后应更高） |
| Anthropic `/v1/messages` 非流式 | ✅ 200，usage 正常 |
| Anthropic `/v1/messages` **流式 SSE** | ✅ 完整事件序列（message_start → content_block_delta ×80 → message_stop） |
| 视觉（OpenAI `image_url` base64 红色 PNG） | ✅ 正确回答「红色」 |
| 工具调用（`tools` + `tool_choice=auto`） | ✅ 返回 `tool_calls: get_weather(city=北京)`，finish_reason=tool_calls |
| 请求日志回调（`logs/requests.jsonl`） | ✅ OpenAI 与 Anthropic、流式与非流式都记录（tokens/耗时/模型/状态） |
| 面板 API：`/api/live` `/api/requests` `/api/tokens` `/api/config` `/api/logs` | ✅ 字段正常（GPU/CPU/内存/metrics/显存估算/分页请求/Token 聚合/三种日志） |
| 面板控制：重启网关 / 停 llama / 启 llama / 保存配置并重启 | ✅ 全部 `ok:true`，llama 重启后 ~6s 恢复（health 200） |
| 面板前端 JS 语法、页面 HTTP 200、Windows 本机可访问 | ✅ |
| 三个 `qwen4-*` 服务 enable + linger | ✅ 开机/崩溃自动拉起 |
| **长档 4 槽 × 320K（MTP 关）** | ✅ 实测 45,720 MiB（44.6 GiB）、6.2 秒就绪、对话 200（13:38） |
| 1 槽 × 512K（MTP 开） | ✅ 实测 34,362 MiB（33.5 GiB），曾作为临时稳妥档 |
| 长档失败自动回退兜底小档 | ✅ 13:39 用坏配置（4×320K MTP 开）复测：5 秒崩溃 → 自动回退 2×128K → 11 秒后 health 200 |
| 面板新显存估算（实测标定） | ✅ 预演：1×512K=35.5 / 1×1M=43.7 / 2×512K=45.8 / 4×320K关MTP=46.0 / 4×320K开MTP=54.0(拒) / 4×512K q4_0关MTP=43.8 GiB |

## 七、服务与目录

三个 `systemd --user` 服务（日志进 journal / 文件）：

| 服务 | 作用 | 端口 |
|---|---|---|
| `qwen4-llama` | llama-server（Q4_K_XL + mmproj +（MTP 开关）+ `--metrics`；当前 `4×320K`，MTP 关） | 127.0.0.1:18080 |
| `qwen4-gateway` | LiteLLM 网关（OpenAI + Anthropic + key + 请求回调） | 0.0.0.0:4000 |
| `qwen4-panel` | 控制台（FastAPI + uvicorn） | 0.0.0.0:3080 |

`/data/qwen4` 目录：

| 路径 | 内容 |
|---|---|
| `llama.cpp/` | 源码（codeload tarball）与 `build/bin/llama-server` |
| `models/` | 2 个 gguf 分片 + `mmproj-BF16.gguf`（约 35G） |
| `venv/` | Python 3.13（conda）虚拟环境：cmake / huggingface_hub / modelscope / litellm[proxy] / uvicorn |
| `serve.conf` | 面板可改的运行参数（`CTX_PER_SLOT=327680` `PARALLEL=4` `KV_TYPE=q8_0` `ENGRAM=cpu` `SHORT_*` `MIN_FREE_FOR_LONG=42000`） |
| `start_llama.sh` | 启动包装：读 serve.conf + 探测显存 → 选长档/小档 → exec |
| `litellm/config.yaml` | 模型映射、`callbacks: ["qwen4_logger.proxy_handler_instance"]` |
| `litellm/qwen4_logger.py` | 自定义回调，写 `logs/requests.jsonl` |
| `panel/app.py`、`panel/index.html` | 控制台前后端 |
| `env` | 两把 key（600 权限） |
| `deploy_qwen4.sh` / `run.sh` | 一键部署脚本（与初始环境一致，可重跑；面板文件不由此生成） |
| `logs/` | `llama.log`（首行记录每次启动的档位）、`requests.jsonl`、`panel.log` |

## 八、常用运维（均无需 sudo）

```bash
systemctl --user status qwen4-llama qwen4-gateway qwen4-panel
systemctl --user restart qwen4-llama        # 改显存/参数后重启（会自动选档）
tail -f /data/qwen4/logs/llama.log          # 推理日志（首行 = 档位信息）
journalctl --user -u qwen4-gateway -f       # 网关日志
tail -f /data/qwen4/logs/requests.jsonl     # 每次请求的 token/耗时记录
```

> 注意：本机 systemd 249 的 `systemctl --user` 命令即使成功也返回退出码 1（输出为空但动作已生效）——面板和脚本已改为按状态轮询判定，你手敲命令时忽略退出码即可。

## 九、部署中踩到并解决的坑（备查）

1. `/usr/bin/python3` 缺 `ensurepip`（`python3.10-venv` 没装）→ 用 `~/miniconda3/bin/python3` 建 venv。
2. `/usr/bin/nvcc` 是 CUDA 11.5（不支持 sm_89）→ 必须 `/usr/local/cuda-12.4/bin/nvcc` + `-DCUDAToolkit_ROOT`。
3. github.com 443 不通 → 从 `codeload.github.com` 拉 tarball 编译。
4. huggingface.co 时断时通、hf-mirror 限流 → 魔搭下载；服务器出口带宽约 15.5 MB/s，并行下载无增益。
5. 下载时 curl 自带 `--retry` 会把同一 range 重发并**追加**造成重复字节；旧分片还有内容损坏（尺寸正确但 hash 不对）→ 最终自写分块续传（不用 curl --retry）+ 与魔搭 API `Sha256` 对账，全部修正并通过全量校验。
6. 8080 被占用 → llama 用 18080。
7. systemd 249 `systemctl --user` 返回码异常（见上）。
8. 长上下文方案：48G 卡上 37G 权重+engram 无法同时容纳大 KV → engram 表放 CPU 内存（`-ot per_layer_token_embd=CPU`，62G 内存足够），GPU 留给 KV（默认 `q8_0`，约 11KB/token；可切 `q4_0` 约 6KB/token，见上表）；4 槽 × 320K 总计 1.25M tokens KV 约 13.8 GiB。
9. `llama-server --metrics` 指标前缀为 `llamacpp:` 且需带内部 key 访问 → 面板后端已适配。
10. 客户端（OpenAI 风格，如 WorkBuddy）传 `reasoning_effort=medium` 会被 Qwen4 模板以 400 拒绝（模板只认 off/low/high/xhigh）→ 网关回调 `qwen4_logger.py` 增加映射钩子：`none→off`、`minimal→low`、`medium→high`、`max→xhigh`（含 `output_config.effort` / `thinking.effort`），实测 medium/minimal/max/none 与流式均 200。
11. 机器上其他用户的 `train.py` 占 17G 显存 → `start_llama.sh` 按空闲显存自动选长档/兜底小档（`MIN_FREE_FOR_LONG=42000`）。
12. 控制台大屏实拍图在 `docs/img/panel-monitor.png`，可视化内容与做法详解见 `Qwen4部署与交接文档.md` 第八节。
13. **4×320K + MTP 开 真实需求约 52.4 GiB**（主干 23.3 + 主 KV 13.6 + 索引器 KV 3.4 + 计算缓冲 ~8 + MTP 草稿 ~8 + 视觉 0.86），超出 48G 卡 → 13:29 表现为「关掉后再启动起不来」（llama.cpp `failed to fit` + `cudaMalloc 860.98 MiB failed` → `GGML_ASSERT` abort，systemd 每 5s 重启循环）。修复：关 MTP（`serve.conf` `MTP=0`，当前 4×320K 实测 45,720 MiB ✅）、面板估算按实测重标定、`start_llama.sh` 30 秒内失败自动回退兜底小档（13:39 实测 11s 恢复健康）。

## 十、常见问题

- **面板「启动不起来」/ 一直显示加载中或已停止**：先 `grep start_llama /data/qwen4/logs/llama.log | tail -3` 和 `tail -40 /data/qwen4/logs/llama.log`。若是 `failed to fit …` / `cudaMalloc failed: out of memory` → 该档位显存不够：面板会阻止 >46.5 GiB 的保存，但手动改 `serve.conf` 或测算偏差仍可能触发；启动包装会在 30 秒内自动回退兜底小档（日志有 `自动回退兜底小档` 与 `(fallback from long)`）。按面板预演数字降档（关 MTP / 减槽位 / 换 q4_0 KV）。
- **面板显示「兜底小档」**：两种可能——① 空闲显存 <42000 MiB（有别的任务占卡）；② 长档启动失败被自动回退。看 `llama.log` 最后一条 `start_llama:` 是否有 `(fallback from long)`。显存空出来后点面板「重启」或保存一次配置即可。
- **重启后 502/超时**：模型加载约 6–15 秒，等 `/health` 变 200（面板自动刷新状态）。
- **网关 401**：用的是 `LITELLM_MASTER_KEY`（不是 `LLAMA_INTERNAL_KEY`）。
- **改坏了想还原**：`bash /data/qwen4/run.sh`（幂等；不会覆盖面板与已下载模型）；`serve.conf` 当前实测可用值：`CTX_PER_SLOT=327680 PARALLEL=4 KV_TYPE=q8_0 ENGRAM=cpu MTP=0`。
