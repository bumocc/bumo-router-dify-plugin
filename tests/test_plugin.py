"""
单测：不连网，requests 全部打桩。

    cd integrations/dify-plugin && pip install -r requirements.txt pytest && pytest tests/test_plugin.py
"""

import json
from pathlib import Path

import pytest
import yaml

from dify_plugin.entities.model import AIModelEntity, ModelFeature, ModelPropertyKey
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
)

import models.router_client as rc
from models.llm.llm import BumoRouterLargeLanguageModel
from models.rerank.rerank import BumoRouterRerankModel
from models.schema import (
    ALL_PARAMS,
    IGNORED_HELP,
    display_label,
    embedding_yaml,
    model_filename,
    model_yaml,
    normalize_owner,
    rerank_yaml,
    upstream_params,
)
from models.text_embedding.text_embedding import BumoRouterTextEmbeddingModel
from provider.bumo_router import BumoRouterProvider
from scripts import sync_models

ROOT = Path(__file__).resolve().parent.parent
CN, INTL = rc.SITES["cn"], rc.SITES["intl"]


class FakeResp:
    def __init__(self, status=200, body=None, lines=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self._lines = lines or []
        self.text = json.dumps(self._body)
        self.encoding = "utf-8"
        self.headers = {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_lines(self, *a, **k):
        yield from self._lines

    def close(self):
        pass


@pytest.fixture(autouse=True)
def clean_cache():
    rc._site_cache.clear()
    rc._live_cache.clear()
    yield


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """默认拦下真实 HTTP，要返回数据的用例自己再打桩。异常可能被业务代码吞掉，所以结束时再查一遍。"""
    from dify_plugin.interfaces.model.ai_model import AIModel

    hits = []

    def deny(url, *a, **k):
        hits.append(url)
        raise rc.requests.ConnectionError(f"单测不连网：{url}")

    monkeypatch.setattr(rc.requests, "get", deny)
    monkeypatch.setattr(rc.requests, "post", deny)
    # 干净环境无 tiktoken 缓存时 _get_num_tokens_by_gpt2 会联网拉 vocab.bpe，单测里固定离线估算
    monkeypatch.setattr(AIModel, "_get_num_tokens_by_gpt2", staticmethod(lambda text: max(1, len(text) // 4)))
    yield
    assert not hits, f"单测发出了真实请求：{hits}"


def fake_probe(monkeypatch, status_by_site, body=None):
    calls = []

    def post(url, **kw):
        calls.append((url, kw))
        base = url.rsplit("/chat/completions", 1)[0]
        return FakeResp(status_by_site.get(base, 401), body or {"error": {"message": "x"}})

    monkeypatch.setattr(rc.requests, "post", post)
    return calls


# ---------- 凭证校验 ----------


def test_cn_key_detected(monkeypatch):
    calls = fake_probe(monkeypatch, {CN: 404})
    assert rc.check_key("sk-cn") == CN
    assert len(calls) == 1
    # 探测请求带来源标识，且用不存在的模型名（Router 在解析模型前就返回，不扣费）
    _, kw = calls[0]
    assert kw["headers"]["X-Title"] == "Dify"
    assert kw["json"]["model"] == rc.PROBE_MODEL


def test_intl_key_detected(monkeypatch):
    calls = fake_probe(monkeypatch, {CN: 401, INTL: 404})
    assert rc.check_key("sk-intl") == INTL
    assert [u for u, _ in calls] == [f"{CN}/chat/completions", f"{INTL}/chat/completions"]


def test_wrong_key_has_clear_message(monkeypatch):
    fake_probe(monkeypatch, {CN: 401, INTL: 401})
    with pytest.raises(rc.RouterKeyError, match="API Key 无效.*Invalid API key"):
        rc.check_key("sk-wrong")


def test_empty_key(monkeypatch):
    calls = fake_probe(monkeypatch, {})
    with pytest.raises(rc.RouterKeyError, match="请填写"):
        rc.check_key("  ")
    assert calls == []


def test_zero_balance_points_to_topup(monkeypatch):
    fake_probe(monkeypatch, {CN: 402})
    with pytest.raises(rc.RouterKeyError, match="余额为 0.*router.bumo.cc"):
        rc.check_key("sk-poor")


def test_key_limit_is_not_zero_balance(monkeypatch):
    # Key 达到额度上限同样回 402，但 Key 有效：照常保存，不能报「余额为 0」
    fake_probe(monkeypatch, {CN: 402}, {"error": {"message": "此 API Key 已达每日额度上限", "code": "key_limit_exceeded", "limit": "daily"}})
    assert rc.check_key("sk-capped") == CN


def test_key_limit_at_invoke_keeps_router_message():
    body = json.dumps({"error": {"message": "此 API Key 已达每日额度上限", "code": "key_limit_exceeded", "limit": "daily"}}, ensure_ascii=False)
    assert rc.explain_http_error(402, body) is None
    assert "余额不足" in rc.explain_http_error(402, '{"error": {"message": "Insufficient balance"}}')


def test_key_model_allowlist_passes_check_key(monkeypatch):
    # 配置了模型白名单的 Key 探测占位模型时 Router 返回 403 + model_not_allowed，属于有效 Key，应照常通过
    calls = fake_probe(
        monkeypatch,
        {CN: 403},
        {"error": {"message": "此 API Key 无权调用模型 '__bumo_dify_key_probe__'", "code": "model_not_allowed"}},
    )
    assert rc.check_key("sk-allowlist") == CN
    assert len(calls) == 1


def test_expired_key_reports_expired_immediately(monkeypatch):
    # 已过期的 Key 返回 401 + api_key_expired：站点已确认，不再探国际站，明确提示续期/换 Key
    calls = fake_probe(
        monkeypatch,
        {CN: 401, INTL: 401},
        {"error": {"message": "此 API Key 已过期", "code": "api_key_expired"}},
    )
    with pytest.raises(rc.RouterKeyError, match="已过期.*router.bumo.cc/user/api-keys.*expired"):
        rc.check_key("sk-expired")
    assert len(calls) == 1


def test_expired_key_and_allowlist_at_invoke_keep_router_message():
    expired_body = json.dumps({"error": {"message": "此 API Key 已过期", "code": "api_key_expired"}}, ensure_ascii=False)
    allowlist_body = json.dumps({"error": {"message": "此 API Key 无权调用模型", "code": "model_not_allowed"}}, ensure_ascii=False)
    assert rc.explain_http_error(401, expired_body) is None
    assert rc.explain_http_error(403, allowlist_body) is None
    assert "无效或已删除" in rc.explain_http_error(401, '{"error": {"message": "Invalid or missing API key"}}')


def test_cn_down_still_detects_intl_key(monkeypatch):
    # 国内站 5xx / 连不上时不能挡住有效的国际站 Key
    calls = fake_probe(monkeypatch, {CN: 503, INTL: 404})
    assert rc.check_key("sk-intl") == INTL
    assert len(calls) == 2

    def post(url, **kw):
        if url.startswith(CN):
            raise rc.requests.ConnectionError("down")
        return FakeResp(404)

    monkeypatch.setattr(rc.requests, "post", post)
    assert rc.check_key("sk-intl") == INTL


def test_all_sites_down_reports_connection_failure(monkeypatch):
    fake_probe(monkeypatch, {CN: 503, INTL: 401})
    with pytest.raises(rc.RouterKeyError, match="连接 .*router.bumo.cc.*失败"):
        rc.check_key("sk-intl")


def test_custom_endpoint_5xx_fails_fast(monkeypatch):
    calls = fake_probe(monkeypatch, {"https://my.proxy/v1": 502})
    with pytest.raises(rc.RouterKeyError, match="HTTP 502"):
        rc.check_key("sk", "https://my.proxy/v1")
    assert len(calls) == 1


def test_custom_endpoint_only_probes_it(monkeypatch):
    calls = fake_probe(monkeypatch, {"https://my.proxy/v1": 404})
    assert rc.check_key("sk", "https://my.proxy/v1/chat/completions") == "https://my.proxy/v1"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw",
    ["https://router.bumo.cc", "https://router.bumo.cc/", "https://router.bumo.cc/v1", "https://router.bumo.cc/v1/chat/completions"],
)
def test_normalize_endpoint(raw):
    assert rc.normalize_endpoint(raw) == CN


def test_provider_validate_wraps_error(monkeypatch):
    fake_probe(monkeypatch, {CN: 401, INTL: 401})
    with pytest.raises(CredentialsValidateFailedError, match="API Key 无效"):
        BumoRouterProvider.validate_provider_credentials(None, {"api_key": "sk-wrong"})


def test_provider_validate_ok(monkeypatch):
    fake_probe(monkeypatch, {CN: 404})
    BumoRouterProvider.validate_provider_credentials(None, {"api_key": "sk-ok"})


def test_site_detected_once_per_key(monkeypatch):
    calls = fake_probe(monkeypatch, {CN: 401, INTL: 404})
    for _ in range(3):
        assert rc.resolve_endpoint({"api_key": "sk-intl"}) == INTL
    assert len(calls) == 2


# ---------- 模型清单 ----------

SAMPLE = {
    "cn": [
        {"id": "deepseek/deepseek-flash", "category": "chat", "featured": True, "context_length": 1000000,
         "capabilities": ["tools", "reasoning"], "pricing": {"input": 1, "output": 2, "unit": "/MTok"}},
        {"id": "kimi/kimi-k3", "category": "chat", "context_length": 1048576,
         "capabilities": ["tools", "vision"], "pricing": {"input": 20, "output": 100, "unit": "/MTok"}},
    ],
    "intl": [
        {"id": "gpt-6-astra", "category": "chat", "featured": True, "context_length": 1050000, "owned_by": "OpenAI",
         "capabilities": ["tools", "vision"], "pricing": {"input": 5, "output": 30, "unit": "/MTok"}},
        {"id": "plain-model", "category": "chat", "context_length": 8000, "capabilities": []},
    ],
}


def test_model_yaml_features_and_pricing():
    doc = model_yaml(SAMPLE["cn"][1], "cn")
    assert doc["model"] == "kimi/kimi-k3"
    assert doc["model_properties"] == {"mode": "chat", "context_size": 1048576}
    assert "vision" in doc["features"] and "multi-tool-call" in doc["features"]
    assert doc["pricing"]["currency"] == "RMB"
    assert model_yaml(SAMPLE["intl"][0], "intl")["pricing"]["currency"] == "USD"
    plain = model_yaml(SAMPLE["intl"][1], "intl")
    assert "features" not in plain and "pricing" not in plain
    # max_tokens 上限不超过上下文
    assert next(r for r in plain["parameter_rules"] if r["name"] == "max_tokens")["max"] == 8000
    # 生成的 YAML 能被 SDK 解析
    AIModelEntity(**doc)


def test_every_model_lists_all_params():
    """参数表一致，Dify 切换模型时才不会弹「部分参数无效，已移除」；上游不收的写明不生效。"""
    rules = lambda doc: {r["name"]: r for r in doc["parameter_rules"]}
    gpt = rules(model_yaml(SAMPLE["intl"][0], "intl"))
    claude = rules(model_yaml({"id": "claude-opus-5-5", "owned_by": "Anthropic"}, "intl"))
    cn = rules(model_yaml(SAMPLE["cn"][0], "cn"))
    assert list(gpt) == list(claude) == list(cn) == list(ALL_PARAMS)
    assert gpt["temperature"]["help"] == IGNORED_HELP and "help" not in gpt["max_tokens"]
    assert claude["presence_penalty"]["help"] == IGNORED_HELP and "help" not in claude["temperature"]
    assert not any("help" in r for r in cn.values())
    AIModelEntity(**model_yaml(SAMPLE["intl"][0], "intl"))


def test_upstream_params():
    params = {"temperature": 0.7, "top_p": 0.9, "presence_penalty": 0.1, "frequency_penalty": 0.1, "max_tokens": 100}
    assert upstream_params("gpt-6-astra", "OpenAI", params) == {"max_tokens": 100}
    assert upstream_params("claude-opus-5-5", "Anthropic", params) == {"temperature": 0.7, "max_tokens": 100}
    assert upstream_params("claude-opus-5-5", "Anthropic", {"top_p": 0.9}) == {"top_p": 0.9}
    assert upstream_params("gemini-3.8-flash", "Google", params) == {"temperature": 0.7, "top_p": 0.9, "max_tokens": 100}
    assert upstream_params("deepseek/deepseek-flash", "", params) == params


@pytest.mark.parametrize("model_id,owner,expected", [
    ("gpt-6-astra", "openai", "OpenAI"),
    ("claude-opus-5-5", "ANTHROPIC", "Anthropic"),
    ("gemini-3.8-flash", " google ", "Google"),
    # owned_by 为空或认不出时按 id 前缀兜底
    ("gpt-6-astra", "", "OpenAI"),
    ("o3-mini", None, "OpenAI"),
    ("claude-sonnet-4-5-20250929", "", "Anthropic"),
    ("gemini-3.1-pro-preview", "unknown", "Google"),
    ("deepseek/deepseek-flash", "DeepSeek", "DeepSeek"),
    ("omni-chat", "", ""),
])
def test_normalize_owner(model_id, owner, expected):
    assert normalize_owner(model_id, owner) == expected


def test_owner_normalized_for_params_and_schema():
    """小写 / 空的 owned_by 不能让参数过滤和参数说明静默失效。"""
    params = {"temperature": 0.7, "presence_penalty": 0.1, "max_tokens": 100}
    assert upstream_params("gpt-6-astra", "openai", params) == {"max_tokens": 100}
    assert upstream_params("o3-mini", "", params) == {"max_tokens": 100}
    assert upstream_params("claude-opus-5-5", "", params) == {"temperature": 0.7, "max_tokens": 100}
    for owner in ("openai", ""):
        doc = model_yaml({"id": "gpt-6-astra", "owned_by": owner}, "intl")
        assert doc["label"]["en_US"] == "GPT-6 Astra"
        assert next(r for r in doc["parameter_rules"] if r["name"] == "temperature")["help"] == IGNORED_HELP


@pytest.mark.parametrize("model_id,owner,label", [
    ("gpt-6.3-astra", "OpenAI", "GPT-6.3 Astra"),
    ("gpt-6.2-astra", "OpenAI", "GPT-6.2 Astra"),
    ("gpt-6.2-sol", "OpenAI", "GPT-6.2 Sol"),
    ("gpt-6-astra", "OpenAI", "GPT-6 Astra"),
    ("gpt-6.1-sol", "OpenAI", "GPT-6.1 Sol"),
    ("gpt-5.3-codex", "OpenAI", "GPT-5.3 Codex"),
    ("claude-opus-5-5", "Anthropic", "Claude Opus 5.5"),
    ("claude-fable-5", "Anthropic", "Claude Fable 5"),
    ("gemini-helium", "Google", "Gemini Helium"),
    ("gemini-4-neon", "Google", "Gemini 4 Neon"),
    ("gemini-3.1-pro-preview", "Google", "Gemini 3.1 Pro Preview"),
    ("grok-4.7", "xAI", "Grok 4.7"),
    ("kimi/kimi-k3", "Moonshot", "kimi/kimi-k3"),
    # 非 gpt- 前缀的 OpenAI 模型保持 id，不拼成「GPT-o3」
    ("o3-mini", "OpenAI", "o3-mini"),
    # Claude 的日期快照后缀不进版本号
    ("claude-sonnet-4-5-20250929", "Anthropic", "Claude Sonnet 4.5"),
    ("claude-haiku-4-5-20251001", "", "Claude Haiku 4.5"),
])
def test_display_label(model_id, owner, label):
    assert display_label(model_id, owner) == label


def test_build_orders_featured_first_and_records_site():
    files, order, catalog = sync_models.build(SAMPLE)
    assert order == ["deepseek/deepseek-flash", "gpt-6-astra", "kimi/kimi-k3", "plain-model"]
    assert catalog["models"]["gpt-6-astra"]["site"] == "intl"
    assert model_filename("kimi/kimi-k3") in files
    assert yaml.safe_load(files["_position.yaml"]) == order


def test_fetch_skips_image_models(monkeypatch):
    body = {
        "data": [
            {"id": "a", "category": "chat"},
            {"id": "a-discount", "category": "chat", "discount": True},
            {"id": "b-discount", "category": "chat"},
            {"id": "mo", "category": "chat", "owned_by": "Bumo", "featured": True, "alias_of": "deepseek/deepseek-flash"},
            {"id": "gpt-image-2", "category": "image"},
        ]
    }
    monkeypatch.setattr(sync_models.requests, "get", lambda *a, **k: FakeResp(200, body))
    assert [m["id"] for m in sync_models.fetch("intl")] == ["a"]


def test_build_skips_dynamic_aliases():
    """带 alias_of 的用户级动态别名（如 mo）两站同名且元数据随用户变化，不打进静态预置清单。"""
    files, order, catalog = sync_models.build({
        "cn": [
            {"id": "mo", "category": "chat", "featured": True, "owned_by": "Bumo", "alias_of": "deepseek/deepseek-flash"},
            {"id": "deepseek/deepseek-flash", "category": "chat", "featured": True, "owned_by": "DeepSeek"},
        ],
        "intl": [
            {"id": "mo", "category": "chat", "featured": True, "owned_by": "Bumo", "alias_of": "claude-sonnet-5-5"},
            {"id": "claude-sonnet-5-5", "category": "chat", "featured": True, "owned_by": "Anthropic"},
        ],
    })
    assert order == ["deepseek/deepseek-flash", "claude-sonnet-5-5"]
    assert "mo" not in catalog["models"]
    assert "mo.yaml" not in files


def test_packaged_list_is_consistent():
    """打进包里的 LLM/Embedding/Rerank YAML、_position.yaml、catalog.json 三者一致，且每个 YAML 都能被 SDK 解析。"""
    catalog = json.loads((ROOT / "models" / "catalog.json").read_text())["models"]
    assert "mo" not in catalog
    all_ordered = []
    for sub in ("llm", "text_embedding", "rerank"):
        d = ROOT / "models" / sub
        order = yaml.safe_load((d / "_position.yaml").read_text())
        files = {p.name for p in d.glob("*.yaml")} - {"_position.yaml"}
        assert files == {model_filename(m) for m in order}
        assert len(order) > 0, f"{sub} 预置清单不能为空"
        for f in files:
            AIModelEntity(**yaml.safe_load((d / f).read_text()))
        all_ordered.extend(order)
    assert set(all_ordered) == set(catalog)
    assert {m["site"] for m in catalog.values()} == {"cn", "intl"}
    assert {m["category"] for m in catalog.values()} == {"chat", "embedding", "rerank"}


def test_manifest_and_provider_marketplace_precheck():
    """上架 Dify Marketplace 预检：版本号一致、repo/contact/minimum_dify_version/隐私政策/图标与源码文件均就绪。"""
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    provider = yaml.safe_load((ROOT / "provider" / "bumo_router.yaml").read_text())
    assert manifest["version"] == manifest["meta"]["version"] == rc.PLUGIN_VERSION
    assert manifest["repo"].startswith("https://github.com/")
    assert "@" in manifest["contact"]
    assert manifest["meta"]["minimum_dify_version"]
    assert (ROOT / manifest["privacy"]).exists()
    assert (ROOT / "_assets" / manifest["icon"]).exists()
    tags = manifest.get("tags")
    assert isinstance(tags, list) and len(tags) >= 1
    assert set(tags) <= {
        "agent", "business", "design", "education", "entertainment", "finance",
        "image", "news", "other", "productivity", "rag", "search", "social",
        "travel", "utilities", "videos", "weather",
    }
    assert set(provider["supported_model_types"]) == {"llm", "text-embedding", "rerank"}
    for src in provider["extra"]["python"]["model_sources"]:
        assert (ROOT / src).exists()


# ---------- 调用 ----------


def make_llm():
    schemas = [AIModelEntity(**model_yaml(m, s)) for s, ms in SAMPLE.items() for m in ms]
    return BumoRouterLargeLanguageModel(schemas)


def sse(*events):
    return [f"data: {json.dumps(e)}" for e in events] + ["data: [DONE]"]


def chunk(text, finish=None):
    return {"id": "1", "object": "chat.completion.chunk", "model": "m",
            "choices": [{"index": 0, "delta": {"content": text} if text else {}, "finish_reason": finish}]}


def test_stream_output_is_concatenated(monkeypatch):
    llm = make_llm()
    catalog = {"deepseek/deepseek-flash": {"site": "cn", "owned_by": "DeepSeek"}}
    monkeypatch.setattr(rc, "load_catalog", lambda: catalog)
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: catalog)
    rc._site_cache[rc._key_hash("sk-cn")] = CN

    sent = {}

    def post(url, **kw):
        sent["url"], sent["headers"] = url, kw["headers"]
        sent["body"] = json.loads(kw["data"])
        return FakeResp(200, lines=sse(chunk("Hel"), chunk("lo "), chunk("world"), chunk("", "stop")))

    import dify_plugin.interfaces.model.openai_compatible.llm as oai
    monkeypatch.setattr(oai.requests, "post", post)

    result = list(
        llm._invoke(
            "deepseek/deepseek-flash", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {}, stream=True
        )
    )
    text = "".join(c.delta.message.content or "" for c in result)
    assert text == "Hello world"
    assert sent["url"] == f"{CN}/chat/completions"
    assert sent["headers"]["X-Title"] == "Dify"
    assert sent["headers"]["Authorization"] == "Bearer sk-cn"
    assert sent["body"]["model"] == "deepseek/deepseek-flash" and sent["body"]["stream"] is True


def test_stream_usage_and_error_fallback(monkeypatch):
    """流式末包返回真实 usage（token 用量），以及 401/404 上游错误码映射。"""
    llm = make_llm()
    catalog = {"deepseek/deepseek-flash": {"site": "cn", "owned_by": "DeepSeek"}}
    import models.llm.llm as llm_mod
    import dify_plugin.interfaces.model.openai_compatible.llm as oai

    monkeypatch.setattr(rc, "load_catalog", lambda: catalog)
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: catalog)
    rc._site_cache[rc._key_hash("sk-cn")] = CN

    usage_event = {
        "id": "1",
        "object": "chat.completion.chunk",
        "model": "deepseek/deepseek-flash",
        "choices": [],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    monkeypatch.setattr(
        oai.requests,
        "post",
        lambda *a, **k: FakeResp(200, lines=sse(chunk("ok", "stop"), usage_event)),
    )
    chunks = list(
        llm._invoke("deepseek/deepseek-flash", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {}, stream=True)
    )
    usages = [c.delta.usage for c in chunks if c.delta.usage is not None]
    assert usages and usages[-1].prompt_tokens == 11 and usages[-1].completion_tokens == 7 and usages[-1].total_tokens == 18

    monkeypatch.setattr(
        oai.requests,
        "post",
        lambda *a, **k: FakeResp(404, {"error": {"message": "No provider for model deepseek/deepseek-flash"}}),
    )
    with pytest.raises(InvokeBadRequestError, match="当前站点不提供或已下线"):
        llm._invoke("deepseek/deepseek-flash", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {}, stream=False)

    monkeypatch.setattr(
        oai.requests,
        "post",
        lambda *a, **k: FakeResp(401, {"error": {"message": "Unauthorized"}}),
    )
    with pytest.raises(InvokeBadRequestError, match="API Key 无效"):
        llm._invoke("deepseek/deepseek-flash", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {}, stream=False)


def test_unsupported_params_dropped_at_invoke(monkeypatch):
    """应用里开着上游不收的参数（GPT 的温度 / penalty），调用前去掉，不 400。"""
    llm = make_llm()
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {"gpt-6-astra": {"site": "intl", "owned_by": "OpenAI"}})
    rc._site_cache[rc._key_hash("sk-intl")] = INTL
    sent = {}

    def post(url, **kw):
        sent["body"] = json.loads(kw["data"])
        return FakeResp(200, lines=sse(chunk("ok", "stop")))

    import dify_plugin.interfaces.model.openai_compatible.llm as oai
    monkeypatch.setattr(oai.requests, "post", post)
    params = {"presence_penalty": 0.1, "frequency_penalty": 0.1, "temperature": 0.7, "max_tokens": 100}
    list(llm._invoke("gpt-6-astra", {"api_key": "sk-intl"}, [UserPromptMessage(content="hi")], params))
    assert "presence_penalty" not in sent["body"] and "temperature" not in sent["body"]
    assert sent["body"]["max_tokens"] == 100


def test_cn_key_with_intl_model_is_explained(monkeypatch):
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {"gpt-6-astra": {"site": "intl", "owned_by": "OpenAI"}})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    with pytest.raises(InvokeBadRequestError, match="router.bumo.ai.*router.bumo.cc"):
        make_llm()._invoke("gpt-6-astra", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {})


def test_invalid_key_at_invoke(monkeypatch):
    fake_probe(monkeypatch, {CN: 401, INTL: 401})
    with pytest.raises(InvokeAuthorizationError, match="API Key 无效"):
        make_llm()._invoke("deepseek/deepseek-flash", {"api_key": "sk-x"}, [UserPromptMessage(content="hi")], {})


def test_balance_error_at_invoke_is_translated(monkeypatch):
    import models.llm.llm as llm_mod
    import dify_plugin.interfaces.model.openai_compatible.llm as oai
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {"deepseek/deepseek-flash": {"site": "cn", "owned_by": "DeepSeek"}})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    monkeypatch.setattr(oai.requests, "post", lambda *a, **k: FakeResp(402, {"error": {"message": "Insufficient balance"}}))
    with pytest.raises(InvokeBadRequestError, match="余额不足"):
        make_llm()._invoke("deepseek/deepseek-flash", {"api_key": "sk-cn"}, [UserPromptMessage(content="hi")], {}, stream=False)


