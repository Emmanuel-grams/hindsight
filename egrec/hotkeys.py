"""Keys, of two kinds:
- keys that work in every program, games included: Windows' RegisterHotKey on the main window, WM_HOTKEY back through
  its nativeEvent. A key another program already holds can't be taken; that is reported, not hidden.
- keys inside Hindsight (moving between pages, the Clips page, the clip editor): QShortcuts kept in step with Settings.

Any key can be used, alone or with Ctrl, Alt, Shift and Win: letters, Del, Ins, Home, Page Up, Pause, Print Screen, the
number pad, F1-F24, the media keys. They're saved by name ("Ctrl+Shift+Del"), several for one action as "J, Ctrl+Left"."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from .i18n import tr

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
MODS = ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win"))

_u = ctypes.WinDLL("user32")
_u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_u.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_u.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
_u.MapVirtualKeyW.restype = wintypes.UINT

# ---------------------------------------------------------------- names
K = Qt.Key
# Windows' virtual-key code -> (the name shown and saved, Qt's key, on the number pad)
_KEYS: dict[int, tuple[str, int, bool]] = {
    0x08: ("Backspace", K.Key_Backspace.value, False), 0x09: ("Tab", K.Key_Tab.value, False),
    0x0C: ("Clear", K.Key_Clear.value, False), 0x0D: ("Enter", K.Key_Return.value, False),
    0x13: ("Pause", K.Key_Pause.value, False), 0x14: ("Caps Lock", K.Key_CapsLock.value, False),
    0x1B: ("Esc", K.Key_Escape.value, False), 0x20: ("Space", K.Key_Space.value, False),
    0x21: ("Page Up", K.Key_PageUp.value, False), 0x22: ("Page Down", K.Key_PageDown.value, False),
    0x23: ("End", K.Key_End.value, False), 0x24: ("Home", K.Key_Home.value, False),
    0x25: ("Left", K.Key_Left.value, False), 0x26: ("Up", K.Key_Up.value, False),
    0x27: ("Right", K.Key_Right.value, False), 0x28: ("Down", K.Key_Down.value, False),
    0x2C: ("Print Screen", K.Key_Print.value, False), 0x2D: ("Ins", K.Key_Insert.value, False),
    0x2E: ("Del", K.Key_Delete.value, False), 0x5D: ("Menu", K.Key_Menu.value, False),
    0x6A: ("Num *", K.Key_Asterisk.value, True), 0x6B: ("Num Plus", K.Key_Plus.value, True),
    0x6D: ("Num -", K.Key_Minus.value, True), 0x6E: ("Num .", K.Key_Period.value, True),
    0x6F: ("Num /", K.Key_Slash.value, True), 0x90: ("Num Lock", K.Key_NumLock.value, False),
    0x91: ("Scroll Lock", K.Key_ScrollLock.value, False),
    0xAD: ("Mute", K.Key_VolumeMute.value, False), 0xAE: ("Volume down", K.Key_VolumeDown.value, False),
    0xAF: ("Volume up", K.Key_VolumeUp.value, False), 0xB0: ("Next track", K.Key_MediaNext.value, False),
    0xB1: ("Previous track", K.Key_MediaPrevious.value, False), 0xB2: ("Stop", K.Key_MediaStop.value, False),
    0xB3: ("Play/Pause", K.Key_MediaTogglePlayPause.value, False),
}
for _i in range(10):
    _KEYS[0x30 + _i] = (str(_i), ord(str(_i)), False)
    _KEYS[0x60 + _i] = (f"Num {_i}", ord(str(_i)), True)
for _i in range(26):
    _KEYS[0x41 + _i] = (chr(65 + _i), 65 + _i, False)
for _i in range(1, 25):
    _KEYS[0x6F + _i] = (f"F{_i}", K.Key_F1.value + _i - 1, False)
# the punctuation keys: their name is what they type on this PC's keyboard layout (US names when it can't be read)
_OEM = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]",
        0xDE: "'", 0xDF: "§", 0xE2: "<"}
_ALIASES = {"PGUP": 0x21, "PGDOWN": 0x22, "PAGEDOWN": 0x22, "PRINT": 0x2C, "PRTSC": 0x2C, "INSERT": 0x2D,
            "DELETE": 0x2E, "RETURN": 0x0D, "ESCAPE": 0x1B, "NUM+": 0x6B, "MEDIAPLAY": 0xB3, "MEDIANEXT": 0xB0,
            "MEDIAPREVIOUS": 0xB1, "MEDIASTOP": 0xB2, "VOLUMEMUTE": 0xAD, "APPS": 0x5D}
MODIFIER_KEYS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def _oem_names() -> dict[int, str]:
    out: dict[int, str] = {}
    taken = {n for n, *_ in _KEYS.values()}
    for vk, us in _OEM.items():
        c = _u.MapVirtualKeyW(vk, 2) & 0xFFFF        # MAPVK_VK_TO_CHAR (dead keys too, without their flag)
        ch = chr(c).upper() if c >= 0x21 else ""
        if not ch or ch in taken:                   # unreadable, or two keys that type the same (US \ and the 102nd key)
            ch = us
        taken.add(ch)
        out[vk] = ch
    return out


def _oem_name(vk: int) -> str:
    return _oem_names().get(vk, "")


def key_name(vk: int) -> str:
    """The name of a Windows virtual key ("" for one that can't be used)."""
    if vk in _KEYS:
        return _KEYS[vk][0]
    if vk in _OEM:
        return _oem_name(vk)
    return ""


def _lookup(name: str) -> int:
    u = name.upper().replace(" ", "")
    for vk, (n, *_) in _KEYS.items():
        if n.upper().replace(" ", "") == u:
            return vk
    if u in _ALIASES:
        return _ALIASES[u]
    if u.startswith("NUM") and u[3:].isdigit() and len(u) == 4:
        return 0x60 + int(u[3:])
    oem = _oem_names()
    for vk, n in oem.items():
        if n == u:
            return vk
    for vk, us in _OEM.items():                     # saved on a PC with another layout
        if us == u:
            return vk
    return 0


def parse(keys: str) -> tuple[int, int] | None:
    """"Alt+Shift+F10" -> (Windows' modifiers, virtual key); None if it isn't a key."""
    keys = (keys or "").strip()
    if not keys:
        return None
    if keys == "+" or keys.endswith("++"):         # the key that types "+" on some layouts
        parts, last = [p for p in keys[:-2].split("+") if p], "+"
    else:
        *parts, last = keys.split("+")
    mods = 0
    for p in parts:
        u = p.strip().upper()
        if u in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif u == "ALT":
            mods |= MOD_ALT
        elif u == "SHIFT":
            mods |= MOD_SHIFT
        elif u in ("WIN", "META"):
            mods |= MOD_WIN
        else:
            return None
    vk = _lookup(last.strip())
    return (mods, vk) if vk else None


# the mouse's buttons, for push to talk only (Windows' RegisterHotKey takes no mouse buttons; held() reads them)
MOUSE = {"Mouse 4": 0x05, "Mouse 5": 0x06, "Middle mouse": 0x04}
_u.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u.GetAsyncKeyState.restype = ctypes.c_short


def is_down(keys: str) -> bool:
    """Whether these keys (one key with its modifiers, or a mouse button) are held down now, in any program."""
    keys = (keys or "").split(", ")[0].strip()
    if not keys:
        return False
    down = lambda vk: bool(_u.GetAsyncKeyState(vk) & 0x8000)     # noqa: E731
    if keys in MOUSE:
        return down(MOUSE[keys])
    k = parse(keys)
    if not k:
        return False
    mods, vk = k
    for m, vks in ((MOD_CONTROL, (0x11,)), (MOD_ALT, (0x12,)), (MOD_SHIFT, (0x10,)), (MOD_WIN, (0x5B, 0x5C))):
        if mods & m and not any(down(v) for v in vks):
            return False
    return down(vk)


def name(mods: int, vk: int) -> str:
    return "+".join([n for m, n in MODS if mods & m] + [key_name(vk)])


def normal(keys: str) -> str:
    """The way Hindsight writes these keys ("ctrl+delete" -> "Ctrl+Del"); "" if they aren't keys."""
    k = parse(keys)
    return name(*k) if k else ""


def split(value: str) -> list[str]:
    """An action's keys: "J, Ctrl+Left" -> ["J", "Ctrl+Left"]."""
    return [k.strip() for k in (value or "").split(", ") if k.strip()]


def show(value: str) -> str:
    return tr(" or ").join(split(value)) or tr("None")


def event_keys(e) -> str | None:
    """The keys of a key press, by its Windows virtual key: "Ctrl+Del"; None for a modifier alone or an unknown key."""
    vk = e.nativeVirtualKey()
    if not vk or vk in MODIFIER_KEYS or not key_name(vk):
        return None
    return name(qt_mods(e.modifiers()), vk)


def qt_mods(m) -> int:
    M = Qt.KeyboardModifier
    return ((MOD_CONTROL if m & M.ControlModifier else 0) | (MOD_ALT if m & M.AltModifier else 0) |
            (MOD_SHIFT if m & M.ShiftModifier else 0) | (MOD_WIN if m & M.MetaModifier else 0))


_MOD_OF_KEY = {0x10: MOD_SHIFT, 0xA0: MOD_SHIFT, 0xA1: MOD_SHIFT, 0x11: MOD_CONTROL, 0xA2: MOD_CONTROL, 0xA3: MOD_CONTROL,
               0x12: MOD_ALT, 0xA4: MOD_ALT, 0xA5: MOD_ALT, 0x5B: MOD_WIN, 0x5C: MOD_WIN}


def held(m, vk: int = 0) -> str:
    """The modifiers being held, for "Ctrl+Alt+…" while keys are pressed. vk: a modifier key going down now, which Qt
    leaves out of the event's own modifiers."""
    mods = qt_mods(m) | _MOD_OF_KEY.get(vk, 0)
    return "+".join(n for f, n in MODS if mods & f)


def sequence(keys: str) -> QKeySequence | None:
    """For a QShortcut inside the window."""
    k = parse(keys)
    if not k:
        return None
    mods, vk = k
    M = Qt.KeyboardModifier
    q = 0
    for f, qm in ((MOD_CONTROL, M.ControlModifier), (MOD_ALT, M.AltModifier), (MOD_SHIFT, M.ShiftModifier),
                  (MOD_WIN, M.MetaModifier)):
        if mods & f:
            q |= qm.value
    if vk in _KEYS:
        _, key, pad = _KEYS[vk]
        if pad:
            q |= M.KeypadModifier.value
    else:
        key = ord(key_name(vk)[:1] or "?")
    return QKeySequence(q | key)


def takes_over(keys: str) -> bool:
    """Keys that other programs use for typing, moving or their own jobs: a key alone, or with Shift only (F13-F24
    alone are free: nothing else uses them)."""
    k = parse(keys)
    if not k:
        return False
    mods, vk = k
    return not (mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)) and not (0x7C <= vk <= 0x87)     # F13-F24 do nothing else


