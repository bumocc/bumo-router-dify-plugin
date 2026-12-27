"""
Bumo Router 连接细节：站点识别、模型目录、请求标识、报错翻译。

Router 有两个站点，Key 和模型都不互通：
  - 国内站 router.bumo.cc：DeepSeek / Kimi / Qwen / GLM / MiniMax ...
  - 国际站 router.bumo.ai：Claude / GPT / Gemini ...
用户在 Dify 里只填一个 Key，插件自己探测 Key 属于哪个站（不让用户选站点）。

探测不花钱：Router 先验 Key、再查 Key 有效期/额度、再查余额、再查模型白名单、最后才解析模型
（lib/v1/proxy/index.ts），拿一个不存在的模型名发请求：
  - 401 + api_key_expired = Key 已过期（明确提示续期/换 Key）
  - 401（其他）= 不是这个站的 Key
  - 402 + key_limit_exceeded = Key 有效但达到额度上限（照常保存）
  - 402（其他）= Key 对但没余额
  - 403 + model_not_allowed = Key 有效且有余额，仅探测模型不在该 Key 白名单内（照常保存）
  - 400 / 404 = Key 对且有余额
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Optional

import requests

PLUGIN_VERSION = "0.1.1"

SITES = {
    "cn": "https://router.bumo.cc/v1",
    "intl": "https://router.bumo.ai/v1",
}
SITE_CONSOLE = {
    "cn": "https://router.bumo.cc",
    "intl": "https://router.bumo.ai",
}
# Router 按 X-Title / HTTP-Referer 认调用方（utils/client-detect.ts），用量页据此按客户端分行
CLIENT_HEADERS = {
    "X-Title": "Dify",
    "HTTP-Referer": "https://dify.ai/",
    "User-Agent": f"bumo-router-dify-plugin/{PLUGIN_VERSION}",
}
PROBE_MODEL = "__bumo_dify_key_probe__"
# Key 额度上限（402）/ 过期（401）/ 模型白名单拦截（403）错误码（Router lib/services/key-limit.ts）
KEY_LIMIT_CODE = "key_limit_exceeded"
KEY_EXPIRED_CODE = "api_key_expired"
MODEL_NOT_ALLOWED_CODE = "model_not_allowed"
CATALOG_PATH = Path(__file__).with_name("catalog.json")
LIVE_TTL = 600

_site_cache: dict[str, str] = {}
_live_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


class RouterKeyError(Exception):
    """Key 无效 / 没余额：给用户看的报错，中英双语。"""


def _key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def normalize_endpoint(url: str) -> str:
    """接受 https://router.bumo.cc、.../v1、.../v1/、.../v1/chat/completions|embeddings|rerank 这几种写法。"""
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/embeddings", "/rerank"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    if not url.endswith("/v1"):
        url += "/v1"
    return url


def load_catalog() -> dict:
    """打包时由 scripts/sync_models.py 生成的模型目录：{model_id: {site, context_length, capabilities, ...}}"""
    with CATALOG_PATH.open(encoding="utf-8") as f:
        return json.load(f)["models"]


def probe(endpoint: str, api_key: str, timeout: float = 15) -> tuple[int, str]:
    resp = requests.post(
        f"{endpoint}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **CLIENT_HEADERS},
        json={"model": PROBE_MODEL, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1},
        timeout=timeout,
    )
    resp.close()
    return resp.status_code, resp.text


