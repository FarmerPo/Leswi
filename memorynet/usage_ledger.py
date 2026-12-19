"""The usage ledger (user decision 2026-11-05, "用量账本：真实花费与订阅折算价值"): one row per call actually sent.

What is kept, and only that: the usage receipt every normal call already brings back. Nothing here ever makes a call of
its own, and nothing is back-filled; the ledger starts on the day it is wired in.
- One row per call really sent, retries included as rows of their own (retry=1).
- Each row: when the request went out, member, the model name it was sent with, the name the server answered with, the
  round kind (the software's own chat/build/draw, never the model's guess), the raw receipt as it came, whether it was a
  retry, and which fields were missing.
- A field the receipt does not give stays NULL and is named in `missing`; it is shown as 未提供, never as 0.
- Billing: 'api' (pay per call, e.g. DeepSeek: the amount is what the call cost, computed from the price table, not the
  bill) or 'subscription' (the plan pays, no direct charge: the amount is an API-price estimate). The two are kept
  apart and never summed together.
- Every price carries where it was looked up and on which day. The amount is computed when the row is written and
  stored together with the price used, so a later price change never moves an old row.
- Money for a model with two prices (DeepSeek: 高峰 and 空闲, see its official page): the tier is fixed by the moment the
  request went out, read in Beijing time (+08:00, fixed: the packaged app carries no zone database). The row keeps the
  tier used and why it was chosen, and both tiers' rates. A call the page does not settle — a peak hour of a year whose
  holiday notice is not out, a weekday a holiday notice turned into a rest day, or a call sent in one tier and answered
  in the other — has no amount and is marked 金额待核实, never a guess and never 0.
- The price is looked up by the name the call was sent with (the page bills the old names deepseek-v4-flash and
  deepseek-v4-flash-vision-exp as Flash); the name the server answers with is kept as it came, in `served`, for
  reference only.
Three token parts, the same for everyone: cache hit (input read from cache), cache miss (other input), output.
Anthropic's cache-write tokens are counted as cache miss for display; amounts with cache writes stay unknown
because the three-part price table has no cache-write rate.
This module only stores and reads; it never calls a service. The round's accounting entry hands receipts in.
Pass the db the caller locks.
"""
import datetime
import json
import math

MISSING_TEXT = '未提供'
UNVERIFIED_TEXT = '金额待核实'  # the official page does not settle which tier this call was billed at
BILLINGS = ('api', 'subscription')
PARTS = ('hit', 'miss', 'output')
# Labels used in `missing` (shown to the user as they are).
LABELS = {'receipt': '回执', 'model': '模型', 'hit': '命中缓存', 'miss': '未命中缓存', 'output': '输出',
          'price': '单价', 'tier': '档位', 'amount': '金额'}

# model -> price. Rates are per million tokens. Every entry must say where it was looked up and when (checked).
# A flat entry carries hit/miss/output itself; a tiered one carries them under 'peak' and 'offpeak'. DeepSeek's page
# (read 2026-11-09): 北京时间周一至周五（不含中国法定节假日）9:00-12:00、14:00-18:00 为高峰时段；其余时段，包括周末及
# 中国法定节假日全天均为空闲时段。空闲价是高峰价的一半。
PRICE_SOURCE = 'https://api-docs.deepseek.com/zh-cn/quick_start/pricing'
PRICE_CHECKED = '2026-11-09'
PRICES = {
    'deepseek-flash': {'currency': 'CNY', 'source': PRICE_SOURCE, 'checked': PRICE_CHECKED,
                       'peak': {'hit': 0.04, 'miss': 2.0, 'output': 8.0},
                       'offpeak': {'hit': 0.02, 'miss': 1.0, 'output': 4.0}},
    'deepseek-v4-pro': {'currency': 'CNY', 'source': PRICE_SOURCE, 'checked': PRICE_CHECKED,
                        'peak': {'hit': 0.30, 'miss': 9.0, 'output': 27.0},
                        'offpeak': {'hit': 0.15, 'miss': 4.5, 'output': 13.5}},
}
# The same page: 旧模型名 deepseek-v4-flash、deepseek-v4-flash-vision-exp 仍可调用，按 Flash 价格计费。
ALIASES = {'deepseek-v4-flash': 'deepseek-flash', 'deepseek-v4-flash-vision-exp': 'deepseek-flash'}
RATE_KEYS = PARTS
PRICE_KEYS = ('currency', 'hit', 'miss', 'output', 'source', 'checked')  # a flat entry, as it is stored
TIERS = ('peak', 'offpeak')
TIER_LABELS = {'peak': '高峰', 'offpeak': '空闲'}
BEIJING = datetime.timezone(datetime.timedelta(hours=8), '北京时间')
PEAK_WINDOWS = ((9, 12), (14, 18))  # 左闭右开；午休那两小时是空闲价

