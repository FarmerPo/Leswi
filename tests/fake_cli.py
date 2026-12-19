"""Stands in for the codex / claude command-line tools in tests."""
import json
import os
import pathlib
import sys
import time

provider, args = sys.argv[1], sys.argv[2:]
if args in (['login', 'status'], ['auth', 'status']):
    # Background writer probes are separate from chat sends and must not overwrite their evidence.
    print('Not logged in')
    sys.exit(1)
rpc = 'app-server' in args
thread_options, turn_options = {}, {}
thread_id = 'fake-' + str(os.getpid())
hook_config = next((a for a in args if a.startswith('hooks.PreToolUse=')), '')
guarded = bool(hook_config or '--permission-prompt-tool' in args)
def emit(event):
    if rpc:
        item = dict(event.get('item') or {})
        item['type'] = {'command_execution': 'commandExecution', 'agent_message': 'agentMessage',
                        'file_change': 'fileChange'}.get(item.get('type'), item.get('type'))
        for old, new in (('aggregated_output', 'aggregatedOutput'), ('exit_code', 'exitCode')):
            if old in item:
                item[new] = item.pop(old)
        event = {'method': event['type'].replace('.', '/'), 'params': {'threadId': thread_id, 'item': item}}
    print(json.dumps(event, ensure_ascii=False), flush=True)
if rpc:
    for raw in sys.stdin.buffer:
        request = json.loads(raw)
        method, rid = request['method'], request.get('id')
        if method == 'initialize':
            print(json.dumps({'id': rid, 'result': {}}), flush=True)
        elif method == 'hooks/list' and hook_config:
            command = json.JSONDecoder().raw_decode(hook_config.split('command=', 1)[1])[0]
            hook = {'source': 'sessionFlags', 'enabled': True, 'command': command, 'matcher': 'Bash',
                    'key': 'fake-guard', 'currentHash': 'fake-hash', 'eventName': 'preToolUse',
                    'trustStatus': 'trusted' if any(a.startswith('hooks.state=') for a in args) else 'untrusted'}
            print(json.dumps({'id': rid, 'result': {'data': [{'hooks': [hook]}]}}), flush=True)
        elif method == 'thread/start':
            thread_options = request['params']
            print(json.dumps({'id': rid, 'result': {'thread': {'id': thread_id}}}), flush=True)
        elif method == 'turn/start':
            turn_options = request['params']
            print(json.dumps({'id': rid, 'result': {'turn': {'id': 'turn-1'}}}), flush=True)
            prompt = user_text = next(i['text'] for i in turn_options['input'] if i['type'] == 'text')
            if thread_options.get('developerInstructions'):
                prompt = thread_options['developerInstructions'] + '\n\n' + prompt
            break
elif '--replay-user-messages' in args:
    message = json.loads(sys.stdin.buffer.readline())
    if guarded:
        print(json.dumps({'type': 'control_response', 'response': {
            'subtype': 'success', 'request_id': message['request_id'], 'response': {}}}), flush=True)
        message = json.loads(sys.stdin.buffer.readline())
    print(json.dumps(message, ensure_ascii=False), flush=True)
    prompt = user_text = ''.join(b.get('text', '') for b in message['message']['content'] if b.get('type') == 'text')
else:
    prompt = sys.stdin.buffer.read().decode('utf-8')
# Like the real tools (layers.py, version 0.2): what she knows comes as the system part, the message is the user's line
if '--append-system-prompt-file' in args:
    with open(args[args.index('--append-system-prompt-file') + 1], encoding='utf-8') as f:
        prompt = f.read() + '\n\n' + prompt
for a in args:
    if a.startswith('developer_instructions='):
        prompt = json.loads(a.split('=', 1)[1]) + '\n\n' + prompt
seen = {'cwd': os.getcwd(), 'api_key': 'OPENAI_API_KEY' in os.environ or 'ANTHROPIC_API_KEY' in os.environ, 'args': args, 'prompt': prompt}
if rpc:
    seen.update(thread=thread_options, turn=turn_options)
image_paths = []
reading_images = False
for arg in args:
    if arg == '--':
        break
    if arg == '--image':
        reading_images = True
    elif arg.startswith('-') and arg != '-':
        reading_images = False
    elif reading_images:
        image_paths.append(arg)
if rpc:
    image_paths = [i['path'] for i in turn_options['input'] if i['type'] == 'localImage']
if image_paths:  # like Codex, --image consumes multiple values, including a bare '-'
    seen['image_bytes'] = [os.path.getsize(path) for path in image_paths]
with open(os.environ['FAKE_CLI_LOG'], 'w', encoding='utf-8') as f:
    json.dump(seen, f, ensure_ascii=False)
if 'SLEEP' in prompt:
    time.sleep(30)
if 'HOLD_PIPE' in prompt:  # a program it started outlives it and keeps its output open (test_stall)
    import subprocess
    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], stdout=sys.stdout, stderr=sys.stderr,
                     stdin=subprocess.DEVNULL, close_fds=False, cwd=__import__('tempfile').gettempdir())
