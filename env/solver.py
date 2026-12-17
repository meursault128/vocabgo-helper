"""UI state classifier, glossary store, POS disambiguator, and question solvers."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol, runtime_checkable


# Screen type constants
SCREEN_HOME = "HOME"
SCREEN_TASKS = "TASKS"
SCREEN_PROGRESS = "PROGRESS"
SCREEN_MENU_OVERLAY = "MENU_OVERLAY"
SCREEN_TIP_MODAL = "TIP_MODAL"
SCREEN_WORD_SELECT = "WORD_SELECT"
SCREEN_STUDY_DETAIL = "STUDY_DETAIL"
SCREEN_STUDY_CARD = "STUDY_CARD"
SCREEN_LISTENING_CHOICE = "LISTENING_CHOICE"
SCREEN_FILL_BLANK = "FILL_BLANK"
SCREEN_MEANING_CHOICE = "MEANING_CHOICE"
SCREEN_PHRASE_ORDER = "PHRASE_ORDER"
SCREEN_UNKNOWN = "UNKNOWN"
SCREEN_COLLOCATION = "COLLOCATION"

_PUA_CHECKMARKS = {"\ue65b", "\ue647", "\ue608", "\ue69b"}
_PUA_WRONG = {"\ue605"}

_EN_WORD_RE = re.compile(r"^[A-Za-z]+(?:[-'][A-Za-z]+)*$")
_EN_PHRASE_RE = re.compile(r"^[A-Za-z][A-Za-z' -]*$")
_CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")

_POS_ALIAS = {
    "vt": "v",
    "vi": "v",
    "v": "v",
    "aux": "v",
    "n": "n",
    "adj": "adj",
    "a": "adj",
    "adv": "adv",
    "ad": "adv",
    "prep": "prep",
    "conj": "conj",
    "pron": "pron",
    "num": "num",
    "art": "art",
    "int": "int",
}

_POS_PREFIX_RE = re.compile(
    r"^\s*((?:(?:vt|vi|v|n|adj|adv|a|ad|prep|conj|pron|num|art|int|aux)\.?)"
    r"(?:\s*/\s*(?:(?:vt|vi|v|n|adj|adv|a|ad|prep|conj|pron|num|art|int|aux)\.?))*)\s*(.*)$",
    re.IGNORECASE,
)

_POS_SPLIT_RE = re.compile(
    r"(?:^|[；;]\s*)((?:(?:vt|vi|v|n|adj|adv|a|ad|prep|conj|pron|num|art|int|aux)\.)"
    r"(?:\s*/\s*(?:(?:vt|vi|v|n|adj|adv|a|ad|prep|conj|pron|num|art|int|aux)\.))?)",
    re.IGNORECASE,
)

# Contextual POS tagging vocabularies
_MODALS = {
    "can", "could", "may", "might", "must", "will", "would", "shall", "should",
    "can't", "couldn't", "won't", "wouldn't", "shouldn't", "mustn't", "mightn't", "shan't",
}
_AUX_DO = {"do", "does", "did", "don't", "doesn't", "didn't"}
_SUBJECT_PRONOUNS = {"i", "you", "he", "she", "it", "we", "they", "who", "whoever"}
_DETERMINERS = {
    "a", "an", "the", "this", "these", "those", "my", "your", "his", "her",
    "its", "our", "their", "some", "any", "no", "every", "each", "many",
    "much", "several", "few", "little", "another", "such",
}
_PREPOSITIONS = {
    "of", "in", "on", "at", "for", "with", "by", "from", "about", "into",
    "onto", "upon", "without", "within", "during", "against", "as", "despite",
    "toward", "towards", "through", "over", "under", "between", "among",
    "before", "after", "beyond", "via", "except", "besides", "around", "to",
}
_FREQ_ADVERBS = {
    "not", "never", "always", "often", "usually", "sometimes", "seldom",
    "rarely", "frequently", "already", "still", "also", "just", "only",
    "really", "actually", "hardly", "almost",
}
_COPULAS = {
    "be", "is", "am", "are", "was", "were", "been", "being",
    "seem", "seems", "seemed", "appear", "appears", "appeared",
    "become", "becomes", "became", "feel", "feels", "felt",
    "look", "looks", "looked", "remain", "remains", "remained",
    "sound", "sounds", "taste", "smell", "stay", "stays", "grow", "grows",
}
_TO_NOUN_OR_ADJ_PREV = {
    "threat", "key", "damage", "harm", "solution", "approach", "reaction",
    "response", "answer", "secret", "access", "guide", "introduction",
    "barrier", "obstacle", "contribution", "exposure", "commitment",
    "dedication", "devotion", "attention", "alternative", "resistance",
    "opposition", "reference", "regard", "respect", "addition",
    "compared", "due", "prior", "thanks", "according", "available",
    "similar", "harmful", "sensitive", "open", "close", "used",
    "accustomed", "addicted", "related", "equal", "essential", "vital",
    "important", "beneficial", "faithful", "loyal", "immune", "subject",
    "prone", "blind", "deaf", "new", "familiar",
}
_TRANSITIVE_NOUN_TRIGGERS = {
    "gain", "have", "has", "had", "get", "got", "give", "gave",
    "make", "made", "take", "took", "show", "showed", "express", "expressed",
    "voice", "voiced", "pose", "posed", "cause", "caused", "raise", "raised",
}
_COMMON_ADJECTIVES = {
    "great", "major", "serious", "real", "main", "public", "direct", "full",
    "free", "easy", "quick", "high", "low", "strong", "deep", "big", "small",
    "good", "bad", "new", "old", "same", "different", "important", "potential",
    "growing", "immediate", "primary", "personal", "final", "initial",
    "unlimited", "limited", "direct", "indirect", "constant", "sudden",
}
_NP_START_AFTER = _DETERMINERS | {
    "all", "both", "more", "most", "other", "people", "students", "users",
    "data", "information", "money", "time", "work", "life", "us", "me",
    "him", "them", "it", "you", "one", "ones", "something", "anything",
    "everything", "nothing",
}
_VERB_AFTER_SUBJECT = {
    "is", "was", "are", "were", "has", "have", "had", "can", "could",
    "will", "would", "may", "might", "must", "shall", "should", "do",
    "does", "did",
}
_NON_ADV_LY = {"only", "early", "likely", "friendly", "lonely", "lovely", "ugly", "daily", "weekly"}
_NON_VERB_ISE = {
    "concise", "precise", "wise", "otherwise", "likewise", "clockwise",
    "paradise", "premise", "promise", "franchise", "merchandise", "expertise", "treatise",
}

_IRREGULAR_FORMS: dict[str, list[str]] = {
    "be": ["am", "is", "are", "was", "were", "been", "being"],
    "have": ["has", "had", "having"],
    "do": ["does", "did", "done", "doing"],
    "go": ["goes", "went", "gone", "going"],
    "take": ["takes", "took", "taken", "taking"],
    "make": ["makes", "made", "making"],
    "give": ["gives", "gave", "given", "giving"],
    "get": ["gets", "got", "gotten", "getting"],
    "come": ["comes", "came", "coming"],
    "see": ["sees", "saw", "seen", "seeing"],
    "know": ["knows", "knew", "known", "knowing"],
    "think": ["thinks", "thought", "thinking"],
    "find": ["finds", "found", "finding"],
    "hold": ["holds", "held", "holding"],
    "keep": ["keeps", "kept", "keeping"],
    "lead": ["leads", "led", "leading"],
    "leave": ["leaves", "left", "leaving"],
    "lose": ["loses", "lost", "losing"],
    "mean": ["means", "meant", "meaning"],
    "meet": ["meets", "met", "meeting"],
    "pay": ["pays", "paid", "paying"],
    "put": ["puts", "putting"],
    "read": ["reads", "reading"],
    "rise": ["rises", "rose", "risen", "rising"],
    "arise": ["arises", "arose", "arisen", "arising"],
    "overtake": ["overtakes", "overtook", "overtaken", "overtaking"],
    "run": ["runs", "ran", "running"],
    "say": ["says", "said", "saying"],
    "send": ["sends", "sent", "sending"],
    "set": ["sets", "setting"],
    "show": ["shows", "showed", "shown", "showing"],
    "speak": ["speaks", "spoke", "spoken", "speaking"],
    "spend": ["spends", "spent", "spending"],
    "stand": ["stands", "stood", "standing"],
    "strike": ["strikes", "struck", "striking"],
    "tell": ["tells", "told", "telling"],
    "understand": ["understands", "understood", "understanding"],
    "win": ["wins", "won", "winning"],
    "write": ["writes", "wrote", "written", "writing"],
    "break": ["breaks", "broke", "broken", "breaking"],
    "choose": ["chooses", "chose", "chosen", "choosing"],
    "drive": ["drives", "drove", "driven", "driving"],
    "fall": ["falls", "fell", "fallen", "falling"],
    "grow": ["grows", "grew", "grown", "growing"],
}

_FUNCTION_WORDS = {
    "a", "an", "the", "to", "of", "in", "on", "at", "for", "with", "by", "from",
    "one's", "my", "your", "his", "her", "its", "our", "their", "this", "that",
    "and", "or", "as", "into", "over", "up", "out", "down", "off", "all",
}


@runtime_checkable
class UINodeLike(Protocol):
    """Duck-typed UIA node interface compatible with win_uia.UINode."""

    idx: int
    control_type: str
    name: str
    automation_id: str
    value: str
    help_text: str
    is_enabled: bool
    rect: tuple[int, int, int, int] | None
    depth: int
    parent_idx: int | None
    children: list[Any]


@dataclass
class ScreenState:
    """Classified screen result with structured extracted fields."""

    screen_type: str
    data: dict[str, Any] = field(default_factory=dict)
    url: str = ""

    @property
    def kind(self) -> str:
        return self.screen_type

    @property
    def page_type(self) -> str:
        return self.screen_type

    @property
    def words(self) -> Any:
        return self.data.get("words")

    @property
    def word_count(self) -> int | None:
        w = self.data.get("words")
        return len(w) if isinstance(w, (list, tuple, set)) else None


class _TreeNodeAdapter:
    """Lightweight tree wrapper around flat win_uia.UINode rows (integer children)."""

    __slots__ = (
        "idx",
        "control_type",
        "name",
        "automation_id",
        "value",
        "help_text",
        "is_enabled",
        "rect",
        "depth",
        "parent_idx",
        "children",
    )

    def __init__(self, raw: Any) -> None:
        self.idx = getattr(raw, "idx", 0)
        self.control_type = getattr(raw, "control_type", "")
        self.name = getattr(raw, "name", "")
        self.automation_id = getattr(raw, "automation_id", "")
        self.value = getattr(raw, "value", "")
        self.help_text = getattr(raw, "help_text", "")
        self.is_enabled = getattr(raw, "is_enabled", True)
        self.rect = getattr(raw, "rect", None)
        self.depth = getattr(raw, "depth", 0)
        self.parent_idx = getattr(raw, "parent_idx", None)
        self.children: list[Any] = []


def nodes_to_tree(nodes: list[Any], url: str = "") -> Any:
    """Convert flat win_uia.UINode list (children=[int,...]) into a linked tree."""
    if not nodes:
        return None

    # Already a linked node tree if children hold node objects rather than ints
    first_ch = getattr(nodes[0], "children", None)
    if first_ch and not isinstance(first_ch[0], int):
        root = nodes[0]
        if url and not getattr(root, "value", ""):
            try:
                root.value = url
            except Exception:
                pass
        return root

    wrappers: dict[int, _TreeNodeAdapter] = {}
    ordered: list[_TreeNodeAdapter] = []
    for pos, raw in enumerate(nodes):
        node_idx = getattr(raw, "idx", pos)
        w = _TreeNodeAdapter(raw)
        wrappers[node_idx] = w
        ordered.append(w)

    for raw, w in zip(nodes, ordered):
        for ch_idx in getattr(raw, "children", []) or []:
            child_w = wrappers.get(ch_idx)
            if child_w is not None and child_w is not w:
                w.children.append(child_w)

    # Fallback: link by parent_idx if flat children lists were omitted
    if all(not w.children for w in ordered) and len(ordered) > 1:
        for w in ordered[1:]:
            p_idx = w.parent_idx
            if p_idx is not None and p_idx in wrappers and wrappers[p_idx] is not w:
                wrappers[p_idx].children.append(w)

    root = ordered[0]
    if url and not root.value:
        root.value = url
    return root


# ---------------------------------------------------------------------------
# UIA tree utilities
# ---------------------------------------------------------------------------

def _attr(node: Any, name: str, default: Any = "") -> Any:
    val = getattr(node, name, default)
    return default if val is None else val


def _children(node: Any) -> list[Any]:
    ch = getattr(node, "children", None)
    return list(ch) if ch else []


def _iter_nodes(node: Any) -> Iterable[Any]:
    yield node
    for child in _children(node):
        yield from _iter_nodes(child)


def _iter_non_button_nodes(node: Any) -> Iterable[Any]:
    if _attr(node, "control_type") == "Button":
        return
    yield node
    for child in _children(node):
        yield from _iter_non_button_nodes(child)


def _stripped_name(node: Any) -> str:
    return str(_attr(node, "name", "")).strip()


def _is_pua_char(ch: str) -> bool:
    return 0xE000 <= ord(ch) <= 0xF8FF


def _is_pua_only(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    return all(_is_pua_char(c) or c.isspace() for c in s)


def _strip_pua(text: str) -> str:
    return "".join(c for c in text if not _is_pua_char(c)).strip()


def _has_chinese(text: str) -> bool:
    return bool(_CHINESE_RE.search(text))


def _is_strict_ascii_word(text: str) -> bool:
    return bool(_EN_WORD_RE.match(text.strip()))


def _is_english_phrase_text(text: str) -> bool:
    s = text.strip()
    return bool(s and _EN_PHRASE_RE.match(s))


def _find_document(root: Any) -> Any:
    if _attr(root, "automation_id") == "RootWebArea":
        return root
    first_doc = None
    for node in _iter_nodes(root):
        if _attr(node, "automation_id") == "RootWebArea":
            return node
        if first_doc is None and _attr(node, "control_type") == "Document":
            first_doc = node
    return first_doc if first_doc is not None else root


def _build_parent_map(root: Any) -> dict[int, Any]:
    parents: dict[int, Any] = {}
    for node in _iter_nodes(root):
        for child in _children(node):
            parents[id(child)] = node
    return parents


def _find_buttons_by_name(doc: Any, target: str) -> list[Any]:
    out: list[Any] = []
    for n in _iter_nodes(doc):
        if _attr(n, "control_type") != "Button":
            continue
        if _stripped_name(n) == target:
            out.append(n)
            continue
        inner = " ".join(_extract_group_texts(n, include_pua=False)).strip()
        if inner == target:
            out.append(n)
    return out


def _find_texts(doc: Any, include_buttons: bool = False) -> list[Any]:
    it = _iter_nodes(doc) if include_buttons else _iter_non_button_nodes(doc)
    return [n for n in it if _attr(n, "control_type") == "Text"]


def _group_contains_checkmark(group: Any) -> bool:
    for n in _iter_nodes(group):
        if _attr(n, "control_type") == "Text":
            name = _stripped_name(n)
            if any(c in _PUA_CHECKMARKS for c in name):
                return True
    return False


def _group_contains_wrong(group: Any) -> bool:
    for n in _iter_nodes(group):
        if _attr(n, "control_type") == "Text":
            name = _stripped_name(n)
            if any(c in _PUA_WRONG for c in name):
                return True
    return False


def _extract_group_texts(group: Any, include_pua: bool = False) -> list[str]:
    out: list[str] = []
    for n in _iter_non_button_nodes(group):
        if _attr(n, "control_type") == "Text":
            raw = _attr(n, "name", "")
            s = raw.strip() if include_pua else _strip_pua(raw)
            if s:
                out.append(s)
    return out


# ---------------------------------------------------------------------------
# Screen classification & extraction
# ---------------------------------------------------------------------------

def _classify_tip_modal(doc: Any) -> ScreenState | None:
    texts = _find_texts(doc, include_buttons=True)
    tip_header = next((n for n in texts if _stripped_name(n) == "题型说明"), None)
    confirm_btns = _find_buttons_by_name(doc, "确认")
    if tip_header is None or not confirm_btns:
        return None

    confirm_btn = confirm_btns[0]
    parents = _build_parent_map(doc)
    modal_container = parents.get(id(tip_header))
    tip_parts: list[str] = []

    if modal_container is not None and modal_container is not doc:
        for n in _iter_non_button_nodes(modal_container):
            if _attr(n, "control_type") == "Text":
                txt = _strip_pua(_attr(n, "name", ""))
                if txt and txt != "题型说明":
                    tip_parts.append(txt)
    if not tip_parts:
        seen_header = False
        for n in _iter_nodes(doc):
            if n is tip_header:
                seen_header = True
                continue
            if n is confirm_btn:
                break
            if seen_header and _attr(n, "control_type") == "Text":
                txt = _strip_pua(_attr(n, "name", ""))
                if txt and txt != "题型说明":
                    tip_parts.append(txt)

    return ScreenState(
        SCREEN_TIP_MODAL,
        {
            "tip_text": " ".join(tip_parts).strip(),
            "confirm_rect": _attr(confirm_btn, "rect", None),
            "confirm_idx": _attr(confirm_btn, "idx", None),
        },
    )


def _classify_menu_overlay(doc: Any) -> ScreenState | None:
    texts = _find_texts(doc, include_buttons=True)
    names = [_stripped_name(n) for n in texts]
    menu_title = next((n for n in texts if "菜单说明" in _stripped_name(n)), None)
    has_menu_items = any("加入生词本" in s for s in names) and any("跳过当前题型" in s for s in names)
    if menu_title is None and not has_menu_items:
        return None

    anchor = menu_title or next((n for n in texts if "加入生词本" in _stripped_name(n)), None)
    parents = _build_parent_map(doc)
    dismiss_rect = None
    dismiss_idx = None
    cur = anchor
    while cur is not None and cur is not doc:
        p = parents.get(id(cur))
        if p is doc:
            dismiss_rect = _attr(cur, "rect", None)
            dismiss_idx = _attr(cur, "idx", None)
            break
        if p is None:
            break
        if _attr(p, "control_type") == "Group" and dismiss_rect is None:
            dismiss_rect = _attr(p, "rect", None)
            dismiss_idx = _attr(p, "idx", None)
        cur = p
    if dismiss_rect is None and anchor is not None:
        dismiss_rect = _attr(anchor, "rect", None) or _attr(doc, "rect", None)
        dismiss_idx = _attr(anchor, "idx", None)

    return ScreenState(SCREEN_MENU_OVERLAY, {"dismiss_rect": dismiss_rect, "dismiss_idx": dismiss_idx})


def _navigation_node(doc, label):
    parents = _build_parent_map(doc)
    for n in _iter_nodes(doc):
        if _stripped_name(n) == label:
            target = parents.get(id(n), n) if _attr(n, "control_type") == "Text" else n
            row = parents.get(id(target))
            if row is not None:
                row_texts = [_stripped_name(t) for t in _find_texts(row) if _stripped_name(t)]
                if (
                    len(row_texts) == 2
                    and row_texts[1] == label
                    and len(row_texts[0]) == 1
                    and ord(row_texts[0]) >= 0xE000
                ):
                    target = row
            if _attr(target, "is_enabled", True):
                return _attr(target, "idx", None)
    return None


def _classify_units(doc):
    title = _stripped_name(doc)
    if title == "班级任务":
        parents = _build_parent_map(doc)
        tasks = []
        for n in _find_texts(doc):
            name = _stripped_name(n)
            if not re.fullmatch(r"B4 Unit\d+ (?:Reading\d+|Text)", name):
                continue
            row = parents.get(id(n))
            while row is not None:
                labels = [_stripped_name(x) for x in _find_texts(row)]
                if "学习任务" in labels and "进度" in labels:
                    rates = [int(t[:-1]) for t in labels if re.fullmatch(r"\d{1,3}%", t)]
                    if labels.count("学习任务") == 1 and len(rates) == 1 and rates[0] <= 100:
                        tasks.append((name, rates[0], _attr(row, "idx", None)))
                    break
                row = parents.get(id(row))
        if tasks:
            return ScreenState(SCREEN_TASKS, {"tasks": tasks,
                "end": any(_stripped_name(x) == "没有更多数据了" for x in _find_texts(doc))})
        return None
    labels = [_stripped_name(x) for x in _find_texts(doc)]
    if "单元进度" not in labels:
        return None
    pos = labels.index("单元进度")
    rate = re.search(r"(\d{1,3})%$", "".join(labels[max(0, pos-2):pos]))
    if not rate:
        return None
    start = _navigation_node(doc, "开始选词")
    return ScreenState(SCREEN_PROGRESS, {"title": title, "percent": int(rate[1]),
        "back": _navigation_node(doc, "返回"),
        "resume": _navigation_node(doc, "继续练习"),
        "start": start if start is not None else _navigation_node(doc, "开始练习")})


def _classify_home(doc: Any) -> ScreenState | None:
    doc_val = str(_attr(doc, "value", ""))
    continue_btns = _find_buttons_by_name(doc, "继续任务")
    continue_node = continue_btns[0] if continue_btns else None
    if continue_node is None:
        for n in _iter_nodes(doc):
            if _stripped_name(n) == "继续任务":
                continue_node = n
                break
    if "#/student/home" not in doc_val and continue_node is None:
        return None

    return ScreenState(
        SCREEN_HOME,
        {
            "continue_task_rect": _attr(continue_node, "rect", None) if continue_node else None,
            "continue_task_idx": _attr(continue_node, "idx", None) if continue_node else None,
            "tasks_idx": _navigation_node(doc, "班级任务"),
        },
    )


def _classify_word_select(doc: Any) -> ScreenState | None:
    texts = _find_texts(doc, include_buttons=False)
    has_title = any(_stripped_name(n) == "选择单词" for n in texts)
    if not has_title:
        return None

    start_btns = _find_buttons_by_name(doc, "开始练习")
    start_btn = start_btns[0] if start_btns else None
    all_nodes = list(_iter_nodes(doc))
    ancillary_idx = next(
        (i for i, n in enumerate(all_nodes) if _attr(n, "automation_id") == "topicInputAncillary"),
        None,
    )

    if start_btn is None:
        # After selecting words, button name may become "" before topicInputAncillary
        candidate_btns = []
        limit = ancillary_idx if ancillary_idx is not None else len(all_nodes)
        for i in range(limit):
            n = all_nodes[i]
            if _attr(n, "control_type") == "Button" and _stripped_name(n) == "":
                candidate_btns.append(n)
        if candidate_btns:
            start_btn = candidate_btns[-1]
        else:
            # Also check any empty-named button in bottom-right region
            for n in all_nodes:
                if _attr(n, "control_type") == "Button" and _stripped_name(n) == "":
                    start_btn = n

    if start_btn is None and ancillary_idx is None:
        return None

    min_select = 1
    recommended = 1
    selected_count = 0
    for n in texts:
        s = _stripped_name(n)
        m_min = re.search(r"至少选取(\d+)个单词", s)
        if m_min:
            min_select = int(m_min.group(1))
        m_rec = re.search(r"推荐[：:]\s*(\d+)", s)
        if m_rec:
            recommended = int(m_rec.group(1))
        m_sel = re.search(r"已选[：:]\s*(\d+)", s)
        if m_sel:
            selected_count = int(m_sel.group(1))

    excluded_labels = {"返回", "部分完成", "全部完成"}
    words: list[dict[str, Any]] = []
    seen_word_ids: set[int] = set()

    def _collect_word_groups(groups: Iterable[Any]) -> None:
        for grp in groups:
            if _attr(grp, "control_type") != "Group":
                continue
            if _attr(grp, "automation_id") == "app":
                continue
            if id(grp) in seen_word_ids:
                continue
            direct_texts = [c for c in _children(grp) if _attr(c, "control_type") == "Text"]
            if 1 <= len(direct_texts) <= 2:
                texts_to_use = [_stripped_name(t) for t in direct_texts]
            else:
                # Raw Chromium trees may wrap word and score in sibling sub-Groups inside one card Group
                child_groups = [c for c in _children(grp) if _attr(c, "control_type") == "Group"]
                if not child_groups:
                    continue
                if any(_children(cg) and any(_attr(gc, "control_type") == "Group" for gc in _children(cg)) for cg in child_groups):
                    continue
                texts_to_use = _extract_group_texts(grp, include_pua=False)
                if not (1 <= len(texts_to_use) <= 2):
                    continue
            w_text = texts_to_use[0]
            if not w_text or w_text in excluded_labels or not _is_english_phrase_text(w_text):
                continue
            score: int | float | None = None
            if len(texts_to_use) == 2:
                s_text = texts_to_use[1]
                if re.fullmatch(r"\d+(?:\.\d+)?", s_text):
                    score = float(s_text) if "." in s_text else int(s_text)
                else:
                    continue
            # Mark grp and its descendant Groups as visited so inner word Group isn't duplicated
            for sub in _iter_non_button_nodes(grp):
                seen_word_ids.add(id(sub))
            words.append(
                {
                    "word": w_text,
                    "score": score,
                    "rect": _attr(grp, "rect", None),
                    "idx": _attr(grp, "idx", None),
                }
            )

    _collect_word_groups(_children(doc))
    if not words:
        _collect_word_groups(_iter_non_button_nodes(doc))

    clear_btns = _find_buttons_by_name(doc, "清空")
    clear_rect = _attr(clear_btns[0], "rect", None) if clear_btns else None
    clear_idx = _attr(clear_btns[0], "idx", None) if clear_btns else None

    return ScreenState(
        SCREEN_WORD_SELECT,
        {
            "min_select": min_select,
            "back": _navigation_node(doc, "返回"),
            "recommended": recommended,
            "selected_count": selected_count,
            "words": words,
            "start_btn_rect": _attr(start_btn, "rect", None) if start_btn else None,
            "start_btn_idx": _attr(start_btn, "idx", None) if start_btn else None,
            "start_btn_enabled": bool(_attr(start_btn, "is_enabled", False)) if start_btn else False,
            "clear_btn_rect": clear_rect,
            "clear_btn_idx": clear_idx,
        },
    )


def _join_english_chunks(chunks: list[str]) -> str:
    res = ""
    for ch in chunks:
        if not ch:
            continue
        if not res:
            res = ch
        elif res[-1].isspace() or ch[0].isspace() or ch[0] in ",.;:!?')]}":
            res += ch
        else:
            res += " " + ch
    return re.sub(r"\s+", " ", res).strip()


def _classify_study_detail(doc: Any) -> ScreenState | None:
    back_btns = _find_buttons_by_name(doc, "返回")
    next_btns = _find_buttons_by_name(doc, "下一题")
    if not next_btns and not back_btns:
        next_btns = _find_buttons_by_name(doc, "继续")
    texts = _find_texts(doc, include_buttons=False)
    text_names = [_stripped_name(n) for n in texts]
    has_detail_sections = ("用法" in text_names or "例句" in text_names) and "词义" in text_names
    if not ((back_btns and next_btns) or has_detail_sections):
        return None

    card_word = ""
    scan_texts = texts
    if "查看详细释义 >>" in text_names:
        split_idx = text_names.index("查看详细释义 >>")
        for n in texts[:split_idx]:
            c = _strip_pua(_attr(n, "name", ""))
            if c and _is_strict_ascii_word(c) and c not in {"US", "UK"}:
                card_word = c
                break
        scan_texts = texts[split_idx + 1:]

    word = ""
    meaning_lines: list[str] = []
    phrases: list[dict[str, str]] = []

    section: str | None = None
    en_buf: list[str] = []

    for n in scan_texts:
        raw = _attr(n, "name", "")
        if _is_pua_only(raw):
            continue
        clean = _strip_pua(raw)
        if not clean:
            continue
        if clean == "词义":
            section = "meaning"
            continue
        if clean == "用法":
            section = "usage"
            en_buf = []
            continue
        if clean == "例句":
            section = "example"
            en_buf = []
            continue

        if section is None:
            if _is_strict_ascii_word(clean) and clean not in {"US", "UK"}:
                word = clean
        elif section == "meaning":
            if clean in {"返回", "下一题"}:
                continue
            meaning_lines.append(clean)
        elif section == "usage":
            if clean in {"返回", "下一题"}:
                continue
            if _has_chinese(clean):
                if en_buf:
                    phrases.append({"en": _join_english_chunks(en_buf), "zh": clean})
                    en_buf = []
            else:
                # Preserve leading space if present in raw UIA chunk
                chunk = "".join(c for c in raw if not _is_pua_char(c))
                if chunk.strip():
                    en_buf.append(chunk)

    stale = bool(card_word and word and word.lower() != card_word.lower())
    if stale:
        meaning_lines = []
        phrases = []

    return ScreenState(
        SCREEN_STUDY_DETAIL,
        {
            "word": word,
            "stale": stale,
            "meaning_lines": meaning_lines,
            "phrases": phrases,
            "back_rect": _attr(back_btns[0], "rect", None) if back_btns else None,
            "back_idx": _attr(back_btns[0], "idx", None) if back_btns else None,
            "next_rect": _attr(next_btns[0], "rect", None) if next_btns else None,
            "next_idx": _attr(next_btns[0], "idx", None) if next_btns else _navigation_node(doc, "下一题"),
        },
    )


def _classify_study_card(doc: Any) -> ScreenState | None:
    continue_btns = _find_buttons_by_name(doc, "继续")
    texts = _find_texts(doc, include_buttons=False)
    text_names = [_stripped_name(n) for n in texts]
    if not continue_btns or "词义" not in text_names:
        return None
    if "用法" in text_names or "例句" in text_names:
        return None

    word = ""
    meaning_lines: list[str] = []
    seen_meaning = False
    detail_rect = None
    detail_idx = None

    parents = _build_parent_map(doc)
    for n in texts:
        raw = _attr(n, "name", "")
        if _is_pua_only(raw):
            continue
        clean = _strip_pua(raw)
        if not clean:
            continue
        if "查看详细释义" in clean:
            p = parents.get(id(n))
            if p is not None and _attr(p, "control_type") == "Group":
                detail_rect = _attr(p, "rect", None)
                detail_idx = _attr(p, "idx", None)
            else:
                detail_rect = _attr(n, "rect", None)
                detail_idx = _attr(n, "idx", None)
            break
        if clean == "词义":
            seen_meaning = True
            continue
        if not seen_meaning:
            if not word and _is_strict_ascii_word(clean) and clean not in {"US", "UK"}:
                word = clean
        else:
            if clean in {"继续", "返回"}:
                continue
            if _has_chinese(clean) or re.match(r"^[a-z]+\.", clean.lower()):
                meaning_lines.append(clean)

    return ScreenState(
        SCREEN_STUDY_CARD,
        {
            "word": word,
            "meaning_lines": meaning_lines,
            "detail_rect": detail_rect,
            "detail_idx": detail_idx,
            "continue_rect": _attr(continue_btns[0], "rect", None),
            "continue_idx": _attr(continue_btns[0], "idx", None),
        },
    )


def _classify_fill_blank(doc: Any) -> ScreenState | None:
    edit_node = next(
        (
            n for n in _iter_nodes(doc)
            if _attr(n, "control_type") == "Edit" and _attr(n, "automation_id") == "topicInput"
        ),
        None,
    )
    if edit_node is None:
        return None

    mask = (_attr(edit_node, "help_text", "") or _attr(edit_node, "name", "")).strip()
    input_value = str(_attr(edit_node, "value", "")).strip()
    submit_btns = _find_buttons_by_name(doc, "提交")
    continue_btns = _find_buttons_by_name(doc, "继续")

    context_words: list[str] = []
    sentence_parts: list[str] = []
    zh_prompt = ""
    has_feedback = False
    for n in _iter_non_button_nodes(doc):
        if n is edit_node:
            sentence_parts.append(f"[{mask or '____'}]")
            continue
        if _attr(n, "control_type") != "Text":
            continue
        raw = _attr(n, "name", "")
        if _is_pua_only(raw):
            continue
        clean = _strip_pua(raw)
        if clean in {"回答正确", "回答错误"} or clean.startswith(("回答正确", "回答错误")):
            has_feedback = True
            continue
        if not clean or clean in {"返回", "提交", "继续"}:
            continue
        if _has_chinese(clean):
            if not zh_prompt:
                zh_prompt = clean
        elif not clean.startswith("["):
            for tok in clean.split():
                if re.search(r"[A-Za-z]", tok):
                    context_words.append(tok)
                    sentence_parts.append(tok)

    return ScreenState(
        SCREEN_FILL_BLANK,
        {
            "mask": mask,
            "input_rect": _attr(edit_node, "rect", None),
            "input_idx": _attr(edit_node, "idx", None),
            "input_value": input_value,
            "context_words": context_words,
            "sentence": " ".join(sentence_parts),
            "zh_prompt": zh_prompt,
            "submit_rect": _attr(submit_btns[0], "rect", None) if submit_btns else None,
            "submit_idx": _attr(submit_btns[0], "idx", None) if submit_btns else None,
            "answered": bool(continue_btns) or has_feedback,
            "continue_rect": _attr(continue_btns[0], "rect", None) if continue_btns else None,
            "continue_idx": _attr(continue_btns[0], "idx", None) if continue_btns else None,
        },
    )


def _extract_chinese_options(doc: Any) -> list[dict[str, Any]]:
    options, _ = _extract_chinese_options_with_nodes(doc)
    return options


def _extract_chinese_options_with_nodes(doc: Any) -> tuple[list[dict[str, Any]], set[int]]:
    """Extract Chinese option cards, promoting wrapper cards that hold sibling icon/checkmark groups."""
    excluded = {"返回", "播放", "查看详细释义", "查看详细释义 >>", "菜单说明", "题型说明", "回答正确", "回答错误"}
    parents = _build_parent_map(doc)
    options: list[dict[str, Any]] = []
    seen_cards: set[int] = set()

    for n in _iter_non_button_nodes(doc):
        if _attr(n, "control_type") != "Group":
            continue
        child_groups = [c for c in _children(n) if _attr(c, "control_type") == "Group"]
        if any(_has_chinese(" ".join(_extract_group_texts(cg))) for cg in child_groups):
            continue
        texts = _extract_group_texts(n, include_pua=False)
        if not texts:
            continue
        combined = " ".join(texts).strip()
        if not _has_chinese(combined):
            continue
        if combined in excluded or any(ex in combined for ex in excluded):
            continue
        if not _POS_PREFIX_RE.match(combined) and combined[-1] in "。？！.?!":
            continue

        # Promote to outer card Group if parent wraps this text Group + empty/icon sibling Group
        card = n
        p = parents.get(id(n))
        if (
            p is not None
            and p is not doc
            and _attr(p, "control_type") == "Group"
            and _attr(p, "automation_id") != "app"
            and _extract_group_texts(p, include_pua=False) == texts
        ):
            card = p

        if id(card) in seen_cards:
            continue
        seen_cards.add(id(card))
        options.append(
            {
                "text": combined,
                "rect": _attr(card, "rect", None),
                "idx": _attr(card, "idx", None),
                "checked": _group_contains_checkmark(card),
                "wrong": _group_contains_wrong(card),
            }
        )
    return options, seen_cards


def _classify_listening_choice(doc: Any) -> ScreenState | None:
    texts = _find_texts(doc, include_buttons=False)
    play_text = next((n for n in texts if _stripped_name(n) == "播放"), None)
    if play_text is None:
        return None

    parents = _build_parent_map(doc)
    play_rect = None
    play_idx = None
    # Look for Group containing play PUA icon before or around "播放"
    for n in _iter_non_button_nodes(doc):
        if _attr(n, "control_type") == "Group":
            direct = [c for c in _children(n) if _attr(c, "control_type") == "Text"]
            if len(direct) == 1 and _is_pua_only(_attr(direct[0], "name", "")):
                p_name = _stripped_name(direct[0])
                if p_name == "\ue606":
                    play_rect = _attr(n, "rect", None)
                    play_idx = _attr(n, "idx", None)
                    break
    if play_rect is None:
        p = parents.get(id(play_text))
        if p is not None and _attr(p, "control_type") == "Group":
            play_rect = _attr(p, "rect", None)
            play_idx = _attr(p, "idx", None)
        else:
            play_rect = _attr(play_text, "rect", None)
            play_idx = _attr(play_text, "idx", None)

    options = _extract_chinese_options(doc)
    continue_btns = _find_buttons_by_name(doc, "继续")
    answered = bool(continue_btns) or any(opt["checked"] or opt.get("wrong") for opt in options)

    revealed_word: str | None = None
    seen_play = False
    for n in texts:
        if n is play_text:
            seen_play = True
            continue
        if not seen_play:
            continue
        clean = _strip_pua(_attr(n, "name", ""))
        if not clean:
            continue
        if _has_chinese(clean):
            break
        if _is_strict_ascii_word(clean):
            revealed_word = clean
            break

    return ScreenState(
        SCREEN_LISTENING_CHOICE,
        {
            "play_rect": play_rect,
            "play_idx": play_idx,
            "options": options,
            "answered": answered,
            "revealed_word": revealed_word,
            "continue_rect": _attr(continue_btns[0], "rect", None) if continue_btns else None,
            "continue_idx": _attr(continue_btns[0], "idx", None) if continue_btns else None,
        },
    )


def _classify_meaning_choice(doc: Any) -> ScreenState | None:
    options, option_node_ids = _extract_chinese_options_with_nodes(doc)
    if len(options) < 2:
        return None

    option_rects = {
        opt["rect"] for opt in options
        if opt["rect"] is not None and opt["rect"] != (0, 0, 0, 0)
    }

    # Walk doc computing structural depth from doc; collect English Text nodes before options.
    # In VocabGo, the underlined target word is wrapped 1 Group shallower than the other words
    # (e.g. raw UIA: target at depth 3 vs sentence words at depth 4; pruned UIA: depth 1 vs 2).
    sentence_nodes: list[tuple[Any, str, int]] = []

    def _walk(node: Any, depth: int) -> bool:
        ctype = _attr(node, "control_type")
        if ctype == "Button":
            return False
        if ctype == "Group" and (
            id(node) in option_node_ids or _attr(node, "rect", None) in option_rects
        ):
            return True  # Reached options section
        if ctype == "Text":
            raw = _attr(node, "name", "")
            if not _is_pua_only(raw):
                clean = _strip_pua(raw)
                if clean and clean not in {"返回", "继续"}:
                    if _has_chinese(clean):
                        # Post-answer sentence translation appears after sentence and before options
                        if sentence_nodes:
                            return True
                    else:
                        sentence_nodes.append((node, clean, depth))
        for ch in _children(node):
            if _walk(ch, depth + 1):
                return True
        return False

    _walk(doc, 0)
    if len(sentence_nodes) < 2:
        return None

    depths = [d for _, _, d in sentence_nodes]
    min_d, max_d = min(depths), max(depths)
    if min_d >= max_d:
        return None

    target_idx: int | None = None
    for i, (_, clean, d) in enumerate(sentence_nodes):
        if d == min_d and _is_strict_ascii_word(clean):
            target_idx = i
            break
    if target_idx is None:
        return None

    target_word = sentence_nodes[target_idx][1]
    words_before: list[str] = []
    for _, clean, _ in sentence_nodes[:target_idx]:
        words_before.extend(clean.split())
    words_after: list[str] = []
    for _, clean, _ in sentence_nodes[target_idx + 1:]:
        words_after.extend(clean.split())

    if not words_before and not words_after:
        return None

    continue_btns = _find_buttons_by_name(doc, "继续")
    answered = bool(continue_btns) or any(opt["checked"] or opt.get("wrong") for opt in options)

    return ScreenState(
        SCREEN_MEANING_CHOICE,
        {
            "target_word": target_word,
            "words_before": words_before,
            "words_after": words_after,
            "options": options,
            "answered": answered,
            "continue_rect": _attr(continue_btns[0], "rect", None) if continue_btns else None,
            "continue_idx": _attr(continue_btns[0], "idx", None) if continue_btns else None,
        },
    )


def _classify_phrase_order(doc: Any) -> ScreenState | None:
    zh_options = _extract_chinese_options(doc)
    if len(zh_options) >= 2:
        return None

    zh_prompt = ""
    zh_prompt_node = None
    for n in _iter_non_button_nodes(doc):
        if _attr(n, "control_type") != "Text":
            continue
        clean = _strip_pua(_attr(n, "name", ""))
        if not clean or clean in {"返回", "回答正确", "回答错误", "菜单说明", "题型说明"}:
            continue
        if clean.startswith(("回答错误", "回答正确", "：")):
            continue
        if _has_chinese(clean):
            zh_prompt = clean
            zh_prompt_node = n
            break

    if not zh_prompt:
        return None

    parents = _build_parent_map(doc)
    tiles: list[dict[str, Any]] = []
    tile_node_ids: set[int] = set()
    filled_words: list[str] = []
    seen_prompt = False

    for n in _iter_non_button_nodes(doc):
        if n is zh_prompt_node:
            seen_prompt = True
            continue
        if not seen_prompt:
            if _attr(n, "control_type") == "Text":
                clean = _strip_pua(_attr(n, "name", ""))
                if clean and clean != "返回" and re.search(r"[A-Za-z]", clean):
                    filled_words.append(clean)
            continue

        if _attr(n, "control_type") != "Group":
            continue
        child_groups = [c for c in _children(n) if _attr(c, "control_type") == "Group"]
        if child_groups:
            continue
        texts = _extract_group_texts(n, include_pua=False)
        if not texts:
            continue
        combined = " ".join(texts).strip()
        if _has_chinese(combined):
            continue
        if not re.search(r"[A-Za-z]", combined):
            continue
        card = n
        p = parents.get(id(n))
        if (
            p is not None
            and p is not doc
            and _attr(p, "control_type") == "Group"
            and _attr(p, "automation_id") != "app"
            and _extract_group_texts(p, include_pua=False) == texts
        ):
            card = p
        if id(card) in tile_node_ids:
            continue
        tile_node_ids.add(id(card))
        tiles.append(
            {
                "text": combined,
                "rect": _attr(card, "rect", None),
                "idx": _attr(card, "idx", None),
                "selected": _group_contains_checkmark(card),
            }
        )

    if len(tiles) < 2:
        return None

    continue_btns = _find_buttons_by_name(doc, "继续")
    all_texts = [_stripped_name(n) for n in _find_texts(doc, include_buttons=False)]
    has_correct_banner = any(t.startswith("回答正确") for t in all_texts)
    has_wrong_banner = any(t.startswith("回答错误") for t in all_texts)
    answered = bool(continue_btns) or has_correct_banner or has_wrong_banner

    correct_phrase: str | None = None
    for i, t in enumerate(all_texts):
        if t.startswith("回答错误"):
            rest = t[4:].lstrip("：: ").strip()
            if rest and re.search(r"[A-Za-z]", rest):
                correct_phrase = rest
                break
            if i + 1 < len(all_texts):
                nxt = all_texts[i + 1].lstrip("：: ").strip()
                if nxt and re.search(r"[A-Za-z]", nxt):
                    correct_phrase = nxt
                    break

    if correct_phrase is None and has_correct_banner and filled_words:
        correct_phrase = " ".join(filled_words)

    backspace_rect = None
    backspace_idx = None
    for n in _iter_non_button_nodes(doc):
        if _attr(n, "control_type") == "Text" and _stripped_name(n) == "\ue64f":
            card = parents.get(id(n), n)
            while True:
                p = parents.get(id(card))
                if (
                    p is not None
                    and p is not doc
                    and _attr(p, "control_type") == "Group"
                    and _attr(p, "automation_id") != "app"
                    and _extract_group_texts(p, include_pua=True) == ["\ue64f"]
                ):
                    card = p
                else:
                    break
            backspace_rect = _attr(card, "rect", None)
            backspace_idx = _attr(card, "idx", None)
            break

    return ScreenState(
        SCREEN_PHRASE_ORDER,
        {
            "zh_prompt": zh_prompt,
            "tiles": tiles,
            "filled_words": filled_words,
            "answered": answered,
            "correct_phrase": correct_phrase,
            "confirmed_correct": has_correct_banner and not has_wrong_banner,
            "backspace_rect": backspace_rect,
            "backspace_idx": backspace_idx,
            "continue_rect": _attr(continue_btns[0], "rect", None) if continue_btns else None,
            "continue_idx": _attr(continue_btns[0], "idx", None) if continue_btns else None,
        },
    )


def _classify_collocation(doc):
    texts = _find_texts(doc)
    labels = [_stripped_name(n) for n in texts]
    prefix = "Choose the words commonly used together with"
    if prefix not in labels:
        return None
    i = labels.index(prefix)
    if i + 1 >= len(labels):
        return None
    word = labels[i + 1].strip().lower()
    advance = _find_buttons_by_name(doc, "继续")
    data: dict[str, Any] = {
        "word": word,
        "answered": bool(advance),
        "continue_idx": _navigation_node(doc, "继续"),
        "selected": [],
    }
    has_needed = "还需选中：" in labels
    if not advance and not has_needed:
        return None
    start_pos = i + 2
    if has_needed:
        k = labels.index("还需选中：") + 1
        if k >= len(labels) or not labels[k].isdigit():
            if not advance:
                return None
        else:
            data["needed"] = int(labels[k])
            start_pos = k + 1

    parents = _build_parent_map(doc)
    items: dict[str, Any] = {}
    selected: list[str] = []
    check_icons = _PUA_CHECKMARKS | {"\ue69b"}
    for node in texts[start_pos:]:
        label = _stripped_name(node).lower()
        if not _is_strict_ascii_word(label) or label == word:
            continue
        parent = parents.get(id(node))
        card = parents.get(id(parent), parent)
        if len(_children(parent)) != 1 or len(_children(card)) != 2:
            continue
        card_texts = _find_texts(card)
        pua_icons = [(_attr(t, "name", "") or "").strip() for t in card_texts if _is_pua_only(_attr(t, "name", ""))]
        if any(ic in check_icons for ic in pua_icons):
            if label not in selected:
                selected.append(label)
            continue
        if pua_icons:
            continue
        items[label] = _attr(card, "idx", None)

    data["selected"] = selected
    if not advance:
        data["items"] = items
    return ScreenState(SCREEN_COLLOCATION, data)


def classify_screen(root: Any) -> ScreenState:
    """Classify the current VocabGo UIA tree and extract structured fields."""
    if root is None:
        return ScreenState(SCREEN_UNKNOWN, {})

    doc = _find_document(root)

    # Check overlays/modals before underlying screens
    for classifier in (
        _classify_tip_modal,
        _classify_menu_overlay,
        _classify_units,
        _classify_collocation,
        _classify_home,
        _classify_word_select,
        _classify_study_detail,
        _classify_study_card,
        _classify_fill_blank,
        _classify_listening_choice,
        _classify_meaning_choice,
        _classify_phrase_order,
    ):
        state = classifier(doc)
        if state is not None:
            return state

    return ScreenState(SCREEN_UNKNOWN, {})


def classify_page(url: str, nodes: list[Any]) -> ScreenState:
    """Adapter for win_uia.get_document_snapshot(hwnd) -> (url, flat UINodes)."""
    root = nodes_to_tree(nodes, url=url)
    state = classify_screen(root)
    state.url = url
    return state


# ---------------------------------------------------------------------------
# POS parsing & GlossaryStore
# ---------------------------------------------------------------------------

def normalize_pos_tag(raw_pos: str) -> str:
    """Normalize POS markers like 'vt.', 'vi.', 'v.', 'a.', 'ad.' into canonical tags."""
    key = raw_pos.strip().rstrip(".").lower()
    return _POS_ALIAS.get(key, key)


def parse_pos_tags_and_zh(text: str) -> tuple[set[str], str]:
    """Extract normalized POS tag set and Chinese body from an option or meaning line."""
    s = _strip_pua(text)
    m = _POS_PREFIX_RE.match(s)
    if not m:
        return set(), s.strip()
    pos_part, rest = m.group(1), m.group(2).strip()
    tags = {
        normalize_pos_tag(tok)
        for tok in pos_part.split("/")
        if tok.strip()
    }
    tags.discard("")
    return tags, rest


def parse_pos_meanings(line: str) -> list[dict[str, str]]:
    """Parse a meaning line into [{'pos': str, 'zh': str}, ...], splitting multi-POS lines."""
    clean = _strip_pua(line)
    if not clean:
        return []

    matches = list(_POS_SPLIT_RE.finditer(clean))
    if not matches:
        return [{"pos": "", "zh": clean}]

    entries: list[dict[str, str]] = []
    for i, m in enumerate(matches):
        raw_pos = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
        zh = clean[start:end].strip(" ；;").strip()
        if not zh:
            continue
        tags = [normalize_pos_tag(t) for t in raw_pos.split("/") if t.strip()]
        if not tags:
            entries.append({"pos": "", "zh": zh})
        else:
            for tag in tags:
                entries.append({"pos": tag, "zh": zh})
    return entries or [{"pos": "", "zh": clean}]


def _is_valid_meaning(pos: str, zh: str) -> bool:
    zh = zh.strip()
    pos = pos.strip()
    if not _has_chinese(zh) or len(zh) > 180:
        return False
    if zh in {"美", "英", "词义", "用法", "例句", "返回", "继续", "下一题"} or "查看详细释义" in zh:
        return False
    if re.search(r"[@:/\\\r\n]|\d{5}|https?", zh):
        return False
    if any(marker in zh for marker in ("的复数", "的过去式", "的过去分词", "的现在分词")):
        return False
    return bool(re.fullmatch(r"[a-z.]{0,10}", pos))


def _is_valid_phrase(en: str, zh: str) -> bool:
    en = en.strip()
    zh = zh.strip()
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z ’'…,./-]{0,120}", en):
        return False
    if not _has_chinese(zh) or len(zh) > 180:
        return False
    return not re.search(r"[@:/\\\r\n]|\d{5}|https?", zh)


class GlossaryStore:
    """Persistent JSON dictionary cache of studied words, POS meanings, and phrases."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path
        self.data: dict[str, dict[str, list[dict[str, str]]]] = {}
        if path and os.path.exists(path):
            self.load()

    def sanitize(self) -> None:
        cleaned: dict[str, dict[str, Any]] = {}
        for raw_word, raw_entry in list(self.data.items()):
            word = str(raw_word).strip().lower()
            if not re.fullmatch(r"[a-z][a-z'-]{0,49}", word) or not isinstance(raw_entry, dict):
                continue
            meanings: list[dict[str, str]] = []
            seen_m: set[tuple[str, str]] = set()
            for m in raw_entry.get("meanings", []) or []:
                if not isinstance(m, dict):
                    continue
                pos = str(m.get("pos", "")).strip()
                zh = str(m.get("zh", "")).strip()
                if _is_valid_meaning(pos, zh) and (pos, zh) not in seen_m:
                    meanings.append({"pos": pos, "zh": zh})
                    seen_m.add((pos, zh))
            phrases: list[dict[str, str]] = []
            seen_p: set[tuple[str, str]] = set()
            for p in raw_entry.get("phrases", []) or []:
                if not isinstance(p, dict):
                    continue
                en = str(p.get("en", "")).strip()
                zh = str(p.get("zh", "")).strip()
                if _is_valid_phrase(en, zh) and (en, zh) not in seen_p:
                    phrases.append({"en": en, "zh": zh})
                    seen_p.add((en, zh))
            cols = sorted({
                str(c).strip().lower()
                for c in (raw_entry.get("collocations", []) or [])
                if isinstance(c, str)
                and str(c).strip().lower() != word
                and re.fullmatch(r"[a-z-]{1,48}", str(c).strip().lower())
            })
            if not meanings and not phrases and not cols:
                continue
            entry_out: dict[str, Any] = {"meanings": meanings, "phrases": phrases}
            if cols or "collocations" in raw_entry:
                entry_out["collocations"] = cols
            cleaned[word] = entry_out
        self.data = cleaned  # type: ignore[assignment]

    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            self.data = loaded
            self.sanitize()

    def save(self) -> None:
        if not self.path:
            return
        self.sanitize()
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    def _ensure_entry(self, word: str) -> dict[str, list[dict[str, str]]]:
        key = word.strip().lower()
        if key not in self.data:
            self.data[key] = {"meanings": [], "phrases": []}
        return self.data[key]

    def get(self, word: str) -> dict[str, list[dict[str, str]]] | None:
        return self.data.get(word.strip().lower())

    def add_study_card(self, word: str, meaning_lines: list[str]) -> None:
        if not word or not word.strip():
            return
        entry = self._ensure_entry(word)
        existing = {(m.get("pos", ""), m.get("zh", "")) for m in entry["meanings"]}
        for line in meaning_lines:
            for item in parse_pos_meanings(line):
                pair = (item["pos"], item["zh"])
                if _is_valid_meaning(item["pos"], item["zh"]) and pair not in existing:
                    entry["meanings"].append(item)
                    existing.add(pair)

    def add_detail(
        self,
        word: str,
        meaning_lines: list[str],
        phrases: list[dict[str, str]] | None = None,
    ) -> None:
        self.add_study_card(word, meaning_lines)
        if not word or not word.strip() or not phrases:
            return
        entry = self._ensure_entry(word)
        existing_p = {(p.get("en", ""), p.get("zh", "")) for p in entry["phrases"]}
        for p in phrases:
            en = str(p.get("en", "")).strip()
            zh = str(p.get("zh", "")).strip()
            if _is_valid_phrase(en, zh) and (en, zh) not in existing_p:
                entry["phrases"].append({"en": en, "zh": zh})
                existing_p.add((en, zh))

    def add_collocations(self, word: str, partners: list[str]) -> list[str]:
        base = (word or "").strip().lower()
        if not base or not partners:
            return []
        entry = self._ensure_entry(base)
        colls: list[str] = entry.setdefault("collocations", [])  # type: ignore[assignment]
        added: list[str] = []
        for raw in partners:
            tok = str(raw).strip().lower()
            if tok and tok != base and re.fullmatch(r"[a-z-]{1,48}", tok) and tok not in colls:
                colls.append(tok)
                added.append(tok)
        return added


