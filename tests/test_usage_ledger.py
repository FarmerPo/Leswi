"""The usage ledger (user decision 2026-11-05): one row per call sent, missing stays 未提供, amounts fixed when written."""
import datetime
import json
import pathlib
import sqlite3
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import usage_ledger as ledger

PRICE = {'currency': 'CNY', 'hit': 0.5, 'miss': 2.0, 'output': 8.0, 'source': 'https://example.invalid/pricing',
         'checked': '2026-11-05'}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        ledger.ensure(self.db)
        ledger.ensure(self.db)  # twice is harmless

    def test_cache_writes_do_not_double_count_or_create_a_price(self):
        sample = dict(input_tokens=100, cached_input_tokens=70, output_tokens=4)
        for bad in (None, -1, False, 31, '4'):
            self.assertEqual(ledger.cache_breakdown(dict(sample, cache_write_input_tokens=bad)),
                             dict(cache_write=None, plain_miss=None))
        self.assertEqual(ledger.cache_breakdown(sample), dict(cache_write=None, plain_miss=None))
        self.assertEqual(ledger.cache_breakdown(dict(sample, cache_write_input_tokens=0)), dict(cache_write=0, plain_miss=30))
        self.assertEqual(ledger.cache_breakdown(dict(input_tokens=21, cache_read_input_tokens=70,
                                                    cache_creation_input_tokens=9)), dict(cache_write=9, plain_miss=21))
        ledger.record(self.db, 'codex', 'api', dict(sample, cache_write_input_tokens=9), model='m', prices={'m': PRICE})
        row, = ledger.rows(self.db)
        self.assertEqual((row['hit'], row['miss'], row['amount']), (70, 30, None))
        self.assertEqual(ledger.cache_breakdown(row['receipt']), dict(cache_write=9, plain_miss=21))

    def test_deepseek_receipt_is_split_and_priced(self):
        receipt = {'prompt_tokens': 1500, 'completion_tokens': 200, 'prompt_cache_hit_tokens': 1000,
                   'prompt_cache_miss_tokens': 500}
        ledger.record(self.db, 'deepseek', 'api', receipt, model='m', kind='build', turn=7,
                      at='2026-11-05T12:00:00+08:00', prices={'m': PRICE})
        r, = ledger.rows(self.db)
        self.assertEqual((r['hit'], r['miss'], r['output']), (1000, 500, 200))
        self.assertEqual(r['amount'], round((1000 * 0.5 + 500 * 2.0 + 200 * 8.0) / 1_000_000, 6))
        self.assertEqual((r['currency'], r['kind'], r['turn'], r['billing'], r['retry']), ('CNY', 'build', 7, 'api', False))
        self.assertEqual(r['missing'], [])
        self.assertEqual(json.loads(r['receipt']), receipt)  # the raw receipt, as it came
        self.assertEqual(r['price']['source'], PRICE['source'])
        self.assertEqual(r['price']['checked'], '2026-11-05')

    def test_other_receipt_shapes(self):
        self.assertEqual(ledger.parse({'input_tokens': 10, 'cache_read_input_tokens': 300,
                                       'cache_creation_input_tokens': 40, 'output_tokens': 5}),
                         {'hit': 300, 'miss': 50, 'output': 5})  # Anthropic: cache write counts as miss
        self.assertEqual(ledger.parse({'input_tokens': 900, 'cached_input_tokens': 600, 'output_tokens': 30}),
                         {'hit': 600, 'miss': 300, 'output': 30})  # Codex
        self.assertEqual(ledger.parse({'usage': {'prompt_tokens': 100, 'completion_tokens': 9,
                                                 'prompt_tokens_details': {'cached_tokens': 40}}}),
                         {'hit': 40, 'miss': 60, 'output': 9})  # OpenAI chat, wrapped
        self.assertEqual(ledger.parse('{"input_tokens": 5, "output_tokens": 1}'),
                         {'hit': None, 'miss': None, 'output': 1})  # no cache figure: not guessed as 0
        self.assertEqual(ledger.parse('not json'), dict.fromkeys(ledger.PARTS))
        self.assertEqual(ledger.parse({'output_tokens': -3, 'completion_tokens': None}), dict.fromkeys(ledger.PARTS))

    def test_missing_is_unprovided_never_zero(self):
        ledger.record(self.db, 'gpt', 'subscription', None, model=None, kind='chat')
        r, = ledger.rows(self.db)
        for k in ('hit', 'miss', 'output', 'amount', 'model', 'currency', 'price'):
            self.assertIsNone(r[k], k)
        self.assertEqual(ledger.shown(r['amount']), '未提供')
        self.assertEqual(ledger.shown(0), 0)
        self.assertEqual(r['missing'], ['回执', '模型', '命中缓存', '未命中缓存', '输出', '单价', '金额'])

    def test_partial_receipt_and_no_price(self):
        ledger.record(self.db, 'claude', 'subscription', {'input_tokens': 5, 'output_tokens': 1}, model='m',
                      prices={'m': PRICE})
        ledger.record(self.db, 'claude', 'subscription', {'input_tokens': 5, 'cached_input_tokens': 0, 'output_tokens': 1},
                      model='unpriced', prices={'m': PRICE})
        partial, unpriced = ledger.rows(self.db)
        self.assertIsNone(partial['amount'])
        self.assertEqual(partial['missing'], ['命中缓存', '未命中缓存', '金额'])
        self.assertEqual(partial['currency'], 'CNY')
        self.assertEqual((unpriced['hit'], unpriced['miss'], unpriced['output']), (0, 5, 1))  # a real 0 stays 0
        self.assertEqual(unpriced['missing'], ['单价', '金额'])
        self.assertIsNone(unpriced['amount'])

    def test_amount_is_fixed_when_written(self):
        prices = {'m': dict(PRICE)}
        receipt = {'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 1_000_000, 'completion_tokens': 0}
        ledger.record(self.db, 'deepseek', 'api', receipt, model='m', prices=prices)
        prices['m'].update(miss=4.0, checked='2026-12-01')
        ledger.record(self.db, 'deepseek', 'api', receipt, model='m', prices=prices)
        old, new = ledger.rows(self.db)
        self.assertEqual((old['amount'], old['price']['miss'], old['price']['checked']), (2.0, 2.0, '2026-11-05'))
        self.assertEqual((new['amount'], new['price']['checked']), (4.0, '2026-12-01'))

    def test_retries_are_rows_of_their_own(self):
        ledger.record(self.db, 'deepseek', 'api', None, model='m', turn=3, prices={})
        ledger.record(self.db, 'deepseek', 'api', {'completion_tokens': 2}, model='m', turn=3, retry=True, prices={})
        first, again = ledger.rows(self.db)
        self.assertEqual((first['retry'], again['retry'], first['turn'], again['turn']), (False, True, 3, 3))

    def test_prices_must_say_source_and_day(self):
        for k in ('source', 'checked', 'currency', 'miss'):
            bad = {key: v for key, v in PRICE.items() if key != k}
            with self.assertRaises(ValueError, msg=k):
                ledger.record(self.db, 'deepseek', 'api', {}, model='m', prices={'m': bad})
        with self.assertRaises(ValueError):
            ledger.check_price(dict(PRICE, checked='yesterday'))
        with self.assertRaises(ValueError):
            ledger.check_price(dict(PRICE, output=-1))
        for entry in ledger.PRICES.values():
            ledger.check_price(entry)
        self.assertEqual(ledger.rows(self.db), [])  # nothing half-written

    def test_bad_arguments_and_time_range(self):
        with self.assertRaises(ValueError):
            ledger.record(self.db, 'deepseek', 'free', {})
        with self.assertRaises(ValueError):
            ledger.record(self.db, '', 'api', {})
        ledger.record(self.db, 'a', 'api', at='2026-11-04T23:00:00+08:00')
        ledger.record(self.db, 'b', 'api', at='2026-11-05T09:00:00+08:00')
        ledger.record(self.db, 'c', 'api')  # now, with the local zone
        self.assertRegex(ledger.rows(self.db)[-1]['at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$')
        day = ledger.rows(self.db, since='2026-11-05T00:00:00+08:00', until='2026-11-05T10:00:00+08:00')
        self.assertEqual([r['member'] for r in day], ['b'])

    def test_cache_write_is_not_priced_as_plain_input(self):
        receipt = {'input_tokens': 10, 'cache_read_input_tokens': 0,
                   'cache_creation_input_tokens': 40, 'output_tokens': 5}
        ledger.record(self.db, 'claude', 'subscription', receipt, model='m', prices={'m': PRICE})
        row, = ledger.rows(self.db)
        self.assertEqual((row['hit'], row['miss'], row['output']), (0, 50, 5))
        self.assertIsNone(row['amount'])  # The three-part price has no cache-write rate.
        self.assertIn('金额', row['missing'])
        self.assertEqual(json.loads(row['receipt']), receipt)
        self.assertIsNone(ledger.parse({'input_tokens': 10, 'cache_read_input_tokens': 0})['miss'])

    def test_time_range_compares_instants_across_zones(self):
        ledger.record(self.db, 'inside', 'api', at='2026-11-04T20:30:00-05:00')
        ledger.record(self.db, 'outside', 'api', at='2026-11-05T01:00:00+08:00')
        day = ledger.rows(self.db, since='2026-11-05T00:00:00+00:00', until='2026-11-06T00:00:00+00:00')
        self.assertEqual([r['member'] for r in day], ['inside'])

    def test_invalid_numbers_do_not_crash_or_create_amounts(self):
        for value in (float('nan'), float('inf'), 1.5, True, -1, 2 ** 63):
            ledger.record(self.db, 'a', 'api', {'prompt_cache_hit_tokens': value,
                          'prompt_cache_miss_tokens': 1, 'completion_tokens': 0}, model='m', prices={'m': PRICE})
        for row in ledger.rows(self.db):
            self.assertIsNone(row['hit'])
            self.assertIsNone(row['amount'])
        for value in (float('nan'), float('inf'), True):
            with self.assertRaises(ValueError):
                ledger.check_price(dict(PRICE, miss=value))

    def test_bytes_receipt_is_preserved(self):
        receipt = b'{"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":1,"completion_tokens":0}'
        ledger.record(self.db, 'a', 'api', receipt, model='m', prices={'m': PRICE})
        row, = ledger.rows(self.db)
        self.assertEqual(row['receipt'], receipt)
        self.assertEqual(row['missing'], [])


FLASH, PRO = 'deepseek-flash', 'deepseek-v4-pro'
PEAK_AT, IDLE_AT = '2026-11-09T10:00:00+08:00', '2026-11-09T20:00:00+08:00'  # 周一的高峰与晚上


class OfficialPriceTests(unittest.TestCase):
    """The two DeepSeek prices exactly as its page gave them on 2026-11-09, and which tier a call falls in."""

    def test_the_two_models_and_both_tiers_are_the_ones_on_the_page(self):
        self.assertEqual(ledger.PRICES[FLASH]['peak'], {'hit': 0.04, 'miss': 2.0, 'output': 8.0})
        self.assertEqual(ledger.PRICES[FLASH]['offpeak'], {'hit': 0.02, 'miss': 1.0, 'output': 4.0})
        self.assertEqual(ledger.PRICES[PRO]['peak'], {'hit': 0.30, 'miss': 9.0, 'output': 27.0})
        self.assertEqual(ledger.PRICES[PRO]['offpeak'], {'hit': 0.15, 'miss': 4.5, 'output': 13.5})
        for entry in ledger.PRICES.values():
            self.assertTrue(entry['source'].startswith('https://'))
            self.assertRegex(entry['checked'], r'^\d{4}-\d\d-\d\d$')
            for k in ledger.PARTS:  # 页面：空闲价正好是高峰价的一半
                self.assertAlmostEqual(entry['offpeak'][k] * 2, entry['peak'][k])

    def test_the_peak_windows_are_9_12_and_14_18_closed_on_the_left(self):
        cases = {'2026-11-09T08:59:00+08:00': 'offpeak', '2026-11-09T09:00:00+08:00': 'peak',
                 '2026-11-09T11:59:00+08:00': 'peak', '2026-11-09T12:00:00+08:00': 'offpeak',
                 '2026-11-09T13:59:00+08:00': 'offpeak', '2026-11-09T14:00:00+08:00': 'peak',
                 '2026-11-09T17:59:00+08:00': 'peak', '2026-11-09T18:00:00+08:00': 'offpeak'}
        for at, tier in cases.items():
            self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], at)[0], tier, at)

    def test_the_hour_is_read_in_beijing_time_whatever_the_zone_says(self):
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2026-11-09T02:00:00+00:00')[0], 'peak')  # 北京 10:00
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2026-11-09T10:00:00')[0], 'peak')  # 没写时区：按北京时间
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2026-11-09T05:00:00-05:00')[0], 'offpeak')  # 北京 18:00
        self.assertIsNone(ledger.tier_of(ledger.PRICES[FLASH], '昨天')[0])  # 读不出来的时刻不算猜一个

    def test_weekends_and_the_weekends_turned_into_work_days_are_idle_all_day(self):
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2026-11-14T10:00:00+08:00')[0], 'offpeak')  # 周六
        tier, why = ledger.tier_of(ledger.PRICES[FLASH], '2026-01-04T10:00:00+08:00')  # 通知里上班的周日
        self.assertEqual(tier, 'offpeak')
        self.assertIn('调休上班的周末', why)

    def test_a_weekday_the_notice_gives_off_stays_unverified(self):
        tier, why = ledger.tier_of(ledger.PRICES[FLASH], '2026-01-01T10:00:00+08:00')  # 元旦，周四
        self.assertIsNone(tier)
        self.assertIn('法定节假日', why)
        self.assertIsNone(ledger.tier_of(ledger.PRICES[FLASH], '2026-02-16T10:00:00+08:00')[0])  # 春节里的周一
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2026-02-16T20:00:00+08:00')[0], 'offpeak')  # 放假那天晚上

    def test_a_year_without_its_notice_keeps_weekends_idle_and_peak_hours_unverified(self):
        self.assertIsNone(ledger.tier_of(ledger.PRICES[FLASH], '2027-03-01T10:00:00+08:00')[0])  # 周一，通知还没出
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2027-03-06T10:00:00+08:00')[0], 'offpeak')  # 周六
        self.assertEqual(ledger.tier_of(ledger.PRICES[FLASH], '2027-03-01T20:00:00+08:00')[0], 'offpeak')

    def test_the_holiday_table_is_the_notice_of_that_year(self):
        table = ledger.HOLIDAYS[2026]
        self.assertIn('国办发明电〔2025〕7号', table['short'])
        self.assertTrue(table['url'].startswith('https://www.gov.cn/'))
        self.assertEqual(len(table['rest']), 33)  # 3+9+3+5+3+3+7
        self.assertEqual(len(table['rest_weekday']), 19)
        self.assertEqual(table['swapped_work'],
                         ('2026-01-04', '2026-02-14', '2026-02-28', '2026-05-09', '2026-09-20', '2026-10-10'))
        self.assertEqual((min(table['rest']), max(table['rest'])), ('2026-01-01', '2026-10-07'))
        for day in table['rest'] + table['swapped_work']:
            datetime.date.fromisoformat(day)

    def test_a_table_with_only_one_tier_is_refused(self):
        half = {k: v for k, v in ledger.PRICES[FLASH].items() if k != 'offpeak'}
        with self.assertRaises(ValueError):
            ledger.check_price(half)
        with self.assertRaises(ValueError):
            ledger.check_price(dict(ledger.PRICES[FLASH], peak={'hit': 0.04, 'miss': -1, 'output': 8.0}))


