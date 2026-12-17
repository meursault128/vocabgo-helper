"""VocabGo Windows native UIA + WASAPI loopback listening automation runner."""

from __future__ import annotations

import argparse
import builtins
import importlib.util
import json
from collections import deque
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import traceback
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Optional
try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]
try:
    import winsound
except ImportError:
    winsound = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import audio_asr
try:
    import export_essence
except ImportError:
    export_essence = None  # type: ignore[assignment]
import llm_fallback
import solver
import wordpacks
import win_uia
from win_uia import InputTargetChanged


def _ensure_utf8_io() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _human_pause(min_delay: float, max_delay: float, scale: float = 1.0) -> None:
    lo = max(0.05, min_delay * scale)
    hi = max(lo, max_delay * scale)
    time.sleep(random.uniform(lo, hi))


def _poll_pause_trigger() -> bool:
    """Detect global F9 hotkey or console P/Space key press without blocking."""
    try:
        if win_uia.poll_pause_hotkey() is True:
            return True
    except Exception:
        pass
    if msvcrt is not None and sys.stdin is not None and sys.stdin.isatty():
        try:
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("p", "P", " "):
                    return True
        except Exception:
            pass
    return False


EXIT_RESTART = 2


class _RestartRequested(Exception):
    """Internal signal to restart run_bot cleanly from any wait checkpoint."""


class _StopRequested(Exception):
    """Internal signal to return to the menu cleanly from any wait checkpoint."""


def _wait_until_resumed() -> str:
    """Hold automation safely until user chooses 'resume', 'restart', or 'quit'."""
    print("\n========================================")
    print("  [已暂停] 不会再操作微信")
    print("  按 空格 / F9 : 继续运行")
    print("  按 R         : 重新启动")
    print("  按 Q         : 返回主菜单")
    print("========================================")
    try:
        win_uia.clear_pause_hotkey()
    except Exception:
        pass
    if msvcrt is not None and sys.stdin is not None and sys.stdin.isatty():
        while True:
            try:
                if win_uia.poll_pause_hotkey() is True:
                    print("[已恢复] 继续运行...\n")
                    return "resume"
            except Exception:
                pass
            try:
                while msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    if ch in ("\r", "\n", " ", "p", "P"):
                        print("[已恢复] 继续运行...\n")
                        return "resume"
                    if ch in ("r", "R"):
                        print("[正在重启] 重新连接窗口并继续...\n")
                        return "restart"
                    if ch in ("q", "Q", "\x03"):
                        print("[已停止] 已返回菜单，词库缓存已保存。")
                        return "quit"
            except Exception:
                break
            time.sleep(0.1)
    while True:
        try:
            raw = input("暂停中 (回车继续 / r 重新启动 / q 返回菜单): ").strip().lower()
        except EOFError:
            return "quit"
        if raw in ("", "p", " "):
            print("[已恢复] 继续运行...\n")
            return "resume"
        if raw == "r":
            print("[正在重启] 重新连接窗口并继续...\n")
            return "restart"
        if raw == "q":
            print("[已停止] 已返回菜单，词库缓存已保存。")
            return "quit"


def _check_pause_checkpoint() -> bool:
    """Pause/restart/quit cleanly whenever user pressed Space/P/F9."""
    if not _poll_pause_trigger():
        return False
    action = _wait_until_resumed()
    if action == "restart":
        raise _RestartRequested()
    if action == "quit" or action is False:
        raise _StopRequested()
    return True


_ORIG_INPUT = builtins.input


def _prompt_choice(prompt: str, valid: set[str], default: str = "") -> str:
    while True:
        try:
            raw = input(prompt).strip().lower()
        except EOFError:
            raise KeyboardInterrupt
        if not raw and default:
            return default
        if raw in valid:
            return raw
        print(f"输入无效，请输入 {', '.join(sorted(valid))} 之一。")


def _read_choice_instant(
    prompt: str,
    valid: set[str],
    default: str = "",
    tty_single_valid: Optional[set[str]] = None,
) -> str:
    """Read a single key immediately on Windows console TTY (no Enter required)."""
    key_set = tty_single_valid if tty_single_valid is not None else valid
    if (
        msvcrt is not None
        and sys.stdin is not None
        and sys.stdin.isatty()
        and builtins.input is _ORIG_INPUT
        and key_set
        and all(len(v) == 1 for v in key_set)
    ):
        print(prompt, end="", flush=True)
        while True:
            ch = msvcrt.getwch()
            if ch == "\x03":
                print("^C")
                raise KeyboardInterrupt
            if ch in ("\r", "\n"):
                if default:
                    print(default)
                    return default
                continue
            low = ch.lower()
            if low in key_set:
                print(low)
                return low
    return _prompt_choice(prompt, valid, default=default)


def _notify_manual_attention() -> None:
    """Emit a gentle system sound without stealing window focus."""
    if winsound is None:
        return
    try:
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:
        pass


def _ai_fallback_notice(llm_client: Optional[llm_fallback.LLMClient]) -> str:
    if llm_client is None:
        return "[人工辅助] 当前未接入 AI，已转人工处理（输入 ai 可直接选平台粘贴 API Key 接入 AI 代答本题）。"
    if llm_client.disabled_reason:
        return f"[AI失败 -> 人工辅助] AI 兜底已停用（{llm_client.disabled_reason}），已转人工处理（输入 ai 可重配 Key）。"
    return "[AI失败 -> 人工辅助] AI 未能确定本题答案，已转人工处理（输入 ai 可切换或重配接口）。"


def _attach_ai_live(base_dir: Path) -> Optional[llm_fallback.LLMClient]:
    if not _configure_llm_interactive(base_dir):
        return None
    cfg = llm_fallback.load_config(base_dir)
    if cfg is None:
        return None
    print("[AI接口] 已即时生效，正在让 AI 自动处理本题...")
    return llm_fallback.LLMClient(cfg)


def _manual_pick_option(
    title: str,
    options: list[dict[str, Any]],
    batch_words: list[str],
    tried_opts: Optional[set[int]] = None,
    extra: str = "",
    allow_ai: bool = False,
    ai_notice: str = "",
) -> Any:
    _notify_manual_attention()
    if ai_notice:
        print(f"\n{ai_notice}")
        print(f"[题面] {title}")
    else:
        print(f"\n[人工辅助] {title}")
    if batch_words:
        print(f"  当前批次词表: {', '.join(batch_words)}")
    if extra:
        print(f"  提示: {extra}")
    for i, opt in enumerate(options, start=1):
        mark = " (已试过)" if tried_opts and (i - 1) in tried_opts else ""
        print(f"  {i}. {opt.get('text', '')}{mark}")
    valid_single = {str(i) for i in range(1, len(options) + 1)} | {"s", "q"}
    valid = set(valid_single)
    if allow_ai:
        valid_single.add("k")
        valid.update({"k", "ai"})
        prompt = "按键选择 [1-4] (按 k 接 AI / s 跳过 / q 退出): "
    else:
        prompt = "按键选择 [1-4] (按 s 跳过 / q 退出): "
    ans = _read_choice_instant(prompt, valid, tty_single_valid=valid_single)
    if ans == "q":
        raise KeyboardInterrupt("用户主动退出")
    if ans in ("ai", "k"):
        return "ai"
    if ans == "s":
        return None
    return int(ans) - 1


def _click_target(
    hwnd: int,
    idx: Optional[int],
    rect: Optional[tuple[int, int, int, int]],
    prefer_bg: bool = True,
) -> str:
    return win_uia.click_node_or_rect(idx, rect, prefer_background=prefer_bg, expected_hwnd=hwnd)


class ActionUnconfirmed(Exception):
    """The UI did not confirm an action. Never assume the answer was wrong."""


def _code_dir() -> Path:
    return Path(__file__).resolve().parent


def _pack_root(code_dir: Optional[Path] = None) -> Path:
    base = code_dir if code_dir is not None else _code_dir()
    return base.parent if base.name.lower() == "env" else base


def _record_failure(reason, history):
    path = _code_dir() / "data" / "last_failure.txt"
    try:
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S} {reason}\n" +
                        "\n".join(history) + "\n", encoding="utf8")
    except OSError:
        pass


def _question_signature(state: solver.ScreenState) -> str:
    st = state.screen_type
    d = state.data
    if st == solver.SCREEN_COLLOCATION:
        return f"CO:{d['word']}:{d.get('needed')}:{d.get('answered')}:{','.join(sorted(d.get('items', ())))}"
    if st in (solver.SCREEN_STUDY_CARD, solver.SCREEN_STUDY_DETAIL):
        return f"{st}:{d.get('word', '')}"
    if st == solver.SCREEN_MEANING_CHOICE:
        return f"MC:{_meaning_context(d)}:{'/'.join(o['text'] for o in d.get('options', []))}"
    if st == solver.SCREEN_LISTENING_CHOICE:
        return f"LC:{'/'.join(o['text'] for o in d.get('options', []))}"
    if st == solver.SCREEN_PHRASE_ORDER:
        return f"PO:{d.get('zh_prompt','')}:{'/'.join(t['text'] for t in d.get('tiles', []))}"
    if st == solver.SCREEN_FILL_BLANK:
        return f"FB:{d.get('mask','')}:{d.get('zh_prompt','')}"
    return st


def _meaning_context(data):
    return (tuple(data.get("words_before", [])), data.get("target_word", ""),
            tuple(data.get("words_after", [])))


_COLLOCATION_STOPWORDS = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "at", "for", "with", "by", "from", "as",
    "into", "onto", "over", "under", "about", "through", "be", "is", "are", "was",
    "were", "been", "do", "does", "did", "have", "has", "had", "sb", "sth", "one's",
    "someone", "something", "somebody", "and", "or", "but",
})


def _choice_ctx_text(words_before: list[str], target_word: str, words_after: list[str]) -> str:
    tw = str(target_word or "").strip()
    if not tw or not (words_before or words_after):
        return ""
    tokens = [str(w).strip() for w in words_before if str(w).strip()]
    tokens.append(f"[{tw}]")
    tokens.extend(str(w).strip() for w in words_after if str(w).strip())
    return re.sub(r"\s+", " ", " ".join(tokens)).strip()


def _collocation_phrase_partners(word: str, entry: dict[str, Any]) -> set[str]:
    target = str(word or "").strip().lower()
    partners: set[str] = set()
    for phrase in (entry or {}).get("phrases", []):
        en = str(phrase.get("en", "")).lower()
        tokens = [re.sub(r"^[^a-z'-]+|[^a-z'-]+$", "", tok) for tok in en.split()]
        tokens = [t for t in tokens if t]
        if target not in tokens:
            continue
        for tok in tokens:
            if tok == target or tok in _COLLOCATION_STOPWORDS or len(tok) <= 1:
                continue
            partners.add(tok)
    return partners


def _save_run_json(path, payload):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
        temp.replace(path)
    except OSError:
        print(f"[记录] 无法保存 {path.name}。")


def _report_batch(path, unit, words, word_rows):
    visible_scores = {row["word"].lower(): row.get("score") for row in word_rows}
    scores = {word: visible_scores.get(word.lower()) for word in dict.fromkeys(words)}
    full = sum(score == 10 for score in scores.values())
    unknown = sum(score is None for score in scores.values())
    details = "，".join(f"{word} {'待核对' if score is None else score}" for word, score in scores.items())
    print(f"[本批成绩] {unit or '当前单元'} {full}/{len(scores)} 词达到 10 分"
          f"{f'，{unknown} 词待核对' if unknown else ''}。{details}")
    _save_run_json(path, {"time": datetime.now().isoformat(timespec="seconds"), "unit": unit,
                         "words_at_10": full, "unverified": unknown, "scores": scores})