# ---------------------------------------------------------------------------
# Word selection & contextual POS tagger
# ---------------------------------------------------------------------------

def pick_uncompleted_words(
    word_items: list[dict[str, Any]],
    batch_size: int = 5,
    min_select: int = 1,
    skip_completed: bool = True,
) -> list[dict[str, Any]]:
    """Select uncompleted words deterministically, prioritizing partial progress."""
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(word_items):
        score = item.get("score")
        if skip_completed and score is not None and score >= 10:
            continue
        is_partial = 0 if (score is not None and 0 < score < 10) else 1
        candidates.append((is_partial, idx, item))

    candidates.sort(key=lambda t: (t[0], t[1]))
    target_count = max(batch_size, min_select)
    return [t[2] for t in candidates[:target_count]]


def _clean_context_token(tok: str) -> tuple[str, bool, bool]:
    """Return (lowercased_alpha_token, had_leading_punct, had_trailing_punct)."""
    s = tok.strip()
    lead_p = bool(s and s[0] in ",.;:!?\"'()[]")
    trail_p = bool(s and s[-1] in ",.;:!?\"'()[]")
    cleaned = re.sub(r"^[^A-Za-z']+|[^A-Za-z']+$", "", s).lower()
    return cleaned, lead_p, trail_p


def infer_sentence_pos(
    words_before: list[str],
    target_word: str,
    words_after: list[str],
) -> tuple[str | None, float]:
    """Rule-based contextual POS tagger returning ('v'|'n'|'adj'|'adv'|None, confidence)."""
    w = re.sub(r"[^A-Za-z'-]", "", target_word).lower()
    if not w:
        return None, 0.0

    # Parse preceding words up to clause boundary
    before_clean: list[str] = []
    for raw in reversed(words_before):
        tok, _, trail_p = _clean_context_token(raw)
        if not before_clean and trail_p and raw.strip()[-1] in ",.;:!?":
            break
        if tok:
            before_clean.append(tok)
        if raw.strip() and raw.strip()[0] in ",.;:!?":
            break
        if len(before_clean) >= 3:
            break
    prev1 = before_clean[0] if len(before_clean) >= 1 else None
    prev2 = before_clean[1] if len(before_clean) >= 2 else None

    # Parse following words
    after_clean: list[str] = []
    at_clause_end = False
    for i, raw in enumerate(words_after):
        s = raw.strip()
        if not s:
            continue
        if i == 0 and s[0] in ",.;:!?":
            at_clause_end = True
            break
        tok, _, trail_p = _clean_context_token(s)
        if tok:
            after_clean.append(tok)
        if trail_p and s[-1] in ",.;:!?":
            if i == 0:
                at_clause_end = True
            break
        if len(after_clean) >= 2:
            break
    next1 = after_clean[0] if after_clean else None
    if next1 is None:
        at_clause_end = True

    # 1. Disambiguate "to" (infinitive vs prepositional "to")
    if prev1 == "to":
        if prev2 in _TO_NOUN_OR_ADJ_PREV:
            if at_clause_end or next1 in _PREPOSITIONS or next1 in _VERB_AFTER_SUBJECT:
                return "n", 0.85
            if next1 not in _NP_START_AFTER:
                return "n", 0.82
        return "v", 0.90

    # 2. Strong preceding VERB triggers
    if prev1 in _MODALS or prev1 in _AUX_DO:
        return "v", 0.95
    if prev1 in _FREQ_ADVERBS and prev2 in (_MODALS | _AUX_DO | _SUBJECT_PRONOUNS | {"has", "have", "had"}):
        return "v", 0.90
    if prev1 in _SUBJECT_PRONOUNS:
        return "v", 0.92
    if prev1 in {"who", "which"} and (
        next1 in (_NP_START_AFTER | _PREPOSITIONS) or w.endswith(("s", "es", "ed", "ing"))
    ):
        return "v", 0.85
    if prev1 == "that":
        if next1 in _VERB_AFTER_SUBJECT:
            return "n", 0.80
        if next1 in (_NP_START_AFTER | _PREPOSITIONS) or w.endswith(("s", "es", "ed")):
            return "v", 0.85

    # 3. Strong preceding NOUN triggers
    if prev1 in _DETERMINERS:
        if (
            not at_clause_end
            and next1 is not None
            and next1 not in (_PREPOSITIONS | _MODALS | _AUX_DO | _VERB_AFTER_SUBJECT | {"and", "or", "that", "which", "who"})
            and not (next1.endswith("ly") and next1 not in _NON_ADV_LY)
            and w.endswith(("ful", "less", "ous", "ive", "able", "ible", "ic", "al", "ent", "ant"))
        ):
            return "adj", 0.72
        return "n", 0.90

    if prev1 in _PREPOSITIONS:
        if w.endswith("ing") and next1 in _NP_START_AFTER:
            return "v", 0.72
        if (
            not at_clause_end
            and next1 is not None
            and next1 not in (_PREPOSITIONS | _MODALS | _AUX_DO | _VERB_AFTER_SUBJECT | _DETERMINERS | _SUBJECT_PRONOUNS | {"and", "or", "that", "which", "who", "to"})
            and not (next1.endswith("ly") and next1 not in _NON_ADV_LY)
            and w.endswith(("ful", "less", "ous", "ive", "able", "ible", "ic", "al", "ent", "ant"))
        ):
            return "adj", 0.75
        return "n", 0.88

    if prev1 in _TRANSITIVE_NOUN_TRIGGERS:
        if at_clause_end or next1 in _PREPOSITIONS or next1 in {"and", "or", "that", "which"}:
            return "n", 0.85

    if prev1 in _COMMON_ADJECTIVES:
        return "n", 0.85

    # Inside a subject such as "the chief executive should ...", the modal
    # closes the noun phrase. A word ending such as -ive is weaker evidence.
    if prev2 in _DETERMINERS and next1 in _MODALS:
        return "n", 0.90

    # 4. Morphological cues
    if w.endswith("ly") and w not in _NON_ADV_LY:
        return "adv", 0.85

    if w.endswith("ed"):
        if prev1 in _DETERMINERS and next1 not in _PREPOSITIONS and not at_clause_end:
            return "adj", 0.72
        if prev1 in _COPULAS and next1 != "by":
            return "adj", 0.65
        return "v", 0.88

    if w.endswith("ing"):
        if prev1 in _COPULAS or prev1 in {"keep", "kept", "start", "started", "stop", "stopped", "continue"}:
            return "v", 0.88
        if next1 in _NP_START_AFTER:
            return "v", 0.82
        return "v", 0.75

    if w.endswith(("tion", "sion", "ment", "ness", "ity", "ance", "ence", "ship", "hood", "ism", "ist")):
        return "n", 0.85
    if w.endswith(("ize", "ise", "ify")) and w not in _NON_VERB_ISE:
        return "v", 0.82
    if w.endswith(("ful", "less", "ous", "ive", "able", "ible")):
        return "adj", 0.80

    # 5. Copula and following-context cues
    if prev1 in _COPULAS and (at_clause_end or next1 in (_PREPOSITIONS | {"and", "or", "but", "that", "to"})):
        return "adj", 0.75

    if next1 in _NP_START_AFTER and prev1 not in (_DETERMINERS | _PREPOSITIONS):
        return "v", 0.82

    if next1 in _VERB_AFTER_SUBJECT and prev1 not in _MODALS:
        return "n", 0.80

    if prev1 is not None and next1 in {"in", "from"} and prev1 not in (_DETERMINERS | _PREPOSITIONS):
        return "v", 0.72

    return None, 0.0


