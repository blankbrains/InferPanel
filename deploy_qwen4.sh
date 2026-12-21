#!/usr/bin/env bash
# =============================================================
# Qwen4-35B-A3B 一键部署脚本（无须 sudo，systemd --user 常驻）
#   组件：llama.cpp (CUDA, sm_89) + LiteLLM 网关
#   适用：Ubuntu 22.04 / RTX 4090D 48G / 驱动已装 / 可出外网
#   用法：bash deploy_qwen4.sh
#   可选环境变量：
#     QUANT=UD-Q4_K_XL    量化档位（可改 UD-Q5_K_XL / UD-Q6_K）
#     CTX_SIZE=524288     总上下文（默认 1 槽 × 512K 稳妥档；可按面板预估改）
#     PARALLEL=1          并发槽位数
# =============================================================
set -euo pipefail

BASE_DIR="${BASE_DIR:-/data/qwen4}"
QUANT="${QUANT:-UD-Q4_K_XL}"
CTX_SIZE="${CTX_SIZE:-524288}"
PARALLEL="${PARALLEL:-1}"
PORT_LLAMA="${PORT_LLAMA:-18080}"
PORT_GATEWAY="${PORT_GATEWAY:-4000}"
HF_REPO="unsloth/Qwen4-35B-A3B-GGUF"
MMPROJ_NAME="mmproj-BF16.gguf"
PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  if "$HOME/miniconda3/bin/python3" -c 'import ensurepip' >/dev/null 2>&1; then
    PYTHON_BIN="$HOME/miniconda3/bin/python3"      # conda 的 python 自带 ensurepip
  else
    PYTHON_BIN="$(command -v python3)"
  fi
fi
NEED_LONG_VRAM_MB=42000
# 本机直连 huggingface.co 不稳定（TLS 被断），统一走 hf-mirror 镜像
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
UNIT_DIR="$HOME/.config/systemd/user"

step(){ echo; echo "===== [$1/7] $2 ====="; }
die(){ echo "[错误] $*" >&2; exit 1; }
note(){ echo "  -> $*"; }
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# -------------------------------------------------------------
step 1 "环境预检"
# -------------------------------------------------------------
command -v nvidia-smi >/dev/null || die "找不到 nvidia-smi"
command -v systemctl >/dev/null || die "找不到 systemctl"
[ -w /data ] || die "/data 不可写"
[ -w "$HOME" ] || die "$HOME 不可写"

FREE_VRAM="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1 | tr -d ' ')"
TOTAL_VRAM="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1 | tr -d ' ')"
note "显存: 总 ${TOTAL_VRAM} MiB, 空闲 ${FREE_VRAM} MiB"
if [ "$FREE_VRAM" -ge "$NEED_LONG_VRAM_MB" ]; then
  note "显存充足 -> 启动时走 长上下文档：${PARALLEL} 槽 × $(( CTX_SIZE / PARALLEL ))（engram 放 CPU 内存 + KV q8_0）"
else
  note "空闲显存 < ${NEED_LONG_VRAM_MB} MiB（可能有别的任务占卡）-> 启动时先用 兜底小档：2 槽 × 128K；停掉占卡任务后 systemctl --user restart qwen4-llama 即自动切到 长上下文档"
fi

AVAIL_GB="$(df -BG --output=avail /data | tail -1 | tr -dc '0-9')"
note "/data 剩余 ${AVAIL_GB} GB（模型约占 40GB）"
[ "$AVAIL_GB" -ge 60 ] || die "/data 剩余空间不足 60GB"

command -v git >/dev/null || die "缺少 git"
# 注意：本机 /usr/bin/nvcc 是旧版 CUDA 11.5（不支持 sm_89），必须优先用 /usr/local/cuda-12.4
NVCC=""
CUDA_ROOT=""
for c in /usr/local/cuda-12.4/bin/nvcc /usr/local/cuda/bin/nvcc; do
  if [ -x "$c" ]; then NVCC="$c"; CUDA_ROOT="$(dirname "$(dirname "$c")")"; break; fi
done
if [ -z "$NVCC" ]; then
  NVCC="$(command -v nvcc || true)"
  [ -n "$NVCC" ] && CUDA_ROOT="$(dirname "$(dirname "$NVCC")")"