def _wait_after_action(
    hwnd: int,
    prev_stype: str,
    prev_sig: str,
    timeout_sec: float = 3.0,
    expect_answered: bool = True,
) -> tuple[bool, Optional[solver.ScreenState]]:
    """Observe only. A delayed response must not trigger a second click."""
    start = time.monotonic()
    last_state: Optional[solver.ScreenState] = None

    while time.monotonic() - start < timeout_sec:
        _check_pause_checkpoint()
        time.sleep(0.14)
        url, nodes = win_uia.get_document_snapshot(hwnd, retries=0)
        if not nodes:
            continue
        st = solver.classify_page(url, nodes)
        last_state = st

        if st.screen_type == solver.SCREEN_UNKNOWN:
            continue
        if st.screen_type != prev_stype:
            return (True, st)
        if expect_answered and st.data.get("answered"):
            return (True, st)
        if _question_signature(st) != prev_sig:
            return (True, st)

    raise ActionUnconfirmed(f"{prev_stype} -> {last_state.screen_type if last_state else 'NO_DOCUMENT'}")


def _click_and_wait_advance(
    hwnd: int,
    idx: Optional[int],
    rect: Optional[tuple[int, int, int, int]],
    prev_stype: str,
    prev_sig: str,
    prefer_bg: bool = True,
    timeout_sec: float = 2.6,
    expect_feedback: bool = False,
) -> None:
    _click_target(hwnd, idx, rect, prefer_bg=prefer_bg)
    _wait_after_action(
        hwnd=hwnd,
        prev_stype=prev_stype,
        prev_sig=prev_sig,
        timeout_sec=timeout_sec,
        expect_answered=expect_feedback,
    )


def _navigate(hwnd, state, idx):
    # Task cards can be outside the viewport. Never click their screen coordinates.
    if idx is None or not win_uia.invoke_node(idx):
        raise ActionUnconfirmed(f"{state.screen_type} NAVIGATION_UNAVAILABLE")
    _wait_after_action(hwnd, state.screen_type, _question_signature(state),
                       timeout_sec=5, expect_answered=False)


def _clear_phrase_slots(
    hwnd: int,
    expected_sig: str,
    prefer_bg: bool,
    cur_state: Optional[solver.ScreenState] = None,
    max_steps: int = 8,
) -> solver.ScreenState:
    """Click the phrase backspace icon until filled_words is empty."""
    st = cur_state if cur_state is not None else solver.classify_page(*win_uia.get_document_snapshot(hwnd, retries=0))
    for _ in range(max_steps):
        if st.screen_type != solver.SCREEN_PHRASE_ORDER or st.data.get("answered") or _question_signature(st) != expected_sig:
            break
        filled = st.data.get("filled_words", [])
        if not filled:
            break
        b_idx = st.data.get("backspace_idx")
        b_rect = st.data.get("backspace_rect")
        if b_idx is None and not b_rect:
            break
        prev_len = len(filled)
        mode = _click_target(hwnd, b_idx, b_rect, prefer_bg=prefer_bg)
        time.sleep(0.08)
        st = solver.classify_page(*win_uia.get_document_snapshot(hwnd, retries=0))
        if (
            mode == "invoke"
            and b_rect
            and st.screen_type == solver.SCREEN_PHRASE_ORDER
            and not st.data.get("answered")
            and _question_signature(st) == expected_sig
            and len(st.data.get("filled_words", [])) >= prev_len
        ):
            win_uia.click_rect(b_rect, restore_cursor=True, expected_hwnd=hwnd)
            time.sleep(0.08)
            st = solver.classify_page(*win_uia.get_document_snapshot(hwnd, retries=0))
    return st


def _click_phrase_tiles(
    hwnd: int,
    order: list[int],
    p_sig: str,
    prefer_bg: bool,
) -> None:
    """Click phrase tiles sequentially with UIA invoke + guarded foreground fallback."""
    for idx in order:
        _check_pause_checkpoint()
        current = solver.classify_page(*win_uia.get_document_snapshot(hwnd))
        if current.data.get("answered") or _question_signature(current) != p_sig:
            break
        prev_filled = len(current.data.get("filled_words", []))
        t_item = current.data["tiles"][idx]
        if not t_item.get("selected"):
            mode = _click_target(hwnd, t_item.get("idx"), t_item.get("rect"), prefer_bg=prefer_bg)
            if mode == "invoke" and t_item.get("rect"):
                time.sleep(0.08)
                u_chk, n_chk = win_uia.get_document_snapshot(hwnd, retries=0)
                s_chk = solver.classify_page(u_chk, n_chk)
                if (
                    s_chk.screen_type == solver.SCREEN_PHRASE_ORDER
                    and not s_chk.data.get("answered")
                    and _question_signature(s_chk) == p_sig
                    and idx < len(s_chk.data.get("tiles", []))
                    and not s_chk.data["tiles"][idx].get("selected")
                    and len(s_chk.data.get("filled_words", [])) == prev_filled
                ):
                    win_uia.click_rect(t_item["rect"], restore_cursor=True, expected_hwnd=hwnd)
            time.sleep(random.uniform(0.08, 0.16))


def _fill_blank_input(
    hwnd: int,
    q_sig: str,
    ans: str,
    input_idx: Optional[int],
    input_rect: Optional[tuple[int, int, int, int]],
    input_value: str,
) -> solver.ScreenState:
    """Write `ans` into the VocabGo fill-blank field and verify read-back."""
    if input_value != ans and not win_uia.set_edit_value(input_idx, ans):
        win_uia.require_foreground(hwnd)
        if input_rect:
            win_uia.click_rect(input_rect, restore_cursor=True, expected_hwnd=hwnd)
            time.sleep(0.18)
        elif input_idx is not None:
            win_uia.focus_node(input_idx)
            time.sleep(0.18)
        if input_value:
            win_uia.select_all_and_clear(hwnd, input_idx)
        win_uia.type_text_sendinput(ans, char_delay=0.035, expected_hwnd=hwnd, node_idx=input_idx)
        time.sleep(0.25)
    fresh = solver.classify_page(*win_uia.get_document_snapshot(hwnd))
    if _question_signature(fresh) != q_sig or fresh.data.get("input_value") != ans:
        raise ActionUnconfirmed("FILL_BLANK VALUE_MISMATCH")
    return fresh


def _handle_word_select(
    hwnd: int,
    state: solver.ScreenState,
    batch_size: int,
    skip_completed: bool,
    min_delay: float,
    max_delay: float,
    prefer_bg: bool,
    on_commit: Optional[Callable[[list[str]], None]] = None,
) -> tuple[list[str], list[str], bool]:
    """Select uncompleted words and click Start. Returns (batch_words, unit_words, finished)."""
    data = state.data
    words_meta: list[dict[str, Any]] = data.get("words", [])
    unit_words = [w["word"] for w in words_meta if w.get("word")]
    min_select = int(data.get("min_select", 1))
    selected_count = int(data.get("selected_count", 0))

    if selected_count > 0 and data.get("clear_btn_rect"):
        print(f"[选词] 检测到已有 {selected_count} 个预选词，先清空后重新选词...")
        _click_target(hwnd, data.get("clear_btn_idx"), data["clear_btn_rect"], prefer_bg=prefer_bg)
        time.sleep(0.45)
        url, nodes = win_uia.get_document_snapshot(hwnd)
        fresh_ws = solver.classify_page(url, nodes)
        if fresh_ws.screen_type == solver.SCREEN_WORD_SELECT:
            data = fresh_ws.data
            words_meta = data.get("words", [])
            selected_count = data.get("selected_count", 0)
        if selected_count:
            raise ActionUnconfirmed("WORD_SELECT CLEAR")

    remaining = sum((item.get("score") or 0) < 10 for item in words_meta)
    if skip_completed and batch_size < remaining < batch_size + min_select:
        batch_size = remaining

    picked = solver.pick_uncompleted_words(
        words_meta,
        batch_size=batch_size,
        min_select=min_select,
        skip_completed=skip_completed,
    )
    if not picked:
        if not words_meta:
            raise ActionUnconfirmed("WORD_SELECT NO_WORDS")
        print("[选词] 没有待选词，返回核对单元进度。")
        return ([], unit_words, True)

    batch_words = [w["word"] for w in picked]
    target_n = len(batch_words)
    if target_n > batch_size:
        print(f"[选词] 页面要求至少选取 {min_select} 个词，本批按页面下限选取 {target_n} 个词。")
    print(f"[选词] 本批选取 {target_n} 个未满分单词: {', '.join(batch_words)}")

    for item in picked:
        _check_pause_checkpoint()
        rect = item.get("rect")
        idx = item.get("idx")
        mode = _click_target(hwnd, idx, rect, prefer_bg=prefer_bg)
        time.sleep(random.uniform(0.08, 0.14))
        if mode == "invoke" and rect:
            # Verify selection count increased; fallback once if InvokePattern didn't toggle Group
            url_c, nodes_c = win_uia.get_document_snapshot(hwnd, retries=0)
            st_c = solver.classify_page(url_c, nodes_c)
            if st_c.screen_type == solver.SCREEN_WORD_SELECT and st_c.data.get("selected_count", 0) == selected_count:
                win_uia.click_rect(rect, restore_cursor=True, expected_hwnd=hwnd)
                time.sleep(0.12)
                url_c, nodes_c = win_uia.get_document_snapshot(hwnd, retries=0)
                st_c = solver.classify_page(url_c, nodes_c)
            if st_c.screen_type == solver.SCREEN_WORD_SELECT:
                selected_count = int(st_c.data.get("selected_count", selected_count + 1))

    time.sleep(0.15)
    url, nodes = win_uia.get_document_snapshot(hwnd)
    fresh = solver.classify_page(url, nodes)
    if fresh.screen_type != solver.SCREEN_WORD_SELECT or fresh.data.get("selected_count") != target_n:
        raise ActionUnconfirmed("WORD_SELECT COUNT")
    if on_commit is not None:
        on_commit(batch_words)
    start_rect = fresh.data.get("start_btn_rect") if fresh.screen_type == solver.SCREEN_WORD_SELECT else data.get("start_btn_rect")
    start_idx = fresh.data.get("start_btn_idx") if fresh.screen_type == solver.SCREEN_WORD_SELECT else data.get("start_btn_idx")
    if start_rect or start_idx is not None:
        _human_pause(min_delay, max_delay, scale=0.6)
        _click_and_wait_advance(
            hwnd=hwnd,
            idx=start_idx,
            rect=start_rect,
            prev_stype=solver.SCREEN_WORD_SELECT,
            prev_sig=solver.SCREEN_WORD_SELECT,
            prefer_bg=prefer_bg,
            timeout_sec=7.0,
        )

    return (batch_words, unit_words, False)