# Holidays by year, from the State Council's own notice for that year — never from memory. `rest` is every day the
# notice gives off; a weekday among them is a rest day the notice granted (调休放假), and the price page does not say
# whether such a day counts as 法定节假日, so its peak hours stay 待核实. `swapped_work` are the weekend days the notice
# turns into work days; the page says weekends are idle all day, so they stay idle. A year with no entry (2027: its
# notice is not out yet) keeps its weekends idle and its peak hours 待核实.
HOLIDAYS = {
    2026: {
        'title': '国务院办公厅关于2026年部分节假日安排的通知（国办发明电〔2025〕7号，2025年11月4日）',
        'short': '2026 年放假通知（国办发明电〔2025〕7号）',
        'url': 'https://www.gov.cn/gongbao/2025/issue_12406/202511/content_7048922.html',
        'checked': '2026-11-09',
        'rest': ('2026-01-01', '2026-01-02', '2026-01-03',  # 元旦 3 天
                 '2026-02-15', '2026-02-16', '2026-02-17', '2026-02-18', '2026-02-19',  # 春节 9 天
                 '2026-02-20', '2026-02-21', '2026-02-22', '2026-02-23',
                 '2026-04-04', '2026-04-05', '2026-04-06',  # 清明 3 天
                 '2026-05-01', '2026-05-02', '2026-05-03', '2026-05-04', '2026-05-05',  # 劳动节 5 天
                 '2026-06-19', '2026-06-20', '2026-06-21',  # 端午 3 天
                 '2026-09-25', '2026-09-26', '2026-09-27',  # 中秋 3 天
                 '2026-10-01', '2026-10-02', '2026-10-03', '2026-10-04', '2026-10-05',  # 国庆 7 天
                 '2026-10-06', '2026-10-07'),
        'swapped_work': ('2026-01-04', '2026-02-14', '2026-02-28', '2026-05-09', '2026-09-20', '2026-10-10'),
    },
}
for _year in HOLIDAYS.values():  # a mistyped date fails at import (and so in the tests), never mid-call
    datetime.date.fromisoformat(_year['checked'])
    _year['rest_weekday'] = tuple(d for d in _year['rest'] if datetime.date.fromisoformat(d).weekday() < 5)
    for _date in _year['rest'] + _year['swapped_work']:
        datetime.date.fromisoformat(_date)


def ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS usage_ledger(id INTEGER PRIMARY KEY, at TEXT NOT NULL, member TEXT NOT NULL, '
               "model TEXT, served TEXT, kind TEXT NOT NULL DEFAULT '', turn INTEGER, billing TEXT NOT NULL, "
               'retry INTEGER NOT NULL DEFAULT 0, receipt TEXT, hit INTEGER, miss INTEGER, output INTEGER, '
               'missing TEXT NOT NULL, currency TEXT, amount REAL, price TEXT)')
    db.execute('CREATE INDEX IF NOT EXISTS usage_ledger_at ON usage_ledger(at)')
    if 'served' not in {row[1] for row in db.execute('PRAGMA table_info(usage_ledger)')}:
        db.execute('ALTER TABLE usage_ledger ADD COLUMN served TEXT')  # a ledger written before 2026-11-09


