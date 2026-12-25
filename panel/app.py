#!/usr/bin/env python3
"""Qwen4 本地推理控制台 —— 后端 (FastAPI)
   提供：实时监控、服务启停、上下文/槽位调参、请求记录、日志尾部
   仅面向内网使用（无鉴权，建议只在内网开放）
"""
from __future__ import annotations
import json, logging, os, re, subprocess, time
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse

BASE = Path("/data/qwen4")
LLAMA_DIR = BASE / "llama.cpp"
LLAMA_BIN = LLAMA_DIR / "build/bin/llama-server"
RUNTIME_DIR = BASE / "runtime"
PORT_FILE = RUNTIME_DIR / "llama.port"   # start_llama.sh / llama_port.py 启动时写入的实际端口
DEFAULT_LLAMA_PORT = 28080               # 端口文件不存在时的兜底


def llama_port() -> int:
    """当前 llama-server 实际监听端口（每次启动由 llama_port.py 选定并写入 runtime/llama.port）。
    端口冲突自动切换后，面板无需重启即可跟随新端口。"""
    try:
        p = int(PORT_FILE.read_text(encoding="utf-8").strip())
        if 1024 <= p <= 65535:
            return p
    except Exception:
        pass
    return DEFAULT_LLAMA_PORT


def llama_base_url() -> str:
    return f"http://127.0.0.1:{llama_port()}"
LLAMA_LOG = BASE / "logs/llama.log"
REQ_LOG = BASE / "logs/requests.jsonl"
PANEL_LOG = BASE / "logs/panel.log"
CONF = BASE / "serve.conf"
PANEL_DIR = Path(__file__).resolve().parent
ENV = dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    plog(f"控制台后端启动（pid={os.getpid()}，监听 :3080）；面板操作记录开始写入本文件")
    yield

app = FastAPI(title="Qwen4 Console", lifespan=lifespan)

# ---------------------------------------------------------------- panel 自身操作日志
_logger = logging.getLogger("qwen4.panel")
_logger.setLevel(logging.INFO)
_logger.propagate = False
try:
    PANEL_LOG.parent.mkdir(parents=True, exist_ok=True)
    _fh = logging.FileHandler(PANEL_LOG, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    _logger.addHandler(_fh)
except Exception:
    pass


def plog(msg: str, level: str = "info"):
    """写控制台后端日志（/data/qwen4/logs/panel.log）：启动、启停服务、保存配置、异常等"""
    try:
        getattr(_logger, level, _logger.info)(msg)
    except Exception:
        pass

# ---------------------------------------------------------------- helpers
def run(cmd: list[str], timeout: float = 6.0):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=ENV)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as e:  # noqa
        return 1, "", str(e)


def http_get_json(url: str, timeout: float = 2.0):
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return 0, str(e)


def http_get_text(url: str, timeout: float = 2.0, headers: Optional[dict] = None) -> str:
    import urllib.request
    try:
        req = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


def tail_file(path: Path, lines: int = 80, max_bytes: int = 400_000) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            data = f.read().decode("utf-8", "replace")
        return data.splitlines()[-lines:]
    except Exception:
        return []


# ---------------------------------------------------------------- GPU / CPU
def gpu_stats() -> dict[str, Any]:
    q = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,clocks.current.sm"
    rc, out, _ = run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"])
    if rc != 0 or not out:
        return {"ok": False}
    parts = [p.strip() for p in out.splitlines()[0].split(",")]
    def num(x):
        try:
            return float(x)
        except Exception:
            return None
    return {
        "ok": True,
        "name": parts[0],
        "util": num(parts[1]),
        "mem_used_mib": num(parts[2]),
        "mem_total_mib": num(parts[3]),
        "temp": num(parts[4]),
        "power_w": num(parts[5]),
        "power_limit_w": num(parts[6]),
        "fan": num(parts[7]),
        "clock_sm": num(parts[8]),
    }


_cpu_prev: Optional[tuple[int, int]] = None
_cpu_lock = threading.Lock()
def cpu_pct() -> float:
    """CPU 占用率（相对上次调用的增量）。
    加锁保证「读快照 → 更新 _cpu_prev → 算差值」是原子的：/api/live 每 2 秒被前端轮询，
    浏览器多标签页时会有并发调用，旧实现无锁会导致 dt 为负、CPU 曲线偶发掉 0。"""
    global _cpu_prev
    try:
        vals = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        with _cpu_lock:
            prev = _cpu_prev
            _cpu_prev = (total, idle)
        if prev is None:
            return 0.0
        dt, di = total - prev[0], idle - prev[1]
        return round(100.0 * (1 - di / dt), 1) if dt > 0 else 0.0
    except Exception:
        return 0.0


def mem_stats() -> dict[str, float]:
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.strip().split()[0])
    total = info.get("MemTotal", 0) / 1048576
    avail = info.get("MemAvailable", 0) / 1048576
    return {"total_gib": round(total, 1), "used_gib": round(total - avail, 1), "avail_gib": round(avail, 1)}


# ---------------------------------------------------------------- llama metrics
_m_prev: Optional[tuple[float, dict[str, float]]] = None

