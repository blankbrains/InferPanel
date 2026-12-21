"""LiteLLM 自定义回调：把每次经网关的请求写入 /data/qwen4/logs/requests.jsonl
   供本地控制台（面板）读取：时间、状态、提示/输出 token、耗时、模型等。
"""
import json
import os
import time

from litellm.integrations.custom_logger import CustomLogger

LOG_PATH = os.environ.get("QWEN4_REQ_LOG", "/data/qwen4/logs/requests.jsonl")
# 是否记录输入/输出内容预览（各截断 200/240 字）。设为 0 则只记用量与参数，不落任何对话内容
PREVIEW_ENABLED = os.environ.get("QWEN4_REQ_PREVIEW", "1") != "0"


def _append(rec):
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _ts(x):
    try:
        return float(x.timestamp())
    except Exception:
        return None


def _to_epoch(x):
    """把 datetime / float / int / ISO 字符串统一成 Unix 秒；取不到返回 None。"""
    if x is None:
        return None
    if isinstance(x, (int, float)):
        v = float(x)
        # 毫秒时间戳（13 位）兜底转换，避免算出几万年的耗时
        return v / 1000.0 if v > 1e11 else v
    try:
        return float(x.timestamp())
    except Exception:
        pass
    try:
        from datetime import datetime as _dt
        s = str(x).replace("Z", "+00:00")
        return _dt.fromisoformat(s).timestamp()
    except Exception:
        return None


def _pick_ttft(kwargs, slo, st, et):
    """取首字延迟（TTFT，秒）= 首个 token 到达时刻 - 请求开始时刻。

    litellm 把 completion_start_time 放在多个位置，且各版本/各协议不一致：
      - kwargs["completion_start_time"]：由 update_environment_variables 在**调用开始时**
        快照进 model_call_details，那时还是 None（实测 6000+ 条记录全为 null 的原因）
      - kwargs["standard_logging_object"]["completion_start_time"]：SLO 里可能带
      - kwargs 上的 logging_obj / litellm_logging_obj 属性：最可靠的实时来源
    所以按可靠性从高到低逐个兜底；全部取不到才返回 None（面板会显示"旧记录未采集 TTFT"）。
    """
    cands = []
    # 1) logging_obj 上的实时属性（最可靠）
    for obj_key in ("litellm_logging_obj", "logging_obj"):
        obj = kwargs.get(obj_key)
        if obj is not None:
            cands.append(getattr(obj, "completion_start_time", None))
    # 2) SLO 里的字段
    if isinstance(slo, dict):
        cands.append(slo.get("completion_start_time"))
        cands.append(slo.get("first_token_time"))
    # 3) kwargs 顶层（多数情况是 None，但非流式/某些版本会有值）
    cands.append(kwargs.get("completion_start_time"))
    cands.append(kwargs.get("first_token_time"))

    for c in cands:
        cts = _to_epoch(c)
        if not cts:
            continue
        if st and cts < st:
            continue          # 时钟偏差 / fallback 复用了上一 attempt 的时间戳，丢弃
        if et and cts > et + 1:
            continue          # 明显异常（晚于结束时间 1 秒以上），丢弃
        val = round(cts - st, 3) if st else None
        if val is not None and val >= 0:
            return val
    return None


# 主流客户端（GPT 风格）的推理强度 → Qwen4 模板支持的档位（low/high/xhigh/off）
_EFFORT_MAP = {"none": "off", "minimal": "low", "medium": "high", "max": "xhigh"}


def _map_effort(v):
    if isinstance(v, str) and v.lower() in _EFFORT_MAP:
        return _EFFORT_MAP[v.lower()]
    return v


def _fix_effort_fields(d):
    """就地修正请求里常见的推理强度字段（reasoning_effort / output_config.effort / thinking.effort）"""
    if not isinstance(d, dict):
        return d
    if "reasoning_effort" in d:
        d["reasoning_effort"] = _map_effort(d["reasoning_effort"])
    for k in ("output_config", "thinking"):
        sub = d.get(k)
        if isinstance(sub, dict) and "effort" in sub:
            sub["effort"] = _map_effort(sub["effort"])
    return d


