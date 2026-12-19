# 成员连接卡片的文字标识

更新日期：2026-11-23。按用户选择，所有服务商统一使用深色圆角小方块加普通文字缩写，不使用品牌 Logo、官方图形或自行绘制的近似标志，也不再保留白色 Logo 底板。

`brands.js` 只生成本地文字和功能图形，不嵌入服务商 SVG，不下载远程素材。所有服务商文字标识共用 `.brand-initials` 样式，卡片旁边继续显示完整名称。

| 成员或服务 | 方块文字 |
| --- | --- |
| GPT / OpenAI | GP |
| Codex | CO |
| DeepSeek | DS |
| OpenRouter | OR |
| Claude / Anthropic | CL |
| Gemini | GE |
| Grok | GR |
| Kimi | KI |
| Qwen | QW |
| 智谱 | 智谱 |
| Ollama | OL |

文字缩写仅用于区分连接选项，不是服务商 Logo，也不表示赞助或背书。缩写不随界面语言翻译，完整成员名称仍由原有卡片显示。

“其他 API 服务”的代码符号和“连接成员”的加号是软件自己的功能图标，继续保留；未知服务也回退到通用代码符号，不将外来名称插入图形 HTML。

## 文件卡片图标

聊天附件和「历史 → 文件」按文件扩展名使用本地素材。

- `docx.svg`、`xlsx.svg`、`pptx.svg` 来自 [Microsoft Fluent 文件类型素材](https://res.cdn.office.net/files/fabric-cdn-prod_20260113.001/assets/item-types/24/docx.svg)，使用范围见 [Microsoft Fabric Assets License Agreement](https://res-1.cdn.office.net/files/fabric/assets/microsoft_fabric_assets_license_agreement_nov_2019.pdf)。
- `markdown.svg` 是 [Dustin Curtis 的 Markdown Mark](https://github.com/dcurtis/markdown-mark)，已发布至公有领域。在深色主题中反相呈现。
- `python.svg` 是 [Python Software Foundation 的双蛇图标](https://www.python.org/community/logos/)。Python 图标是 Python Software Foundation 的商标。
- `html5.svg` 是 [W3C HTML5 Logo](https://www.w3.org/html/logo/)，按 [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) 使用。