# ---------- 新模型（目录里没有）：只填模型名，能力自动查 ----------


def test_customizable_schema_from_live_models(monkeypatch):
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    live = {"data": [{"id": "glm/glm-9", "category": "chat", "context_length": 500000, "capabilities": ["tools", "vision"]}]}
    monkeypatch.setattr(rc.requests, "get", lambda *a, **k: FakeResp(200, live))
    schema = make_llm().get_customizable_model_schema("glm/glm-9", {"api_key": "sk-cn"})
    assert schema.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 500000
    assert ModelFeature.VISION in schema.features and ModelFeature.MULTI_TOOL_CALL in schema.features


def test_add_unknown_model_is_rejected(monkeypatch):
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {})
    fake_probe(monkeypatch, {CN: 404})
    monkeypatch.setattr(rc.requests, "get", lambda *a, **k: FakeResp(200, {"data": []}))
    with pytest.raises(CredentialsValidateFailedError, match="没有模型 nope"):
        make_llm().validate_credentials("nope", {"api_key": "sk-cn"})


def test_add_catalog_model_with_wrong_site_key_is_rejected(monkeypatch):
    # 国内站 Key + 国际站预置模型：保存时就拦下，别等调用时才报
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {"gpt-6-astra": {"site": "intl"}})
    fake_probe(monkeypatch, {CN: 404})
    with pytest.raises(CredentialsValidateFailedError, match="router.bumo.ai.*router.bumo.cc"):
        make_llm().validate_credentials("gpt-6-astra", {"api_key": "sk-cn"})