# ---------------------------------------------------------------------------
# Semantic & inflection matching helpers
# ---------------------------------------------------------------------------

def _lemmatize_candidates(word: str) -> list[str]:
    w = re.sub(r"[^A-Za-z'-]", "", word).lower()
    if not w:
        return []
    out: list[str] = [w]

    def _add(cand: str) -> None:
        if cand and cand not in out:
            out.append(cand)

    for base, forms in _IRREGULAR_FORMS.items():
        if w in forms:
            _add(base)

    for base, forms in _IRREGULAR_FORMS.items():
        for form in forms:
            if len(form) >= 4 and len(w) > len(form) and w.endswith(form):
                _add(w[:-len(form)] + base)

    if w.endswith("ies") and len(w) > 3:
        _add(w[:-3] + "y")
    if w.endswith("ied") and len(w) > 3:
        _add(w[:-3] + "y")
    if w.endswith("es") and len(w) > 2:
        _add(w[:-2])
    if w.endswith("s") and len(w) > 1:
        _add(w[:-1])
    if w.endswith("ed") and len(w) > 2:
        _add(w[:-2])
        _add(w[:-1])  # e.g. posed -> pose, voiced -> voice
        if len(w) > 4 and w[-3] == w[-4]:
            _add(w[:-3])
    if w.endswith("ing") and len(w) > 3:
        _add(w[:-3])
        _add(w[:-3] + "e")
        if len(w) > 5 and w[-4] == w[-5]:
            _add(w[:-4])
    if w.endswith("ly") and len(w) > 3:
        _add(w[:-2])
    return out