class TieredLedgerTests(unittest.TestCase):
    RECEIPT = {'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 1_000_000, 'completion_tokens': 0}

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        ledger.ensure(self.db)

    def test_the_amount_uses_the_tier_of_the_moment_it_was_sent(self):
        ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=FLASH, at=PEAK_AT)
        ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=FLASH, at=IDLE_AT)
        peak, idle = ledger.rows(self.db)
        self.assertEqual((peak['amount'], idle['amount']), (2.0, 1.0))  # 未命中 1 百万 tokens
        self.assertEqual((peak['missing'], idle['missing']), ([], []))
        self.assertEqual((peak['price']['tier'], peak['price']['tier_label']), ('peak', '高峰'))
        self.assertEqual(idle['price']['tier'], 'offpeak')
        self.assertIn('高峰时段', peak['price']['why'])
        self.assertEqual(peak['price']['tiers']['offpeak']['miss'], 1.0)  # 两档价都留着
        self.assertEqual((peak['price']['source'], peak['price']['checked']), (ledger.PRICE_SOURCE, '2026-11-09'))

    def test_pro_is_priced_at_its_own_rates(self):
        ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=PRO, at=PEAK_AT)
        row, = ledger.rows(self.db)
        self.assertEqual(row['amount'], 9.0)

    def test_the_price_is_looked_up_by_the_name_the_call_went_out_with(self):
        sent = ('deepseek-v4-flash', 'deepseek-v4-flash-vision-exp')
        for name in sent:
            ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=name, served='DeepSeek-V4.1-Flash-1017',
                          at=PEAK_AT)
        for row, name in zip(ledger.rows(self.db), sent):
            self.assertEqual(row['model'], name)  # 发出去的名字
            self.assertEqual(row['served'], 'DeepSeek-V4.1-Flash-1017')  # 服务器回的名，照原样
            self.assertEqual(row['amount'], 2.0)  # 页面：这两个旧名字仍按 Flash 计费

    def test_a_call_that_straddles_two_tiers_has_no_settled_amount(self):
        ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=FLASH,
                      at='2026-11-09T11:59:00+08:00', done='2026-11-09T12:00:30+08:00')
        row, = ledger.rows(self.db)
        self.assertIsNone(row['amount'])
        self.assertEqual((row['currency'], row['missing']), ('CNY', ['金额待核实']))
        self.assertEqual(row['price']['tier'], 'peak')  # 发出时那一档留着
        self.assertIn('回执落在空闲时段', row['price']['why'])
        self.assertEqual(ledger.amount_text(row), '金额待核实')

    def test_an_unsettled_tier_says_so_and_is_never_zero(self):
        ledger.record(self.db, 'deepseek', 'api', self.RECEIPT, model=FLASH, at='2026-01-01T10:00:00+08:00')
        row, = ledger.rows(self.db)
        self.assertIsNone(row['amount'])
        self.assertEqual(row['missing'], ['档位', '金额待核实'])
        self.assertEqual(ledger.amount_text(row), '金额待核实')
        self.assertIsNone(row['price']['tier'])
        self.assertEqual(row['price']['tiers']['peak']['miss'], 2.0)  # 两档价照旧留着，方便复核

    def test_a_flat_price_keeps_its_old_shape(self):
        ledger.record(self.db, 'claude', 'subscription', self.RECEIPT, model='m', prices={'m': PRICE})
        row, = ledger.rows(self.db)
        self.assertEqual(row['amount'], 2.0)
        self.assertEqual(set(row['price']), set(ledger.PRICE_KEYS))
        self.assertIsNone(row['served'])

    def test_a_ledger_written_before_the_second_name_gets_the_column(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE usage_ledger(id INTEGER PRIMARY KEY, at TEXT NOT NULL, member TEXT NOT NULL, model TEXT, '
                   "kind TEXT NOT NULL DEFAULT '', turn INTEGER, billing TEXT NOT NULL, retry INTEGER NOT NULL DEFAULT 0, "
                   'receipt TEXT, hit INTEGER, miss INTEGER, output INTEGER, missing TEXT NOT NULL, currency TEXT, '
                   'amount REAL, price TEXT)')
        ledger.ensure(db)
        row_id = ledger.record(db, 'deepseek', 'api', self.RECEIPT, model=FLASH, served='DeepSeek-V4.1-Flash-1017',
                               at=PEAK_AT)
        got, = ledger.rows(db)
        self.assertEqual((got['id'], got['served'], got['amount']), (row_id, 'DeepSeek-V4.1-Flash-1017', 2.0))


if __name__ == '__main__':
    unittest.main()