def test_add_catalog_model_same_site_ok(monkeypatch):
    import models.llm.llm as llm_mod
    monkeypatch.setattr(llm_mod, "load_catalog", lambda: {"deepseek/deepseek-flash": {"site": "cn"}})
    fake_probe(monkeypatch, {CN: 404})
    make_llm().validate_credentials("deepseek/deepseek-flash", {"api_key": "sk-cn"})


# ---------- Embedding 模型 ----------


def make_embedding():
    schemas = [
        AIModelEntity(**embedding_yaml({"id": "zhipu/embedding-3", "pricing": {"input": 0.5, "unit": "/MTok"}}, "cn")),
        AIModelEntity(**embedding_yaml({"id": "text-embedding-3-small", "pricing": {"input": 0.0212, "unit": "/MTok"}}, "intl")),
    ]
    return BumoRouterTextEmbeddingModel(schemas)


def test_normalize_endpoint_strips_embedding_and_rerank():
    assert rc.normalize_endpoint("https://router.bumo.cc/v1/embeddings") == "https://router.bumo.cc/v1"
    assert rc.normalize_endpoint("https://router.bumo.cc/v1/rerank/") == "https://router.bumo.cc/v1"


def test_embedding_invoke_sends_headers_and_sorts_by_index(monkeypatch):
    import models.text_embedding.text_embedding as emb_mod
    monkeypatch.setattr(emb_mod, "load_catalog", lambda: {"zhipu/embedding-3": {"site": "cn", "category": "embedding"}})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    sent = {}

    def post(url, **kw):
        sent["url"], sent["headers"] = url, kw["headers"]
        sent["body"] = json.loads(kw["data"])
        return FakeResp(200, {
            "data": [
                {"index": 1, "embedding": [0.3, 0.4]},
                {"index": 0, "embedding": [0.1, 0.2]},
            ],
            "usage": {"total_tokens": 12},
        })

    monkeypatch.setattr(emb_mod.requests, "post", post)
    res = make_embedding()._invoke("zhipu/embedding-3", {"api_key": "sk-cn"}, ["hello", "world"])
    assert sent["url"] == f"{CN}/embeddings"
    assert sent["headers"]["X-Title"] == "Dify"
    assert sent["headers"]["Authorization"] == "Bearer sk-cn"
    assert sent["body"]["model"] == "zhipu/embedding-3"
    assert res.embeddings == [[0.1, 0.2], [0.3, 0.4]]
    assert res.usage.tokens == 12


