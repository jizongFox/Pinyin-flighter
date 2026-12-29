"""Synthetic regression tests for local, aggregate-only usage evaluation."""

import contextlib
import gzip
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "eval"))
from usage_eval import idle_runs, load_window, main, overview, simulate_idle  # noqa: E402
from usage_replay import attribute, build_menu, filter_menu, memory_replay, metrics  # noqa: E402
from generation_policy import joint_generated  # noqa: E402
from typo_profile import learn, load_profile, signature  # noqa: E402
from typo_eval_profile import replay  # noqa: E402
from typing_replay import manual_edit  # noqa: E402

START = datetime(2026, 12, 6)


def event(minutes, kind, **fields):
    return START + timedelta(minutes=minutes), {"event": kind, **fields}


def decision(keys, **fields):
    return event(1, "decision", input=keys, ctx="合成上文", used=True, order=[0, 1], **fields)


def candidates():
    return [{"text": "甲词", "rime_rank": 0, "lm": -2, "note": ""},
            {"text": "乙词", "rime_rank": 2, "lm": -7, "note": ""}]


def picked(keys, text, **match):
    return event(1.01, "commit", keys=keys, text=text, decision={"age_ms": 600, **match})


class UsageTest(unittest.TestCase):
    def test_initial_swap_replay_protects_short_input_and_checks_phrase_prefix(self):
        d = dict(input='mzy', order=[1, 0], margin=6, cands=[
            dict(text='满足于', rime_rank=0, lm=-12, note=''),
            dict(text='怎么样', rime_rank=0, lm=-6, note='zmy', penalty=0)])
        self.assertEqual([c.text for c in build_menu(d, 3)], ['满足于', '怎么样'])
        d['margin'] = 2.9
        self.assertEqual([c.text for c in build_menu(d, 3)], ['满足于'])
        d.update(input='nijuedemzy', margin=6)
        d['cands'][0]['text'] = '你觉得满足于'
        d['cands'][1].update(text='你觉得怎么样', note='nijuedezmy')
        self.assertEqual(build_menu(d, 3)[0].text, '你觉得怎么样')
        d['cands'][1]['text'] = '您觉得怎么样'
        self.assertEqual(build_menu(d, 3)[0].text, '你觉得满足于')

    def test_manual_evidence_requires_an_independent_selected_edit(self):
        sample = SimpleNamespace(keys='zuihou', target='最后', time=START, context='上文')
        branch = dict(input='zuohou', cands=[dict(text='最后', note='zuihou')])
        history = [(START, branch), (START, dict(input='zuihou'))]
        edit = manual_edit(sample, history)
        self.assertEqual(edit, ('zuohou', 'zuihou'))
        self.assertFalse(learn([], [edit]))
        chosen = SimpleNamespace(source='correction', keys='zuojin', correction='zuijin')
        self.assertEqual(learn([chosen], [edit]), {'o>i'})
        branch['input'] = 'zuiho'
        self.assertIsNone(manual_edit(sample, history))
        branch.update(input='zuohou', cands=[dict(text='最后', note='')])
        self.assertIsNone(manual_edit(sample, history))

    def test_edit_direction_and_invalid_edits(self):
        self.assertEqual(signature('wanshan', 'wanshang'), '+g')
        self.assertEqual(signature('wanshang', 'wanshan'), '-g')
        self.assertEqual(signature('zuohou', 'zuihou'), 'o>i')
        self.assertEqual(signature('nhiao', 'nihao'), '~hi')
        for variant in ('nihao', 'n', 'nhiao1', 'nihouu', ''):
            self.assertIsNone(signature('nihao', variant))

    def test_profile_needs_distinct_inputs_and_only_moves_matching_correction(self):
        def selected(keys):
            raw = candidates()
            raw[1].update(note=keys + 'g', rime_rank=0, penalty=8)
            samples, _, _ = attribute([decision(keys, cands=raw), picked(keys, '乙词', correction=keys + 'g')])
            return samples[0]

        first = selected('wanshan')
        self.assertFalse(learn([first, first]))
        profile = learn([first, selected('beijin')])
        self.assertEqual(profile, {'+g'})
        raw = candidates() + [dict(text='丙词', rime_rank=0, lm=-3, note='wanshang', penalty=8)]
        raw[1]['lm'] = -7.2
        d = dict(cands=raw, order=[0, 1, 2], ctx='上文', margin=-9)
        self.assertFalse(any(c and c.source == 'correction' for c in build_menu(d, 3)))
        self.assertEqual([c.text for c in replay(first, d, 3, profile) if c], ['甲词', '丙词', '乙词'])
        self.assertEqual(raw[2]['penalty'], 8)

    def test_profile_rejects_whole_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'profile.json'
            path.write_text('["nihao"]')
            with self.assertRaises(ValueError):
                load_profile(path)

    def test_rotation_dedup_and_summary_privacy(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            first = dict(event(1, "commit", keys="synthetic_private_keys", text="合成隐私文字")[1],
                         time=(START + timedelta(minutes=1)).isoformat())
            second = {"time": START.isoformat(), "event": "skipped", "reason": "late"}
            line = json.dumps(first)
            (folder / "decisions.jsonl").write_text(line + "\n{}\n", encoding="utf-8")
            with gzip.open(folder / "decisions.1.jsonl.gz", "wt") as f:
                f.write(line + "\n" + json.dumps(second) + "\n")
            rows, quality = load_window(folder, START, START + timedelta(minutes=2))
            self.assertEqual([r["event"] for _, r in rows], ["skipped", "commit"])
            self.assertEqual(quality, {"坏行或缺必要字段": 1, "跨文件重复": 1})
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                original = sys.argv
                try:
                    sys.argv = ["usage_eval", "--log-dir", temp, "--since", START.isoformat(),
                                "--until", (START + timedelta(minutes=2)).isoformat()]
                    main()
                finally:
                    sys.argv = original
            self.assertNotIn("synthetic_private_keys", output.getvalue())
            self.assertNotIn("合成隐私文字", output.getvalue())
            self.assertNotIn(temp, output.getvalue())

    def test_every_dialogue_status_and_guess_is_counted(self):
        rows = [event(n, "prediction", used=True, cands=["甲词"], ms=1, dialogue_status=s)
                for n, s in enumerate(["matched", "no_window", "no_window", "合成 text"])]
        rows += [event(n, "commit", keys="jiaci", text="甲词", decision=None, predicted=dict(place=place, dialogue=dialogue))
                 for n, (place, dialogue) in enumerate([(0, True), (2, True), (None, True), (4, True), (None, False)])]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            overview(rows, [], [], {})
        self.assertIn("对话上下文： {'matched': 1, 'no_window': 2, '其他': 1}", output.getvalue())
        self.assertIn("在结合对话联想里：第 1 个 1/4 (25.0%)，前 3 个 2/4 (50.0%)，前 7 个 3/4 (75.0%)", output.getvalue())
        self.assertIn("在普通联想里：第 1 个 0/1 (0.0%)", output.getvalue())

    def test_no_search_back_across_requests_or_restart(self):
        q = decision("jiaci", cands=candidates())
        c = picked("jiaci", "甲词")
        self.assertEqual(attribute([q, c])[2], {"rime": 1})
        self.assertEqual(attribute([q, c, c])[2], {"rime": 1, "无相邻决策或请求跳过": 1})
        for event_kind, fields in (("skipped", {}), ("service", {"what": "start"})):
            self.assertFalse(attribute([q, event(1.005, event_kind, **fields), c])[0])
        self.assertFalse(attribute([q, picked("notjiaci", "甲词")])[0])
        self.assertFalse(attribute([q, picked(5, 2)])[0])

    def test_prediction_keeps_model_position(self):
        q = event(1, "prediction", used=True, cands=["甲词", "乙词"])
        c = picked("", "乙词", prediction=True, ai_pos=1)
        self.assertEqual(attribute([q, c])[1], [(c[0], 1)])

    def test_observed_source_is_not_overwritten_by_inference(self):
        q = decision("jiaci", cands=candidates())
        c = picked("jiaci", "甲词")
        c[1]["selection"] = {"source": "correction", "index": 0}
        self.assertEqual(attribute([q, c])[2], {"直读来源与服务冲突": 1})

    def test_legacy_same_key_requests_are_ambiguous_even_with_identical_context(self):
        first = decision("jiaci", cands=candidates())
        second = decision("jiaci", cands=candidates())
        self.assertEqual(attribute([first, second, picked("jiaci", "甲词")])[2],
                         {"同键存在多个未区分的请求": 1})

    def test_legacy_rounded_tie_and_exact_indices(self):
        _, d = decision("jiaci", cands=candidates(),
                        generated={"cands": ["另甲", "另乙"], "lm": [-3, -3], "shown": [1]})
        self.assertIsNone(build_menu(d, 3))
        d["generated"]["shown_indices"] = [1]
        self.assertEqual([c.text if c else None for c in build_menu(d, 3)], ["甲词", None, "另乙", "乙词"])
        d["cache"] = True
        self.assertIsNotNone(build_menu(d, 3))
        del d["generated"]
        self.assertIsNone(build_menu(d, 3))
        d["generation_requested"] = False
        self.assertIsNotNone(build_menu(d, 3))

    def test_correction_before_generation_and_displacement(self):
        raw = candidates()[:1] + [{"text": "纠正", "rime_rank": 0, "lm": -6, "penalty": 8, "note": "changed"}]
        hidden = decision("jiaci", cands=raw, margin=-12.1)[1]
        self.assertEqual([x.text for x in build_menu(hidden, 3)], ["甲词"])
        q = decision("jiaci", cands=raw, margin=-12,
                     generated={"cands": ["另乙"], "lm": [-22], "shown": [1], "shown_indices": [0]})
        c = picked("jiaci", "纠正", correction=True)
        sample = attribute([q, c])[0][0]
        self.assertEqual([x.text for x in sample.menu], ["甲词", "纠正", "另乙"])
        filtered = filter_menu(sample, "rime-second-and-short", 0)
        self.assertEqual([x.text for x in filtered], ["甲词", "纠正"])
        self.assertEqual(metrics([(sample, filtered)])["top2"], 1)

    def test_generation_scores_keep_rime_ties_and_positions(self):
        self.assertEqual(joint_generated([0, -2], [-1, -4], 0, 0, 2, 5, "off"), [(1, 0), (3, 1)])
        self.assertEqual(joint_generated([0, -2], [-1, -4], 0, 0, 2, 5, "rime-second"), [(1, 0)])
        self.assertEqual(joint_generated([0, -2], [-2], 0, 0, 2, 5, "rime-second"), [(2, 0)])
        self.assertEqual(joint_generated([], [-1, -40], 0, 0, 2, 5, "rime-second-and-short"), [(0, 0), (1, 1)])
        self.assertEqual(joint_generated([0], [-1, -40], 0, 0, 2, 9, "rime-second-and-short"), [(1, 0), (2, 1)])

    def test_memory_never_reads_future_choice(self):
        raw = [{"text": "甲词", "rime_rank": 0, "lm": 0, "note": ""},
               {"text": "乙词", "rime_rank": 1, "lm": -.1, "note": ""}]
        rows = [event(0, "service", what="start", beta=0)]
        for n in (1, 2):
            rows += [event(n, "decision", input="jiaci", ctx="合成", used=True, order=[0, 1], cands=raw),
                     event(n+.01, "commit", keys="jiaci", text="乙词", decision={"age_ms": 600})]
        samples, _, _ = attribute(rows)
        self.assertEqual([menu[0].text for _, menu in memory_replay(samples, 1, 1, 7)], ["甲词", "乙词"])
        self.assertEqual([menu for _, menu in memory_replay(samples, 0, 1, 7)], [s.menu for s in samples])

    def test_idle_ignores_commits_and_clips_at_stop(self):
        rows = [event(0, "service", what="model loaded"), event(25, "commit"),
                event(31, "service", what="model unloaded (idle)"),
                event(49, "skipped", reason="model loading"),
                event(49.1, "skipped", reason="model loading"),
                event(50, "service", what="model loaded"), event(60, "service", what="stop")]
        runs, actual = idle_runs(rows)
        self.assertEqual(actual["释放后跳过"], 2)
        self.assertEqual(simulate_idle(runs, 30), (41, 1, 0))
        self.assertEqual(simulate_idle(runs, 60), (60, 0, 2))


if __name__ == "__main__":
    unittest.main()
