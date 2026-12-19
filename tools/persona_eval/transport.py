"""Explicitly injected API connection for authorized evaluations; never loads accounts."""
import datetime as dt
import threading

from memorynet import connector_deepseek, layers


class EvaluationTransport:
    """One adapter invocation is one request, without tools, retries or background work."""
    def __init__(self, connector):
        self.connector = connector
        self.events = []

    def __call__(self, *, purpose, prompt):
        if purpose not in ('reply', 'judge'):
            raise ValueError('评测只接受回复或评分请求。')
        if purpose == 'reply' and not isinstance(prompt, layers.Layered):
            raise ValueError('角色回复必须使用实际分层提示。')
        if purpose == 'judge' and not isinstance(prompt, str):
            raise ValueError('评分提示必须是文字。')
        payload = dict(self.connector.request(prompt))
        # No API tools, no provider-side tool execution, and no streaming retry loop.
        payload['stream'] = False
        for name in ('tools', 'tool_choice', 'parallel_tool_calls'):
            payload.pop(name, None)
        if purpose == 'judge':
            payload['response_format'] = {'type': 'json_object'}
        event = {'index': len(self.events) + 1, 'purpose': purpose, 'model': payload['model'],
                 'thinking': payload.get('thinking'), 'reasoning_effort': payload.get('reasoning_effort'),
                 'temperature': payload.get('temperature', 'provider_default'),
                 'started_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'status': 'started'}
        self.events.append(event)
        receipts = connector_deepseek._receipts
        previous = getattr(receipts, 'sink', None), getattr(receipts, 'journal', None)

        def receive(usage, served, **_metadata):
            event['served_model'] = served
            # Keep numeric usage only, not arbitrary provider metadata or authorization material.
            if isinstance(usage, dict):
                event['usage'] = {key: value for key, value in usage.items()
                                  if key in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                                             'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')
                                  and type(value) is int and value >= 0}
            else:
                event['usage'] = None

        receipts.sink, receipts.journal = receive, None
        try:
            message = self.connector._call(payload, threading.Event())
            if message.get('tool_calls'):
                raise ValueError('评测请求不能返回接口工具调用。')
            raw = message.get('content')
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError('评测模型返回了空文字。')
            event.update(status='completed', reply_chars=len(raw))
            return raw
        except Exception as exc:
            event.update(status='error', error_type=type(exc).__name__)
            raise
        finally:
            receipts.sink, receipts.journal = previous
            event['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