def _handle_listening(
    hwnd: int,
    state: solver.ScreenState,
    batch_words: list[str],
    glossary: solver.GlossaryStore,
    asr_engine: str,
    caps: dict[str, Any],
    tried_opts: set[int],
    prefer_bg: bool,
    retry: bool = True,
) -> Optional[int]:
    data = state.data
    options: list[dict[str, Any]] = data.get("options", [])
    play_rect = data.get("play_rect")
    play_idx = data.get("play_idx")

    # Single-word batch or closed-set unique match needs no audio recording
    if len(batch_words) == 1:
        idx, conf, reason = solver.solve_listening_choice(options, batch_words, glossary, heard_word=None)
        if idx is not None and idx not in tried_opts:
            print(f"[听音选词] 单批词直接匹配 ({reason}, conf={conf:.2f}) -> {options[idx]['text']}")
            return idx

    if batch_words:
        idx, conf, reason = solver.solve_listening_choice(options, batch_words, glossary, heard_word=None)
        if idx is not None and conf >= 0.65 and idx not in tried_opts:
            print(f"[听音选词] 闭集唯一语义匹配 ({reason}, conf={conf:.2f}) -> {options[idx]['text']}")
            return idx

    can_listen = (
        asr_engine != "manual"
        and (play_rect is not None or play_idx is not None)
        and caps.get("loopback", False)
        and (caps.get("sapi_en", False) or (asr_engine in ("auto", "whisper") and caps.get("whisper", False)))
    )

    if can_listen and batch_words:
        matched_cands = [
            bw for bw in batch_words
            if any(solver._score_option_against_word(opt["text"], bw, glossary) >= 0.45 for opt in options)
        ]
        asr_candidates = matched_cands if len(matched_cands) >= 2 else list(batch_words)
        fd, tmp_wav = tempfile.mkstemp(prefix="vocabgo_listen_", suffix=".wav")
        os.close(fd)
        try:
            def _trigger_play() -> None:
                if not retry and play_rect is not None:
                    win_uia.click_rect(play_rect, restore_cursor=True, expected_hwnd=hwnd)
                else:
                    _click_target(hwnd, play_idx, play_rect, prefer_bg=prefer_bg)

            print("[听音选词] 正在点击播放并回环录制系统音频...")
            ok, rms = audio_asr.record_loopback_wav(
                tmp_wav,
                duration_sec=2.4,
                trigger_fn=_trigger_play,
                pre_delay=0.08,
            )
            if ok and rms >= 0.0015:
                heard, asr_conf, eng = audio_asr.recognize_word_from_wav(
                    tmp_wav, asr_candidates, engine=asr_engine
                )
                print(f"[听音选词] 录音 RMS={rms:.4f} | 识别词={heard or '无'} (conf={asr_conf:.2f}, 引擎={eng})")
                if heard and asr_conf >= 0.45:
                    idx, m_conf, reason = solver.solve_listening_choice(
                        options, batch_words, glossary, heard_word=heard
                    )
                    if idx is not None and idx not in tried_opts:
                        print(f"[听音选词] 匹配成功 ({reason}, conf={m_conf:.2f}) -> {options[idx]['text']}")
                        return idx
                if glossary.path and os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) > 0:
                    try:
                        last_listen = Path(glossary.path).with_name("last_listen.wav")
                        last_listen.parent.mkdir(exist_ok=True)
                        last_listen.write_bytes(Path(tmp_wav).read_bytes())
                        print("[听音选词] 未自动识别，已保留录音至 data/last_listen.wav")
                    except OSError:
                        pass
            elif ok:
                print(f"[听音选词] 录音音量过低 (RMS={rms:.5f})，请确认系统未静音、微信有声音输出，且扬声器/耳机为 Windows 默认输出设备。")
            else:
                detail = audio_asr.get_last_loopback_error()
                print(
                    f"[听音选词] 声卡回环录制失败（{detail}），尝试闭集消歧或转人工辅助。"
                    if detail
                    else "[听音选词] 声卡回环录制失败，尝试闭集消歧或转人工辅助。"
                )
        finally:
            if os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except OSError:
                    pass

    # Closed-set uniqueness fallback (e.g. only 1 option belongs to current batch meanings)
    if batch_words:
        idx, conf, reason = solver.solve_listening_choice(options, batch_words, glossary, heard_word=None)
        if idx is not None and conf >= 0.65 and idx not in tried_opts:
            print(f"[听音选词] 闭集唯一语义匹配 ({reason}, conf={conf:.2f}) -> {options[idx]['text']}")
            return idx

    if retry and can_listen and batch_words:
        fresh = solver.classify_page(*win_uia.get_document_snapshot(hwnd))
        if fresh.data.get("answered") or _question_signature(fresh) != _question_signature(state):
            return None
        print("[听音选词] 重新听一次。")
        return _handle_listening(hwnd, fresh, batch_words, glossary, asr_engine, caps,
                                 tried_opts, prefer_bg, retry=False)
    # Interactive replay / manual fallback
    _notify_manual_attention()
    while True:
        if not batch_words:
            print("\n[听音选词] 续做时缺少本批词表，未启动识别。请手动选择或按 q 退出。")
        elif not can_listen:
            print("\n[听音选词] 当前未启用或无法使用听音识别，请手动选择。")
        else:
            print("\n[听音选词] 未确认匹配结果，请查看或重听选择。")
        if batch_words:
            print(f"  当前批次词表: {', '.join(batch_words)}")
        for i, opt in enumerate(options, start=1):
            mark = " (已试过)" if (i - 1) in tried_opts else ""
            print(f"  {i}. {opt.get('text', '')}{mark}")
        valid = {str(i) for i in range(1, len(options) + 1)} | {"r", "s", "q"}
        if can_listen and batch_words:
            valid.add("a")
            prompt_txt = "请输入选项序号 (a 让系统重新听并识别 / r 仅重播音频 / s 跳过等待 / q 退出): "
        else:
            prompt_txt = "请输入选项序号 (r 重播音频 / s 跳过等待 / q 退出): "
        choice = _prompt_choice(prompt_txt, valid)
        if choice == "a":
            fresh = solver.classify_page(*win_uia.get_document_snapshot(hwnd))
            if fresh.data.get("answered") or _question_signature(fresh) != _question_signature(state):
                return None
            return _handle_listening(
                hwnd, fresh, batch_words, glossary, asr_engine, caps, tried_opts, prefer_bg, retry=False
            )
        if choice == "r":
            _click_target(hwnd, play_idx, play_rect, prefer_bg=prefer_bg)
            continue
        if choice == "q":
            raise KeyboardInterrupt("用户主动退出")
        if choice == "s":
            return None
        return int(choice) - 1