def batch_lemma(word, batch):
    known = {w.lower() for w in batch}
    return next((w for w in _lemmatize_candidates(word) if w in known), word)


def _zh_senses(zh: str) -> list[str]:
    cleaned = re.sub(r"（[^）]*）|\([^)]*\)", "", zh)
    parts = [p.strip() for p in re.split(r"[，,；;、/\s]+", cleaned) if p.strip()]
    return parts


def _zh_template_matches(template_zh: str, target_zh: str) -> bool:
    """Match glossary phrase templates containing '某人/某事/……' against concrete Chinese."""
    if not any(ph in template_zh for ph in ("某人", "某事", "……", "...")):
        return False
    parts = re.split(r"(?:某人的|某人|某事|……|\.\.\.)", template_zh)
    cleaned_parts = [re.escape(re.sub(r"[\s，,；;、。.!！？?]", "", p)) for p in parts if p]
    if len(cleaned_parts) < 2 and not any(len(p) >= 2 for p in cleaned_parts):
        return False
    pattern = "^" + ".{0,8}".join(cleaned_parts) + "$"
    target_clean = re.sub(r"[\s，,；;、。.!！？?]", "", target_zh)
    return bool(re.match(pattern, target_clean))


def _zh_similarity(zh_a: str, zh_b: str) -> float:
    a_clean = re.sub(r"[\s，,；;、。.!！？?]", "", zh_a)
    b_clean = re.sub(r"[\s，,；;、。.!！？?]", "", zh_b)
    if not a_clean or not b_clean:
        return 0.0
    if a_clean == b_clean:
        return 1.0
    if _zh_template_matches(zh_a, zh_b) or _zh_template_matches(zh_b, zh_a):
        return 0.90

    senses_a = set(_zh_senses(zh_a))
    senses_b = set(_zh_senses(zh_b))
    if senses_a and senses_b:
        inter = senses_a & senses_b
        if inter:
            if senses_a == senses_b:
                return 1.0
            if senses_a < senses_b or senses_b < senses_a:
                ratio = len(inter) / max(len(senses_a), len(senses_b))
                return min(0.96, 0.86 + 0.10 * ratio)
            jaccard = len(inter) / len(senses_a | senses_b)
            return 0.55 + 0.25 * jaccard

    # Substring or character bigram fallback
    if a_clean in b_clean or b_clean in a_clean:
        shorter = min(len(a_clean), len(b_clean))
        longer = max(len(a_clean), len(b_clean))
        return max(0.65, 0.85 * (shorter / longer))

    bigrams_a = {a_clean[i:i + 2] for i in range(len(a_clean) - 1)} if len(a_clean) >= 2 else set(a_clean)
    bigrams_b = {b_clean[i:i + 2] for i in range(len(b_clean) - 1)} if len(b_clean) >= 2 else set(b_clean)
    if not bigrams_a or not bigrams_b:
        return 0.0
    overlap = len(bigrams_a & bigrams_b)
    if overlap == 0:
        return 0.0
    return 0.60 * (2 * overlap / (len(bigrams_a) + len(bigrams_b)))