class Qwen4RequestLogger(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        """网关入口处：把客户端发来的 medium/minimal/max/none 映射成 Qwen4 模板认可的档位"""
        try:
            _fix_effort_fields(data)
            if isinstance(data, dict) and isinstance(data.get("extra_body"), dict):
                _fix_effort_fields(data["extra_body"])
        except Exception:
            pass
        return data

    async def async_pre_call_deployment_hook(self, kwargs, call_type):
        """发往 llama-server 前最后一道修正（覆盖各协议转换后生成的 reasoning_effort）"""
        try:
            if isinstance(kwargs, dict):
                _fix_effort_fields(kwargs)
                if isinstance(kwargs.get("extra_body"), dict):
                    _fix_effort_fields(kwargs["extra_body"])
        except Exception:
            pass
        return kwargs

    @staticmethod
    def _clip(v, limit):
        if v is None:
            return None
        try:
            s = str(v).strip()
        except Exception:
            return None
        return s[:limit] if s else None

    @classmethod
    def _in_preview(cls, messages, limit=200):
        """提取最后一条用户消息（或系统消息）的文本预览，以及消息条数"""
        if not isinstance(messages, list) or not messages:
            return None, 0
        target = None
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                target = m
                break
        if target is None:
            target = messages[-1] if isinstance(messages[-1], dict) else None
        if not target:
            return None, len(messages)
        c = target.get("content")
        if isinstance(c, list):
            parts = []
            for p in c:
                if isinstance(p, dict):
                    t = p.get("type")
                    if t in ("text", "input_text"):
                        parts.append(str(p.get("text") or ""))
                    elif t in ("image_url", "image", "input_image"):
                        parts.append("[图片]")
                    else:
                        parts.append(f"[{t or '内容'}]")
                else:
                    parts.append(str(p))
            text = " ".join(parts)
        else:
            text = "" if c is None else str(c)
        return cls._clip(text, limit), len(messages)

    @classmethod
    def _out_preview(cls, resp, limit=240):
        """提取回复正文 / 思考内容预览（流式聚合对象结构不同，取不到就返回 None）"""
        content = reasoning = None
        finish = None
        try:
            choices = getattr(resp, "choices", None)
            if choices is None and isinstance(resp, dict):
                choices = resp.get("choices")
            if choices:
                ch0 = choices[0]
                if isinstance(ch0, dict):
                    finish = ch0.get("finish_reason")
                    msg = ch0.get("message") or {}
                else:
                    finish = getattr(ch0, "finish_reason", None)
                    msg = getattr(ch0, "message", None)
                if isinstance(msg, dict):
                    content = msg.get("content")
                    reasoning = msg.get("reasoning_content")
                elif msg is not None:
                    content = getattr(msg, "content", None)
                    reasoning = getattr(msg, "reasoning_content", None)
        except Exception:
            pass
        return cls._clip(content, limit), cls._clip(reasoning, limit), finish

    def _record(self, kwargs, start_time, end_time, status, response_obj=None):
        slo = kwargs.get("standard_logging_object") or {}
        if not isinstance(slo, dict):
            slo = {}
        usage = {}
        resp = response_obj if response_obj is not None else kwargs.get("response_obj")
        if isinstance(resp, dict) and not hasattr(resp, "usage"):
            usage = resp.get("usage") or {}
        try:
            u = getattr(resp, "usage", None)
            if u is not None:
                usage = u.model_dump() if hasattr(u, "model_dump") else dict(u)
        except Exception:
            usage = usage if isinstance(usage, dict) else {}
        if not usage:
            usage = {
                "prompt_tokens": slo.get("prompt_tokens"),
                "completion_tokens": slo.get("completion_tokens"),
                "total_tokens": slo.get("total_tokens"),
            }
        # 缓存命中 / 思考 token 明细（新版 usage 带 details；没有则为 None）
        def _detail(name: str, key: str):
            sub = usage.get(name)
            if isinstance(sub, dict):
                return sub.get(key)
            return getattr(sub, key, None) if sub is not None else None
        cached_tokens = _detail("prompt_tokens_details", "cached_tokens")
        reasoning_tokens = _detail("completion_tokens_details", "reasoning_tokens")
        st, et = _ts(start_time), _ts(end_time)
        dur = round(et - st, 3) if (st and et) else None
        ttft = _pick_ttft(kwargs, slo, st, et)
        model = kwargs.get("model") or slo.get("model")
        opt = kwargs.get("optional_params") if isinstance(kwargs.get("optional_params"), dict) else {}
        lit = kwargs.get("litellm_params") if isinstance(kwargs.get("litellm_params"), dict) else {}
        def _pick(k, *srcs):
            for s in srcs:
                if isinstance(s, dict) and s.get(k) is not None:
                    return s.get(k)
            return kwargs.get(k)
        messages = kwargs.get("messages") or (kwargs.get("input") if isinstance(kwargs.get("input"), list) else None)
        in_prev, msg_count = self._in_preview(messages)
        out_prev, reasoning_prev, finish = self._out_preview(resp)
        if not PREVIEW_ENABLED:
            in_prev = out_prev = reasoning_prev = None
        # 客户端标识（User-Agent，便于分辨 Claude Code / WorkBuddy / 脚本）
        ua = None
        try:
            psr = kwargs.get("proxy_server_request") or {}
            hdrs = psr.get("headers") if isinstance(psr, dict) else None
            if isinstance(hdrs, dict):
                for hk, hv in hdrs.items():
                    if str(hk).lower() == "user-agent":
                        ua = str(hv)
                        break
        except Exception:
            pass
        return {
            "ts": et or time.time(),
            "id": kwargs.get("litellm_call_id") or slo.get("litellm_call_id") or slo.get("id"),
            "status": status,
            "model": model,
            "model_group": kwargs.get("model_group") or slo.get("model_group"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "cached_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens,
            "duration_s": dur,
            "ttft_s": ttft,
            "stream": bool(kwargs.get("stream")),
            "call_type": kwargs.get("call_type"),
            "finish_reason": finish or slo.get("finish_reason"),
            "max_tokens": _pick("max_tokens", opt, lit),
            "temperature": _pick("temperature", opt, lit),
            "reasoning_effort": _pick("reasoning_effort", opt, lit),
            "messages": msg_count or None,
            "prompt_preview": in_prev,
            "response_preview": out_prev,
            "reasoning_preview": reasoning_prev,
            "client": self._clip(ua, 100),
        }

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            _append(self._record(kwargs, start_time, end_time, "ok", response_obj=response_obj))
        except Exception:
            pass

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        try:
            rec = self._record(kwargs, start_time, end_time, "error", response_obj=response_obj)
            slo = kwargs.get("standard_logging_object") or {}
            if isinstance(slo, dict):
                rec["error"] = str(slo.get("error_str") or "")[:300]
            _append(rec)
        except Exception:
            pass


proxy_handler_instance = Qwen4RequestLogger()
