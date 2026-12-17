import json
from typing import Optional

import requests
from dify_plugin.entities.model import AIModelEntity, FetchFrom
from dify_plugin.entities.model.rerank import RerankDocument, RerankResult
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.rerank_model import RerankModel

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
from models.schema import rerank_yaml

_SITE_BY_URL = {url: site for site, url in SITES.items()}


class BumoRouterRerankModel(RerankModel):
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
        query: str,
        docs: list[str],
        score_threshold: Optional[float] = None,
        top_n: Optional[int] = None,
        user: Optional[str] = None,
    ) -> RerankResult:
        del user
        if not docs:
            return RerankResult(model=model, docs=[])

        endpoint = self._router_endpoint(model, credentials)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {credentials.get('api_key', '')}",
            **CLIENT_HEADERS,
        }
        payload: dict = {
            "model": credentials.get("endpoint_model_name", model),
            "query": query,
            "documents": docs,
            "return_documents": True,
        }
        if top_n is not None:
            payload["top_n"] = top_n

        try:
            response = requests.post(f"{endpoint}/rerank", headers=headers, data=json.dumps(payload), timeout=60)
        except requests.RequestException as e:
            raise InvokeServerUnavailableError(f"连接 Router 失败 / Failed to reach Router: {e}") from e

        if response.status_code >= 400:
            hint = explain_http_error(response.status_code, response.text)
            if response.status_code == 401:
                raise InvokeAuthorizationError(hint or response.text)
            raise InvokeBadRequestError(hint or f"HTTP {response.status_code}: {response.text}")

        results = response.json().get("results") or []
        rerank_docs: list[RerankDocument] = []
        for item in results:
            index = int(item["index"])
            if index < 0 or index >= len(docs):
                continue
            text = docs[index]
            document = item.get("document")
            if isinstance(document, dict) and document.get("text"):
                text = document["text"]
            elif isinstance(document, str) and document:
                text = document
            score = float(item["relevance_score"])
            if score_threshold is None or score >= score_threshold:
                rerank_docs.append(RerankDocument(index=index, text=text, score=score))

        rerank_docs.sort(key=lambda doc: doc.score, reverse=True)
        return RerankResult(model=model, docs=rerank_docs)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """「添加模型」时调用：只验 Key 与模型归属，不发真实重排请求、不扣费。"""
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
            available = live_models(endpoint, category="rerank")
        except Exception:
            return
        if model not in available:
            raise CredentialsValidateFailedError(
                f"当前站点没有 Rerank 模型 {model}，可用模型见 {endpoint}/models"
                f" / Rerank model {model} is not available, see {endpoint}/models"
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
            info = live_models(endpoint, category="rerank").get(model)
            site = _SITE_BY_URL.get(endpoint, site or "intl")
        except Exception:
            pass
        doc = rerank_yaml(info or {"id": model}, site or "cn")
        return AIModelEntity(**doc, fetch_from=FetchFrom.CUSTOMIZABLE_MODEL)

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {}