def check_key(api_key: str, endpoint: Optional[str] = None) -> str:
    """
    校验 Key 并返回它所在站点的 API 地址。填了自定义地址就只验那一个地址。
    Key 无效、没余额都抛 RouterKeyError（文案直接给用户看）。
    """
    api_key = (api_key or "").strip()
    if not api_key:
        raise RouterKeyError("请填写 API Key / API Key is required")

    candidates = [normalize_endpoint(endpoint)] if endpoint else list(SITES.values())
    # 自动识别时一个站连不上 / 5xx 不能挡住另一个站：记下来接着探，全部不行再报
    unreachable = []
    for url in candidates:
        try:
            status, body = probe(url, api_key)
        except requests.RequestException as e:
            if endpoint:
                raise
            unreachable.append(f"{url}（{type(e).__name__}）")
            continue
        # 已过期的 Key 同样回 401，但站点已确认，直接明确提示续期或新建 Key，不继续探另一站
        if status == 401 and KEY_EXPIRED_CODE in body:
            site = _site_of(url)
            console = SITE_CONSOLE.get(site, url)
            manage = f"{console}/user/api-keys" if site in SITE_CONSOLE else console
            raise RouterKeyError(
                f"API Key 已过期，请到 {manage} 延长有效期或创建新 Key。"
                f" / This API key has expired. Extend its expiration or create a new key at {manage}."
            )
        if status == 401:
            continue
        # Key 额度上限也回 402：Key 本身有效、站点已认出，照常保存，调高上限后即可用
        if status == 402 and KEY_LIMIT_CODE in body:
            return url
        if status == 402:
            site = _site_of(url)
            console = SITE_CONSOLE.get(site, url)
            raise RouterKeyError(
                f"Key 有效，但账户余额为 0，请到 {console} 充值后再保存。"
                f" / The key is valid but the balance is 0. Top up at {console} and save again."
            )
        # 配置了模型白名单的 Key 探测占位模型会回 403 + model_not_allowed：Key 有效且有余额，照常保存
        if status == 403 and MODEL_NOT_ALLOWED_CODE in body:
            return url
        if status in (400, 404):
            return url
        if endpoint:
            raise RouterKeyError(f"连接 {url} 失败（HTTP {status}），请稍后重试 / Failed to reach {url} (HTTP {status})")
        unreachable.append(f"{url}（HTTP {status}）")

    if unreachable:
        failed = "、".join(unreachable)
        raise RouterKeyError(f"连接 {failed} 失败，请稍后重试 / Failed to reach {failed}")
    where = candidates[0] if endpoint else "router.bumo.cc / router.bumo.ai"
    raise RouterKeyError(
        f"API Key 无效：在 {where} 都验证不通过，请到 Router 控制台「API Keys」重新复制。"
        f" / Invalid API key for {where}. Copy it again from the Router console (API Keys)."
    )


def _site_of(url: str) -> str:
    for site, base in SITES.items():
        if base == url:
            return site
    return "custom"


def resolve_endpoint(credentials: dict) -> str:
    """调用模型时用：自定义地址优先，否则按 Key 探测站点（进程内缓存，只探一次）。"""
    custom = (credentials.get("endpoint_url") or "").strip()
    if custom:
        return normalize_endpoint(custom)
    key = _key_hash(credentials.get("api_key", ""))
    with _lock:
        cached = _site_cache.get(key)
    if cached:
        return cached
    url = check_key(credentials.get("api_key", ""))
    with _lock:
        _site_cache[key] = url
    return url


def live_models(endpoint: str, category: str = "chat") -> dict:
    """Router 的 /v1/models（免鉴权），10 分钟缓存。按 category（chat / embedding / rerank）过滤。"""
    now = time.time()
    with _lock:
        hit = _live_cache.get(endpoint)
    if hit and now - hit[0] < LIVE_TTL:
        raw = hit[1]
    else:
        resp = requests.get(f"{endpoint}/models", headers=CLIENT_HEADERS, timeout=15)
        resp.raise_for_status()
        raw = resp.json().get("data", [])
        with _lock:
            _live_cache[endpoint] = (now, raw)
    return {m["id"]: m for m in raw if m.get("category", "chat") == category}


def site_mismatch_message(model: str, model_site: str, key_site: str) -> str:
    want = SITE_CONSOLE[model_site]
    have = SITE_CONSOLE[key_site]
    return (
        f"模型 {model} 在 {want} 提供，当前 Key 属于 {have}。请换用 {have} 的模型，或到 {want} 创建 Key。"
        f" / {model} is served by {want}, but this key belongs to {have}. "
        f"Pick a model from {have}, or create a key at {want}."
    )


def explain_http_error(status: int, body: str) -> Optional[str]:
    """把 Router 的常见错误翻成用户能照做的话；认不出（或服务端已给双语明细，如限额/过期/白名单）返回 None，保留原始报错。"""
    if status == 401 and KEY_EXPIRED_CODE not in body:
        return "API Key 无效或已删除，请到 Router 控制台重新复制 / Invalid or deleted API key"
    if status == 402 and KEY_LIMIT_CODE not in body:
        return "账户余额不足，请到 Router 控制台充值 / Insufficient balance, please top up in the Router console"
    if status == 404 and any(
        marker in body
        for marker in ("No provider for model", "Unknown embedding model", "Unknown rerank model", "not supported")
    ):
        return "这个模型当前站点不提供或已下线，请换一个模型 / This model is not available on this site"
    return None
