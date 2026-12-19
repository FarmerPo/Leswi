"""Explicit yard-only quick/full entry; the publishing runner remains unchanged."""
import argparse
import json
import math
import os
import pathlib
import platform
import tempfile
import time

from memorynet import testimpact, testproof, testrun

ROOT = pathlib.Path(__file__).resolve().parents[1]
QUICK = ['tests.test_yard_quick']
# These groups exercise movement, seating, body geometry and first-person interaction.
MOTION = frozenset('''test_yardmotions test_yard_motion_checker test_yard_first_person
 test_yard_bed_turn test_yard_bubble_beds test_yard_commands_page test_yard_cushion
 test_yard_desk_page test_yard_furniture_rehearsal test_yard_live_regressions test_yard_page
 test_yard_page_endings test_yard_positioning test_yard_rooms test_yard_room_expansion
 test_yard_rooms_acceptance test_yard_sit_page test_yard_soft_page test_yard_user_touch
 test_yard_nav_page test_yard_sim_page test_yard_route_budget test_yard_sense_page
 test_yard_broadcast test_yard_mouse test_yard_look'''.split())
# Only explicitly visual/audio changes may omit the long motion checks. Unknown yard files cannot.
VISUAL = frozenset('''yard_bgm.js bgm.html yard_photo.js yard_bubble.js
 yard_lighting.js yard_room_decor.js room_appearance.js room_preview.html'''.split())


def select(before, after, groups):
    if not isinstance(before, dict) or not before:
        return groups, '改前清单缺失或无效，保守跑完整院子。'
    changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    motion, extra = False, set()
    for name in changed:
        path = pathlib.PurePosixPath(name)
        if name not in before or name not in after:
            return groups, '源码或测试文件增加、删除，保守跑完整院子。'
        if name.startswith('memorynet/webui/yard/'):
            motion |= len(path.parts) != 4 or path.name not in VISUAL
        elif name in ('memorynet/yardmotions.py', 'memorynet/yard_bodies.py'):
            motion = True
        elif name.startswith('tests/'):
            if path.name.startswith('test_yard') and path.suffix == '.py':
                extra.add('tests.' + path.stem)
                motion |= path.stem in MOTION
            else:
                return groups, '测试辅助代码变化，保守跑完整院子。'
        elif name.startswith('memorynet/') and path.stem not in testimpact.ORDINARY:
            return groups, '共用代码变化，保守跑完整院子。'
    selected = [g for g in groups if g == QUICK or g[0] in extra or (motion and g[0].split('.')[1] in MOTION)]
    return selected, '快速总体检查' + ('，动作相关或未知院子文件变化，补跑完整动作组。' if motion else '；没有动作相关变化。')


def machine():
    return [platform.node(), platform.system(), platform.machine()]


def main(argv=None):
    started = time.time()
    parser = argparse.ArgumentParser(description='院子专用检查：快速总体检查、按改动补动作、显式完整检查')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--since', help='与本机基准 JSON 比较，选择本轮检查')
    mode.add_argument('--record-baseline', help='运行快速检查并保存本机源码与耗时基准，不代表全套通过')
    mode.add_argument('--full', action='store_true', help='保留全部院子检查，串行运行')
    parser.add_argument('--report', help='保存逐组结果 JSON')
    args = parser.parse_args(argv)
    if not os.environ.get('LESWI_YARD_TEST_CACHE'):
        # Set this before any yard helper is imported, so standalone runs never create .test-tmp in the project.
        cache_holder = tempfile.TemporaryDirectory(prefix='yard-check-cache-', ignore_cleanup_errors=True)
    else:
        cache_holder = None
    try:
        extra = {'LESWI_YARD_TEST_CACHE': os.environ.get('LESWI_YARD_TEST_CACHE') or cache_holder.name,
                 'LESWI_YARD_FRAME_BASELINE': 'null'}
        all_groups = [QUICK] + [['tests.' + p.stem] for p in sorted((ROOT / 'tests').glob('test_yard*.py'))
                               if p.stem != 'test_yard_quick']
        current = testimpact.manifest(ROOT)
        baseline = None
        if args.since:
            try:
                baseline = json.loads(pathlib.Path(args.since).read_text(encoding='utf-8'))
                if (baseline['schema'] != 1 or baseline['machine'] != machine() or
                        not all(math.isfinite(baseline['performance'][k]) and baseline['performance'][k] > 0
                                for k in ('p95Ms', 'controlMs', 'coldMotionMs'))):
                    raise ValueError('本机基准不匹配')
                groups, reason = select(baseline['sources'], current, all_groups)
                extra['LESWI_YARD_FRAME_BASELINE'] = json.dumps(baseline['performance'])
            except (OSError, ValueError, KeyError, TypeError):
                groups, reason = all_groups, '本机基准无法校验，保守跑完整院子；没有历史性能结论。'
                baseline = None
        elif args.full:
            groups, reason = all_groups, '显式完整院子检查，原有断言全部保留。'
        else:
            groups, reason = [QUICK], '建立本机快速检查基准；这不代表完整动作检查通过。'
        print(reason, flush=True)
        with tempfile.TemporaryDirectory(prefix='yard-check-report-') as folder:
            quick_report = pathlib.Path(folder) / 'quick.json'
            extra['LESWI_YARD_QUICK_REPORT'] = str(quick_report)
            report = {'scope': 'yard-full' if groups == all_groups else 'yard-quick',
                      'reason': reason, 'groups': groups, 'attempts': [], 'phases': []}
            # Deliberately no retries: a slow frame must fail this invocation, not pass on a quiet retry.
            totals, passed = {}, True
            for group in groups:
                began = time.perf_counter()
                print('开始测试组：' + group[0], flush=True)
                names, ok, counts, output = testrun._run(group, str(ROOT), started + 5400, extra)
                seconds = time.perf_counter() - began
                ok = ok and counts.get('ran', 0) > 0 and not counts.get('skipped')
                passed &= ok
                for key, value in counts.items():
                    totals[key] = totals.get(key, 0) + value
                report['attempts'].append(dict(names=names, ok=ok, counts=counts, seconds=seconds, output=output))
                print(output, flush=True)
                print(f'结束测试组：{group[0]} · {seconds:.1f} 秒 · ' + ('通过' if ok else '失败'), flush=True)
            report.update(ok=passed, totals=totals)
            # A changing checkout cannot produce a reusable baseline for code that was never checked.
            if testimpact.manifest(ROOT) != current:
                passed = report['ok'] = False
                print('检查期间源码变化，本轮结果不能作为稳定源码的验证。', flush=True)
            report['seconds'] = time.time()-started
            if args.record_baseline and passed:
                testproof.atomic(args.record_baseline, {'schema': 1, 'machine': machine(), 'sources': current,
                                                      'performance': json.loads(quick_report.read_text(encoding='utf-8'))})
                print('已保存本机基准：' + args.record_baseline, flush=True)
            if args.report:
                testproof.atomic(args.report, report)
            print(f'院子检查实际等待：{report["seconds"]:.1f} 秒；' + ('通过' if passed else '失败'), flush=True)
            return 0 if passed else 1
    finally:
        if cache_holder:
            cache_holder.cleanup()


if __name__ == '__main__':
    raise SystemExit(main())