fi
[ -n "$NVCC" ] || die "找不到 nvcc"
"$NVCC" --version | grep -qE "release (12|13)" || die "nvcc ($NVCC) 版本过旧，需要 CUDA 12+ 以支持 sm_89"
command -v g++ >/dev/null || die "缺少 g++"
command -v make >/dev/null || die "缺少 make"
note "nvcc: $NVCC ; python: $("$PYTHON_BIN" -V 2>&1) ($PYTHON_BIN)"
"$PYTHON_BIN" -c 'import ensurepip' >/dev/null 2>&1 || die "Python ($PYTHON_BIN) 缺少 ensurepip，无法建 venv"

for p in "$PORT_LLAMA" "$PORT_GATEWAY"; do
  if ss -ltn 2>/dev/null | grep -q ":$p "; then
    die "端口 $p 已被占用，先释放或通过 PORT_LLAMA / PORT_GATEWAY 换端口"
  fi
done

# -------------------------------------------------------------
step 2 "创建目录与 Python 虚拟环境"
# -------------------------------------------------------------
mkdir -p "$BASE_DIR/models" "$BASE_DIR/logs" "$BASE_DIR/litellm"
if [ ! -x "$BASE_DIR/venv/bin/python" ]; then
  "$PYTHON_BIN" -m venv "$BASE_DIR/venv"
fi
"$BASE_DIR/venv/bin/pip" install -q -U pip wheel
note "安装 cmake / hf / modelscope / litellm[proxy]（litellm 依赖较多，可能要 2-5 分钟）..."
"$BASE_DIR/venv/bin/pip" install -q cmake "huggingface_hub[cli]" modelscope "litellm[proxy]"
note "cmake: $("$BASE_DIR/venv/bin/cmake" --version | head -1)"

# -------------------------------------------------------------
step 3 "编译 llama.cpp（CUDA）"
# -------------------------------------------------------------
if [ ! -f "$BASE_DIR/llama.cpp/CMakeLists.txt" ]; then
  if ! timeout 60 git clone --depth 1 https://github.com/ggml-org/llama.cpp "$BASE_DIR/llama.cpp" 2>/dev/null; then
    note "git clone 失败（GitHub 443 不稳定），改用 codeload tarball 下载源码..."
    rm -rf "$BASE_DIR/llama.cpp"
    curl -fL --retry 3 -m 900 -o "$BASE_DIR/llama-src.tar.gz" \
      https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/heads/master
    mkdir -p "$BASE_DIR/llama.cpp"
    tar -xzf "$BASE_DIR/llama-src.tar.gz" -C "$BASE_DIR/llama.cpp" --strip-components=1
    rm -f "$BASE_DIR/llama-src.tar.gz"
  fi
fi
[ -f "$BASE_DIR/llama.cpp/CMakeLists.txt" ] || die "llama.cpp 源码获取失败"
cd "$BASE_DIR/llama.cpp"
if [ ! -x build/bin/llama-server ]; then
  rm -rf build
  "$BASE_DIR/venv/bin/cmake" -B build \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES=89 \
    -DCMAKE_CUDA_COMPILER="$NVCC" \
    -DCUDAToolkit_ROOT="$CUDA_ROOT" \
    -DGGML_CCACHE=OFF \
    -DLLAMA_CURL=OFF \
    -DCMAKE_BUILD_TYPE=Release
  "$BASE_DIR/venv/bin/cmake" --build build -j"$(nproc)" --target llama-server
fi
ls -l build/bin/llama-server