def llama_metrics() -> dict[str, Any]:
    """读取 llama-server /metrics（prometheus，前缀 llamacpp:），并算瞬时 tok/s"""
    global _m_prev
    _key = os.environ.get("LLAMA_INTERNAL_KEY", "")
    txt = http_get_text(f"{llama_base_url()}/metrics", timeout=1.5,
                        headers={"Authorization": f"Bearer {_key}"} if _key else None)
    vals: dict[str, float] = {}
    for line in txt.splitlines():
        if not line or line.startswith("#"):
            continue
        try:
            head, val = line.rsplit(" ", 1)
            name = head.split("{", 1)[0].strip()
            vals[name] = vals.get(name, 0.0) + float(val)
        except Exception:
            continue

    def g(short: str) -> float:
        return vals.get(f"llamacpp:{short}", vals.get(short, 0.0))

    pred = g("tokens_predicted_total")
    prompt = g("prompt_tokens_total")
    cached = g("prompt_tokens_cached_total")
    now = time.time()
    out: dict[str, Any] = {"ok": bool(vals)}
    # 平均速度：llamacpp:predicted_tokens_seconds 是服务端算的平均吞吐 gauge
    avg_dec = g("predicted_tokens_seconds")
    avg_pre = g("prompt_tokens_seconds")
    if not avg_dec and g("tokens_predicted_seconds_total") > 0:
        avg_dec = pred / g("tokens_predicted_seconds_total")
    if not avg_pre and g("prompt_seconds_total") > 0:
        avg_pre = prompt / g("prompt_seconds_total")
    if _m_prev and vals:
        t0, v0 = _m_prev
        dt = now - t0
        if dt > 0.2:
            out["decode_tps"] = round(max(0.0, pred - v0.get("predicted", pred)) / dt, 1)
            out["prefill_tps"] = round(max(0.0, prompt - v0.get("prompt", prompt)) / dt, 1)
    if vals:
        _m_prev = (now, {"predicted": pred, "prompt": prompt})
    out.update({
        "decode_tps": round(out.get("decode_tps", 0.0), 1),
        "prefill_tps": round(out.get("prefill_tps", 0.0), 1),
        "avg_decode_tps": round(avg_dec, 1),
        "avg_prefill_tps": round(avg_pre, 1),
        "prompt_tokens_total": int(prompt),
        "predicted_tokens_total": int(pred),
        "cached_tokens_total": int(cached),
        "cache_hit_ratio": round(cached / prompt, 3) if prompt > 0 else 0.0,
        "requests_processing": g("requests_processing"),
        "requests_deferred": g("requests_deferred"),
    })
    return out


# ---------------------------------------------------------------- config
DEFAULTS = {
    "CTX_PER_SLOT": "524288",        # 稳妥默认：1 槽 × 512K（实测占约 33.5 GiB，留足余量）
    "PARALLEL": "1",
    "KV_TYPE": "q8_0",
    "ENGRAM": "cpu",
    "MTP": "1",                      # 1 开 MTP 投机解码（约 +25% 速度，多占 ~8GiB 显存）/ 0 关
    "REASONING": "auto",             # auto / on / off（思考模式）
    "REASONING_EFFORT": "default",   # default / low / high / xhigh / off（Qwen4 模板仅接受这几种）
    "REASONING_BUDGET": "-1",        # 思考 token 预算：-1 不限，0 立即结束，N 为预算
    "MAX_OUTPUT": "-1",              # 默认最大输出（请求未带 max_tokens 时的 -n）
    "SHORT_CTX_PER_SLOT": "131072",
    "SHORT_PARALLEL": "2",
    "MIN_FREE_FOR_LONG": "36000",
}
REASONING_MODES = ("auto", "on", "off")
REASONING_EFFORTS = ("default", "low", "high", "xhigh", "off")
VRAM_LIMIT_GIB = 46.5

# KV cache 精度档位 → (K 类型, V 类型)；f16=1.0，q8_0≈0.55，q4_0≈0.30（相对 f16 的每 token 字节系数）
KV_TYPES = {
    "q8_0": ("q8_0", "q8_0"),
    "q8_0+q4_0": ("q8_0", "q4_0"),
    "q4_0": ("q4_0", "q4_0"),
    "f16": ("f16", "f16"),
}
KV_FACTOR = {"f16": 1.0, "q8_0": 0.55, "q4_0": 0.30}

def read_conf() -> dict[str, str]:
    d = dict(DEFAULTS)
    try:
        for line in CONF.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d


def write_conf(d: dict[str, str]):
    lines = ["# Qwen4 llama-server 运行参数（由控制台写入）"]
    lines += [f"{k}={d[k]}" for k in DEFAULTS if k in d]
    CONF.write_text("\n".join(lines) + "\n", encoding="utf-8")


def model_files() -> dict[str, Any]:
    qdir = BASE / "models/UD-Q4_K_XL"
    files = sorted(qdir.glob("*.gguf"))
    sizes = [f.stat().st_size for f in files]
    main = sum(sizes[:-1]) if len(sizes) > 1 else (sizes[0] if sizes else 0)
    engram = sizes[-1] if len(sizes) > 1 else 0
    mm = BASE / "models/mmproj-BF16.gguf"
    mm_size = mm.stat().st_size if mm.exists() else 0
    return {"main": main, "engram": engram, "mmproj": mm_size, "files": [f.name for f in files]}


