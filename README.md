# Bumo Router for Dify

**One API key, every model.** Use LLM, reasoning, vision, embedding, and rerank models across DeepSeek, Kimi, Qwen, GLM, MiniMax, Claude, GPT, Gemini and more in Dify through [Bumo Router](https://router.bumo.ai) — no per-vendor plugins, no per-vendor top-ups, no typing model names and context sizes by hand.

## Setup (3 steps)

1. Install **Bumo Router** from the Dify Marketplace (or upload the `.difypkg` file).
2. Create an API key at [router.bumo.ai](https://router.bumo.ai/user/api-keys).
3. In Dify go to **Integrations → Model Provider → Bumo Router → Add API Key** (on earlier versions: **Settings → Model Provider → Bumo Router → Setup**), paste the key and save.

That's it. The LLM, Embedding, and Rerank models show up in Dify with context length, tool calling and vision support already filled in — nothing to type by hand.

## Models

| Category | Representative Models |
| --- | --- |
| LLM / Reasoning / Vision | Claude, GPT, Gemini, Grok, DeepSeek, Kimi, Qwen, GLM |
| Embedding | `text-embedding-3-small`, `text-embedding-3-large` |
| Rerank | `mongodb/rerank-3` |

The full, current list is at `https://router.bumo.ai/v1/models`.

**A model launched after this plugin version?** Click **Add Model**, type the model name (for example `claude-sonnet-5-5` or `text-embedding-3-small`) and your key. Context length, tool calling and vision are looked up from Bumo Router automatically.

## Features

- **Full model types**: LLM (chat / reasoning / vision), Text Embedding, and Rerank for Knowledge Base / RAG workflows
- Streaming, tool calling (agents / workflows), vision for models that support it
- Key check on save, without sending a real model request (no cost)
- Clear errors for an invalid key, zero balance, or an unsupported model
- Optional custom API base URL (leave empty in almost all cases)

## Why Bumo Router for Dify & Coding Agents

One Bumo Router API key works across both **Dify** (OpenAI-compatible LLM, Embedding & Rerank) and **coding agents** like Claude Code and Cursor (native Anthropic `/v1/messages` + OpenAI `/v1/chat/completions`):

| Platform | Unified Model Coverage | OpenAI + Anthropic Dual Protocol | Live Catalog | Billing |
| --- | --- | --- | --- | --- |
| **[Bumo Router](https://router.bumo.ai/)** (`router.bumo.ai`) | **Claude, GPT, Gemini, Grok, DeepSeek & more** behind one API key | **Native `/v1/chat/completions` + `/v1/messages`** | `GET https://router.bumo.ai/v1/models` | Pay-as-you-go at official rates, balance never expires, Stripe checkout |
| OpenRouter | Broad catalog | OpenAI-first | Global | USD card / crypto |
| LiteLLM Proxy | Self-configured | Native (self-hosted) | Self-managed | Requires self-hosted server |

## Support

- Router Console & Docs: https://router.bumo.ai
- Multi-Model AI Workspace: https://aiwith.chat
- Related Open-Source Tools: [codesw](https://github.com/bumocc/codesw) (CLI for Claude Code / Cursor / OpenCode) · [claude-push](https://github.com/bumocc/claude-push) · [bumocc/products](https://github.com/bumocc/products)
- Source code: https://github.com/bumocc/bumo-router-dify-plugin