# ---------------------------------------------------------------- what keys do
EVERYWHERE, WINDOW, CLIPS, EDITOR = "everywhere", "window", "clips", "editor"


@dataclass(frozen=True)
class Action:
    setting: str
    scope: str
    title: str
    text: str
    default: str


ACTIONS = [
    Action("hotkey_save", EVERYWHERE, tr("Save a clip"), tr("Keeps what instant replay holds as a clip."), "Alt+F10"),
    Action("hotkey_save_30", EVERYWHERE, tr("Save the last 30 seconds"), tr("A short clip, however long the replay is."), ""),
    Action("hotkey_save_120", EVERYWHERE, tr("Save the last 2 minutes"),
           tr("A longer clip, if instant replay holds that much."), ""),
    Action("hotkey_record", EVERYWHERE, tr("Start or stop recording"), tr("Records until you press it again."), "Alt+F9"),
    Action("hotkey_record_sound", EVERYWHERE, tr("Start or stop recording sound only"),
           tr("Records what's heard, without the picture, in a sound file of its own."), ""),
    Action("hotkey_replay", EVERYWHERE, tr("Turn instant replay on or off"),
           tr("While it's off, nothing is kept to save as a clip."), "Alt+Shift+F10"),
    Action("hotkey_marker", EVERYWHERE, tr("Mark a moment"), tr("Puts a marker in the recording or replay, to find it later."),
           "Alt+F8"),
    Action("hotkey_screenshot", EVERYWHERE, tr("Take a screenshot"), tr("Saves a picture of what's being captured."), "Alt+F12"),
    Action("hotkey_screenshot_area", EVERYWHERE, tr("Take a screenshot of an area"),
           tr("The screens hold still while you drag over the part to keep."), "Alt+Shift+F12"),
    Action("hotkey_pause", EVERYWHERE, tr("Pause or resume recording"), tr("The paused part is left out of the recording."),
           "Alt+Shift+F9"),
    Action("hotkey_mute", EVERYWHERE, tr("Microphone off or on"), tr("Silence on the microphone's track until you press it "
           "again."), "Alt+F7"),
    Action("hotkey_pip", EVERYWHERE, tr("Picture in picture"), tr("Shows or hides the preview on top of every app."), ""),
    Action("hotkey_panel", EVERYWHERE, tr("Open the panel over the game"), tr("Save, record, the microphone, the last clip "
           "and more, without leaving the game."), "Alt+F11"),
    Action("hotkey_fps", EVERYWHERE, tr("Show or hide the frame rate"), tr("How many frames a second the game in front draws, "
           "in a corner."), ""),
    Action("key_page_capture", WINDOW, tr("Go to Capture"), "", "Ctrl+1"),
    Action("key_page_clips", WINDOW, tr("Go to Clips"), "", "Ctrl+2"),
    Action("key_page_mic", WINDOW, tr("Go to Microphone"), "", "Ctrl+3"),
    Action("key_settings", WINDOW, tr("Open Settings"), "", "Ctrl+,"),
    Action("key_clips_delete", CLIPS, tr("Delete"), tr("Moves the selected clips to the Recycle Bin; Undo brings them back."), "Del"),
    Action("key_clips_rename", CLIPS, tr("Rename"), "", "F2"),
    Action("key_clips_copy", CLIPS, tr("Copy"), tr("Copies the selected files, to paste in a chat or a folder."), "Ctrl+C"),
    Action("key_clips_search", CLIPS, tr("Search"), "", "Ctrl+F"),
    # the clip editor: Premiere Pro's keys
    Action("key_play", EDITOR, tr("Play or pause"), "", "Space"),
    Action("key_play_only", EDITOR, tr("Play forward"), tr("Again: faster (2×, 4×, 8×)."), "L"),
    Action("key_pause", EDITOR, tr("Stop"), "", "K"),
    Action("key_shuttle_back", EDITOR, tr("Play backward"), tr("Again: faster."), "J"),
    Action("key_frame_back", EDITOR, tr("One frame back"), "", "Left"),
    Action("key_frame_on", EDITOR, tr("One frame on"), "", "Right"),
    Action("key_second_back", EDITOR, tr("Five frames back"), "", "Shift+Left"),
    Action("key_second_on", EDITOR, tr("Five frames on"), "", "Shift+Right"),
    Action("key_five_back", EDITOR, tr("Five seconds back"), "", "Ctrl+Left"),
    Action("key_five_on", EDITOR, tr("Five seconds on"), "", "Ctrl+Right"),
    Action("key_to_start", EDITOR, tr("To the beginning"), "", "Home"),
    Action("key_to_end", EDITOR, tr("To the end"), "", "End"),
    Action("key_prev_edit", EDITOR, tr("To the cut before"), "", "Up"),
    Action("key_next_edit", EDITOR, tr("To the next cut"), "", "Down"),
    Action("key_set_in", EDITOR, tr("Mark In"), tr("The part saved starts here."), "I"),
    Action("key_set_out", EDITOR, tr("Mark Out"), tr("The part saved ends here."), "O"),
    Action("key_go_in", EDITOR, tr("Go to In"), "", "Shift+I, ["),
    Action("key_go_out", EDITOR, tr("Go to Out"), "", "Shift+O, ]"),
    Action("key_clear_marks", EDITOR, tr("Clear In and Out"), "", "Ctrl+Shift+X"),
    Action("key_mark_piece", EDITOR, tr("Mark the piece"), tr("In and Out around the piece at the playhead."), "X"),
    Action("key_split", EDITOR, tr("Cut at the playhead"), tr("Cuts the piece there: each part can be moved, trimmed, "
                                                       "deleted or left out."), "Ctrl+K"),
    Action("key_ripple_delete", EDITOR, tr("Delete the pieces selected"), tr("The rest moves up: no gap."),
           "Shift+Del, Backspace"),
    Action("key_drop_part", EDITOR, tr("Leave out, or keep again"), tr("The pieces selected (or the one at the playhead) "
                                                               "stay in sight but aren't played or saved."), "Shift+E"),
    Action("key_trim_start", EDITOR, tr("Trim the start to the playhead"), tr("What's before the playhead in its piece "
                                                                       "goes; the rest moves up."), "Q"),
    Action("key_trim_end", EDITOR, tr("Trim the end to the playhead"), tr("What's after the playhead in its piece goes."),
           "W"),
    Action("key_extract", EDITOR, tr("Extract"), tr("Takes out what's between In and Out; the rest moves up."), "'"),
    Action("key_select_piece", EDITOR, tr("Select the piece at the playhead"), "", "D"),
    Action("key_select_all", EDITOR, tr("Select every piece"), "", "Ctrl+A"),
    Action("key_deselect", EDITOR, tr("Select nothing"), "", "Ctrl+Shift+A"),
    Action("key_undo", EDITOR, tr("Undo"), "", "Ctrl+Z"),
    Action("key_redo", EDITOR, tr("Redo"), "", "Ctrl+Shift+Z, Ctrl+Y"),
    Action("key_add_marker", EDITOR, tr("Add a marker"), "", "M"),
    Action("key_next_marker", EDITOR, tr("To the next marker"), "", "Shift+M"),
    Action("key_prev_marker", EDITOR, tr("To the marker before"), "", "Ctrl+Shift+M"),
    Action("key_snap", EDITOR, tr("Snapping on or off"), tr("Drags stop at cuts, the playhead, In, Out and markers."), "S"),
    Action("key_zoom_in", EDITOR, tr("Zoom in"), "", "="),
    Action("key_zoom_out", EDITOR, tr("Zoom out"), "", "-"),
    Action("key_zoom_fit", EDITOR, tr("Zoom to fit"), tr("The whole timeline in sight."), "\\"),
    Action("key_tool_select", EDITOR, tr("Selection tool"), "", "V"),
    Action("key_tool_roll", EDITOR, tr("Rolling edit tool"), "", "N"),
    Action("key_tool_slip", EDITOR, tr("Slip tool"), "", "Y"),
    Action("key_tool_razor", EDITOR, tr("Razor tool"), "", "C"),
    Action("key_tool_hand", EDITOR, tr("Hand tool"), "", "H"),
    Action("key_tool_zoom", EDITOR, tr("Zoom tool"), "", "Z"),
    Action("key_save_frame", EDITOR, tr("Save this frame as a picture"), "", "P, Ctrl+Shift+E"),
    Action("key_save_part", EDITOR, tr("Save over the clip"), tr("The clip becomes what's in the editor; the old one "
                                                               "goes to the Recycle Bin."), "Ctrl+S"),
    Action("key_save_as", EDITOR, tr("Save as a new file"), tr("Where you choose; the clip stays as it is."),
           "Ctrl+Shift+S"),
    Action("key_editor_delete", EDITOR, tr("Delete this clip"), tr("Moves it to the Recycle Bin; Undo brings it back. With "
                                                           "pieces selected, deletes those instead."), "Del"),
    Action("key_editor_rename", EDITOR, tr("Rename"), "", "F2"),
    Action("key_editor_copy", EDITOR, tr("Copy"), "", "Ctrl+C"),
    Action("key_full_screen", EDITOR, tr("Full screen"), tr("Just the picture, as big as the screen. Again, or Esc: "
                                                            "back to the editor."), "F"),
    Action("key_close", EDITOR, tr("Back to Clips"), "", "Esc"),
]
ACTION = {a.setting: a for a in ACTIONS}
# keys whose default changed when the clip editor took Premiere Pro's keys: (setting, the old default)
OLD_DEFAULTS = [("key_five_back", "J, Ctrl+Left"), ("key_go_in", "["), ("key_go_out", "]"), ("key_split", "S"),
                ("key_drop_part", "X"), ("key_save_frame", "P")]