# 以下系数均按 2026-12-20 llama.cpp 实测（-lv 4 内存明细 + 实际进程占用）标定：
MAIN_KV_F16_B = 25920      # 主 KV(20480) + 稀疏注意力索引器(5440) 每 token 字节数（f16 口径）
DRAFT_KV_F16_B = 2560      # MTP 草稿上下文的 KV+索引器：f16，每 token 字节数
DRAFT_MODEL_B = 0.84 * 2**30   # MTP 草稿模型权重 ~861 MiB
COMPUTE_PER_SLOT_B = 1.0 * 2**30  # 每槽计算缓冲：主模型 1 GiB/slot，开启 MTP 时草稿再 1 GiB/slot
RECURRENT_PER_SLOT_B = 70 * 2**20 # 每槽线性注意力循环状态 ~70 MiB
MISC_B = 0.5 * 2**30       # 运行时杂项固定开销


def estimate(cfg: dict[str, str]) -> dict[str, Any]:
    """估算目标档位实际显存占用（GiB）。基于实测：权重的 engram 表默认在内存，不计入；
    计入主 KV+索引器、MTP 草稿 KV/权重/计算缓冲、每槽计算缓冲与余量校验。"""
    mf = model_files()
    per = int(cfg["CTX_PER_SLOT"]); par = int(cfg["PARALLEL"])
    total_ctx = per * par
    kt, vt = KV_TYPES.get(cfg["KV_TYPE"], ("q8_0", "q8_0"))
    kv_f = (KV_FACTOR[kt] + KV_FACTOR[vt]) / 2
    mtp = str(cfg.get("MTP", "1")) != "0"
    weights = mf["main"] + mf["mmproj"] + (mf["engram"] if cfg["ENGRAM"] == "gpu" else 0)
    kv_main = total_ctx * MAIN_KV_F16_B * kv_f
    draft = (DRAFT_MODEL_B + total_ctx * DRAFT_KV_F16_B) if mtp else 0
    compute = par * COMPUTE_PER_SLOT_B * (2 if mtp else 1)
    rs = par * RECURRENT_PER_SLOT_B
    total = weights + kv_main + draft + compute + rs + MISC_B
    return {
        "weights_gib": round(weights / 2**30, 2),
        "kv_gib": round(kv_main / 2**30, 2),
        "draft_gib": round(draft / 2**30, 2),
        "compute_gib": round((compute + rs) / 2**30, 2),
        "overhead_gib": round((MISC_B) / 2**30, 2),
        "misc_gib": round(MISC_B / 2**30, 2),
        "total_gib": round(total / 2**30, 2),
        "total_ctx": total_ctx,
        "mtp": mtp,
    }


LITELLM_CONF = BASE / "litellm/config.yaml"


def sync_gateway_limits(cfg: dict[str, str]) -> bool:
    """把网关 config.yaml 的 max_input_tokens 同步为**单槽**上下文（CTX_PER_SLOT）。
    注意：不能用 CTX_PER_SLOT × PARALLEL（总上下文）——单个请求最多只能落在 1 个槽里，
    网关若按总上下文放行，512K~总上下文之间的请求会被 llama-server 拒绝
    （ContextWindowExceededError）。返回 True 表示确实改写了文件（调用方据此决定要不要重启网关）。"""
    try:
        per_slot = int(cfg["CTX_PER_SLOT"])
        txt = LITELLM_CONF.read_text(encoding="utf-8")
        new = re.sub(r"max_input_tokens:\s*\d+", f"max_input_tokens: {per_slot}", txt)
        if new == txt:
            return False
        LITELLM_CONF.write_text(new, encoding="utf-8")
        plog(f"[网关] max_input_tokens 已同步为 {per_slot}（单槽上下文，单请求上限）")
        return True
    except Exception as e:  # noqa
        plog(f"[网关] 同步 max_input_tokens 失败（不影响模型服务）：{e}", "warning")
        return False


def profile_runtime() -> dict[str, Any]:
    """从 llama.log 最后一条 start_llama 行解析实际生效的 profile"""
    prof = {"mode": None, "slots": None, "per_slot": None, "total_ctx": None, "free_mib": None}
    for line in reversed(tail_file(LLAMA_LOG, 4000, 800_000)):
        m = re.search(r"start_llama: free=(\d+)MiB mode=(\w+) slots=(\d+) per_slot=(\d+) total_ctx=(\d+)", line)
        if m:
            prof.update({"free_mib": int(m.group(1)), "mode": m.group(2), "slots": int(m.group(3)),
                         "per_slot": int(m.group(4)), "total_ctx": int(m.group(5))})
            break
    return prof


# ---------------------------------------------------------------- requests
_req_cache: dict[str, Any] = {"key": None, "rows": []}
_req_lock = threading.Lock()


