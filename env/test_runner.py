"""Offline playback. Never attach to WeChat, open audio or write the user's cache."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

try:
    import export_essence
except ImportError:
    export_essence = None
try:
    import export_share
except ImportError:
    export_share = None
import llm_fallback
import solver as s
import vocabgo_bot as bot
from test_solver import wrong_phrase_document, doc, txt, btn, grp


class RunnerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.ui = stack.enter_context(patch.object(bot, "win_uia"))
        self.ui.find_vocabgo_window.return_value = (1, 1, False)
        self.ui.get_document_snapshot.return_value = ("", [1])
        self.ui.click_node_or_rect.return_value = "invoke"
        self.audio = stack.enter_context(patch.object(bot, "audio_asr"))
        self.audio.check_audio_capabilities.return_value = dict(loopback=True, sapi_en=True, whisper=False)
        stack.enter_context(patch.object(bot, "__file__", str(self.root / "bot.py")))
        stack.enter_context(patch.object(bot.llm_fallback, "load_config", return_value=None))
        self.notify = stack.enter_context(patch.object(bot, "_notify_manual_attention"))
        stack.enter_context(patch.object(s, "lookup_word_online", side_effect=AssertionError("network")))
        stack.enter_context(patch("builtins.input", side_effect=AssertionError("unexpected prompt")))
        self.clock = stack.enter_context(patch.object(bot, "time"))
        self.now = 0
        self.clock.time.side_effect = self.clock.monotonic.side_effect = lambda: self.now
        self.clock.sleep.side_effect = self.advance
        self.page = stack.enter_context(patch.object(s, "classify_page"))
        self.question = s.ScreenState(s.SCREEN_LISTENING_CHOICE, {
            "options": [{"text": "A", "idx": 1, "rect": (0, 0, 1, 1)}, {"text": "B"}],
            "play_idx": 3,
        })

    def advance(self, seconds):
        self.now += seconds
        if self.now > 25:
            raise AssertionError("loop did not stop")

    def run_replay(self):
        return bot.run_bot(resize=False, min_delay=0, max_delay=0)

    def test_phrase_feedback_reaches_continue_and_next_screen(self):
        feedback = s.classify_screen(wrong_phrase_document())
        self.page.side_effect = [feedback, self.question, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once_with(
            feedback.data.get("continue_idx"), feedback.data["continue_rect"], prefer_background=True, expected_hwnd=1)
        cache = s.GlossaryStore(str(self.root / "data" / "vocab_cache.json"))
        self.assertIsNone(cache.get("surpass"))

    def test_delayed_feedback_does_not_click_twice(self):
        answered = s.ScreenState(self.question.screen_type, dict(self.question.data, answered=True))
        self.page.side_effect = lambda *_: self.question if self.now < 1.6 else answered
        with patch.object(bot, "_handle_listening", return_value=0):
            self.ui.get_document_snapshot.side_effect = [("", [1])] * 8 + [KeyboardInterrupt()]
            self.run_replay()
        self.ui.click_node_or_rect.assert_called_once()
        self.ui.click_rect.assert_not_called()

    def test_unknown_is_not_confirmation(self):
        self.page.side_effect = [s.ScreenState(s.SCREEN_UNKNOWN), s.ScreenState(s.SCREEN_HOME)]
        ok, state = bot._wait_after_action(1, self.question.screen_type, bot._question_signature(self.question))
        self.assertTrue(ok)
        self.assertEqual(state.screen_type, s.SCREEN_HOME)

    def test_timeout_stops_without_reselecting(self):
        self.page.return_value = self.question
        with patch.object(bot, "_handle_listening", return_value=0):
            self.assertEqual(self.run_replay(), 1)
        self.ui.click_node_or_rect.assert_called_once()
        self.ui.click_rect.assert_not_called()
        self.assertIn("LISTENING_CHOICE", (self.root / "data" / "last_failure.txt").read_text(encoding="utf8"))

    def test_resume_missing_batch_explains_why(self):
        self.page.return_value = self.question
        with patch.object(bot, "_prompt_choice", side_effect=KeyboardInterrupt):
            self.run_replay()
        self.audio.recognize_word_from_wav.assert_not_called()
        self.assertIn("缺少本批词表", self.output.getvalue())
        self.assertNotIn("置信度不足", self.output.getvalue())

    def test_resume_listening_after_restart(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Reading2","words":["abound","principal"]}')
        self.page.return_value = self.question
        with patch.object(bot, "_handle_listening", side_effect=KeyboardInterrupt) as listen:
            self.run_replay()
        self.assertEqual(listen.call_args.kwargs["batch_words"], ["abound", "principal"])

    def test_listening_never_uses_back_as_play(self):
        tree = doc(grp(txt("\ue693")), grp(txt("返回")), grp(txt("\ue628")),
                   grp(txt("\ue606")), grp(txt("播放")), grp(txt("主要的")), grp(txt("校长")))
        for i, node in enumerate(tree.children):
            node.idx = i
        self.assertEqual(s.classify_screen(tree).data["play_idx"], 3)

    def test_listening_narrows_asr_candidates_to_matching_options(self):
        glossary = s.GlossaryStore()
        glossary.add_study_card("cultivation", ["n. 种植；耕种"])
        glossary.add_study_card("profession", ["n. 职业；行业"])
        glossary.add_study_card("fraught", ["a. 充满的"])
        glossary.add_study_card("mill", ["n. 磨坊"])
        glossary.add_study_card("staple", ["n. 主食；重要内容"])
        options = [
            {"text": "n. 主食；重要内容"},
            {"text": "n. 行业；职业"},
            {"text": "n. 估计；估价"},
            {"text": "n. 款项；金额"},
        ]
        state = s.ScreenState(s.SCREEN_LISTENING_CHOICE, {"play_idx": 11, "options": options})
        self.audio.record_loopback_wav.return_value = (True, 0.12)
        self.audio.recognize_word_from_wav.return_value = ("staple", 0.85, "whisper")
        idx = bot._handle_listening(
            1,
            state,
            ["cultivation", "profession", "fraught", "mill", "staple"],
            glossary,
            "auto",
            {"loopback": True, "sapi_en": True, "whisper": True},
            set(),
            True,
            retry=False,
        )
        self.assertEqual(idx, 0)
        self.assertEqual(self.audio.recognize_word_from_wav.call_args.args[1], ["profession", "staple"])

    def test_listening_manual_prompt_supports_a_re_recognize(self):
        glossary = s.GlossaryStore()
        glossary.add_study_card("profession", ["n. 职业；行业"])
        glossary.add_study_card("staple", ["n. 主食；重要内容"])
        options = [
            {"text": "n. 主食；重要内容"},
            {"text": "n. 行业；职业"},
            {"text": "n. 估计；估价"},
            {"text": "n. 款项；金额"},
        ]
        state = s.ScreenState(s.SCREEN_LISTENING_CHOICE, {"play_idx": 11, "options": options})
        self.page.return_value = state
        self.audio.record_loopback_wav.return_value = (True, 0.12)
        self.audio.recognize_word_from_wav.side_effect = [
            (None, 0.0, "none"),
            ("staple", 0.85, "whisper"),
        ]
        with patch("builtins.input", return_value="a"):
            idx = bot._handle_listening(
                1,
                state,
                ["profession", "staple"],
                glossary,
                "auto",
                {"loopback": True, "sapi_en": True, "whisper": True},
                set(),
                True,
                retry=False,
            )
        self.assertEqual(idx, 0)
        self.assertEqual(self.audio.recognize_word_from_wav.call_count, 2)

    def test_listening_closed_set_skips_audio_recording(self):
        glossary = s.GlossaryStore()
        glossary.add_study_card("cultivation", ["n. 种植；耕种"])
        glossary.add_study_card("profession", ["n. 职业；行业"])
        glossary.add_study_card("staple", ["n. 主食；重要内容"])
        options = [
            {"text": "n. 主食；重要内容"},
            {"text": "n. 估计；估价"},
            {"text": "n. 款项；金额"},
            {"text": "n. 妥协；折衷"},
        ]
        state = s.ScreenState(s.SCREEN_LISTENING_CHOICE, {"play_idx": 11, "options": options})
        idx = bot._handle_listening(
            1,
            state,
            ["cultivation", "profession", "staple"],
            glossary,
            "auto",
            {"loopback": True, "sapi_en": True, "whisper": True},
            set(),
            True,
        )
        self.assertEqual(idx, 0)
        self.audio.record_loopback_wav.assert_not_called()

    def test_whisper_decodes_wav_to_numpy_bypassing_pyav(self):
        import wave
        from types import SimpleNamespace
        import numpy as np
        import audio_asr

        wav_path = str(self.root / "sample.wav")
        pcm = (np.zeros(1600, dtype=np.int16)).tobytes()
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm)

        arr = audio_asr._load_wav_16k_float32(wav_path)
        self.assertIsInstance(arr, np.ndarray)
        self.assertEqual(arr.dtype, np.float32)
        self.assertEqual(arr.shape, (1600,))

        captured_inputs = []

        class FakeWhisperModel:
            def transcribe(self, audio, **kwargs):
                captured_inputs.append(audio)
                return ([SimpleNamespace(text=" staple.")], None)

        with (
            patch.dict(sys.modules, {"faster_whisper": None}),
            patch.object(audio_asr.importlib.util, "find_spec", return_value=True),
            patch.object(audio_asr, "_WHISPER_MODEL", FakeWhisperModel()),
        ):
            word, conf = audio_asr._recognize_whisper(wav_path, ["profession", "staple"])
        self.assertEqual((word, conf), ("staple", 0.95))
        self.assertIsInstance(captured_inputs[0], np.ndarray)

    def test_whisper_sets_hf_mirror_before_load_and_circuit_breaks_on_failure(self):
        from types import ModuleType
        import audio_asr

        endpoints_seen = []

        class FailingWhisperModel:
            def __init__(self, *args, **kwargs):
                endpoints_seen.append((kwargs.get("local_files_only", False), os.environ.get("HF_ENDPOINT")))
                raise ConnectionError("blocked")

        fake_fw = ModuleType("faster_whisper")
        fake_fw.WhisperModel = FailingWhisperModel
        fake_wav = str(self.root / "sample.wav")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.dict(sys.modules, {"faster_whisper": fake_fw}),
            patch.object(audio_asr.importlib.util, "find_spec", return_value=True),
            patch.object(audio_asr, "_WHISPER_MODEL", None),
            patch.object(audio_asr, "_WHISPER_LOAD_FAILED", False),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(audio_asr._recognize_whisper(fake_wav, ["staple"]), (None, 0.0))
            first_calls = len(endpoints_seen)
            self.assertEqual(endpoints_seen[0], (True, "https://hf-mirror.com"))
            self.assertIn((False, "https://hf-mirror.com"), endpoints_seen)
            self.assertTrue(audio_asr._WHISPER_LOAD_FAILED)
            # Circuit breaker skips network attempts on subsequent listening questions
            self.assertEqual(audio_asr._recognize_whisper(fake_wav, ["staple"]), (None, 0.0))
            self.assertEqual(len(endpoints_seen), first_calls)

    def test_loopback_device_and_format_fallbacks_and_silence_result(self):
        from types import SimpleNamespace
        import audio_asr

        dev_info = {"index": 7, "name": "Backup Speaker", "hostApi": 1, "isLoopbackDevice": True, "maxInputChannels": 2, "defaultSampleRate": 48000.0}
        open_calls = []

        class FakeStream:
            def start_stream(self):
                pass
            def stop_stream(self):
                pass
            def close(self):
                pass

        class FakePyAudio:
            def get_default_wasapi_loopback(self):
                raise RuntimeError("no default loopback")
            def get_host_api_info_by_type(self, _t):
                return {"index": 1}
            def get_device_count(self):
                return 8
            def get_device_info_by_index(self, i):
                return dev_info if i == 7 else {"hostApi": 0, "isLoopbackDevice": False, "maxInputChannels": 0}
            def open(self, **kwargs):
                open_calls.append((kwargs["format"], kwargs["frames_per_buffer"]))
                if len(open_calls) < 3:
                    raise OSError("format rejected")
                return FakeStream()
            def terminate(self):
                pass

        fake_pa_mod = SimpleNamespace(PyAudio=FakePyAudio, paWASAPI=13, paInt16=8, paFloat32=1, paContinue=0)
        with (
            patch.object(audio_asr, "pyaudio", fake_pa_mod),
            patch.object(audio_asr, "_check_sapi_en", return_value=(True, "en-US")),
        ):
            ok, rms = audio_asr.record_loopback_wav(str(self.root / "silent.wav"), duration_sec=0.05)
            self.assertTrue(ok)
            self.assertEqual(rms, 0.0)
            self.assertIn("未收到音频数据", audio_asr.get_last_loopback_error())
            self.assertEqual(len(open_calls), 3)

            open_calls.clear()
            caps = audio_asr.check_audio_capabilities()
            self.assertTrue(caps["loopback"])

        class AlwaysFailPyAudio(FakePyAudio):
            def open(self, **kwargs):
                raise OSError("blocked by audio policy")

        fake_pa_fail = SimpleNamespace(PyAudio=AlwaysFailPyAudio, paWASAPI=13, paInt16=8, paFloat32=1, paContinue=0)
        with (
            patch.object(audio_asr, "pyaudio", fake_pa_fail),
            patch.object(audio_asr, "_check_sapi_en", return_value=(True, "en-US")),
        ):
            caps_fail = audio_asr.check_audio_capabilities()
            self.assertFalse(caps_fail["loopback"])
            self.assertIn("打开失败", caps_fail["details"])

    def test_card_to_pack_to_new_cache(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Reading2","words":["test"]}')
        card = s.ScreenState(s.SCREEN_STUDY_CARD, {"word":"test","meaning_lines":["n. 测验","英","查看详细释义 >>"]})
        self.page.side_effect = [card, KeyboardInterrupt()]
        self.run_replay()
        file = bot.wordpacks.unit_file(self.root, "B4 Unit5 Reading2")
        pack = bot.wordpacks.read_pack(file)
        self.assertEqual(pack["test"]["meanings"], [{"pos":"n","zh":"测验"}])
        self.assertIsNone(bot.wordpacks.unit_file(self.root, "../private"))
        self.assertNotIn("active_batch", file.read_text(encoding="utf8"))
        (folder / "vocab_cache.json").unlink()
        self.page.side_effect = [self.question]
        with patch.object(bot, "_handle_listening", side_effect=KeyboardInterrupt) as listen:
            bot.run_bot(resize=False)
        self.assertEqual(listen.call_args.kwargs["glossary"].get("test")["meanings"],pack["test"]["meanings"])

    def test_abbreviated_phrase_tile_matches_saved_phrase(self):
        glossary = s.GlossaryStore()
        glossary.add_detail("tendency", [], [{"en":"have a tendency to do sth.", "zh":"有做某事的倾向"}])
        tiles = [{"text":word} for word in "tendency sth. to have a do".split()]
        order, conf, _ = s.solve_phrase_order("有做某事的倾向", tiles, ["tendency"], [], glossary)
        self.assertEqual(order, [3, 4, 0, 2, 5, 1])
        self.assertGreaterEqual(conf, .75)

    def test_course_inflections_prefer_the_batch(self):
        self.assertEqual(s.batch_lemma("forged", ["forge"]), "forge")
        self.assertEqual(s.batch_lemma("depressed", ["depressed", "depress"]), "depressed")

    def test_new_unit_entry_and_word_list_back_target(self):
        tree = doc(txt("0"),txt("%"),txt("单元进度"),btn("开始选词"))
        tree.children[-1].idx = 211
        self.assertEqual(s.classify_screen(tree).data["start"], 211)
        bar = grp(grp(txt("\ue693")),grp(txt("返回")))
        bar.idx = 3
        bar.children[1].idx = 6
        tree = doc(bar,txt("选择单词"),grp(txt("word"),txt("10")),btn("开始练习"))
        self.assertEqual(s.classify_screen(tree).data["back"], 3)

    def test_collocation_only_unselected_cards(self):
        word = doc(grp(txt("Choose the words commonly used together with "),txt("blunt")),
                   txt("还需选中："), txt("1"),
                   grp(grp(txt("pencil")),grp(txt("\ue69b"))),
                   grp(grp(txt("knife")),grp()),
                   grp(txt("a "),txt("blunt"),txt(" pencil")))
        state = s.classify_screen(word)
        self.assertEqual(state.screen_type, s.SCREEN_COLLOCATION)
        self.assertEqual(state.data["needed"], 1)
        self.assertEqual(list(state.data["items"]), ["knife"])

    def test_stop_after_switch_when_site_returns_directly_to_list(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Reading2","words":["abound"]}')
        tasks = s.ScreenState(s.SCREEN_TASKS, {"tasks":[("B4 Unit5 Reading2",100,80), ("B4 Unit5 Reading1",0,99)], "end":True})
        progress = s.ScreenState(s.SCREEN_PROGRESS, {"title":"B4 Unit5 Reading1", "percent":0, "start":110})
        self.page.side_effect = [tasks, progress, progress]
        self.assertEqual(bot.run_bot(resize=False,stop_at_next=True), 0)
        self.ui.invoke_node.assert_called_once_with(99)

    def test_attendance_popup_never_sent_to_listening(self):
        popup = s.ScreenState(s.SCREEN_LISTENING_CHOICE, {"options":[{"text":"积分"}]*11})
        self.page.side_effect = [popup, self.question]
        with patch.object(bot, "_handle_listening", side_effect=KeyboardInterrupt) as listen:
            self.run_replay()
        self.assertIs(listen.call_args.kwargs["state"], self.question)

    def test_missing_continue_stops_and_records_no_text(self):
        self.question.data.update(answered=True, revealed_word="private_sample")
        self.page.return_value = self.question
        self.assertEqual(self.run_replay(), 1)
        self.ui.click_node_or_rect.assert_not_called()
        report = (self.root / "data" / "last_failure.txt").read_text(encoding="utf8")
        self.assertIn("MISSING_CONTINUE", report)
        self.assertNotIn("private_sample", report)
        self.assertNotIn("助手", self.output.getvalue())

    def test_slow_continue_without_loading_text_does_not_abort(self):
        waiting = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "word_hint": "range",
            "options": [{"text": "A", "idx": 1}, {"text": "B", "idx": 2}],
            "answered": True,
        })
        ready = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "word_hint": "range",
            "options": [{"text": "A", "idx": 1}, {"text": "B", "idx": 2}],
            "answered": True,
            "continue_idx": 58,
            "continue_rect": (580, 1366, 956, 1456),
        })
        self.page.side_effect = [waiting] * 24 + [ready, self.question, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once_with(
            58, (580, 1366, 956, 1456), prefer_background=True, expected_hwnd=1
        )

    def test_crash_records_location_without_error_message(self):
        self.page.side_effect = ValueError("private_sample")
        with self.assertRaises(ValueError):
            self.run_replay()
        report = (self.root / "data" / "last_failure.txt").read_text(encoding="utf8")
        self.assertIn("ValueError", report)
        self.assertIn("vocabgo_bot.py:", report)
        self.assertNotIn("private_sample", report)

    def test_detail_never_rewrites_forever(self):
        self.page.return_value = s.classify_screen(doc(
            txt("formation"), txt("词义"), txt("形成"), txt("用法"), txt("formation"), txt("形成")))
        self.assertEqual(self.run_replay(), 1)
        self.assertEqual(self.output.getvalue().count("已采集 formation"), 1)
        self.assertIn("NO_ADVANCE", (self.root / "data" / "last_failure.txt").read_text())

    def test_detail_continue_after_delay(self):
        parts = [txt("penetrate"), txt("词义"), txt("穿透"), txt("例句")]
        waiting = s.classify_screen(doc(*parts))
        ready = s.classify_screen(doc(*parts, btn("继续")))
        self.page.side_effect = [waiting, waiting, ready, self.question, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once()
        self.assertEqual(self.output.getvalue().count("已采集 penetrate"), 1)

    def test_completed_to_task_list_to_unfinished_progress(self):
        def progress(name, percent):
            tree = doc(grp(txt("返回")), txt(str(percent)), txt("%"), txt("单元进度"),
                       btn("重新选词"), btn("继续练习"))
            tree.name = name
            tree.children[0].idx = 6
            tree.children[-1].idx = 312
            return s.classify_screen(tree)

        def task(name, rate, idx):
            row = grp(txt("学习任务"), txt("得分："), txt("97.9"), grp(txt(name)), txt(rate), txt("进度"))
            row.idx = idx
            return row

        tree = doc(task("B4 Unit6 Reading2", "100%", 23), task("B4 Unit5 Text", "0%", 99),
                   task("B4 Unit5 Reading2", "4%", 80), txt("没有更多数据了"))
        tree.name = "班级任务"
        tasks = s.classify_screen(tree)
        done = progress("B4 Unit6 Reading2", 100)
        current = progress("B4 Unit5 Reading2", 4)
        words = s.ScreenState(s.SCREEN_WORD_SELECT, {"words": [{"word":"test","score":10}], "back":42})
        self.page.side_effect = [words, words, done, done, tasks, tasks, current, current, self.question, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.assertEqual([c.args[0] for c in self.ui.invoke_node.call_args_list], [42, 6, 80, 312])
        self.ui.click_rect.assert_not_called()

    def test_all_complete_no_click(self):
        self.page.return_value = s.ScreenState(s.SCREEN_TASKS, {"tasks":[("B4 Unit6 Text",100,23)], "end": True})
        self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_not_called()

    def test_submit_with_same_fill_screen_and_feedback(self):
        q = s.ScreenState(s.SCREEN_FILL_BLANK, {"mask":"a---", "answered": True})
        self.page.return_value = q
        bot._click_and_wait_advance(1, 5, None, q.screen_type, bot._question_signature(q), expect_feedback=True)
        self.ui.click_node_or_rect.assert_called_once()

    def test_fill_reads_back_value_before_submit(self):
        question = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "exe - - - - - -", "input_idx": 21, "submit_idx": 23,
        })
        with patch.object(s, "solve_fill_blank", return_value=("executive", .99, "known")):
            self.page.side_effect = [question, s.ScreenState(question.screen_type, {
                **question.data, "input_value": "executive-other",
            })]
            self.assertEqual(self.run_replay(), 1)
            self.ui.set_edit_value.assert_called_once_with(21, "executive")
            self.ui.click_node_or_rect.assert_not_called()
            self.ui.type_text_sendinput.assert_not_called()

    def test_batch_report_counts_only_observed_scores_before_next_selection(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["style","priority","creep"]}')
        feedback = s.ScreenState(s.SCREEN_FILL_BLANK, {"answered": True, "continue_idx": 8})
        scores = s.ScreenState(s.SCREEN_WORD_SELECT, {
            "words": [{"word":"style","score":10}, {"word":"priority","score":8.7}],
        })
        self.page.side_effect = [feedback, scores, scores]
        with patch.object(bot, "_handle_word_select", side_effect=KeyboardInterrupt):
            self.run_replay()
        result = json.loads((folder / "last_batch_result.json").read_text(encoding="utf8"))
        self.assertEqual(result["scores"], {"style":10, "priority":8.7, "creep":None})
        self.assertEqual((result["words_at_10"], result["unverified"]), (1, 1))

    def test_reuses_only_the_same_website_confirmed_sentence(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["engagement"]}')
        option_a = {"text":"n. 投入","idx":3}
        option_b = {"text":"n. 订婚","idx":4}
        data = {"target_word":"engagement","words_before":["They","announced","their"],
                "words_after":["last","week."],"options":[option_a, option_b]}
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, data)
        feedback = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            **data, "answered":True, "continue_idx":12,
            "options":[{"text":"他们上周宣布订婚。"}, option_a, {**option_b,"checked":True}],
        })
        self.page.side_effect = [question, feedback, feedback, KeyboardInterrupt()]
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(bot, "_manual_pick_option", return_value=1),
        ):
            self.run_replay()
        answers = json.loads((folder / "confirmed_choices.json").read_text(encoding="utf8"))
        self.assertEqual(list(answers.values()), [option_b["text"]])
        self.ui.click_node_or_rect.reset_mock()
        reordered = s.ScreenState(question.screen_type, {**data,"options":[option_b, option_a]})
        self.page.side_effect = [reordered, KeyboardInterrupt()]
        with patch.object(s, "solve_meaning_choice", side_effect=AssertionError("should reuse")):
            self.run_replay()
        self.ui.click_node_or_rect.assert_called_once_with(4, None, prefer_background=True, expected_hwnd=1)
        different = s.ScreenState(question.screen_type, {**data,"words_before":["We","boosted","their"]})
        self.page.side_effect = [different]
        with patch.object(s, "solve_meaning_choice", side_effect=KeyboardInterrupt) as predict:
            self.run_replay()
        predict.assert_called_once()

    def test_menu_default_runs_and_exits(self):
        args = bot.build_arg_parser().parse_args([])
        with patch.object(bot, "run_bot", return_value=0) as run_mock:
            with patch("builtins.input", side_effect=["", "5"]):
                self.assertEqual(bot._interactive_menu(args), 0)
        run_mock.assert_called_once()
        self.assertEqual(run_mock.call_args.kwargs["batch_size"], 10)

    def test_menu_switches_from_start_to_restart_label_after_run(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with (
            patch.object(bot, "run_bot", return_value=0),
            patch("builtins.input", side_effect=["1", "5"]),
            redirect_stdout(out),
        ):
            self.assertEqual(bot._interactive_menu(args), 0)
        text = out.getvalue()
        self.assertIn("1. 开始运行", text)
        self.assertIn("1. 重新启动", text)

    def test_pause_inside_wait_after_action_triggers_restart_cleanly(self):
        mc = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 3}, {"text": "v. 示意", "idx": 4}],
        })
        self.page.return_value = mc
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(s, "solve_meaning_choice", return_value=(0, 0.99, "glossary")),
            patch.object(bot, "_poll_pause_trigger", side_effect=[False, True]),
            patch.object(bot, "_wait_until_resumed", return_value="restart"),
        ):
            self.assertEqual(self.run_replay(), bot.EXIT_RESTART)

    def test_manual_pick_accepts_single_key_k_for_ai_attach(self):
        with patch("builtins.input", return_value="k"):
            res = bot._manual_pick_option(
                "signal",
                [{"text": "n. 信号"}, {"text": "v. 示意"}],
                ["signal"],
                allow_ai=True,
                ai_notice="未接 AI",
            )
        self.assertEqual(res, "ai")

    def test_menu_env_check_reports_status(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "共享词库").mkdir()
            (root / "共享词库" / "B4 Unit1 Text.json").write_text("{}", encoding="utf-8")
            with (
                patch.object(bot, "__file__", str(root / "vocabgo_bot.py")),
                patch.object(bot.audio_asr, "check_audio_capabilities", return_value={"loopback": True, "sapi_en": True, "whisper": True}),
                patch.object(bot.win_uia, "find_vocabgo_window", return_value=(123, 456, False)),
                patch.object(bot.llm_fallback, "load_config", return_value=llm_fallback.LLMConfig(api_key="sk-secret-env-test", base_url="https://example.invalid/v1", model="demo-model", timeout_sec=10.0)),
                patch("builtins.input", side_effect=["3", "5"]),
                redirect_stdout(out),
            ):
                self.assertEqual(bot._interactive_menu(args), 0)
        text = out.getvalue()
        self.assertIn("运行环境检测", text)
        self.assertIn("微信词达人窗口: 已就绪", text)
        self.assertIn("已发现 1 个单元词库文件", text)
        self.assertIn("全部环境与微信窗口均已就绪", text)
        self.assertNotIn("sk-secret-env-test", text)

    def test_menu_env_check_offers_one_click_repair_when_whisper_missing(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                patch.object(bot, "__file__", str(root / "vocabgo_bot.py")),
                patch.object(
                    bot.audio_asr,
                    "check_audio_capabilities",
                    side_effect=[
                        {"loopback": True, "sapi_en": True, "whisper": False},
                        {"loopback": True, "sapi_en": True, "whisper": True},
                    ],
                ),
                patch.object(bot.win_uia, "find_vocabgo_window", return_value=None),
                patch.object(bot, "_install_packages_auto", return_value=True) as install_mock,
                patch.object(bot.audio_asr, "prepare_whisper_model", return_value=True) as prep_mock,
                patch("builtins.input", side_effect=["3", "y", "5"]),
                redirect_stdout(out),
            ):
                self.assertEqual(bot._interactive_menu(args), 0)
        install_mock.assert_called_once_with(["faster-whisper>=1.1.0"])
        prep_mock.assert_called_once_with(verbose=True)
        self.assertIn("本地离线 Whisper : 已就绪（已装包 + 离线模型已下载）", out.getvalue())

    def test_menu_env_check_downloads_missing_whisper_model_on_repair(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                patch.object(bot, "__file__", str(root / "vocabgo_bot.py")),
                patch.object(
                    bot.audio_asr,
                    "check_audio_capabilities",
                    side_effect=[
                        {"loopback": True, "sapi_en": True, "whisper": True, "whisper_model": False},
                        {"loopback": True, "sapi_en": True, "whisper": True, "whisper_model": True},
                    ],
                ),
                patch.object(bot.win_uia, "find_vocabgo_window", return_value=None),
                patch.object(bot, "_install_packages_auto") as install_mock,
                patch.object(bot.audio_asr, "prepare_whisper_model", return_value=True) as prep_mock,
                patch("builtins.input", side_effect=["3", "y", "5"]),
                redirect_stdout(out),
            ):
                self.assertEqual(bot._interactive_menu(args), 0)
        install_mock.assert_not_called()
        prep_mock.assert_called_once_with(verbose=True)
        self.assertIn("已装包，但离线语音模型未下载", out.getvalue())
        self.assertIn("本地离线 Whisper : 已就绪（已装包 + 离线模型已下载）", out.getvalue())

    def test_menu_restart_shortcut_and_auto_start(self):
        args = bot.build_arg_parser().parse_args(["--auto-start"])
        with (
            patch.object(bot, "run_bot", side_effect=[bot.EXIT_RESTART, 1, 0]) as run_mock,
            patch("builtins.input", side_effect=["r", "5"]),
        ):
            self.assertEqual(bot._interactive_menu(args), 0)
        self.assertEqual(run_mock.call_count, 3)

    def test_manual_fallback_shows_attach_ai_hint_and_activates_live(self):
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 3}, {"text": "v. 示意", "idx": 4}],
        })
        answered = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            **question.data,
            "answered": True,
            "options": [{"text": "n. 信号", "idx": 3, "checked": True}, {"text": "v. 示意", "idx": 4}],
            "continue_idx": 9,
        })
        self.page.side_effect = [question, question, answered, KeyboardInterrupt()]
        ok_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choice": 1}'}}]})
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(bot.llm_fallback, "load_config", side_effect=[None, None, llm_fallback.LLMConfig(api_key="sk-inline-live-123"), llm_fallback.LLMConfig(api_key="sk-inline-live-123")]),
            patch.object(s, "lookup_word_online", return_value=[]),
            patch("builtins.input", side_effect=["ai", "1", "sk-inline-live-123"]),
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=ok_resp) as urlopen_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        text = self.output.getvalue()
        self.assertIn("当前未接入 AI", text)
        self.assertIn("输入 ai", text)
        self.assertIn("已即时生效", text)
        self.assertNotIn("sk-inline-live-123", text)
        self.assertEqual(urlopen_mock.call_count, 1)
        self.ui.click_node_or_rect.assert_called_once_with(3, None, prefer_background=True, expected_hwnd=1)

    def test_home_tasks_tile_targets_outer_card(self):
        tile = grp(grp(txt("\ue66c")), grp(txt("班级任务")))
        tile.idx = 43
        tile.children[1].idx = 46
        tree = doc(btn("继续任务"), tile)
        tree.value = "https://app.vocabgo.com/student/#/student/home"
        state = s.classify_screen(tree)
        self.assertEqual(state.screen_type, s.SCREEN_HOME)
        self.assertEqual(state.data["tasks_idx"], 43)

    def test_group_card_without_invoke_pattern_uses_click_rect(self):
        import win_uia
        class LegacyOnlyCtrl:
            def GetLegacyIAccessiblePattern(self):
                return type("L", (), {"DoDefaultAction": lambda self: None})()
        with patch.dict(win_uia._LAST_CONTROLS, {52: LegacyOnlyCtrl()}, clear=True):
            with patch.object(win_uia, "click_rect") as click_mock:
                mode = win_uia.click_node_or_rect(52, (157, 877, 945, 973), prefer_background=True)
        self.assertEqual(mode, "cursor")
        click_mock.assert_called_once_with((157, 877, 945, 973), restore_cursor=True, expected_hwnd=None)

    def test_mouse_fallback_never_touches_another_foreground_window(self):
        import win_uia
        with (
            patch.object(win_uia.user32, "GetForegroundWindow", return_value=99),
            patch.object(win_uia.user32, "SetCursorPos") as move,
            patch.object(win_uia, "_send_mouse_flag") as click,
        ):
            with self.assertRaises(win_uia.InputTargetChanged):
                win_uia.click_rect((100, 100, 200, 200), expected_hwnd=3)
        move.assert_not_called()
        click.assert_not_called()

    def test_group_card_with_getpattern_invoke_uses_background_invoke(self):
        import win_uia
        invoked = []
        class GroupWithInvokePattern:
            def GetPattern(self, pid):
                if win_uia.auto is not None and pid == win_uia.auto.PatternId.InvokePattern:
                    return type("I", (), {"Invoke": lambda self: invoked.append(True)})()
                return None
        with patch.dict(win_uia._LAST_CONTROLS, {52: GroupWithInvokePattern()}, clear=True):
            with patch.object(win_uia, "click_rect") as click_mock:
                mode = win_uia.click_node_or_rect(52, (157, 877, 945, 973), prefer_background=True)
        self.assertEqual(mode, "invoke")
        self.assertEqual(invoked, [True])
        click_mock.assert_not_called()

    def test_collocation_answered_saves_to_cache_and_pack(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Reading1","words":["adolescent"]}')
        col_doc = doc(
            grp(txt("Choose the words commonly used together with"), txt("adolescent")),
            grp(grp(txt("health")), grp(txt("\ue69b"))),
            grp(grp(txt("development")), grp(txt("\ue69b"))),
            btn("继续"),
        )
        col_doc.children[-1].idx = 77
        state = s.classify_screen(col_doc)
        self.assertTrue(state.data["answered"])
        self.assertEqual(state.data["selected"], ["health", "development"])
        self.page.side_effect = [state, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_called_once_with(77)
        cache = s.GlossaryStore(str(folder / "vocab_cache.json"))
        self.assertEqual(sorted(cache.get("adolescent")["collocations"]), ["development", "health"])
        pack = bot.wordpacks.read_pack(bot.wordpacks.unit_file(self.root, "B4 Unit5 Reading1"))
        self.assertEqual(pack["adolescent"]["collocations"], ["development", "health"])

    def test_collocation_missing_prompts_manual_and_continues(self):
        col_doc = doc(
            grp(txt("Choose the words commonly used together with"), txt("adolescent")),
            txt("还需选中："), txt("1"),
            grp(grp(txt("quality")), grp()),
            grp(grp(txt("health")), grp()),
        )
        col_doc.children[3].idx = 24
        col_doc.children[4].idx = 28
        state = s.classify_screen(col_doc)
        self.page.side_effect = [state, state, KeyboardInterrupt()]
        with patch("builtins.input", return_value="2"):
            self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_called_once_with(28)

    def test_study_detail_ignores_stale_previous_word_drawer(self):
        stale_doc = doc(
            txt("clarify"), txt("词义"), txt("vt. 阐明"), txt("查看详细释义 >>"),
            txt("casual"), txt("美"), txt("[ˈkæʒuəl]"), txt("词义"), txt("a. 非正式的"),
            txt("用法"), txt("casual clothes"), txt("便装"), btn("返回"),
        )
        stale_state = s.classify_screen(stale_doc)
        self.assertEqual(stale_state.screen_type, s.SCREEN_STUDY_DETAIL)
        self.assertTrue(stale_state.data["stale"])
        self.assertEqual(stale_state.data["meaning_lines"], [])
        self.assertEqual(stale_state.data["phrases"], [])

        fresh_doc = doc(
            txt("clarify"), txt("词义"), txt("vt. 阐明"), txt("查看详细释义 >>"),
            txt("clarify"), txt("美"), txt("[ˈklærəfaɪ]"), txt("词义"), txt("vt. 阐明"),
            txt("用法"), txt("clarify the issue"), txt("澄清问题"), btn("返回"),
        )
        fresh_state = s.classify_screen(fresh_doc)
        self.assertFalse(fresh_state.data["stale"])
        self.assertEqual(fresh_state.data["word"], "clarify")
        self.assertEqual(fresh_state.data["meaning_lines"], ["vt. 阐明"])
        self.assertEqual(fresh_state.data["phrases"], [{"en": "clarify the issue", "zh": "澄清问题"}])

    def test_collocation_zero_needed_waits_for_continue(self):
        waiting = s.ScreenState(s.SCREEN_COLLOCATION, {
            "word": "interaction", "answered": False, "needed": 0, "items": {"heir": 32}, "selected": [],
        })
        done = s.ScreenState(s.SCREEN_COLLOCATION, {
            "word": "interaction", "answered": True, "continue_idx": 61, "selected": [],
        })
        self.page.side_effect = [waiting, done, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_called_once_with(61)

    def test_wrong_answer_detail_drawer_parses_real_word_and_resets_last_detail(self):
        tree = doc(
            txt("The"),
            txt("transmitters"),
            txt("signal"),
            txt("station."),
            txt("n. 暗号；信号"),
            txt("signal"),
            txt("美"),
            txt("[ˈsɪɡnəl]"),
            txt("词义"),
            txt("n. 信号；暗号"),
            txt("用法"),
            txt("a danger signal"),
            txt("危险信号"),
            btn("返回"),
            btn("下一题"),
        )
        state = s.classify_screen(tree)
        self.assertEqual(state.screen_type, s.SCREEN_STUDY_DETAIL)
        self.assertEqual(state.data["word"], "signal")
        self.assertEqual(state.data["meaning_lines"], ["n. 信号；暗号"])
        self.assertEqual(state.data["phrases"], [{"en": "a danger signal", "zh": "危险信号"}])

        first_detail = s.ScreenState(s.SCREEN_STUDY_DETAIL, {
            "word": "signal", "meaning_lines": ["n. 信号；暗号"], "phrases": [], "back_idx": 4,
        })
        between = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "prompt": "The signal was clear.",
            "options": [{"text": "n. 信号；暗号", "idx": 8}],
            "answered": True,
            "continue_idx": 9,
        })
        second_detail = s.ScreenState(s.SCREEN_STUDY_DETAIL, {
            "word": "signal", "meaning_lines": ["n. 信号；暗号"], "phrases": [], "back_idx": 4,
        })

        calls = iter([first_detail, between, between, second_detail, second_detail])
        advanced = False

        def next_page(*_args):
            nonlocal advanced
            st = next(calls, None)
            if st is None:
                raise KeyboardInterrupt()
            if st is second_detail and not advanced:
                advanced = True
                self.advance(9)
            return st

        self.page.side_effect = next_page
        self.assertEqual(self.run_replay(), 0)
        self.assertEqual(self.ui.click_node_or_rect.call_count, 3)

    def test_consecutive_wrong_answers_stop_bot_and_never_pollute_cache(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["signal","mood"]}')
        cache = s.GlossaryStore(str(folder / "vocab_cache.json"))
        cache.add_study_card("signal", ["n. 信号"])
        cache.save()
        original = (folder / "vocab_cache.json").read_bytes()
        wrong1 = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "options": [
                {"text": "n. 联系；连接", "checked": False, "wrong": True},
                {"text": "n. 暗号；信号", "checked": True, "wrong": False},
            ],
            "answered": True,
            "continue_idx": 10,
        })
        wrong2 = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "mood",
            "options": [
                {"text": "n. 进化", "checked": False, "wrong": True},
                {"text": "n. 情绪", "checked": True, "wrong": False},
            ],
            "answered": True,
            "continue_idx": 11,
        })
        self.page.side_effect = [wrong1, wrong2, wrong2]
        self.assertEqual(self.run_replay(), 1)
        self.assertIn("CONSECUTIVE_WRONG", (folder / "last_failure.txt").read_text(encoding="utf8"))
        self.assertEqual((folder / "vocab_cache.json").read_bytes(), original)

    def test_online_lookup_is_ephemeral_and_never_saved_to_cache(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["unseen"]}')
        q = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "unseen",
            "words_before": ["They"],
            "words_after": ["it."],
            "options": [
                {"text": "vt. 临时词义", "idx": 1, "rect": (0, 0, 1, 1)},
                {"text": "n. 其他", "idx": 2, "rect": (0, 0, 1, 1)},
            ],
            "answered": False,
        })
        self.page.side_effect = [q, KeyboardInterrupt()]
        with patch.object(s, "lookup_word_online", return_value=["vt. 临时词义"]):
            self.assertEqual(self.run_replay(), 0)
        cache = s.GlossaryStore(str(folder / "vocab_cache.json"))
        self.assertIsNone(cache.get("unseen"))

    def test_phrase_order_wrong_never_saves_under_article_when_batch_active(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["signal"]}')
        fb = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            "zh_prompt": "心情不好",
            "tiles": [{"text": "in"}, {"text": "a"}, {"text": "bad"}, {"text": "mood"}],
            "answered": True,
            "correct_phrase": "in a bad mood",
            "continue_idx": 5,
        })
        self.page.side_effect = [fb, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        cache = s.GlossaryStore(str(folder / "vocab_cache.json"))
        self.assertIsNone(cache.get("in"))

    def test_wordpacks_preserves_slash_phrase(self):
        cleaned = bot.wordpacks.clean_entry("tone", {
            "phrases": [{"en": "in a/an ... tone", "zh": "以……的语气"}],
        })
        self.assertIsNotNone(cleaned)
        self.assertEqual(cleaned["phrases"], [{"en": "in a/an ... tone", "zh": "以……的语气"}])


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class LLMFallbackTests(unittest.TestCase):
    def _cfg(self, key: str = "sk-test-secret-xyz") -> llm_fallback.LLMConfig:
        return llm_fallback.LLMConfig(api_key=key)

    def test_llm_config_loading_and_key_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "data" / "llm_local.json").write_text(
                json.dumps({"api_key": "", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(llm_fallback.load_config(root))

            (root / "data" / "llm_local.json").write_text(
                json.dumps({"api_key": "YOUR_API_KEY"}), encoding="utf-8"
            )
            with patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(llm_fallback.load_config(root))

            (root / "data" / "llm_local.json").write_text(
                json.dumps({"api_key": "sk-file-secret", "timeout_sec": 15}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = llm_fallback.load_config(root)
                self.assertIsNotNone(cfg)
                self.assertEqual(cfg.api_key, "sk-file-secret")
                self.assertEqual(cfg.timeout_sec, 15.0)
                self.assertNotIn("sk-file-secret", repr(cfg))
                self.assertNotIn("sk-file-secret", str(cfg))

            with patch.dict(
                os.environ,
                {
                    "VOCABGO_LLM_API_KEY": "sk-env-override",
                    "VOCABGO_LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
                    "VOCABGO_LLM_MODEL": "gemini-2.5-flash",
                },
                clear=True,
            ):
                cfg2 = llm_fallback.load_config(root)
                self.assertIsNotNone(cfg2)
                self.assertEqual(cfg2.api_key, "sk-env-override")
                self.assertEqual(cfg2.host, "generativelanguage.googleapis.com")
                self.assertEqual(cfg2.model, "gemini-2.5-flash")
                self.assertNotIn("sk-env-override", repr(cfg2))

    def test_llm_openai_generic_env_vars_and_save_clear(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "sk-openai-generic",
                    "OPENAI_BASE_URL": "http://127.0.0.1:11434/v1",
                    "OPENAI_MODEL": "qwen2.5:14b",
                },
                clear=True,
            ):
                cfg = llm_fallback.load_config(root)
                self.assertIsNotNone(cfg)
                self.assertEqual(cfg.api_key, "sk-openai-generic")
                self.assertEqual(cfg.host, "127.0.0.1:11434")
                self.assertEqual(cfg.model, "qwen2.5:14b")

            with patch.dict(os.environ, {}, clear=True):
                llm_fallback.save_local_config(root, "https://example.invalid/v1", "custom-model", api_key="sk-kept-123")
                llm_fallback.save_local_config(root, "https://other.invalid/v1", "model-v2", api_key=None)
                meta = llm_fallback.read_local_meta(root)
                self.assertTrue(meta["has_key"])
                self.assertNotIn("api_key", meta)
                cfg_saved = llm_fallback.load_config(root)
                self.assertIsNotNone(cfg_saved)
                self.assertEqual(cfg_saved.api_key, "sk-kept-123")
                self.assertEqual(cfg_saved.base_url, "https://other.invalid/v1")
                self.assertEqual(cfg_saved.model, "model-v2")

                llm_fallback.clear_local_config(root)
                self.assertIsNone(llm_fallback.load_config(root))
                self.assertFalse(llm_fallback.read_local_meta(root)["has_key"])

    def test_menu_configure_llm_interactive_and_clear(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                patch.object(bot, "__file__", str(root / "vocabgo_bot.py")),
                patch.dict(os.environ, {}, clear=True),
                redirect_stdout(out),
            ):
                # 1) Preset DeepSeek (option 2 -> 1 -> paste key with Bearer prefix, no URL/model typed)
                with patch("builtins.input", side_effect=["2", "1", "Bearer sk-menu-secret-999", "5"]):
                    self.assertEqual(bot._interactive_menu(args), 0)
                cfg_preset = llm_fallback.load_config(root)
                self.assertIsNotNone(cfg_preset)
                self.assertEqual(cfg_preset.base_url, "https://api.deepseek.com/v1")
                self.assertEqual(cfg_preset.model, "deepseek-chat")
                self.assertEqual(cfg_preset.api_key, "sk-menu-secret-999")

                # 2) Custom URL/model (option 2 -> 7 -> url -> model -> key) then Clear (option 2 -> 8) -> exit (5)
                with patch("builtins.input", side_effect=["2", "7", "https://custom.api/v1", "custom-chat", "sk-custom-secret-888", "2", "8", "5"]):
                    self.assertEqual(bot._interactive_menu(args), 0)
                self.assertIsNone(llm_fallback.load_config(root))
                self.assertEqual(llm_fallback.read_local_meta(root)["model"], "custom-chat")
            self.assertNotIn("sk-menu-secret-999", out.getvalue())
            self.assertNotIn("sk-custom-secret-888", out.getvalue())

    @unittest.skipIf(export_share is None, "export_share.py excluded in share package")
    def test_export_share_zip_bundles_all_wordpacks_and_excludes_data_keys(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            src_root = td_path / "vocabgo-helper"
            src_root.mkdir()
            for rel in export_share.CORE_FILES:
                target = src_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f"# {rel}\n", encoding="utf-8")
            (src_root / "env" / "export_share.py").write_text("# exporter\n", encoding="utf-8")
            (src_root / "导出分享包.bat").write_text("@echo off\n", encoding="utf-8")
            data_dir = src_root / "env" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "llm_local.json").write_text(
                json.dumps({"api_key": "sk-never-export-this", "base_url": "https://x.test/v1", "model": "m"}),
                encoding="utf-8",
            )
            (data_dir / "vocab_cache.json").write_text('{"secret": {}}', encoding="utf-8")
            packs_dir = src_root / "共享词库"
            packs_dir.mkdir()
            for unit in ("B4 Unit5 Reading1.json", "B4 Unit5 Text.json"):
                (packs_dir / unit).write_text(
                    json.dumps({"creep": {"meanings": [{"pos": "vi", "zh": "悄悄移动"}], "phrases": [], "collocations": []}}),
                    encoding="utf-8",
                )
            (packs_dir / "empty.json").write_text("{}", encoding="utf-8")

            out_zip = td_path / "词达人.zip"
            entries = export_share.build_share_zip(src_root, out_zip)
            self.assertEqual(len(entries), len(export_share.CORE_FILES) + 2)
            self.assertIn("词达人/运行.bat", entries)
            self.assertIn("词达人/使用教程.txt", entries)
            self.assertIn("词达人/env/vocabgo_bot.py", entries)
            self.assertIn("词达人/共享词库/B4 Unit5 Reading1.json", entries)
            self.assertIn("词达人/共享词库/B4 Unit5 Text.json", entries)
            self.assertTrue(all(name.startswith("词达人/") for name in entries))
            self.assertFalse(any("data/" in name or ".venv/" in name or "empty.json" in name or "export_share.py" in name or "导出分享包.bat" in name for name in entries))
            with zipfile.ZipFile(out_zip, "r") as zf:
                for name in zf.namelist():
                    self.assertNotIn("sk-never-export-this", zf.read(name).decode("utf-8", errors="ignore"))

    def test_env_layout_resolves_root_wordpacks_and_env_data(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env_dir = root / "env"
            (env_dir / "data").mkdir(parents=True)
            (root / "共享词库").mkdir()
            (root / "共享词库" / "B4 Unit1 Text.json").write_text("{}", encoding="utf-8")
            (env_dir / "data" / "llm_local.json").write_text(
                json.dumps({"api_key": "sk-env-layout-secret", "base_url": "https://x.test/v1", "model": "demo-m"}),
                encoding="utf-8",
            )
            out = io.StringIO()
            with (
                patch.object(bot, "__file__", str(env_dir / "vocabgo_bot.py")),
                patch.dict(os.environ, {}, clear=True),
                patch.object(bot.audio_asr, "check_audio_capabilities", return_value={"loopback": True, "sapi_en": True, "whisper": True}),
                patch.object(bot.win_uia, "find_vocabgo_window", return_value=None),
                redirect_stdout(out),
            ):
                self.assertEqual(bot._code_dir(), env_dir.resolve())
                self.assertEqual(bot._pack_root(), root.resolve())
                self.assertEqual(bot._check_environment(bot._code_dir()), 0)
            text = out.getvalue()
            self.assertIn("已发现 1 个单元词库文件", text)
            self.assertIn("AI 答题接口: 已启用 (demo-m @ x.test)", text)
            self.assertNotIn("sk-env-layout-secret", text)

    def test_llm_fill_blank_retries_on_mask_length_mismatch(self):
        client = llm_fallback.LLMClient(llm_fallback.LLMConfig(api_key="sk-length-retry"))
        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            word = "arise" if len(captured_bodies) == 1 else "arises"
            return _FakeHTTPResponse({"choices": [{"message": {"content": json.dumps({"word": word})}}]})

        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=fake_urlopen):
            ans = client.choose_fill_blank(
                mask="ar - - - -",
                zh_prompt="出现问题",
                context_words=["a", "problem"],
                batch_words=["arise"],
                sentence="a problem [ar - - - -]",
            )
        self.assertEqual(ans, "arises")
        self.assertEqual(len(captured_bodies), 2)
        self.assertEqual(client.hits, 1)
        retry_prompt = captured_bodies[1]["messages"][1]["content"]
        self.assertIn("6", retry_prompt)
        self.assertIn("arise", retry_prompt)


class RunnerLLMIntegrationTests(RunnerTests):
    def setUp(self):
        super().setUp()
        self.cfg = llm_fallback.LLMConfig(api_key="sk-secret-do-not-leak")
        self.load_cfg_patch = patch.object(bot.llm_fallback, "load_config", return_value=self.cfg)
        self.load_cfg_patch.start()
        self.addCleanup(self.load_cfg_patch.stop)

    def test_llm_meaning_choice_fallback_and_confirmed_cache_reuse(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["engagement"]}')
        option_a = {"text": "n. 投入", "idx": 3}
        option_b = {"text": "n. 订婚", "idx": 4}
        data = {
            "target_word": "engagement",
            "words_before": ["They", "announced", "their"],
            "words_after": ["last", "week."],
            "options": [option_a, option_b],
        }
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, data)
        feedback = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            **data,
            "answered": True,
            "continue_idx": 12,
            "options": [{"text": "他们上周宣布订婚。"}, option_a, {**option_b, "checked": True}],
        })
        self.page.side_effect = [question, feedback, feedback, KeyboardInterrupt()]
        resp = _FakeHTTPResponse({
            "choices": [{"message": {"content": '{"choice": 2}'}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 8},
        })
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=resp) as urlopen_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 1)

    def test_llm_fatal_402_disables_for_rest_of_run_and_beeps_manual(self):
        q1 = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 1}, {"text": "v. 示意", "idx": 2}],
        })
        q2 = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "exe - - - - - -",
            "context_words": ["the", "chief", "should", "decide"],
            "zh_prompt": "主管",
            "input_idx": 21,
            "submit_idx": 23,
        })
        ready2 = s.ScreenState(s.SCREEN_FILL_BLANK, {**q2.data, "input_value": "executive"})
        answered2 = s.ScreenState(s.SCREEN_FILL_BLANK, {**ready2.data, "answered": True, "continue_idx": 24})
        self.page.side_effect = [q1, q2, ready2, answered2, KeyboardInterrupt()]
        http_402 = urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 402, "Payment Required", {}, None
        )
        self.addCleanup(http_402.close)
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", side_effect=http_402) as urlopen_mock,
            patch("builtins.input", side_effect=["1", "executive"]) as input_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 1)
        self.assertEqual(input_mock.call_count, 2)
        self.assertEqual(self.notify.call_count, 2)
        out = self.output.getvalue()
        self.assertIn("本次运行已自动关闭 AI 兜底", out)
        self.assertNotIn("sk-secret-do-not-leak", out)

    def test_llm_rate_limit_429_does_not_disable_subsequent_questions(self):
        client = llm_fallback.LLMClient(self.cfg)
        http_429 = urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 429, "Too Many Requests", {}, None
        )
        self.addCleanup(http_429.close)
        ok_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choice": 2}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=[http_429, ok_resp]) as urlopen_mock:
            first = client.choose_meaning("signal", "The [signal] was clear.", [(0, "n. 信号"), (1, "v. 示意")])
            self.assertIsNone(first)
            self.assertIsNone(client.disabled_reason)
            second = client.choose_meaning("signal", "He [signal]ed me.", [(0, "n. 信号"), (1, "v. 示意")])
            self.assertEqual(second, 1)
        self.assertEqual(urlopen_mock.call_count, 2)

        self.assertEqual(self.ui.click_node_or_rect.call_args_list[0].args[0], 4)
        answers = json.loads((folder / "confirmed_choices.json").read_text(encoding="utf-8"))
        self.assertEqual(list(answers.values()), [option_b["text"]])
        self.assertNotIn("sk-secret-do-not-leak", self.output.getvalue())

        self.ui.click_node_or_rect.reset_mock()
        reordered = s.ScreenState(question.screen_type, {**data, "options": [option_b, option_a]})
        self.page.side_effect = [reordered, KeyboardInterrupt()]
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=AssertionError("should reuse cache")):
            self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once_with(4, None, prefer_background=True, expected_hwnd=1)

    def test_llm_meaning_choice_error_falls_back_to_manual_without_leaking_key(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["signal"]}')
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 1}, {"text": "v. 示意", "idx": 2}],
        })
        self.page.side_effect = [question, KeyboardInterrupt()]
        http_err = urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 402, "Payment Required", {}, None
        )
        self.addCleanup(http_err.close)
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", side_effect=http_err),
            patch.object(bot, "_manual_pick_option", return_value=0) as manual_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        manual_mock.assert_called_once()
        self.ui.click_node_or_rect.assert_called_once_with(1, None, prefer_background=True, expected_hwnd=1)
        out = self.output.getvalue()
        self.assertIn("余额不足", out)
        self.assertNotIn("sk-secret-do-not-leak", out)

    def test_llm_collocation_fallback_and_invalid_count_fallback(self):
        col_doc = doc(
            grp(txt("Choose the words commonly used together with"), txt("adolescent")),
            txt("还需选中："), txt("2"),
            grp(grp(txt("quality")), grp()),
            grp(grp(txt("health")), grp()),
            grp(grp(txt("development")), grp()),
        )
        col_doc.children[3].idx = 24
        col_doc.children[4].idx = 28
        col_doc.children[5].idx = 32
        state = s.classify_screen(col_doc)
        state1 = s.ScreenState(s.SCREEN_COLLOCATION, {
            **state.data,
            "needed": 1,
        })
        self.page.side_effect = [state, state, state1, state1, KeyboardInterrupt()]
        resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choices": [2, 3]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", return_value=resp):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual([c.args[0] for c in self.ui.invoke_node.call_args_list], [28, 32])

        # Wrong count (1 instead of 2) falls back to manual input
        self.ui.invoke_node.reset_mock()
        self.page.side_effect = [state, state, KeyboardInterrupt()]
        bad_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choices": [2]}'}}]})
        with (
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=bad_resp),
            patch("builtins.input", return_value="2") as input_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        input_mock.assert_called_once()
        self.ui.invoke_node.assert_called_once_with(28)

    def test_llm_phrase_order_fallback_with_distractor(self):
        state = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            "zh_prompt": "心情不好",
            "tiles": [
                {"text": "badly", "idx": 10},
                {"text": "in", "idx": 11},
                {"text": "a", "idx": 12},
                {"text": "bad", "idx": 13},
                {"text": "mood", "idx": 14},
            ],
            "answered": False,
        })
        answered = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            "zh_prompt": "心情不好",
            "tiles": state.data["tiles"],
            "answered": True,
            "confirmed_correct": True,
            "correct_phrase": "in a bad mood",
            "continue_idx": 20,
        })
        self.page.side_effect = [state, state, state, state, state, answered, KeyboardInterrupt()]
        resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"order": [2, 3, 4, 5]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", return_value=resp):
            self.assertEqual(self.run_replay(), 0)
        clicked = [c.args[0] for c in self.ui.click_node_or_rect.call_args_list]
        self.assertEqual(clicked, [11, 12, 13, 14])
        self.assertNotIn(10, clicked)

    def test_llm_fill_blank_validates_mask_strictly(self):
        question = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "exe - - - - - -",
            "context_words": ["the", "chief", "should", "decide"],
            "zh_prompt": "主管",
            "input_idx": 21,
            "submit_idx": 23,
        })
        ready = s.ScreenState(s.SCREEN_FILL_BLANK, {
            **question.data,
            "input_value": "executive",
        })
        answered = s.ScreenState(s.SCREEN_FILL_BLANK, {
            **ready.data,
            "answered": True,
            "continue_idx": 24,
        })
        self.page.side_effect = [question, ready, answered, KeyboardInterrupt()]
        good_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"word": "executive"}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", return_value=good_resp):
            self.assertEqual(self.run_replay(), 0)
        self.ui.set_edit_value.assert_called_once_with(21, "executive")

        # Invalid length from LLM must be rejected and fall back to manual input
        self.ui.set_edit_value.reset_mock()
        self.page.side_effect = [question, ready, answered, KeyboardInterrupt()]
        bad_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"word": "exec"}'}}]})
        with (
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=bad_resp),
            patch("builtins.input", return_value="executive") as input_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        input_mock.assert_called_once()
        self.ui.set_edit_value.assert_called_once_with(21, "executive")

    def test_llm_called_at_most_once_per_question(self):
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 1}, {"text": "v. 示意", "idx": 2}],
        })
        self.page.side_effect = [question, question, KeyboardInterrupt()]
        bad_resp = _FakeHTTPResponse({"choices": [{"message": {"content": "not json"}}]})
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=bad_resp) as urlopen_mock,
            patch.object(bot, "_manual_pick_option", side_effect=[None, KeyboardInterrupt()]),
        ):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 1)

    def test_llm_fatal_402_disables_for_rest_of_run_and_beeps_manual(self):
        q1 = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 1}, {"text": "v. 示意", "idx": 2}],
        })
        q2 = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "exe - - - - - -",
            "context_words": ["the", "chief", "should", "decide"],
            "zh_prompt": "主管",
            "input_idx": 21,
            "submit_idx": 23,
        })
        ready2 = s.ScreenState(s.SCREEN_FILL_BLANK, {**q2.data, "input_value": "executive"})
        answered2 = s.ScreenState(s.SCREEN_FILL_BLANK, {**ready2.data, "answered": True, "continue_idx": 24})
        self.page.side_effect = [q1, q2, ready2, answered2, KeyboardInterrupt()]
        http_402 = urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 402, "Payment Required", {}, None
        )
        self.addCleanup(http_402.close)
        with (
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", side_effect=http_402) as urlopen_mock,
            patch("builtins.input", side_effect=["1", "executive"]) as input_mock,
        ):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 1)
        self.assertEqual(input_mock.call_count, 2)
        self.assertEqual(self.notify.call_count, 2)
        out = self.output.getvalue()
        self.assertIn("本次运行已自动关闭 AI 兜底", out)
        self.assertNotIn("sk-secret-do-not-leak", out)

    def test_llm_rate_limit_429_does_not_disable_subsequent_questions(self):
        client = llm_fallback.LLMClient(self.cfg)
        http_429 = urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 429, "Too Many Requests", {}, None
        )
        self.addCleanup(http_429.close)
        ok_resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choice": 2}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=[http_429, ok_resp]) as urlopen_mock:
            first = client.choose_meaning("signal", "The [signal] was clear.", [(0, "n. 信号"), (1, "v. 示意")])
            self.assertIsNone(first)
            self.assertIsNone(client.disabled_reason)
            second = client.choose_meaning("signal", "He [signal]ed me.", [(0, "n. 信号"), (1, "v. 示意")])
            self.assertEqual(second, 1)
        self.assertEqual(urlopen_mock.call_count, 2)

    def test_llm_phrase_order_words_and_phrase_formats(self):
        client = llm_fallback.LLMClient(self.cfg)
        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return fake_urlopen.next_resp

        fake_urlopen.next_resp = _FakeHTTPResponse(
            {"choices": [{"message": {"content": '{"words": ["an", "air", "disaster"]}'}}]}
        )
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=fake_urlopen):
            res_words = client.choose_phrase_order(
                "空难", ["an", "disaster", "mood", "air"], batch_words=["disaster"]
            )
            self.assertEqual(res_words, [0, 3, 1])
            user_prompt = captured_bodies[0]["messages"][1]["content"]
            self.assertIn("- an\n- disaster\n- mood\n- air", user_prompt)
            self.assertNotIn("1. an", user_prompt)

            fake_urlopen.next_resp = _FakeHTTPResponse(
                {"choices": [{"message": {"content": '{"phrase": "an air disaster"}'}}]}
            )
            res_phrase = client.choose_phrase_order(
                "空难", ["an", "disaster", "mood", "air"], batch_words=["disaster"]
            )
            self.assertEqual(res_phrase, [0, 3, 1])

            fake_urlopen.next_resp = _FakeHTTPResponse(
                {"choices": [{"message": {"content": '{"words": ["an", "plane", "disaster"]}'}}]}
            )
            self.assertIsNone(
                client.choose_phrase_order("空难", ["an", "disaster", "mood", "air"])
            )

            fake_urlopen.next_resp = _FakeHTTPResponse(
                {"choices": [{"message": {"content": '{"words": ["an", "an", "disaster"]}'}}]}
            )
            self.assertIsNone(
                client.choose_phrase_order("空难", ["an", "disaster", "mood", "air"])
            )

    def test_phrase_order_invoke_does_not_double_click_when_filled_or_answered(self):
        state0 = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            "zh_prompt": "空难",
            "tiles": [
                {"text": "an", "idx": 14, "rect": (157, 651, 551, 785), "selected": False},
                {"text": "disaster", "idx": 17, "rect": (551, 651, 945, 785), "selected": False},
                {"text": "mood", "idx": 20, "rect": (157, 784, 551, 919), "selected": False},
                {"text": "air", "idx": 23, "rect": (551, 784, 945, 919), "selected": False},
            ],
            "filled_words": [],
            "answered": False,
        })
        state_after_1_filled = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            **state0.data,
            "filled_words": ["an"],
        })
        state_after_2 = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            **state0.data,
            "filled_words": ["an"],
        })
        state_after_2_filled = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            **state0.data,
            "filled_words": ["an", "air"],
        })
        state_after_3 = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            **state0.data,
            "filled_words": ["an", "air"],
        })
        answered = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            "zh_prompt": "空难",
            "tiles": state0.data["tiles"],
            "filled_words": ["an", "air", "disaster"],
            "answered": True,
            "confirmed_correct": True,
            "correct_phrase": "an air disaster",
            "continue_idx": 30,
        })
        self.page.side_effect = [
            state0,
            state0,
            state_after_1_filled,
            state_after_2,
            state_after_2_filled,
            state_after_3,
            answered,
            answered,
            KeyboardInterrupt(),
        ]
        self.ui.click_node_or_rect.return_value = "invoke"
        resp = _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["an", "air", "disaster"]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", return_value=resp):
            self.assertEqual(self.run_replay(), 0)
        self.ui.click_rect.assert_not_called()

    def test_llm_phrase_order_hints_distractor_and_enforces_min_words(self):
        client = llm_fallback.LLMClient(self.cfg)
        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return fake_urlopen.next_resp

        fake_urlopen.next_resp = _FakeHTTPResponse(
            {"choices": [{"message": {"content": '{"words": ["computer", "screen"]}'}}]}
        )
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=fake_urlopen):
            res_default = client.choose_phrase_order(
                "计算机屏幕", ["combination", "computer", "a", "screen"], batch_words=["screen"]
            )
            self.assertEqual(res_default, [1, 3])
            default_prompt = captured_bodies[0]["messages"][1]["content"]
            self.assertIn("a/an/the", default_prompt)
            self.assertNotIn("一般需选 3 个词块", default_prompt)

            res_rejected = client.choose_phrase_order(
                "计算机屏幕", ["combination", "computer", "a", "screen"], batch_words=["screen"], min_words=3
            )
            self.assertIsNone(res_rejected)
            retry_prompt = captured_bodies[1]["messages"][1]["content"]
            self.assertIn("至少 3 个", retry_prompt)

            fake_urlopen.next_resp = _FakeHTTPResponse(
                {"choices": [{"message": {"content": '{"words": ["a", "computer", "screen"]}'}}]}
            )
            res_retry = client.choose_phrase_order(
                "计算机屏幕", ["combination", "computer", "a", "screen"], batch_words=["screen"], min_words=3
            )
            self.assertEqual(res_retry, [2, 1, 3])

            # Non-article tiles (e.g. "滑倒" -> "slip over") must not tell LLM "选 3 个词块",
            # and a 1-word reply auto-retries once with min_words=2
            captured_bodies.clear()
            seq = iter([
                _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["slip"]}'}}]}),
                _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["slip", "over"]}'}}]}),
            ])
            with patch.object(
                llm_fallback.urllib.request,
                "urlopen",
                side_effect=lambda req, timeout=None: (
                    captured_bodies.append(json.loads(req.data.decode("utf-8"))) or next(seq)
                ),
            ):
                res_slip = client.choose_phrase_order(
                    "滑倒", ["range", "roam", "over", "slip"], batch_words=["slip", "roam"]
                )
            self.assertEqual(res_slip, [3, 2])
            self.assertEqual(len(captured_bodies), 2)
            self.assertNotIn("一般需选 3 个词块", captured_bodies[0]["messages"][1]["content"])
            self.assertIn("至少 2 个", captured_bodies[1]["messages"][1]["content"])

    def test_phrase_order_retries_longer_when_slots_not_full_and_clears_half_filled(self):
        tiles_0 = [
            {"text": "combination", "idx": 18, "rect": (157, 651, 551, 785), "selected": False},
            {"text": "computer", "idx": 21, "rect": (551, 651, 945, 785), "selected": False},
            {"text": "a", "idx": 27, "rect": (157, 784, 551, 919), "selected": False},
            {"text": "screen", "idx": 30, "rect": (551, 784, 945, 919), "selected": False},
        ]
        base = {
            "zh_prompt": "计算机屏幕",
            "tiles": tiles_0,
            "answered": False,
            "backspace_idx": 36,
            "backspace_rect": (157, 918, 551, 1047),
        }
        empty = s.ScreenState(s.SCREEN_PHRASE_ORDER, {**base, "filled_words": []})
        one_c = s.ScreenState(s.SCREEN_PHRASE_ORDER, {**base, "filled_words": ["computer"]})
        two_cs = s.ScreenState(s.SCREEN_PHRASE_ORDER, {**base, "filled_words": ["computer", "screen"]})
        one_a = s.ScreenState(s.SCREEN_PHRASE_ORDER, {**base, "filled_words": ["a"]})
        two_ac = s.ScreenState(s.SCREEN_PHRASE_ORDER, {**base, "filled_words": ["a", "computer"]})
        answered = s.ScreenState(s.SCREEN_PHRASE_ORDER, {
            **base,
            "filled_words": ["a", "computer", "screen"],
            "answered": True,
            "confirmed_correct": True,
            "correct_phrase": "a computer screen",
            "continue_idx": 40,
        })
        # 1) LLM first returns 2 words ["computer", "screen"]; 1.2s wait times out -> 2 backspaces -> retries LLM (min_words=3) -> clicks a, computer, screen
        self.page.side_effect = (
            [
                empty,     # main loop
                empty,     # click computer
                one_c,     # s_chk after computer
                one_c,     # click screen
                two_cs,    # s_chk after screen
            ]
            + [two_cs] * 9  # _wait_after_action 1.2s (0.14s * 9 = 1.26s)
            + [
                two_cs,    # chk snapshot
                one_c,     # after backspace 1
                empty,     # after backspace 2
                empty,     # retry click a
                one_a,     # s_chk after a
                one_a,     # retry click computer
                two_ac,    # s_chk after computer
                two_ac,    # retry click screen
                answered,  # s_chk after screen
                answered,  # _wait_after_action sees answered
                answered,  # main loop sees answered -> clicks continue
                KeyboardInterrupt(),
            ]
        )
        self.ui.click_node_or_rect.return_value = "invoke"
        resp1 = _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["computer", "screen"]}'}}]})
        resp2 = _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["a", "computer", "screen"]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=[resp1, resp2]) as urlopen_mock:
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 2)
        clicked = [c.args[0] for c in self.ui.click_node_or_rect.call_args_list]
        self.assertEqual(clicked, [21, 30, 36, 36, 27, 21, 30, 40])

        # 2) Resuming on half-filled ["computer", "screen"] clears via backspace BEFORE clicking ["a", "computer", "screen"]
        self.now = 0
        self.ui.click_node_or_rect.reset_mock()
        self.page.side_effect = [
            two_cs,    # main loop sees half-filled computer screen
            one_c,     # after backspace 1
            empty,     # after backspace 2
            empty,     # click a
            one_a,     # s_chk after a
            one_a,     # click computer
            two_ac,    # s_chk after computer
            two_ac,    # click screen
            answered,  # s_chk after screen
            answered,  # _wait_after_action sees answered
            KeyboardInterrupt(),
        ]
        resp_full = _FakeHTTPResponse({"choices": [{"message": {"content": '{"words": ["a", "computer", "screen"]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", return_value=resp_full):
            self.assertEqual(self.run_replay(), 0)
        clicked2 = [c.args[0] for c in self.ui.click_node_or_rect.call_args_list]
        self.assertEqual(clicked2, [36, 36, 27, 21, 30])

    def test_llm_fill_blank_receives_full_sentence_on_batch_word_tie(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text(
            '{"unit":"B4 Unit4 Reading1","words":["protein","provoke"]}'
        )
        question = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "pro - - - -",
            "context_words": ["laughter"],
            "sentence": "[pro - - - -] laughter",
            "zh_prompt": "引人发笑",
            "input_idx": 15,
            "submit_idx": 21,
        })
        ready = s.ScreenState(s.SCREEN_FILL_BLANK, {
            **question.data,
            "input_value": "provoke",
        })
        answered = s.ScreenState(s.SCREEN_FILL_BLANK, {
            **ready.data,
            "answered": True,
            "continue_idx": 25,
        })
        self.page.side_effect = [question, ready, answered, KeyboardInterrupt()]
        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"choices": [{"message": {"content": '{"word": "provoke"}'}}]})

        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(len(captured_bodies), 1)
        user_prompt = captured_bodies[0]["messages"][1]["content"]
        self.assertIn("完整题面: [pro - - - -] laughter", user_prompt)
        self.ui.set_edit_value.assert_called_once_with(15, "provoke")

    def test_collocation_wrong_card_advances_and_retries_once_with_llm(self):
        base = {
            "word": "sow",
            "answered": False,
            "continue_idx": None,
            "selected": [],
        }
        s0 = s.ScreenState(s.SCREEN_COLLOCATION, {
            **base,
            "needed": 2,
            "items": {"medical": 24, "confusion": 28, "crop": 33, "seeds": 37, "paper": 41, "discord": 45},
        })
        s_after_crop = s.ScreenState(s.SCREEN_COLLOCATION, {
            **base,
            "needed": 2,
            "items": {"medical": 24, "confusion": 28, "seeds": 37, "paper": 41, "discord": 45},
        })
        s_after_seeds = s.ScreenState(s.SCREEN_COLLOCATION, {
            **base,
            "needed": 1,
            "selected": ["seeds"],
            "items": {"medical": 24, "confusion": 28, "paper": 41, "discord": 45},
        })
        s_answered = s.ScreenState(s.SCREEN_COLLOCATION, {
            "word": "sow",
            "answered": True,
            "continue_idx": 60,
            "selected": ["seeds", "confusion"],
        })
        self.page.side_effect = [
            s0,
            s0,
            s_after_crop,
            s_after_crop,
            s_after_seeds,
            s_after_seeds,
            s_after_seeds,
            s_answered,
            s_answered,
            KeyboardInterrupt(),
        ]
        r1 = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choices": [3, 4]}'}}]})
        r2 = _FakeHTTPResponse({"choices": [{"message": {"content": '{"choices": [2]}'}}]})
        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=[r1, r2]) as urlopen_mock:
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(urlopen_mock.call_count, 2)
        self.assertEqual([c.args[0] for c in self.ui.invoke_node.call_args_list], [33, 37, 28, 60])

    def test_fill_blank_retries_once_when_site_clears_wrong_input(self):
        question = s.ScreenState(s.SCREEN_FILL_BLANK, {
            "mask": "pla - - - -",
            "context_words": [],
            "sentence": "[pla - - - -]",
            "zh_prompt": "折磨",
            "input_idx": 15,
            "submit_idx": 21,
            "input_value": "",
        })
        ready1 = s.ScreenState(s.SCREEN_FILL_BLANK, {**question.data, "input_value": "plagues"})
        ready2 = s.ScreenState(s.SCREEN_FILL_BLANK, {**question.data, "input_value": "plagued"})
        answered = s.ScreenState(s.SCREEN_FILL_BLANK, {**ready2.data, "answered": True, "continue_idx": 25})
        self.page.side_effect = [question, ready1] + [question] * 16 + [question, ready2, answered, KeyboardInterrupt()]
        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            word = "plagues" if len(captured_bodies) == 1 else "plagued"
            return _FakeHTTPResponse({"choices": [{"message": {"content": json.dumps({"word": word})}}]})

        with patch.object(llm_fallback.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(self.run_replay(), 0)
        self.assertEqual(len(captured_bodies), 2)
        self.assertIn("已判错的答案（禁止再填）: plagues", captured_bodies[1]["messages"][1]["content"])
        self.assertEqual(
            [c.args for c in self.ui.set_edit_value.call_args_list],
            [(15, "plagues"), (15, "plagued")],
        )

    def test_pause_trigger_resumes_and_can_quit_cleanly(self):
        self.page.side_effect = [self.question, KeyboardInterrupt()]
        with (
            patch.object(bot, "_poll_pause_trigger", side_effect=[True, False]),
            patch.object(bot, "_wait_until_resumed", return_value="resume") as wait_mock,
            patch.object(bot, "_handle_listening", side_effect=KeyboardInterrupt),
        ):
            self.assertEqual(self.run_replay(), 0)
        wait_mock.assert_called_once()

        with (
            patch.object(bot, "_poll_pause_trigger", return_value=True),
            patch.object(bot, "_wait_until_resumed", return_value="restart"),
        ):
            self.assertEqual(self.run_replay(), bot.EXIT_RESTART)

        with (
            patch.object(bot, "_poll_pause_trigger", return_value=True),
            patch.object(bot, "_wait_until_resumed", return_value="quit"),
        ):
            self.assertEqual(self.run_replay(), 0)

    def test_manual_fallback_with_ai_enabled_shows_ai_failed_notice(self):
        cfg = llm_fallback.LLMConfig(api_key="sk-enabled-fail")
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "signal",
            "words_before": ["The"],
            "words_after": ["was", "clear."],
            "options": [{"text": "n. 信号", "idx": 3}, {"text": "v. 示意", "idx": 4}],
        })
        self.page.side_effect = [question, KeyboardInterrupt()]
        bad_resp = _FakeHTTPResponse({"choices": [{"message": {"content": "invalid"}}]})
        with (
            patch.object(bot.llm_fallback, "load_config", return_value=cfg),
            patch.object(s, "lookup_word_online", return_value=[]),
            patch.object(llm_fallback.urllib.request, "urlopen", return_value=bad_resp),
            patch("builtins.input", return_value="2"),
        ):
            self.assertEqual(self.run_replay(), 0)
        text = self.output.getvalue()
        self.assertIn("[AI失败 -> 人工辅助]", text)
        self.assertNotIn("当前未接入 AI", text)

    def test_startup_preloads_all_shared_packs_without_unit_title(self):
        packs_dir = self.root / "共享词库"
        packs_dir.mkdir()
        (packs_dir / "B4 Unit6 Text.json").write_text(
            json.dumps({
                "abolish": {
                    "meanings": [{"pos": "v", "zh": "废除，废止"}],
                    "phrases": [],
                    "collocations": [],
                }
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            "target_word": "abolish",
            "words_before": ["They", "decided", "to"],
            "words_after": ["slavery."],
            "options": [{"text": "n. 贸易逆差", "idx": 3}, {"text": "v. 废除，废止", "idx": 4}],
        })
        self.page.side_effect = [question, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once_with(4, None, prefer_background=True, expected_hwnd=1)
        self.assertIn("启动预加载 1 个单元", self.output.getvalue())

    def test_shared_pack_choices_solve_polysemous_word_without_key_or_data(self):
        folder = self.root / "data"
        folder.mkdir()
        (folder / "active_batch.json").write_text('{"unit":"B4 Unit5 Text","words":["communicate"]}', encoding="utf-8")
        packs_dir = self.root / "共享词库"
        packs_dir.mkdir()
        (packs_dir / "B4 Unit5 Text.json").write_text(
            json.dumps({
                "communicate": {
                    "meanings": [{"pos": "v", "zh": "联系；交流"}, {"pos": "v", "zh": "传达；传递"}],
                    "phrases": [],
                    "collocations": [],
                }
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        opt_a = {"text": "v. 联系；交流", "idx": 3}
        opt_b = {"text": "v. 传达；传递", "idx": 4}
        data = {
            "target_word": "communicated",
            "words_before": ["He"],
            "words_after": ["the", "news."],
            "options": [opt_a, opt_b],
        }
        question = s.ScreenState(s.SCREEN_MEANING_CHOICE, data)
        feedback = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            **data,
            "answered": True,
            "continue_idx": 12,
            "options": [{"text": "他传达了这个消息。"}, opt_a, {**opt_b, "checked": True}],
        })
        self.page.side_effect = [question, feedback, feedback, KeyboardInterrupt()]
        with patch.object(bot, "_manual_pick_option", return_value=1):
            self.assertEqual(self.run_replay(), 0)

        pack = bot.wordpacks.read_pack(packs_dir / "B4 Unit5 Text.json")
        self.assertEqual(
            pack["communicate"]["choices"],
            [{"ctx": "He [communicated] the news.", "zh": "v. 传达；传递"}],
        )

        # Wipe data/ completely and change distractors/order; shared pack alone solves it with zero key
        for name in ("confirmed_choices.json", "active_batch.json", "vocab_cache.json"):
            p = folder / name
            if p.exists():
                p.unlink()
        self.ui.click_node_or_rect.reset_mock()
        shuffled = s.ScreenState(s.SCREEN_MEANING_CHOICE, {
            **data,
            "options": [{"text": "n. 无关项", "idx": 9}, opt_b, opt_a],
        })
        self.page.side_effect = [shuffled, KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.click_node_or_rect.assert_called_once_with(4, None, prefer_background=True, expected_hwnd=1)

    def test_collocation_uses_partial_local_match_and_ignores_phrase_stopwords(self):
        packs_dir = self.root / "共享词库"
        packs_dir.mkdir()
        (packs_dir / "B4 Unit6 Reading1.json").write_text(
            json.dumps({
                "deficit": {"meanings": [], "phrases": [], "collocations": ["budget"]},
                "aid": {
                    "meanings": [],
                    "phrases": [
                        {"en": "aid sb. in sth.", "zh": "帮助某人做某事"},
                        {"en": "financial aid", "zh": "经济援助"},
                    ],
                    "collocations": [],
                },
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        col_partial = doc(
            grp(txt("Choose the words commonly used together with"), txt("deficit")),
            txt("还需选中："), txt("2"),
            grp(grp(txt("medical")), grp()),
            grp(grp(txt("budget")), grp()),
        )
        col_partial.children[3].idx = 24
        col_partial.children[4].idx = 28
        self.page.side_effect = [s.classify_screen(col_partial), KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_called_once_with(28)

        self.ui.invoke_node.reset_mock()
        col_stopword = doc(
            grp(txt("Choose the words commonly used together with"), txt("aid")),
            txt("还需选中："), txt("1"),
            grp(grp(txt("in")), grp()),
            grp(grp(txt("financial")), grp()),
        )
        col_stopword.children[3].idx = 24
        col_stopword.children[4].idx = 28
        self.page.side_effect = [s.classify_screen(col_stopword), KeyboardInterrupt()]
        self.assertEqual(self.run_replay(), 0)
        self.ui.invoke_node.assert_called_once_with(28)

    def test_wordpacks_choices_export_and_remove_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pack_path = bot.wordpacks.unit_file(root, "B4 Unit6 Text")
            self.assertTrue(bot.wordpacks.export_choice(pack_path, "access", "get [access] to data", "n. 接近；使用的权利"))
            self.assertTrue(bot.wordpacks.export_choice(pack_path, "access", "get [access] to data", "n. 接近；使用的权利"))
            combined, count = bot.wordpacks.load_all_packs(root)
            self.assertEqual(count, 1)
            extracted = bot.wordpacks.extract_choices(combined)
            self.assertEqual(extracted["get [access] to data"], ["n. 接近；使用的权利"])
            self.assertTrue(bot.wordpacks.remove_choice(pack_path, "access", "get [access] to data", "n. 接近；使用的权利"))
            combined2, _ = bot.wordpacks.load_all_packs(root)
            self.assertEqual(combined2, {})

    @unittest.skipIf(export_essence is None, "export_essence.py missing")
    def test_export_essence_classifies_multi_pos_polysemy_and_writes_anki(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packs_dir = root / "共享词库"
            packs_dir.mkdir()
            legacy_dir = root / "考前精华"
            legacy_dir.mkdir()
            (legacy_dir / "高频易混与多义词精华.md").write_text("# old", encoding="utf-8")
            (packs_dir / "B4 Unit6 Text.json").write_text(
                json.dumps({
                    "aid": {
                        "meanings": [{"pos": "v", "zh": "帮助"}, {"pos": "n", "zh": "援助"}],
                        "phrases": [{"en": "financial aid", "zh": "经济援助"}],
                        "collocations": [],
                    },
                    "communicate": {
                        "meanings": [{"pos": "v", "zh": "联系；交流"}, {"pos": "v", "zh": "传达；传递"}],
                        "phrases": [{"en": "communicate with sb.", "zh": "与某人交流"}],
                        "collocations": ["ideas"],
                        "choices": [{"ctx": "He [communicated] the news.", "zh": "v. 传达；传递"}],
                    },
                }, ensure_ascii=False),
                encoding="utf-8",
            )

            def fake_pdf(_html_path, pdf_path):
                pdf_path.write_bytes(b"%PDF-1.4\n%fake\n")
                return True

            with patch.object(export_essence, "_render_pdf_from_html", side_effect=fake_pdf) as pdf_mock:
                stats = export_essence.build_essence_outputs(root)
            pdf_mock.assert_called_once()
            self.assertTrue(stats["pdf_generated"])
            self.assertEqual(stats["units"], 1)
            self.assertEqual(stats["multi_pos"], 1)
            self.assertEqual(stats["same_pos_poly"], 1)
            self.assertEqual(stats["collocations"], 1)
            self.assertEqual(stats["phrases"], 2)
            self.assertEqual(stats["choices"], 1)
            pdf_file, html_file, anki_tsv = stats["files"]
            self.assertTrue(pdf_file.is_file())
            html_text = html_file.read_text(encoding="utf-8")
            self.assertIn("width=device-width", html_text)
            self.assertIn("size: 148mm 210mm", html_text)
            self.assertIn("quiz-mode", html_text)
            self.assertIn('<span class="word">aid</span>', html_text)
            self.assertIn('<span class="word">communicate</span>', html_text)
            self.assertIn("He [communicated] the news.", html_text)
            self.assertFalse((legacy_dir / "高频易混与多义词精华.md").exists())
            tsv_lines = [ln for ln in anki_tsv.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
            self.assertEqual(len(tsv_lines), 2)
            self.assertTrue(all(len(ln.split("\t")) == 3 for ln in tsv_lines))
            self.assertTrue(any("multi_pos" in ln for ln in tsv_lines))
            self.assertTrue(any("polysemy" in ln for ln in tsv_lines))

    @unittest.skipIf(export_essence is None, "export_essence.py missing")
    def test_menu_option_4_extracts_essence_files(self):
        args = bot.build_arg_parser().parse_args([])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packs_dir = root / "共享词库"
            packs_dir.mkdir()
            (packs_dir / "B4 Unit5 Text.json").write_text(
                json.dumps({"creep": {"meanings": [{"pos": "vi", "zh": "悄悄移动"}], "phrases": [], "collocations": []}}, ensure_ascii=False),
                encoding="utf-8",
            )
            with (
                patch.object(bot, "__file__", str(root / "vocabgo_bot.py")),
                patch.object(export_essence, "_render_pdf_from_html", return_value=False),
                patch("builtins.input", side_effect=["4", "5"]),
                redirect_stdout(out),
            ):
                self.assertEqual(bot._interactive_menu(args), 0)
            self.assertTrue((root / "考前精华" / "考前精华手机版.html").is_file())
            self.assertTrue((root / "考前精华" / "Anki词卡.tsv").is_file())
            self.assertIn("[精华提取完成]", out.getvalue())