def run_bot(
    batch_size: int = 10,
    min_delay: float = 0.25,
    max_delay: float = 0.55,
    asr_engine: str = "auto",
    fetch_detail: bool = True,
    include_completed: bool = False,
    resize: bool = True,
    prefer_bg: bool = True,
    stop_at_next: bool = False,
    use_llm: bool = True,
) -> int:
    """Run the main VocabGo automation loop."""
    win_uia.enable_dpi_awareness()
    if not win_uia.is_uia_available():
        print("[错误] 未安装 uiautomation，请先双击运行 运行.bat 自动配置环境。")
        return 1

    win_info = win_uia.find_vocabgo_window()
    if win_info is None:
        print("[错误] 未找到微信内置浏览器学习窗口。请先在微信电脑版中通过链接打开词达人，并保持窗口开启。")
        return 1

    pid, hwnd, is_min = win_info
    print(f"[启动] 已连接微信内置浏览器窗口 (PID={pid})。")
    if is_min:
        print("[窗口] 检测到窗口处于最小化状态，正在恢复...")
    if resize:
        rect = win_uia.resize_portrait(hwnd, x=100, y=60, width=900, height=1440)
        print(f"[窗口] 已调整为竖屏尺寸 {rect} 并置前（确保所有选项完整显示）。")
    elif is_min:
        win_uia.bring_to_front(hwnd)

    caps = audio_asr.check_audio_capabilities()
    print(
        f"[音频] 回环={'可用' if caps['loopback'] else '不可用'}, "
        f"SAPI英文={'可用' if caps['sapi_en'] else '缺失'}, "
        f"Whisper={'已装' if caps['whisper'] else '未装'}"
    )
    print("[模式] 优先使用后台 UIA 触发点击（不抢鼠标）；仅在必要时瞬间还原鼠标位置点击。")

    code_dir = _code_dir()
    cache_path = str(code_dir / "data" / "vocab_cache.json")
    glossary = solver.GlossaryStore(cache_path)
    print(f"[词库] 本地缓存已加载 ({len(glossary.data)} 词): env/data/vocab_cache.json")

    batch_words: list[str] = []
    batch_file = Path(cache_path).with_name("active_batch.json")
    unit_title = ""
    if batch_file.is_file():
        saved = json.loads(batch_file.read_text(encoding="utf-8-sig"))
        batch_words = saved["words"]
        unit_title = saved["unit"]
        print(f"[续做] {unit_title}，已恢复 {len(batch_words)} 个词。")

    pack_root = _pack_root(code_dir)
    shared_choices: dict[str, list[str]] = {}
    all_packs, pack_file_count = wordpacks.load_all_packs(pack_root)
    if all_packs:
        wordpacks.merge(glossary.data, all_packs)
        shared_choices = wordpacks.extract_choices(all_packs)
        choice_total = sum(len(v) for v in shared_choices.values())
        print(f"[共享词库] 启动预加载 {pack_file_count} 个单元，共 {len(all_packs)} 词（含 {choice_total} 条已核实语境题）。")
    llm_cfg = llm_fallback.load_config(code_dir) if use_llm else None
    llm_client = llm_fallback.LLMClient(llm_cfg) if llm_cfg else None
    if llm_cfg is not None:
        print(f"[AI兜底] 已启用 ({llm_cfg.model} @ {llm_cfg.host})，仅在本地规则拿不准时调用。")
    elif not use_llm:
        print("[AI兜底] 已禁用（--no-llm），难题将转人工输入。")
    else:
        print("[AI兜底] 未配置（遇到陌生/多义难题将转人工输入；配置方法见 README）。")
    loaded_unit = None
    answers_path = batch_file.with_name("confirmed_choices.json")
    confirmed_choices = {}
    try:
        if answers_path.is_file():
            saved_answers = json.loads(answers_path.read_text(encoding="utf-8-sig"))
            if isinstance(saved_answers, dict):
                confirmed_choices = saved_answers
    except (OSError, ValueError):
        print("[记录] 无法读取已核实的语境题，这次将重新判断。")
    pending_choice = None
    saw_practice = False
    practice_types = {solver.SCREEN_MEANING_CHOICE, solver.SCREEN_LISTENING_CHOICE,
                      solver.SCREEN_PHRASE_ORDER, solver.SCREEN_FILL_BLANK, solver.SCREEN_COLLOCATION}

    def update_pack(word, meanings, phrases=None, collocations=None):
        if not word or word.lower() not in {w.lower() for w in batch_words}:
            return
        try:
            fresh = solver.GlossaryStore()
            fresh.add_detail(word, meanings, phrases)
            if collocations:
                fresh.add_collocations(word, collocations)
            wordpacks.export_words(wordpacks.unit_file(pack_root, unit_title), fresh.data, [word])
        except (OSError, ValueError) as exc:
            print(f"[词库] 共享文件未更新：{exc}")

    def save_batch():
        batch_file.parent.mkdir(exist_ok=True)
        temp = batch_file.with_suffix(".tmp")
        temp.write_text(json.dumps({"unit":unit_title, "words":batch_words}), encoding="utf8")
        temp.replace(batch_file)
    unit_words: list[str] = []
    detailed_words: set[str] = set()
    detail_wait_count = 0
    tip_wait_start: Optional[float] = None
    last_question_sig = ""
    tried_options: set[int] = set()
    consecutive_wrong = 0
    last_graded_sig = ""
    unknown_streak = 0
    phrase_attempt_sig = ""

    history = deque(maxlen=16)
    waiting_for_continue = None
    last_detail = None
    detail_since = 0.0
    leaving_unit = False
    expected_unit = None
    completed = set()
    navigation_steps = 0
    picked_pairs = set()
    llm_tried_sigs: set[str] = set()
    llm_co_calls: dict[str, int] = {}
    try:
        win_uia.clear_pause_hotkey()
    except Exception:
        pass
    print("\n[运行中] 随时按 空格 / P / F9 暂停（暂停后可继续或重新启动）；Ctrl+C 退出。\n")
    try:
        while True:
            if _check_pause_checkpoint():
                waiting_for_continue = None
                detail_since = time.monotonic()
                tip_wait_start = None
                unknown_streak = 0
                last_question_sig = ""
                continue
            url, nodes = win_uia.get_document_snapshot(hwnd, retries=2)
            if not nodes:
                unknown_streak += 1
                if unknown_streak > 15:
                    _record_failure("NO_DOCUMENT", history)
                    print("[停止] 连续未能读取到网页文档树，请检查窗口是否被关闭或最小化。")
                    return 1
                time.sleep(0.8)
                continue

            state = solver.classify_page(url, nodes)
            stype = state.screen_type
            data = state.data
            if stype in practice_types:
                saw_practice = True
            if stype not in (solver.SCREEN_TASKS, solver.SCREEN_HOME, solver.SCREEN_PROGRESS,
                             solver.SCREEN_UNKNOWN) and unit_title and loaded_unit != unit_title:
                loaded_unit = unit_title
                try:
                    pack = wordpacks.read_pack(wordpacks.unit_file(pack_root, unit_title))
                    if pack:
                        wordpacks.merge(glossary.data, pack)
                        for c_key, zhs in wordpacks.extract_choices(pack).items():
                            bucket = shared_choices.setdefault(c_key, [])
                            for zh in zhs:
                                if zh not in bucket:
                                    bucket.append(zh)
                        print(f"[共享词库] {unit_title} 已加载 {len(pack)} 词。")
                except (OSError, ValueError) as exc:
                    print(f"[共享词库] 已跳过无法读取的文件：{exc}")

            history.append(f"{stype} nodes={len(nodes)} answered={bool(data.get('answered'))}")
            if stype in (solver.SCREEN_LISTENING_CHOICE, solver.SCREEN_MEANING_CHOICE) and not data.get("answered") and len(data.get("options", [])) > 4:
                if history.count(history[-1]) >= 12:
                    raise ActionUnconfirmed("EXTRA_OPTIONS")
                time.sleep(0.5)
                continue
            if (data.get("answered") and not data.get("continue_rect")
                    and data.get("continue_idx") is None):
                loading_btn = any("加载中" in (getattr(n, "name", "") or "") for n in nodes)
                continue_wait_limit = 20 if loading_btn else 15
                if waiting_for_continue is None:
                    waiting_for_continue = time.monotonic()
                elif time.monotonic() - waiting_for_continue >= continue_wait_limit:
                    raise ActionUnconfirmed(f"{stype} MISSING_CONTINUE")
                _check_pause_checkpoint()
                time.sleep(0.3)
                continue
            waiting_for_continue = None
            if stype == solver.SCREEN_UNKNOWN:
                unknown_streak += 1
                if unknown_streak in (1, 5):
                    short_url = url.split("?")[0] if url else "(empty)"
                    sample = []
                    for n in nodes[:35]:
                        t = (n.name or "").strip()
                        if n.control_type in ("Button", "Edit", "Document") or (t and t.isascii() and len(t) <= 30):
                            sample.append(f"{n.control_type}:{t[:20]}")
                    print(f"[诊断] 未知页面 ({unknown_streak}/15) url={short_url} nodes={len(nodes)} sample={sample[:10]}")
                if unknown_streak > 15:
                    _record_failure("UNKNOWN", history)
                    print("[停止] 连续识别到未知页面状态，为避免误操作已安全停止。")
                    return 1
                time.sleep(0.75)
                continue
            unknown_streak = 0

            if stype != solver.SCREEN_TIP_MODAL:
                tip_wait_start = None
            if stype != solver.SCREEN_STUDY_DETAIL:
                last_detail = None

            if stype in (solver.SCREEN_HOME, solver.SCREEN_TASKS, solver.SCREEN_PROGRESS):
                navigation_steps += 1
                if navigation_steps > 8:
                    raise ActionUnconfirmed("REPEATED_NAVIGATION")
            elif stype != solver.SCREEN_MENU_OVERLAY:
                navigation_steps = 0

            if stype == solver.SCREEN_TASKS:
                if unit_title and any(name == unit_title and rate == 100 for name, rate, _ in data["tasks"]):
                    completed.add(unit_title)
                pending = [item for item in data["tasks"] if item[1] < 100 and item[0] not in completed]
                if not pending:
                    if not data["end"] or any(t[1] < 100 for t in data["tasks"]):
                        raise ActionUnconfirmed("TASK_LIST_INCOMPLETE")
                    print("[完成] 列表中的 B4 学习任务都已达到 100%。")
                    return 0
                expected_unit, percent, idx = next((t for t in pending if t[1] > 0), pending[0])
                print(f"[班级任务] 打开 {expected_unit}，当前进度 {percent}%。")
                if expected_unit != unit_title:
                    batch_words.clear()
                    saw_practice = False
                    pending_choice = None
                    unit_title = expected_unit
                    save_batch()
                unit_words.clear()
                detailed_words.clear()
                last_question_sig = phrase_attempt_sig = ""
                last_detail = None
                leaving_unit = False
                _navigate(hwnd, state, idx)
                continue

            if stype == solver.SCREEN_PROGRESS:
                title, percent = data["title"], data["percent"]
                if title in ("学习任务", "练习", "单词学习", ""):
                    time.sleep(0.4)
                    continue
                if expected_unit and title != expected_unit:
                    raise ActionUnconfirmed("UNEXPECTED_UNIT")
                expected_unit = None
                if unit_title != title:
                    batch_words.clear()
                    saw_practice = False
                    pending_choice = None
                    unit_title = title
                    save_batch()
                if percent == 100:
                    completed.add(title)
                    leaving_unit = True
                    print(f"[完成] {title} 已完成，返回班级任务。")
                    _navigate(hwnd, state, data["back"])
                elif leaving_unit or title in completed:
                    raise ActionUnconfirmed("PROGRESS_NOT_CONFIRMED")
                else:
                    print(f"[继续] {title} 已完成 {percent}%。")
                    if stop_at_next and completed:
                        print(f"[验证] 已自动切换至 {title}，到此停止。")
                        return 0
                    _navigate(hwnd, state, data["resume"] if data["resume"] is not None else data["start"])
                continue

            if stype == solver.SCREEN_HOME:
                if data.get("tasks_idx") is not None:
                    _navigate(hwnd, state, data["tasks_idx"])
                    continue
                c_rect = data.get("continue_task_rect")
                c_idx = data.get("continue_task_idx")
                if c_rect or c_idx is not None:
                    print("[首页] 点击「继续任务」进入学习...")
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=c_idx,
                        rect=c_rect,
                        prev_stype=solver.SCREEN_HOME,
                        prev_sig=solver.SCREEN_HOME,
                        prefer_bg=prefer_bg,
                        timeout_sec=3.0,
                    )
                else:
                    print("[首页] 请在微信窗口中点进需要完成的学习任务...")
                    time.sleep(2.0)
                continue

            if stype == solver.SCREEN_MENU_OVERLAY:
                d_rect = data.get("dismiss_rect")
                d_idx = data.get("dismiss_idx")
                if d_rect or d_idx is not None:
                    print("[浮层] 关闭首次菜单说明浮层...")
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=d_idx,
                        rect=d_rect,
                        prev_stype=solver.SCREEN_MENU_OVERLAY,
                        prev_sig=solver.SCREEN_MENU_OVERLAY,
                        prefer_bg=prefer_bg,
                        timeout_sec=2.0,
                    )
                continue

            if stype == solver.SCREEN_TIP_MODAL:
                if tip_wait_start is None:
                    tip_wait_start = time.time()
                    print(f"[提示] 等待「题型说明」自动消失: {data.get('tip_text', '')}")
                if time.time() - tip_wait_start > 3.6 and (data.get("confirm_rect") or data.get("confirm_idx") is not None):
                    print("[提示] 浮层未自动关闭，点击「确认」...")
                    _click_target(hwnd, data.get("confirm_idx"), data.get("confirm_rect"), prefer_bg=prefer_bg)
                    tip_wait_start = None
                    time.sleep(0.55)
                else:
                    time.sleep(0.60)
                continue

            if stype == solver.SCREEN_WORD_SELECT:
                if saw_practice and batch_words and data.get("words"):
                    _report_batch(batch_file.with_name("last_batch_result.json"), unit_title,
                                  batch_words, data["words"])
                    saw_practice = False
                last_question_sig = ""
                tried_options.clear()
                phrase_attempt_sig = ""
                picked_batch, unit_words, finished = _handle_word_select(
                    hwnd=hwnd,
                    state=state,
                    batch_size=batch_size,
                    skip_completed=not include_completed,
                    min_delay=min_delay,
                    max_delay=max_delay,
                    prefer_bg=prefer_bg,
                    on_commit=lambda words: (batch_words.__setitem__(slice(None), words), save_batch()),
                )
                if finished:
                    if leaving_unit:
                        raise ActionUnconfirmed("REPEATED_WORD_SELECT")
                    leaving_unit = True
                    # The results overlay can still be disappearing after the last fill-in.
                    time.sleep(0.8)
                    url, nodes = win_uia.get_document_snapshot(hwnd)
                    confirmed = solver.classify_page(url, nodes)
                    if confirmed.screen_type != solver.SCREEN_WORD_SELECT:
                        continue
                    words = confirmed.data["words"]
                    if not words or any(w.get("score") != 10 for w in words):
                        raise ActionUnconfirmed("WORD_SELECT UNSTABLE")
                    _navigate(hwnd, confirmed, confirmed.data.get("back"))
                    continue
                batch_words = picked_batch
                save_batch()
                continue

            if stype == solver.SCREEN_STUDY_CARD:
                last_question_sig = ""
                tried_options.clear()
                word = str(data.get("word", "")).strip()
                meanings = data.get("meaning_lines", [])
                if word:
                    glossary.add_study_card(word, meanings)
                    glossary.save()
                    if word not in batch_words:
                        batch_words.append(word)
                        save_batch()
                    update_pack(word, meanings)
                    print(f"[学习] 记录词义: {word} -> {' | '.join(meanings)}")

                if fetch_detail and word and word.lower() not in detailed_words and (data.get("detail_rect") or data.get("detail_idx") is not None):
                    detail_wait_count = 0
                    print(f"[学习] 打开「查看详细释义 >>」抓取多词性与短语: {word}")
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=data.get("detail_idx"),
                        rect=data.get("detail_rect"),
                        prev_stype=solver.SCREEN_STUDY_CARD,
                        prev_sig=_question_signature(state),
                        prefer_bg=prefer_bg,
                        timeout_sec=5.0,
                    )
                    continue

                if data.get("continue_rect") or data.get("continue_idx") is not None:
                    _human_pause(min_delay, max_delay, scale=0.7)
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=data.get("continue_idx"),
                        rect=data.get("continue_rect"),
                        prev_stype=solver.SCREEN_STUDY_CARD,
                        prev_sig=_question_signature(state),
                        prefer_bg=prefer_bg,
                        timeout_sec=5.0,
                    )
                continue

            if stype == solver.SCREEN_STUDY_DETAIL:
                word = str(data.get("word", "")).strip()
                meanings = data.get("meaning_lines", [])
                phrases = data.get("phrases", [])
                if last_detail != word:
                    last_detail = word
                    detail_since = time.monotonic()
                elif time.monotonic() - detail_since >= 8:
                    raise ActionUnconfirmed("STUDY_DETAIL NO_ADVANCE")
                if (data.get("stale") or (not meanings and not phrases)) and detail_wait_count < 6:
                    detail_wait_count += 1
                    time.sleep(0.45)
                    continue
                if not data.get("stale") and word and word.lower() not in detailed_words and (not batch_words or word.lower() in {w.lower() for w in batch_words}):
                    glossary.add_detail(word, meanings, phrases)
                    glossary.save()
                    update_pack(word, meanings, phrases)
                    detailed_words.add(word.lower())
                    print(f"[详页] 已采集 {word}: {len(meanings)} 条词义, {len(phrases)} 条短语")
                if data.get("back_rect") or data.get("back_idx") is not None:
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=data.get("back_idx"),
                        rect=data.get("back_rect"),
                        prev_stype=solver.SCREEN_STUDY_DETAIL,
                        prev_sig=_question_signature(state),
                        prefer_bg=prefer_bg,
                        timeout_sec=5.0,
                    )
                elif data.get("next_rect") or data.get("next_idx") is not None:
                    _click_and_wait_advance(
                        hwnd=hwnd,
                        idx=data.get("next_idx"),
                        rect=data.get("next_rect"),
                        prev_stype=solver.SCREEN_STUDY_DETAIL,
                        prev_sig=_question_signature(state),
                        prefer_bg=prefer_bg,
                        timeout_sec=5.0,
                    )
                else:
                    time.sleep(0.35)
                continue

            if stype == solver.SCREEN_COLLOCATION:
                word = data["word"]
                selected_cards = data.get("selected", [])
                if data["answered"] and selected_cards and word.lower() in {w.lower() for w in batch_words}:
                    added_cols = glossary.add_collocations(word, selected_cards)
                    if added_cols:
                        glossary.save()
                        update_pack(word, [], None, collocations=added_cols)
                        print(f"[搭配学习] 已收录搭配: {word} + {', '.join(added_cols)}")
                if data["answered"]:
                    llm_tried_sigs.discard(f"CO:{word}")
                    llm_co_calls.pop(word, None)
                    _navigate(hwnd, state, data["continue_idx"])
                    picked_pairs.clear()
                    continue
                if data.get("needed", 0) <= 0:
                    time.sleep(0.35)
                    continue
                entry = glossary.get(word) or {}
                explicit_partners = set(entry.get("collocations", []))
                phrase_partners = _collocation_phrase_partners(word, entry)
                needed_n = int(data["needed"])
                explicit_matches = [
                    (label, idx) for label, idx in data["items"].items()
                    if label in explicit_partners and (word, label) not in picked_pairs
                ]
                phrase_matches = [
                    (label, idx) for label, idx in data["items"].items()
                    if label in phrase_partners and label not in explicit_partners and (word, label) not in picked_pairs
                ]
                local_matches = explicit_matches if explicit_matches else phrase_matches
                if local_matches and len(local_matches) <= needed_n:
                    label, idx = local_matches[0]
                    print(f"[搭配] {word} + {label}，还需选 {needed_n} 个")
                    _navigate(hwnd, state, idx)
                    picked_pairs.add((word, label))
                    continue
                matches = explicit_matches or phrase_matches

                avail = list(data["items"].items())
                if not avail:
                    time.sleep(0.35)
                    continue
                pick_indices: Optional[list[int]] = None
                llm_co_key = f"CO:{word}:{','.join(sorted(lbl for lbl, _ in avail))}"
                if llm_client is not None and llm_co_key not in llm_tried_sigs and llm_co_calls.get(word, 0) < 2:
                    llm_tried_sigs.add(llm_co_key)
                    llm_co_calls[word] = llm_co_calls.get(word, 0) + 1
                    llm_picks = llm_client.choose_collocations(
                        word=word,
                        needed=int(data["needed"]),
                        candidates=[lbl for lbl, _ in avail],
                        selected=selected_cards,
                        hints=[lbl for lbl, _ in matches],
                    )
                    if llm_picks:
                        pick_indices = llm_picks
                        chosen_lbls = ", ".join(avail[i][0] for i in pick_indices)
                        print(f"[AI兜底] 搭配多选 ({word}) -> {chosen_lbls}")
                        _human_pause(min_delay, max_delay, scale=0.6)
                    elif llm_client.disabled_reason is None:
                        print("[AI兜底] 搭配多选未返回有效结果，转人工处理。")
                if pick_indices is None:
                    _notify_manual_attention()
                    print(f"\n{_ai_fallback_notice(llm_client)}")
                    print(f"[搭配多选] 请为「{word}」选择 {data['needed']} 个常见搭配（词库暂无完整搭配）：")
                    if matches:
                        print(f"  词库命中提示: {', '.join(lbl for lbl, _ in matches)}")
                    for i, (lbl, _) in enumerate(avail, start=1):
                        print(f"  {i}. {lbl}")
                    try:
                        raw_pick = input("请输入选项序号（可输多个如 2 5，输入 ai 接入/重配 AI，微信点完后直接回车，q 退出）: ").strip().lower()
                    except EOFError:
                        raise KeyboardInterrupt
                    if raw_pick == "q":
                        raise KeyboardInterrupt("用户主动退出")
                    if raw_pick == "ai":
                        new_client = _attach_ai_live(code_dir)
                        if new_client is not None:
                            llm_client = new_client
                            llm_tried_sigs.discard(llm_co_key)
                            llm_co_calls.pop(word, None)
                        continue
                    if not raw_pick:
                        time.sleep(0.4)
                        continue
                    try:
                        pick_indices = [int(x) - 1 for x in raw_pick.replace(",", " ").split()]
                        if not pick_indices or any(i < 0 or i >= len(avail) for i in pick_indices):
                            print("序号超出范围，请重试。")
                            continue
                    except ValueError:
                        print("输入无效，请输入空格分隔的数字序号。")
                        continue
                for pick_i in pick_indices:
                    lbl = avail[pick_i][0]
                    u_cur, n_cur = win_uia.get_document_snapshot(hwnd, retries=0)
                    st_cur = solver.classify_page(u_cur, n_cur)
                    if st_cur.screen_type != solver.SCREEN_COLLOCATION or st_cur.data.get("answered"):
                        break
                    cur_idx = st_cur.data.get("items", {}).get(lbl)
                    if cur_idx is not None:
                        _navigate(hwnd, st_cur, cur_idx)
                        picked_pairs.add((word, lbl))
                continue

            if stype == solver.SCREEN_MEANING_CHOICE:
                if data.get("answered"):
                    g_sig = _question_signature(state)
                    if g_sig != last_graded_sig:
                        last_graded_sig = g_sig
                        opts = data.get("options", [])
                        has_wrong = any(o.get("wrong") for o in opts)
                        checked = [o for o in opts if o.get("checked") and not o.get("wrong") and o.get("text")]
                        right_opt = checked[0] if len(checked) == 1 else None
                        if has_wrong:
                            consecutive_wrong += 1
                            ans_hint = right_opt["text"] if right_opt else "未知"
                            print(f"[结果] 语境选义回答错误（连续错误 {consecutive_wrong}/2）！正确答案: {ans_hint}")
                        elif right_opt:
                            consecutive_wrong = 0
                            print("[结果] 语境选义回答正确")
                        else:
                            print("[结果] 语境选义未读到判题标记")
                        tw = solver.batch_lemma(str(data.get("target_word", "")).strip(), batch_words)
                        if pending_choice and pending_choice[0] == _meaning_context(data):
                            _, question_key, norm_ctx, selected = pending_choice
                            ctx_key = norm_ctx.lower() if norm_ctx else ""
                            if has_wrong:
                                if question_key and question_key in confirmed_choices:
                                    del confirmed_choices[question_key]
                                    _save_run_json(answers_path, confirmed_choices)
                                if ctx_key and ctx_key in shared_choices and selected in shared_choices[ctx_key]:
                                    shared_choices[ctx_key] = [z for z in shared_choices[ctx_key] if z != selected]
                                    if not shared_choices[ctx_key]:
                                        del shared_choices[ctx_key]
                                if norm_ctx and unit_title and tw:
                                    try:
                                        wordpacks.remove_choice(wordpacks.unit_file(pack_root, unit_title), tw, norm_ctx, selected)
                                    except (OSError, ValueError):
                                        pass
                            elif not has_wrong and right_opt and right_opt["text"] == selected:
                                if question_key and confirmed_choices.get(question_key) != selected:
                                    confirmed_choices[question_key] = selected
                                    _save_run_json(answers_path, confirmed_choices)
                                if ctx_key:
                                    bucket = shared_choices.setdefault(ctx_key, [])
                                    if selected not in bucket:
                                        bucket.append(selected)
                                if norm_ctx and unit_title and tw and (not batch_words or tw.lower() in {w.lower() for w in batch_words}):
                                    try:
                                        wordpacks.export_choice(wordpacks.unit_file(pack_root, unit_title), tw, norm_ctx, selected)
                                    except (OSError, ValueError):
                                        pass
                        pending_choice = None
                        if not has_wrong and right_opt and tw and (not batch_words or tw.lower() in {w.lower() for w in batch_words}):
                            glossary.add_study_card(tw, [right_opt["text"]])
                            glossary.save()
                        if consecutive_wrong >= 2:
                            raise ActionUnconfirmed("CONSECUTIVE_WRONG")
                    if data.get("continue_rect") or data.get("continue_idx") is not None:
                        _human_pause(min_delay, max_delay, scale=0.6)
                        _click_and_wait_advance(
                            hwnd=hwnd,
                            idx=data.get("continue_idx"),
                            rect=data.get("continue_rect"),
                            prev_stype=stype,
                            prev_sig=_question_signature(state),
                            prefer_bg=prefer_bg,
                            timeout_sec=2.8,
                        )
                        last_question_sig = ""
                        tried_options.clear()
                    else:
                        time.sleep(0.35)
                    continue

                raw_target_word = str(data.get("target_word", ""))
                words_before = data.get("words_before", [])
                words_after = data.get("words_after", [])
                options = data.get("options", [])
                q_sig = _question_signature(state)
                if q_sig != last_question_sig:
                    last_question_sig = q_sig
                    tried_options.clear()

                # Prefer the current course card over an unrelated dictionary entry for an inflection,
                # while passing raw_target_word to solve_meaning_choice so infer_sentence_pos keeps -ed/-ing/-s cues.
                lemma_word = solver.batch_lemma(raw_target_word, batch_words)
                context = _meaning_context(data)
                variant_choices = sorted(o["text"] for o in options)
                question_key = None
                if unit_title and raw_target_word and (words_before or words_after) and len(set(variant_choices)) > 1:
                    question_key = sha256(json.dumps(
                        [unit_title, context, variant_choices], ensure_ascii=False
                    ).encode("utf8")).hexdigest()
                known_answer = confirmed_choices.get(question_key)
                known_indices = [i for i, o in enumerate(options) if o["text"] == known_answer]
                chosen_idx = known_indices[0] if len(known_indices) == 1 and known_indices[0] not in tried_options else None
                if chosen_idx is not None:
                    print(f"[语境选义] 复用微信已判对的答案：{known_answer}")
                norm_ctx = _choice_ctx_text(words_before, raw_target_word, words_after)
                if chosen_idx is None and norm_ctx:
                    saved_zhs = shared_choices.get(norm_ctx.lower(), [])
                    if saved_zhs:
                        matched = [
                            i for i, o in enumerate(options)
                            if i not in tried_options and o.get("text", "").strip() in saved_zhs
                        ]
                        if len(matched) == 1:
                            chosen_idx = matched[0]
                            print(f"[语境选义] 复用共享题库已核实答案：{options[chosen_idx]['text']}")

                solve_store = glossary
                if chosen_idx is None and lemma_word and glossary.get(lemma_word) is None:
                    online_lines = solver.lookup_word_online(lemma_word)
                    if online_lines:
                        temp_store = solver.GlossaryStore()
                        temp_store.data = {k: v for k, v in glossary.data.items()}
                        temp_store.add_study_card(lemma_word, online_lines)
                        solve_store = temp_store
                        print(f"[词典] 临时查词（不写入本地词库）: {lemma_word} -> {' | '.join(online_lines)}")

                avail_pairs = [(i, o) for i, o in enumerate(options) if i not in tried_options]
                skip_reason = ""
                if chosen_idx is None and avail_pairs:
                    sub_opts = [o for _, o in avail_pairs]
                    sub_idx, conf, reason = solver.solve_meaning_choice(
                        target_word=raw_target_word,
                        words_before=words_before,
                        words_after=words_after,
                        options=sub_opts,
                        glossary=solve_store,
                        unit_words=unit_words,
                    )
                    if sub_idx is not None and conf >= 0.70:
                        chosen_idx = avail_pairs[sub_idx][0]
                        print(f"[语境选义] {raw_target_word} ({reason}, conf={conf:.2f}) -> {options[chosen_idx]['text']}")
                    else:
                        skip_reason = reason

                if chosen_idx is None and avail_pairs and llm_client is not None and f"MC:{q_sig}" not in llm_tried_sigs:
                    llm_tried_sigs.add(f"MC:{q_sig}")
                    sent = " ".join(words_before + [f"[{raw_target_word}]"] + words_after)
                    llm_orig_idx = llm_client.choose_meaning(
                        target_word=raw_target_word,
                        sentence=sent,
                        options=[(i, o["text"]) for i, o in avail_pairs],
                        batch_words=batch_words,
                    )
                    if llm_orig_idx is not None and llm_orig_idx not in tried_options:
                        chosen_idx = llm_orig_idx
                        print(f"[AI兜底] 语境选义: {raw_target_word} -> {options[chosen_idx]['text']}")

                if chosen_idx is None:
                    sent = " ".join(words_before + [f"[{raw_target_word}]"] + words_after)
                    extra_msg = (
                        f"自动判题已跳过（{skip_reason}，避免多义词或低置信度盲猜）"
                        if skip_reason
                        else ""
                    )
                    manual_pick = _manual_pick_option(
                        f"语境选义: {sent}",
                        options,
                        batch_words,
                        tried_opts=tried_options,
                        extra=extra_msg,
                        allow_ai=True,
                        ai_notice=_ai_fallback_notice(llm_client),
                    )
                    if manual_pick == "ai":
                        new_client = _attach_ai_live(code_dir)
                        if new_client is not None:
                            llm_client = new_client
                            llm_tried_sigs.discard(f"MC:{q_sig}")
                            last_question_sig = ""
                        continue
                    if manual_pick is None:
                        time.sleep(0.8)
                        continue
                    chosen_idx = manual_pick

                _human_pause(min_delay, max_delay, scale=0.75)
                opt_item = options[chosen_idx]
                pending_choice = (context, question_key, norm_ctx, opt_item["text"]) if (question_key or norm_ctx) else None
                tried_options.add(chosen_idx)
                _click_target(hwnd, opt_item.get("idx"), opt_item.get("rect"), prefer_bg=prefer_bg)
                _wait_after_action(
                    hwnd=hwnd,
                    prev_stype=stype,
                    prev_sig=q_sig,
                    timeout_sec=9.0,
                    expect_answered=True,
                )
                continue

            if stype == solver.SCREEN_LISTENING_CHOICE:
                if data.get("answered"):
                    revealed = str(data.get("revealed_word") or "").strip()
                    if revealed:
                        print(f"[听音选词] 确认答案词: {revealed}")
                    g_sig = _question_signature(state)
                    if g_sig != last_graded_sig:
                        last_graded_sig = g_sig
                        opts = data.get("options", [])
                        has_wrong = any(o.get("wrong") for o in opts)
                        right_opt = next(
                            (o for o in opts if o.get("checked") and not o.get("wrong") and o.get("text")),
                            None,
                        )
                        if has_wrong:
                            consecutive_wrong += 1
                            ans_hint = right_opt["text"] if right_opt else "未知"
                            print(f"[结果] 听音选词回答错误（连续错误 {consecutive_wrong}/2）！正确答案: {ans_hint}")
                        else:
                            consecutive_wrong = 0
                            print("[结果] 听音选词回答正确")
                        if not has_wrong and right_opt and revealed and (not batch_words or revealed.lower() in {w.lower() for w in batch_words}):
                            glossary.add_study_card(revealed, [right_opt["text"]])
                            glossary.save()
                        if consecutive_wrong >= 2:
                            raise ActionUnconfirmed("CONSECUTIVE_WRONG")
                    if data.get("continue_rect") or data.get("continue_idx") is not None:
                        _human_pause(min_delay, max_delay, scale=0.6)
                        _click_and_wait_advance(
                            hwnd=hwnd,
                            idx=data.get("continue_idx"),
                            rect=data.get("continue_rect"),
                            prev_stype=stype,
                            prev_sig=_question_signature(state),
                            prefer_bg=prefer_bg,
                            timeout_sec=2.8,
                        )
                        last_question_sig = ""
                        tried_options.clear()
                    else:
                        time.sleep(0.35)
                    continue

                options = data.get("options", [])
                q_sig = _question_signature(state)
                if q_sig != last_question_sig:
                    last_question_sig = q_sig
                    tried_options.clear()

                chosen_idx = _handle_listening(
                    hwnd=hwnd,
                    state=state,
                    batch_words=batch_words,
                    glossary=glossary,
                    asr_engine=asr_engine,
                    caps=caps,
                    tried_opts=tried_options,
                    prefer_bg=prefer_bg,
                )
                if chosen_idx is None:
                    time.sleep(0.8)
                    continue

                _human_pause(min_delay, max_delay, scale=0.65)
                fresh = solver.classify_page(*win_uia.get_document_snapshot(hwnd))
                if _question_signature(fresh) != q_sig or fresh.data.get("answered"):
                    continue
                opt_item = fresh.data["options"][chosen_idx]
                tried_options.add(chosen_idx)
                _click_target(hwnd, opt_item.get("idx"), opt_item.get("rect"), prefer_bg=prefer_bg)
                _wait_after_action(
                    hwnd=hwnd,
                    prev_stype=stype,
                    prev_sig=q_sig,
                    timeout_sec=9.0,
                    expect_answered=True,
                )
                continue

            if stype == solver.SCREEN_PHRASE_ORDER:
                if data.get("answered"):
                    cp = str(data.get("correct_phrase") or "").strip()
                    zp = str(data.get("zh_prompt") or "").strip()
                    if cp and zp and data.get("confirmed_correct"):
                        cp_tokens = solver._tokenize_en_phrase(cp)
                        lemmas = {lemma for tok in cp_tokens for lemma in solver._lemmatize_candidates(tok)}
                        owners = {word.lower() for word in batch_words if word.lower() in lemmas}
                        if len(owners) == 1:
                            owner = owners.pop()
                            glossary.add_detail(owner, [], [{"en": cp, "zh": zp}])
                            glossary.save()
                            update_pack(owner, [], [{"en": cp, "zh": zp}])
                            print(f"[短语学习] 已收录短语 ({owner}): {cp} -> {zp}")
                    if data.get("continue_rect") or data.get("continue_idx") is not None:
                        _human_pause(min_delay, max_delay, scale=0.6)
                        _click_and_wait_advance(
                            hwnd=hwnd,
                            idx=data.get("continue_idx"),
                            rect=data.get("continue_rect"),
                            prev_stype=stype,
                            prev_sig=_question_signature(state),
                            prefer_bg=prefer_bg,
                            timeout_sec=2.8,
                        )
                        phrase_attempt_sig = ""
                    else:
                        time.sleep(0.35)
                    continue

                zh_prompt = str(data.get("zh_prompt", ""))
                tiles = data.get("tiles", [])
                p_sig = _question_signature(state)
                order, conf, reason = solver.solve_phrase_order(
                    zh_prompt=zh_prompt,
                    tiles=tiles,
                    batch_words=batch_words,
                    unit_words=unit_words,
                    glossary=glossary,
                )

                if order and conf >= 0.75 and p_sig != phrase_attempt_sig:
                    phrase_attempt_sig = p_sig
                    print(
                        f"[短语排列] {zh_prompt} ({reason}, conf={conf:.2f}) -> "
                        + " ".join(tiles[i]["text"] for i in order)
                    )
                    _human_pause(min_delay, max_delay, scale=0.65)
                else:
                    llm_order: Optional[list[int]] = None
                    if llm_client is not None and p_sig != phrase_attempt_sig and f"PO:{p_sig}" not in llm_tried_sigs:
                        llm_tried_sigs.add(f"PO:{p_sig}")
                        llm_order = llm_client.choose_phrase_order(
                            zh_prompt=zh_prompt,
                            tiles=[t["text"] for t in tiles],
                            batch_words=batch_words,
                        )
                    if llm_order:
                        phrase_attempt_sig = p_sig
                        order = llm_order
                        print(
                            f"[AI兜底] 短语排列: {zh_prompt} -> "
                            + " ".join(tiles[i]["text"] for i in order)
                        )
                        _human_pause(min_delay, max_delay, scale=0.65)
                    else:
                        _notify_manual_attention()
                        print(f"\n{_ai_fallback_notice(llm_client)}")
                        print(f"[短语排列] 中文提示: {zh_prompt}（词库未收录该短语，请手动选择）")
                        for i, t in enumerate(tiles, start=1):
                            print(f"  {i}. {t['text']}")
                        raw_seq = input("请输入词块序号顺序（如 2 3 4，输入 ai 接入/重配 AI，微信手动点完后直接回车）: ").strip()
                        if raw_seq.lower() == "ai":
                            new_client = _attach_ai_live(code_dir)
                            if new_client is not None:
                                llm_client = new_client
                                llm_tried_sigs.discard(f"PO:{p_sig}")
                                phrase_attempt_sig = ""
                            continue
                        if not raw_seq:
                            phrase_attempt_sig = ""
                            continue
                        try:
                            manual_order = [int(x) - 1 for x in raw_seq.replace(",", " ").split()]
                            if not manual_order or any(i < 0 or i >= len(tiles) for i in manual_order):
                                print("序号超出范围，请重试。")
                                continue
                            order = manual_order
                        except ValueError:
                            print("输入格式无效，请输入空格分隔的数字序号。")
                            continue

                existing_filled = data.get("filled_words", [])
                if existing_filled and [tiles[i]["text"] for i in order[:len(existing_filled)]] != existing_filled:
                    print("[短语排列] 检测到页面已有未完成的旧词块，先退格清空...")
                    _clear_phrase_slots(hwnd, p_sig, prefer_bg, cur_state=state)

                _click_phrase_tiles(hwnd, order, p_sig, prefer_bg)
                can_retry_po = (
                    llm_client is not None
                    and (
                        (len(order) < len(tiles) and f"PO_MORE:{p_sig}" not in llm_tried_sigs)
                        or f"PO_RETRY:{p_sig}" not in llm_tried_sigs
                    )
                )
                if not can_retry_po:
                    _wait_after_action(
                        hwnd=hwnd,
                        prev_stype=stype,
                        prev_sig=p_sig,
                        timeout_sec=5.0,
                        expect_answered=True,
                    )
                else:
                    try:
                        _wait_after_action(
                            hwnd=hwnd,
                            prev_stype=stype,
                            prev_sig=p_sig,
                            timeout_sec=1.2,
                            expect_answered=True,
                        )
                    except ActionUnconfirmed:
                        chk = solver.classify_page(*win_uia.get_document_snapshot(hwnd, retries=0))
                        if (
                            chk.screen_type == solver.SCREEN_PHRASE_ORDER
                            and not chk.data.get("answered")
                            and _question_signature(chk) == p_sig
                            and len(chk.data.get("filled_words", [])) == len(order)
                            and len(order) < len(tiles)
                            and f"PO_MORE:{p_sig}" not in llm_tried_sigs
                            and (chk.data.get("backspace_idx") is not None or chk.data.get("backspace_rect") is not None)
                        ):
                            llm_tried_sigs.add(f"PO_MORE:{p_sig}")
                            min_needed = len(order) + 1
                            print(f"[AI兜底] 短语排列空位未填满（已填 {len(order)} 词），退格后按至少 {min_needed} 词重试...")
                            _clear_phrase_slots(hwnd, p_sig, prefer_bg, cur_state=chk)
                            retry_order = llm_client.choose_phrase_order(
                                zh_prompt=zh_prompt,
                                tiles=[t["text"] for t in tiles],
                                batch_words=batch_words,
                                min_words=min_needed,
                            )
                            if not retry_order:
                                raise
                            print(
                                f"[AI兜底] 短语排列重试: {zh_prompt} -> "
                                + " ".join(tiles[i]["text"] for i in retry_order)
                            )
                            _human_pause(min_delay, max_delay, scale=0.5)
                            _click_phrase_tiles(hwnd, retry_order, p_sig, prefer_bg)
                            _wait_after_action(
                                hwnd=hwnd,
                                prev_stype=stype,
                                prev_sig=p_sig,
                                timeout_sec=5.0,
                                expect_answered=True,
                            )
                        elif (
                            chk.screen_type == solver.SCREEN_PHRASE_ORDER
                            and not chk.data.get("answered")
                            and _question_signature(chk) == p_sig
                            and not chk.data.get("filled_words")
                            and f"PO_RETRY:{p_sig}" not in llm_tried_sigs
                        ):
                            llm_tried_sigs.add(f"PO_RETRY:{p_sig}")
                            prev_phrase = " ".join(tiles[i]["text"] for i in order)
                            retry_order = llm_client.choose_phrase_order(
                                zh_prompt=zh_prompt,
                                tiles=[t["text"] for t in tiles],
                                batch_words=batch_words,
                                rejected=[prev_phrase],
                            )
                            if not retry_order or retry_order == order:
                                raise
                            print(
                                f"[AI兜底] 短语排列判错重试 (排除 {prev_phrase}): {zh_prompt} -> "
                                + " ".join(tiles[i]["text"] for i in retry_order)
                            )
                            _human_pause(min_delay, max_delay, scale=0.5)
                            _click_phrase_tiles(hwnd, retry_order, p_sig, prefer_bg)
                            _wait_after_action(
                                hwnd=hwnd,
                                prev_stype=stype,
                                prev_sig=p_sig,
                                timeout_sec=5.0,
                                expect_answered=True,
                            )
                        elif chk.screen_type != solver.SCREEN_PHRASE_ORDER or chk.data.get("answered") or _question_signature(chk) != p_sig:
                            pass
                        else:
                            _wait_after_action(
                                hwnd=hwnd,
                                prev_stype=stype,
                                prev_sig=p_sig,
                                timeout_sec=3.8,
                                expect_answered=True,
                            )
                continue

            if stype == solver.SCREEN_FILL_BLANK:
                if data.get("answered"):
                    if data.get("continue_rect") or data.get("continue_idx") is not None:
                        _human_pause(min_delay, max_delay, scale=0.6)
                        _click_and_wait_advance(
                            hwnd=hwnd,
                            idx=data.get("continue_idx"),
                            rect=data.get("continue_rect"),
                            prev_stype=stype,
                            prev_sig=_question_signature(state),
                            prefer_bg=prefer_bg,
                            timeout_sec=2.8,
                        )
                        last_question_sig = ""
                    else:
                        time.sleep(0.35)
                    continue

                mask = str(data.get("mask", ""))
                ctx = data.get("context_words", [])
                sentence = str(data.get("sentence", ""))
                zh_prompt = str(data.get("zh_prompt", ""))
                input_rect = data.get("input_rect")
                input_idx = data.get("input_idx")
                input_value = str(data.get("input_value", ""))

                q_sig = _question_signature(state)
                ans, conf, reason = solver.solve_fill_blank(
                    mask=mask,
                    context_words=ctx,
                    zh_prompt=zh_prompt,
                    batch_words=batch_words,
                    glossary=glossary,
                )
                if ans is None and q_sig != last_question_sig and llm_client is not None and f"FB:{q_sig}" not in llm_tried_sigs:
                    llm_tried_sigs.add(f"FB:{q_sig}")
                    llm_ans = llm_client.choose_fill_blank(
                        mask=mask,
                        zh_prompt=zh_prompt,
                        context_words=ctx,
                        batch_words=batch_words,
                        sentence=sentence,
                    )
                    mask_re, target_len = solver._compile_mask_regex(mask)
                    if llm_ans and mask_re is not None and len(llm_ans) == target_len and mask_re.match(llm_ans):
                        ans = llm_ans.lower()
                        print(f"[AI兜底] 拼写填空: {mask} -> {ans}")
                        manual_used = True
                    else:
                        if llm_ans is not None:
                            print("[AI兜底] 拼写填空返回结果不符掩码，转人工处理。")
                        manual_used = False
                else:
                    manual_used = False

                if (ans is None and not manual_used) or q_sig == last_question_sig:
                    _notify_manual_attention()
                    print(f"\n{_ai_fallback_notice(llm_client)}")
                    print(f"[拼写填空] 掩码: {mask} | 中文: {zh_prompt} | 上下文: {' '.join(ctx)}")
                    if batch_words:
                        print(f"  当前批次词表: {', '.join(batch_words)}")
                    manual_ans = input("请输入完整拼写单词 (输入 ai 接入或重配 AI / 直接回车跳过): ").strip()
                    if manual_ans.lower() == "ai" and solver._compile_mask_regex(mask)[1] != 2:
                        new_client = _attach_ai_live(code_dir)
                        if new_client is not None:
                            llm_client = new_client
                            llm_tried_sigs.discard(f"FB:{q_sig}")
                            llm_tried_sigs.discard(f"FB_RETRY:{q_sig}")
                            last_question_sig = ""
                        continue
                    if not manual_ans:
                        time.sleep(0.8)
                        continue
                    ans = manual_ans
                elif not manual_used:
                    print(f"[拼写填空] {mask} ({reason}, conf={conf:.2f}) -> {ans}")

                last_question_sig = q_sig
                fresh = _fill_blank_input(hwnd, q_sig, ans, input_idx, input_rect, input_value)
                submit_idx = fresh.data.get("submit_idx")
                submit_rect = fresh.data.get("submit_rect")

                if submit_rect or submit_idx is not None:
                    _human_pause(min_delay, max_delay, scale=0.6)
                    can_retry_fb = llm_client is not None and f"FB_RETRY:{q_sig}" not in llm_tried_sigs
                    if not can_retry_fb:
                        _click_and_wait_advance(
                            hwnd=hwnd,
                            idx=submit_idx,
                            rect=submit_rect,
                            prev_stype=stype,
                            prev_sig=q_sig,
                            prefer_bg=prefer_bg,
                            timeout_sec=9.0,
                            expect_feedback=True,
                        )
                    else:
                        try:
                            _click_and_wait_advance(
                                hwnd=hwnd,
                                idx=submit_idx,
                                rect=submit_rect,
                                prev_stype=stype,
                                prev_sig=q_sig,
                                prefer_bg=prefer_bg,
                                timeout_sec=2.2,
                                expect_feedback=True,
                            )
                        except ActionUnconfirmed:
                            chk = solver.classify_page(*win_uia.get_document_snapshot(hwnd, retries=0))
                            if (
                                chk.screen_type == solver.SCREEN_FILL_BLANK
                                and not chk.data.get("answered")
                                and _question_signature(chk) == q_sig
                                and not str(chk.data.get("input_value", "")).strip()
                            ):
                                llm_tried_sigs.add(f"FB_RETRY:{q_sig}")
                                retry_ans = llm_client.choose_fill_blank(
                                    mask=mask,
                                    zh_prompt=zh_prompt,
                                    context_words=ctx,
                                    batch_words=batch_words,
                                    sentence=sentence,
                                    rejected=[ans],
                                )
                                mask_re, target_len = solver._compile_mask_regex(mask)
                                if (
                                    not retry_ans
                                    or mask_re is None
                                    or len(retry_ans) != target_len
                                    or not mask_re.match(retry_ans)
                                    or retry_ans.lower() == ans.lower()
                                ):
                                    raise
                                retry_ans = retry_ans.lower()
                                print(f"[AI兜底] 拼写填空判错重试: {mask} (排除 {ans}) -> {retry_ans}")
                                _human_pause(min_delay, max_delay, scale=0.5)
                                fresh2 = _fill_blank_input(
                                    hwnd,
                                    q_sig,
                                    retry_ans,
                                    chk.data.get("input_idx"),
                                    chk.data.get("input_rect"),
                                    str(chk.data.get("input_value", "")),
                                )
                                s2_idx = fresh2.data.get("submit_idx")
                                s2_rect = fresh2.data.get("submit_rect")
                                if s2_rect or s2_idx is not None:
                                    _human_pause(min_delay, max_delay, scale=0.6)
                                    _click_and_wait_advance(
                                        hwnd=hwnd,
                                        idx=s2_idx,
                                        rect=s2_rect,
                                        prev_stype=stype,
                                        prev_sig=q_sig,
                                        prefer_bg=prefer_bg,
                                        timeout_sec=9.0,
                                        expect_feedback=True,
                                    )
                            elif chk.screen_type != solver.SCREEN_FILL_BLANK or chk.data.get("answered") or _question_signature(chk) != q_sig:
                                pass
                            else:
                                _wait_after_action(
                                    hwnd=hwnd,
                                    prev_stype=stype,
                                    prev_sig=q_sig,
                                    timeout_sec=12.0,
                                    expect_answered=True,
                                )
                continue

    except _RestartRequested:
        glossary.save()
        return EXIT_RESTART
    except _StopRequested:
        glossary.save()
        return 0
    except InputTargetChanged as error:
        _record_failure(f"INPUT_TARGET_CHANGED {error}", history)
        print("[暂停] 需要操作前台微信，但窗口或输入焦点已变，已停止。")
        return 1
    except ActionUnconfirmed as error:
        _record_failure(f"UNCONFIRMED {error}", history)
        if "NEEDS_REVIEW" in str(error):
            print("[暂停] 这道题需要手动处理，已保留当前页面。请在微信完成这一题后再重新运行。")
        elif "CONSECUTIVE_WRONG" in str(error):
            print("[暂停] 连续答错 2 题，已自动停止并保留现场，避免继续误答。")
        elif "STUDY_DETAIL" in str(error):
            print("[暂停] 这张单词卡没有翻页。请在微信点一次“下一题”或“继续”，再重新启动。")
        elif "MISSING_CONTINUE" in str(error):
            print("[暂停] 等了较久仍未出现「继续」按钮（可能是网络较慢），已停在当前页。请在微信确认页面后再重新运行。")
        else:
            print("[暂停] 页面没有按预期切换，已安全停在当前页。请在微信确认页面状态后再重新运行。")
        if llm_client is None:
            print("[提示] 当前未接入 AI；回到菜单选 2（只需选平台 + 粘贴 API Key）即可接入 AI 辅助，或直接按回车人工继续。")
        else:
            print("[提示] 已接入 AI，但本题 AI 失败或页面未按预期切换，已转人工辅助；请在微信手动完成当前页后按回车继续。")
        return 1
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        where = " > ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames)
        _record_failure(f"{type(error).__name__} {where}", history)
        raise
    except KeyboardInterrupt:
        print("\n[已停止] 收到中断信号，词库缓存已保存，微信窗口保持打开。")
        glossary.save()
        return 0
    finally:
        if llm_client is not None and llm_client.calls > 0:
            print(f"[AI兜底统计] {llm_client.format_stats()}")


