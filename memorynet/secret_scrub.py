"""Keys pasted into the chat never reach the memory net (plugin list item 6; found 2026-11-06: an API key a user pasted
was kept word for word in the originals, which are never edited or deleted).

Only formats a key unmistakably has, learned from the public rule sets of gitleaks and detect-secrets: a fixed prefix
plus a long run of key characters. A long word, a hash, a file name or a "sk-xxxx" example is left alone. The round
in which a key was pasted still gets the words as written; only what is stored (originals, work records) carries a
placeholder instead.
"""
import re

_EDGE = r'(?<![A-Za-z0-9_\-])'
_RULES = [
    ('私钥', r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'),
    ('Anthropic 密钥', _EDGE + r'sk-ant-[A-Za-z0-9_\-]{20,}'),
    # OpenAI, DeepSeek and the many services that copied the shape: "sk-" and a long run with digits in it
    ('API 密钥', _EDGE + r'sk-(?:proj-|svcacct-)?(?=[A-Za-z_\-]*\d)[A-Za-z0-9_\-]{20,}'),
    ('Stripe 密钥', _EDGE + r'(?:sk|rk)_live_[A-Za-z0-9]{20,}'),
    ('GitHub 令牌', _EDGE + r'(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})'),
    ('GitLab 令牌', _EDGE + r'glpat-[A-Za-z0-9_\-]{20,}'),
    ('AWS 密钥', _EDGE + r'(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])'),
    ('Google 密钥', _EDGE + r'AIza[0-9A-Za-z_\-]{35}'),
    ('Slack 令牌', _EDGE + r'xox[abprs]-[A-Za-z0-9\-]{10,}'),
    ('Hugging Face 令牌', _EDGE + r'hf_[A-Za-z0-9]{34,}'),
    ('登录令牌', _EDGE + r'eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}'),
]
_ALL = re.compile('|'.join(f'(?P<r{i}>{pattern})' for i, (_, pattern) in enumerate(_RULES)))


def scrub(text):
    """The text with every key replaced by [已隐藏：<what>]; anything else unchanged."""
    if not text or not isinstance(text, str):
        return text
    return _ALL.sub(lambda m: f'[已隐藏：{_RULES[int(m.lastgroup[1:])][0]}]', text)