def load_requests() -> list[dict[str, Any]]:
    """读取 requests.jsonl **全量**（按 mtime+size 缓存，避免每次轮询重复解析）；按时间升序返回。
    加锁避免多标签页并发轮询时重复解析同一文件；
    key 含 st_ino，日志轮转/重建（inode 变化）时强制重读。

    注意：这里**不做体积截断**（旧实现用 tail_file 限 32MB，超过后静默丢弃最早数据，
    导致 Token 统计/延迟分位数悄悄缺失且无提示）。改为完整读取；文件极大时的内存压力
    由调用方的轮询频率与面板提示兜底（见 req_store_stats）。"""
    try:
        st = REQ_LOG.stat()
    except Exception:
        return []
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    if _req_cache.get("key") == key:
        return _req_cache["rows"]
    with _req_lock:
        if _req_cache.get("key") == key:   # double-check：等锁期间别的请求可能已刷新
            return _req_cache["rows"]
        rows: list[dict[str, Any]] = []
        try:
            with REQ_LOG.open("r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        r = json.loads(ln)
                    except Exception:
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
        except Exception:
            pass
        _req_cache.update({"key": key, "rows": rows})
    return rows


def req_store_stats() -> dict[str, Any]:
    """requests.jsonl 的存储状态（体积 / 行数 / 是否偏大），供面板提示。
    旧实现超 32MB 静默截断丢最早数据；现已改为全量读取，但文件无限增长仍有内存与
    轮询开销压力，这里把体积暴露出去，超过阈值时面板给出"建议归档/轮转"提示。"""
    try:
        st = REQ_LOG.stat()
    except Exception:
        return {"exists": False, "size_mib": 0.0, "lines": 0, "large": False}
    size = st.st_size
    # 行数用平均行宽估算太脆；直接复用已缓存的全量 rows 计数（load_requests 已解析过）
    lines = len(_req_cache.get("rows") or []) or 0
    return {
        "exists": True,
        "size_mib": round(size / 1048576, 2),
        "lines": lines,
        "large": size > 64 * 1048576,   # >64 MiB 视为偏大，建议归档
    }


def _req_num(r: dict[str, Any], k: str) -> int:
    try:
        return int(r.get(k) or 0)
    except Exception:
        return 0


def req_totals() -> dict[str, Any]:
    tot = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "errors": 0}
    for r in load_requests():
        tot["requests"] += 1
        if r.get("status") == "error":
            tot["errors"] += 1
        p = _req_num(r, "prompt_tokens")
        c = _req_num(r, "completion_tokens")
        tot["prompt_tokens"] += p
        tot["completion_tokens"] += c
        tot["cached_tokens"] += _req_num(r, "cached_tokens")
    tot["total_tokens"] = tot["prompt_tokens"] + tot["completion_tokens"]
    return tot


def recent_errors(window_s: int = 3600) -> dict[str, Any]:
    """最近 window_s 秒内的失败请求统计（供监控页顶部错误提示条使用）。
    复用 load_requests() 的 mtime+size 缓存，几乎零成本。"""
    rows = load_requests()
    if not rows:
        return {"count": 0, "window_s": window_s, "latest": None}
    cutoff = time.time() - window_s
    recent = [r for r in rows if float(r.get("ts") or 0) >= cutoff and r.get("status") == "error"]
    if not recent:
        return {"count": 0, "window_s": window_s, "latest": None}
    latest = max(recent, key=lambda r: float(r.get("ts") or 0))
    err = str(latest.get("error") or "").strip()
    return {
        "count": len(recent),
        "window_s": window_s,
        "latest": {
            "ts": latest.get("ts"),
            "error": err[:160],
            "model": latest.get("model"),
        },
    }


# ---------------------------------------------------------------- token 统计
COST_IN_PER_M = 0.4   # Qwen4-35B-A3B 云端参考价（元 / 百万输入 token）
COST_OUT_PER_M = 2.4  # Qwen4-35B-A3B 云端参考价（元 / 百万输出 token）


def _blank_bucket() -> dict[str, Any]:
    return {"requests": 0, "ok": 0, "errors": 0, "prompt": 0, "completion": 0, "total": 0,
            "cached": 0, "duration": 0.0}


def _add_bucket(b: dict[str, Any], r: dict[str, Any]):
    b["requests"] += 1
    if r.get("status") == "error":
        b["errors"] += 1
    else:
        b["ok"] += 1
    p = _req_num(r, "prompt_tokens"); c = _req_num(r, "completion_tokens")
    b["prompt"] += p
    b["completion"] += c
    b["total"] += int(r.get("total_tokens") or (p + c))
    b["cached"] += _req_num(r, "cached_tokens")
    try:
        b["duration"] += float(r.get("duration_s") or 0)
    except Exception:
        pass


def _bucket_out(b: dict[str, Any]) -> dict[str, Any]:
    out = dict(b)
    out["duration"] = round(b["duration"], 2)
    out["avg_total"] = round(b["total"] / b["requests"], 1) if b["requests"] else 0
    out["avg_duration_s"] = round(b["duration"] / b["requests"], 2) if b["requests"] else 0
    out["cache_ratio"] = round(b["cached"] / b["prompt"], 4) if b["prompt"] else 0
    out["cost_ref_cny"] = round(b["prompt"] / 1e6 * COST_IN_PER_M + b["completion"] / 1e6 * COST_OUT_PER_M, 4)
    return out


# ---------------------------------------------------------------- 延迟分位数 / 阶段瀑布
def _pct(sorted_vals: list[float], p: float) -> Optional[float]:
    """线性插值分位数（与 numpy.percentile 默认口径一致）。入参需已升序。"""
    n = len(sorted_vals)
    if not n:
        return None
    if n == 1:
        return round(sorted_vals[0], 3)
    k = (n - 1) * max(0.0, min(1.0, p))
    lo = int(k)
    hi = min(lo + 1, n - 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo), 3)


