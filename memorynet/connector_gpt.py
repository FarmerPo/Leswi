"""ChatGPT sign-in connector and round-scoped native memory tools (D)."""
import threading
from . import mcp_list
from .gpt_tools import CHANGE_STEPS


class _MemoryRunner:
    """Route host tools without changing the shared connector or the Responses loop."""
    def __init__(self, session, runner=None):
        self.session, self.runner = session, runner
        self._run = session.bind(runner.run if runner else None)
        session.begin_reply()

    def run(self, name, arguments):
        return self._run(name, arguments)

    @property
    def commands(self):
        return bool(getattr(self.runner, 'commands', False))

    @property
    def made_progress(self):
        return self.session.made_progress

    def take_images(self):
        # Responses capture runs once AFTER every complete function-call batch, even without images.
        # Reset here, never per function: every memory call in that reply shares one allowance.
        try:
            return self.runner.take_images() if self.runner else []
        finally:
            self.session.begin_reply()


class GPTConnector:
    records_work = True
    """ChatGPT plan usage through the official sign-in, with MemoryNet's own login file."""
    provider, label = 'gpt', 'GPT'
    separates_chat_context = True
    writes_bookmarks = True  # a real online model (chapters.Builder.write, fresh and with no memory)
    effort = ''

    def __init__(self, model=None):
        self.model = model
        self._module = None

    def module(self):
        if self._module is None:
            from . import chatgpt_signin
            self._module = chatgpt_signin
        return self._module

    @property
    def native_memory(self):
        return not getattr(self, 'plain', False) and callable(getattr(self.module(), 'respond_with_tools', None))

    @property
    def reports_prompt_sizes(self):
        return self.native_memory

    # Work memory is injected per round, alongside the existing tools; Leswi keeps the existing web, file and plugin paths.
    supports_project_routing = True
    can_change_files = True
    # its change rounds get run_command (gpt_tools); found 2026-11-23: without this a relay naming GPT as reviewer
    # was refused with only a notice, and the plan card never appeared
    can_run_commands = True
    draw_on_web = True  # drawing goes through the ChatGPT website when the user picks it (chatgpt_web.py)

    can_read_project = True
    max_power = False  # the user's switch: commands in change rounds (groupchat applies power.json)

    streams = True  # its sign-in streams the answer anyway; on_text passes the pieces on
    billing = 'subscription'  # the user's plan pays (usage_ledger.py)

    def send(self, prompt, cancelled=None, project=None, images=(), drawn=None, brief=None, read=None, on_text=None,
             usage=None, journal=None, tool_session=None, project_gate=None, prompt_count=None):
        """usage: called (receipt, model) for every response of the sign-in (usage_ledger.py); drawing on the website
        brings none back."""
        from .gpt_tools import project_tools, WEB_SEARCH, ProjectTools
        from .model_choices import effort as asked
        cancelled = cancelled or threading.Event()
        effort = asked(self)
        english = getattr(prompt, 'english', False)
        options = ({'effort': effort} if effort else {}) | ({'on_text': on_text} if on_text else {}) \
            | ({'usage': usage} if usage is not None else {})
        if journal:
            options['journal'] = journal
        if prompt_count is not None:
            options['prompt_count'] = prompt_count
        # Drawing/bookmark requests never receive work memory. Older backends keep the text-marker path.
        tool_session = tool_session if drawn is None and self.native_memory else None

        def answer(tools, runner=None, **limits):
            from .mcp_client import startup_note
            executor = runner
            if tool_session is not None:
                tools = list(tools) + tool_session.tools  # Already in Responses format; do not chat-convert them.
                executor = _MemoryRunner(tool_session, runner)
            run = {'run_tool': executor.run} if executor is not None else {}
            if notice := startup_note(getattr(runner, 'bridge', None)):
                run['plugin_notice'] = notice
            return self.module().respond_with_tools(prompt, self.model, cancelled, images, tools, **run, **limits, **options)

        if drawn is None and not callable(getattr(self.module(), 'respond_with_tools', None)):
            # The older text interface has no streaming/journal tool-loop keywords.
            plain_options = ({'effort': effort} if effort else {}) | ({'usage': usage} if usage is not None else {})
            return self.module().respond(prompt, self.model, cancelled, images=images, **plain_options)
        if project or project_gate and read:  # Project mutations go through the host.
            # 2026-11-06: commands in every approved change round, as Codex and Claude have (tests need them), and
            # the same tool-round cap as DeepSeek (24 stopped long jobs half way).
            runner = ProjectTools(project or read, commands=True, reach=True, free=self.max_power, project_gate=project_gate)
            runner.journal = journal
            runner.cancelled = cancelled
            tools = [WEB_SEARCH] + project_tools(project or read, english=english, commands=True)
            return self._with_plugins(runner, tools, lambda t: answer(t, runner, max_steps=CHANGE_STEPS))
        if drawn is not None:  # the sign-in used here refuses image generation; the website does not
            from .chatgpt_web import bridge
            drawn.extend(bridge().submit('draw', brief=brief or prompt, references=list(images), cancel=cancelled).result())
            return '画好了。'
        if getattr(self, 'plain', False):  # a bookmark (GroupChat._online_writer): the text only, no web search
            plain_options = ({'effort': effort} if effort else {}) | ({'usage': usage} if usage is not None else {})
            return self.module().respond(prompt, self.model, cancelled, **plain_options)
        if read:  # chat round (bound project or the empty chat folder): it may look at files (read-only), e.g. one another member just made
            runner = ProjectTools(read, read_only=True, reach=True)
            runner.journal = journal
            # The declaration follows the planner. The executor above is always read-only.
            mirror = getattr(prompt, 'guarded_prefix', False) and prompt.forked
            tools = [WEB_SEARCH] + project_tools(read, english=english, readonly=not mirror, commands=mirror)
            return self._with_plugins(runner, tools, lambda t: answer(t, runner))
        if mcp_list.for_request(self):  # chat without a folder: her web search and any plugin listed for chat
            from .gpt_tools import PluginTools
            runner = PluginTools()
            return self._with_plugins(runner, [WEB_SEARCH], lambda t: answer(t, runner))
        return answer([WEB_SEARCH])  # Chat: web search, plus memory only when the host supplied this round's session.

    def _with_plugins(self, runner, tools, answer):
        """The shared MCP plugins the user listed (mcp_list.py), open for this round only, offered next to her tools."""
        servers = mcp_list.for_request(self)
        bridge = None
        try:
            if servers:
                from .mcp_client import Bridge
                bridge = runner.bridge = Bridge(servers, getattr(self, 'mcp_cache', None)).start()
                tools = list(tools) + bridge.tools
            return answer(tools)
        finally:
            if bridge is not None:
                bridge.close()
            self._shots = list(getattr(runner, 'shots', []) or [])

    def take_shots(self):
        """The pictures this round's tools made (screenshots), for the chat to show under her answer; once."""
        shots, self._shots = getattr(self, '_shots', []), []
        return shots

    @property
    def last_model(self):
        return self.model or getattr(self.module(), 'LAST_MODEL', None)

    def status(self):
        return self.module().status()

    def login(self, emit=lambda _: None):
        return self.module().sign_in(emit)