def check_rate(rates, where='单价'):
    """The three rates of one price (or of one tier of it): finite, non-negative numbers."""
    for k in RATE_KEYS:
        value = rates.get(k)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{where} {k} 必须为有限的非负数')
    return rates


def tiered(entry):
    """A price with two tiers (DeepSeek's 高峰/空闲) instead of one rate for every hour."""
    return all(t in entry for t in TIERS)


def check_price(entry):
    """A price entry must be complete: rates, currency, its source and the day it was looked up. A tiered entry must
    carry both tiers, each with its three rates."""
    lacking = [k for k in ('currency', 'source', 'checked') if entry.get(k) in (None, '')]
    if lacking:
        raise ValueError(f'单价缺少字段：{", ".join(lacking)}')
    if any(t in entry for t in TIERS):
        if not tiered(entry):
            raise ValueError(f'分时单价两档要齐全：{", ".join(TIERS)}')
        for t in TIERS:
            check_rate(entry[t], f'单价 {TIER_LABELS[t]}')
    else:
        check_rate(entry)
    try:
        datetime.date.fromisoformat(str(entry['checked']))
    except ValueError:
        raise ValueError('查价日期必须为有效日期（年-月-日）') from None
    return entry


for _entry in PRICES.values():  # a bad entry fails at import (and so in the tests), never mid-call
    check_price(_entry)


def _instant(at):
    """`at` (ISO text or a datetime) read in Beijing time; a naive one is taken as Beijing time. None if unreadable."""
    if isinstance(at, datetime.datetime):
        moment = at
    else:
        try:
            moment = datetime.datetime.fromisoformat(str(at).replace('Z', '+00:00'))
        except ValueError:
            return None
    return moment.replace(tzinfo=BEIJING) if moment.tzinfo is None else moment.astimezone(BEIJING)


def tier_of(entry, at):
    """(tier, why) for a call sent at this instant: 'peak' or 'offpeak' with the reason it was chosen, or (None, why)
    when the official page does not settle it — that call's amount stays 待核实. A flat price -> (None, None)."""
    if not tiered(entry):
        return None, None
    moment = _instant(at)
    if moment is None:
        return None, f'发请求的时刻（{at}）读不出来，用哪一档没法判断'
    when = f'{moment:%Y-%m-%d %H:%M}（周{"一二三四五六日"[moment.weekday()]}，北京时间）'
    if not any(start <= moment.hour < end for start, end in PEAK_WINDOWS):
        return 'offpeak', f'{when} 不在高峰时段：官方页面说其余时段全天空闲'
    table = HOLIDAYS.get(moment.year) or {}
    day = moment.date().isoformat()
    if moment.weekday() >= 5:  # 周末全天空闲，调休上班的周末也一样（页面明说）
        return 'offpeak', (f'{when} 是调休上班的周末：官方页面说周末全天空闲'
                           if day in table.get('swapped_work', ()) else f'{when} 是周末：官方页面说周末全天空闲')
    if not table:
        return None, f'{when} 在高峰时段，但 {moment.year} 年的放假通知还没出：这天是不是法定节假日不知道'
    if day in table['rest_weekday']:
        return None, f'{when} 在高峰时段，是{table["short"]}里放假的工作日（调休放假）：官方页面没说这算不算法定节假日'
    return 'peak', f'{when} 是工作日，落在高峰时段（9-12、14-18 点）'


def amount_text(row):
    """How a row's money reads: the amount, 金额待核实 when the page did not settle its tier, else 未提供."""
    if row.get('amount') is not None:
        return row['amount']
    return UNVERIFIED_TEXT if UNVERIFIED_TEXT in (row.get('missing') or ()) else MISSING_TEXT


def _int(value):
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 2 ** 63
            or isinstance(value, float) and not value.is_integer()):
        return None
    return int(value)