# -------------------------------------------------------------
step 4 "下载模型权重与视觉模块（约 38GB）"
# -------------------------------------------------------------
cd "$BASE_DIR"
MODEL_DIR="$BASE_DIR/models"
HF="$BASE_DIR/venv/bin/hf"
MS="$BASE_DIR/venv/bin/modelscope"
MS_REPO="unsloth/Qwen4-35B-A3B-GGUF"
if ! ls "$MODEL_DIR/$QUANT"/*.gguf >/dev/null 2>&1; then
  # 优先魔搭（本机直连 HF 不稳、hf-mirror 限流）；失败再退回 HF 镜像
  if [ -x "$MS" ]; then
    "$MS" download --model "$MS_REPO" --include "$QUANT/*" --include "$MMPROJ_NAME" --local_dir "$MODEL_DIR" || true
  fi
  if ! ls "$MODEL_DIR/$QUANT"/*.gguf >/dev/null 2>&1; then
    "$HF" download "$HF_REPO" --include "$QUANT/*" --local-dir "$MODEL_DIR"
  fi
fi
if [ ! -f "$MODEL_DIR/$MMPROJ_NAME" ]; then
  "$HF" download "$HF_REPO" --include "$MMPROJ_NAME" --local-dir "$MODEL_DIR"
fi
MODEL_FILE="$(ls "$MODEL_DIR/$QUANT"/*-00001-of-*.gguf 2>/dev/null | head -1 || true)"
[ -z "$MODEL_FILE" ] && MODEL_FILE="$(ls "$MODEL_DIR/$QUANT"/*.gguf 2>/dev/null | head -1 || true)"
[ -n "$MODEL_FILE" ] || die "未找到模型 gguf 文件，请检查下载结果: $MODEL_DIR/$QUANT/"
MMPROJ="$MODEL_DIR/$MMPROJ_NAME"
[ -f "$MMPROJ" ] || die "未找到视觉模块 $MMPROJ"
note "模型文件: $MODEL_FILE"
note "视觉模块: $MMPROJ"

# -------------------------------------------------------------
step 5 "生成密钥、启动包装脚本与 LiteLLM 网关配置"
# -------------------------------------------------------------
ENV_FILE="$BASE_DIR/env"
if [ ! -f "$ENV_FILE" ]; then
  cat > "$ENV_FILE" <<EOF
LLAMA_INTERNAL_KEY=sk-internal-$(openssl rand -hex 16)
LITELLM_MASTER_KEY=sk-qwen4-$(openssl rand -hex 16)
EOF
  chmod 600 "$ENV_FILE"
fi
set -a; . "$ENV_FILE"; set +a

SPEC_FLAGS=""
if "$BASE_DIR/llama.cpp/build/bin/llama-server" --help 2>&1 | grep -q -- "--spec-type"; then
  SPEC_FLAGS="--spec-type draft-mtp --spec-draft-n-max 2"
  note "支持 MTP 投机解码（serve.conf 的 MTP=1 开启 / =0 关闭）"
else
  note "当前 llama.cpp 版本不含 --spec-type，MTP 不可用"
fi

if [ ! -f "$BASE_DIR/serve.conf" ]; then
  cat > "$BASE_DIR/serve.conf" <<EOF
# Qwen4 llama-server 运行参数（控制台可改）
CTX_PER_SLOT=$(( CTX_SIZE / PARALLEL ))
PARALLEL=$PARALLEL
KV_TYPE=q8_0
ENGRAM=cpu
MTP=1
REASONING=auto
REASONING_EFFORT=default
REASONING_BUDGET=-1
MAX_OUTPUT=-1
SHORT_CTX_PER_SLOT=131072
SHORT_PARALLEL=2
MIN_FREE_FOR_LONG=$NEED_LONG_VRAM_MB
EOF
fi

cat > "$BASE_DIR/start_llama.sh" <<EOF
#!/usr/bin/env bash
# 启动包装：读 serve.conf + 探测空闲显存 → 选长档/兜底小档；
# 先按首选档启动，若 30 秒内因显存不足崩溃，自动回退到兜底小档（避免一直崩-重启循环）
set -euo pipefail
BASE_DIR="$BASE_DIR"
LOG="\$BASE_DIR/logs/llama.log"
BIN="\$BASE_DIR/llama.cpp/build/bin/llama-server"
[ -f "\$BASE_DIR/serve.conf" ] && . "\$BASE_DIR/serve.conf"
CTX_PER_SLOT="\${CTX_PER_SLOT:-524288}"
PARALLEL="\${PARALLEL:-1}"
KV_TYPE="\${KV_TYPE:-q8_0}"
ENGRAM="\${ENGRAM:-cpu}"
MTP="\${MTP:-1}"
REASONING="\${REASONING:-auto}"
REASONING_EFFORT="\${REASONING_EFFORT:-default}"
REASONING_BUDGET="\${REASONING_BUDGET:--1}"
MAX_OUTPUT="\${MAX_OUTPUT:--1}"
SHORT_CTX_PER_SLOT="\${SHORT_CTX_PER_SLOT:-131072}"
SHORT_PARALLEL="\${SHORT_PARALLEL:-2}"
MIN_FREE_FOR_LONG="\${MIN_FREE_FOR_LONG:-42000}"
FREE=\$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1 | tr -d ' ')
if [ "\$FREE" -ge "\$MIN_FREE_FOR_LONG" ]; then FIRST=long; else FIRST=short; fi

# 组装 llama-server 参数数组 ARGS[...]，并生成写日志用的 MODE_STATS
build_args() {
  local mode=\$1 slots per total
  if [ "\$mode" = "long" ]; then slots=\$PARALLEL; per=\$CTX_PER_SLOT; else slots=\$SHORT_PARALLEL; per=\$SHORT_CTX_PER_SLOT; fi
  total=\$(( slots * per ))
  local kv=()
  case "\$KV_TYPE" in
    f16) kv=(-ctk f16 -ctv f16) ;;
    q8_0) kv=(-ctk q8_0 -ctv q8_0) ;;
    q8_0+q4_0) kv=(-ctk q8_0 -ctv q4_0) ;;
    q4_0) kv=(-ctk q4_0 -ctv q4_0) ;;
    *) kv=(-ctk q8_0 -ctv q8_0) ;;
  esac
  local eg=(); [ "\$ENGRAM" = "cpu" ] && eg=(-ot per_layer_token_embd=CPU)
  local mtp=(); [ "\$MTP" = "1" ] && [ -n "$SPEC_FLAGS" ] && mtp=($SPEC_FLAGS)
  ARGS=(-m "$MODEL_FILE" --mmproj "$MMPROJ" --alias qwen4-35b-a3b --host 127.0.0.1 --port $PORT_LLAMA --api-key "\${LLAMA_INTERNAL_KEY}" \\
    -ngl 999 -fa on --jinja --metrics "\${mtp[@]}" \\
    -c "\$total" -np "\$slots" "\${kv[@]}" "\${eg[@]}" \\
    -rea "\$REASONING" --reasoning-effort "\$REASONING_EFFORT" --reasoning-budget "\$REASONING_BUDGET" -n "\$MAX_OUTPUT")
  MODE_STATS="\$mode slots=\$slots per_slot=\$per total_ctx=\$total"
}

log_start() {
  echo "[\$(date '+%F %T')] start_llama: free=\${FREE}MiB mode=\${MODE_STATS} kv=\${KV_TYPE} engram=\${ENGRAM} mtp=\${MTP} rea=\${REASONING}/\${REASONING_EFFORT} budget=\${REASONING_BUDGET} maxout=\${MAX_OUTPUT}\${1:-}" >> "\$LOG"
}

build_args "\$FIRST"; log_start ""

if [ "\$FIRST" = "long" ]; then
  T0=\$(date +%s)
  set +e
  "\$BIN" "\${ARGS[@]}" &
  PID=\$!
  wait "\$PID"; RC=\$?
  set -e
  DT=\$(( \$(date +%s) - T0 ))
  if [ "\$RC" -ne 0 ] && [ "\$DT" -lt 30 ]; then
    echo "[\$(date '+%F %T')] start_llama: 长档启动失败（\${DT}s 内退出，rc=\${RC}，通常为显存不足），自动回退兜底小档" >> "\$LOG"
    build_args short; log_start " (fallback from long)"
    exec "\$BIN" "\${ARGS[@]}"
  fi
  exit "\$RC"
else
  exec "\$BIN" "\${ARGS[@]}"
fi
EOF
chmod +x "$BASE_DIR/start_llama.sh"

cat > "$BASE_DIR/litellm/config.yaml" <<EOF
# LiteLLM 网关：对内把请求转给本机 llama-server，对外发一把 key
model_list:
  - model_name: qwen4-35b-a3b
    litellm_params:
      model: openai/qwen4-35b-a3b
      api_base: http://127.0.0.1:$PORT_LLAMA/v1
      api_key: os.environ/LLAMA_INTERNAL_KEY
    model_info: &qwen_info
      max_input_tokens: 1048576     # 原生 1M 上下文（对标 DeepSeek V4 Flash / GPT-6.3 Astra）
      max_output_tokens: 262144     # 思考模式最大输出 256K（非思考 128K）
      supports_vision: true
      supports_function_calling: true
      supports_reasoning: true
  - model_name: claude-sonnet-4-5
    litellm_params:
      model: openai/qwen4-35b-a3b
      api_base: http://127.0.0.1:$PORT_LLAMA/v1
      api_key: os.environ/LLAMA_INTERNAL_KEY
    model_info: &claude_info
      max_input_tokens: 1048576
      max_output_tokens: 131072
      supports_vision: true
      supports_function_calling: true
  - model_name: claude-sonnet-4-5-20250929
    litellm_params:
      model: openai/qwen4-35b-a3b
      api_base: http://127.0.0.1:$PORT_LLAMA/v1
      api_key: os.environ/LLAMA_INTERNAL_KEY
    model_info: *claude_info
  - model_name: claude-haiku-4-5
    litellm_params:
      model: openai/qwen4-35b-a3b
      api_base: http://127.0.0.1:$PORT_LLAMA/v1
      api_key: os.environ/LLAMA_INTERNAL_KEY
    model_info: *claude_info
litellm_settings:
  drop_params: true
  request_timeout: 600
  callbacks: ["qwen4_logger.proxy_handler_instance"]
general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
EOF
note "密钥文件 $ENV_FILE / 启动包装 $BASE_DIR/start_llama.sh / 网关配置 $BASE_DIR/litellm/config.yaml"

# -------------------------------------------------------------
step 6 "写入 systemd --user 服务"
# -------------------------------------------------------------
mkdir -p "$UNIT_DIR"
if command -v loginctl >/dev/null; then
  loginctl enable-linger "$(id -un)" 2>/dev/null || true
fi

cat > "$UNIT_DIR/qwen4-llama.service" <<EOF
[Unit]
Description=Qwen4-35B-A3B llama.cpp server
[Service]
Type=simple
EnvironmentFile=$ENV_FILE
ExecStart=$BASE_DIR/start_llama.sh
Restart=always
RestartSec=5
LimitNOFILE=65535
StandardOutput=append:$BASE_DIR/logs/llama.log
StandardError=append:$BASE_DIR/logs/llama.log
[Install]
WantedBy=default.target
EOF

cat > "$UNIT_DIR/qwen4-gateway.service" <<EOF
[Unit]
Description=Qwen4 LLM Gateway (LiteLLM, Anthropic + OpenAI compatible)
After=qwen4-llama.service
Wants=qwen4-llama.service
[Service]
Type=simple
EnvironmentFile=$ENV_FILE
Environment="PYTHONPATH=$BASE_DIR/litellm"
WorkingDirectory=$BASE_DIR/litellm
ExecStart=$BASE_DIR/venv/bin/litellm --config $BASE_DIR/litellm/config.yaml --host 0.0.0.0 --port $PORT_GATEWAY
Restart=always
RestartSec=5
LimitNOFILE=65535
[Install]
WantedBy=default.target
EOF

cat > "$UNIT_DIR/qwen4-panel.service" <<EOF
[Unit]
Description=Qwen4 Console (monitoring & config panel, :3080)
After=qwen4-llama.service
[Service]
Type=simple
WorkingDirectory=$BASE_DIR/panel
EnvironmentFile=$ENV_FILE
Environment=XDG_RUNTIME_DIR=/run/user/$(id -u)
ExecStart=$BASE_DIR/venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 3080 --log-level warning
Restart=always
RestartSec=5
StandardOutput=append:$BASE_DIR/logs/panel.log
StandardError=append:$BASE_DIR/logs/panel.log
[Install]
WantedBy=default.target
EOF
note "服务文件: $UNIT_DIR/qwen4-llama.service, qwen4-gateway.service, qwen4-panel.service"

# -------------------------------------------------------------
step 7 "启动并验证"
# -------------------------------------------------------------
systemctl --user daemon-reload || true
systemctl --user enable qwen4-llama.service qwen4-gateway.service qwen4-panel.service >/dev/null 2>&1 || true
systemctl --user restart qwen4-llama.service || true   # 本机 systemctl 成功也返回 1，以轮询为准
echo "  -> 等待 llama-server 加载模型（首次约 30-120 秒）..."
READY=0
for i in $(seq 1 90); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 2 "http://127.0.0.1:$PORT_LLAMA/health" || true)"
  if [ "$code" = "200" ]; then READY=1; break; fi
  if [ "$(systemctl --user is-active qwen4-llama.service 2>/dev/null || true)" != "active" ]; then
    echo "[错误] qwen4-llama 启动失败，最近日志："
    tail -n 30 "$BASE_DIR/logs/llama.log" 2>/dev/null || true
    exit 1
  fi
  sleep 2
done
if [ "$READY" = "1" ]; then
  note "llama-server 就绪 (127.0.0.1:$PORT_LLAMA)"
else
  echo "[警告] 180 秒内未就绪，可能仍在加载或显存不足，查看日志: tail -f $BASE_DIR/logs/llama.log"
  systemctl --user status qwen4-llama.service --no-pager 2>/dev/null | tail -5 || true
fi

systemctl --user restart qwen4-gateway.service || true
echo "  -> 等待网关就绪..."
GW_OK=0
for i in $(seq 1 30); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 3 -H "Authorization: Bearer $LITELLM_MASTER_KEY" "http://127.0.0.1:$PORT_GATEWAY/v1/models" || true)"
  if [ "$code" = "200" ]; then GW_OK=1; break; fi
  if [ "$(systemctl --user is-active qwen4-gateway.service 2>/dev/null || true)" != "active" ]; then break; fi
  sleep 2
done
if [ "$GW_OK" != "1" ]; then
  echo "[错误] qwen4-gateway 启动失败，最近日志："
  journalctl --user -u qwen4-gateway.service -n 40 --no-pager 2>/dev/null || true
  exit 1
fi
note "网关就绪 (0.0.0.0:$PORT_GATEWAY)"

if [ -f "$BASE_DIR/panel/app.py" ]; then
  systemctl --user restart qwen4-panel.service || true
  P_OK=0
  for i in $(seq 1 15); do
    code="$(curl -s -o /dev/null -w '%{http_code}' -m 2 "http://127.0.0.1:3080/" || true)"
    [ "$code" = "200" ] && { P_OK=1; break; }
    sleep 2
  done
  [ "$P_OK" = "1" ] && note "控制台就绪 (0.0.0.0:3080)" || echo "[警告] 控制台未就绪，看日志: tail -f $BASE_DIR/logs/panel.log"
else
  echo "[提示] 未找到 $BASE_DIR/panel/app.py，跳过控制台"
fi

LAN_IP="$(hostname -I | awk '{print $1}')"
cat <<EOF

==================================================================
                    部署完成
==================================================================
API Key（两个客户端都用这一把）: $LITELLM_MASTER_KEY

[WorkBuddy / OpenAI 兼容]
  Base URL : http://$LAN_IP:$PORT_GATEWAY/v1
  API Key  : $LITELLM_MASTER_KEY
  模型名    : qwen4-35b-a3b

[Claude Code / Anthropic 协议]
  export ANTHROPIC_BASE_URL=http://$LAN_IP:$PORT_GATEWAY
  export ANTHROPIC_AUTH_TOKEN=$LITELLM_MASTER_KEY
  export ANTHROPIC_MODEL=qwen4-35b-a3b
  export ANTHROPIC_SMALL_FAST_MODEL=qwen4-35b-a3b
  （然后再执行 claude 命令）

[日常运维]（均无需 sudo）
  systemctl --user status qwen4-llama qwen4-gateway
  systemctl --user restart qwen4-llama     # 改参数/释放显存后重启
  systemctl --user restart qwen4-gateway
  tail -f $BASE_DIR/logs/llama.log         # 推理日志
  journalctl --user -u qwen4-gateway -f    # 网关日志
  模型/配置/密钥都在: $BASE_DIR
==================================================================
EOF
