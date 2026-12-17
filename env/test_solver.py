"""Standalone unit tests for solver.py (zero external dependencies)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import solver


@dataclass
class FakeUINode:
    """Minimal duck-typed node compatible with win_uia.UINode."""

    control_type: str
    name: str = ""
    automation_id: str = ""
    value: str = ""
    help_text: str = ""
    is_enabled: bool = True
    rect: tuple[int, int, int, int] | None = (0, 0, 100, 40)
    idx: int = 0
    depth: int = 0
    parent_idx: int | None = None
    children: list[Any] = field(default_factory=list)


def doc(*children: FakeUINode, value: str = "") -> FakeUINode:
    return FakeUINode("Document", automation_id="RootWebArea", value=value, children=list(children))


def grp(*children: FakeUINode, rect: tuple[int, int, int, int] = (10, 10, 200, 60)) -> FakeUINode:
    return FakeUINode("Group", rect=rect, children=list(children))


def txt(name: str, rect: tuple[int, int, int, int] = (10, 10, 100, 30)) -> FakeUINode:
    return FakeUINode("Text", name=name, rect=rect)


def btn(
    name: str,
    enabled: bool = True,
    rect: tuple[int, int, int, int] = (20, 400, 180, 450),
) -> FakeUINode:
    return FakeUINode("Button", name=name, is_enabled=enabled, rect=rect)


class TestScreenClassifier(unittest.TestCase):
    def test_home_screen_ignores_pii(self) -> None:
        tree = FakeUINode(
            "Window",
            name="AppWindow",
            children=[
                doc(
                    txt("测试用户"),
                    txt("学习任务"),
                    txt("示例班级"),
                    btn("继续任务", rect=(300, 220, 440, 270)),
                    value="https://app.vocabgo.com/student/#/student/home",
                )
            ],
        )
        state = solver.classify_screen(tree)
        self.assertEqual(state.screen_type, solver.SCREEN_HOME)
        self.assertEqual(state.data["continue_task_rect"], (300, 220, 440, 270))
        self.assertNotIn("测试用户", str(state.data))
        self.assertNotIn("示例班级", str(state.data))

    def test_tip_modal_takes_priority_over_underlying_question(self) -> None:
        tree = doc(
            grp(txt("She")),
            txt("voiced"),
            grp(txt("her")),
            grp(txt("concern.")),
            grp(txt("n. 声音，嗓音"), rect=(50, 500, 400, 560)),
            grp(txt("vt. 表达，吐露"), rect=(50, 580, 400, 640)),
            grp(
                txt("题型说明"),
                txt("给句中划线单词选择恰当的中文释义"),
                btn("确认", rect=(200, 510, 320, 550)),
                rect=(80, 350, 420, 570),
            ),
        )
        state = solver.classify_screen(tree)
        self.assertEqual(state.screen_type, solver.SCREEN_TIP_MODAL)
        self.assertEqual(state.data["tip_text"], "给句中划线单词选择恰当的中文释义")
        self.assertEqual(state.data["confirm_rect"], (200, 510, 320, 550))

    def test_menu_overlay_takes_priority_over_study_card(self) -> None:
        tree = doc(
            txt("surpass"),
            txt("词义"),
            txt("vt. 超越，胜过"),
            btn(" 继续", rect=(200, 700, 400, 760)),
            grp(
                txt("菜单说明"),
                txt("1、加入生词本"),
                txt("2、查看单词用法"),
                txt("3、跳过当前题型"),
                rect=(0, 0, 900, 1400),
            ),
        )
        state = solver.classify_screen(tree)
        self.assertEqual(state.screen_type, solver.SCREEN_MENU_OVERLAY)
        self.assertEqual(state.data["dismiss_rect"], (0, 0, 900, 1400))

    def test_word_select_initial_and_after_selection_empty_btn(self) -> None:
        tree1 = doc(
            grp(txt("返回")),
            txt("选择单词"),
            txt("已选：0"),
            txt("推荐：5"),
            txt("至少选取1个单词"),
            grp(txt("部分完成")),
            grp(txt("全部完成")),
            btn("清空", rect=(600, 100, 680, 140)),
            grp(txt("surpass"), txt("10"), rect=(40, 200, 300, 260)),
            grp(txt("voice"), txt("5"), rect=(40, 270, 300, 330)),
            grp(txt("pose"), txt("0"), rect=(40, 340, 300, 400)),
            grp(txt("concern"), rect=(40, 410, 300, 470)),
            btn("开始练习", enabled=False, rect=(650, 1300, 850, 1360)),
            FakeUINode("Edit", automation_id="topicInputAncillary"),
        )
        s1 = solver.classify_screen(tree1)
        self.assertEqual(s1.screen_type, solver.SCREEN_WORD_SELECT)
        self.assertEqual(s1.data["min_select"], 1)
        self.assertEqual(s1.data["recommended"], 5)
        self.assertEqual(s1.data["selected_count"], 0)
        self.assertFalse(s1.data["start_btn_enabled"])
        self.assertEqual(s1.data["clear_btn_rect"], (600, 100, 680, 140))
        self.assertEqual(
            [(w["word"], w["score"]) for w in s1.data["words"]],
            [("surpass", 10), ("voice", 5), ("pose", 0), ("concern", None)],
        )

        # After selecting words: start button name becomes ""
        tree2 = doc(
            txt("选择单词"),
            txt("已选：2"),
            txt("推荐：5"),
            grp(txt("voice"), txt("5")),
            grp(txt("pose"), txt("0")),
            btn("", enabled=True, rect=(650, 1300, 850, 1360)),
            FakeUINode("Edit", automation_id="topicInputAncillary"),
        )
        s2 = solver.classify_screen(tree2)
        self.assertEqual(s2.screen_type, solver.SCREEN_WORD_SELECT)
        self.assertEqual(s2.data["selected_count"], 2)
        self.assertTrue(s2.data["start_btn_enabled"])
        self.assertEqual(s2.data["start_btn_rect"], (650, 1300, 850, 1360))

    def test_study_card_and_study_detail(self) -> None:
        card = doc(
            txt("surpass"),
            txt("美"),
            txt("[sərˈpæs]"),
            txt("词义"),
            txt("vt. 超越，胜过"),
            grp(txt("查看详细释义 >>"), rect=(100, 420, 320, 460)),
            btn(" 继续", rect=(200, 800, 400, 860)),
        )
        sc = solver.classify_screen(card)
        self.assertEqual(sc.screen_type, solver.SCREEN_STUDY_CARD)
        self.assertEqual(sc.data["word"], "surpass")
        self.assertEqual(sc.data["meaning_lines"], ["vt. 超越，胜过"])
        self.assertEqual(sc.data["detail_rect"], (100, 420, 320, 460))
        self.assertEqual(sc.data["continue_rect"], (200, 800, 400, 860))

        detail = doc(
            grp(
                txt("surpass"),
                txt("词义"),
                grp(txt("\ue6bd"), txt("vt. 超越，胜过")),
                txt("用法"),
                txt("surpass"),
                txt(" one's expectations"),
                grp(txt("\ue606")),
                txt("超过某人的预期"),
                txt("例句"),
                txt("His hard work enabled him to surpass all others."),
                txt("他的努力使他超过了其他人。"),
            ),
            btn(" 返回", rect=(40, 900, 180, 950)),
            btn(" 下一题", rect=(220, 900, 380, 950)),
        )
        sd = solver.classify_screen(detail)
        self.assertEqual(sd.screen_type, solver.SCREEN_STUDY_DETAIL)
        self.assertEqual(sd.data["word"], "surpass")
        self.assertEqual(sd.data["meaning_lines"], ["vt. 超越，胜过"])
        self.assertEqual(
            sd.data["phrases"],
            [{"en": "surpass one's expectations", "zh": "超过某人的预期"}],
        )
        self.assertEqual(sd.data["back_rect"], (40, 900, 180, 950))
        self.assertEqual(sd.data["next_rect"], (220, 900, 380, 950))

    def test_listening_choice_unanswered_and_answered(self) -> None:
        unanswered = doc(
            grp(txt("\ue606"), rect=(150, 120, 210, 180)),
            grp(txt("播放"), rect=(150, 185, 210, 220)),
            grp(txt("vt. 胜过，超越"), rect=(50, 400, 400, 460)),
            grp(txt("n. 声音，嗓音"), rect=(50, 480, 400, 540)),
        )
        s1 = solver.classify_screen(unanswered)
        self.assertEqual(s1.screen_type, solver.SCREEN_LISTENING_CHOICE)
        self.assertFalse(s1.data["answered"])
        self.assertIsNone(s1.data["revealed_word"])
        self.assertEqual(s1.data["play_rect"], (150, 120, 210, 180))
        self.assertEqual(len(s1.data["options"]), 2)

        answered = doc(
            grp(txt("\ue606"), rect=(150, 120, 210, 180)),
            grp(txt("播放"), rect=(150, 185, 210, 220)),
            txt("surpass"),
            grp(txt("vt. 胜过，超越"), txt("\ue65b"), rect=(50, 400, 400, 460)),
            grp(txt("n. 声音，嗓音"), rect=(50, 480, 400, 540)),
            btn(" 继续", rect=(200, 800, 400, 860)),
        )
        s2 = solver.classify_screen(answered)
        self.assertEqual(s2.screen_type, solver.SCREEN_LISTENING_CHOICE)
        self.assertTrue(s2.data["answered"])
        self.assertEqual(s2.data["revealed_word"], "surpass")
        self.assertTrue(s2.data["options"][0]["checked"])
        self.assertFalse(s2.data["options"][1]["checked"])

    def test_fill_blank(self) -> None:
        tree = doc(
            FakeUINode(
                "Edit",
                name="sur - - - -",
                help_text="sur - - - -",
                automation_id="topicInput",
                value="",
                rect=(60, 200, 220, 250),
            ),
            txt("one's"),
            txt("expectations"),
            txt("超过某人的预期"),
            btn(" 提交", rect=(200, 800, 400, 860)),
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_FILL_BLANK)
        self.assertEqual(st.data["mask"], "sur - - - -")
        self.assertEqual(st.data["context_words"], ["one's", "expectations"])
        self.assertEqual(st.data["zh_prompt"], "超过某人的预期")
        self.assertEqual(st.data["submit_rect"], (200, 800, 400, 860))
        self.assertFalse(st.data["answered"])

    def test_meaning_choice_before_and_after_answer(self) -> None:
        tree = doc(
            grp(txt("She")),
            txt("voiced"),
            grp(txt("her")),
            grp(txt("concern.")),
            txt("她表达了她的担忧。"),  # post-answer translation must not break target_word
            grp(txt("n. 声音，嗓音"), rect=(50, 450, 400, 510)),
            grp(txt("vt. 表达，吐露"), txt("\ue65b"), rect=(50, 530, 400, 590)),
            grp(txt("n. 姿势，姿态"), rect=(50, 610, 400, 670)),
            grp(txt("vt. 造成，引起"), rect=(50, 690, 400, 750)),
            btn(" 继续", rect=(200, 850, 400, 910)),
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_MEANING_CHOICE)
        self.assertEqual(st.data["target_word"], "voiced")
        self.assertEqual(st.data["words_before"], ["She"])
        self.assertEqual(st.data["words_after"], ["her", "concern."])
        self.assertEqual(len(st.data["options"]), 4)
        self.assertTrue(st.data["answered"])
        self.assertTrue(st.data["options"][1]["checked"])

    def test_phrase_order(self) -> None:
        tree = doc(
            txt("surpass"),
            txt("超过某人的预期"),
            grp(txt("surpass"), txt("\ue647"), rect=(40, 500, 180, 550)),
            grp(txt("one's"), rect=(200, 500, 320, 550)),
            grp(txt("integrate"), rect=(340, 500, 480, 550)),
            grp(txt("expectations"), rect=(500, 500, 680, 550)),
            grp(txt("\ue64f")),  # backspace icon
            txt("回答正确"),
            btn(" 继续", rect=(200, 850, 400, 910)),
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_PHRASE_ORDER)
        self.assertEqual(st.data["zh_prompt"], "超过某人的预期")
        self.assertEqual(st.data["filled_words"], ["surpass"])
        self.assertEqual([t["text"] for t in st.data["tiles"]], ["surpass", "one's", "integrate", "expectations"])
        self.assertTrue(st.data["tiles"][0]["selected"])
        self.assertFalse(st.data["tiles"][1]["selected"])
        self.assertTrue(st.data["answered"])


class TestGlossaryAndPOS(unittest.TestCase):
    def test_parse_pos_meanings_variants(self) -> None:
        self.assertEqual(
            solver.parse_pos_meanings("vt. 超越，胜过"),
            [{"pos": "v", "zh": "超越，胜过"}],
        )
        self.assertEqual(
            solver.parse_pos_meanings("n. 声音，嗓音；vt. 表达，吐露"),
            [
                {"pos": "n", "zh": "声音，嗓音"},
                {"pos": "v", "zh": "表达，吐露"},
            ],
        )
        self.assertEqual(
            solver.parse_pos_meanings("v./n. 接近，访问"),
            [
                {"pos": "v", "zh": "接近，访问"},
                {"pos": "n", "zh": "接近，访问"},
            ],
        )
        self.assertEqual(
            solver.parse_pos_meanings("a. 类似的；ad. 迅速地"),
            [
                {"pos": "adj", "zh": "类似的"},
                {"pos": "adv", "zh": "迅速地"},
            ],
        )

    def test_glossary_store_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "glossary.json")
            store = solver.GlossaryStore(path)
            store.add_study_card("Surpass", ["vt. 超越，胜过"])
            store.add_detail(
                "surpass",
                ["vt. 超越，胜过", "vt. 超过"],
                [{"en": "surpass one's expectations", "zh": "超过某人的预期"}],
            )
            store.save()

            reloaded = solver.GlossaryStore(path)
            entry = reloaded.get("SURPASS")
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(len(entry["meanings"]), 2)
            self.assertEqual(
                entry["phrases"],
                [{"en": "surpass one's expectations", "zh": "超过某人的预期"}],
            )

    def test_contextual_pos_disambiguation_traps(self) -> None:
        # Trap 1: "She voiced her concern" -> voiced is VERB
        pos, conf = solver.infer_sentence_pos(["She"], "voiced", ["her", "concern."])
        self.assertEqual(pos, "v")
        self.assertGreaterEqual(conf, 0.85)

        # Trap 2: "could pose a threat" -> pose is VERB
        pos, conf = solver.infer_sentence_pos(["This", "could"], "pose", ["a", "threat"])
        self.assertEqual(pos, "v")
        self.assertGreaterEqual(conf, 0.90)

        # Trap 3: "voiced her concern" -> concern is NOUN
        pos, conf = solver.infer_sentence_pos(["She", "voiced", "her"], "concern", [])
        self.assertEqual(pos, "n")
        self.assertGreaterEqual(conf, 0.85)

        # Trap 4: "gain access to" -> NOUN vs "to access the database" -> VERB
        pos_n, _ = solver.infer_sentence_pos(["Users", "gain"], "access", ["to", "the", "system"])
        pos_v, _ = solver.infer_sentence_pos(["Click", "to"], "access", ["the", "database"])
        self.assertEqual(pos_n, "n")
        self.assertEqual(pos_v, "v")

        # Trap 5: "threat to" + noun vs infinitive "to" + verb
        pos_prep_to, _ = solver.infer_sentence_pos(["a", "threat", "to"], "access", [])
        pos_inf_to, _ = solver.infer_sentence_pos(["enabled", "him", "to"], "surpass", ["all", "others"])
        self.assertEqual(pos_prep_to, "n")
        self.assertEqual(pos_inf_to, "v")

        # Trap 6: "result in" (v) vs "as a result" (n)
        pos_res_v, _ = solver.infer_sentence_pos(["It", "can"], "result", ["in", "failure"])
        pos_res_v2, _ = solver.infer_sentence_pos(["These", "factors"], "result", ["in", "errors"])
        pos_res_n, _ = solver.infer_sentence_pos(["As", "a"], "result,", [])
        self.assertEqual(pos_res_v, "v")
        self.assertEqual(pos_res_v2, "v")
        self.assertEqual(pos_res_n, "n")


class TestSolvers(unittest.TestCase):
    def setUp(self) -> None:
        self.glossary = solver.GlossaryStore()
        self.glossary.add_detail(
            "surpass",
            ["vt. 超越，胜过"],
            [{"en": "surpass one's expectations", "zh": "超过某人的预期"}],
        )
        self.glossary.add_detail(
            "voice",
            ["n. 声音，嗓音", "vt. 表达，吐露"],
            [{"en": "voice one's concern", "zh": "表达某人的担忧"}],
        )
        self.glossary.add_detail(
            "pose",
            ["vt. 造成，引起；提出", "n. 姿势，姿态"],
            [{"en": "pose a threat to", "zh": "对……构成威胁"}],
        )
        self.glossary.add_detail(
            "concern",
            ["n. 关心，担忧", "vt. 涉及，使担忧"],
            [],
        )
        self.glossary.add_detail(
            "access",
            ["n. 接近，通道，使用权", "vt. 访问，接近"],
            [{"en": "gain access to", "zh": "获得……的使用权"}],
        )
        self.glossary.add_detail(
            "result",
            ["n. 结果", "vi. 导致，结果是"],
            [],
        )
        self.glossary.add_detail("integrate", ["vt. 使合并，整合"], [])

    def test_pick_uncompleted_words(self) -> None:
        items = [
            {"word": "done1", "score": 10, "rect": (0, 0, 1, 1)},
            {"word": "new1", "score": 0, "rect": (0, 0, 1, 1)},
            {"word": "partial1", "score": 5, "rect": (0, 0, 1, 1)},
            {"word": "done2", "score": 12, "rect": (0, 0, 1, 1)},
            {"word": "new2", "score": None, "rect": (0, 0, 1, 1)},
            {"word": "partial2", "score": 3, "rect": (0, 0, 1, 1)},
        ]
        picked = solver.pick_uncompleted_words(items, batch_size=3, min_select=1, skip_completed=True)
        self.assertEqual([w["word"] for w in picked], ["partial1", "partial2", "new1"])

        picked_min = solver.pick_uncompleted_words(items, batch_size=0, min_select=2, skip_completed=True)
        self.assertEqual(len(picked_min), 2)

    def test_solve_meaning_choice_pos_traps(self) -> None:
        # "She voiced her concern" -> chooses vt. 表达，吐露 (idx 1), not n. 声音，嗓音 (idx 0)
        idx, conf, _ = solver.solve_meaning_choice(
            "voiced",
            ["She"],
            ["her", "concern."],
            [
                {"text": "n. 声音，嗓音"},
                {"text": "vt. 表达，吐露"},
                {"text": "n. 姿势，姿态"},
                {"text": "vt. 造成，引起"},
            ],
            self.glossary,
        )
        self.assertEqual(idx, 1)
        self.assertGreater(conf, 0.8)

        # "voiced her concern" -> chooses n. 关心，担忧 (idx 0), not vt. 涉及，使担忧 (idx 1)
        idx_c, _, _ = solver.solve_meaning_choice(
            "concern",
            ["She", "voiced", "her"],
            [],
            [
                {"text": "n. 关心，担忧"},
                {"text": "vt. 涉及，使担忧"},
                {"text": "n. 声音，嗓音"},
                {"text": "vt. 胜过，超越"},
            ],
            self.glossary,
        )
        self.assertEqual(idx_c, 0)

        # "pose a threat" -> chooses vt. 造成，引起；提出 (idx 1)
        idx_p, _, _ = solver.solve_meaning_choice(
            "pose",
            ["This", "could"],
            ["a", "threat."],
            [
                {"text": "n. 姿势，姿态"},
                {"text": "vt. 造成，引起；提出"},
                {"text": "n. 结果"},
                {"text": "vt. 整合"},
            ],
            self.glossary,
        )
        self.assertEqual(idx_p, 1)

        # "gain access to" -> noun (idx 0), "to access the database" -> verb (idx 1)
        acc_opts = [
            {"text": "n. 接近，通道，使用权"},
            {"text": "vt. 访问，接近"},
            {"text": "n. 结果"},
            {"text": "vi. 导致"},
        ]
        idx_an, _, _ = solver.solve_meaning_choice("access", ["Users", "gain"], ["to", "the", "data"], acc_opts, self.glossary)
        idx_av, _, _ = solver.solve_meaning_choice("access", ["Click", "to"], ["the", "database"], acc_opts, self.glossary)
        self.assertEqual(idx_an, 0)
        self.assertEqual(idx_av, 1)

        # Reordered senses: "vt. 胜过，超越" matches "vt. 超越，胜过"
        idx_s, conf_s, _ = solver.solve_meaning_choice(
            "surpass",
            ["enabled", "him", "to"],
            ["all", "others."],
            [
                {"text": "vt. 胜过，超越"},
                {"text": "n. 结果"},
                {"text": "vt. 整合"},
                {"text": "n. 姿势"},
            ],
            self.glossary,
        )
        self.assertEqual(idx_s, 0)
        self.assertGreater(conf_s, 0.85)

    def test_solve_listening_choice_modes(self) -> None:
        opts = [
            {"text": "vt. 胜过，超越"},
            {"text": "n. 声音，嗓音"},
            {"text": "n. 姿势，姿态"},
            {"text": "n. 结果"},
        ]
        # 1) Single batch word without audio
        idx, conf, reason = solver.solve_listening_choice(opts, ["surpass"], self.glossary)
        self.assertEqual(idx, 0)
        self.assertGreater(conf, 0.8)
        self.assertIn("single_batch", reason)

        # 2) Multi-word batch ambiguous -> need_audio
        idx2, conf2, reason2 = solver.solve_listening_choice(opts, ["surpass", "voice", "pose"], self.glossary)
        self.assertIsNone(idx2)
        self.assertEqual(conf2, 0.0)
        self.assertEqual(reason2, "need_audio")

        # 3) Multi-word batch with closed-set uniqueness
        unique_opts = [
            {"text": "vt. 胜过，超越"},
            {"text": "adj. 虚构的"},
            {"text": "adv. 突然地"},
            {"text": "n. 建筑物"},
        ]
        idx3, conf3, reason3 = solver.solve_listening_choice(unique_opts, ["surpass", "integrate"], self.glossary)
        self.assertEqual(idx3, 0)
        self.assertGreaterEqual(conf3, 0.65)
        self.assertIn("closed_set_unique", reason3)

        # 4) Heard word from ASR (exact and slightly noisy)
        idx4, conf4, reason4 = solver.solve_listening_choice(opts, ["surpass", "voice", "pose"], self.glossary, heard_word="pose")
        self.assertEqual(idx4, 2)
        self.assertIn("audio:pose", reason4)

        idx5, _, reason5 = solver.solve_listening_choice(opts, ["surpass", "voice", "pose"], self.glossary, heard_word="surpas")
        self.assertEqual(idx5, 0)
        self.assertIn("audio:surpass", reason5)

    def test_solve_phrase_order(self) -> None:
        tiles = [
            {"text": "surpass"},
            {"text": "one's"},
            {"text": "integrate"},
            {"text": "expectations"},
        ]
        order, conf, reason = solver.solve_phrase_order(
            "超过某人的预期", tiles, ["surpass"], ["surpass", "integrate"], self.glossary
        )
        self.assertEqual(order, [0, 1, 3])
        self.assertGreater(conf, 0.9)
        self.assertIn("glossary_phrase", reason)

        # Heuristic fallback when phrase is not in glossary
        tiles_heur = [
            {"text": "expectations"},
            {"text": "integrate"},
            {"text": "one's"},
            {"text": "pose"},
        ]
        order_h, conf_h, reason_h = solver.solve_phrase_order(
            "未知中文短语", tiles_heur, ["pose"], ["pose", "integrate"], self.glossary
        )
        self.assertIsNotNone(order_h)
        assert order_h is not None
        self.assertNotIn(1, order_h)  # distractor 'integrate' filtered
        self.assertLess(conf_h, 0.70)
        self.assertEqual(reason_h, "heuristic_collocation")

    def test_solve_fill_blank(self) -> None:
        # Base match via phrase
        ans, conf, _ = solver.solve_fill_blank(
            "sur - - - -", ["one's", "expectations"], "超过某人的预期", ["surpass"], self.glossary
        )
        self.assertEqual(ans, "surpass")
        self.assertGreater(conf, 0.9)

        # Inflected forms: -ed (past cue), -ing, y->ies, irregular, doubled consonant
        ans_ed, _, _ = solver.solve_fill_blank(
            "voi - - -", ["her", "concern"], "表达了她的担忧", ["voice"], self.glossary
        )
        self.assertEqual(ans_ed, "voiced")

        ans_ing, _, _ = solver.solve_fill_blank(
            "po - - - -", ["a", "threat"], "", ["pose"], self.glossary
        )
        self.assertEqual(ans_ing, "posing")

        ans_y, _, _ = solver.solve_fill_blank(
            "ap - - - - -", [], "应用了", ["apply"], self.glossary
        )
        self.assertEqual(ans_y, "applied")

        ans_irr, _, _ = solver.solve_fill_blank(
            "to - -", [], "", ["take"], self.glossary
        )
        self.assertEqual(ans_irr, "took")

        ans_irr2, _, _ = solver.solve_fill_blank(
            "wr - - - - -", [], "", ["write"], self.glossary
        )
        self.assertEqual(ans_irr2, "written")

        ans_dbl, _, _ = solver.solve_fill_blank(
            "pl - - - - -", [], "", ["plan"], self.glossary
        )
        self.assertEqual(ans_dbl, "planned")

        # Underscore mask format
        ans_u, _, _ = solver.solve_fill_blank(
            "c _ n _ e _ n", [], "", ["concern"], self.glossary
        )
        self.assertEqual(ans_u, "concern")

    def test_flat_uinode_classify_page_adapter(self) -> None:
        flat = [
            FakeUINode("Document", automation_id="RootWebArea", value="", idx=0, depth=0, parent_idx=-1, children=[1, 2, 3, 6]),
            FakeUINode("Text", name="选择单词", idx=1, depth=1, parent_idx=0, children=[]),
            FakeUINode("Text", name="至少选取3个单词", idx=2, depth=1, parent_idx=0, children=[]),
            FakeUINode("Group", rect=(10, 100, 120, 150), idx=3, depth=1, parent_idx=0, children=[4, 5]),
            FakeUINode("Text", name="pose", idx=4, depth=2, parent_idx=3, children=[]),
            FakeUINode("Text", name="0", idx=5, depth=2, parent_idx=3, children=[]),
            FakeUINode("Button", name="开始练习", is_enabled=False, rect=(200, 600, 380, 650), idx=6, depth=1, parent_idx=0, children=[]),
        ]
        state = solver.classify_page("https://app.vocabgo.com/student/#/student/topicStudy", flat)
        self.assertEqual(state.kind, solver.SCREEN_WORD_SELECT)
        self.assertEqual(state.page_type, solver.SCREEN_WORD_SELECT)
        self.assertEqual(state.data["min_select"], 3)
        self.assertEqual(state.word_count, 1)
        self.assertEqual(state.words[0]["word"], "pose")
        self.assertEqual(state.words[0]["score"], 0)

    def test_meaning_choice_nested_chromium_div_wrappers(self) -> None:
        # Real Windows uiautomation preserves deep nested Group (<div>) wrappers
        tree = doc(
            grp(
                grp(
                    grp(txt("返回")),
                    grp(
                        grp(txt("His")),
                        grp(txt("diligence")),
                        grp(txt("enabled")),
                        grp(txt("him")),
                        grp(txt("to")),
                        txt("surpass"),
                        grp(txt("all")),
                        grp(txt("his")),
                        grp(txt("classmates.")),
                    ),
                    grp(
                        grp(txt("vt. 帮助，支持"), rect=(50, 400, 400, 460)),
                        grp(txt("vt. 避免"), rect=(50, 480, 400, 540)),
                        grp(txt("vt. 胜过，超越"), rect=(50, 560, 400, 620)),
                        grp(txt("vt. 表示，表达"), rect=(50, 640, 400, 700)),
                    ),
                )
            ),
            value="https://app.vocabgo.com/student/#/student/topicStudy",
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_MEANING_CHOICE)
        self.assertEqual(st.data["target_word"], "surpass")
        self.assertEqual(st.data["words_before"], ["His", "diligence", "enabled", "him", "to"])
        self.assertEqual(st.data["words_after"], ["all", "his", "classmates."])
        self.assertEqual(len(st.data["options"]), 4)
        self.assertEqual(st.data["options"][2]["text"], "vt. 胜过，超越")

    def test_meaning_choice_unknown_word_does_not_blindly_pick_option0(self) -> None:
        empty_glossary = solver.GlossaryStore()
        opts = [
            {"text": "vt. 帮助，支持"},
            {"text": "vt. 避免"},
            {"text": "vt. 胜过，超越"},
            {"text": "vt. 表示，表达"},
        ]
        idx, conf, reason = solver.solve_meaning_choice(
            "surpass",
            ["His", "diligence", "enabled", "him", "to"],
            ["all", "his", "classmates."],
            opts,
            empty_glossary,
        )
        self.assertIsNone(idx)
        self.assertEqual(conf, 0.0)
        self.assertEqual(reason, "word_not_in_glossary")

    def test_meaning_choice_exact_live_wechat_raw_uia_tree(self) -> None:
        # Mirrors exact raw Windows uiautomation hierarchy:
        # #app -> [Group->Group->Text word] (depth 4) vs [Group->Text target] (depth 3)
        # and options: Group(card) -> [Group -> Text opt, Group()]
        sentence_words_before = ["His", "diligence", "and", "intelligence", "enabled", "him", "to"]
        sentence_words_after = ["all", "his", "classmates."]
        children = [
            grp(grp(grp(txt("\ue693")), grp(txt("返回"))), grp(txt("\ue628"))),
        ]
        for w in sentence_words_before:
            children.append(grp(grp(txt(w))))
        children.append(grp(txt("surpass")))
        for w in sentence_words_after:
            children.append(grp(grp(txt(w))))
        children.extend([
            grp(grp(txt("vt. 胜过，超越")), grp(), rect=(50, 400, 850, 480)),
            grp(grp(txt("vt. 形成；构成")), grp(), rect=(50, 500, 850, 580)),
            grp(grp(txt("vt. 遭遇；面临")), grp(), rect=(50, 600, 850, 680)),
            grp(grp(txt("vt. 支持，帮助")), grp(), rect=(50, 700, 850, 780)),
            grp(grp(), grp(FakeUINode("Edit", automation_id="topicInputAncillary"))),
        ])
        tree = doc(
            FakeUINode("Group", automation_id="app", children=children),
            value="https://app.vocabgo.com/student/#/student/topicStudy",
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_MEANING_CHOICE)
        self.assertEqual(st.data["target_word"], "surpass")
        self.assertEqual(st.data["words_before"], sentence_words_before)
        self.assertEqual(st.data["words_after"], sentence_words_after)
        self.assertEqual(len(st.data["options"]), 4)
        self.assertEqual(st.data["options"][0]["rect"], (50, 400, 850, 480))

    def test_word_select_nested_two_level_raw_uia_keeps_scores(self) -> None:
        app_grp = FakeUINode(
            "Group",
            automation_id="app",
            children=[
                grp(txt("返回")),
                txt("选择单词"),
                txt("至少选取3个单词"),
                grp(grp(txt("pose")), grp(txt("10")), rect=(20, 200, 180, 260)),
                grp(grp(txt("voice")), grp(txt("0")), rect=(200, 200, 360, 260)),
                btn("开始练习", enabled=False),
            ],
        )
        st = solver.classify_screen(doc(app_grp))
        self.assertEqual(st.screen_type, solver.SCREEN_WORD_SELECT)
        self.assertEqual(len(st.data["words"]), 2)
        self.assertEqual(st.data["words"][0]["word"], "pose")
        self.assertEqual(st.data["words"][0]["score"], 10)
        self.assertEqual(st.data["words"][1]["word"], "voice")
        self.assertEqual(st.data["words"][1]["score"], 0)

    def test_phrase_order_live_raw_uia_prompt_in_group(self) -> None:
        app_grp = FakeUINode(
            "Group",
            automation_id="app",
            children=[
                grp(grp(grp(txt("\ue693")), grp(txt("返回"))), grp(txt("\ue628"))),
                grp(txt("超过某人的预期"), rect=(200, 300, 600, 350)),
                grp(
                    grp(grp(txt("burn")), rect=(100, 500, 400, 580)),
                    grp(grp(txt("surpass")), rect=(450, 500, 750, 580)),
                    grp(grp(txt("one's")), rect=(100, 600, 400, 680)),
                    grp(grp(txt("expectations")), rect=(450, 600, 750, 680)),
                    grp(grp(txt("\ue64f")), rect=(100, 700, 400, 780)),
                ),
                grp(grp(), grp(FakeUINode("Edit", automation_id="topicInputAncillary"))),
            ],
        )
        st = solver.classify_screen(doc(app_grp))
        self.assertEqual(st.screen_type, solver.SCREEN_PHRASE_ORDER)
        self.assertEqual(st.data["zh_prompt"], "超过某人的预期")
        self.assertEqual([t["text"] for t in st.data["tiles"]], ["burn", "surpass", "one's", "expectations"])
        self.assertEqual(st.data["tiles"][1]["rect"], (450, 500, 750, 580))
        self.assertEqual(st.data["backspace_rect"], (100, 700, 400, 780))
        self.assertIsNotNone(st.data["backspace_idx"])

        flat_tree = doc(
            txt("计算机屏幕"),
            grp(txt("combination"), rect=(100, 500, 400, 580)),
            grp(txt("computer"), rect=(450, 500, 750, 580)),
            grp(txt("\ue64f"), rect=(100, 700, 400, 780)),
        )
        flat_st = solver.classify_screen(flat_tree)
        self.assertEqual(flat_st.screen_type, solver.SCREEN_PHRASE_ORDER)
        self.assertEqual(flat_st.data["backspace_rect"], (100, 700, 400, 780))
        self.assertIsNotNone(flat_st.data["backspace_idx"])

    def test_phrase_order_live_answered_wrong_with_filled_slots(self) -> None:
        st = solver.classify_screen(wrong_phrase_document())
        self.assertEqual(st.screen_type, solver.SCREEN_PHRASE_ORDER)
        self.assertTrue(st.data["answered"])
        self.assertEqual(st.data["filled_words"], ["burn", "one's", "surpass"])
        self.assertEqual([t["text"] for t in st.data["tiles"]], ["burn", "surpass", "one's", "expectations"])
        self.assertEqual(st.data["correct_phrase"], "surpass one's expectations")
        self.assertEqual(st.data["continue_rect"], (486, 1371, 862, 1461))

    def test_pos_fixes_signal_vital_economic_concise(self) -> None:
        pos_sig, _ = solver.infer_sentence_pos(["The", "transmitters", "will", "send", "a"], "signal", ["automatically", "to", "a", "local", "base", "station."])
        self.assertEqual(pos_sig, "n")
        pos_vit, _ = solver.infer_sentence_pos(["be", "of"], "vital", ["importance"])
        self.assertEqual(pos_vit, "adj")
        pos_eco, _ = solver.infer_sentence_pos(["slowdown", "in"], "economic", ["growth"])
        self.assertEqual(pos_eco, "adj")
        pos_con, _ = solver.infer_sentence_pos(["a"], "concise", ["summary"])
        self.assertNotEqual(pos_con, "v")

    def test_executive_subject_beats_adjective_suffix(self) -> None:
        glossary = solver.GlossaryStore()
        glossary.add_study_card("executive", ["n. 管理人员；经理", "a. 管理的；执行的"])
        options = [{"text": text} for text in (
            "n. 参与；投入", "a. 冒犯的；无礼的", "n. 管理人员；经理", "a. 管理的；执行的",
        )]
        idx, _, _ = solver.solve_meaning_choice(
            "executive", ["The", "chief"], ["should", "be", "experienced"], options, glossary,
        )
        self.assertEqual(idx, 2)
        self.assertEqual(solver.infer_sentence_pos(["an"], "executive", ["decision"]), ("adj", 0.72))
        self.assertEqual(solver.infer_sentence_pos(["They", "can"], "signal", ["to", "us"])[0], "v")

    def test_meaning_choice_rejects_same_pos_polysemy_ties(self) -> None:
        g = solver.GlossaryStore()
        g.add_detail("signal", ["n. 信号；暗号", "v. 发信号；示意", "vt. 表明，表示"], [])
        g.add_detail("qualify", ["v. 修饰，限定", "v. （使）有资格；合格"], [])
        g.add_detail("economic", ["adj. 经济（上）的", "adj. 简练的，节约的"], [])

        idx, conf, reason = solver.solve_meaning_choice(
            "signal",
            ["Her", "speech", "may"],
            ["a", "new", "stage."],
            [{"text": "v. 发信号；示意"}, {"text": "vt. 表明，表示"}, {"text": "v. 修饰，限定"}, {"text": "n. 情绪"}],
            g,
        )
        self.assertIsNone(idx)
        self.assertEqual(conf, 0.0)
        self.assertEqual(reason, "ambiguous_polysemy")

        idx_q, _, reason_q = solver.solve_meaning_choice(
            "qualify",
            ["Students", "must"],
            ["for", "the", "final."],
            [{"text": "v. （使）有资格；合格"}, {"text": "vt. 修饰，限定"}, {"text": "n. 情绪"}, {"text": "vt. 倾倒"}],
            g,
        )
        self.assertIsNone(idx_q)
        self.assertEqual(reason_q, "ambiguous_polysemy")

        idx_e, _, reason_e = solver.solve_meaning_choice(
            "economic",
            ["The", "plan", "is"],
            ["for", "small", "teams."],
            [{"text": "a. 经济（上）的"}, {"text": "a. 简练的，节约的"}, {"text": "a. 面部的"}, {"text": "n. 情绪"}],
            g,
        )
        self.assertIsNone(idx_e)
        self.assertEqual(reason_e, "ambiguous_polysemy")

        idx_ok, conf_ok, _ = solver.solve_meaning_choice(
            "signal",
            ["The", "transmitters", "will", "send", "a"],
            ["automatically", "to", "a", "local", "base", "station."],
            [{"text": "n. 联系；连接"}, {"text": "v. 发信号；示意"}, {"text": "n. 暗号；信号"}, {"text": "vt. 表示，表明"}],
            g,
        )
        self.assertEqual(idx_ok, 2)
        self.assertGreaterEqual(conf_ok, 0.70)

    def test_meaning_choice_live_wrong_and_correct_icons_exclude_translation(self) -> None:
        tree = doc(
            grp(txt("The")), grp(txt("transmitters")), grp(txt("will")), grp(txt("send")), grp(txt("a")),
            txt("signal"),
            grp(txt("automatically")), grp(txt("to")), grp(txt("a")), grp(txt("local")), grp(txt("base")), grp(txt("station.")),
            grp(txt("发射台会自动将信号发射到地方基站。")),
            grp(txt("n. 联系；连接"), rect=(157, 463, 945, 560)),
            grp(txt("v. 发信号；示意"), txt("\ue605"), rect=(157, 594, 945, 691)),
            grp(txt("n. 暗号；信号"), txt("\ue608"), rect=(157, 725, 945, 822)),
            grp(txt("vt. 表示，表明"), rect=(157, 856, 945, 953)),
            btn(" 继续"),
        )
        st = solver.classify_screen(tree)
        self.assertEqual(st.screen_type, solver.SCREEN_MEANING_CHOICE)
        self.assertEqual(len(st.data["options"]), 4)
        self.assertTrue(st.data["options"][1]["wrong"])
        self.assertFalse(st.data["options"][1]["checked"])
        self.assertTrue(st.data["options"][2]["checked"])
        self.assertFalse(st.data["options"][2]["wrong"])
        self.assertTrue(st.data["answered"])

    def test_glossary_store_sanitizes_ui_and_youdao_junk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "vocab.json")
            g = solver.GlossaryStore(p)
            g.add_study_card("abound", ["v. 有大量；富于", "查看详细释义 >>", "abound", "美", "[əˈbaʊnd]", "英"])
            g.add_study_card("idioms", ["n. （idiom 的复数）习语，成语"])
            g.data["bad_key_123"] = {"meanings": [{"pos": "n", "zh": "无效"}], "phrases": []}
            g.save()

            reloaded = solver.GlossaryStore(p)
            self.assertIsNone(reloaded.get("idioms"))
            self.assertIsNone(reloaded.get("bad_key_123"))
            self.assertEqual(reloaded.get("abound")["meanings"], [{"pos": "v", "zh": "有大量；富于"}])

    def test_lemmatize_compound_irregular_misunderstood(self) -> None:
        self.assertIn("misunderstand", solver._lemmatize_candidates("misunderstood"))
        self.assertEqual(solver.batch_lemma("misunderstood", ["misunderstand"]), "misunderstand")

    def test_listening_choice_rejects_ambiguous_double_match(self) -> None:
        g = solver.GlossaryStore()
        g.add_detail("signal", ["n. 信号；暗号", "v. 发信号；示意"], [])
        opts = [
            {"text": "n. 信号；暗号"},
            {"text": "v. 发信号；示意"},
            {"text": "n. 情绪"},
            {"text": "adj. 面部的"},
        ]
        idx, conf, reason = solver.solve_listening_choice(opts, ["signal", "mood"], g, heard_word="signal")
        self.assertIsNone(idx)
        self.assertEqual(conf, 0.0)
        self.assertEqual(reason, "audio_ambiguous")

    def test_listening_choice_economic_beats_concise_partial_overlap(self) -> None:
        g = solver.GlossaryStore()
        g.add_detail("economic", ["adj. 经济（上）的", "adj. 简练的，节约的"], [])
        opts = [
            {"text": "a. 罕见的，稀少的"},
            {"text": "a. 悲观的；消极的"},
            {"text": "a. 简练的；简明的"},
            {"text": "a. 经济（上）的"},
        ]
        idx, conf, reason = solver.solve_listening_choice(
            opts,
            ["dump", "economic", "signal", "communicate", "conform", "qualify", "evolution", "disaster"],
            g,
            heard_word="economic",
        )
        self.assertEqual(idx, 3)
        self.assertGreaterEqual(conf, 0.90)
        self.assertEqual(reason, "audio:economic")

    def test_fill_blank_passive_voice_and_s_vs_ed_tie(self) -> None:
        g = solver.GlossaryStore()
        g.add_detail("plague", ["vt. 折磨", "n. 瘟疫"], [])
        ans_zh, conf_zh, _ = solver.solve_fill_blank(
            "pla - - - -", ["be", "by"], "被……折磨", ["plague"], g
        )
        self.assertEqual(ans_zh, "plagued")
        self.assertGreaterEqual(conf_zh, 0.95)

        ans_en, _, _ = solver.solve_fill_blank(
            "pla - - - -", ["be", "by"], "", ["plague"], g
        )
        self.assertEqual(ans_en, "plagued")

        ans_tie, conf_tie, reason_tie = solver.solve_fill_blank(
            "pla - - - -", [], "折磨", ["plague"], g
        )
        self.assertIsNone(ans_tie)
        self.assertEqual(conf_tie, 0.0)
        self.assertEqual(reason_tie, "ambiguous_inflection")

    def test_fill_blank_multi_word_tie_and_collocation_disambiguation(self) -> None:
        g_coll = solver.GlossaryStore()
        g_coll.add_detail("protein", ["n. 蛋白质"], [])
        g_coll.add_detail("provoke", ["vt. 激起，引起"], [])
        g_coll.add_collocations("provoke", ["laughter", "controversy"])
        ans, conf, _ = solver.solve_fill_blank(
            "pro - - - -",
            ["laughter"],
            "引人发笑",
            ["protein", "provoke"],
            g_coll,
        )
        self.assertEqual(ans, "provoke")
        self.assertGreater(conf, 0.90)

        g_no_coll = solver.GlossaryStore()
        ans_tie, conf_tie, reason_tie = solver.solve_fill_blank(
            "pro - - - -",
            ["laughter"],
            "引人发笑",
            ["protein", "provoke"],
            g_no_coll,
        )
        self.assertIsNone(ans_tie)
        self.assertEqual(conf_tie, 0.0)
        self.assertEqual(reason_tie, "ambiguous_word")

        tree1 = doc(
            grp(txt("be")),
            grp(FakeUINode("Edit", automation_id="topicInput", help_text="pla - - - -")),
            grp(txt("by")),
            grp(txt("被……折磨")),
            btn(" 提交"),
        )
        st1 = solver.classify_screen(tree1)
        self.assertEqual(st1.data["sentence"], "be [pla - - - -] by")

        tree2 = doc(
            grp(FakeUINode("Edit", automation_id="topicInput", help_text="pro - - - -")),
            grp(txt("laughter")),
            grp(txt("引人发笑")),
            btn(" 提交"),
        )
        st2 = solver.classify_screen(tree2)
        self.assertEqual(st2.data["sentence"], "[pro - - - -] laughter")

    def test_irregular_verb_arise_excludes_bogus_past_and_solves_arises(self):
        forms = solver._generate_inflections("arise")
        self.assertIn("arises", forms)
        self.assertIn("arose", forms)
        self.assertIn("arisen", forms)
        self.assertNotIn("arised", forms)

        glossary = solver.GlossaryStore()
        ans, conf, reason = solver.solve_fill_blank(
            "ar - - - -",
            ["a", "problem"],
            "出现问题",
            ["arise", "overtake"],
            glossary,
        )
        self.assertEqual(ans, "arises")
        self.assertGreaterEqual(conf, 0.90)
        self.assertEqual(reason, "batch_inflection:arise")

        graded_tree = doc(
            grp(txt("a problem")),
            grp(FakeUINode("Edit", automation_id="topicInput", help_text="ar - - - -", value="arises")),
            grp(txt("出现问题")),
            grp(txt("回答正确")),
            btn(" 提交"),
        )
        graded_st = solver.classify_screen(graded_tree)
        self.assertTrue(graded_st.data["answered"])


def wrong_phrase_document():
    app_grp = FakeUINode(
        "Group",
        automation_id="app",
        children=[
            grp(grp(grp(txt("\ue693")), grp(txt("返回"))), grp(txt("\ue628"))),
            grp(txt("burn"), rect=(145, 315, 344, 394)),
            grp(txt("one's"), rect=(358, 315, 556, 394)),
            grp(txt("surpass"), rect=(570, 315, 769, 394)),
            grp(txt("超过某人的预期"), rect=(63, 435, 851, 493)),
            grp(
                txt("\ue605"),
                txt("回答错误"),
                txt("：surpass one's expectations"),
                rect=(63, 550, 851, 598),
            ),
            grp(
                grp(grp(txt("burn")), grp(grp(txt("\ue647"))), rect=(63, 656, 457, 790)),
                grp(grp(txt("surpass")), grp(grp(txt("\ue647"))), rect=(457, 656, 851, 790)),
                grp(grp(txt("one's")), grp(grp(txt("\ue647"))), rect=(63, 789, 457, 924)),
                grp(grp(txt("expectations")), rect=(457, 789, 851, 924)),
            ),
            grp(
                grp(grp(txt("\ue63a"))),
                grp(btn(" 继续", rect=(486, 1371, 862, 1461))),
                grp(FakeUINode("Edit", automation_id="topicInputAncillary")),
            ),
        ],
    )
    return doc(app_grp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