def test_embedding_site_mismatch_and_402_explained(monkeypatch):
    import models.text_embedding.text_embedding as emb_mod
    monkeypatch.setattr(emb_mod, "load_catalog", lambda: {"text-embedding-3-small": {"site": "intl", "category": "embedding"}})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    with pytest.raises(InvokeBadRequestError, match="router.bumo.ai.*router.bumo.cc"):
        make_embedding()._invoke("text-embedding-3-small", {"api_key": "sk-cn"}, ["hi"])

    rc._site_cache[rc._key_hash("sk-intl")] = INTL
    monkeypatch.setattr(emb_mod.requests, "post", lambda *a, **k: FakeResp(402, {"error": {"message": "Insufficient balance"}}))
    with pytest.raises(InvokeBadRequestError, match="余额不足"):
        make_embedding()._invoke("text-embedding-3-small", {"api_key": "sk-intl"}, ["hi"])


def test_embedding_validate_credentials_and_custom_schema(monkeypatch):
    import models.text_embedding.text_embedding as emb_mod
    monkeypatch.setattr(emb_mod, "load_catalog", lambda: {})
    fake_probe(monkeypatch, {CN: 404})
    live = {"data": [{"id": "zhipu/embedding-4", "category": "embedding", "context_length": 4096, "max_inputs": 32}]}
    monkeypatch.setattr(rc.requests, "get", lambda *a, **k: FakeResp(200, live))

    make_embedding().validate_credentials("zhipu/embedding-4", {"api_key": "sk-cn"})
    with pytest.raises(CredentialsValidateFailedError, match="没有 Embedding 模型 nope"):
        make_embedding().validate_credentials("nope", {"api_key": "sk-cn"})

    rc._site_cache[rc._key_hash("sk-cn")] = CN
    schema = make_embedding().get_customizable_model_schema("zhipu/embedding-4", {"api_key": "sk-cn"})
    assert schema.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 4096
    assert schema.model_properties[ModelPropertyKey.MAX_CHUNKS] == 32


