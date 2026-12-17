"""
从 Router 两个站点的 /v1/models 生成插件里的模型清单，打包前跑一次：

    python scripts/sync_models.py          # 重写 models/llm/*.yaml、_position.yaml、models/catalog.json
    python scripts/sync_models.py --check  # 只比对，清单过期就 exit 1（给 CI / 发版前自检用）

为什么要生成而不是运行时拉：Dify 只认插件包里的 YAML 作为「预置模型」，安装时就定死了
（官方 OpenRouter 插件也是手写 133 个 YAML）。所以清单在打包时从 Router 同步，
包发出去之后 Router 再上新模型，用户在 Dify 里「添加模型」只填模型名即可，
上下文长度、工具调用、视觉这些能力插件运行时从 /v1/models 自动查，不用手填。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from models.router_client import CLIENT_HEADERS, SITES  # noqa: E402
from models.schema import embedding_yaml, model_filename, model_yaml, rerank_yaml  # noqa: E402

LLM_DIR = ROOT / "models" / "llm"
EMBEDDING_DIR = ROOT / "models" / "text_embedding"
RERANK_DIR = ROOT / "models" / "rerank"
CATALOG = ROOT / "models" / "catalog.json"
SYNC_CATEGORIES = ("chat", "embedding", "rerank")

_CATEGORY_CONFIG = {
    "chat": (LLM_DIR, model_yaml),
    "embedding": (EMBEDDING_DIR, embedding_yaml),
    "rerank": (RERANK_DIR, rerank_yaml),
}


def fetch(site: str, categories: tuple[str, ...] = ("chat",)) -> list[dict]:
    resp = requests.get(f"{SITES[site]}/models", headers=CLIENT_HEADERS, timeout=30)
    resp.raise_for_status()
    # 排除图片等非目标类别、-discount 折扣版（避免在 Dify 预置列表与标准模型重复，用户可在控制台开「折扣优先」或手动添加）
    # 以及带 alias_of 的用户级动态别名（如 mo：两站同名且元数据随用户指向变化，不固化为静态预置模型，需使用时按「添加模型」走 live_models）
    return [
        m
        for m in resp.json()["data"]
        if m.get("category", "chat") in categories
        and not m.get("discount")
        and not m.get("id", "").endswith("-discount")
        and not m.get("alias_of")
    ]


def build(by_site: dict[str, list[dict]], category: str = "chat") -> tuple[dict[str, str], list[str], dict]:
    """返回 (文件名→YAML 文本, 排序后的模型 id, catalog)。排序：各站推荐模型在前，国内站在前。"""
    _, builder = _CATEGORY_CONFIG[category]
    files: dict[str, str] = {}
    catalog: dict[str, dict] = {}
    featured, rest = [], []
    for site, models in by_site.items():
        for m in models:
            if m.get("category", "chat") != category or m.get("alias_of") or m["id"] in catalog:
                continue
            entry: dict = {
                "site": site,
                "category": category,
                "owned_by": m.get("owned_by", ""),
            }
            if category == "chat":
                entry["context_length"] = int(m.get("context_length") or 32768)
                entry["capabilities"] = m.get("capabilities") or []
            elif category == "embedding":
                if m.get("dimensions"):
                    entry["dimensions"] = int(m["dimensions"])
            elif category == "rerank":
                if m.get("max_documents"):
                    entry["max_documents"] = int(m["max_documents"])
            catalog[m["id"]] = entry
            files[model_filename(m["id"])] = yaml.safe_dump(
                builder(m, site), allow_unicode=True, sort_keys=False
            )
            (featured if m.get("featured") else rest).append(m["id"])
    order = featured + rest
    files["_position.yaml"] = yaml.safe_dump(order, allow_unicode=True)
    return files, order, {"models": catalog}


def build_all(by_site: dict[str, list[dict]]) -> tuple[dict[str, dict[str, str]], dict[str, list[str]], dict]:
    """同时生成 chat / embedding / rerank 三类 YAML 清单与统一 catalog。"""
    files_by_cat: dict[str, dict[str, str]] = {}
    orders_by_cat: dict[str, list[str]] = {}
    merged_catalog: dict[str, dict] = {}
    for cat in SYNC_CATEGORIES:
        files, order, cat_catalog = build(by_site, category=cat)
        files_by_cat[cat] = files
        orders_by_cat[cat] = order
        merged_catalog.update(cat_catalog["models"])
    return files_by_cat, orders_by_cat, {"models": merged_catalog}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只比对，不写文件")
    args = ap.parse_args()

    by_site = {site: fetch(site, categories=SYNC_CATEGORIES) for site in SITES}
    files_by_cat, orders_by_cat, catalog = build_all(by_site)
    catalog_text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"

    all_stale: list[str] = []
    all_changed: list[str] = []
    for cat, (target_dir, _) in _CATEGORY_CONFIG.items():
        files = files_by_cat[cat]
        current = {p.name: p.read_text(encoding="utf-8") for p in target_dir.glob("*.yaml")} if target_dir.exists() else {}
        for n in sorted(set(current) - set(files)):
            all_stale.append(f"{target_dir.name}/{n}")
        for n in sorted(n for n, t in files.items() if current.get(n) != t):
            all_changed.append(f"{target_dir.name}/{n}")

    catalog_changed = not CATALOG.exists() or CATALOG.read_text(encoding="utf-8") != catalog_text
    total_models = sum(len(o) for o in orders_by_cat.values())

    if args.check:
        if all_stale or all_changed or catalog_changed:
            print(f"模型清单已过期：新增/变更 {len(all_changed)}，下线 {len(all_stale)}，跑 python scripts/sync_models.py 更新")
            for n in all_changed:
                print("  ~", n)
            for n in all_stale:
                print("  -", n)
            return 1
        print(
            f"模型清单是最新的（共 {total_models} 个：LLM {len(orders_by_cat['chat'])}、"
            f"Embedding {len(orders_by_cat['embedding'])}、Rerank {len(orders_by_cat['rerank'])}）"
        )
        return 0

    for cat, (target_dir, _) in _CATEGORY_CONFIG.items():
        target_dir.mkdir(parents=True, exist_ok=True)
        files = files_by_cat[cat]
        current = {p.name for p in target_dir.glob("*.yaml")}
        for n in sorted(current - set(files)):
            (target_dir / n).unlink()
        for n, text in files.items():
            (target_dir / n).write_text(text, encoding="utf-8")

    CATALOG.write_text(catalog_text, encoding="utf-8")
    print(
        f"已同步 {total_models} 个模型（LLM {len(orders_by_cat['chat'])}、"
        f"Embedding {len(orders_by_cat['embedding'])}、Rerank {len(orders_by_cat['rerank'])}；"
        f"变更 {len(all_changed)}，下线 {len(all_stale)}）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
