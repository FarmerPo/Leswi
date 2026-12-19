# 第三方声明

## dsh-fish-soul

作者 Britneycode。核对版本为提交 `40034323fce11c0cadbb2a390ea00a506fd75d2b`。该版本在 `package.json` 标注 MIT，仓库根目录没有单独的许可证文件或版权行。[上游仓库](https://github.com/Britneycode/dsh-fish-soul/tree/40034323fce11c0cadbb2a390ea00a506fd75d2b) · [许可声明](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/package.json#L11)

| 上游文件 | 本项目位置 | 复用方式 |
| --- | --- | --- |
| [`lib/persona-templates.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/persona-templates.js) · [`lib/persona.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/persona.js) | `persona_biography.py`、`prompt.py` | 复用九条写卡规矩和共同说话分寸，借用锚点、看法、心情、示例和每轮提醒。用现有角色卡正文与世界书保存，并保留原话引用。 |
| [`lib/time-awareness.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/time-awareness.js) | `companion.py` 的 `state_line` | 将星期、30 分钟起报、分钟／小时／天取整、7 天起写「很久」移植为 Python。用本地日期和实际时间，省去虚拟时钟、当日基调和日程。上游调用处另有 60 分钟门槛，Leswi 按清单采用纯函数的 30 分钟门槛。 |
| [`lib/index.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/index.js) | `prompt.py`、`companion.py` | 借用瞬态块和 `MEM_HINT` 的结构，重写提示，放在召回结果上方。 |
| [`lib/routes.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/routes.js) | `companion.py` 的 `reunion_line`、`prompt.py` 的 `_life_spoke` | 借用「已隔 7 天、当前活跃距今不足 6 小时」条件。上游 `lib/db.js` 按一小时间隔更新 `prev_seen_at`。Leswi 按当前聊天栏本次及上一条用户原话算，用户回来后的首轮提示一次。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js) | `companion_recall.py` 的 `query`、`prompt.py` 的 `_life_spoke` | 移植 `composeQuery` 的短句、指代句及前文句数判断。本句优先，按现有索引的格式去重后补前文。`lastSpokeAt` 的用户消息口径接现有原话。 |
| [`lib/retrieval.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/retrieval.js) | `companion_recall.py`、`life_experiences.py` 的 `recent_matches` | 移植时间词、疑问空词和指代词表，补「怎么样、怎么办、什么样」。没有上游的整词分词，单字「刚」只识别为独立片段，避免删掉「金刚」一类词里的字。借用时间窗和候选池，匹配现有经历的完整片段，上限按本句算，两类记忆分别排序。 |
| [`lib/segment.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/segment.js) | `companion_recall.py` 的 `_STOP_CHARS` | 使用原停用词表里的单字，剥去片段两端的停用字，再用 Leswi 现有索引切词。 |
| [`lib/mood-guard.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/mood-guard.js) | `companion.py` 的 `MOOD_GUARD` | 借用 `MOOD_STATE_GUARD` 的原则，重写情绪与回应提示。 |
| [`lib/mood-guard.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/mood-guard.js#L25-L51)、[`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L139-L171) | `companion.py` 的 `can_flip_today`、`take_mood`、`mark_mood_said` | 移植每天最多换四次标签的限制，沿用上游东八区换日。借用每次变化只流露一次的状态，等聊天中有可见文字才记为已用。 |
| [`lib/behavior.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/behavior.js#L44-L75) | `companion_rhythm.py`、`life_delivery.py` | 借用心情调整回复快慢的倍率和等待上限，按现有强度与消息间隔计算，话量与表情用中文提示。 |
| [`lib/prompts.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/prompts.js) | `companion.py` 的 `LIVED` | 借用 `LIVED` 的相处场景，重新写成陪伴成员每轮可参考的提示。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L31-L61) | `companion_recall.py` 的 `relative_time` | 翻写时间段与相对时间规则，时区用本机设置，保留满 365 天显示年月。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L424-L432) | `companion_recall.py` 的 `time_weight` | 翻写 30 天半衰期公式与重要度豁免，从原话发生时间起算，增加衰减下限。 |
| [`lib/memory-label.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/memory-label.js#L24-L46) | `own.py` 的记忆行 | 借用种类、相对时间、出处的排法，接上本项目的原话编号。 |
| [`lib/retrieval.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/retrieval.js#L409-L429) | `companion_recall.py`、`life_experiences.py` 的召回诊断 | 借用同一次排序给出分数与落选原因的结构，分数取本项目实际使用的 BM25 或片段命中数。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L857-L887) | `companion_digest.py`、`chat_import.py`、`life.py` | 借用整理提示的条目结构，重写字段和规则，使用原话中的发送日期、保密标记和小结。新聊天接入已有的按天回看。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L383-L411) | `companion_digest.py`、`life_experiences.py` | 参考 30 天防回填窗口。按本项目的原话证据和成员、空间记录撤回，比较正文及本地分词重合，日常回看同时识别同义改写。 |
| [`lib/life.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/life.js#L1141-L1160) | `companion_memory_review.py`、`life.py` | 借用三种失效的判断结构，按原话发生时间和逐字引文验证依据，接入已有的每日回看。每次至多变更三条，保留原条目供用户恢复。 |
| [`lib/soul-memory.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/soul-memory.js#L173-L244) | `companion_user_profile.py` | 移植八栏、空值规则和逐栏锁定。自动提取核对用户原话，已知来源时间时保护较新的资料。生日登记借用 40 天和每年一次的规则，按本机日期走陪伴单聊的主动消息。 |
| [`lib/life.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/life.js#L443-L495)、[`lib/index.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/index.js#L839-L840) | `companion_appointments.py`、`life.py`、`life_delivery.py`、`prompt.py` | 借用到期主动提醒、聊天时顺带提起、退避重试和回看补录的结构。沿用单聊的主动消息节拍，按原话日期登记；以实际送达的文字和用户接话确认完成。 |
| [`lib/behavior.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/behavior.js#L938-L945)、[`lib/index.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/index.js#L523-L530) | `life.py`、`own.py`、`life_experiences.py`、`prompt.py` | 借用写日记时顺带选话题、单聊提示一次的做法。Leswi 按本地次日和原单聊匹配，成功完成模型对话调用后记录已提示。 |
| [`lib/worldinfo.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/worldinfo.js) | `persona_sources.py` | 复用世界书的近期消息、常驻优先、次要词和预算行为；正则用限时 Python 子进程。 |
| [`lib/websearch.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/websearch.js) | `life_material.py` | 移植 SearXNG JSON 请求、结果归一和每日限额，接入现有的公开资料开关。 |
| [`lib/stickers.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/stickers.js) | `companion_stickers.py` | 移植同库内容去重、按标签意思匹配和旧括号表情兜底。 |
| [`lib/sticker-vision.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/sticker-vision.js) | `companion_stickers.py` | 复用看图取短标签的思路，通过已配置的陪伴模型和现有用量账本。 |
| [`lib/slang.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/slang.js) | `companion_slang.py` | 复用按会话积累使用证据、随话题挑选说法的行为，接到按天回看。 |
| [`lib/history-import.js`](https://github.com/Britneycode/dsh-fish-soul/blob/40034323fce11c0cadbb2a390ea00a506fd75d2b/lib/history-import.js#L325-L389) | `chat_drafting.py` 的 `import_eras` | 移植保留最近 12 段、早期最多 4 段、每个时期按 3,500 字预算等距抽样。沿用 Leswi 的日历分段及带原话编号的记录。 |

### MIT License

Copyright (c) Britneycode and contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