# ---------- Rerank 模型 ----------


def make_rerank():
    schemas = [
        AIModelEntity(**rerank_yaml({"id": "zhipu/rerank", "pricing": {"input": 0.8, "unit": "/MTok"}}, "cn")),
        AIModelEntity(**rerank_yaml({"id": "mongodb/rerank-3", "pricing": {"input": 0.053, "unit": "/MTok"}}, "intl")),
    ]
    return BumoRouterRerankModel(schemas)


def test_rerank_invoke_preserves_scores_and_filters_threshold(monkeypatch):
    import models.rerank.rerank as rr_mod
    monkeypatch.setattr(rr_mod, "load_catalog", lambda: {"zhipu/rerank": {"site": "cn", "category": "rerank"}})
    rc._site_cache[rc._key_hash("sk-cn")] = CN
    sent = {}

    def post(url, **kw):
        sent["url"], sent["headers"] = url, kw["headers"]
        sent["body"] = json.loads(kw["data"])
        return FakeResp(200, {
            "results": [
                {"index": 1, "relevance_score": 0.92, "document": {"text": "doc-b"}},
                {"index": 0, "relevance_score": 0.35, "document": {"text": "doc-a"}},
            ]
        })

    monkeypatch.setattr(rr_mod.requests, "post", post)
    res = make_rerank()._invoke("zhipu/rerank", {"api_key": "sk-cn"}, "query", ["doc-a", "doc-b"], score_threshold=0.5, top_n=2)
    assert sent["url"] == f"{CN}/rerank"
    assert sent["headers"]["X-Title"] == "Dify"
    assert sent["body"]["top_n"] == 2
    assert len(res.docs) == 1
    assert res.docs[0].index == 1 and res.docs[0].text == "doc-b" and res.docs[0].score == pytest.approx(0.92)