def _install_packages_auto(packages: list[str]) -> bool:
    """Install pip packages across domestic mirrors and PyPI with no manual commands."""
    sources: list[tuple[str, list[str]]] = [
        ("清华镜像", ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--trusted-host", "pypi.tuna.tsinghua.edu.cn"]),
        ("阿里云镜像", ["-i", "https://mirrors.aliyun.com/pypi/simple", "--trusted-host", "mirrors.aliyun.com"]),
        ("腾讯云镜像", ["-i", "https://mirrors.cloud.tencent.com/pypi/simple", "--trusted-host", "mirrors.cloud.tencent.com"]),
        ("默认 PyPI 源", []),
    ]
    base_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--prefer-binary",
        "--disable-pip-version-check",
        "--no-input",
        *packages,
    ]
    for label, extra in sources:
        print(f"  正在通过{label}安装 {', '.join(packages)} ...")
        proc = subprocess.run([*base_cmd, *extra], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            print(f"  [安装成功] {', '.join(packages)} 已装好。")
            return True
    print(f"  [安装失败] 未能自动安装 {', '.join(packages)}，请检查网络连接后重试。")
    return False


def _configure_llm_interactive(base_dir: Path) -> bool:
    """Configure an AI API by picking a preset platform and pasting an API Key."""
    print("\n========================================")
    print("  配置 AI 答题接口（选平台 + 粘贴 API Key）")
    print("========================================")
    print("  只需选一个平台编号再粘贴 API Key 即可；配置仅保存在本机，分享给同学时会自动排除。")
    active_cfg = llm_fallback.load_config(base_dir)
    meta = llm_fallback.read_local_meta(base_dir)
    if active_cfg is not None:
        print(f"  当前状态: 已启用 ({active_cfg.model} @ {active_cfg.host})")
    else:
        print("  当前状态: 未配置（遇到陌生/多义难题将转人工辅助）")
    print("  ----------------------------------------")
    presets = llm_fallback.PRESET_PROVIDERS
    for idx, (name, desc, _url, model) in enumerate(presets, start=1):
        print(f"  {idx}. {name}（{desc} | 模型: {model}）")
    custom_num = len(presets) + 1
    clear_num = len(presets) + 2
    print(f"  {custom_num}. 自定义接口（手动填写地址和模型名）")
    print(f"  {clear_num}. 清空已存 Key 并停用 AI")
    print("  0. 返回")

    valid_single = {str(i) for i in range(clear_num + 1)} | {"q"}
    valid = set(valid_single) | {"clear"}
    try:
        choice = _read_choice_instant(
            f"按键选平台 [0-{clear_num}] (回车默认 1 DeepSeek): ",
            valid,
            default="1",
            tty_single_valid=valid_single,
        )
    except KeyboardInterrupt:
        return active_cfg is not None

    if choice in ("0", "q"):
        return active_cfg is not None
    if choice in (str(clear_num), "clear"):
        llm_fallback.clear_local_config(base_dir)
        print("[AI接口] 已清空本机 Key，AI 答题兜底已停用。")
        return False

    if choice == str(custom_num):
        try:
            raw_url = input(f"Base URL [{meta['base_url']}]: ").strip()
        except EOFError:
            return active_cfg is not None
        if raw_url.lower() == "q":
            return active_cfg is not None
        if raw_url.lower() == "clear":
            llm_fallback.clear_local_config(base_dir)
            print("[AI接口] 已清空本机 Key，AI 答题兜底已停用。")
            return False
        new_url = raw_url or meta["base_url"]

        try:
            raw_model = input(f"Model [{meta['model']}]: ").strip()
        except EOFError:
            return active_cfg is not None
        if raw_model.lower() == "q":
            return active_cfg is not None
        new_model = raw_model or meta["model"]
    else:
        name, _desc, new_url, new_model = presets[int(choice) - 1]
        print(f"  已选择: {name}（自动使用模型 {new_model}）")

    try:
        raw_key = input("请粘贴 API Key（粘完直接回车；直接回车保持不变，输入 q 取消）: ").strip()
    except EOFError:
        return active_cfg is not None
    if raw_key.lower() == "q":
        return active_cfg is not None

    api_key_arg: Optional[str] = raw_key if raw_key else None
    if api_key_arg is None and not meta["has_key"]:
        print("[AI接口] 未填入 API Key，AI 答题兜底仍处于未启用状态。")
        return False

    llm_fallback.save_local_config(
        base_dir=base_dir,
        base_url=new_url,
        model=new_model,
        api_key=api_key_arg,
        timeout_sec=meta["timeout_sec"],
    )
    saved_cfg = llm_fallback.load_config(base_dir)
    if saved_cfg is not None:
        print(f"[AI接口] 配置成功！已启用 {saved_cfg.model} @ {saved_cfg.host}（仅保存在本机）。")
        return True
    print("[AI接口] 已保存，但当前未检测到有效 Key，AI 兜底暂未启用。")
    return False


def _check_environment(base_dir: Path, offer_repair: bool = False) -> int:
    """Check Python runtime, dependencies, audio capture, WeChat window, and optional configs."""
    print("\n========================================")
    print("  运行环境检测")
    print("========================================")

    py_ver = sys.version.split()[0]
    py_ok = sys.version_info >= (3, 10)
    in_venv = (sys.prefix != getattr(sys, "base_prefix", sys.prefix))
    venv_tag = "独立虚拟环境 .venv" if in_venv else "系统 Python"
    print(f"  [1/6] Python 版本: {py_ver} ({venv_tag}) -> {'正常' if py_ok else '版本过低，需要 3.10+'}")

    missing_pkgs = [
        pkg for pkg in ("uiautomation", "pyaudiowpatch", "numpy")
        if importlib.util.find_spec(pkg) is None
    ]
    if missing_pkgs:
        print(f"  [2/6] 核心依赖包: 缺少 {', '.join(missing_pkgs)}（可在菜单选 3 一键补装）")
    else:
        print("  [2/6] 核心依赖包: 正常（uiautomation / pyaudiowpatch / numpy 均已安装）")

    audio_caps = audio_asr.check_audio_capabilities()
    loopback_ok = bool(audio_caps.get("loopback"))
    whisper_ok = bool(audio_caps.get("whisper"))
    whisper_model_ok = bool(audio_caps.get("whisper_model", whisper_ok))
    sapi_ok = bool(audio_caps.get("sapi_en"))
    print(f"  [3/6] 听音识别能力:")
    print(f"        - 系统内录 (WASAPI): {'可用' if loopback_ok else '不可用（请确认系统未禁用音频输出设备）'}")
    if whisper_ok and whisper_model_ok:
        whisper_status = "已就绪（已装包 + 离线模型已下载）"
    elif whisper_ok:
        whisper_status = "已装包，但离线语音模型未下载（可在下方一键自动下载）"
    else:
        whisper_status = "未安装（可在下方一键自动补装）"
    print(f"        - 本地离线 Whisper : {whisper_status}")
    print(f"        - Windows 英语语音 : {'可用' if sapi_ok else '不可用'}")

    win_info = win_uia.find_vocabgo_window()
    if win_info is not None:
        _hwnd, _pid, is_minimized = win_info
        if is_minimized:
            print("  [4/6] 微信词达人窗口: 已找到但处于最小化（请还原窗口不要最小化）")
        else:
            print("  [4/6] 微信词达人窗口: 已就绪（可见）")
    else:
        print("  [4/6] 微信词达人窗口: 暂未检测到（开刷前请在电脑版微信打开词达人，不要最小化）")

    ai_cfg = llm_fallback.load_config(base_dir)
    if ai_cfg is not None:
        print(f"  [5/6] AI 答题接口: 已启用 ({ai_cfg.model} @ {ai_cfg.host})")
    else:
        print("  [5/6] AI 答题接口: 未配置（可在菜单选 2 选平台并粘贴 API Key）")

    packs_dir = _pack_root(base_dir) / "共享词库"
    pack_count = len(list(packs_dir.glob("*.json"))) if packs_dir.is_dir() else 0
    print(f"  [6/6] 共享单元词库: 已发现 {pack_count} 个单元词库文件")

    print("----------------------------------------")
    if offer_repair and (missing_pkgs or not whisper_ok or not whisper_model_ok):
        need_names = [
            *missing_pkgs,
            *(["faster-whisper 识别包"] if not whisper_ok else []),
            *(["tiny.en 离线语音模型"] if (not whisper_ok or not whisper_model_ok) else []),
        ]
        try:
            ans = _read_choice_instant(
                f"缺少可自动安装组件（{'、'.join(need_names)}），按 y 立即安装 / 回车跳过: ",
                {"y", "n"},
                default="n",
            )
        except (EOFError, KeyboardInterrupt):
            ans = "n"
        if ans == "y":
            if missing_pkgs:
                _install_packages_auto(["uiautomation>=2.0.29", "pyaudiowpatch>=0.2.12.6", "numpy>=1.24.0"])
            if not whisper_ok:
                _install_packages_auto(["faster-whisper>=1.1.0"])
            audio_asr.prepare_whisper_model(verbose=True)
            return _check_environment(base_dir, offer_repair=False)

    if not py_ok or missing_pkgs:
        print("[结论] 核心运行环境缺失，请再试一键修复或重新运行 运行.bat。")
        return 1
    if not loopback_ok:
        print("[结论] 依赖已安装，但未检测到系统音频内录设备；非听音题可正常做，听音题需手动按键。")
        return 0
    if win_info is None:
        print("[结论] 本地运行环境完全正常！在电脑版微信打开词达人后，选 1 即可开始。")
        return 0
    if win_info[2]:
        print("[结论] 本地运行环境正常！请先还原微信词达人窗口（不要最小化），再选 1 开始。")
        return 0
    print("[结论] 全部环境与微信窗口均已就绪，可直接选 1 开始运行！")
    return 0


def _interactive_menu(default_args: argparse.Namespace) -> int:
    base_dir = _code_dir()
    has_run = False

    def _launch_once() -> int:
        nonlocal has_run
        has_run = True
        while True:
            rc = run_bot(
                batch_size=default_args.batch_size,
                min_delay=default_args.min_delay,
                max_delay=default_args.max_delay,
                asr_engine=default_args.asr_engine,
                fetch_detail=not default_args.no_fetch_detail,
                include_completed=default_args.include_completed,
                resize=not default_args.no_resize,
                prefer_bg=not default_args.foreground_clicks,
                use_llm=not default_args.no_llm,
            )
            if rc != EXIT_RESTART:
                return rc

    if getattr(default_args, "auto_start", False):
        _launch_once()

    while True:
        start_label = "重新启动" if has_run else "开始运行"
        print("\n========================================")
        print("  词达人")
        print("========================================")
        print(f"  1. {start_label}（回车默认）")
        print("  2. 配置 AI 接口")
        print("  3. 检测并修复环境")
        print("  4. 提取考前精华资料（生成手机版 PDF / HTML 与 Anki 词卡）")
        print("  5. 退出")
        choice = _read_choice_instant(
            "按键选择 [1-5] (回车默认 1): ",
            {"1", "2", "3", "4", "5", "r"},
            default="1",
        )

        if choice in ("1", "r"):
            _launch_once()
        elif choice == "2":
            _configure_llm_interactive(base_dir)
        elif choice == "3":
            _check_environment(base_dir, offer_repair=True)
        elif choice == "4":
            _run_export_essence(base_dir)
        elif choice == "5":
            return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VocabGo Windows 原生 UIA 与本地听音辅助工具")
    parser.add_argument("--menu", action="store_true", help="打开中文交互菜单")
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="打开交互菜单模式并立即开始运行，暂停或出错后留在菜单可直接重启",
    )
    parser.add_argument("--check-env", action="store_true", help="检测运行环境与微信窗口后退出")
    parser.add_argument("--export-essence", action="store_true", help="从 共享词库/ 生成手机版考前精华 (PDF/HTML/Anki) 后退出")
    parser.add_argument("--batch-size", type=int, default=10, help="每轮选词数量（默认 10）")
    parser.add_argument("--min-delay", type=float, default=0.25, help="每步操作最小停顿秒数（默认 0.25）")
    parser.add_argument("--max-delay", type=float, default=0.55, help="每步操作最大停顿秒数（默认 0.55）")
    parser.add_argument(
        "--asr-engine",
        choices=["auto", "sapi", "whisper", "manual"],
        default="auto",
        help="听音识别引擎（默认 auto: 优先本地 Whisper，不足时回退 SAPI/人工）",
    )
    parser.add_argument("--no-fetch-detail", action="store_true", help="不在学习卡片点开「查看详细释义 >>」")
    parser.add_argument("--include-completed", action="store_true", help="不跳过已满 10 分的单词（默认跳过）")
    parser.add_argument("--no-resize", action="store_true", help="不自动调整微信窗口竖屏尺寸")
    parser.add_argument("--foreground-clicks", action="store_true", help="强制使用前台鼠标点击（默认优先后台 UIA 触发）")
    parser.add_argument("--no-llm", action="store_true", help="禁用文本 API 兜底（只用本地规则与人工辅助）")
    return parser


