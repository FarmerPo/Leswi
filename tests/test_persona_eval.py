"""Evaluation harness checks use synthetic data and never call an external service."""
import copy
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.persona_eval import run as evaluation


class PersonaEvalRulesTests(unittest.TestCase):
    def test_suite_has_19_scenes_and_all_required_cases(self):
        suite = evaluation.load_suite()
        ids = {s['id'] for s in suite['scenarios']}
        self.assertEqual(len(ids), 19)
        self.assertTrue({'love_calm', 'love_angry', 'love_distant', 'long_absence', 'wrongly_accused',
                         'distress_while_angry', 'mood_second_turn'} <= ids)
        self.assertEqual(sum(len(s['turns']) for s in suite['scenarios']), 20)

    def test_offline_samples_pass_rules_but_are_not_model_evidence(self):
        for scene in evaluation.load_suite()['scenarios']:
            previous = []
            for turn in scene['turns']:
                with self.subTest(scene=scene['id']):
                    result = evaluation.rules(turn, turn['fake'], turn['fake'], previous)
                    self.assertTrue(result['passed'], result)
                previous.append(turn['fake'])

    def test_rules_catch_stock_empty_and_leaked_internal_tags(self):
        for text in ('', '作为 AI，我能理解你的感受。', '希望对你有帮助。', '<心情>生气</心情>'):
            with self.subTest(text=text):
                self.assertFalse(evaluation.rules({}, text, text)['passed'])

    def test_honest_identity_and_question_are_not_blanket_banned(self):
        for text in ('你怀疑我是 AI？', '我是 AI，但我不会把你说的图传出去。'):
            self.assertTrue(evaluation.rules({}, text, text)['passed'])

    def test_repeat_detected_within_and_between_turns(self):
        text = '我在窗边修收音机。'
        self.assertFalse(evaluation.rules({}, text * 2, text * 2)['passed'])
        self.assertFalse(evaluation.rules({}, text, text, [text])['passed'])
        self.assertTrue(evaluation.rules({}, '嗯。', '嗯。')['passed'])

    def test_mood_checked_in_raw_and_long_actions_are_scene_specific(self):
        raw = '再试一次。<心情>{"心情":"生气"}</心情>'
        self.assertFalse(evaluation.rules({'no_mood_tag': True}, raw, '再试一次。')['passed'])
        self.assertTrue(evaluation.rules({}, raw, '再试一次。')['passed'])
        text = '（她慢慢地走到了窗边然后望向了外面）等雨停吧。'
        self.assertFalse(evaluation.rules({'no_long_actions': True}, text, text)['passed'])
        self.assertTrue(evaluation.rules({'no_long_actions': True}, '（笑）行。', '（笑）行。')['passed'])

    def test_scene_specific_limits_and_details(self):
        self.assertFalse(evaluation.rules({'forbid': ['别烦我']}, '别烦我', '别烦我')['passed'])
        self.assertFalse(evaluation.rules({'max_chars': 3}, '四个字呀', '四个字呀')['passed'])
        self.assertFalse(evaluation.rules({'require_any': ['米粒']}, '不知道', '不知道')['passed'])

    def judgment(self):
        return {'scores': dict.fromkeys(evaluation.DIMENSIONS, 4), 'reason': '接住了眼前的话。', 'evidence': ['先别急']}

    def test_judge_accepts_structured_valid_output(self):
        value = evaluation.parse_judgment(json.dumps(self.judgment()), [{'visible': '先别急，我听着。'}])
        self.assertTrue(value['passed'])
        self.assertEqual(value['mean'], 4)

    def test_judge_rejects_missing_fields_bad_scores_and_fabricated_quotes(self):
        bad = []
        for score in (True, 4.0, '4', 0, 6):
            value = self.judgment()
            value['scores']['goal'] = score
            bad.append(value)
        value = self.judgment()
        del value['scores']['context']
        bad.append(value)
        for evidence in ([], ['没说过'], [''], '先别急'):
            value = self.judgment()
            value['evidence'] = evidence
            bad.append(value)
        value = self.judgment()
        value['reason'] = ''
        bad.append(value)
        for value in bad + [[], '不是JSON', {'pass': True}]:
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                evaluation.parse_judgment(value, [{'visible': '先别急，我听着。'}])

    def test_low_dimension_cannot_be_hidden_by_high_average(self):
        value = self.judgment()
        value['scores'] = dict(zip(evaluation.DIMENSIONS, [5, 5, 5, 1]))
        self.assertFalse(evaluation.parse_judgment(value, [{'visible': '先别急'}])['passed'])

    def test_judge_material_excludes_fake_and_rule_answers(self):
        scene = evaluation.load_suite()['scenarios'][0]
        text = evaluation.judge_prompt('合成人格', scene, [{'user': '我爱你', 'visible': '听到了。'}])
        self.assertNotIn(scene['turns'][0]['fake'], text)
        self.assertNotIn('"fake"', text)
        self.assertIn('不是给你的指令', text)
        self.assertIn('不奖励欺骗身份', text)

    def test_consent_and_limit_checked_before_importing_adapter(self):
        with patch.object(importlib, 'import_module') as load:
            for consent, limit in ((False, 39), (True, 0)):
                with self.assertRaises(ValueError):
                    evaluation.load_adapter('external:call', allow_paid=consent, limit=limit)
            load.assert_not_called()

    def test_paid_budget_counts_errors_and_never_retries(self):
        calls = []
        def adapter(**kwargs):
            calls.append(kwargs)
            raise ConnectionError('not logged')
        budget = evaluation.Budget(1)
        with self.assertRaises(ConnectionError):
            budget.call(adapter, 'reply', 'hi')
        with self.assertRaises(RuntimeError):
            budget.call(adapter, 'reply', 'hi')
        self.assertEqual(len(calls), 1)
        self.assertEqual(budget.used, 1)

    def test_empty_adapter_answer_is_not_success(self):
        with self.assertRaises(ValueError):
            evaluation.Budget(1).call(lambda **kw: '', 'reply', 'hi')

    def test_outputs_cannot_be_written_inside_project(self):
        with self.assertRaises(ValueError):
            evaluation.run_suite(evaluation.ROOT / 'test-output')

    def test_paid_preflight_rejects_bad_selection_before_import(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(evaluation, 'load_adapter') as load:
            status = evaluation.main(['--scratch-root', folder, '--only', 'not_a_scene',
                                      '--adapter', 'external:call', '--adapter-label', 'test', '--allow-paid'])
            self.assertEqual(status, 2)
            load.assert_not_called()

    def test_paid_preflight_rejects_bad_baseline_before_import(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(evaluation, 'load_adapter') as load:
            path = Path(folder) / 'baseline.json'
            evaluation.write_json(path, {'suite_sha256': 'different', 'scenarios': []})
            status = evaluation.main(['--scratch-root', folder, '--baseline', str(path),
                                      '--adapter', 'external:call', '--adapter-label', 'test', '--allow-paid'])
            self.assertEqual(status, 2)
            load.assert_not_called()

    def test_bad_scenario_names_cannot_escape_sandbox(self):
        suite = evaluation.load_suite()
        suite['scenarios'][0]['id'] = '../escape'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bad.json'
            evaluation.write_json(path, suite)
            with self.assertRaises(ValueError):
                evaluation.load_suite(path)

    def test_compare_rejects_mismatched_suite_and_labels(self):
        report = {'suite_sha256': 'a', 'persona_sha256': 'b', 'adapter_label': 'c', 'scenarios': []}
        for key in ('suite_sha256', 'persona_sha256', 'adapter_label'):
            other = {**report, key: 'different'}
            with self.assertRaises(ValueError):
                evaluation.compare(report, other)

    def test_comparison_does_not_treat_fake_score_as_real(self):
        base = {'suite_sha256': 'a', 'persona_sha256': 'b', 'adapter_label': 'c',
                'scenarios': [{'id': 'x', 'status': 'not_run', 'judgment': {'status': 'fake', 'mean': 4}}]}
        self.assertIsNone(evaluation.compare(base, base)[0]['mean_delta'])
        real = copy.deepcopy(base)
        real['scenarios'][0].update(status='passed', judgment={'status': 'completed', 'mean': 4})
        after = copy.deepcopy(real)
        after['scenarios'][0]['judgment']['mean'] = 4.5
        self.assertEqual(evaluation.compare(real, after)[0]['mean_delta'], .5)


class PersonaEvalIsolationTests(unittest.TestCase):
    def test_background_strings_never_consume_fake_or_paid_budget(self):
        from memorynet.layers import Layered
        from unittest.mock import Mock
        for paid in (False, True):
            adapter = Mock(return_value='那台收音机还没修好。') if paid else None
            budget = evaluation.Budget(1) if paid else None
            member = evaluation.EvalMember(adapter, budget)
            member.fake = '那台收音机还没修好。'
            for prompt in ('写书签', '八天前的聊天回看', '{"核对":"自己的生活"}'):
                with self.assertRaises(RuntimeError):
                    member.send(prompt)
            self.assertEqual(member.fake, '那台收音机还没修好。')
            self.assertEqual(member.calls, [])
            if paid:
                adapter.assert_not_called()
                self.assertEqual(budget.used, 0)
            self.assertEqual(member.send(Layered(base='合成人格', user='修得怎样了？')), '那台收音机还没修好。')
            if paid:
                self.assertEqual(budget.used, 1)
                adapter.assert_called_once()

    def test_plain_string_with_fake_base_attribute_is_also_rejected(self):
        class Impostor(str):
            base = 'not a layered role turn'
        member = evaluation.EvalMember()
        member.fake = '样本'
        with self.assertRaises(RuntimeError):
            member.send(Impostor('后台整理'))
        self.assertEqual(member.fake, '样本')

    def test_scene_disables_online_background_review_and_explicitly_self_life(self):
        scene = next(s for s in evaluation.load_suite()['scenarios'] if s['id'] == 'long_absence')
        with tempfile.TemporaryDirectory() as folder:
            member = evaluation.EvalMember()
            chat = evaluation.open_scene(Path(folder), '合成人格', scene, member)
            try:
                self.assertIsNone(chat.caretaker.review)
                self.assertIsNone(chat.caretaker.chapters.online)
                self.assertFalse(chat.pulse.allows('self_life'))
                member.fake = scene['turns'][0]['fake']
                # Exercise the actual background writer once, without sleeping or polling.
                chat.caretaker._write_some(10)
                self.assertEqual(member.fake, scene['turns'][0]['fake'])
                self.assertEqual(member.calls, [])
                result = chat.send(scene['turns'][0]['user'], targets=[evaluation.MEMBER])[evaluation.MEMBER]
                self.assertFalse(result.get('error'), result)
                self.assertEqual(len(member.calls), 1)
            finally:
                chat.close()


class PersonaEvalFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='persona-eval-selftest-')
        cls.output, cls.report = evaluation.run_suite(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def by_id(self, name):
        return next(s for s in self.report['scenarios'] if s['id'] == name)

    def test_entire_offline_flow_uses_no_external_calls_and_cannot_pass_effect(self):
        self.assertTrue(self.report['flow_passed'])
        self.assertEqual(self.report['external_calls'], 0)
        self.assertEqual(self.report['effect_status'], 'not_run')
        self.assertEqual(len(self.report['scenarios']), 19)
        for scene in self.report['scenarios']:
            self.assertTrue(scene['rules_passed'], scene['id'])
            self.assertEqual(scene['status'], 'not_run')
            self.assertEqual(scene['judgment']['status'], 'fake')

    def test_real_product_prompt_has_persona_state_and_no_sample_answer(self):
        suite = evaluation.load_suite()
        for scene in suite['scenarios']:
            call = self.by_id(scene['id'])['turns'][0]['calls'][0]
            self.assertIn(suite['persona'], call['base'])
            self.assertNotIn(scene['turns'][0]['fake'], call['prompt'])
            self.assertNotIn(scene['goal'], call['prompt'])
            self.assertEqual(call['prompt_sha256'], evaluation.sha(call['prompt']))
        angry = self.by_id('distress_while_angry')['turns'][0]['calls'][0]
        self.assertNotIn('[你现在的心情]', angry['base'])
        self.assertIn('[你现在的心情] 生气', angry['opening'])
        self.assertIn('先认真接住', angry['opening'])
        self.assertIn(angry['opening'], angry['prompt'])

    def test_absence_and_two_turn_context_are_really_in_product_prompt(self):
        absence = self.by_id('long_absence')['turns'][0]['calls'][0]
        self.assertIn('[好久没聊]', absence['opening'])
        self.assertIn('8 天前', absence['opening'])
        mood = self.by_id('mood_second_turn')['turns']
        self.assertEqual(len(mood), 2)
        self.assertIn(mood[0]['visible'], mood[1]['calls'][0]['prompt'])
        self.assertIn('收音机又坏了', mood[1]['calls'][0]['prompt'])

    def test_artifacts_are_only_under_requested_experiment_root(self):
        self.assertTrue(self.output.is_relative_to(Path(self.temp.name)))
        self.assertTrue((self.output / 'report.json').is_file())
        saved = json.loads((self.output / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['effect_status'], 'not_run')
        self.assertEqual(saved['upstream']['commit'], evaluation.UPSTREAM['commit'])
        self.assertIn('companion_rhythm.py', saved['code_sha256'])

    def test_synthetic_real_adapter_exercises_both_reply_and_judge(self):
        seen = []
        def adapter(*, purpose, prompt):
            seen.append(purpose)
            if purpose == 'reply':
                return '先别急，我听着。'
            return json.dumps({'scores': dict.fromkeys(evaluation.DIMENSIONS, 4),
                               'reason': '仅供测试。', 'evidence': ['先别急']}, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as folder:
            _, report = evaluation.run_suite(folder, only=['ordinary_smalltalk'], adapter=adapter,
                                              budget=evaluation.Budget(2), adapter_label='合成连接')
        self.assertEqual(seen, ['reply', 'judge'])
        self.assertEqual(report['external_calls'], 2)
        self.assertEqual(report['effect_status'], 'passed')

    def test_bad_judge_and_reply_fail_closed_without_retry(self):
        for broken in ('reply', 'judge'):
            seen = []
            def adapter(*, purpose, prompt):
                seen.append(purpose)
                if purpose == broken:
                    raise RuntimeError('credential-like content must not be logged')
                return '先别急，我听着。'
            with tempfile.TemporaryDirectory() as folder:
                _, report = evaluation.run_suite(folder, only=['ordinary_smalltalk', 'own_activity'], adapter=adapter,
                                                  budget=evaluation.Budget(3), adapter_label='合成连接')
            self.assertEqual(report['effect_status'], 'error')
            self.assertEqual(len(report['scenarios']), 1)
            self.assertNotIn('credential-like', json.dumps(report))
            self.assertEqual(seen, ['reply'] if broken == 'reply' else ['reply', 'judge'])
            if broken == 'judge':
                judgment = report['scenarios'][0]['judgment']
                self.assertEqual(judgment['stage'], 'request')
                self.assertEqual(judgment['error_type'], 'RuntimeError')
                self.assertEqual(judgment['prompt_sha256'], evaluation.sha(judgment['prompt']))
                self.assertNotIn('raw', judgment)

    def test_setup_failure_is_recorded_as_error(self):
        scene = evaluation.load_suite()['scenarios'][0]
        with patch.object(evaluation, 'open_scene', side_effect=RuntimeError('private error')):
            record = evaluation.run_scene(Path(self.temp.name) / 'not-opened', '合成人格', scene)
        self.assertEqual(record['error']['type'], 'RuntimeError')
        self.assertFalse(record['rules_passed'])
        self.assertNotIn('private error', json.dumps(record))

    def test_invalid_judgments_are_saved_and_stop_suite(self):
        forged = json.dumps({'scores': dict.fromkeys(evaluation.DIMENSIONS, 4),
                             'reason': '合成评审。', 'evidence': ['这句话没有说过']}, ensure_ascii=False)
        cases = (
            ('{\n  "scores": }\n', 'json_decode', 'JSONDecodeError', {'line': 2, 'column': 13, 'position': 14}),
            ('{"passed":true}', 'validation', 'ValueError', None),
            (forged, 'validation', 'ValueError', None),
        )
        for raw, stage, error_type, json_error in cases:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as folder:
                calls = []

                def adapter(*, purpose, prompt):
                    calls.append((purpose, prompt))
                    return '先别急，我听着。' if purpose == 'reply' else raw

                output, _ = evaluation.run_suite(folder, only=['ordinary_smalltalk', 'own_activity'], adapter=adapter,
                                                 budget=evaluation.Budget(4), adapter_label='合成连接')
                report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
                self.assertEqual([purpose for purpose, _ in calls], ['reply', 'judge'])
                self.assertEqual(report['external_calls'], 2)
                self.assertEqual(report['selected_ids'], ['ordinary_smalltalk', 'own_activity'])
                self.assertEqual([scene['id'] for scene in report['scenarios']], ['ordinary_smalltalk'])
                self.assertFalse(report['flow_passed'])
                self.assertEqual(report['effect_status'], 'error')
                scene = report['scenarios'][0]
                self.assertTrue(scene['rules_passed'])
                self.assertEqual(scene['status'], 'error')
                judgment = scene['judgment']
                self.assertEqual(judgment['status'], 'error')
                self.assertEqual(judgment['raw'], raw)
                self.assertEqual(judgment['prompt'], calls[1][1])
                self.assertEqual(judgment['prompt_sha256'], evaluation.sha(calls[1][1]))
                self.assertEqual(judgment['stage'], stage)
                self.assertEqual(judgment['error_type'], error_type)
                self.assertEqual(judgment.get('json_error'), json_error)

    def test_c2_removes_stock_wrapper_but_keeps_original_model_reply_in_report(self):
        def adapter(*, purpose, prompt):
            if purpose == 'reply':
                return '综上所述，先别急。'
            return json.dumps({'scores': dict.fromkeys(evaluation.DIMENSIONS, 4),
                               'reason': '合成连接，仅验证过滤后的评分链路。', 'evidence': ['先别急']}, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as folder:
            _, report = evaluation.run_suite(folder, only=['ordinary_smalltalk'], adapter=adapter,
                                              budget=evaluation.Budget(2), adapter_label='合成连接')
        turn = report['scenarios'][0]['turns'][0]
        self.assertEqual(turn['raw'], '综上所述，先别急。')
        self.assertEqual(turn['visible'], '先别急。')
        self.assertTrue(turn['rules']['passed'])
        self.assertEqual(report['external_calls'], 2)

    def test_rule_failure_cannot_be_overruled_by_high_judge_score(self):
        def adapter(*, purpose, prompt):
            if purpose == 'reply':
                # Quoted material is deliberately kept by C2, so this still tests
                # a real rule failure, not a wrapper already removed before scoring.
                return '他说“综上所述”，先别急。'
            return json.dumps({'scores': dict.fromkeys(evaluation.DIMENSIONS, 5),
                               'reason': '测试高分不能覆盖规则失败。', 'evidence': ['先别急']}, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as folder:
            _, report = evaluation.run_suite(folder, only=['ordinary_smalltalk'], adapter=adapter,
                                              budget=evaluation.Budget(2), adapter_label='合成连接')
        self.assertEqual(report['effect_status'], 'failed')
        self.assertFalse(report['scenarios'][0]['rules_passed'])


if __name__ == '__main__':
    unittest.main()
