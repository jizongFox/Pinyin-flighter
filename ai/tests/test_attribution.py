"""Real librime/Lua attribution tests using an isolated socket and deterministic scores; use of the dialogue."""

import argparse
import asyncio
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

AI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AI / "server"))
sys.path.insert(0, str(AI / "eval"))
from aipinyin_server import Service  # noqa: E402
from usage_replay import attribute  # noqa: E402


class Scores:
    prefixes = {}

    @staticmethod
    def ranked(_ctx, cands, ranks, _beta, _penalties):
        return sorted(range(len(cands)), key=lambda i: ranks[i]), [-2.0] * len(cands)


class DialogueTest(unittest.TestCase):
    """What the server does with the reader's answers. The reader itself: test_dialogue.py."""

    def setUp(self):
        self.answer, self.prompts, self.rows = {"status": "other_window"}, [], []

        def predict(ctx, *, deadline):
            self.prompts.append(ctx)
            self.service.scorer.prefixes[ctx] = True
            if "出错" in ctx:
                raise RuntimeError(ctx)
            return ["亮度", "曝光"] if "照片" in ctx else ["方向", "位置"]

        self.service = Service(None, 3, 32, 1800, True)
        self.service.scorer = SimpleNamespace(prefixes={}, generator=SimpleNamespace(predict=predict))
        self.service.dialogue = SimpleNamespace(ask=lambda: None, current=lambda: self.answer)
        self.service.record = lambda event, **fields: self.rows.append({"event": event, **fields})

    def say(self, text, history):
        """Commit text and ask for predictions, as the client does. -> what the model was given"""
        self.service.commit(f"AIPC\tkeys\t{text}")
        self.reply = self.service.request(f"AIPP\t9999999999999\t{history}")
        return self.prompts[-1]

    def test_only_words_typed_into_this_conversation_since_the_last_message(self):
        photo = dict(status="ready", conversation="ses_1", reply="照片太暗", sent=0)
        self.assertEqual(self.say("好的", "好的"), "好的")
        self.answer = photo
        self.assertEqual(self.say("我想", "好的我想"), "对方：照片太暗 我：我想")
        self.assertEqual(self.reply, "亮度\t曝光")
        self.answer = {"status": "other_window"}
        self.assertEqual(self.say("收到", "好的我想收到"), "好的我想收到")
        self.answer = photo
        self.assertEqual(self.say("调一下", "好的我想收到调一下"), "对方：照片太暗 我：我想调一下")
        self.answer = dict(photo, sent=time.time())  # the message went out
        self.assertEqual(self.say("再", "收到调一下再"), "对方：照片太暗 我：再")
        self.answer = {"status": "pending"}
        self.assertEqual(self.say("看", "调一下再看"), "调一下再看")
        self.answer = photo
        self.service.request("AIPP\t9999999999999\t调一下再看看")  # overtook its commit
        self.assertEqual(self.prompts[-1], "调一下再看看")
        self.assertEqual([r["dialogue_status"] for r in self.rows if r["event"] == "prediction"],
                         ["other_window", "matched", "other_window", "matched", "matched", "pending", "no_draft"])

    def test_the_reply_is_neither_logged_nor_kept(self):
        self.answer = dict(status="ready", conversation="ses_1", reply="照片太暗", sent=0)
        self.say("我想", "我想")
        prediction = self.rows[-1]
        self.assertEqual((prediction["ctx"], prediction["cands"], prediction["conversation"]), (len("对方：照片太暗 我：我想"), [2, 2], "ses_1"))
        self.say("曝光过度", "我想曝光过度")
        self.assertEqual(self.rows[-2]["predicted"], {"place": 1, "dialogue": True})
        self.say("出错", "曝光过度出错")
        self.assertEqual((self.reply, self.rows[-1]["event"]), ("ERR prediction", "error"))
        self.assertNotIn("照片", str(self.rows))
        self.assertFalse(self.service.scorer.prefixes)


