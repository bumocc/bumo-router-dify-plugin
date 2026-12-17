import json
from typing import Optional

import requests
from dify_plugin.entities.model import AIModelEntity, FetchFrom
from dify_plugin.entities.model.text_embedding import TextEmbeddingResult
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.openai_compatible.text_embedding import OAICompatEmbeddingModel
from dify_plugin.interfaces.model.text_embedding_model import EmbeddingInputType

from models.router_client import (
    CLIENT_HEADERS,
    SITES,
    RouterKeyError,
    check_key,
    explain_http_error,
    live_models,
    load_catalog,
    normalize_endpoint,
    resolve_endpoint,
    site_mismatch_message,
)
from models.schema import embedding_yaml

_SITE_BY_URL = {url: site for site, url in SITES.items()}


class BumoRouterTextEmbeddingModel(OAICompatEmbeddingModel):
    def _router_endpoint(self, model: str, credentials: dict) -> str:
        try:
            endpoint = resolve_endpoint(credentials)
        except RouterKeyError as e:
            raise InvokeAuthorizationError(str(e)) from e

        key_site = _SITE_BY_URL.get(endpoint)
        model_site = load_catalog().get(model, {}).get("site")
        if key_site and model_site and model_site != key_site:
            raise InvokeBadRequestError(site_mismatch_message(model, model_site, key_site))
        return endpoint

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: Optional[str] = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> TextEmbeddingResult:
        del input_type
        endpoint = self._router_endpoint(model, credentials)
        creds = dict(credentials, endpoint_url=endpoint)

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {creds.get('api_key', '')}",
            **CLIENT_HEADERS,
        }
        context_size = self._get_context_size(model, creds)
        max_chunks = self._get_max_chunks(model, creds)

        inputs: list[str] = []
        for text in texts:
            num_tokens = self._get_num_tokens_by_gpt2(text)
            if num_tokens >= context_size:
                cutoff = int((len(text) * context_size) // num_tokens)
                inputs.append(text[:cutoff])
            else:
                inputs.append(text)

        batched_embeddings: list[list[float]] = []
        used_tokens = 0
        url = f"{endpoint}/embeddings"

        for i in range(0, len(inputs), max_chunks):
            payload: dict = {
                "input": inputs[i : i + max_chunks],
                "model": creds.get("endpoint_model_name", model),
                "encoding_format": "float",
            }
            if user:
                payload["user"] = user

            try:
                response = requests.post(url, headers=headers, data=json.dumps(payload), timeout=(10, 300))
            except requests.RequestException as e:
                raise InvokeServerUnavailableError(f"连接 Router 失败 / Failed to reach Router: {e}") from e

            if response.status_code >= 400:
                hint = explain_http_error(response.status_code, response.text)
                if response.status_code == 401:
                    raise InvokeAuthorizationError(hint or response.text)
                raise InvokeBadRequestError(hint or f"HTTP {response.status_code}: {response.text}")

            data = response.json()
            items = sorted(data.get("data", []), key=lambda item: item.get("index", 0))
            batched_embeddings.extend(item["embedding"] for item in items)
            used_tokens += int((data.get("usage") or {}).get("total_tokens", 0))

        usage = self._calc_response_usage(model=model, credentials=creds, tokens=used_tokens)
        return TextEmbeddingResult(embeddings=batched_embeddings, usage=usage, model=model)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """「添加模型」时调用：只验 Key 与模型归属，不发真实向量请求、不扣费。"""
        try:
            endpoint = check_key(credentials.get("api_key", ""), credentials.get("endpoint_url") or None)
        except RouterKeyError as e:
            raise CredentialsValidateFailedError(str(e)) from e
        except Exception as e:
            raise CredentialsValidateFailedError(f"连接 Router 失败 / Failed to reach Router: {e}") from e

        model_site = load_catalog().get(model, {}).get("site")
        if model_site:
            key_site = _SITE_BY_URL.get(endpoint)
            if key_site and model_site != key_site:
                raise CredentialsValidateFailedError(site_mismatch_message(model, model_site, key_site))
            return
        try:
            available = live_models(endpoint, category="embedding")
        except Exception:
            return
        if model not in available:
            raise CredentialsValidateFailedError(
                f"当前站点没有 Embedding 模型 {model}，可用模型见 {endpoint}/models"
                f" / Embedding model {model} is not available, see {endpoint}/models"
            )

    def get_customizable_model_schema(self, model: str, credentials: dict) -> Optional[AIModelEntity]:
        info = None
        site = load_catalog().get(model, {}).get("site")
        try:
            endpoint = (
                normalize_endpoint(credentials["endpoint_url"])
                if credentials.get("endpoint_url")
                else resolve_endpoint(credentials)
            )
            info = live_models(endpoint, category="embedding").get(model)
            site = _SITE_BY_URL.get(endpoint, site or "intl")
        except Exception:
            pass
        doc = embedding_yaml(info or {"id": model}, site or "cn")
        return AIModelEntity(**doc, fetch_from=FetchFrom.CUSTOMIZABLE_MODEL)