def _stage_of(r: dict[str, Any]) -> dict[str, Any]:
    """把一条请求拆成链路阶段（秒）：
       first = 请求进入 → 首字（排队 + prefill，即 TTFT；非流式请求等于总耗时）
       gen   = 首字 → 收尾（逐 token 生成 + 回传）
       只统计成功且有 duration_s 的记录；ttft 缺失或超出总耗时时返回 None（前端提示"旧记录未采集"）"""
    if r.get("status") != "error":
        try:
            dur = float(r.get("duration_s") or 0)
        except Exception:
            dur = 0.0
        if dur <= 0:
            return {"stage": None, "reason": "无耗时记录"}
        ttft = r.get("ttft_s")
        try:
            first = float(ttft) if ttft is not None else None
        except Exception:
            first = None
        if first is None:
            return {"stage": None, "reason": "旧记录未采集 TTFT"}
        if first > dur:          # 数据异常（时钟/采集偏差）时钳到总耗时，避免画出负数段
            first = dur
        rest = max(0.0, dur - first)
        if rest <= 0:            # 非流式：TTFT 即总耗时，没有可拆的生成段
            return {"stage": [round(first, 3), 0.0], "reason": "非流式请求（无逐字阶段）"}
        return {"stage": [round(first, 3), round(rest, 3)]}
    return {"stage": None, "reason": "失败请求不计入分位数"}


def client_name(ua: Any) -> str:
    """从 User-Agent 归一化出客户端短名，用于延迟看板按客户端分组。
    UA 形如 "WorkBuddy/5.13.2 WorkBuddy/5.13.2 CLI/2.185.0" 或 "claude-cli/1.0.22 (external)"，
    取第一段的产品名（去掉版本号），大小写不敏感地归一到已知客户端；识别不了就原样截断。
    空 / 缺失统一归为 "未知"（旧记录没采到 UA）。"""
    s = str(ua or "").strip()
    if not s:
        return "未知"
    first = s.split()[0]                      # 取第一段产品名
    name = first.split("/")[0]                # 去掉版本号
    low = name.lower()
    alias = {
        "workbuddy": "WorkBuddy",
        "claude-cli": "Claude Code", "claude": "Claude Code", "claude-code": "Claude Code",
        "cursor": "Cursor", "codebuddy": "CodeBuddy", "codex": "Codex",
        "postmanruntime": "Postman", "postman": "Postman",
        "python-requests": "Python 脚本", "python": "Python 脚本", "curl": "curl",
        "openai": "OpenAI SDK", "litellm": "LiteLLM", "axios": "Axios", "node": "Node",
        "postman": "Postman", "httpie": "HTTPie", "wget": "wget",
    }
    if low in alias:
        return alias[low]
    return name[:24]                          # 未知客户端：截断防超长


def _client_of(r: dict[str, Any]) -> str:
    return client_name(r.get("client"))


