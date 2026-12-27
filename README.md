<p align="center">
  <img src="icon.png" alt="Leswi" width="72" height="72">
</p>

<h1 align="center">Stop making your AI meet you all over again.</h1>

<p align="center">
  <b>Near-unlimited long-term context · Many AIs working in parallel · Role-play MAX</b><br>
  GPT, Claude, Codex and DeepSeek don't just share a window. They bring their memory, their experience and their own history, and they get the work done together.
</p>

<p align="center">
  <a href="https://github.com/FarmerPo/Leswi/releases/latest"><b>Download for Windows</b></a> ·
  <a href="https://farmerpo.github.io/Leswi/">Website</a> ·
  <a href="README.zh-CN.md">中文</a>
</p>

<p align="center"><sub>0.1.300 · Windows 10 / 11 (64-bit) · Online 102.7 MB · Full 717.5 MB · installer not signed · <a href="https://farmerpo.github.io/Leswi/code-signing.html">Code signing policy</a></sub></p>

## Demo video

https://github.com/user-attachments/assets/8cc473da-8f23-40fa-ba7a-ada26d1410a3

<p align="center">
  <img src="shots/en/work.png" alt="Leswi's main window with the Work progress column open: GPT and DeepSeek working at the same time, a Codex → DeepSeek → Claude handoff at step 2 of 3" width="900"><br>
  <sub>The "Work progress" column on the right: who is doing what, which stage they're at, and who takes over next. Real 0.1.289 window; the spaces and chats are made-up examples.</sub>
</p>

<p align="center">
  <a href="#46-days-over-5-million-characters-no-lag-nothing-forgotten">Proof</a> ·
  <a href="#one-models-context-has-a-limit-your-history-doesnt-have-to-reset-with-it">Memory</a> ·
  <a href="#you-stop-being-the-messenger-the-ais-actually-split-the-work">Team</a> ·
  <a href="#switch-models-keep-what-the-team-has-learned">Experience</a> ·
  <a href="#new-app-same-history">Import</a> ·
  <a href="#role-play-max-your-real-chats-become-the-script">Role-play</a> ·
  <a href="#also-in-the-box">More</a> ·
  <a href="#install-and-connect-members">Install</a> ·
  <a href="#faq">FAQ</a>
</p>

---

## 46 days. Over 5 million characters. No lag. Nothing forgotten.

This isn't a five-minute demo in a fresh, empty chat. It's the developer's own space after 46 straight days of chatting, building, reworking and switching members. The conversation keeps going, and everything before it is still usable.

| In daily use | Chat history | Messages | Chapters |
|---|---|---|---|
| **46 days** | **5.1M characters** | **10,488** | **1,127** |

<img src="shots/real/stats.png" alt="Leswi Stats: together for 46 days, 5.1M characters, 10488 messages, 1127 chapters" width="600">

<sub>The developer's own space: the app's Stats page, all time.</sub>

### Remembers long, and ~95% of member tokens hit the cache

Not one blended number. Here are the three members, straight from the usage screen:

| Codex | Claude | DeepSeek |
|---|---|---|
| **96.2%** | **94.6%** | **95.8%** |

<img src="shots/real/usage.png" alt="Leswi Settings, Usage: daily token chart and per-member cache hit rings, Codex 96.2%, Claude 94.6%, DeepSeek 95.8%" width="700">

<sub>Settings → Usage on the developer's machine, unedited. "About 95%" summarizes these three readings. It isn't a usage-weighted total, a memory-accuracy score or a cost saving. Characters are characters, not tokens. These numbers describe one real stretch of use, not a guarantee for every setup.</sub>

---

## One model's context has a limit. Your history doesn't have to reset with it.

When a chat gets long, you don't open a new window and explain all over again who you are, where the project stands and what you already ruled out. Leswi keeps the original chat and the work log, and members look things up themselves when they need to.

> *What you said 30 days ago, you shouldn't have to say again.*

- **Every word is kept.** No compressed summary replaces your history.
- **Look it up, don't take its word.** Members pull up the chapter and the exact message, not just "I remember".
- **Newcomers can check too.** Past decisions, requests and how the work was done stay on record for every member.
- **Side threads.** Click "+" next to a space for a separate thread. Memory is shared, context is not.

<img src="shots/en/thread.png" alt="A side thread called Sources under the Thesis space" width="800">

<sub>A side thread, "Sources": same memory as the main thread, its own conversation.</sub>

