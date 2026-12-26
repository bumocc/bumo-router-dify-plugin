"""Router /v1/models 里的一条模型 → Dify 模型 YAML。打包时（sync_models.py）和运行时（新模型）共用。"""

from __future__ import annotations

import re

CURRENCY = {"cn": "RMB", "intl": "USD"}
MAX_OUTPUT = 65536
# 国际站的 GPT / Claude / Gemini 经 LiteLLM 转给原厂，原厂不收的参数直接 400 而不是忽略：
# GPT-5 起不收 temperature / top_p / penalty，Claude、Gemini 不收 penalty，新版 Claude 的 temperature 和 top_p 不能同传。
# 参数表仍给每个模型列全 —— Dify 切换模型时会把新模型没列的参数删掉并弹「部分参数无效，已移除」，
# 所以不收的参数照列、说明里写明不生效，调用前由 upstream_params 去掉。
IGNORED_BY_OWNER = {
    "OpenAI": ("temperature", "top_p", "presence_penalty", "frequency_penalty"),
    "Anthropic": ("presence_penalty", "frequency_penalty"),
    "Google": ("presence_penalty", "frequency_penalty"),
}
IGNORED_HELP = {
    "zh_Hans": "该模型不支持此参数，开启了也不生效，不影响正常调用",
    "en_US": "Not supported by this model. Ignored if set; calls still work.",
}
CLAUDE_TOP_P_HELP = {
    "zh_Hans": "Claude 不能同时用温度和 Top P，两项都开时只按温度生效",
    "en_US": "Claude can't take temperature and top_p together; temperature wins if both are set.",
}
ALL_PARAMS = ("temperature", "top_p", "max_tokens", "presence_penalty", "frequency_penalty")


def model_filename(model_id: str) -> str:
    return model_id.replace("/", "--") + ".yaml"


# owned_by 认不出时按模型 id 兜底：gpt- / o3 这类 → OpenAI，claude- → Anthropic，gemini- → Google
_OWNER_BY_PREFIX = (
    (re.compile(r"gpt-|o\d"), "OpenAI"),
    (re.compile(r"claude-"), "Anthropic"),
    (re.compile(r"gemini-"), "Google"),
)
_OWNER_BY_NAME = {o.lower(): o for o in IGNORED_BY_OWNER}
_DATE = re.compile(r"\d{8}")


def normalize_owner(model_id: str, owner: str) -> str:
    """厂商名归一成 OpenAI / Anthropic / Google（大小写不敏感，空或认不出时按 id 前缀），其他厂商原样返回。"""
    known = _OWNER_BY_NAME.get((owner or "").strip().lower())
    if known:
        return known
    return next((o for p, o in _OWNER_BY_PREFIX if p.match(model_id)), owner or "")


def display_label(model_id: str, owner: str) -> str:
    """GPT / Claude / Gemini 按官方写法显示（GPT-6.1 Sol、Claude Opus 5.5），国内模型和 o3 这类保持 id。"""
    owner = normalize_owner(model_id, owner)
    parts = model_id.split("-")
    if owner == "OpenAI" and model_id.startswith("gpt-") and len(parts) > 1:
        return " ".join([f"GPT-{parts[1]}", *(p.capitalize() for p in parts[2:])])
    if owner == "Anthropic":
        parts = [p for p in parts if not _DATE.fullmatch(p)]  # 去掉 20250929 这类日期快照后缀
        nums = ".".join(p for p in parts if p.isdigit())
        return " ".join([*(p.capitalize() for p in parts if not p.isdigit()), nums]).strip()
    if owner == "Google":
        return " ".join(p.capitalize() for p in parts)
    if (owner.lower() == "xai" or model_id.startswith("grok-")) and model_id.startswith("grok-"):
        return " ".join(p.capitalize() for p in parts)
    return model_id


def upstream_params(model_id: str, owner: str, params: dict) -> dict:
    """去掉上游不收的参数（Dify 应用里开了也照样能调通）。"""
    owner = normalize_owner(model_id, owner)
    ignored = IGNORED_BY_OWNER.get(owner, ())
    out = {k: v for k, v in params.items() if k not in ignored}
    if owner == "Anthropic" and "temperature" in out:
        out.pop("top_p", None)
    return out


def param_rule(p: str, owner: str, context: int) -> dict:
    """owner 需已经过 normalize_owner。"""
    rule = {"name": p, "use_template": p}
    if p == "max_tokens":
        rule |= {"default": 4096, "min": 1, "max": min(context, MAX_OUTPUT)}
    if p in IGNORED_BY_OWNER.get(owner, ()):
        rule["help"] = dict(IGNORED_HELP)  # 拷一份，否则 YAML 里会生成锚点引用
    elif owner == "Anthropic" and p == "top_p":
        rule["help"] = dict(CLAUDE_TOP_P_HELP)
    return rule


def features_of(capabilities: list[str]) -> list[str]:
    feats = []
    if "tools" in capabilities:
        feats += ["agent-thought", "tool-call", "multi-tool-call", "stream-tool-call"]
    if "vision" in capabilities:
        feats.append("vision")
    return feats


def model_yaml(m: dict, site: str) -> dict:
    context = int(m.get("context_length") or 32768)
    owner = normalize_owner(m["id"], m.get("owned_by", ""))
    doc = {
        "model": m["id"],
        "label": {"en_US": display_label(m["id"], owner)},
        "model_type": "llm",
        "features": features_of(m.get("capabilities") or []),
        "model_properties": {"mode": "chat", "context_size": context},
        "parameter_rules": [param_rule(p, owner, context) for p in ALL_PARAMS],
    }
    if not doc["features"]:
        del doc["features"]
    price = m.get("pricing") or {}
    if price.get("unit") == "/MTok" and "input" in price and "output" in price:
        doc["pricing"] = {
            "input": str(price["input"]),
            "output": str(price["output"]),
            "unit": "0.000001",
            "currency": CURRENCY[site],
        }
    return doc


_EMBEDDING_CONTEXT_SIZE = {
    "zhipu/embedding-3": 3072,
    "text-embedding-3-small": 8191,
    "text-embedding-3-large": 8191,
}
_RERANK_CONTEXT_SIZE = {
    "zhipu/rerank": 4096,
    "mongodb/rerank-3": 32000,
}


def embedding_yaml(m: dict, site: str) -> dict:
    model_id = m["id"]
    context = int(m.get("context_length") or _EMBEDDING_CONTEXT_SIZE.get(model_id, 8191))
    max_chunks = min(int(m.get("max_inputs") or 64), 64)
    doc = {
        "model": model_id,
        "label": {"en_US": model_id},
        "model_type": "text-embedding",
        "model_properties": {
            "context_size": context,
            "max_chunks": max_chunks,
        },
    }
    price = m.get("pricing") or {}
    if price.get("unit") == "/MTok" and "input" in price:
        doc["pricing"] = {
            "input": str(price["input"]),
            "unit": "0.000001",
            "currency": CURRENCY[site],
        }
    return doc


def rerank_yaml(m: dict, site: str) -> dict:
    model_id = m["id"]
    context = int(m.get("context_length") or _RERANK_CONTEXT_SIZE.get(model_id, 4096))
    doc = {
        "model": model_id,
        "label": {"en_US": model_id},
        "model_type": "rerank",
        "model_properties": {
            "context_size": context,
        },
    }
    price = m.get("pricing") or {}
    if price.get("unit") == "/MTok" and "input" in price:
        doc["pricing"] = {
            "input": str(price["input"]),
            "unit": "0.000001",
            "currency": CURRENCY[site],
        }
    return doc
