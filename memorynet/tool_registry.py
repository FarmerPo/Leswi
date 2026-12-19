"""Tool definitions and dispatch, independent of providers and chat rooms (layer 4)."""
from copy import deepcopy
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    execute: object
    failure: str

    def definition(self):
        return {'type': 'function', 'name': self.name, 'strict': False,
                'description': self.description, 'parameters': deepcopy(self.parameters)}


class Registry:
    def __init__(self, tools=()):
        self.tools = {}
        for tool in tools:
            if tool.name in self.tools:
                raise ValueError('工具重复登记：' + tool.name)
            self.tools[tool.name] = tool

    def definitions(self):
        return [tool.definition() for tool in self.tools.values()]

    def run(self, context, name, arguments):
        tool = self.tools.get(name)
        if tool is None:
            return '错误：没有这个工具：' + str(name)
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
            if not isinstance(args, dict):
                return '错误：工具参数必须是 JSON 对象。'
        except (ValueError, TypeError):
            return '错误：工具参数不是 JSON。'
        try:
            return tool.execute(context, name, args)
        except Exception as exc:
            return f'错误：{tool.failure}（{type(exc).__name__}）。'