---

## You stop being the messenger. The AIs actually split the work.

Hand out the tasks and members push their parts forward at the same time. Work that depends on other work follows the handoff plan; changes that need checking go to a different member.

| Work in parallel | Handoffs start on their own | One builds, another reviews |
|---|---|---|
| Nothing waits in a single queue. The Work progress column shows who's busy and how far along they are. | When one member delivers, the next picks it up as planned. Less copy-pasting, less chasing. | Pass and it moves on; fail and it goes back for fixes. No AI gets to grade its own work. |

> *Not a few AIs crammed into one window. A team that finishes the job.*

<img src="shots/en/hero.png" alt="Claude remembers the agreed folder layout and hands the split to Codex; DeepSeek reviews the data section" width="800">

<sub>Claude remembers last week's plan, @Codex does the edit, DeepSeek reviews.</sub>

---

## Switch models. Keep what the team has learned.

**What one AI figured out, the next doesn't relearn.**
Work logs, successful cases and past decisions stay. A new member can look them up and reuse them, including not just what was built but why it was done that way.

**It knows which words were its own.**
Each member recognizes its own messages and work, and can tell them apart from what other members did. At work that means clean handovers; in conversation, shared history that belongs to someone.

> *Waking up again isn't meeting you for the first time.*

---

## New app. Same history.

Bring in the chats you had elsewhere and assign them to the matching member: ChatGPT conversations to GPT, Claude conversations to Claude. From then on they count as that member's own past. Ask about "the plan we discussed" and it goes and finds it.

> *You've met before. You don't have to start from hello.*

| Source | What to import |
|---|---|
| ChatGPT, Claude | `conversations.json` from the official export |
| WeChat, QQ | Exported chat history |
| Telegram | `result.json` from the desktop export |
| WhatsApp | Exported `_chat.txt` |
| Discord | `messages.json` or `.csv` from your data package |
| Other | A TXT file with one `Speaker: message` per line |

<img src="shots/en/import.png" alt="Importing three ChatGPT conversations, each assigned to GPT" width="800">

<sub>ChatGPT conversations being imported and assigned to GPT.</sub>

---

## Role-play MAX: your real chats become the script.

More than a character sheet. Import real chat history. An AI reads it end to end, works out how they talk, what they're like and how the two of you get along, writes a character card, and then an AI steps into the role. Not just "sweet" or "sarcastic", but how they reply, how they joke, the nicknames that have a story behind them.

Four ways to bring a character in:

1. **Import files** — exported chat files.
2. **Read from WeChat or QQ** — pick a conversation from the WeChat or QQ desktop app.
3. **Ask AI** — tell the AI which chat to bring in.
4. **Create a character** — never chatted? Original or from a story: talk it through with an AI and it drafts the card.

> *Not just matching a profile. Picking up your story.*

Companions live apart from the work area: separate memory, and they never touch your files. A card is saved only after you confirm it. It's an AI playing a role, not the real person, and it won't be a perfect copy.

<img src="shots/en/companion.png" alt="New companion area: choose where the character comes from" width="800">

<sub>Creating a companion, step two: where they come from.</sub>

---

## Also in the box

It doesn't just tell you how. It does it.

| | |
|---|---|
| **Works on your projects, with undo** | Add a folder under "Project" next to the message box and just talk. By default a card asks before any work, and a checkpoint is saved before every change; revert from "Changes". |
| **Your history stays on your PC** | Leswi has no server; chats and memory live on your machine. When you use an online model, what it needs is sent to that provider as usual. |
| **Your choice of models** | Subscription sign-in, API keys or local models. Change models without starting over. |
| **Plugins and shared skills** | Add more than a chat member: give the whole team new skills. |
| **Move to a new PC** | "Move to another computer → Export all…" encrypts everything into one file with your passphrase. A forgotten passphrase can't be recovered. |
| **Updates, never forced** | New versions are announced, and nothing downloads until you agree. |

> [!WARNING]
> **Be careful with "Full permission".** When it's on, members run commands and edit files every round without asking. Changes inside the project can be reverted; anything outside it cannot. It can also read keys and memory on this computer. Only turn it on for tasks you trust.

<img src="shots/en/project.png" alt="The project menu next to the message box, with two projects added" width="800">

<sub>Pick a project next to the message box; that's the folder members work in.</sub>

---

## Install and connect members