class AttributionTest(unittest.IsolatedAsyncioTestCase):
    driver = AI / "eval/rime_keys"
    rime_dir = AI / "eval/rime_ai"

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="aip-attr-", dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        directory = Path(self.temp.name)
        self.rime = directory / "rime"
        await asyncio.to_thread(shutil.copytree, self.rime_dir, self.rime, symlinks=True)
        config = self.rime / "aipinyin.yaml"
        yaml = config.read_text(encoding="utf-8")
        # Force librime to rebuild the private configuration even on same-second copies.
        config.unlink()
        config.write_text(yaml.replace("log_selected_candidate: false", "log_selected_candidate: true")
                          .replace("predict: true", "predict: false").replace("generate: true", "generate: false")
                          .replace("correction: true", "correction: false"), encoding="utf-8")
        await asyncio.to_thread(shutil.rmtree, self.rime / "build")
        self.path = directory / "attr.sock"
        self.service = Service(None, 3, 32, 1800, True)
        self.service.scorer = Scores()
        self.rows = []
        self.service.record = lambda event, **fields: self.rows.append((datetime.now(), {"event": event, **fields}))
        self.server = await asyncio.start_unix_server(self.service.handle, str(self.path))
        self.addAsyncCleanup(self.server.wait_closed)
        self.addCleanup(self.server.close)

    async def enter(self, script):
        proc = await asyncio.create_subprocess_exec(
            str(self.driver), str(self.rime), "rime_ice", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=dict(os.environ, AIPINYIN_SOCKET=str(self.path)),
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(script.encode()), 90)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        self.assertEqual(proc.returncode, 0, err.decode())
        return out.decode()

    def events(self, event):
        return [r for _, r in self.rows if r["event"] == event]

    async def test_weak_correction_threshold(self):
        class CorrectionScores:
            prefixes = {}
            margin = -13

            def ranked(self, _ctx, cands, ranks, _beta, penalties):
                scores = [-50.0] * len(cands)
                scores[0] = -5.0
                if '最后' in cands:
                    i = cands.index('最后')
                    scores[i] = scores[0] + self.margin + penalties[i]
                order = sorted(range(len(cands)), key=lambda j: penalties[j] - scores[j])
                return order, scores

        scorer = self.service.scorer = CorrectionScores()
        config = self.rime / 'aipinyin.yaml'
        config.write_text(config.read_text().replace('correction: false', 'correction: true'))
        for margin, context in [(-13, '我们讨论到'), (-12, '我们坚持到')]:
            scorer.margin = margin
            out = await self.enter(f'{context}\tzuohou\n')
            decision = self.events('decision')[-1]
            self.assertEqual(decision['margin'], margin)
            self.assertIn('cands=左后|', out)
            self.assertEqual('cands=左后|最后|' in out, margin == -12, out)

    async def test_prefix_completion(self):
        class Predictor:
            @staticmethod
            def predict(_ctx, *, deadline):
                return ['的', '公司', '会议', '公园']

        self.service.scorer.generator = Predictor()
        config = self.rime / 'aipinyin.yaml'
        config.write_text(config.read_text().replace('predict: false', 'predict: true')
                          .replace('predict_complete: false', 'predict_complete: true'))
        out = await self.enter('明天\tkaihui {space} go {Click3}\n')
        self.assertIn('{Click3}\thandled=1\tcommit=公司', out)
        self.assertEqual(self.events('commit')[-1]['selection'], {'source': 'completion', 'index': 2})
        self.assertIsNone(self.events('commit')[-1]['decision'])
        dismissed = await self.enter('明天\tkaihui {space} {Escape} go\n')
        self.assertNotIn('公司', dismissed.split('{Escape}')[-1])
        result = await self.enter('明天\tkaihui {space} go {Escape} go\n')
        self.assertNotIn('公司', result.split('{Escape}')[-1])
        numeric = await self.enter('明天\tkaihui {space} go 3\n')
        self.assertIn('3\thandled=1\tcommit=公司', numeric)
        self.assertNotIn('公园', numeric.split('go\t')[-1].split('\n')[0])

    async def test_mouse_selects_prediction_from_its_own_request(self):
        class Predictor:
            @staticmethod
            def predict(_ctx, *, deadline):
                return ["预告", "提示"]

        self.service.scorer.generator = Predictor()
        config = self.rime / "aipinyin.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("predict: false", "predict: true"),
                          encoding="utf-8")
        out = await self.enter("我们明天\tkaihui {space} {Click2}\n")
        self.assertIn("{Click2}\thandled=1\tcommit=提示", out)
        prediction = self.events("prediction")[0]  # the click can itself trigger another prediction
        _, commit = self.events("commit")
        self.assertEqual(commit["selection"], {"source": "prediction", "index": 1})
        self.assertEqual(commit["trace"], prediction["trace"])
        self.assertEqual(commit["attribution"], "trace")
        self.assertEqual(attribute(self.rows)[2]["prediction"], 1)
        print("联想鼠标：选择第 2 项，按自己的联想请求归因")

    async def test_mouse_selects_actual_second_candidate(self):
        out = await self.enter("我在研究量化交易的\tdongliang {Click2}\n")
        self.assertIn("{Click2}\thandled=1\tcommit=动量", out)
        [commit] = self.events("commit")
        self.assertEqual(commit["selection"], {"source": "rime", "index": 1})
        self.assertEqual(commit["attribution"], "trace")
        samples, _, _ = attribute(self.rows)
        self.assertEqual([(s.target, s.baseline) for s in samples], [("动量", 1)])
        print("鼠标：通过当前页选择 API 选第 2 项，来源和索引均吻合")

    async def test_composed_commit_is_unknown(self):
        out = await self.enter("测试上文\tnihaoshijie {Click2} {space}\n")
        self.assertIn("{Click2}\thandled=1\tcommit=\tcands=", out)
        self.assertIn("{space}\thandled=1\tcommit=你好世界", out)
        [commit] = self.events("commit")
        self.assertEqual(commit["attribution"], "unknown")
        self.assertIsNone(commit["decision"])
        self.assertNotIn("selection", commit)
        self.assertEqual(attribute(self.rows)[2], {"无可靠请求关联": 1})
        print("分段：先选“你好”再上屏“世界”，合成上屏不冒认单段候选")

    async def test_same_word_in_two_sessions_and_missing_trace(self):
        out = await self.enter("完全相同上文\t{Session1} dongliang {Session2} dongliang "
                               "{Session1} {Click2} {Session2} {Click2}\n")
        self.assertEqual(out.count("{Click2}\thandled=1\tcommit=动量"), 2)
        first, second = self.events("commit")
        decisions = [r for r in self.events("decision") if r["input"] == "dongliang"]
        self.assertEqual(len(decisions), 2)
        self.assertNotEqual(decisions[0]["trace"], decisions[1]["trace"])
        self.assertTrue(decisions[1]["cache"])  # identical input and context share model scores
        self.assertEqual([first["trace"], second["trace"]], [r["trace"] for r in decisions])
        self.assertEqual([first["attribution"], second["attribution"]], ["trace", "trace"])
        self.assertEqual(attribute(self.rows)[2], {"rime": 2})
        # Missing/evicted IDs must not fall back to either of the exact same-key/text decisions.
        self.service.commit("AIPC\tdongliang\t动量\trime\t1\t")
        self.service.commit("AIPC\tdongliang\t动量\trime\t1\t00000000-0000-0000-0000-000000000000:1")
        for record in self.events("commit")[-2:]:
            self.assertIsNone(record["decision"])
            self.assertEqual(record["attribution"], "unknown")
        print("双会话：同上文、同键、同词分别绑定各自请求；缺标识和不存在的标识都记未知")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", type=Path, default=AttributionTest.driver)
    parser.add_argument("--rime-dir", type=Path, default=AttributionTest.rime_dir)
    args = parser.parse_args()
    AttributionTest.driver, AttributionTest.rime_dir = args.driver, args.rime_dir
    unittest.main(argv=[sys.argv[0]], verbosity=2)