def test_rerank_empty_docs_and_error_translation(monkeypatch):
    import models.rerank.rerank as rr_mod
    monkeypatch.setattr(rr_mod, "load_catalog", lambda: {"zhipu/rerank": {"site": "cn", "category": "rerank"}})
    res = make_rerank()._invoke("zhipu/rerank", {"api_key": "sk-cn"}, "query", [])
    assert res.docs == []

    rc._site_cache[rc._key_hash("sk-cn")] = CN
    monkeypatch.setattr(rr_mod.requests, "post", lambda *a, **k: FakeResp(401, {"error": {"message": "Invalid key"}}))
    with pytest.raises(InvokeAuthorizationError, match="API Key 无效"):
        make_rerank()._invoke("zhipu/rerank", {"api_key": "sk-cn"}, "query", ["doc-a"])


def test_rerank_validate_credentials_and_build_all(monkeypatch):
    import models.rerank.rerank as rr_mod
    monkeypatch.setattr(rr_mod, "load_catalog", lambda: {})
    fake_probe(monkeypatch, {CN: 404})
    live = {"data": [{"id": "zhipu/rerank", "category": "rerank", "max_documents": 128}]}
    monkeypatch.setattr(rc.requests, "get", lambda *a, **k: FakeResp(200, live))
    make_rerank().validate_credentials("zhipu/rerank", {"api_key": "sk-cn"})
    with pytest.raises(CredentialsValidateFailedError, match="没有 Rerank 模型 nope"):
        make_rerank().validate_credentials("nope", {"api_key": "sk-cn"})

    files_by_cat, orders_by_cat, catalog = sync_models.build_all({
        "cn": [
            {"id": "deepseek/deepseek-flash", "category": "chat", "featured": True},
            {"id": "zhipu/embedding-3", "category": "embedding", "dimensions": 2048},
            {"id": "zhipu/rerank", "category": "rerank", "max_documents": 128},
        ],
        "intl": [],
    })
    assert orders_by_cat == {
        "chat": ["deepseek/deepseek-flash"],
        "embedding": ["zhipu/embedding-3"],
        "rerank": ["zhipu/rerank"],
    }
    assert set(catalog["models"]) == {"deepseek/deepseek-flash", "zhipu/embedding-3", "zhipu/rerank"}
    assert "zhipu--embedding-3.yaml" in files_by_cat["embedding"]
    assert "zhipu--rerank.yaml" in files_by_cat["rerank"]