def _score_option_against_word_parts(
    opt_text: str,
    word: str,
    glossary: GlossaryStore,
    inferred_pos: str | None = None,
    pos_conf: float = 0.0,
) -> tuple[float, float]:
    """Return (total_score, semantic_score_without_pos_only_bias)."""
    opt_pos_set, opt_zh = parse_pos_tags_and_zh(opt_text)
    entry = None
    for cand in _lemmatize_candidates(word):
        entry = glossary.get(cand)
        if entry:
            break

    best_sem = 0.0
    if entry and entry.get("meanings"):
        for m in entry["meanings"]:
            m_pos = m.get("pos", "")
            m_zh = m.get("zh", "")
            sim = _zh_similarity(opt_zh, m_zh)
            if sim <= 0.0:
                continue
            # Check POS consistency between option and this glossary meaning
            if opt_pos_set and m_pos:
                if m_pos in opt_pos_set:
                    sim = min(1.0, sim + 0.08)
                else:
                    sim = max(0.0, sim - 0.20)
            # If contextual POS is inferred, boost meanings matching inferred_pos
            if inferred_pos and m_pos:
                if m_pos == inferred_pos:
                    sim += 0.30 * max(pos_conf, 0.5)
                else:
                    sim -= 0.20 * max(pos_conf, 0.5)
            if sim > best_sem:
                best_sem = sim

    # Apply direct contextual POS adjustment against option's own POS tag
    pos_adj = 0.0
    if inferred_pos and opt_pos_set:
        if inferred_pos in opt_pos_set:
            pos_adj = 0.45 * max(pos_conf, 0.5)
        else:
            pos_adj = -0.35 * max(pos_conf, 0.5)

    return best_sem + pos_adj, best_sem


