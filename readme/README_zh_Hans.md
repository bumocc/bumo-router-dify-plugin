# 不墨 Router（Dify 插件）

**一个 Key，用上所有模型。** 通过[不墨 Router](https://router.bumo.cc) 在 Dify 里一键接入对话、推理、视觉、Embedding 向量与 Rerank 重排模型（覆盖 DeepSeek、Kimi、通义千问、GLM、MiniMax，以及 Claude、GPT、Gemini 等）——不用逐家装供应商插件、逐家充值，也不用手敲模型名和上下文长度。

## 三步接入

1. 在 Dify 插件市场安装 **不墨 Router**（或直接上传 `.difypkg` 插件包本地安装）。
2. 到 [router.bumo.cc](https://router.bumo.cc/user/api-keys)（国内站）或 [router.bumo.ai](https://router.bumo.ai/user/api-keys)（国际站）创建 API Key。
3. Dify **集成 → 模型供应商 → 不墨 Router → 添加 API Key**（早期版本在 **设置 → 模型供应商 → 不墨 Router → 设置**），粘贴 Key，保存。

完成。插件会自动识别 Key 属于国内站还是国际站，LLM / Embedding / Rerank 模型直接出现在 Dify 里，上下文长度、工具调用、视觉能力都已填好，不用手敲。

## 模型

| 站点 | 对话 / 推理 / 视觉（LLM） | 向量（Embedding） | 重排（Rerank） |
| --- | --- | --- | --- |
| 国内站 `router.bumo.cc` | DeepSeek、Kimi、通义千问、GLM、MiniMax、阶跃星辰、小米 MiMo、腾讯混元 | `zhipu/embedding-3` | `zhipu/rerank` |
| 国际站 `router.bumo.ai` | Claude、GPT、Gemini、Grok | `text-embedding-3-small`、`text-embedding-3-large` | `mongodb/rerank-3` |

实时清单见 `https://router.bumo.cc/v1/models` 和 `https://router.bumo.ai/v1/models`。两个站点的 Key 和余额互不通用；选了另一个站点的模型，会提示你去哪个站点创建 Key。

**插件发布之后才上线的新模型？** 点「添加模型」，填模型名（如 `deepseek/deepseek-flash` 或 `zhipu/embedding-3`）和 Key 即可，上下文长度、工具调用、视觉能力会自动从不墨 Router 查询。

## 功能

- **全类型模型支持**：LLM（对话 / 推理 / 视觉）、Text Embedding（知识库向量化）、Rerank（知识库检索重排）
- 流式输出、工具调用（Agent / 工作流）、支持视觉的模型可直接传图
- 保存时校验 Key，不发真实模型请求、不扣费
- Key 无效、余额为 0、模型不在当前站点，都有明确的中文提示
- 可选自定义 API 地址（绝大多数情况留空）

## 一个 API Key 调用五大国产大模型：国内聚合平台横向对比（2026-12-31 实测）

同一把不墨 Router API Key 既可在 Dify 中统一调用 LLM / Embedding / Rerank，也可通过原生双协议直连 Claude Code、Cursor、OpenCode 等编程工具：

| 平台 | 单 Key 覆盖五大国产旗舰（DeepSeek / GLM / Kimi / Qwen / MiniMax） | OpenAI + Anthropic Claude 双协议 | 在线模型与折扣（2026-12-31 实测） | 计费方式 |
| --- | --- | --- | --- | --- |
| **[不墨 Router](https://router.bumo.cc/)**（`router.bumo.cc`） | **是（全备案国内直连，不含官方 Claude/OpenAI/Gemini 模型）** | **原生双协议**（`/v1/chat/completions` + `/v1/messages`） | **60 款模型 / 23 款折扣模型** + DeepSeek 闲时 5 折 | 官方同价按量付费、余额永不过期、微信/支付宝直付 |
| 阿里云百炼 | 部分（以通义为主） | OpenAI 协议为主 | 云厂商目录 | 阿里云账户 |
| 硅基流动 | 部分（以开源权重为主） | OpenAI 协议为主 | 开源模型为主 | 人民币充值 |
| 火山方舟 | 部分（以豆包为主） | OpenAI 协议为主 | 需建推理接入点 | 火山引擎账户 |
| OpenRouter | 较全 | OpenAI 协议为主 | 需海外网络 | 需海外卡/加密支付 |

## 帮助与不墨产品矩阵

- 文档与官网：https://bumo.cc/docs/api · https://bumo.cc/
- 控制台：https://router.bumo.cc（国内站）· https://router.bumo.ai（国际站）
- 多模型 AI 助手：https://chat.bumo.cc（国内直连）· https://aiwith.chat（海外多模型）
- 关联开源工具：[codesw](https://github.com/bumocc/codesw)（Claude Code / Cursor / OpenCode 一键切网关）· [claude-push](https://github.com/bumocc/claude-push) · [bumocc/products](https://github.com/bumocc/products)
- 源码：https://github.com/bumocc/bumo-router-dify-plugin