def _receipt(raw):
    if isinstance(raw, (bytes, str)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, dict) and isinstance(raw.get('usage'), dict):
        raw = raw['usage']
    return raw if isinstance(raw, dict) else None


def parse(raw):
    """A receipt (dict or JSON text) -> {'hit','miss','output'}, each an int or None when the receipt does not say.
    Knows: DeepSeek (prompt_cache_hit/miss_tokens), OpenAI chat (prompt_tokens + prompt_tokens_details.cached_tokens),
    OpenAI responses / Codex (input_tokens + cached_input_tokens or input_tokens_details.cached_tokens), Anthropic
    (input_tokens, cache_read_input_tokens, cache_creation_input_tokens, output_tokens)."""
    r = _receipt(raw)
    out = dict.fromkeys(PARTS)
    if r is None:
        return out
    out['output'] = _int(r.get('completion_tokens', r.get('output_tokens')))
    if 'prompt_cache_hit_tokens' in r or 'prompt_cache_miss_tokens' in r:  # DeepSeek
        out['hit'], out['miss'] = _int(r.get('prompt_cache_hit_tokens')), _int(r.get('prompt_cache_miss_tokens'))
    elif 'cache_read_input_tokens' in r or 'cache_creation_input_tokens' in r:  # Anthropic: input_tokens excludes cache
        out['hit'] = _int(r.get('cache_read_input_tokens'))
        plain, written = _int(r.get('input_tokens')), _int(r.get('cache_creation_input_tokens'))
        out['miss'] = None if plain is None or written is None else _int(plain + written)
    else:  # OpenAI shapes: the total input includes the cached part
        total = _int(r.get('prompt_tokens', r.get('input_tokens')))
        details = r.get('prompt_tokens_details') or r.get('input_tokens_details') or {}
        cached = _int(r.get('cached_input_tokens', details.get('cached_tokens') if isinstance(details, dict) else None))
        if total is not None and cached is not None and cached <= total:
            out['hit'], out['miss'] = cached, total - cached
    return out


def cache_breakdown(raw):
    """Split the existing miss bucket only if a receipt supplies a consistent write count."""
    data = _receipt(raw) or {}
    miss = parse(data)['miss']
    written = _int(data.get('cache_write_input_tokens', data.get('cache_creation_input_tokens')))
    if written is None or miss is None or written > miss:
        return dict(cache_write=None, plain_miss=None)
    return dict(cache_write=written, plain_miss=miss - written)


def price_of(cost, parts):
    """Amount for these token parts at this price, or None if any part is unknown."""
    if any(parts[k] is None for k in PARTS):
        return None
    return round(sum(parts[k] * cost[k] for k in PARTS) / 1_000_000, 6)