def _score_option_against_word(
    opt_text: str,
    word: str,
    glossary: GlossaryStore,
    inferred_pos: str | None = None,
    pos_conf: float = 0.0,
) -> float:
    total, _ = _score_option_against_word_parts(
        opt_text, word, glossary, inferred_pos=inferred_pos, pos_conf=pos_conf
    )
    return total


def lookup_word_online(word: str, timeout: float = 4.0) -> list[str]:
    """Query public dictionary suggest API for unseen words; returns [] on offline/error."""
    clean = re.sub(r"[^A-Za-z'-]", "", word or "").strip()
    if not clean:
        return []
    for cand in _lemmatize_candidates(clean):
        try:
            url = (
                "https://dict.youdao.com/suggest?num=1&doctype=json&q="
                + urllib.parse.quote(cand)
            )
            req = urllib.request.Request(url, headers={"User-Agent": "VocabHelper/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            entries = (data.get("data") or {}).get("entries") or []
            if not entries:
                continue
            entry = entries[0]
            if str(entry.get("entry", "")).strip().lower() != cand.lower():
                continue
            explain = str(entry.get("explain", "")).strip()
            if explain:
                return [explain]
        except Exception:
            return []
    return []


# ---------------------------------------------------------------------------
# Question Solvers
# ---------------------------------------------------------------------------

def solve_meaning_choice(
    target_word: str,
    words_before: list[str],
    words_after: list[str],
    options: list[dict[str, Any]],
    glossary: GlossaryStore,
    unit_words: list[str] | None = None,
) -> tuple[int | None, float, str]:
    """Select the best Chinese option index using glossary meanings and contextual POS."""
    if not options:
        return None, 0.0, "no_options"

    inferred_pos, pos_conf = infer_sentence_pos(words_before, target_word, words_after)
    target_lemmas = set(_lemmatize_candidates(target_word))

    entry = None
    for cand in _lemmatize_candidates(target_word):
        entry = glossary.get(cand)
        if entry:
            break
    known_poses = {m.get("pos", "") for m in (entry or {}).get("meanings", []) if m.get("pos")}
    if inferred_pos and known_poses and inferred_pos not in known_poses:
        eff_pos, eff_pos_conf = None, 0.0
    else:
        eff_pos, eff_pos_conf = inferred_pos, pos_conf

    scores: list[float] = []
    sem_scores: list[float] = []
    for opt in options:
        opt_text = opt.get("text", "")
        score, sem_only = _score_option_against_word_parts(
            opt_text, target_word, glossary, inferred_pos=eff_pos, pos_conf=eff_pos_conf
        )
        # Mild penalty if option clearly belongs to a different unit word and doesn't match target
        if unit_words and score < 0.5:
            for uw in unit_words:
                if uw.strip().lower() in target_lemmas:
                    continue
                other_score = _score_option_against_word(opt_text, uw, glossary)
                if other_score >= 0.75:
                    score -= 0.25
                    break
        scores.append(score)
        sem_scores.append(sem_only)

    # Guard against blind guessing when target_word has zero semantic match (e.g. missing from glossary)
    ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    best_idx = ranked[0]
    best_score = scores[best_idx]
    second_score = scores[ranked[1]] if len(ranked) > 1 else -1.0

    if max(sem_scores) < 0.20:
        top_ties = sum(1 for s in scores if abs(s - best_score) < 1e-6)
        if top_ties > 1 or best_score <= 0.55:
            return None, 0.0, "word_not_in_glossary"

    strong_sem = sum(1 for sm in sem_scores if sm >= 0.60)
    if strong_sem >= 2 and (best_score - second_score) < 0.25:
        return None, 0.0, "ambiguous_polysemy"

    if len(ranked) > 1 and (best_score - second_score) < 0.20:
        return None, 0.0, "ambiguous_margin"

    conf = max(0.0, min(1.0, best_score))
    if conf < 0.70:
        return None, conf, "low_confidence"

    reason = f"glossary+pos:{eff_pos}" if eff_pos else "glossary"
    return best_idx, conf, reason


def solve_listening_choice(
    options: list[dict[str, Any]],
    batch_words: list[str],
    glossary: GlossaryStore,
    heard_word: str | None = None,
) -> tuple[int | None, float, str]:
    """Solve listening choice via ASR word or closed-set uniqueness across batch_words."""
    if not options or not batch_words:
        return None, 0.0, "missing_inputs"

    if heard_word:
        hw = heard_word.strip().lower()
        matched_word = next((bw for bw in batch_words if bw.strip().lower() == hw), None)
        if matched_word is None:
            # Fuzzy prefix/edit fallback among batch_words
            best_bw = None
            best_r = 0.0
            for bw in batch_words:
                bwl = bw.strip().lower()
                if not bwl:
                    continue
                common = sum(1 for a, b in zip(hw, bwl) if a == b)
                r = common / max(len(hw), len(bwl))
                if hw in bwl or bwl in hw:
                    r = max(r, 0.75)
                if r > best_r:
                    best_r = r
                    best_bw = bw
            if best_r >= 0.6:
                matched_word = best_bw

        if matched_word is None:
            return None, 0.0, "heard_word_unmatched"

        scores = [_score_option_against_word(opt["text"], matched_word, glossary) for opt in options]
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        best_idx = ranked[0]
        if len(scores) >= 2 and scores[best_idx] - scores[ranked[1]] < 0.15:
            return None, 0.0, "audio_ambiguous"
        if scores[best_idx] >= 0.45:
            return best_idx, min(1.0, scores[best_idx]), f"audio:{matched_word}"
        return None, 0.0, "audio_meaning_unmatched"

    # Without audio: single batch word is unambiguous
    if len(batch_words) == 1:
        bw = batch_words[0]
        scores = [_score_option_against_word(opt["text"], bw, glossary) for opt in options]
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        best_idx = ranked[0]
        if len(scores) >= 2 and scores[best_idx] - scores[ranked[1]] < 0.15:
            return None, 0.0, "need_audio"
        if scores[best_idx] >= 0.45:
            return best_idx, min(1.0, scores[best_idx]), f"single_batch:{bw}"
        return None, 0.0, "need_audio"

    # Multi-word batch: check closed-set uniqueness
    matrix: list[list[float]] = []
    for opt in options:
        matrix.append([_score_option_against_word(opt["text"], bw, glossary) for bw in batch_words])

    high_matches: list[tuple[int, int, float]] = []
    for opt_idx, row in enumerate(matrix):
        max_w_idx = max(range(len(row)), key=lambda j: row[j])
        if row[max_w_idx] >= 0.65:
            high_matches.append((opt_idx, max_w_idx, row[max_w_idx]))

    if len(high_matches) == 1:
        best_opt_idx, best_w_idx, best_val = high_matches[0]
        others_all_low = all(
            max(matrix[i]) < 0.35 for i in range(len(options)) if i != best_opt_idx
        )
        if others_all_low:
            return best_opt_idx, min(1.0, best_val), f"closed_set_unique:{batch_words[best_w_idx]}"

    return None, 0.0, "need_audio"


def _tokenize_en_phrase(phrase: str) -> list[str]:
    raw_tokens = phrase.strip().split()
    out: list[str] = []
    for tok in raw_tokens:
        cleaned = re.sub(r"^[^A-Za-z']+|[^A-Za-z']+$", "", tok)
        if cleaned:
            out.append(cleaned)
    return out


def solve_phrase_order(
    zh_prompt: str,
    tiles: list[dict[str, Any]],
    batch_words: list[str],
    unit_words: list[str],
    glossary: GlossaryStore,
) -> tuple[list[int] | None, float, str]:
    """Order English tiles to match zh_prompt using glossary phrases or collocation fallback."""
    if not tiles:
        return None, 0.0, "no_tiles"

    # Priority 1: match stored phrases from glossary (batch_words -> unit_words -> all)
    ordered_search_words: list[str] = []
    seen_w: set[str] = set()
    for w in list(batch_words) + list(unit_words) + list(glossary.data.keys()):
        wl = w.strip().lower()
        if wl and wl not in seen_w:
            ordered_search_words.append(wl)
            seen_w.add(wl)

    best_phrase_match: tuple[float, str, str] | None = None
    for w in ordered_search_words:
        entry = glossary.get(w)
        if not entry:
            continue
        for p in entry.get("phrases", []):
            sim = _zh_similarity(zh_prompt, p.get("zh", ""))
            if sim >= 0.75 and (best_phrase_match is None or sim > best_phrase_match[0]):
                best_phrase_match = (sim, p["en"], w)

    if best_phrase_match is not None:
        sim, en_phrase, source_word = best_phrase_match
        phrase_tokens = _tokenize_en_phrase(en_phrase)
        tile_texts = [" ".join(_tokenize_en_phrase(t.get("text", ""))).lower() for t in tiles]
        used: set[int] = set()
        matched_indices: list[int] = []

        pos = 0
        ok = True
        while pos < len(phrase_tokens):
            tok_l = phrase_tokens[pos].lower()
            found_idx = None
            for i, tt in enumerate(tile_texts):
                if i in used:
                    continue
                if tt == tok_l:
                    found_idx = i
                    pos += 1
                    break
                # Support multi-word tile
                tt_parts = tt.split()
                if len(tt_parts) > 1 and pos + len(tt_parts) <= len(phrase_tokens):
                    if [t.lower() for t in phrase_tokens[pos:pos + len(tt_parts)]] == tt_parts:
                        found_idx = i
                        pos += len(tt_parts)
                        break
            if found_idx is None:
                ok = False
                break
            used.add(found_idx)
            matched_indices.append(found_idx)

        if ok and matched_indices:
            return matched_indices, min(0.99, sim), f"glossary_phrase:{source_word}"

    # Priority 2: filter clear distractors (in unit_words but not batch_words) + collocation order
    batch_lemmas = {l for bw in batch_words for l in _lemmatize_candidates(bw)}
    unit_lemmas = {l for uw in unit_words for l in _lemmatize_candidates(uw)}
    distractor_lemmas = unit_lemmas - batch_lemmas

    kept_indices: list[int] = []
    for i, t in enumerate(tiles):
        tl = t.get("text", "").strip().lower()
        t_lemmas = set(_lemmatize_candidates(tl))
        if tl not in _FUNCTION_WORDS and (t_lemmas & distractor_lemmas) and not (t_lemmas & batch_lemmas):
            continue
        kept_indices.append(i)

    if len(kept_indices) < 2:
        kept_indices = list(range(len(tiles)))

    # Heuristic collocation ordering: verb/prep -> determiner/possessive -> adj -> noun
    poss_det = _DETERMINERS | {"one's"}

    def _tile_rank(idx: int) -> tuple[int, int]:
        tl = tiles[idx].get("text", "").strip().lower()
        if tl in _PREPOSITIONS and idx == kept_indices[0]:
            return (0, idx)
        if tl in poss_det:
            return (2, idx)
        if tl in _PREPOSITIONS:
            return (3, idx)
        if any(l in batch_lemmas for l in _lemmatize_candidates(tl)):
            # Verbs in batch often precede possessive/det; nouns often follow possessive/det
            entry = None
            for l in _lemmatize_candidates(tl):
                entry = glossary.get(l)
                if entry:
                    break
            if entry and entry.get("meanings"):
                poses = {m.get("pos", "") for m in entry["meanings"]}
                if "v" in poses and "n" not in poses:
                    return (1, idx)
                if "adj" in poses and "n" not in poses:
                    return (3, idx)
                if "n" in poses and "v" not in poses:
                    return (4, idx)
            return (1, idx)
        if tl.endswith(("s", "tion", "ment", "ness", "ity")):
            return (4, idx)
        return (4, idx)

    ordered = sorted(kept_indices, key=_tile_rank)
    conf = 0.35 if (len(kept_indices) == len(tiles) and len(tiles) >= 4) else 0.55
    return ordered, conf, "heuristic_collocation"


def _compile_mask_regex(mask: str) -> tuple[re.Pattern[str] | None, int]:
    """Parse masks like 'sur - - - -' or 'c _ n _ e _ n' into (regex, expected_len)."""
    s = mask.strip()
    if not s:
        return None, 0

    parts = s.split()
    pattern_chars: list[str] = []
    for part in parts:
        for ch in part:
            if ch in {"-", "_"}:
                pattern_chars.append("[A-Za-z]")
            elif ch.isalpha():
                pattern_chars.append(re.escape(ch.lower()))
    if not pattern_chars:
        return None, 0
    regex = re.compile("^" + "".join(pattern_chars) + "$", re.IGNORECASE)
    return regex, len(pattern_chars)


def _generate_inflections(base_word: str) -> list[str]:
    w = base_word.strip().lower()
    if not w:
        return []
    forms: list[str] = [w]

    def _add(form: str) -> None:
        if form and form not in forms:
            forms.append(form)

    is_irregular = w in _IRREGULAR_FORMS
    if is_irregular:
        for irr in _IRREGULAR_FORMS[w]:
            _add(irr)

    _add(w + "s")
    if w.endswith(("s", "x", "z", "ch", "sh")) or (
        w.endswith("o") and len(w) > 1 and w[-2] not in "aeiou"
    ):
        _add(w + "es")
    if w.endswith("y") and len(w) > 1 and w[-2] not in "aeiou":
        _add(w[:-1] + "ies")
        if not is_irregular:
            _add(w[:-1] + "ied")
        _add(w[:-1] + "ier")
        _add(w[:-1] + "iest")

    if w.endswith("e"):
        if not is_irregular:
            _add(w + "d")
        _add(w + "r")
        if not w.endswith("ee"):
            _add(w[:-1] + "ing")
        else:
            _add(w + "ing")
    else:
        is_cvc = (
            len(w) >= 3
            and w[-1] not in "aeiouwxy"
            and w[-2] in "aeiou"
            and w[-3] not in "aeiou"
        )
        if is_cvc and len(w) <= 5:
            if not is_irregular:
                _add(w + w[-1] + "ed")
            _add(w + w[-1] + "ing")
            _add(w + w[-1] + "er")
            _add(w + w[-1] + "est")
        if not is_irregular:
            _add(w + "ed")
        _add(w + "ing")
        _add(w + "er")
        _add(w + "est")
        if is_cvc and len(w) > 5:
            if not is_irregular:
                _add(w + w[-1] + "ed")
            _add(w + w[-1] + "ing")
            _add(w + w[-1] + "er")
            _add(w + w[-1] + "est")

    _add(w + "ly")
    return forms


def solve_fill_blank(
    mask: str,
    context_words: list[str],
    zh_prompt: str,
    batch_words: list[str],
    glossary: GlossaryStore,
) -> tuple[str | None, float, str]:
    """Solve masked spelling fill-in-the-blank using glossary phrases and inflections."""
    mask_re, target_len = _compile_mask_regex(mask)
    if mask_re is None or target_len == 0:
        return None, 0.0, "invalid_mask"

    # Priority 1: words extracted from matching glossary phrases
    phrase_candidates: list[tuple[float, str, str]] = []
    for bw in list(batch_words) + list(glossary.data.keys()):
        entry = glossary.get(bw)
        if not entry:
            continue
        for p in entry.get("phrases", []):
            sim = _zh_similarity(zh_prompt, p.get("zh", "")) if zh_prompt else 0.0
            if sim >= 0.70:
                for tok in _tokenize_en_phrase(p.get("en", "")):
                    if len(tok) == target_len and mask_re.match(tok):
                        phrase_candidates.append((sim, tok.lower(), bw))
    if phrase_candidates:
        phrase_candidates.sort(key=lambda x: -x[0])
        best_sim, ans, src = phrase_candidates[0]
        return ans, min(0.99, best_sim), f"glossary_phrase:{src}"

    # Priority 2: inflections of batch_words
    ctx_lower = {re.sub(r"[^a-z']", "", c.lower()) for c in context_words if c}
    has_passive_or_past = bool(
        (zh_prompt and any(k in zh_prompt for k in ("了", "被", "遭到", "受到")))
        or ({"be", "been", "was", "were", "is", "are", "get", "got"} & ctx_lower and "by" in ctx_lower)
    )
    batch_matches: list[tuple[float, str, str]] = []
    for bw in batch_words:
        for form in _generate_inflections(bw):
            if len(form) == target_len and mask_re.match(form):
                score = 0.90
                if zh_prompt:
                    entry = glossary.get(bw)
                    if entry:
                        for m in entry.get("meanings", []):
                            if _zh_similarity(zh_prompt, m.get("zh", "")) >= 0.5:
                                score = 0.96
                                break
                        for p in entry.get("phrases", []):
                            if _zh_similarity(zh_prompt, p.get("zh", "")) >= 0.5:
                                score = 0.97
                                break
                if has_passive_or_past and form.endswith(("ed", "d")) and form != bw.lower():
                    score += 0.03
                elif zh_prompt and "正在" in zh_prompt and form.endswith("ing"):
                    score += 0.02
                if ctx_lower:
                    entry = glossary.get(bw)
                    if entry:
                        colls = {str(c).strip().lower() for c in (entry.get("collocations") or [])}
                        if ctx_lower & colls:
                            score += 0.03
                        for p in entry.get("phrases", []):
                            p_toks = {t.lower() for t in _tokenize_en_phrase(p.get("en", ""))}
                            if len(ctx_lower & p_toks) >= 1:
                                score += 0.01
                                break
                batch_matches.append((score, form, bw))
    if batch_matches:
        batch_matches.sort(key=lambda x: -x[0])
        best_score, ans, src = batch_matches[0]
        top_sources = {s.lower() for sc, _, s in batch_matches if abs(sc - best_score) < 1e-6}
        if len(top_sources) >= 2:
            return None, 0.0, "ambiguous_word"
        top_forms = {f for sc, f, _ in batch_matches if abs(sc - best_score) < 1e-6}
        if (
            len(top_forms) >= 2
            and any(f.endswith("s") for f in top_forms)
            and any(f.endswith(("ed", "d")) for f in top_forms)
        ):
            return None, 0.0, "ambiguous_inflection"
        return ans, best_score, f"batch_inflection:{src}"

    # Priority 3: inflections of any known glossary word
    glossary_matches: list[tuple[str, str]] = []
    for gw in glossary.data.keys():
        for form in _generate_inflections(gw):
            if len(form) == target_len and mask_re.match(form):
                glossary_matches.append((form, gw))
    if glossary_matches:
        unique_gw = {gw.lower() for _, gw in glossary_matches}
        if len(unique_gw) >= 2:
            return None, 0.0, "ambiguous_glossary_word"
        form, gw = glossary_matches[0]
        return form, 0.75, f"glossary_inflection:{gw}"

    return None, 0.0, "no_match"