def client_breakdown(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按客户端聚合请求数与成功数，供延迟看板的客户端下拉用（按请求数降序）。"""
    agg: dict[str, dict[str, int]] = {}
    for r in rows:
        c = _client_of(r)
        a = agg.setdefault(c, {"client": c, "requests": 0, "ok": 0})
        a["requests"] += 1
        if r.get("status") != "error":
            a["ok"] += 1
    return sorted(agg.values(), key=lambda x: -x["requests"])


def latency_stats(n: int = 200, client: str = "") -> dict[str, Any]:
    """最近 n 条成功请求的耗时 / TTFT / 生成速度分位数（P50 / P90 / P95 / P99），
    并给出各指标的极慢与最快样本，供延迟看板做"离群点排查"。
    client 非空时只统计该客户端的请求（混合负载的 P95 没有意义，需分客户端看）。"""
    rows = load_requests()
    ok = [r for r in rows if r.get("status") != "error"]
    if client and client != "all":
        ok = [r for r in ok if _client_of(r) == client]
    window = ok[-n:] if n > 0 else []

    durs: list[float] = []
    ttfts: list[float] = []
    speeds: list[float] = []
    stages: list[list[float]] = []
    skipped = 0
    for r in window:
        try:
            d = float(r.get("duration_s") or 0)
        except Exception:
            d = 0.0
        if d <= 0:
            skipped += 1
            continue
        durs.append(d)
        try:
            t = r.get("ttft_s")
            if t is not None:
                tf = float(t)
                if tf > 0:
                    ttfts.append(min(tf, d))
        except Exception:
            pass
        try:
            c = int(r.get("completion_tokens") or 0)
            if c > 0:
                speeds.append(c / d)
        except Exception:
            pass
        st = _stage_of(r).get("stage")
        if st:
            stages.append(st)

    def _f(v: Any) -> float:
        """宽容取数：脏字段（字符串 / None）一律当 0，不让单条坏记录拖垮整个看板"""
        try:
            return float(v or 0)
        except Exception:
            return 0.0

    def block(vals: list[float], unit: str) -> dict[str, Any]:
        s = sorted(vals)
        return {
            "n": len(s), "unit": unit,
            "min": round(s[0], 2) if s else None,
            "p50": _pct(s, 0.50), "p90": _pct(s, 0.90),
            "p95": _pct(s, 0.95), "p99": _pct(s, 0.99),
            "max": round(s[-1], 2) if s else None,
            "avg": round(sum(s) / len(s), 2) if s else None,
        }

    slowest = sorted(window, key=lambda r: _f(r.get("duration_s")), reverse=True)[:5]
    fastest = sorted((r for r in window if _f(r.get("duration_s")) > 0),
                     key=lambda r: _f(r.get("duration_s")))[:3]

    def slim(r: dict[str, Any]) -> dict[str, Any]:
        dur = _f(r.get("duration_s"))
        comp = _req_num(r, "completion_tokens")
        ttf = _f(r.get("ttft_s"))
        return {
            "ts": r.get("ts"),
            "duration_s": round(dur, 2),
            "ttft_s": round(ttf, 2) if ttf > 0 else None,
            "completion_tokens": comp,
            "prompt_tokens": _req_num(r, "prompt_tokens"),
            "speed": round(comp / dur, 1) if (dur > 0 and comp > 0) else None,
            "model": r.get("model"),
            "preview": str(r.get("prompt_preview") or r.get("response_preview") or "")[:60],
        }

    # 阶段瀑布的汇总：首字（排队+prefill）与生成两段各自的分位数
    def stage_block(i: int) -> dict[str, Any]:
        return block(sorted(x[i] for x in stages), "s")

    return {
        "n": len(window),
        "ok_total": len(ok),
        "window": len(window),
        "skipped": skipped,
        "duration": block(durs, "s"),
        "ttft": block(ttfts, "s"),
        "speed": block(speeds, "tok/s"),
        "stage_first": stage_block(0),
        "stage_gen": stage_block(1),
        "stages": stages,
        "slowest": [slim(r) for r in slowest],
        "fastest": [slim(r) for r in fastest],
        "client": client,
        "clients": [c["client"] for c in client_breakdown(rows)],
    }


def token_stats(days: int = 14) -> dict[str, Any]:
    rows = load_requests()
    now = time.time()
    today_d = datetime.fromtimestamp(now).date()
    yday_d = today_d - timedelta(days=1)
    day_keys = [(today_d - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    daily_map = {k: _blank_bucket() for k in day_keys}
    hourly = [_blank_bucket() for _ in range(24)]
    td, yd = _blank_bucket(), _blank_bucket()
    d7, d30, all_b = _blank_bucket(), _blank_bucket(), _blank_bucket()
    models_map: dict[str, dict[str, Any]] = {}
    today_rows: list[dict[str, Any]] = []

    for r in rows:
        ts = float(r.get("ts") or 0)
        if ts <= 0:
            continue
        _add_bucket(all_b, r)
        if now - ts <= 7 * 86400:
            _add_bucket(d7, r)
        if now - ts <= 30 * 86400:
            _add_bucket(d30, r)
        try:
            day = datetime.fromtimestamp(ts).date()
        except Exception:
            continue
        k = day.isoformat()
        if k in daily_map:
            _add_bucket(daily_map[k], r)
        if day == today_d:
            _add_bucket(td, r)
            _add_bucket(hourly[datetime.fromtimestamp(ts).hour], r)
            today_rows.append(r)
        elif day == yday_d:
            _add_bucket(yd, r)
        m = r.get("model") or "unknown"
        if m not in models_map:
            models_map[m] = _blank_bucket()
        _add_bucket(models_map[m], r)

    daily = [dict(date=k, **_bucket_out(daily_map[k])) for k in day_keys]
    models = sorted((dict(model=m, **_bucket_out(b)) for m, b in models_map.items()),
                    key=lambda x: x["total"], reverse=True)
    top_today = sorted(today_rows, key=lambda x: int(x.get("total_tokens") or 0), reverse=True)[:8]

    # 观测维度聚合（数据早已采集，此前只在逐条详情里可见，没有汇总视图）：
    #   truncated  = finish_reason=length 的输出被 max_tokens 截断（质量隐患，需醒目）
    #   tool_calls = 工具调用请求（agent 负载占比）
    # 注：思考 token（reasoning_tokens）不在这里聚合——本地 Qwen4 的 usage 不带
    # completion_tokens_details，该字段对本地模型永远为 null，聚合出来恒为 0，无意义。
    trunc_n = tool_n = 0
    for r in rows:
        fr = r.get("finish_reason")
        if fr == "length":
            trunc_n += 1
        elif fr == "tool_calls":
            tool_n += 1
    profile = {
        "truncated": trunc_n,
        "tool_calls": tool_n,
        "total": len(rows),
    }
    return {
        "now": now,
        "today": today_d.isoformat(),
        "days": days,
        "today_stats": _bucket_out(td),
        "yesterday_stats": _bucket_out(yd),
        "last7": _bucket_out(d7),
        "last30": _bucket_out(d30),
        "all": _bucket_out(all_b),
        "daily": daily,
        "hourly": [dict(hour=h, **_bucket_out(hourly[h])) for h in range(24)],
        "models": models,
        "top_today": top_today,
        "profile": profile,
        "cost_ref": {"in_per_m": COST_IN_PER_M, "out_per_m": COST_OUT_PER_M},
        "cost_note": "按 Qwen4-35B-A3B 云端单价估算：输入 ¥0.4 / 百万 tokens，输出 ¥2.4 / 百万 tokens（仅作参考）",
    }


# ---------------------------------------------------------------- API
@app.get("/")
def index():
    return FileResponse(PANEL_DIR / "index.html")


@app.get("/api/live")
def live():
    _, act, _ = run(["systemctl", "--user", "is-active", "qwen4-llama.service"])
    _, gw_act, _ = run(["systemctl", "--user", "is-active", "qwen4-gateway.service"])
    code_h, _ = http_get_json(f"{llama_base_url()}/health", timeout=1.0)
    cfg = read_conf()
    prof = profile_runtime()
    return {
        "ts": time.time(),
        "llama": {"active": act == "active", "health": "ok" if code_h == 200 else ("starting" if act == "active" else "down"),
                  "port": llama_port()},
        "gateway": {"active": gw_act == "active"},
        "gpu": gpu_stats(),
        "sys": {"cpu": cpu_pct(), "mem": mem_stats()},
        "metrics": llama_metrics(),
        "profile": prof,
        "config": cfg,
        "estimate": estimate(cfg),
        "totals": req_totals(),
        "recent_errors": recent_errors(),
        "req_store": req_store_stats(),
    }


@app.get("/api/requests")
def api_requests(
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
    status: str = Query("all"),
    q: str = Query(""),
):
    """分页请求记录（新的在前），可按成功/失败筛选与关键字搜索；每行包含完整字段供详情查看"""
    rows = list(reversed(load_requests()))
    all_rows = rows
    ok_n = sum(1 for r in rows if r.get("status") != "error")
    err_n = len(rows) - ok_n
    if status in ("ok", "error"):
        want_err = status == "error"
        rows = [r for r in rows if (r.get("status") == "error") == want_err]
    if q.strip():
        qq = q.strip().lower()
        rows = [r for r in rows if qq in json.dumps(r, ensure_ascii=False).lower()]
    total = len(rows)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    start = (page - 1) * page_size
    return {
        "rows": rows[start:start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "all_total": len(all_rows),
        "ok_total": ok_n,
        "error_total": err_n,
        "totals": req_totals(),
    }


@app.get("/api/tokens")
def api_tokens(days: int = Query(14, ge=7, le=60)):
    return token_stats(days)


@app.get("/api/latency")
def api_latency(n: int = Query(200, ge=20, le=2000), client: str = Query("")):
    """最近 n 条成功请求的延迟分位数（P50/P90/P95/P99）与阶段瀑布数据；
    client 非空时只统计该客户端（混合负载的分位数没有意义）"""
    return latency_stats(n, client)


@app.get("/api/logs")
def api_logs(name: str = "llama", lines: int = Query(120, ge=10, le=2000)):
    if name == "llama":
        return PlainTextResponse("\n".join(tail_file(LLAMA_LOG, lines)))
    if name == "panel":
        return PlainTextResponse("\n".join(tail_file(PANEL_LOG, lines)))
    if name == "gateway":
        rc, out, err = run(["journalctl", "--user", "-u", "qwen4-gateway.service", "-n", str(lines),
                            "--no-pager", "-o", "short-iso"], timeout=8)
        txt = out or err or "（网关暂无日志）"
        return PlainTextResponse(txt)
    raise HTTPException(400, "unknown log")


def svc_state(unit: str) -> str:
    _, out, _ = run(["systemctl", "--user", "is-active", unit], timeout=5)
    return (out.splitlines() or [""])[0].strip() or "unknown"


def await_state(unit: str, want: str, timeout: float = 12.0) -> bool:
    """本机 systemd 249 的 systemctl 退出码不可靠（成功也返回 1），统一以状态轮询为准"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = svc_state(unit)
        if want == "active" and st == "active":
            return True
        if want == "inactive" and st in ("inactive", "failed", "deactivating"):
            return True
        time.sleep(0.5)
    return False


@app.post("/api/service")
def api_service(payload: dict):
    name = payload.get("name")
    action = payload.get("action")
    if name not in ("llama", "gateway"):
        raise HTTPException(400, "name must be llama|gateway")
    if action not in ("start", "stop", "restart"):
        raise HTTPException(400, "action must be start|stop|restart")
    unit = f"qwen4-{name}.service"
    plog(f"[服务] 收到指令：{action} {unit}")
    _, out, err = run(["systemctl", "--user", action, unit], timeout=25)
    want = "inactive" if action == "stop" else "active"
    ok = await_state(unit, want, 12.0)
    st = svc_state(unit)
    if ok:
        plog(f"[服务] {action} {unit} 完成，当前状态 {st}")
    else:
        plog(f"[服务] {action} {unit} 未达预期，当前状态 {st}；stderr={err[:200]}", "warning")
    return {"ok": ok, "action": action, "state": st, "stdout": out, "stderr": err}


def build_candidate(payload: dict) -> tuple[dict[str, str], dict[str, float]]:
    """把请求参数合并到当前配置并做全部校验（不落盘）"""
    cfg = read_conf()
    try:
        per = int(payload.get("CTX_PER_SLOT", cfg["CTX_PER_SLOT"]))
        par = int(payload.get("PARALLEL", cfg["PARALLEL"]))
        kv = str(payload.get("KV_TYPE", cfg["KV_TYPE"]))
        eng = str(payload.get("ENGRAM", cfg["ENGRAM"]))
        rea = str(payload.get("REASONING", cfg["REASONING"]))
        eff = str(payload.get("REASONING_EFFORT", cfg["REASONING_EFFORT"]))
        bud = int(payload.get("REASONING_BUDGET", cfg["REASONING_BUDGET"]))
        nmax = int(payload.get("MAX_OUTPUT", cfg["MAX_OUTPUT"]))
        mtp = str(payload.get("MTP", cfg.get("MTP", "1")))
    except Exception:
        raise HTTPException(400, "参数格式错误")
    if not (16384 <= per <= 1048576):
        raise HTTPException(400, "每槽上下文需在 16K ~ 1M（1,048,576）之间")
    if per % 4096 != 0:
        raise HTTPException(400, "每槽上下文需为 4096 的整数倍")
    if not (1 <= par <= 8):
        raise HTTPException(400, "槽位数需在 1 ~ 8 之间")
    if per * par > 4 * 1048576:
        raise HTTPException(400, "总上下文过大（上限 4M）")
    if kv not in KV_TYPES:
        raise HTTPException(400, "KV_TYPE 只支持 " + " / ".join(KV_TYPES.keys()))
    if eng not in ("cpu", "gpu"):
        raise HTTPException(400, "ENGRAM 只支持 cpu / gpu")
    if rea not in REASONING_MODES:
        raise HTTPException(400, "思考模式只支持 auto / on / off")
    if eff not in REASONING_EFFORTS:
        raise HTTPException(400, "思考强度只支持 default / low / high / xhigh / off（Qwen4 模板仅接受 low/high/xhigh/off）")
    if not (-1 <= bud <= 1048576):
        raise HTTPException(400, "思考预算需在 -1（不限）~ 1,048,576 之间")
    if nmax != -1 and not (1 <= nmax <= 524288):
        raise HTTPException(400, "输出上限需为 -1（不限）或 1 ~ 524,288")
    if mtp not in ("0", "1"):
        raise HTTPException(400, "MTP 开关只支持 1（开）或 0（关）")
    cfg.update({
        "CTX_PER_SLOT": str(per), "PARALLEL": str(par), "KV_TYPE": kv, "ENGRAM": eng, "MTP": mtp,
        "REASONING": rea, "REASONING_EFFORT": eff, "REASONING_BUDGET": str(bud), "MAX_OUTPUT": str(nmax),
    })
    return cfg, estimate(cfg)


@app.post("/api/config/preview")
def api_config_preview(payload: dict):
    cfg, est = build_candidate(payload)
    return {"ok": True, "config": cfg, "estimate": est, "limit_gib": VRAM_LIMIT_GIB, "fits": est["total_gib"] <= VRAM_LIMIT_GIB}


@app.post("/api/config")
def api_config(payload: dict):
    try:
        cfg, est = build_candidate(payload)
    except HTTPException as e:
        plog(f"[配置] 保存被拒（校验失败）：{e.detail}", "warning")
        raise
    if est["total_gib"] > VRAM_LIMIT_GIB:
        msg = (f"估算显存 {est['total_gib']} GiB 超过 {VRAM_LIMIT_GIB} GiB 安全线（实测标定口径：含索引器 KV / "
               f"MTP 草稿 / 计算缓冲），请减小上下文或槽位、关闭 MTP 或改用 q4_0 KV")
        plog(f"[配置] 保存被拒（超显存安全线）：{msg}", "warning")
        raise HTTPException(400, msg)
    write_conf(cfg)
    gw_changed = sync_gateway_limits(cfg)   # 让网关的 max_input_tokens 跟随新配置，避免上下文口径不一致
    plog(f"[配置] 已保存：{cfg['PARALLEL']} 槽 × {cfg['CTX_PER_SLOT']}（总 {int(cfg['PARALLEL']) * int(cfg['CTX_PER_SLOT'])}）"
         f"，KV={cfg['KV_TYPE']}，engram={cfg['ENGRAM']}，MTP={cfg['MTP']}，思考={cfg['REASONING']}/{cfg['REASONING_EFFORT']}"
         f"，预算={cfg['REASONING_BUDGET']}，最大输出={cfg['MAX_OUTPUT']}，估算 {est['total_gib']} GiB")
    result = {"ok": True, "config": cfg, "estimate": est}
    if payload.get("apply", True):
        run(["systemctl", "--user", "restart", "qwen4-llama.service"], timeout=25)
        result["restarted"] = await_state("qwen4-llama.service", "active", 10.0)
        plog(f"[配置] 已重启 qwen4-llama.service（状态轮询 {'通过' if result['restarted'] else '超时'}）",
             "info" if result["restarted"] else "warning")
        # max_input_tokens 是网关启动时读进内存的，改完 config.yaml 不重启网关不会生效，
        # 否则面板把上下文调小后网关仍按旧值放行大请求，客户端会收到 ContextWindowExceeded。
        if gw_changed:
            run(["systemctl", "--user", "restart", "qwen4-gateway.service"], timeout=25)
            result["gw_restarted"] = await_state("qwen4-gateway.service", "active", 10.0)
            plog(f"[配置] 已重启 qwen4-gateway.service 以应用新的 max_input_tokens"
                 f"（状态轮询 {'通过' if result['gw_restarted'] else '超时'}）",
                 "info" if result["gw_restarted"] else "warning")
        else:
            result["gw_restarted"] = None
            plog("[配置] 网关 max_input_tokens 无变化，跳过网关重启（不影响模型服务）")
    else:
        # 只存盘不应用：把"需要重启网关才生效"这件事明确告诉调用方，避免用户以为已生效
        result["gw_restarted"] = None
        if gw_changed:
            plog("[配置] 已写入新的 max_input_tokens 但未应用（apply=false）；需重启网关才生效", "warning")
    return result


@app.get("/api/config")
def api_get_config():
    cfg = read_conf()
    return {"config": cfg, "estimate": estimate(cfg), "profile": profile_runtime()}