if 'WORK_LOG_EVENTS' in prompt:
    if provider == 'codex':
        events = [
            {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'NATIVE_PRIVATE'}},
            {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'type readme.txt',
                                              'aggregated_output': '退出码 0，原文内容', 'exit_code': 0}}]
    else:
        events = [{'type': 'assistant', 'message': {'content': [
            {'type': 'thinking', 'thinking': 'NATIVE_PRIVATE', 'signature': 'sig'},
            {'type': 'tool_use', 'id': 'x', 'name': 'Read', 'input': {'file_path': 'readme.txt'}}]}},
            {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'x', 'content': '退出码 0，原文内容'}]}}]
    for event in events:
        emit(event)
if 'FAIL' in prompt:
    sys.stderr.write('quota exhausted')
    sys.exit(3)
permitted = False
if guarded and any(w in user_text.splitlines()[-1] for w in ('开始制作', '帮我改', '换个头像')):
    if rpc:
        print(json.dumps({'id': 'fake-edit-approval', 'method': 'item/fileChange/requestApproval',
                          'params': {'threadId': thread_id, 'turnId': 'turn-1'}}), flush=True)
        response = json.loads(sys.stdin.buffer.readline())
        permitted = (response.get('result') or {}).get('decision') == 'accept'
    else:
        root = pathlib.Path(args[args.index('--add-dir') + 1])
        print(json.dumps({'type': 'control_request', 'request_id': 'fake-edit', 'request': {
            'subtype': 'hook_callback', 'callback_id': 'project_guard',
            'input': {'tool_name': 'Write', 'tool_input': {'file_path': str(root / 'made_by_claude.txt'), 'content': 'ok'}}}}), flush=True)
        response = json.loads(sys.stdin.buffer.readline())['response']['response']
        permitted = response['hookSpecificOutput']['permissionDecision'] == 'allow'
if 'LIVE_PROGRESS' in prompt and (not guarded or permitted):
    event = ({'type': 'item.started', 'item': {'type': 'command_execution'}} if provider == 'codex' else
             {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Read'}]}})
    emit(event)
    release = os.environ.get('FAKE_CLI_RELEASE')
    if release:
        deadline = time.monotonic() + 20
        while not pathlib.Path(release).is_file():
            if time.monotonic() >= deadline:
                raise RuntimeError('test CLI was not released')
            time.sleep(.01)
    else:
        time.sleep(2)
changing = permitted or (thread_options.get('sandbox') == 'danger-full-access' or 'danger-full-access' in args or '--dangerously-skip-permissions' in args  # Claude at maximum permissions
            or any(a.startswith('--tools=Read,Edit') for a in args))
if changing:  # change mode
    folder = pathlib.Path(args[args.index('--add-dir') + 1]) if guarded and not rpc else pathlib.Path.cwd()
    with (folder / f'made_by_{provider}.txt').open('w', encoding='utf-8') as f:
        f.write('ok')
    if (folder / 'readme.txt').is_file():
        with (folder / 'readme.txt').open('a', encoding='utf-8') as f:
            f.write(f'\nedited by {provider}')
    if os.environ.get('FAKE_CLI_TOUCH'):  # a file of the project's own, e.g. Leswi's code (test_release.ChangeHeldTests)
        with (folder / os.environ['FAKE_CLI_TOUCH']).open('a', encoding='utf-8') as f:
            f.write(f'\n# edited by {provider}')
answer = '收到：' + prompt.splitlines()[-1]
if not changing and '<要动手>' in prompt and any(w in prompt for w in ('开始制作', '帮我改', '换个头像')):
    answer += '\n<要动手>{"做什么":"按用户说的改"}</要动手>'  # like a real member: she judges the user wants changes
if provider == 'codex':
    if 'SESSION_DRAW:' in prompt:
        if not rpc and '--json' not in args:
            raise RuntimeError('thread events require --json')
        import pathlib
        session = prompt.split('SESSION_DRAW:', 1)[1].strip()
        root = pathlib.Path(os.environ['CODEX_HOME']) / 'generated_images'
        folder = root / (thread_id if rpc else session)
        folder.mkdir(parents=True)
        (folder / 'exec.jpg').write_bytes(b'\xff\xd8\xff' + session.encode())
        marker = root.parent / (session + '.ready')
        marker.touch()
        deadline = time.monotonic() + 10
        while len(list(root.parent.glob('*.ready'))) < 2:
            if time.monotonic() > deadline:
                raise RuntimeError('fake concurrent call did not arrive')
            time.sleep(.01)
        if session == 'session-b':
            time.sleep(.3)
        if not rpc:
            print(json.dumps({'type': 'thread.started', 'thread_id': session}), flush=True)
    if rpc:
        emit({'type': 'item.completed', 'item': {'id': 'answer', 'type': 'agent_message', 'text': answer}})
        print(json.dumps({'method': 'turn/completed', 'params': {'threadId': thread_id, 'turn': {'id': 'turn-1', 'status': 'completed'}}}), flush=True)
    else:
        with open(args[args.index('--output-last-message') + 1], 'w', encoding='utf-8') as f:
            f.write(answer)
else:
    if '--include-partial-messages' in args:  # the answer in pieces, as the real CLI streams it
        for i in range(0, len(answer), 3):
            print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0,
                                                                 'delta': {'type': 'text_delta', 'text': answer[i:i + 3]}}},
                             ensure_ascii=False), flush=True)
    print(json.dumps({'type': 'result', 'is_error': False, 'result': answer}, ensure_ascii=False))