GLOBAL_SETTINGS = [a.setting for a in ACTIONS if a.scope == EVERYWHERE]


def clash(a: Action, b: Action) -> bool:
    """Whether the same keys for both would get in each other's way: keys that work everywhere take the key from the
    window too; the page keys work on every page; the Clips page and the editor are never in front at the same time."""
    if a.setting == b.setting:
        return False
    return a.scope == b.scope or EVERYWHERE in (a.scope, b.scope) or WINDOW in (a.scope, b.scope)


def first_clash(settings, setting: str, value: str) -> Action | None:
    """The action that already has one of these keys, in the way of this one."""
    mine = {parse(k) for k in split(value)} - {None}
    for other in ACTIONS:
        if clash(ACTION[setting], other) and mine & {parse(k) for k in split(settings[other.setting])}:
            return other
    return None


def tip_text(value: str) -> str:
    return tr(" or ").join(split(value))


def tip(settings, setting: str) -> str:
    """The keys for a tooltip: "Space"; "" when the action has none."""
    return tip_text(settings[setting])


class Bindings:
    """Keys inside the window: {setting: what to do}, on a widget, kept in step with Settings."""

    def __init__(self, settings, widget, table: dict, context=Qt.ShortcutContext.WidgetWithChildrenShortcut):
        self.s = settings
        self.shortcuts: dict[str, QShortcut] = {}
        for setting, fn in table.items():
            sc = QShortcut(widget)
            sc.setContext(context)
            sc.setAutoRepeat(setting in ("key_frame_back", "key_frame_on", "key_second_back", "key_second_on",
                                         "key_five_back", "key_five_on", "key_prev_edit", "key_next_edit",
                                         "key_zoom_in", "key_zoom_out", "key_undo", "key_redo"))
            sc.activated.connect(fn)
            self.shortcuts[setting] = sc
            self._apply(setting)
        settings.changed.connect(lambda k: k in self.shortcuts and self._apply(k))

    def _apply(self, setting: str):
        seqs = [q for q in (sequence(k) for k in split(self.s[setting])) if q is not None]
        self.shortcuts[setting].setKeys(seqs)


class Hotkeys:
    """name -> keys; call() with the name when pressed."""

    def __init__(self, hwnd: int, call):
        self.hwnd, self.call = hwnd, call
        self.ids: dict[int, str] = {}
        self.failed: list[str] = []

    def set(self, table: dict[str, str]) -> list[str]:
        """Registers the whole table again. Returns the keys that couldn't be taken."""
        self.clear()
        self.failed = []
        n = 0
        for action, value in table.items():
            for keys in split(value):
                k = parse(keys)
                if not k:
                    continue
                n += 1
                if _u.RegisterHotKey(self.hwnd, n, k[0] | MOD_NOREPEAT, k[1]):
                    self.ids[n] = action
                else:
                    self.failed.append(keys)
        return self.failed

    def clear(self):
        for i in list(self.ids):
            _u.UnregisterHotKey(self.hwnd, i)
        self.ids.clear()

    def native(self, msg) -> bool:
        if msg.message == WM_HOTKEY and msg.wParam in self.ids:
            self.call(self.ids[msg.wParam])
            return True
        return False