def _run_export_essence(base_dir: Path) -> int:
    if export_essence is None:
        print("[精华提取] 当前环境缺少 export_essence.py。")
        return 1
    try:
        stats = export_essence.build_essence_outputs(_pack_root(base_dir))
    except (OSError, ValueError) as exc:
        print(f"[精华提取] 导出失败：{exc}")
        return 1
    print(
        f"[精华提取完成] 共导出 {stats['units']} 个单元 / {stats['total_entries']} 条词条"
        f"（跨词性 {stats['multi_pos']} | 同词性多义 {stats['same_pos_poly']}"
        f" | 搭配 {stats['collocations']} | 短语 {stats['phrases']} | 核实语境 {stats['choices']}）"
    )
    for out_path in stats["files"]:
        print(f"  - {out_path}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    _ensure_utf8_io()
    args = build_arg_parser().parse_args(argv)
    if args.check_env:
        return _check_environment(_code_dir())
    if args.export_essence:
        return _run_export_essence(_code_dir())
    if args.menu:
        return _interactive_menu(args)
    return run_bot(
        batch_size=args.batch_size,
        min_delay=args.min_delay,
        max_delay=args.max_delay,
        asr_engine=args.asr_engine,
        fetch_detail=not args.no_fetch_detail,
        include_completed=args.include_completed,
        resize=not args.no_resize,
        prefer_bg=not args.foreground_clicks,
        stop_at_next=os.environ.get("VOCABGO_STOP_NEXT") == "1",
        use_llm=not args.no_llm,
    )


if __name__ == "__main__":
    raise SystemExit(main())