def record(db, member, billing, receipt=None, model=None, kind='', turn=None, retry=False, at=None, prices=None,
           served=None, done=None):
    """Write one row for one call actually sent; -> the row id. The amount is fixed here, with the price, the tier and
    the reason it used.
    model: the name the call was sent with — the one the price is looked up by (the server may answer with another
    name; that one is kept as it came, in `served`). at: when the request went out, which picks the tier. done: when
    the receipt came back; a call that straddles two tiers has no settled amount (金额待核实)."""
    if billing not in BILLINGS:
        raise ValueError('计费方式必须为 api 或 subscription')
    if not member:
        raise ValueError('必须提供成员')
    parts = parse(receipt)
    at = at or datetime.datetime.now().astimezone().isoformat(timespec='seconds')  # when the request went out
    missing = []
    if _receipt(receipt) is None:
        missing.append(LABELS['receipt'])
    if not model:
        missing.append(LABELS['model'])
    missing += [LABELS[k] for k in PARTS if parts[k] is None]
    table = PRICES if prices is None else prices
    cost = table.get(model) if model else None
    alias = ALIASES.get(model) if model else None
    if cost is None and alias:
        cost = table.get(alias)  # an old name the page still bills as Flash
    tier, why, rates, unsettled = None, None, None, False
    if cost is None:
        missing.append(LABELS['price'])
    else:
        check_price(cost)
        if tiered(cost):
            tier, why = tier_of(cost, at)
            if tier is None:
                unsettled = True
                missing.append(LABELS['tier'])
            else:
                rates = dict(cost[tier])
                back, _why = tier_of(cost, done) if done else (tier, None)
                if back not in (None, tier):  # sent in one tier, answered in the other: the page settles neither
                    rates, unsettled = None, True
                    why += f'；回执落在{TIER_LABELS[back]}时段，页面没说按发出还是回执算'
        else:
            rates = cost
    amount = price_of(rates, parts) if rates is not None else None
    raw = _receipt(receipt)
    if raw is not None and (_int(raw.get('cache_creation_input_tokens')) not in (None, 0)
                            or _int(raw.get('cache_write_input_tokens')) not in (None, 0)):
        amount = None  # Cache-write pricing is not represented by the three-part price table.
    if amount is None:
        missing.append(UNVERIFIED_TEXT if unsettled else LABELS['amount'])
    if receipt is None or isinstance(receipt, (str, bytes)):
        stored = receipt
    else:
        stored = json.dumps(receipt, ensure_ascii=False, default=str)
    if cost is None:
        snapshot = None
    elif tiered(cost):
        snapshot = {'currency': cost['currency'], 'source': cost['source'], 'checked': cost['checked'],
                    'tier': tier, 'tier_label': TIER_LABELS.get(tier), 'why': why,
                    'tiers': {t: {k: cost[t][k] for k in RATE_KEYS} for t in TIERS}}
        if rates is not None:
            snapshot.update({k: rates[k] for k in RATE_KEYS})
    else:
        snapshot = {k: cost[k] for k in PRICE_KEYS}
    cur = db.execute('INSERT INTO usage_ledger(at, member, model, served, kind, turn, billing, retry, receipt, hit, miss, '
                     'output, missing, currency, amount, price) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (at, member, model or None, served or None, kind or '', turn, billing, 1 if retry else 0, stored,
                      parts['hit'], parts['miss'], parts['output'], json.dumps(missing, ensure_ascii=False),
                      cost['currency'] if cost is not None else None, amount,
                      json.dumps(snapshot, ensure_ascii=False) if snapshot is not None else None))
    return cur.lastrowid


def rows(db, since=None, until=None):
    """Ledger rows as dicts, insertion order; ISO `since`/`until` compare instants across time zones."""
    where, args = [], []
    if since:
        where.append('julianday(at) >= julianday(?)')
        args.append(since)
    if until:
        where.append('julianday(at) < julianday(?)')
        args.append(until)
    sql = 'SELECT * FROM usage_ledger' + (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY id'
    return _decode(db.execute(sql, args))


def summary_rows(db):
    """Read only the columns needed for panel totals, including ledgers that predate `served`."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_ledger'").fetchone():
        return []
    columns = ('at', 'member', 'model', 'kind', 'billing', 'retry', *PARTS, 'currency', 'amount')
    return [dict(zip(columns, row)) for row in db.execute(f'SELECT {", ".join(columns)} FROM usage_ledger ORDER BY id')]


def latest(db, limit=20):
    """The last `limit` rows, newest first, as stored (the developer's raw look before the display page)."""
    return _decode(db.execute('SELECT * FROM usage_ledger ORDER BY id DESC LIMIT ?', (max(1, int(limit)),)))


def _decode(cur):
    names = [d[0] for d in cur.description]
    out = []
    for r in cur.fetchall():
        row = dict(zip(names, r))
        row['retry'] = bool(row['retry'])
        row['missing'] = json.loads(row['missing'])
        row['price'] = json.loads(row['price']) if row['price'] else None
        out.append(row)
    return out


def shown(value):
    """How one stored value reads to the user: a missing one is 未提供, never 0."""
    return MISSING_TEXT if value is None else value