1. Choose one installer from [Releases](https://github.com/FarmerPo/Leswi/releases/latest). The online installer (`Leswi-Setup-0.1.300-online-x64.exe`) downloads the memory search model (about 639 MB) if needed. The full installer (`Leswi-Setup-0.1.300-x64.exe`) includes the model. Run the installer and follow the prompts. It installs into your user folder by default; no admin rights needed.
2. It asks whether to download the voice model (Qwen TTS), ticked by default. Untick it if you don't need read-aloud; you can add it later in Settings.
3. On first launch you're asked to add your first AI member. Once it's connected, start chatting.

> [!NOTE]
> **Windows says "Windows protected your PC"?** The installer isn't digitally signed yet, so Windows stops it the first time. Click **More info**, then **Run anyway**.

| Method | Good for | What you need |
|---|---|---|
| Subscription sign-in | You already pay for Claude or ChatGPT | Install the command-line tool first: Claude Code for Claude, Codex for Codex and GPT. Then click "Sign in". |
| API key | Pay as you go | Create a key on the provider's site, paste it into "Key", and click "Connect". |
| Local model | Fully offline | Start Ollama on your computer, then connect it. |

Go to Settings → Members → Add a member; one method is enough. API keys currently work with DeepSeek, OpenAI, Anthropic, Gemini, Grok, Kimi, Qwen, Zhipu and OpenRouter, and are stored encrypted on this computer only.

<img src="shots/en/members.png" alt="Settings, Members page: connected members and the services you can add" width="800">

<sub>Settings → Members.</sub>

---

## Run from source

Leswi is open source under the [Apache License 2.0](LICENSE). The installer is the easy way; to run or change the code yourself on Windows:

```powershell
git clone https://github.com/FarmerPo/Leswi.git
cd Leswi
py -3.15 -m pip install mcp cryptography pyjwt numpy
py -3.15 -B -m memorynet.app          # or double-click START_MemoryNet.cmd
py -3.15 -B -m memorynet.testrun      # full test suite
```

| Folder | What's in it |
|---|---|
| `memorynet/` | The app: Python backend, `webui/` front end, built-in plugins and voices |
| `tests/` | Unit and UI tests |
| `tools/` | Installer build (`build_ordinary.py`, Inno Setup scripts) and dev tools |

Voice, web search and the browser tool need extra parts that the installer downloads for you; see `tools/ordinary_files.json` and `tools/ordinary_voice_files.json`.

---

## FAQ

<details>
<summary><b>What does "near-unlimited context" mean?</b></summary>

Long-term history keeps building up and is searched when needed. It doesn't mean a single request can hold unlimited tokens. "Nothing compressed" means the original chats and work logs are kept instead of being replaced by summaries, not that the whole history is sent to the model every time.
</details>

<details>
<summary><b>Where do the 46 days and 95% come from?</b></summary>

From the developer's own space; the two images above are unedited screens from the app. They describe one real stretch of use, not a guarantee for every computer or every question.
</details>

<details>
<summary><b>A member shows "Not installed" or "Offline"?</b></summary>

Subscription sign-in needs the matching command-line tool (Claude Code or Codex); or click "Use an API key instead". If it's offline, go to Settings → Members and click "Sign in again", or use a new key.
</details>

<details>
<summary><b>I clicked "Stop all". Can I continue?</b></summary>

"Stop all" really stops; it isn't a pause. To continue, just send another message.
</details>

<details>
<summary><b>The AI broke my files. What now?</b></summary>

Open "Changes" at the top right and revert to the checkpoint from before the change.
</details>

<details>
<summary><b>How much does it cost?</b></summary>

Subscription sign-in uses your own subscription allowance, API keys are billed by each provider by usage, and local models cost nothing. Image generation asks first and only spends credit after you agree.
</details>

<details>
<summary><b>Does it update itself?</b></summary>

Leswi checks this repository's Releases in the background and only lets you know when a new version is out. Nothing downloads until you agree.
</details>

---

<p align="center">
  <b>Stop starting over.</b><br>
  <a href="https://github.com/FarmerPo/Leswi/releases/latest">Download for Windows</a>
</p>

<sub>Licensed under [Apache 2.0](LICENSE). Third-party parts keep their own licenses, listed in [NOTICE](NOTICE).<br>
Claude, GPT, DeepSeek and other names belong to their respective companies. Leswi is not affiliated with them.</sub>
