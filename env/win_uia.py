"""Windows native UIA inspection and foreground SendInput automation helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import random
import time
from dataclasses import dataclass, field
from typing import Optional

try:
    import uiautomation as auto
    _UIA_IMPORT_ERROR: Optional[Exception] = None
except ImportError as exc:  # pragma: no cover - depends on local environment
    auto = None  # type: ignore[assignment]
    _UIA_IMPORT_ERROR = exc


# ---------------------------------------------------------------------------
# Win32 Constants & Structures
# ---------------------------------------------------------------------------

SW_RESTORE = 9
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_BACK = 0x08
VK_CONTROL = 0x11
VK_A = 0x41
VK_F9 = 0x78

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


# ---------------------------------------------------------------------------
# Data Model
# ---------------------------------------------------------------------------

@dataclass
class UINode:
    idx: int
    control_type: str
    name: str
    automation_id: str
    value: str
    help_text: str
    is_enabled: bool
    rect: tuple[int, int, int, int]
    depth: int
    parent_idx: int
    children: list[int] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def is_uia_available() -> bool:
    """Return True if the uiautomation package was imported successfully."""
    return auto is not None


def _require_uia() -> None:
    if auto is None:
        raise ImportError(
            "缺少 uiautomation 依赖，请先运行 运行.bat 或执行 pip install uiautomation"
        ) from _UIA_IMPORT_ERROR


def enable_dpi_awareness() -> None:
    """Enable per-monitor v2 DPI awareness with safe fallback."""
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _get_process_basename(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClassNameW(hwnd, buf, 256)
    return buf.value[:n] if n > 0 else ""


def _get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    n = user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value[:n] if n > 0 else ""


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rc = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    return (0, 0, 0, 0)


def _has_vocabgo_root_web_area(hwnd: int) -> bool:
    if auto is None or user32.IsIconic(hwnd):
        return False
    try:
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return False
        doc = _find_root_web_area(root, max_depth=8)
        if doc is None:
            return False
        url = _read_value_safe(doc)
        return "vocabgo.com" in url.lower()
    except Exception:
        return False


def find_vocabgo_window() -> tuple[int, int, bool] | None:
    """Locate the WeChat built-in browser window (WeChatAppEx.exe / Chrome_WidgetWin_0)."""
    candidates: list[tuple[int, int, bool, str, tuple[int, int, int, int]]] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _get_window_class(hwnd) != "Chrome_WidgetWin_0":
            return True
        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        if pid <= 0:
            return True
        if _get_process_basename(pid) != "wechatappex.exe":
            return True
        is_min = bool(user32.IsIconic(hwnd))
        title = _get_window_title(hwnd).strip()
        rect = _get_window_rect(hwnd)
        candidates.append((pid, int(hwnd), is_min, title, rect))
        return True

    cb_ref = _WNDENUMPROC(_enum_cb)
    user32.EnumWindows(cb_ref, 0)

    if not candidates:
        return None
    if len(candidates) == 1:
        pid, hwnd, is_min, _, _ = candidates[0]
        return (pid, hwnd, is_min)

    # Prefer a candidate hosting vocabgo.com RootWebArea if UIA is available.
    for pid, hwnd, is_min, _, _ in candidates:
        if _has_vocabgo_root_web_area(hwnd):
            return (pid, hwnd, is_min)

    # Otherwise score by non-empty title, valid rect size, and non-minimized state.
    def _score(item: tuple[int, int, bool, str, tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
        _, _, is_min, title, rect = item
        w = max(0, rect[2] - rect[0])
        h = max(0, rect[3] - rect[1])
        has_title = 1 if title else 0
        has_rect = 1 if (w > 100 and h > 100) else 0
        not_min = 0 if is_min else 1
        return (has_title, has_rect, not_min, w * h)

    best = max(candidates, key=_score)
    return (best[0], best[1], best[2])


def bring_to_front(hwnd: int) -> bool:
    """Restore if minimized and bring window to foreground via AttachThreadInput."""
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.12)

    fg_hwnd = user32.GetForegroundWindow()
    if fg_hwnd == hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0

    attached_fg = False
    attached_target = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid and target_tid != fg_tid:
            attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))

        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        if not ok:
            user32.ShowWindow(hwnd, SW_RESTORE)
            ok = bool(user32.SetForegroundWindow(hwnd))
        return ok or (user32.GetForegroundWindow() == hwnd)
    finally:
        if attached_target:
            user32.AttachThreadInput(cur_tid, target_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def resize_portrait(
    hwnd: int,
    x: int = 100,
    y: int = 60,
    width: int = 900,
    height: int = 1440,
) -> tuple[int, int, int, int]:
    """Resize window to portrait proportions, bring to front, and return actual rect."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.12)

    screen_w = user32.GetSystemMetrics(0)
    screen_h = user32.GetSystemMetrics(1)

    w = width
    h = height
    pos_x = x
    pos_y = y

    if screen_w > 0:
        max_w = max(480, screen_w - 40)
        w = min(w, max_w)
        if pos_x + w > screen_w:
            pos_x = max(0, (screen_w - w) // 2)
    if screen_h > 0:
        max_h = max(600, screen_h - 60)
        h = min(h, max_h)
        if pos_y + h > screen_h:
            pos_y = max(0, (screen_h - h) // 2)

    user32.SetWindowPos(hwnd, 0, int(pos_x), int(pos_y), int(w), int(h), SWP_NOZORDER | SWP_NOACTIVATE)
    time.sleep(0.15)
    bring_to_front(hwnd)
    time.sleep(0.08)
    return _get_window_rect(hwnd)


def _strip_control_suffix(control_type_name: str) -> str:
    if control_type_name.endswith("Control"):
        return control_type_name[:-7]
    return control_type_name


def _read_value_safe(ctrl: object) -> str:
    try:
        vp = ctrl.GetValuePattern()  # type: ignore[attr-defined]
        if vp is not None:
            val = vp.Value
            return str(val) if val is not None else ""
    except Exception:
        pass
    return ""


def _read_rect_safe(ctrl: object) -> tuple[int, int, int, int]:
    try:
        r = ctrl.BoundingRectangle  # type: ignore[attr-defined]
        if r is not None:
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return (0, 0, 0, 0)


def _find_root_web_area(root_ctrl: object, max_depth: int = 10) -> Optional[object]:
    queue: list[tuple[object, int]] = [(root_ctrl, 0)]
    visited = 0
    while queue and visited < 300:
        ctrl, depth = queue.pop(0)
        visited += 1
        try:
            ctype = ctrl.ControlTypeName or ""  # type: ignore[attr-defined]
            auto_id = ctrl.AutomationId or ""  # type: ignore[attr-defined]
        except Exception:
            continue

        if ctype == "DocumentControl":
            if auto_id == "RootWebArea":
                return ctrl
            val = _read_value_safe(ctrl)
            if "vocabgo.com" in val.lower():
                return ctrl

        if depth < max_depth:
            try:
                children = ctrl.GetChildren() or []  # type: ignore[attr-defined]
            except Exception:
                children = []
            for child in children:
                queue.append((child, depth + 1))
    return None


_LAST_CONTROLS: dict[int, object] = {}


def get_document_snapshot(hwnd: int, retries: int = 2) -> tuple[str, list[UINode]]:
    """Capture a fast UIA tree snapshot under the embedded VocabGo RootWebArea Document."""
    _require_uia()
    _LAST_CONTROLS.clear()

    doc_ctrl = None
    attempts = max(1, retries + 1)
    for attempt in range(attempts):
        try:
            root = auto.ControlFromHandle(hwnd)
            if root is not None:
                doc_ctrl = _find_root_web_area(root, max_depth=10)
        except Exception:
            doc_ctrl = None
        if doc_ctrl is not None:
            break
        if attempt < attempts - 1:
            time.sleep(0.35)

    if doc_ctrl is None:
        return ("", [])

    nodes: list[UINode] = []
    max_depth = 30
    max_nodes = 1200

    # Iterative DFS to preserve visual reading order while keeping parent/child indices.
    stack: list[tuple[object, int, int]] = [(doc_ctrl, 0, -1)]
    while stack and len(nodes) < max_nodes:
        ctrl, depth, parent_idx = stack.pop()
        try:
            raw_type = str(ctrl.ControlTypeName or "")  # type: ignore[attr-defined]
            ctype = _strip_control_suffix(raw_type)
            name = str(ctrl.Name or "")  # type: ignore[attr-defined]
            auto_id = str(ctrl.AutomationId or "")  # type: ignore[attr-defined]
            help_text = str(ctrl.HelpText or "")  # type: ignore[attr-defined]
            is_enabled = bool(ctrl.IsEnabled)  # type: ignore[attr-defined]
        except Exception:
            continue

        value = _read_value_safe(ctrl) if ctype in ("Document", "Edit") else ""
        rect = _read_rect_safe(ctrl)

        idx = len(nodes)
        _LAST_CONTROLS[idx] = ctrl
        node = UINode(
            idx=idx,
            control_type=ctype,
            name=name,
            automation_id=auto_id,
            value=value,
            help_text=help_text,
            is_enabled=is_enabled,
            rect=rect,
            depth=depth,
            parent_idx=parent_idx,
        )
        nodes.append(node)
        if parent_idx >= 0:
            nodes[parent_idx].children.append(idx)

        if depth < max_depth:
            try:
                children = ctrl.GetChildren() or []  # type: ignore[attr-defined]
            except Exception:
                children = []
            for child in reversed(children):
                stack.append((child, depth + 1, idx))

    doc_url = nodes[0].value if nodes else ""
    return (doc_url, nodes)


def _send_mouse_flag(flags: int) -> None:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_vk(vk: int, key_up: bool = False) -> None:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    flags = KEYEVENTF_KEYUP if key_up else 0
    inp.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_unicode_char(ch: str) -> None:
    code = ord(ch)
    down = INPUT()
    down.type = INPUT_KEYBOARD
    down.union.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)

    up = INPUT()
    up.type = INPUT_KEYBOARD
    up.union.ki = KEYBDINPUT(
        wVk=0,
        wScan=code,
        dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
        time=0,
        dwExtraInfo=0,
    )
    arr = (INPUT * 2)(down, up)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def invoke_node(node_idx: Optional[int], allow_legacy: bool = True) -> bool:
    """Invoke a UIA node in the background via real UIA InvokePattern (works on GroupControl too)."""
    if node_idx is None:
        return False
    ctrl = _LAST_CONTROLS.get(node_idx)
    if ctrl is None:
        return False
    try:
        inv = None
        if auto is not None and hasattr(ctrl, "GetPattern"):
            inv = ctrl.GetPattern(auto.PatternId.InvokePattern)  # type: ignore[attr-defined]
        if inv is None and hasattr(ctrl, "GetInvokePattern"):
            inv = ctrl.GetInvokePattern()  # type: ignore[attr-defined]
        if inv is not None:
            inv.Invoke()
            return True
    except Exception:
        pass
    if allow_legacy:
        try:
            leg = None
            if auto is not None and hasattr(ctrl, "GetPattern"):
                leg = ctrl.GetPattern(auto.PatternId.LegacyIAccessiblePattern)  # type: ignore[attr-defined]
            if leg is None and hasattr(ctrl, "GetLegacyIAccessiblePattern"):
                leg = ctrl.GetLegacyIAccessiblePattern()  # type: ignore[attr-defined]
            if leg is not None and (getattr(leg, "DefaultAction", "") or "").strip():
                leg.DoDefaultAction()
                return True
        except Exception:
            pass
    return False


def set_edit_value(node_idx: Optional[int], text: str) -> bool:
    """Set the VocabGo spelling field through UIA without sending keystrokes."""
    control = _LAST_CONTROLS.get(node_idx)
    if control is None:
        return False
    try:
        if control.AutomationId != "topicInput":
            return False
        pattern = control.GetValuePattern()
        return bool(pattern is not None and not pattern.IsReadOnly and pattern.SetValue(text))
    except Exception:
        return False


def focus_node(node_idx: Optional[int]) -> bool:
    """Focus a UIA node via SetFocus without moving the mouse cursor."""
    if node_idx is None:
        return False
    ctrl = _LAST_CONTROLS.get(node_idx)
    if ctrl is None:
        return False
    try:
        ctrl.SetFocus()  # type: ignore[attr-defined]
        return True
    except Exception:
        return False


class InputTargetChanged(RuntimeError):
    """Foreground input can no longer be sent to the intended course control."""


def require_foreground(hwnd: int) -> None:
    if user32.GetForegroundWindow() != hwnd:
        raise InputTargetChanged("FOREGROUND_CHANGED")


def require_edit_focus(hwnd: int, node_idx: Optional[int]) -> None:
    require_foreground(hwnd)
    control = _LAST_CONTROLS.get(node_idx)
    if control is None or control.AutomationId != "topicInput" or not control.HasKeyboardFocus:
        raise InputTargetChanged("EDIT_NOT_FOCUSED")


def click_rect(
    rect: tuple[int, int, int, int],
    jitter: int = 6,
    restore_cursor: bool = True,
    expected_hwnd: Optional[int] = None,
) -> None:
    """Click near the center of rect via SendInput, restoring the user's cursor afterward."""
    left, top, right, bottom = rect
    cx = (left + right) // 2
    cy = (top + bottom) // 2

    if jitter > 0:
        dx = random.randint(-jitter, jitter)
        dy = random.randint(-jitter, jitter)
        if right - left > 2:
            cx = max(left + 1, min(right - 1, cx + dx))
        if bottom - top > 2:
            cy = max(top + 1, min(bottom - 1, cy + dy))

    def check_target():
        if expected_hwnd is not None:
            require_foreground(expected_hwnd)
            at_point = user32.WindowFromPoint(wintypes.POINT(cx, cy))
            if not at_point or user32.GetAncestor(at_point, 2) != expected_hwnd:
                raise InputTargetChanged("CLICK_TARGET_CHANGED")

    check_target()
    old_pt = wintypes.POINT()
    has_old = bool(restore_cursor and user32.GetCursorPos(ctypes.byref(old_pt)))

    user32.SetCursorPos(int(cx), int(cy))
    try:
        time.sleep(random.uniform(0.015, 0.03))
        check_target()
        current = wintypes.POINT()
        if expected_hwnd is not None and (
            not user32.GetCursorPos(ctypes.byref(current)) or (current.x, current.y) != (cx, cy)
        ):
            raise InputTargetChanged("POINTER_MOVED")
        _send_mouse_flag(MOUSEEVENTF_LEFTDOWN)
        try:
            time.sleep(random.uniform(0.03, 0.05))
        finally:
            _send_mouse_flag(MOUSEEVENTF_LEFTUP)
    finally:
        if has_old:
            current = wintypes.POINT()
            if user32.GetCursorPos(ctypes.byref(current)) and (current.x, current.y) == (cx, cy):
                user32.SetCursorPos(int(old_pt.x), int(old_pt.y))


def click_node_or_rect(
    node_idx: Optional[int],
    rect: Optional[tuple[int, int, int, int]],
    prefer_background: bool = True,
    expected_hwnd: Optional[int] = None,
) -> str:
    """Click using real UIA InvokePattern first, then cursor-restoring click for Group/div cards."""
    if prefer_background and invoke_node(node_idx, allow_legacy=False):
        return "invoke"
    if rect is not None and rect != (0, 0, 0, 0):
        click_rect(rect, restore_cursor=True, expected_hwnd=expected_hwnd)
        return "cursor"
    if prefer_background and invoke_node(node_idx, allow_legacy=True):
        return "invoke"
    return "none"


def select_all_and_clear(expected_hwnd: int, node_idx: Optional[int]) -> None:
    """Send Ctrl+A followed by Backspace to clear the currently focused Edit field."""
    require_edit_focus(expected_hwnd, node_idx)
    _send_vk(VK_CONTROL, key_up=False)
    time.sleep(0.015)
    _send_vk(VK_A, key_up=False)
    time.sleep(0.015)
    _send_vk(VK_A, key_up=True)
    time.sleep(0.015)
    _send_vk(VK_CONTROL, key_up=True)
    time.sleep(0.03)
    require_edit_focus(expected_hwnd, node_idx)
    _send_vk(VK_BACK, key_up=False)
    time.sleep(0.02)
    _send_vk(VK_BACK, key_up=True)
    time.sleep(0.03)


def type_text_sendinput(text: str, char_delay: float = 0.025, *,
                        expected_hwnd: int, node_idx: Optional[int]) -> None:
    """Type Unicode text character-by-character via Win32 SendInput."""
    for ch in text:
        require_edit_focus(expected_hwnd, node_idx)
        _send_unicode_char(ch)
        delay = max(0.005, char_delay + random.uniform(-0.008, 0.008))
        time.sleep(delay)


def clear_pause_hotkey() -> None:
    """Drain any buffered VK_F9 press state before waiting for future toggles."""
    try:
        user32.GetAsyncKeyState(VK_F9)
    except Exception:
        pass


def poll_pause_hotkey() -> bool:
    """Return True if global F9 hotkey was pressed since the previous poll."""
    try:
        return bool(user32.GetAsyncKeyState(VK_F9) & 1)
    except Exception:
        return False
