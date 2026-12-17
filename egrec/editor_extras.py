"""The clip editor's changes beyond the timeline itself: the pieces' menu; each track's menu (a piece silenced or turned
down, clean-up, timing); music under the clip; the picture (zoom, colour, text, smooth slow motion, size,
frame rate, format); the save's sound (as loud as videos online, fades); captions; and saving a frame. Built into the
editor's panel and shown in its player as they'll be saved. The Editor class mixes this in."""
from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import replace as _replace
from pathlib import Path

from PySide6.QtCore import QPoint, QStandardPaths, Qt
from PySide6.QtGui import QActionGroup, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLineEdit, QMenu, QPlainTextEdit, QProgressBar, QSlider, QSpinBox, QToolButton,
                               QVBoxLayout, QWidget)

from . import captions as speech
from . import edits, exporter, fonts, hotkeys, i18n, look, padlog, padview, paths
from . import eg_theme as theme
from . import library as lib
from . import pic_layer
from . import sequence as sq
from . import timeline as tl
from .editor_tools import Fold, OffsetDialog, labelled
from .settings import DEFAULTS
from .widgets import Combo, FontCombo, ResetButton, Segmented, ToggleSwitch, WrapCheck, ask, button
from .i18n import tr, trn

ZOOMS = [(1.0, tr("No zoom")), (1.25, "1.25×"), (1.5, "1.5×"), (2.0, "2×"), (3.0, "3×")]
SIZES = [(0, tr("As it is")), (1440, tr("1440p at most")), (1080, tr("1080p at most")), (720, tr("720p at most"))]
RATES = [(0, tr("As it is")), (60, tr("60 frames a second")), (30, tr("30 frames a second"))]
CODECS = [("h264", tr("H.264: plays everywhere")), ("hevc", tr("HEVC: smaller, newer players")),
          ("av1", tr("AV1: smallest, newest players"))]
PAUSES = [(0.3, tr("0.3 seconds")), (0.5, tr("0.5 seconds")), (0.8, tr("0.8 seconds")), (1.2, tr("1.2 seconds")),
          (2.0, tr("2 seconds"))]
QUIETS = [(-45, tr("Very quiet")), (-38, tr("Quiet")), (-30, tr("Fairly quiet"))]
PAUSE_PAD = 0.12            # seconds kept at each end of a pause taken out, so words aren't clipped
# a look: the ways to save kept in Settings, the clip's own cuts and bar, and how new words look
LOOK_SETTINGS = ("export_shape", "export_fill", "export_split", "captions_look", "captions_colour", "captions_y",
                 "captions_size", "captions_burn", "captions_font", "title_style")
TITLE_STYLE = {"look": "outline", "colour": "#FFFFFF", "size": 0.07, "move": "none", "font": "", "bold": True}


def builtin_looks() -> list[tuple[str, dict]]:
    words = {"captions_look": "words", "captions_burn": True, "captions_colour": "#FFD400", "captions_size": 85}
    return [
        (tr("Upright, blurred sides"), {"export_shape": "vertical", "export_fill": "blur", **words, "captions_y": 70,
                                        "cut_look": "none", "bar": "",
                                        "title_style": {**TITLE_STYLE, "look": "outline", "move": "pop"}}),
        (tr("Upright, camera above the game"), {"export_shape": "vertical", "export_fill": "split", **words,
                                                "captions_y": 62, "cut_look": "none", "bar": "",
                                                "title_style": {**TITLE_STYLE, "look": "box", "move": "pop"}}),
        (tr("Upright, cropped, quick cuts"), {"export_shape": "vertical", "export_fill": "crop", **words,
                                              "captions_colour": "#36D27A", "captions_size": 90, "captions_y": 72,
                                              "cut_look": "punch", "bar": "#FFFFFF",
                                              "title_style": {**TITLE_STYLE, "move": "slide"}}),
        (tr("Square for a feed"), {"export_shape": "square", "export_fill": "blur", "captions_look": "line",
                                   "captions_burn": True, "cut_look": "none", "bar": "",
                                   "title_style": dict(TITLE_STYLE)}),
    ]
FADES = [(0.0, tr("No fade")), (0.3, tr("Short fade in and out")), (1.0, tr("Long fade in and out"))]
CORNERS = [("tl", tr("Top left")), ("tr", tr("Top right")), ("bl", tr("Bottom left")), ("br", tr("Bottom right"))]
PICTURES = tr("Pictures (*.png *.jpg *.jpeg *.webp *.bmp)")
PART_VOLUMES = [25, 50, 75, 100, 150, 200]
SOUND_FILES = tr("Sound (*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus);;All files (*)")
# the editor's label column: wide enough for its words in the language in use
LABEL_W = {"de": 84, "fr": 80, "es": 78, "pt-BR": 78}.get(i18n.code, 64)
# and the side panel, a little wider for longer words
INSPECTOR_W = {"de": 364, "fr": 364, "es": 356, "pt-BR": 356}.get(i18n.code, 340)
# the ways to save, kept in Settings: Reset everything puts them back as Hindsight first has them
RESET_KEYS = ("export_preset", "export_target", "export_mb", "gif_width", "gif_fps", "export_audio_format",
              "export_shape", "export_fill", "export_split", "export_speed", "export_short", "export_fps", "export_codec",
              "export_loud", "export_fade", "export_fade_picture", "captions_burn", "captions_look", "captions_colour",
              "captions_y", "captions_size", "captions_font", "inputs_side", "inputs_size",
              "inputs_lines", "inputs_counts", "inputs_notation")


def _combo(items, name: str) -> QComboBox:
    c = Combo()
    c.setAccessibleName(name)
    for v, text in items:
        c.addItem(text, v)
    return c


def _slider(lo: int, hi: int, value: int, name: str) -> QSlider:
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(lo, hi)
    s.setValue(value)
    s.setAccessibleName(name)
    return s


def _set(w, value):
    """A control set without its signals (a clip opened: nothing to save or show yet)."""
    w.blockSignals(True)
    if isinstance(w, QComboBox):
        w.setCurrentIndex(max(0, w.findData(value)))
    elif isinstance(w, QSlider):
        w.setValue(int(value))
    elif isinstance(w, (QCheckBox, ToggleSwitch)):
        w.setChecked(bool(value))
    elif isinstance(w, QLineEdit):
        w.setText(str(value))
    elif isinstance(w, QSpinBox):
        w.setValue(int(value))
    w.blockSignals(False)


def _get(w):
    """A control's value, in the terms _set takes."""
    if isinstance(w, QComboBox):
        return w.currentData()
    if isinstance(w, (QSlider, QSpinBox)):
        return w.value()
    if isinstance(w, (QCheckBox, ToggleSwitch)):
        return w.isChecked()
    if isinstance(w, QLineEdit):
        return w.text()
    return None


def _clock(t: float) -> str:
    from .clips_page import clock
    return clock(t)


class EditorExtras:
    # ================================================================ building (from Editor.__init__)
    def _build_parts(self, il):
        """Under Mark In and Mark Out: how much is saved, and the ways back."""
        self.parts_note = theme.label("", "Caption", "dim")
        self.parts_note.setWordWrap(True)
        il.addWidget(self.parts_note)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.clear_btn = button(tr("Clear In and Out"), "link")
        self.clear_btn.clicked.connect(lambda: self._moving() and self.tv.clear_marks())
        self.over_btn = button(tr("Start over"), "link")
        self.over_btn.setToolTip(tr("The whole clip again, in one piece: every cut, move and trim taken back "
                                 "(Undo brings them back)"))
        self.over_btn.clicked.connect(lambda: self._moving() and self.tv.start_over())
        row.addWidget(self.clear_btn)
        row.addWidget(self.over_btn)
        row.addStretch(1)
        il.addLayout(row)

    def _build_picture(self, il):
        """After Speed: smooth slow motion, the size, frame rate and format, then zoom, colour and text."""
        self.smooth = WrapCheck(tr("Smooth slow motion"))
        self.smooth.setToolTip(tr("Makes frames in between, so slow motion doesn't stutter. Saving takes much longer."))
        self.smooth.toggled.connect(lambda _: self._edit_changed())
        self.smooth_row = self._r_value(labelled("", self.smooth, LABEL_W), tr("Smooth slow motion"), self.smooth, False)
        il.addWidget(self.smooth_row)
        self.size_box = _combo(SIZES, tr("Picture size"))
        self.size_box.setToolTip(tr("Smaller pictures make smaller files; it's never made bigger than it is"))
        self.size_box.activated.connect(lambda _: self._choice("export_short", int(self.size_box.currentData())))
        self.rate_box = _combo(RATES, tr("Frame rate"))
        self.rate_box.setToolTip(tr("Fewer frames a second make a smaller file; it's never more than it was recorded at"))
        self.rate_box.activated.connect(lambda _: self._choice("export_fps", int(self.rate_box.currentData())))
        self.codec_box = _combo(CODECS, tr("Format"))
        self.codec_box.setToolTip(tr("HEVC and AV1 look as good in a smaller file; older phones and programs may not "
                                  "play them. Sites like YouTube take all three."))
        self.codec_box.activated.connect(lambda _: self._choice("export_codec", self.codec_box.currentData()))
        self.size_row = self._r_setting(labelled(tr("Size"), self.size_box, LABEL_W), tr("Size"), "export_short",
                                        self.size_box)
        self.rate_row = self._r_setting(labelled(tr("Frames"), self.rate_box, LABEL_W), tr("Frames"), "export_fps",
                                        self.rate_box)
        self.codec_row = self._r_setting(labelled(tr("Format"), self.codec_box, LABEL_W), tr("Format"), "export_codec",
                                         self.codec_box)
        for w in (self.size_row, self.rate_row, self.codec_row):
            il.addWidget(w)
        self.cut_look = _combo(edits.CUT_LOOKS, tr("What each cut looks like"))
        self.cut_look.setToolTip(tr("Where one piece of the timeline meets the next: a plain cut, a white flash, a dip "
                                    "to black or a quick zoom"))
        self.cut_look.currentIndexChanged.connect(lambda _: self._edit_changed())
        self.cut_row = self._r_value(labelled(tr("Cuts"), self.cut_look, LABEL_W), tr("Cuts"), self.cut_look, "none")
        il.addWidget(self.cut_row)
        self.bar_box = _combo([("", tr("None"))] + edits.COLOURS, tr("A bar that fills as it plays"))
        self.bar_box.setToolTip(tr("A thin bar along the bottom that fills as the video plays, so people stay to the end"))
        self.bar_box.currentIndexChanged.connect(lambda _: self._edit_changed())
        self.bar_row = self._r_value(labelled(tr("Bar"), self.bar_box, LABEL_W), tr("Bar"), self.bar_box, "")
        il.addWidget(self.bar_row)
        self._build_crop(il)
        # zoom
        self.zoom_fold = Fold(tr("Zoom"), self.s, "editor_fold_zoom")
        self.zoom_box = _combo(ZOOMS, tr("Zoom"))
        self.zoom_box.setToolTip(tr("Closer in on one part of the picture, for the whole part saved"))
        self.zoom_x = _slider(0, 100, 50, tr("Zoom: from the left to the right"))
        self.zoom_y = _slider(0, 100, 50, tr("Zoom: from the top to the bottom"))
        self.zoom_box.currentIndexChanged.connect(lambda _: self._zoom_control())
        self.zoom_x.valueChanged.connect(lambda _: self._zoom_control())
        self.zoom_y.valueChanged.connect(lambda _: self._zoom_control())
        self.zoom_x_row = self._r_value(labelled(tr("Across"), self.zoom_x, LABEL_W), tr("Across"), self.zoom_x, 50)
        self.zoom_y_row = self._r_value(labelled(tr("Down"), self.zoom_y, LABEL_W), tr("Down"), self.zoom_y, 50)
        self.zoom_move = _combo(edits.ZOOM_MOVES, tr("How the zoom moves"))
        self.zoom_move.setToolTip(tr("Closer the whole time, slowly closer from the start to the end, or closer in a "
                                  "moment at a time you choose"))
        self.zoom_move.currentIndexChanged.connect(self._zoom_move_changed)
        self.zoom_at = 0.0
        self.zoom_at_text = theme.label("0:00.0", "Body")
        self.zoom_at_text.setFont(look.tabular("Body"))
        self.zoom_at_btn = button(tr("At the playhead"), "ghost", "flag")
        self.zoom_at_btn.setToolTip(tr("The zoom closes in where the playhead is now"))
        self.zoom_at_btn.clicked.connect(self._zoom_at_here)
        at_box = QWidget()
        ab = QHBoxLayout(at_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(8)
        ab.addWidget(self.zoom_at_text)
        ab.addWidget(self.zoom_at_btn)
        ab.addStretch(1)
        self.zoom_move_row = self._r_value(labelled(tr("Moves"), self.zoom_move, LABEL_W), tr("Moves"), self.zoom_move,
                                           "")
        self.zoom_at_row = self._resettable(labelled(tr("When"), at_box, LABEL_W), tr("When"),
                                            lambda: self.zoom_at == 0.0,
                                            lambda: (setattr(self, "zoom_at", 0.0), self._edit_changed()))
        # a zoom along points: each change of the zoom sets a point at the playhead; it eases from one to the next
        self.zoom_keys: list[list] = []                 # [t (the clip's time), factor, across, down]
        self.zoom_keys_text = theme.label("", "Body")
        self.zoom_prev = theme.icon_button("left", tr("The point before"), 14)
        self.zoom_next = theme.icon_button("right", tr("The next point"), 14)
        self.zoom_prev.clicked.connect(lambda: self._zoom_key_go(-1))
        self.zoom_next.clicked.connect(lambda: self._zoom_key_go(1))
        self.zoom_key_remove = button(tr("Remove this point"), "link")
        self.zoom_key_remove.clicked.connect(self._zoom_key_remove)
        keys_box = QWidget()
        kb = QHBoxLayout(keys_box)
        kb.setContentsMargins(0, 0, 0, 0)
        kb.setSpacing(6)
        for w in (self.zoom_keys_text, self.zoom_prev, self.zoom_next, self.zoom_key_remove):
            kb.addWidget(w)
        kb.addStretch(1)
        self.zoom_keys_row = self._resettable(labelled(tr("Points"), keys_box, LABEL_W), tr("Points"),
                                              lambda: not self.zoom_keys, self._zoom_keys_clear)
        self.zoom_keys_note = theme.label(tr("Change the zoom at different moments: each change is a point at the "
                                             "playhead, and the zoom moves smoothly from one point to the next."),
                                          "Caption", "dim")
        self.zoom_keys_note.setWordWrap(True)
        for w in (self._r_value(labelled(tr("Zoom"), self.zoom_box, LABEL_W), tr("Zoom"), self.zoom_box, 1.0),
                  self.zoom_x_row, self.zoom_y_row, self.zoom_move_row, self.zoom_at_row, self.zoom_keys_row,
                  self.zoom_keys_note):
            self.zoom_fold.lay.addWidget(w)
        il.addWidget(self.zoom_fold)
        # colour
        self.colour_fold = Fold(tr("Colour"), self.s, "editor_fold_colour")
        self.bright = _slider(-100, 100, 0, tr("Brightness"))
        self.contrast = _slider(-100, 100, 0, tr("Contrast"))
        self.sat = _slider(-100, 100, 0, tr("Colour strength"))
        for w, tip in ((self.bright, tr("Darker to the left, lighter to the right")),
                       (self.contrast, tr("Flatter to the left, more contrast to the right")),
                       (self.sat, tr("Greyer to the left, more colourful to the right"))):
            w.setToolTip(tip)
            w.valueChanged.connect(lambda _: self._edit_changed())
        self.lut_path = ""
        self.lut_btn = button(tr("Choose a look…"), "ghost", "palette")
        self.lut_btn.setToolTip(tr("A colour look from a .cube file (a LUT), as colour graders and cameras make them"))
        self.lut_btn.clicked.connect(self._choose_lut)
        self.sharpen = WrapCheck(tr("Sharper"))
        self.sharpen.setToolTip(tr("Edges a little crisper: good for a picture made smaller"))
        self.sharpen.toggled.connect(lambda _: self._edit_changed())
        self.colour_reset = button(tr("As recorded"), "link")
        self.colour_reset.clicked.connect(self._colour_reset)
        for w in (self._r_value(labelled(tr("Brightness"), self.bright, LABEL_W), tr("Brightness"), self.bright, 0),
                  self._r_value(labelled(tr("Contrast"), self.contrast, LABEL_W), tr("Contrast"), self.contrast, 0),
                  self._r_value(labelled(tr("Colour"), self.sat, LABEL_W), tr("Colour"), self.sat, 0),
                  self._resettable(labelled(tr("Look"), self.lut_btn, LABEL_W), tr("Look"), lambda: not self.lut_path,
                                   lambda: (setattr(self, "lut_path", ""), self._edit_changed())),
                  self._r_value(labelled("", self.sharpen, LABEL_W), tr("Sharper"), self.sharpen, False),
                  self.colour_reset):
            self.colour_fold.lay.addWidget(w)
        il.addWidget(self.colour_fold)
        # text
        self.text_fold = Fold(tr("Text on the picture"), self.s, "editor_fold_text")
        self.text_fold.toggled.connect(lambda on: self._fold_mode("text", on))
        self.titles: list[dict] = []            # the words on the video: the keys of edits.Title
        self.title_i = -1
        self._wrapped: dict = {}
        tnote = theme.label(tr("Drag words on the picture to place them. Each one shows from its start to its end."),
                            "Caption", "dim")
        tnote.setWordWrap(True)
        self.text_pick = Combo()
        self.text_pick.setAccessibleName(tr("Which words"))
        self.text_pick.currentIndexChanged.connect(self._title_pick)
        self.text_add = button(tr("Add words"), "ghost", "add")
        self.text_add.setToolTip(tr("More words, from the playhead for 3 seconds"))
        self.text_add.clicked.connect(self._title_add)
        self.text_remove = button(tr("Remove these words"), "link")
        self.text_remove.clicked.connect(self._title_remove)
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText(tr("A title, a name, a score…"))
        self.text_edit.setAccessibleName(tr("Words on the picture"))
        self.text_edit.setMaxLength(160)
        self.text_edit.setClearButtonEnabled(True)
        self.text_edit.textChanged.connect(self._title_text)
        self.text_where = _combo([(k, name) for k, name, _y in edits.TITLE_PLACES] + [("custom", tr("Where I put it"))],
                                 tr("Where the words are"))
        self.text_look = _combo(edits.TITLE_LOOKS, tr("How the words look"))
        self.text_colour = _combo(edits.COLOURS, tr("The words' colour"))
        self.text_size = _slider(3, 16, 7, tr("How big the words are"))
        self.text_move = _combo(edits.TITLE_MOVES, tr("How the words come in"))
        fonts.load_own()
        self.text_font = FontCombo(tr("The words' font"), tr("EG Tessel (Hindsight's own)"))
        self.text_font.setToolTip(tr("Any font installed in Windows, or a font file you add"))
        self.text_bold = WrapCheck(tr("Bold"))
        self.text_bold.setChecked(True)
        self.text_bold.toggled.connect(lambda _: self._title_field())
        self.font_add = button(tr("Use a font file…"), "link")
        self.font_add.setToolTip(tr("A .ttf or .otf file, without installing it in Windows: Hindsight keeps a copy"))
        self.font_add.clicked.connect(self._font_file)
        for w in (self.text_where, self.text_look, self.text_colour, self.text_move, self.text_font):
            w.currentIndexChanged.connect(lambda _: self._title_field())
        self.text_size.valueChanged.connect(lambda _: self._title_field())
        self.text_from = theme.label("0:00.0", "Body")
        self.text_from.setFont(look.tabular("Body"))
        self.text_to = theme.label("", "Body")
        self.text_to.setFont(look.tabular("Body"))
        from_btn = button(tr("At the playhead"), "ghost", "flag")
        from_btn.setToolTip(tr("The words come up where the playhead is"))
        from_btn.clicked.connect(self._title_from_here)
        to_btn = button(tr("At the playhead"), "ghost", "flag")
        to_btn.setToolTip(tr("The words go away where the playhead is"))
        to_btn.clicked.connect(self._title_to_here)
        times = []
        for lab, btn in ((self.text_from, from_btn), (self.text_to, to_btn)):
            box = QWidget()
            bl = QHBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(8)
            bl.addWidget(lab)
            bl.addWidget(btn)
            bl.addStretch(1)
            times.append(box)
        add_row = QWidget()
        ar = QHBoxLayout(add_row)
        ar.setContentsMargins(0, 0, 0, 0)
        ar.setSpacing(8)
        ar.addWidget(self.text_add)
        ar.addStretch(1)
        self.text_fold.lay.addWidget(tnote)
        self.text_fold.lay.addWidget(self._resettable(add_row, tr("Text on the picture"), lambda: not self.titles,
                                                      self._titles_none))
        self.text_pick_row = labelled(tr("These"), self.text_pick, LABEL_W)
        self.text_fold.lay.addWidget(self.text_pick_row)
        self.text_fold.lay.addWidget(self._r_value(labelled(tr("Words"), self.text_edit, LABEL_W), tr("Words"),
                                                   self.text_edit, ""))
        self.title_rows = [
            self._r_value(labelled(tr("Where"), self.text_where, LABEL_W), tr("Where"), self.text_where, "top"),
            self._r_value(labelled(tr("Look"), self.text_look, LABEL_W), tr("Look"), self.text_look, "outline"),
            self._r_value(labelled(tr("Colour"), self.text_colour, LABEL_W), tr("Colour"), self.text_colour, "#FFFFFF"),
            self._r_value(labelled(tr("Font"), self.text_font, LABEL_W), tr("Font"), self.text_font, ""),
            self._r_value(labelled("", self.text_bold, LABEL_W), tr("Bold"), self.text_bold, True),
            self._font_add_row(),
            self._r_value(labelled(tr("Size"), self.text_size, LABEL_W), tr("Size"), self.text_size, 7),
            self._r_value(labelled(tr("Comes in"), self.text_move, LABEL_W), tr("Comes in"), self.text_move, "none"),
            self._resettable(labelled(tr("From"), times[0], LABEL_W), tr("From"),
                             lambda: (self._title_now() or {}).get("start", 0.0) == 0.0,
                             lambda: self._title_set(start=0.0)),
            self._resettable(labelled(tr("To"), times[1], LABEL_W), tr("To"),
                             lambda: (self._title_now() or {}).get("end", 0.0) == 0.0,
                             lambda: self._title_set(end=0.0)),
            self.text_remove]
        for w in self.title_rows[:-1]:
            self.text_fold.lay.addWidget(w)
        self.text_fold.lay.addWidget(self.text_remove, 0, Qt.AlignmentFlag.AlignLeft)
        il.addWidget(self.text_fold)
        self._text_shown = None
        self._build_pics(il)
        # parts hidden
        self.hide_boxes: list[list] = []
        self.hide_fold = Fold(tr("Hide parts of the picture"), self.s, "editor_fold_hide")
        self.hide_fold.toggled.connect(lambda on: self._fold_mode("hide", on))
        self.hide_note = theme.label(tr("A name, a chat, a notification: drag a box on the picture to move it, a corner to "
                                     "size it. The whole picture shows while this is open."), "Caption", "dim")
        self.hide_note.setWordWrap(True)
        self.hide_add = button(tr("Add a box"), "ghost", "add")
        self.hide_add.clicked.connect(self._hide_add)
        self.hide_style = _combo(edits.HIDE_STYLES, tr("How the box hides"))
        self.hide_style.currentIndexChanged.connect(self._hide_style)
        self.hide_remove = button(tr("Remove this box"), "link")
        self.hide_remove.clicked.connect(self._hide_remove)
        self.hide_style_row = self._resettable(labelled(tr("Hidden"), self.hide_style, LABEL_W), tr("Hidden"),
                                               lambda: self._hide_style_now() in ("", edits.HIDE_STYLES[0][0]),
                                               lambda: self.hide_style.setCurrentIndex(0))
        self.hide_fold.lay.addWidget(self.hide_note)
        add_row = QWidget()
        ar = QHBoxLayout(add_row)
        ar.setContentsMargins(0, 0, 0, 0)
        ar.setSpacing(8)
        ar.addWidget(self.hide_add)
        ar.addStretch(1)
        self.hide_fold.lay.addWidget(self._resettable(add_row, tr("Hide parts of the picture"),
                                                      lambda: not self.hide_boxes, self._hide_none))
        self.hide_fold.lay.addWidget(self.hide_style_row)
        self.hide_fold.lay.addWidget(self.hide_remove, 0, Qt.AlignmentFlag.AlignLeft)
        il.addWidget(self.hide_fold)
        # a picture on top
        self.logo_path = ""
        self._logo_pix: tuple[str, QPixmap] | None = None
        self.logo_fold = Fold(tr("A picture on top"), self.s, "editor_fold_logo")
        self.logo_btn = button(tr("Choose a picture…"), "ghost", "image")
        self.logo_btn.setToolTip(tr("A logo or a watermark: PNG keeps its see-through parts"))
        self.logo_btn.clicked.connect(self._choose_logo)
        self.logo_where = _combo(CORNERS, tr("Where the picture is"))
        self.logo_size = _slider(5, 40, 15, tr("How big the picture is"))
        self.logo_size.setToolTip(tr("Its width, as a share of the video's"))
        self.logo_strength = _slider(20, 100, 90, tr("How solid the picture is"))
        self.logo_strength.setToolTip(tr("Fainter to the left, solid to the right"))
        for w in (self.logo_where, self.logo_size, self.logo_strength):
            (w.currentIndexChanged if isinstance(w, QComboBox) else w.valueChanged).connect(lambda _: self._edit_changed())
        self.logo_rows = [self._r_value(labelled(tr("Where"), self.logo_where, LABEL_W), tr("Where"), self.logo_where, "br"),
                          self._r_value(labelled(tr("Size"), self.logo_size, LABEL_W), tr("Size"), self.logo_size, 15),
                          self._r_value(labelled(tr("Solid"), self.logo_strength, LABEL_W), tr("Solid"),
                                        self.logo_strength, 90)]
        for w in (self._resettable(labelled(tr("Picture"), self.logo_btn, LABEL_W), tr("A picture on top"),
                                   lambda: not self.logo_path,
                                   lambda: (setattr(self, "logo_path", ""), self._edit_changed())), *self.logo_rows):
            self.logo_fold.lay.addWidget(w)
        il.addWidget(self.logo_fold)
        self._build_inputs(il)

    def _build_inputs(self, il):
        """The controller's command history (a clip recorded with it on): on the picture or not, and how."""
        self.inputs_data: dict | None = None
        self._inputs_cut: tuple = (None, None)          # (the parts and speed it was cut for, the cut)
        self._inputs_rows = None
        self.inputs_fold = Fold(tr("Command history"), self.s, "editor_fold_inputs")
        self.inputs_show = WrapCheck(tr("On the picture"))
        self.inputs_show.setToolTip(tr("The controller's changes, recorded with the clip, drawn at the side of the saved "
                                       "video as fighting games show them"))
        self.inputs_show.toggled.connect(lambda _: self._edit_changed())
        self.inputs_side = _combo([("left", tr("Left")), ("right", tr("Right"))], tr("Side"))
        self.inputs_side.activated.connect(lambda _: self._choice("inputs_side", self.inputs_side.currentData()))
        self.inputs_size = _combo([(k, n) for k, n, _ in padview.SIZES], tr("Size"))
        self.inputs_size.activated.connect(lambda _: self._choice("inputs_size", self.inputs_size.currentData()))
        self.inputs_lines = QSpinBox()
        self.inputs_lines.setRange(3, 30)
        self.inputs_lines.setAccessibleName(tr("Lines"))
        self.inputs_lines.setToolTip(tr("How many changes are shown at once"))
        self.inputs_lines.valueChanged.connect(lambda v: self._choice("inputs_lines", int(v)))
        self.inputs_counts = WrapCheck(tr("Frame counts"))
        self.inputs_counts.setToolTip(tr("How many frames each line lasted (sixtieths of a second of the game), the newest "
                                         "counting up"))
        self.inputs_counts.toggled.connect(lambda on: self._choice("inputs_counts", bool(on)))
        self.inputs_notation = _combo(padview.NOTATIONS, tr("Directions"))
        self.inputs_notation.activated.connect(lambda _: self._choice("inputs_notation",
                                                                      self.inputs_notation.currentData()))
        self.inputs_dev = _combo([], tr("Controller"))
        self.inputs_dev.currentIndexChanged.connect(lambda _: self._edit_changed())
        self.inputs_dev_row = self._r_value(labelled(tr("Player"), self.inputs_dev, LABEL_W), tr("Player"),
                                            self.inputs_dev, -1)
        self.inputs_style = [
            self._r_setting(labelled(tr("Side"), self.inputs_side, LABEL_W), tr("Side"), "inputs_side", self.inputs_side),
            self._r_setting(labelled(tr("Size"), self.inputs_size, LABEL_W), tr("Size"), "inputs_size", self.inputs_size),
            self._r_setting(labelled(tr("Lines"), self.inputs_lines, LABEL_W), tr("Lines"), "inputs_lines",
                            self.inputs_lines),
            self._r_setting(labelled(tr("Arrows"), self.inputs_notation, LABEL_W), tr("Directions"), "inputs_notation",
                            self.inputs_notation),
            self._r_setting(labelled("", self.inputs_counts, LABEL_W), tr("Frame counts"), "inputs_counts",
                            self.inputs_counts),
            self.inputs_dev_row]
        for w in (self._r_value(labelled("", self.inputs_show, LABEL_W), tr("On the picture"), self.inputs_show, False),
                  *self.inputs_style):
            self.inputs_fold.lay.addWidget(w)
        il.addWidget(self.inputs_fold)
        self.inputs_fold.hide()

    def _inputs_controls_load(self):
        """The command history's look as chosen last (kept in Settings)."""
        _set(self.inputs_side, self.s["inputs_side"])
        _set(self.inputs_size, self.s["inputs_size"])
        _set(self.inputs_lines, int(self.s["inputs_lines"] or 12))
        _set(self.inputs_counts, bool(self.s["inputs_counts"]))
        _set(self.inputs_notation, self.s["inputs_notation"])

    def _inputs_load(self, item):
        """A clip opened: its command history, if it was recorded with one."""
        video = item is not None and item.kind not in ("screenshot", "audio")
        self.inputs_data = padlog.read(item.path) if video else None
        self._inputs_cut = (None, None)
        self._inputs_rows = None
        _set(self.inputs_show, False)
        self.inputs_dev.blockSignals(True)
        self.inputs_dev.clear()
        self.inputs_dev.addItem(tr("The one used most"), -1)
        devs = sorted({e[1] for e in self.inputs_data["events"]}) if self.inputs_data else []
        for n, d in enumerate(devs):
            info = (self.inputs_data.get("devices") or {}).get(str(d)) or {}
            self.inputs_dev.addItem(info.get("name") or tr("Controller {n}", n=n + 1), d)
        self.inputs_dev.setCurrentIndex(0)
        self.inputs_dev.blockSignals(False)
        self.inputs_dev_row.setVisible(len(devs) > 1)
        self._inputs_controls_load()
        self.inputs_fold.setVisible(self.inputs_data is not None)

    def _inputs_edit(self) -> edits.Inputs | None:
        if not self.inputs_data or not self.inputs_show.isChecked():
            return None
        return edits.Inputs(int(self.inputs_dev.currentData() if self.inputs_dev.currentData() is not None else -1),
                            self.s["inputs_side"], self.s["inputs_size"], int(self.s["inputs_lines"] or 12),
                            bool(self.s["inputs_counts"]), self.s["inputs_notation"])

    def _inputs_preview(self, t: float):
        """The player shows the history as the save will have it, at t (the clip's time)."""
        ov = getattr(self, "pic_overlay", None)
        if ov is None:
            return
        e = self._inputs_edit() if self.preset not in ("copy", "audio") else None
        if e is None:
            if ov.inputs is not None:
                ov.set_inputs(None)
            self._inputs_rows = None
            return
        speed = float(self.speed.currentData() or 1.0)
        parts = self.seq.parts() if self.seq.pieces else [(0.0, self.item.duration or 0.0)]
        key = (tuple(parts), speed)
        if self._inputs_cut[0] != key:
            self._inputs_cut = (key, padlog.cut(self.inputs_data, parts, speed))
        data = self._inputs_cut[1]
        out = self.seq.to_out(t) if self.seq.pieces else t
        if data is None or out is None:
            lines, kind = [], "xinput"
        else:
            dev = e.dev if e.dev >= 0 and any(x[1] == e.dev for x in data["events"]) else padlog.main_device(data)
            evs = padlog.device_events(data, dev)
            times = [x[0] for x in evs]
            lines = padlog.rows(evs, times, out / max(0.05, speed), e.lines, float(data.get("speed", 1.0) or 1.0))
            kind = str(((data.get("devices") or {}).get(str(dev)) or {}).get("kind") or ("xinput" if dev < 16 else "hid"))
        state = (tuple(lines), kind, e.side, e.size, e.lines, e.counts, e.notation)
        if state != self._inputs_rows:
            self._inputs_rows = state
            want = (self.s["inputs_set"], repr(sorted(dict(self.s["inputs_looks"]).items())))
            if getattr(self, "_inputs_look", (None, None))[0] != want:
                self._inputs_look = (want, padview.Look(self.s))    # its pictures read once, not each frame
            ov.set_inputs((lines, kind, padview.Style(e.side, e.size, e.lines, e.counts, e.notation),
                           self._inputs_look[1]))

    def _build_sound(self, il):
        """Under the sound choice: as loud as videos online, and fades."""
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = theme.label(tr("As loud as videos online"), "Body")
        lab.setWordWrap(True)                   # longer in other languages; the panel is narrow
        self.loud = ToggleSwitch(checked=bool(self.s["export_loud"]), name=tr("As loud as videos online"))
        self.loud.toggled.connect(lambda on: self._choice("export_loud", bool(on)))
        row.addWidget(lab, 1)
        row.addWidget(self.loud)
        row.addWidget(self._reset_btn(tr("As loud as videos online"), lambda: self._setting_default("export_loud"),
                                      lambda: self._reset_setting("export_loud", self.loud)))
        il.addLayout(row)
        self.loud_note = theme.label("", "Caption", "dim")
        self.loud_note.setWordWrap(True)
        il.addWidget(self.loud_note)
        self.fade_box = _combo(FADES, tr("Fade"))
        self.fade_box.setToolTip(tr("The sound fades in at the start and out at the end"))
        self.fade_box.activated.connect(lambda _: self._choice("export_fade", float(self.fade_box.currentData())))
        il.addWidget(self._r_setting(labelled(tr("Fade"), self.fade_box, LABEL_W), tr("Fade"), "export_fade",
                                     self.fade_box))
        self.fade_picture = WrapCheck(tr("The picture fades from and to black too"))
        self.fade_picture.toggled.connect(lambda on: self._choice("export_fade_picture", bool(on)))
        self.fade_picture_row = self._r_setting(labelled("", self.fade_picture, LABEL_W),
                                                tr("The picture fades from and to black too"), "export_fade_picture",
                                                self.fade_picture)
        il.addWidget(self.fade_picture_row)

    # ================================================================ looks
    def _build_looks(self, il):
        """A look: the shape, how it's filled, the captions, the cuts, the bar and how new words look, all at once
        (some come with Hindsight; you keep your own)."""
        self._look_whats: set[str] = set()     # Undo's names for choosing a look
        self.look_box = Combo()
        self.look_box.setAccessibleName(tr("A look"))
        self.look_box.setToolTip(tr("The shape, how it's filled, the captions, the cuts, the bar and how new words "
                                    "look, all at once"))
        self.look_box.activated.connect(lambda _: self._look_chosen())
        self.look_save = button(tr("Save…"), "ghost")
        self.look_save.setToolTip(tr("Keeps these choices as a look of your own"))
        self.look_save.clicked.connect(self._look_save)
        self.look_forget = button(tr("Forget this look"), "link")
        self.look_forget.clicked.connect(self._look_forget)
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        lab = theme.label(tr("Look"), "Body", "dim")
        lab.setFixedWidth(LABEL_W)
        row.addWidget(lab)
        row.addWidget(self.look_box, 1)
        row.addWidget(self.look_save)
        il.addWidget(box)
        fb = QWidget()
        fl = QHBoxLayout(fb)
        fl.setContentsMargins(LABEL_W + 8, 0, 0, 0)
        fl.addWidget(self.look_forget)
        fl.addStretch(1)
        il.addWidget(fb)
        self.look_forget_row = fb
        fb.hide()
        self._looks_fill()

    def _looks_fill(self, chosen: str = ""):
        self.look_box.blockSignals(True)
        self.look_box.clear()
        self.look_box.addItem(tr("Choose a look…"), "")
        for i, (name, _v) in enumerate(builtin_looks()):
            self.look_box.addItem(name, f"b:{i}")
        for x in self._own_looks():
            self.look_box.addItem(x["name"], f"u:{x['name']}")
        self.look_box.setCurrentIndex(max(0, self.look_box.findData(chosen)))
        self.look_box.blockSignals(False)
        self.look_forget_row.setVisible(chosen.startswith("u:"))

    def _own_looks(self) -> list[dict]:
        looks = self.s["editor_looks"]
        return [x for x in looks if isinstance(x, dict) and x.get("name") and isinstance(x.get("values"), dict)] \
            if isinstance(looks, list) else []

    def _look_values(self) -> dict:
        v = {k: self.s[k] for k in LOOK_SETTINGS}
        cut, bar = getattr(self, "cut_look", None), getattr(self, "bar_box", None)
        v["cut_look"] = (cut.currentData() if cut is not None else None) or "none"
        v["bar"] = (bar.currentData() if bar is not None else None) or ""
        return v

    def _look_chosen(self):
        key = self.look_box.currentData() or ""
        values = None
        if key.startswith("b:"):
            looks = builtin_looks()
            i = int(key[2:])
            values = looks[i][1] if 0 <= i < len(looks) else None
        elif key.startswith("u:"):
            values = next((x["values"] for x in self._own_looks() if x["name"] == key[2:]), None)
        self.look_forget_row.setVisible(key.startswith("u:"))
        if values:
            before = self.tv.state()
            self._look_apply(values)
            what = tr("Choose the look “{name}”", name=self.look_box.currentText())
            self._look_whats.add(what)
            self.tv.commit(before, what)        # Ctrl+Z puts the shape, captions, cuts and bar back as they were

    def _extra_set(self, extra, what: str = ""):
        """Undo or Redo: the tracks' changes as they were then; the look too, when it's a look being undone or redone
        (not for other changes: a choice made by hand since stays)."""
        fx, look, sounds = (tuple(extra) + (None, None))[:3] if isinstance(extra, tuple) else (extra, None, None)
        if sounds is not None and list(sounds) != self.mixer.sounds:
            self.mixer.set_sounds(list(sounds), emit=False)
            self._sound_aids_wanted()
        self.mixer.set_fx_state(fx)
        if look is not None and what in self._look_whats and look != self._look_values():
            self._look_apply(look)
            self.look_box.setCurrentIndex(0)
            self.look_forget_row.hide()

    def _look_apply(self, values: dict):
        for k in LOOK_SETTINGS:
            if k in values and k in DEFAULTS:
                self.s.set(k, values[k])
        if self.preset in ("copy", "audio") and values.get("export_shape", "keep") != "keep":
            self._pick("high")              # a shape of its own needs the picture made again
        self._load_choices()
        self._caps_controls_load()
        if "cut_look" in values:
            _set(self.cut_look, values["cut_look"])
        if "bar" in values:
            _set(self.bar_box, values["bar"])
        self._picture_state()
        self._edit_changed()
        self._caps_preview()
        self._crop_preview()
        self._resets_ui()

    def _look_save(self):
        from .shelf import NameDialog
        d = NameDialog(self.window(), tr("Save this look"), tr("Save"), hint=tr("Shorts, Gaming, Podcast…"))
        if not d.exec() or not d.name:
            return
        looks = [x for x in self._own_looks() if x["name"] != d.name]
        looks.append({"name": d.name, "values": self._look_values()})
        self.s.set("editor_looks", looks)
        self._looks_fill(f"u:{d.name}")
        self.notify(tr("Saved the look “{name}”.", name=d.name), "good")

    def _look_forget(self):
        key = self.look_box.currentData() or ""
        if not key.startswith("u:"):
            return
        gone = [x for x in self._own_looks() if x["name"] == key[2:]]
        self.s.set("editor_looks", [x for x in self._own_looks() if x["name"] != key[2:]])
        self._looks_fill()
        if gone:
            self.notify(tr("Forgot the look “{name}”.", name=key[2:]), "info", tr("Undo"),
                        lambda: (self.s.set("editor_looks", self._own_looks() + gone), self._looks_fill(key)))

    def _build_pauses(self, il):
        """Cut out pauses: the quiet moments of one track taken out of the timeline (jump cuts), in one undo."""
        self._pause_busy = False
        self.pause_fold = Fold(tr("Cut out pauses"), self.s, "editor_fold_pauses")
        note = theme.label(tr("Takes the quiet moments out of the part to save, so it keeps moving. Undo (Ctrl+Z) puts "
                              "them back."), "Caption", "dim")
        note.setWordWrap(True)
        self.pause_track = Combo()
        self.pause_track.setAccessibleName(tr("The track to listen to"))
        self._pause_track_first = 0
        self.pause_track.currentIndexChanged.connect(lambda _: self._resets_ui())
        self.pause_long = _combo(PAUSES, tr("Pauses longer than"))
        self.pause_long.currentIndexChanged.connect(lambda _: self._resets_ui())
        self.pause_quiet = _combo(QUIETS, tr("How quiet a pause is"))
        self.pause_quiet.setToolTip(tr("Fairly quiet takes out more, also moments with a little sound"))
        self.pause_quiet.currentIndexChanged.connect(lambda _: self._resets_ui())
        self.pause_btn = button(tr("Cut out pauses"), None, "trim")
        self.pause_btn.clicked.connect(self._cut_pauses)
        self.pause_msg = theme.label("", "Caption", "dim")
        self.pause_msg.setWordWrap(True)
        self.pause_msg.hide()
        _set(self.pause_long, 0.5)
        _set(self.pause_quiet, -38)
        lay = self.pause_fold.lay
        lay.addWidget(note)
        self.pause_track_row = self._resettable(labelled(tr("From"), self.pause_track, LABEL_W), tr("From"),
                                                lambda: self.pause_track.currentData() in (None, self._pause_track_first),
                                                lambda: _set(self.pause_track, self._pause_track_first))
        lay.addWidget(self.pause_track_row)
        lay.addWidget(self._r_value(labelled(tr("Longer than"), self.pause_long, LABEL_W), tr("Longer than"),
                                    self.pause_long, 0.5))
        lay.addWidget(self._r_value(labelled(tr("Quiet"), self.pause_quiet, LABEL_W), tr("Quiet"), self.pause_quiet,
                                    -38))
        lay.addWidget(self.pause_btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.pause_msg)
        il.addWidget(self.pause_fold)

    def _cut_pauses(self):
        it = self.item
        if it is None or self._pause_busy or not it.tracks:
            return
        idx = self.pause_track.currentData()
        idx = idx if isinstance(idx, int) else 0
        longest = float(self.pause_long.currentData() or 0.5)
        quiet = int(self.pause_quiet.currentData() or -38)
        self._pause_busy = True
        self.pause_btn.setEnabled(False)
        self.pause_msg.setText(tr("Listening for pauses…"))
        self.pause_msg.show()
        src, length = it.path, float(it.duration or 0.0) or self.seq.duration

        def work():
            spans, ok = [], False
            try:
                r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-nostats", "-nostdin", "-i", src, "-map",
                                    f"0:a:{idx}", "-af", f"silencedetect=noise={quiet}dB:d={longest:.2f}", "-f", "null",
                                    "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=600, creationflags=paths.no_window())
                ok = r.returncode == 0
                spans = pauses_in(r.stderr, length)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self._ready.emit(lambda: self._pauses_found(src, spans, ok))
        threading.Thread(target=work, daemon=True).start()

    def _pauses_found(self, src: str, spans: list, ok: bool):
        self._pause_busy = False
        self.pause_btn.setEnabled(True)
        if self.item is None or self.item.path != src:
            self.pause_msg.hide()
            return
        if not ok:
            self.pause_msg.setText(tr("The track couldn't be listened to."))
            return
        end = self.seq.duration
        cut = []
        for a, b in spans:                  # a pause at the very start or end goes whole: no words there to keep
            a2 = a if a <= 0.02 else a + PAUSE_PAD
            b2 = b if b >= end - 0.02 else b - PAUSE_PAD
            if b2 - a2 > 0.05:
                cut.append((a2, b2))
        before = self.tv.state()
        saved = self.seq.parts()
        made = sum(1 for a, b in cut if any(min(b, pb) - max(a, pa) > 0.01 for pa, pb in saved))
        gone = self.seq.take_out(cut)
        if gone <= 0:
            self.pause_msg.setText(tr("No pauses that long in the part to save."))
            return
        self.tv.commit(before, tr("Cut out pauses"))
        made = max(1, made)
        self.pause_msg.setText(trn("Took out {n} pause, {secs} s. Undo (Ctrl+Z) puts it back.",
                                   "Took out {n} pauses, {secs} s. Undo (Ctrl+Z) puts them back.", made,
                                   secs=f"{gone:.1f}"))

    def _build_captions(self, il):
        self._build_pauses(il)
        self.speech = speech.Maker()
        self.speech.progress.connect(self._caps_progress)
        self.speech.done.connect(self._caps_done)
        self.caption_lines: list = []
        self.caption_lang = ""
        self._caps_then_make = False
        self._caps_for = ""
        self.caps_fold = Fold(tr("Captions"), self.s, "editor_fold_captions")
        cl = self.caps_fold.lay
        # none yet
        self.caps_make_box = QWidget()
        mk = QVBoxLayout(self.caps_make_box)
        mk.setContentsMargins(0, 0, 0, 0)
        mk.setSpacing(8)
        intro = theme.label(tr("What's said in the part to save, written down here on this PC."), "Caption", "dim")
        intro.setWordWrap(True)
        mk.addWidget(intro)
        self.caps_track = Combo()
        self.caps_track.setAccessibleName(tr("The track with the speech"))
        self._caps_track_first = 0              # the track it starts on: the microphone's, if there's one
        self.caps_track.currentIndexChanged.connect(lambda _: self._resets_ui())
        self.caps_track_row = self._resettable(labelled(tr("From"), self.caps_track, LABEL_W), tr("From"),
                                               lambda: self.caps_track.currentData() in (None, self._caps_track_first),
                                               lambda: _set(self.caps_track, self._caps_track_first))
        mk.addWidget(self.caps_track_row)
        self.caps_lang = _combo(speech.LANGUAGES, tr("Language spoken"))
        self.caps_lang.currentIndexChanged.connect(lambda _: self._resets_ui())
        mk.addWidget(self._r_value(labelled(tr("Language"), self.caps_lang, LABEL_W), tr("Language"), self.caps_lang,
                                   speech.LANGUAGES[0][0]))
        self.caps_make = button(tr("Make captions"), None, "captions")
        self.caps_make.clicked.connect(self._make_captions)
        mk.addWidget(self.caps_make)
        cl.addWidget(self.caps_make_box)
        # being made
        self.caps_busy_box = QWidget()
        bz = QVBoxLayout(self.caps_busy_box)
        bz.setContentsMargins(0, 0, 0, 0)
        bz.setSpacing(6)
        self.caps_bar = QProgressBar()
        self.caps_bar.setRange(0, 1000)
        self.caps_bar.setTextVisible(False)
        self.caps_bar.setFixedHeight(4)
        self.caps_busy_text = theme.label("", "Caption", "dim")
        self.caps_cancel = button(tr("Cancel"), "link")
        self.caps_cancel.clicked.connect(self.speech.cancel)
        bz.addWidget(self.caps_bar)
        bz.addWidget(self.caps_busy_text)
        bz.addWidget(self.caps_cancel, 0, Qt.AlignmentFlag.AlignLeft)
        cl.addWidget(self.caps_busy_box)
        # made
        self.caps_have_box = QWidget()
        hv = QVBoxLayout(self.caps_have_box)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(8)
        self.caps_summary = theme.label("", "Body")
        hv.addWidget(self.caps_summary)
        self.caps_mode = Segmented([tr("In the file"), tr("On the picture")])
        self.caps_mode.setAccessibleName(tr("Where the captions go"))
        self.caps_mode.setToolTip(tr("In the file: a captions track viewers turn on or off (YouTube, VLC, phones).\n"
                                  "On the picture: always seen, also where captions aren't shown (Discord, X)."))
        self.caps_mode.set_current(1 if self.s["captions_burn"] else 0, animate=False)
        self.caps_mode.changed.connect(lambda i: (self._choice("captions_burn", i == 1), self._caps_state()))
        self.caps_look = _combo(edits.CAPTION_LOOKS, tr("How the captions look"))
        self.caps_look.setToolTip(tr("Word by word: a few big words at a time, the one being said in colour, as in "
                                     "TikTok, Shorts and Reels. Always on the picture."))
        self.caps_look.activated.connect(lambda _: self._caps_look_chosen(self.caps_look.currentData() or "line"))
        hv.addWidget(self._resettable(labelled(tr("Look"), self.caps_look, LABEL_W), tr("Look"),
                                      lambda: self._setting_default("captions_look"),
                                      lambda: (_set(self.caps_look, DEFAULTS["captions_look"]),
                                               self._caps_look_chosen(DEFAULTS["captions_look"]))))
        self.caps_where_row = QWidget()
        mrow = QHBoxLayout(self.caps_where_row)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(8)
        mrow.addWidget(self.caps_mode, 1)
        mrow.addWidget(self._reset_btn(tr("Where the captions go"), lambda: self._setting_default("captions_burn"),
                                       lambda: self._reset_setting("captions_burn", self.caps_mode)))
        hv.addWidget(self.caps_where_row)
        self.caps_font = FontCombo(tr("The captions' font"), tr("EG Tessel (Hindsight's own)"))
        self.caps_font.setToolTip(tr("The font of the captions on the picture"))
        self.caps_font.set_family(self.s["captions_font"])
        self.caps_font.activated.connect(lambda _: self._caps_font_chosen())
        self.caps_font_row = self._resettable(labelled(tr("Font"), self.caps_font, LABEL_W), tr("Font"),
                                              lambda: self._setting_default("captions_font"),
                                              lambda: (self.caps_font.set_family(""), self._caps_font_chosen()))
        hv.addWidget(self.caps_font_row)            # (on the picture only: a track shows in the player's own font)
        self.caps_colour = _combo(edits.COLOURS, tr("The colour of the word being said"))
        self.caps_colour.activated.connect(lambda _: self._choice("captions_colour", self.caps_colour.currentData()))
        self.caps_y = _slider(10, 90, 70, tr("How far down the captions are"))
        self.caps_y.valueChanged.connect(lambda v: self._choice("captions_y", int(v)))
        self.caps_size = _slider(50, 140, 85, tr("How big the captions are"))
        self.caps_size.valueChanged.connect(lambda v: self._choice("captions_size", int(v)))
        self.caps_word_rows = [
            self._r_setting(labelled(tr("Said"), self.caps_colour, LABEL_W), tr("Said"), "captions_colour",
                            self.caps_colour),
            self._r_setting(labelled(tr("Down"), self.caps_y, LABEL_W), tr("Down"), "captions_y", self.caps_y),
            self._r_setting(labelled(tr("Size"), self.caps_size, LABEL_W), tr("Size"), "captions_size", self.caps_size)]
        for w in self.caps_word_rows:
            hv.addWidget(w)
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.caps_edit = button(tr("Edit the words"), "ghost", "edit")
        self.caps_edit.clicked.connect(self._edit_captions)
        self.caps_remove = button(tr("Remove"), "ghost", "delete")
        self.caps_remove.setToolTip(tr("Takes the captions away from this clip"))
        self.caps_remove.clicked.connect(self._remove_captions)
        brow.addWidget(self.caps_edit)
        brow.addWidget(self.caps_remove)
        brow.addStretch(1)
        hv.addLayout(brow)
        cl.addWidget(self.caps_have_box)
        self.caps_msg = theme.label("", "Caption", "dim")
        self.caps_msg.setWordWrap(True)
        cl.addWidget(self.caps_msg)
        il.addWidget(self.caps_fold)
        self._caps_state()

    def _frame_button(self) -> QToolButton:
        """In the transport: this frame as a picture, or as the clip's card."""
        b = theme.icon_button("camera", tr("This frame"), 16)
        b.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        m = QMenu(b)
        self.frame_save_act = m.addAction(theme.icon("save"), tr("Save this frame as a picture"))
        self.frame_save_act.triggered.connect(self.save_frame)
        self.frame_cover_act = m.addAction(theme.icon("image"), tr("Use it as the clip's picture"))
        self.frame_cover_act.setToolTip(tr("The clip's card in Clips shows this frame"))
        self.frame_cover_act.triggered.connect(self.use_as_cover)
        b.setMenu(m)
        b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.frame_btn = b
        return b

    # ================================================================ a clip opened
    def _extras_load(self, item):
        """A clip opened: its own changes start afresh (the ways to save stay as chosen)."""
        for w, v in ((self.zoom_box, 1.0), (self.zoom_x, 50), (self.zoom_y, 50), (self.bright, 0), (self.contrast, 0),
                     (self.sat, 0), (self.sharpen, False), (self.smooth, False), (self.cut_look, "none"),
                     (self.bar_box, "")):
            _set(w, v)
        self.lut_path = ""
        for w, v in ((self.zoom_move, ""), (self.logo_where, "br"), (self.logo_size, 15), (self.logo_strength, 90)):
            _set(w, v)
        self._inputs_load(item)
        self.zoom_at = 0.0
        self.zoom_keys = []
        self.hide_boxes.clear()
        if getattr(self, "pic_overlay", None) is not None:
            self.pic_overlay.current = -1
        self.crop_box = None
        _set(self.crop_shape, "free")
        self._crop_say()
        self.titles, self.title_i = [], -1
        self._title_list()
        self.pics, self.pic_i = [], -1
        self._pics_ui()
        self.logo_path = ""
        self._music_aid = None
        self._sound_aids = {}
        self._text_shown = None
        self._skip_to = None
        caps = getattr(item, "captions", None) or {}
        self.caption_lines = [list(x) for x in (caps.get("lines") or []) if len(x) == 3]
        self.caption_lang = str(caps.get("lang") or "")
        self.caps_msg.hide()
        titles = list(item.tracks or [])
        self.caps_track.blockSignals(True)
        self.caps_track.clear()
        for i, t in enumerate(titles):
            self.caps_track.addItem(i18n.name(t), i)
        want = caps.get("track")
        if not isinstance(want, int) or not 0 <= want < len(titles):
            want = titles.index("Microphone") if "Microphone" in titles else 0
        self._caps_track_first = titles.index("Microphone") if "Microphone" in titles else 0
        self.caps_track.setCurrentIndex(max(0, self.caps_track.findData(want)))
        self.caps_track.blockSignals(False)
        self.caps_track_row.setVisible(len(titles) > 1)
        self.pause_track.blockSignals(True)
        self.pause_track.clear()
        for i, t in enumerate(titles):
            self.pause_track.addItem(i18n.name(t), i)
        self._pause_track_first = titles.index("Microphone") if "Microphone" in titles else 0
        self.pause_track.setCurrentIndex(max(0, self.pause_track.findData(self._pause_track_first)))
        self.pause_track.blockSignals(False)
        self.pause_track_row.setVisible(len(titles) > 1)
        self.pause_fold.setVisible(bool(titles) and item.kind not in ("screenshot", "audio"))
        self.pause_msg.hide()
        self.caps_fold.setVisible(bool(titles) and item.kind not in ("screenshot", "audio"))
        self.caps_make.setEnabled(bool(titles))
        _set(self.loud, self.s["export_loud"])
        _set(self.fade_box, float(self.s["export_fade"] or 0.0))
        _set(self.fade_picture, self.s["export_fade_picture"])
        _set(self.size_box, int(self.s["export_short"] or 0))
        _set(self.rate_box, int(self.s["export_fps"] or 0))
        _set(self.codec_box, self.s["export_codec"] or "h264")
        self.caps_mode.set_current(1 if self.s["captions_burn"] else 0, animate=False)
        self._caps_controls_load()
        self._parts_ui()
        self._caps_state()
        self._extras_state()

    def _extras_loaded(self):
        """The player has the file: what it shows and plays beside the clip itself."""
        if self.view is None:
            return
        if self.mixer.music is not None:
            self._music_aid = self.view.add_audio(self.mixer.music.path)
        self._sound_aids = {}
        self._sound_aids_wanted()
        self._caps_preview()
        self._preview_picture()

    # ================================================================ resetting
    def _reset_btn(self, what: str, is_default, reset) -> ResetButton:
        """The ↻ of one option: is_default() says whether it's as it starts, reset() puts it back, as a change made by
        hand would (so everything that follows from it follows)."""
        b = ResetButton(what)
        b.clicked.connect(lambda: (reset(), self._resets_ui()))
        self._resets.append((b, is_default))
        return b

    def _resettable(self, row: QWidget, what: str, is_default, reset) -> QWidget:
        """A row of the panel with its ↻ at the end."""
        row.layout().addWidget(self._reset_btn(what, is_default, reset))
        return row

    def _head(self, il, title: str, is_default, reset):
        """A section's heading, for a section that's one choice, with its ↻."""
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(theme.label(title, "Strong"), 1)
        row.addWidget(self._reset_btn(title, is_default, reset))
        il.addLayout(row)

    @staticmethod
    def _bare_row(w: QWidget) -> QWidget:
        """A control alone in a row (to have its ↻ beside it)."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(w, 1)
        return box

    def _reset_sound_choice(self):
        """The sound saved back as it starts: every track, or what you hear while the tracks are changed."""
        heard = not self.mixer.level_default() and self.sound.findData("heard") >= 0
        _set(self.sound, "heard" if heard else "all")
        self._auto_heard = heard
        self._mix_changed()

    def _setting_default(self, key: str) -> bool:
        return self.s[key] == DEFAULTS[key]

    def _reset_setting(self, key: str, w):
        """A way of saving kept in Settings back as Hindsight first has it."""
        v = DEFAULTS[key]
        if isinstance(w, Segmented):
            w.set_current(0)                    # each one's first choice is where it starts
        else:
            _set(w, v)
        self._choice(key, v)

    def _r_setting(self, row: QWidget, what: str, key: str, w) -> QWidget:
        return self._resettable(row, what, lambda: self._setting_default(key), lambda: self._reset_setting(key, w))

    def _r_value(self, row: QWidget, what: str, w, value) -> QWidget:
        """A row of one clip's own change, back to value; the control's own signal does the rest."""
        def reset():
            if isinstance(w, QComboBox):
                w.setCurrentIndex(max(0, w.findData(value)))
            elif isinstance(w, (QSlider, QSpinBox)):
                w.setValue(int(value))
            elif isinstance(w, (QCheckBox, ToggleSwitch)):
                w.setChecked(bool(value))
            elif isinstance(w, QLineEdit):
                w.setText(str(value))
        return self._resettable(row, what, lambda: _get(w) == value, reset)

    def _resets_ui(self):
        """Each ↻ clickable while its option isn't as it starts; Reset everything while anything isn't."""
        if not getattr(self, "_built", False):
            return
        for b, is_default in self._resets:
            b.setEnabled(not is_default())
        self.reset_all_btn.setEnabled(self.item is not None and not self._all_default())

    def _all_default(self) -> bool:
        return all(d() for _b, d in self._resets) and self.mixer.is_default() and not self.caption_lines

    def _hide_style_now(self) -> str:
        ov = getattr(self, "pic_overlay", None)
        i = ov.current if ov is not None else -1
        return self.hide_boxes[i][4] if 0 <= i < len(self.hide_boxes) else ""

    def _hide_none(self):
        self.hide_boxes.clear()
        if getattr(self, "pic_overlay", None) is not None:
            self.pic_overlay.current = -1
        self._edit_changed()
        self._crop_preview()

    def _clip_controls(self) -> list:
        """The controls of the clip's own changes (those not kept in Settings), for Reset everything and its Undo."""
        return [self.zoom_box, self.zoom_x, self.zoom_y, self.zoom_move, self.bright, self.contrast, self.sat,
                self.sharpen, self.smooth, self.cut_look, self.bar_box, self.logo_where,
                self.logo_size, self.logo_strength, self.caps_track, self.caps_lang, self.crop_pos, self.follow_box,
                self.inputs_show, self.inputs_dev, self.crop_shape]

    def _snapshot(self) -> dict:
        m = self.mixer
        mr = m.music_row
        return {
            "path": self.item.path if self.item else "",
            "settings": {k: self.s[k] for k in RESET_KEYS},
            "timeline": self.tv.state(),
            "tracks": {r.index: (r.volume.value(), r.mute.isChecked(), r.solo.isChecked()) for r in m.rows},
            "music": (m.music, mr.volume.value(), mr.mute.isChecked()) if m.music is not None and mr is not None else None,
            "controls": [(w, _get(w)) for w in self._clip_controls()],
            "lut": self.lut_path, "logo": self.logo_path, "zoom_at": self.zoom_at,
            "zoom_keys": [list(k) for k in self.zoom_keys],
            "hide": [list(b) for b in self.hide_boxes],
            "crop": list(self.crop_box) if self.crop_box else None,
            "titles": ([dict(t) for t in self.titles], self.title_i),
            "pics": ([dict(d) for d in self.pics], self.pic_i),
            "captions": ([list(x) for x in self.caption_lines], self.caption_lang),
            "sound": (self.sound.currentData(), self._auto_heard),
        }

    def reset_everything(self):
        """Everything back to how it starts: the whole clip in one piece with no In or Out, every track as recorded,
        no music or captions, no picture changes, and the ways to save as Hindsight first has them. The message has
        Undo, which brings it all back."""
        if self.item is None or self._all_default():
            return
        snap = self._snapshot()
        before = self.tv.state()
        if self._moving():
            self.seq.reset(self.seq.duration)
            self.tv.sel.clear()
        for r in self.mixer.rows:
            r.reset()
        if self.mixer.music is not None:
            self._remove_music()
        self.mixer.set_sounds([], emit=False)
        self.mixer._changed()
        if self.tv.commit(before, tr("Reset everything")):
            self.tv.fit()
        else:
            self._timeline_edited()
        if self.caption_lines:
            self.caption_lines, self.caption_lang = [], ""
            self._store_captions()
        for k in RESET_KEYS:
            self.s.set(k, DEFAULTS[k])
        self._load_choices()
        self._extras_load(self.item)            # the clip's own changes as when it's opened
        for w, v in ((self.crop_pos, 50), (self.follow_box, False)):
            _set(w, v)
        self._follow_say("")
        self._auto_heard = False
        _set(self.sound, "all")
        self._pick("copy")
        self._edit_changed()
        self._crop_preview()
        self._resets_ui()
        self.notify(tr("Everything is back as it started."), "info", tr("Undo"), lambda: self._restore(snap))

    def _restore(self, snap: dict):
        """Undo for Reset everything (the same clip still open)."""
        if self.item is None or self.item.path != snap["path"]:
            return
        for k, v in snap["settings"].items():
            self.s.set(k, v)
        self._load_choices()
        self._inputs_controls_load()
        _set(self.loud, self.s["export_loud"])
        _set(self.fade_box, float(self.s["export_fade"] or 0.0))
        _set(self.fade_picture, self.s["export_fade_picture"])
        _set(self.size_box, int(self.s["export_short"] or 0))
        _set(self.rate_box, int(self.s["export_fps"] or 0))
        _set(self.codec_box, self.s["export_codec"] or "h264")
        self.caps_mode.set_current(1 if self.s["captions_burn"] else 0, animate=False)
        self._caps_controls_load()
        for w, v in snap["controls"]:
            _set(w, v)
        self.lut_path, self.logo_path, self.zoom_at = snap["lut"], snap["logo"], snap["zoom_at"]
        self.zoom_keys = [list(k) for k in snap.get("zoom_keys", [])]
        self.hide_boxes[:] = [list(b) for b in snap["hide"]]
        self.crop_box = list(snap["crop"]) if snap.get("crop") else None
        self._crop_say()
        titles, ti = snap.get("titles", ([], -1))
        self.titles, self.title_i = [dict(t) for t in titles], ti
        self._title_list()
        pics, pi = snap.get("pics", ([], -1))
        self.pics, self.pic_i = [dict(d) for d in pics], pi
        self._pics_ui()
        lines, lang = snap["captions"]
        if lines:
            self.caption_lines, self.caption_lang = [list(x) for x in lines], lang
            self._store_captions()
        before = self.tv.state()
        self.tv.restore(snap["timeline"])
        for r in self.mixer.rows:
            vol, mute, solo = snap["tracks"].get(r.index, (r.default_vol, not r.default_on, r.default_picked))
            r.volume.setValue(vol)
            r.mute.setChecked(mute)
            r.solo.setChecked(solo)
        if snap["music"] is not None:
            music, vol, mute = snap["music"]
            self._use_music(music.path, music)
            if self.mixer.music_row is not None:
                self.mixer.music_row.volume.setValue(vol)
                self.mixer.music_row.mute.setChecked(mute)
        self.mixer._changed()
        if self.tv.commit(before, tr("Undo: reset everything")):
            self.tv.fit()
        else:
            self._timeline_edited()
        sound, auto = snap["sound"]
        _set(self.sound, sound)
        self._auto_heard = auto
        self._pick(snap["settings"]["export_preset"])
        if self.follow_box.isChecked() and self._follow_for != self.item.path:
            self._follow_find(self.item)        # found again, if it was forgotten in between
        self._edit_changed()
        self._crop_preview()
        self._resets_ui()
        self.notify(tr("Everything is back as it was."), "good")

    # ================================================================ state
    def _edit(self) -> edits.Edit:
        """Everything changed, for the save."""
        e = edits.Edit()
        e.keep = self.seq.parts()
        e.fx = self.mixer.export_fx(self.sound.currentData() == "heard")
        e.music = self.mixer.edit_music()
        e.sounds = self.mixer.edit_sounds()
        e.loud = self.loud.isChecked() and self.preset != "gif"
        e.fade = float(self.fade_box.currentData() or 0.0)
        e.fade_picture = self.fade_picture.isChecked() and e.fade > 0
        z = float(self.zoom_box.currentData() or 1.0)
        e.zoom = (z, self.zoom_x.value() / 100, self.zoom_y.value() / 100) if z > 1 else None
        e.zoom_move = (self.zoom_move.currentData() or "") if e.zoom else ""
        e.zoom_at = self.zoom_at
        if self.zoom_move.currentData() == "keys" and self.zoom_keys:
            keys = []
            for t, f, x, y in self.zoom_keys:            # the points in the part's time; those in parts left out go
                out = self.seq.to_out(t) if self.seq.pieces else t
                if out is not None:
                    keys.append((float(out), float(f), float(x), float(y)))
            most = max((k[1] for k in keys), default=1.0)
            e.zoom = (most, keys[0][2], keys[0][3]) if most > 1 and keys else None
            e.zoom_move, e.zoom_keys = ("keys", keys) if e.zoom else ("", [])
        e.hide = [tuple(b) for b in self.hide_boxes]
        e.crop = tuple(self.crop_box) if self.crop_box else None
        e.cut_look = self.cut_look.currentData() or "none"
        e.bar = (self.bar_box.currentData() or "") if self.preset != "gif" else ""
        if self.fill.currentData() == "split" and 0 < self._frame_aspect() < 1:
            t, b, sh = self._split_now()
            e.split = (tuple(t), tuple(b), sh)
        if self.logo_path and os.path.exists(self.logo_path):
            e.logo = edits.Logo(self.logo_path, self.logo_where.currentData() or "br", self.logo_size.value() / 100,
                                self.logo_strength.value() / 100)
        e.follow = self._follow_part()
        e.bright, e.contrast, e.sat = self.bright.value(), self.contrast.value(), self.sat.value()
        e.lut = self.lut_path if self.lut_path and os.path.exists(self.lut_path) else ""
        e.sharpen = self.sharpen.isChecked()
        aspect = self._out_aspect()
        e.stickers = [edits.Sticker(d["path"], d["x"], d["y"], d["size"], d["start"], d["end"], d["move"],
                                    d.get("opacity", 1.0)) for d in self.pics if os.path.exists(d["path"])]
        e.titles = [edits.Title(t["text"], t["x"], t["y"], t["size"], t["colour"], t["look"], t["start"], t["end"],
                                t["move"], self._wrap(t["text"], t["size"], aspect, t.get("font", ""),
                                                      t.get("bold", True)),
                                font=t.get("font", ""), bold=t.get("bold", True))
                    for t in self.titles if t["text"].strip()]
        e.caption_font = self.s["captions_font"] or ""
        e.caption_look = self.s["captions_look"] if self.s["captions_look"] in ("line", "words") else "line"
        e.caption_colour = self.s["captions_colour"] or "#FFD400"
        e.caption_y = min(0.95, max(0.05, int(self.s["captions_y"]) / 100))
        e.caption_size = min(0.2, max(0.02, int(self.s["captions_size"]) / 1000))
        e.captions = [tuple(x) for x in self.caption_lines]
        e.captions_burn = self.caps_mode.current == 1 or self.preset == "gif"
        e.captions_lang = self.caption_lang if self.caption_lang not in ("", "auto") else ""
        e.smooth = self.smooth.isChecked() and self._slowed()
        e.codec = self.codec_box.currentData() or "h264"
        e.short = int(self.size_box.currentData() or 0)
        e.fps = int(self.rate_box.currentData() or 0)
        e.inputs = self._inputs_edit()
        return e

    def _edit_changed(self):
        self._extras_state()
        self._preview_picture()
        self._update_hint()

    def _extras_state(self):
        """Which of the changes count for the way it's saved."""
        p = self.preset
        copy, audio, gif = p == "copy", p == "audio", p == "gif"
        tgt = exporter.TARGET.get(self.target.currentData() or "", exporter.TARGETS[0])
        self.size_row.setVisible(p in ("high", "share"))
        self.rate_row.setVisible(p in ("high", "share"))
        self.codec_row.setVisible(p == "high" or (p == "share" and tgt.key == "youtube"))
        self.cut_row.setVisible(not copy and not audio and self.item is not None and
                                self.item.kind not in ("screenshot", "audio"))
        self.bar_row.setVisible(self.cut_row.isVisibleTo(self.cut_row.parentWidget()) and not gif)
        self.smooth_row.setVisible(not copy and not audio and self._slowed())
        pic = not copy and not audio and self.item is not None and self.item.kind not in ("screenshot", "audio")
        for f in (self.crop_fold, self.zoom_fold, self.colour_fold, self.text_fold, self.pics_fold, self.hide_fold,
                  self.logo_fold, self.inputs_fold):
            f.setEnabled(pic)
            f.setToolTip("" if pic else tr("Same quality keeps the picture as it was recorded: choose High quality, "
                                        "For sharing or GIF to change it") if copy else "")
        keyed = self.zoom_move.currentData() == "keys"
        zoomed = float(self.zoom_box.currentData() or 1.0) > 1 or keyed
        self.zoom_x_row.setVisible(zoomed)
        self.zoom_y_row.setVisible(zoomed)
        self.zoom_move_row.setVisible(zoomed)
        self.zoom_at_row.setVisible(zoomed and self.zoom_move.currentData() == "at")
        self.zoom_keys_row.setVisible(keyed)
        self.zoom_keys_note.setVisible(keyed and len(self.zoom_keys) < 2)
        self._zoom_keys_ui()
        self.zoom_at_text.setText(_clock(self.zoom_at))
        cur = getattr(self, "pic_overlay", None)
        chosen = cur.current if cur is not None and 0 <= cur.current < len(self.hide_boxes) else -1
        self.hide_style_row.setVisible(chosen >= 0)
        self.hide_remove.setVisible(chosen >= 0)
        self.hide_add.setText(tr("Add a box") if not self.hide_boxes else tr("Add another box"))
        self.hide_fold.head.setText(tr("Hide parts of the picture ({count})", count=len(self.hide_boxes)) if self.hide_boxes else
                                    tr("Hide parts of the picture"))
        n = sum(1 for t in self.titles if t["text"].strip())
        self.text_fold.head.setText(tr("Text on the picture ({count})", count=n) if n else tr("Text on the picture"))
        has = self._title_now() is not None
        for w in self.title_rows:
            w.setVisible(has)
        self.text_pick_row.setVisible(len(self.titles) > 1)
        self.text_add.setText(tr("Add words") if not self.titles else tr("Add more words"))
        self.pics_fold.head.setText(tr("Pictures on the video ({count})", count=len(self.pics)) if self.pics else
                                    tr("Pictures on the video"))
        self.pic_add.setText(tr("Add a picture…") if not self.pics else tr("Add another picture…"))
        has_logo = bool(self.logo_path)
        for w in self.logo_rows:
            w.setVisible(has_logo)
        self.logo_btn.setText(Path(self.logo_path).name if has_logo else tr("Choose a picture…"))
        self.lut_btn.setText(Path(self.lut_path).stem if self.lut_path else tr("Choose a look…"))
        self.colour_reset.setVisible(bool(self.bright.value() or self.contrast.value() or self.sat.value() or
                                          self.lut_path or self.sharpen.isChecked()))
        self.loud.setEnabled(not gif)
        target = edits.LOUD_SOUND if audio else edits.LOUD_VIDEO
        self.loud_note.setText(tr("Evened out to {target:g} LUFS, the loudness ", target=target) +
                               (tr("podcasts and music sites use.") if audio else tr("YouTube, Discord and most sites use.")))
        self.loud_note.setVisible(self.loud.isChecked() and not gif)
        fade = float(self.fade_box.currentData() or 0.0) > 0
        self.fade_picture_row.setVisible(fade and not copy and not audio)

    # ================================================================ the pieces
    def _parts_ui(self):
        """Under Mark In and Mark Out: how long the part saved is, the pieces, and the ways back."""
        seq = self.seq
        n = len(seq.pieces)
        moving = self.item is not None and self.item.kind != "screenshot" and n > 0
        text = ""
        if moving:
            gone = sum(1 for p in seq.pieces if not p.on)
            bits = [tr("{out_length:.1f} s saved", out_length=seq.out_length())]
            if n > 1:
                bits.append(trn("{n} piece", "{n} pieces", n) + (tr(", {gone} left out", gone=gone) if gone else ""))
            text = "  \u00b7  ".join(bits)
        self.parts_note.setText(text)
        self.parts_note.setVisible(bool(text))
        self.clear_btn.setVisible(moving and seq.has_range())
        self.over_btn.setVisible(moving and not seq.is_whole())

    def _extras_tick(self, t: float):
        """As the clip plays: the text on the picture while it's shown, a zoom or crop that moves, the command
        history."""
        self._preview_text(t)
        self._preview_cut(t)
        self._inputs_preview(t)
        self._zoom_follow(t)
        if getattr(self, "_pic_moves", False):
            self._crop_preview(moving=True)

    # ================================================================ zoom that moves; parts hidden; a picture on top
    def _zoom_move_changed(self, _i=0):
        if self.zoom_move.currentData() == "at" and not self.zoom_at:
            self._zoom_at_here()
            return
        if self.zoom_move.currentData() == "keys" and not self.zoom_keys:
            self._zoom_key_set()                    # the zoom as it is now: the first point
        self._edit_changed()

    # ---------------------------------------------------------------- zoom points
    def _zoom_t(self) -> float:
        return float(self.tv.pos if self.seq.pieces else (self.view.time if self.view is not None else 0.0))

    def _zoom_key_index(self, t: float | None = None) -> int:
        """The point at the playhead (within half a frame), or -1."""
        t = self._zoom_t() if t is None else t
        tol = 0.5 / max(1.0, float(getattr(self.tv, "fps", 60.0) or 60.0))
        for i, k in enumerate(self.zoom_keys):
            if abs(k[0] - t) <= tol:
                return i
        return -1

    def _zoom_key_set(self):
        """The zoom's controls as they are now, as the point at the playhead (a new one if there's none)."""
        k = [self._zoom_t(), float(self.zoom_box.currentData() or 1.0), self.zoom_x.value() / 100,
             self.zoom_y.value() / 100]
        i = self._zoom_key_index(k[0])
        if i >= 0:
            self.zoom_keys[i][1:] = k[1:]
        elif len(self.zoom_keys) < edits.ZOOM_KEYS_MAX:
            self.zoom_keys.append(k)
            self.zoom_keys.sort(key=lambda x: x[0])
        else:
            self.notify(tr("A zoom can move along {n} points at most.", n=edits.ZOOM_KEYS_MAX), "warn")

    def _zoom_control(self):
        """The zoom, across or down changed by hand: along points, that's a point at the playhead."""
        if self.zoom_move.currentData() == "keys":
            self._zoom_key_set()
        self._edit_changed()

    def _zoom_keys_ui(self):
        n = len(self.zoom_keys)
        self.zoom_keys_text.setText(trn("{n} point", "{n} points", n))
        t = self._zoom_t()
        self.zoom_prev.setEnabled(any(k[0] < t - 1e-3 for k in self.zoom_keys))
        self.zoom_next.setEnabled(any(k[0] > t + 1e-3 for k in self.zoom_keys))
        self.zoom_key_remove.setVisible(self._zoom_key_index(t) >= 0)

    def _zoom_key_go(self, step: int):
        t = self._zoom_t()
        times = [k[0] for k in self.zoom_keys]
        to = max((x for x in times if x < t - 1e-3), default=None) if step < 0 else \
            min((x for x in times if x > t + 1e-3), default=None)
        if to is not None:
            self._seek(to)
            self._zoom_follow(to)

    def _zoom_key_remove(self):
        i = self._zoom_key_index()
        if i >= 0:
            del self.zoom_keys[i]
            self._zoom_follow(self._zoom_t())
            self._edit_changed()

    def _zoom_keys_clear(self):
        self.zoom_keys.clear()
        self._edit_changed()

    def _zoom_follow(self, t: float):
        """Along points: the zoom's controls show where it is at t (not while one is being dragged)."""
        if self.zoom_move.currentData() != "keys" or not self.zoom_keys:
            return
        if self.zoom_x.isSliderDown() or self.zoom_y.isSliderDown() or self.zoom_box.view().isVisible():
            return
        f, x, y = edits.zoom_keys_at([tuple(k) for k in self.zoom_keys], t)
        near = min((v for v, _n in ZOOMS), key=lambda v: abs(v - f))
        _set(self.zoom_box, near)
        _set(self.zoom_x, int(round(x * 100)))
        _set(self.zoom_y, int(round(y * 100)))
        self._zoom_keys_ui()

    def _zoom_at_here(self):
        t = self.view.time if self.view is not None else 0.0
        out = self.seq.to_out(t) if self.seq.pieces else t
        self.zoom_at = max(0.0, float(out or 0.0))
        self._edit_changed()

    # ================================================================ the free crop
    def _build_crop(self, il):
        """Crop: the part of the picture kept, any shape (one side longer than the other) or held to one."""
        self.crop_box: list | None = None
        self.crop_fold = Fold(tr("Crop"), self.s, "editor_fold_crop")
        self.crop_fold.toggled.connect(lambda on: self._fold_mode("crop", on))
        note = theme.label(tr("Drag an edge or a corner on the picture: each side moves on its own. The whole picture "
                              "shows while this is open."), "Caption", "dim")
        note.setWordWrap(True)
        self.crop_shape = _combo([(k, name) for k, name, _a in edits.CROP_SHAPES], tr("The crop's shape"))
        self.crop_shape.setToolTip(tr("Any shape, or one kept as you drag"))
        self.crop_shape.currentIndexChanged.connect(lambda _: self._crop_shape_changed())
        self.crop_size = theme.label(tr("All of it"), "Body")
        self.crop_size.setFont(look.tabular("Body"))
        self.crop_fold.lay.addWidget(note)
        self.crop_fold.lay.addWidget(self._r_value(labelled(tr("Shape"), self.crop_shape, LABEL_W), tr("Shape"),
                                                   self.crop_shape, "free"))
        self.crop_fold.lay.addWidget(self._resettable(labelled(tr("Kept"), self.crop_size, LABEL_W), tr("Crop"),
                                                      lambda: not self.crop_box, self._crop_none))
        il.addWidget(self.crop_fold)

    def _crop_lock(self) -> float:
        """The crop's shape held (width over height, in pixels), 0 for any."""
        k = self.crop_shape.currentData() or "free"
        return next((a for key, _n, a in edits.CROP_SHAPES if key == k), 0.0)

    def _pic_aspect(self) -> float:
        it = self.item
        return it.width / max(1, it.height) if it is not None and it.width else 16 / 9

    def _crop_shape_changed(self):
        """A shape chosen: the crop made that shape about its middle (as big as it can be where it is)."""
        lock = self._crop_lock()
        if lock and self.item is not None:
            box = edits.fit_box(self.crop_box or [0.0, 0.0, 1.0, 1.0], lock, self._pic_aspect())
            self._crop_set(box)
        else:
            self._preview_picture()
        self._resets_ui()

    def _crop_set(self, box):
        """The crop now this box (shares of the picture); all of it is no crop."""
        b = [round(float(v), 5) for v in box[:4]] if box else None
        if b and b[0] <= 0.002 and b[1] <= 0.002 and b[0] + b[2] >= 0.998 and b[1] + b[3] >= 0.998:
            b = None
        self.crop_box = b
        self._crop_say()
        self._picture_state()
        self._edit_changed()
        self._resets_ui()

    def _crop_none(self):
        _set(self.crop_shape, "free")
        self._crop_set(None)

    def _crop_say(self):
        """How much of the picture is kept, in pixels (beside Kept, and under the crop on the picture)."""
        it = self.item
        r = edits.crop_px(self.crop_box, it.width, it.height) if it is not None and it.width and self.crop_box else None
        text = f"{r[2]} × {r[3]}" if r else tr("All of it")
        self.crop_size.setText(text)
        self.crop_fold.head.setText(tr("Crop ({size})", size=f"{r[2]} × {r[3]}") if r else tr("Crop"))
        ov = getattr(self, "pic_overlay", None)
        if ov is not None:
            ov.crop_label = f"{r[2]} × {r[3]}" if r else ""

    # ================================================================ two parts one above the other
    def _build_split(self, il, at: int):
        """Under Fill, for "Two parts": where each part is in the picture, and how much of the height the top one
        takes. The layout is kept for the next clip (a camera is in the same place every time)."""
        self._overlay_mode = ""
        self.split_rows = []
        note = theme.label(tr("Drag the two boxes on the picture: what's in the top one fills the top of the video, "
                              "the bottom one the rest. A camera above a game, for example."), "Caption", "dim")
        note.setWordWrap(True)
        self.split_place = button(tr("Place the parts"), "ghost", "edit")
        self.split_place.setCheckable(True)
        self.split_place.setToolTip(tr("Shows the whole picture with the two boxes to drag"))
        self.split_place.toggled.connect(lambda on: self._set_overlay_mode("split" if on else ""))
        self.split_swap = button(tr("Swap"), "ghost", "swap")
        self.split_swap.setToolTip(tr("The top part below and the bottom part on top"))
        self.split_swap.clicked.connect(self._split_swap)
        place = QWidget()
        pl = QHBoxLayout(place)
        pl.setContentsMargins(LABEL_W + 8, 0, 0, 0)
        pl.setSpacing(8)
        pl.addWidget(self.split_place)
        pl.addWidget(self.split_swap)
        pl.addStretch(1)
        self._resettable(place, tr("Where the parts are"), lambda: not self.s["export_split"], self._split_reset)
        self.split_share = _slider(int(edits.SPLIT_SHARES[0] * 100), int(edits.SPLIT_SHARES[1] * 100), 40,
                                   tr("How much of the height the top part takes"))
        self.split_share.setToolTip(tr("How much of the video's height the top part takes"))
        self.split_share.valueChanged.connect(lambda v: self._split_store(share=v / 100))
        share_row = self._r_value(labelled(tr("Top"), self.split_share, LABEL_W), tr("Top"), self.split_share, 40)
        nb = QWidget()
        nl = QVBoxLayout(nb)
        nl.setContentsMargins(LABEL_W + 8, 0, 0, 0)
        nl.addWidget(note)
        for i, w in enumerate((nb, place, share_row)):
            il.insertWidget(at + i, w)
            w.hide()
            self.split_rows.append(w)

    def _split_now(self) -> tuple:
        """The layout as it is now, each box the shape of its part of the video."""
        it = self.item
        w, h = (it.width, it.height) if it is not None and it.width else (1920, 1080)
        cw, ch = edits.cropped_size(edits.Edit(crop=tuple(self.crop_box) if self.crop_box else None), w, h)
        saved = self.s["export_split"]
        ok = isinstance(saved, list) and len(saved) == 3 and all(isinstance(b, list) and len(b) == 4 for b in saved[:2])
        return edits.split_fitted(saved if ok else None, self._frame_aspect() or 9 / 16, cw / max(1, ch))

    def _split_store(self, top=None, bottom=None, share=None):
        t, b, sh = self._split_now()
        self.s.set("export_split", [[round(v, 5) for v in (top or t)], [round(v, 5) for v in (bottom or b)],
                                    round(share if share is not None else sh, 4)])
        self._edit_changed()
        self._resets_ui()

    def _split_swap(self):
        t, b, sh = self._split_now()
        self._split_store(top=b, bottom=t, share=1 - sh)
        _set(self.split_share, round((1 - sh) * 100))

    def _split_reset(self):
        self.s.set("export_split", [])
        _set(self.split_share, 40)
        self._edit_changed()

    # ================================================================ what's placed on the picture
    def _fold_mode(self, kind: str, on: bool):
        """Crop or Hide parts opened (their boxes placed on the picture) or closed (another open one's, or none)."""
        if on:
            self._overlay_mode = kind
        elif self._overlay_mode == kind:
            self._overlay_mode = next((k for k, f in (("crop", self.crop_fold), ("hide", self.hide_fold),
                                                      ("text", self.text_fold), ("pics", self.pics_fold))
                                       if k != kind and f.is_open), "")
        self._mode_ui()
        self._edit_changed()
        self._crop_preview()

    def _set_overlay_mode(self, mode: str):
        self._overlay_mode = mode
        self._mode_ui()
        self._preview_picture()

    def _mode_ui(self):
        b = getattr(self, "split_place", None)
        if b is not None and b.isChecked() != (self._overlay_mode == "split"):
            b.blockSignals(True)
            b.setChecked(self._overlay_mode == "split")
            b.blockSignals(False)

    def _overlay_want(self, pic: bool) -> str:
        """What's being placed on the picture now: the mode chosen last, if it still can be."""
        m = self._overlay_mode if pic else ""
        if m == "hide" and not (self.hide_fold.is_open and self.hide_fold.isEnabled()):
            return ""
        if m == "crop" and not (self.crop_fold.is_open and self.crop_fold.isEnabled()):
            return ""
        if m == "text" and not (self.text_fold.is_open and self.text_fold.isEnabled()):
            return ""
        if m == "pics" and not (self.pics_fold.is_open and self.pics_fold.isEnabled() and self.pics):
            return ""
        if m == "split" and not (self.fill.currentData() == "split" and 0 < self._frame_aspect() < 1):
            return ""
        return m

    def _overlay_sync(self, ov, mode: str):
        """The overlay's boxes as the clip has them (not while one is being dragged)."""
        if ov._drag is not None:
            return
        ov.boxes = self.hide_boxes
        ov.crop_box = list(self.crop_box or [0.0, 0.0, 1.0, 1.0])
        ov.crop_lock = self._crop_lock()
        if mode == "split":
            t, b, sh = self._split_now()
            ov.split_boxes = [list(t), list(b)]
            ov.split_locks = list(edits.split_slots(self._frame_aspect() or 9 / 16, sh))
        if ov.mode != mode:
            ov.set_mode(mode)

    def _overlay_changed(self):
        """A box on the picture moved or sized."""
        ov = self.pic_overlay
        if ov.mode == "crop":
            self._crop_set(ov.crop_box)
        elif ov.mode == "split":
            self._split_store(top=ov.split_boxes[0], bottom=ov.split_boxes[1])
        elif ov.mode == "text":
            self._title_load_fields()
            self._edit_changed()
        elif ov.mode == "pics":
            self._pics_ui()
            self._edit_changed()
        else:
            self._edit_changed()

    def _overlay_chosen(self, i: int):
        if self.pic_overlay.mode == "hide":
            self._hide_chosen(i)
        elif self.pic_overlay.mode == "text" and 0 <= i < len(self.titles):
            self.title_i = i
            self._title_list()
            self._edit_changed()
        elif self.pic_overlay.mode == "pics" and 0 <= i < len(self.pics):
            self.pic_i = i
            self._pics_ui()
            self._edit_changed()
        else:
            self.pic_overlay.update()

    def _hide_add(self):
        n = len(self.hide_boxes)
        style = self.hide_style.currentData() or "blur"
        self.hide_boxes.append([0.35 + 0.04 * (n % 5), 0.35 + 0.04 * (n % 5), 0.3, 0.2, style])
        if not self.hide_fold.is_open:
            self.hide_fold.set_open(True)
        if getattr(self, "pic_overlay", None) is not None:
            self.pic_overlay.current = len(self.hide_boxes) - 1
        self._hide_chosen(len(self.hide_boxes) - 1)

    def _hide_chosen(self, i: int):
        if 0 <= i < len(self.hide_boxes):
            _set(self.hide_style, self.hide_boxes[i][4])
        self._edit_changed()
        self._crop_preview()

    def _hide_style(self, _i=0):
        ov = getattr(self, "pic_overlay", None)
        i = ov.current if ov is not None else -1
        if 0 <= i < len(self.hide_boxes):
            self.hide_boxes[i][4] = self.hide_style.currentData() or "blur"
            self._edit_changed()

    def _hide_remove(self):
        ov = getattr(self, "pic_overlay", None)
        i = ov.current if ov is not None else -1
        if 0 <= i < len(self.hide_boxes):
            del self.hide_boxes[i]
            ov.current = min(i, len(self.hide_boxes) - 1)
            self._hide_chosen(ov.current)

    def _choose_logo(self):
        start = str(Path(self.logo_path).parent) if self.logo_path else \
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("A picture on top"), start, PICTURES)
        if path:
            if QPixmap(path).isNull():
                self.notify(tr("That picture can't be opened."), "bad")
                return
            self.logo_path = path
            self._edit_changed()

    def _play_from(self, t: float):
        if self.view is not None:
            self._shuttle_reset()
            self._seek(t)
            self.view.set_paused(False)

    def _duplicate(self, uids: list[int]):
        """Copies of the pieces, right after the last of them, selected."""
        seq, tv = self.seq, self.tv
        to = max(seq.by_uid(u) for u in uids) + 1

        def go():
            tv.sel = set(seq.duplicate(uids, to))
        tv.do(tr("Duplicate"), go)

    # ---------------------------------------------------------------- pieces played another way
    def _how_menu(self, m, idx: list[int], uids: list[int], t: float):
        """Speed, backwards, a freeze frame and an instant replay, for the pieces right-clicked."""
        seq = self.seq
        moving = [seq.pieces[j] for j in idx if not seq.pieces[j].hold]
        stills = [seq.pieces[j] for j in idx if seq.pieces[j].hold]
        if moving:
            sm = m.addMenu(tl.icon("speed"), tr("Speed"))
            now = {p.speed for p in moving}
            for v in sq.SPEEDS:
                act = sm.addAction(tr("Normal ({speed})", speed="1×") if v == 1 else f"{v:g}×")
                act.setCheckable(True)
                act.setChecked(now == {v})
                act.triggered.connect(lambda _=False, v=v: self._set_how(tr("Change the speed"),
                                                                         lambda: seq.set_speed(uids, v)))
            back = all(p.back for p in moving)
            act = m.addAction(tl.icon("skip_back"), tr("Play backwards"))
            act.setCheckable(True)
            act.setChecked(back)
            act.triggered.connect(lambda _=False: self._set_how(
                tr("Play forwards") if back else tr("Play backwards"), lambda: seq.set_back(uids, not back)))
        if stills:
            hm = m.addMenu(tl.icon("pause"), tr("Still for"))
            for v in (0.5, 1.0, 2.0, 3.0, 5.0):
                act = hm.addAction(tr("{n} s", n=f"{v:g}"))
                act.setCheckable(True)
                act.setChecked({p.hold for p in stills} == {v})
                act.triggered.connect(lambda _=False, v=v: self._set_how(
                    tr("Change how long it's still"), lambda: self._hold_for(uids, v)))
        if len(idx) == 1 and not stills and t is not None:
            fm = m.addMenu(tl.icon("pause"), tr("Freeze this frame"))
            for v in (1.0, 2.0, 3.0, 5.0):
                fm.addAction(tr("For {n} s", n=f"{v:g}")).triggered.connect(
                    lambda _=False, v=v: self.freeze_frame(t, v))
        if moving:
            rm = m.addMenu(tl.icon("replay"), tr("Instant replay"))
            for v, text in ((1.0, tr("At normal speed")), (0.5, tr("At half speed")), (0.25, tr("At quarter speed"))):
                rm.addAction(text).triggered.connect(lambda _=False, v=v: self._replay(uids, v))
        plain = [seq.pieces[j] for j in idx if not seq.pieces[j].plain and not seq.pieces[j].hold]
        if plain:
            m.addAction(tl.icon("refresh"), tr("Play as recorded")).triggered.connect(
                lambda: self._set_how(tr("Play as recorded"),
                                      lambda: seq.set_speed(uids, 1.0) | seq.set_back(uids, False)))

    def _slowed(self) -> bool:
        """Something's played slower than recorded: the whole clip, or a piece of it."""
        return float(self.speed.currentData() or 1.0) < 1 or any(p.speed < 1 and not p.hold for p in self.seq.pieces)

    def _hold_for(self, uids, v: float) -> bool:
        changed = False
        for p in self.seq.pieces:
            if p.uid in set(uids) and p.hold and abs(p.hold - v) > 1e-6:
                p.hold = v
                changed = True
        if changed:
            self.seq._clamp()
        return changed

    def _set_how(self, what: str, fn):
        """A change to how pieces play: kept for Undo; Same quality can't save it, so High quality is chosen."""
        if self.tv.do(what, fn) is not False:
            self._how_saved()

    def _how_saved(self):
        if self.preset == "copy" and not all(p.plain for p in self.seq.pieces):
            self._pick("high")
            self.notify(tr("Same quality copies the picture as recorded, so it can't change a piece's speed or play "
                           "it backwards: High quality is chosen."), "info")

    def freeze_frame(self, t: float | None = None, hold: float = 2.0):
        """The frame at the playhead held still for a moment (the piece there cut around it)."""
        if not self._moving():
            return
        t = self.tv.pos if t is None else t
        got = []
        self.tv.do(tr("Freeze frame"), lambda: got.append(self.seq.freeze(t, hold)))
        if got and got[0]:
            self.tv.sel = {got[0]}
            self.tv.bump()
            self._how_saved()

    def _replay(self, uids, speed: float):
        got = []
        self.tv.do(tr("Instant replay"), lambda: got.extend(self.seq.replay(uids, speed)))
        if got:
            self.tv.sel = set(got)
            self.tv.bump()
            self._how_saved()

    def _piece_menu(self, lane, i: int, t: float, where):
        """A piece right-clicked in the timeline (on the music's lane: the music's menu)."""
        if i < 0:
            if self.mixer.music_row is not None:
                self._music_menu(self.mixer.music_row, where)
            return
        tv, seq = self.tv, self.seq
        if not 0 <= i < len(seq.pieces):
            return
        piece = seq.pieces[i]
        uids = [p.uid for p in seq.pieces if p.uid in tv.sel] if piece.uid in tv.sel else [piece.uid]
        n = len(uids)
        idx = sorted(seq.by_uid(u) for u in uids)
        rest = len(seq.pieces) - n
        keys = lambda k: hotkeys.tip(self.s, k)     # noqa: E731
        m = QMenu(self)
        m.setToolTipsVisible(True)

        def add(ic: str, text: str, key: str, fn, enabled: bool = True):
            act = m.addAction(tl.icon(ic), text + (f"\t{keys(key)}" if key and keys(key) else ""))
            act.setEnabled(enabled)
            act.triggered.connect(lambda _=False: fn())
            return act

        head = m.addAction(tr("From {short} to {short2} of the recording", short=tl.short(piece.a), short2=tl.short(piece.b)) if n == 1
                           else tr("{n} pieces selected", n=n))
        head.setEnabled(False)
        add("cut", tr("Cut here"), "key_split", lambda: tv.cut_here(t))
        m.addSeparator()
        back = not all(seq.pieces[j].on for j in idx)
        add("eye" if back else "hide", (tr("Keep it again") if n == 1 else tr("Keep them again")) if back else tr("Leave out"),
            "key_drop_part", tv.leave_out)
        add("delete", tr("Delete") if n == 1 else tr("Delete {n} pieces", n=n), "key_ripple_delete", tv.delete_selected, rest > 0)
        add("copy", tr("Duplicate"), "", lambda: self._duplicate(uids))
        add("left", tr("Move to the start"), "", lambda: tv.do(tr("Move"), lambda: seq.move(uids, 0)), idx != list(range(n)))
        add("right", tr("Move to the end"), "", lambda: tv.do(tr("Move"), lambda: seq.move(uids, rest)),
            idx != list(range(rest, len(seq.pieces))))
        m.addSeparator()
        self._how_menu(m, idx, uids, t)
        m.addSeparator()
        add("mark_in", tr("Mark In and Out around it") if n == 1 else tr("Mark In and Out around them"), "key_mark_piece",
            tv.mark_piece)
        add("play", tr("Play it"), "", lambda: self._play_from(seq.span(idx[0])[0]))
        marks = [x for x in tv.markers if piece.a - 1e-3 <= x <= piece.b + 1e-3]
        if marks:
            add("flag", tr("Remove its marker") if len(marks) == 1 else tr("Remove its {count} markers", count=len(marks)), "",
                lambda: self.remove_markers(piece.a, piece.b))
        row = next((r for r in self.mixer.rows if r.lane is lane), None)
        if row is not None and n == 1 and len(seq.pieces) > 1:
            m.addSeparator()
            self._part_items(m, row, piece.a, piece.b, True)
        m.exec(where)

    # ================================================================ the tracks' menus
    def _track_reset(self, row):
        """A track back as it was recorded: its volume, mute, solo and changes."""
        before = self.tv.state()
        row.reset()
        self.mixer._changed()
        self.tv.commit(before, tr("Back as recorded"))

    def _track_change(self, row, fx, what: str):
        """A change in a track, which Undo can take back."""
        before = self.tv.state()
        row.set_fx(fx)
        self.tv.commit(before, what)

    def _part_items(self, m: QMenu, row, a: float, b: float, named: bool):
        """A piece of a track silenced, or turned up or down (a…b: where it is in the recording)."""
        from .clips_page import part_gain, with_part
        g = part_gain(row.fx, a, b)
        sil = m.addAction(theme.icon("mute"), tr("Silence {title} in this piece", title=row.title) if named else tr("Silence this piece"))
        sil.setCheckable(True)
        sil.setChecked(g <= 0)
        sil.triggered.connect(lambda on: self._track_change(row, with_part(row.fx, a, b, 0.0 if on else 1.0),
                                                            tr("Silence a piece") if on else tr("Sound back in a piece")))
        sub = m.addMenu(theme.icon("volume"), tr("{title}'s volume in this piece", title=row.title) if named else tr("This piece's volume"))
        grp = QActionGroup(sub)
        for pct in PART_VOLUMES:
            act = sub.addAction(f"{pct} %" + (tr("  (as recorded)") if pct == 100 else ""))
            act.setCheckable(True)
            act.setChecked(abs(g * 100 - pct) < 0.5)
            grp.addAction(act)
            act.triggered.connect(lambda _=False, v=pct: self._track_change(row, with_part(row.fx, a, b, v / 100),
                                                                            tr("A piece's volume")))

    def _row_menu(self, row):
        if row.role == "music":
            self._music_menu(row)
            return
        if row.role == "sounds":
            m = QMenu(self)
            m.addAction(tl.icon("wave"), tr("Add a sound at the playhead…")).triggered.connect(self._add_sound)
            m.addSeparator()
            m.addAction(tl.icon("delete"), tr("Take away every sound effect")).triggered.connect(
                lambda: self._sounds_do(tr("Take away the sound effects"), []))
            m.exec(row.more.mapToGlobal(row.more.rect().bottomLeft()))
            return
        m = QMenu(self)
        m.setToolTipsVisible(True)
        seq = self.seq
        i = seq.index_at(self.tv.pos) if seq.pieces else -1
        if len(seq.pieces) > 1 and i >= 0:
            p = seq.pieces[i]
            head = m.addAction(tr("The piece at the playhead: {short} to {short2} of the recording", short=tl.short(p.a), short2=tl.short(p.b)))
            head.setEnabled(False)
            self._part_items(m, row, p.a, p.b, False)
        else:
            hint = m.addAction(theme.icon("cut"), tr("Cut the clip first ({tip}) to silence or turn down a piece", tip=hotkeys.tip(self.s, 'key_split')))
            hint.setEnabled(False)
        m.addSeparator()
        clean = m.addMenu(theme.icon("equalizer"), tr("Clean up"))
        clean.setToolTipsVisible(True)
        for key, name, text in edits.CLEAN:
            act = clean.addAction(name)
            act.setCheckable(True)
            act.setChecked(key in row.fx.clean)
            act.setToolTip(text)
            act.triggered.connect(lambda on, k=key: self._clean(row, k, on))
        off = row.fx.offset
        mv = m.addAction(theme.icon("stopwatch"), tr("Move in time…") + (
            (tr("  ({ms:.0f} ms later)", ms=off * 1000) if off > 0 else tr("  ({ms:.0f} ms earlier)", ms=-off * 1000))
            if off else ""))
        mv.triggered.connect(lambda: self._offset(row))
        m.addSeparator()
        back = m.addAction(theme.icon("refresh"), tr("Back as recorded"))
        back.setToolTip(tr("Its volume, mute and every change in it, as it was recorded"))
        back.setEnabled(not row.is_default())
        back.triggered.connect(lambda: self._track_reset(row))
        m.exec(row.more.mapToGlobal(QPoint(0, row.more.height())))

    def _clean(self, row, key: str, on: bool):
        keys = [k for k in row.fx.clean if k != key]
        if on:
            if key in ("strong", "light"):              # one kind of noise removal at a time
                keys = [k for k in keys if k not in ("strong", "light")]
            keys.append(key)
        order = [k for k, _n, _t in edits.CLEAN]
        self._track_change(row, _replace(row.fx, clean=sorted(keys, key=order.index)), tr("Clean up"))

    def _offset(self, row):
        was = row.fx
        before = self.tv.state()
        d = OffsetDialog(self.window(), row.title, was.offset, toggle=self._toggle)
        d.moved.connect(lambda s: row.set_fx(_replace(row.fx, offset=s)))
        if d.exec():
            self.tv.commit(before, tr("Move in time"))
        else:
            row.set_fx(was)

    # ================================================================ music
    # ================================================================ sound effects
    def _add_sound(self):
        if not self._moving():
            return
        start = self.s["editor_sfx_dir"] or self.s["editor_music_dir"] or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.MusicLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("A sound effect at the playhead"), start, SOUND_FILES)
        if not path:
            return
        path = os.path.normpath(path)
        self.s.set("editor_sfx_dir", str(Path(path).parent))
        self.add_sound(path)

    def add_sound(self, path: str, at: float | None = None) -> bool:
        """A sound effect heard at a moment of the saved part (the playhead's, unless at is given)."""
        info = exporter._streams(path)
        if not info.get("audio"):
            self.notify(tr("There's no sound in {name}.", name=Path(path).name), "warn")
            return False
        at = self._out_now() if at is None else at
        snd = edits.Sound(path, round(max(0.0, at), 3), 1.0, float(info.get("duration") or 0.0))
        self._sounds_do(tr("Add a sound"), self.mixer.sounds + [snd])
        return True

    def _sounds_do(self, what: str, sounds: list):
        """The sound effects changed (kept for Undo), heard so in the player."""
        before = self.tv.state()
        self.mixer.set_sounds(sounds, emit=False)
        self._sound_aids_wanted()
        self.tv.commit(before, what)
        self.mixer._changed()

    def _sound_aids_wanted(self):
        """Each sound effect's file in the player, beside the clip (once each)."""
        if self.view is None:
            return
        for x in self.mixer.sounds:
            if self._sound_aids.get(x.path) is None:
                self._sound_aids[x.path] = self.view.add_audio(x.path)

    def _sound_moved(self, j: int, at: float):
        if 0 <= j < len(self.mixer.sounds):
            new = list(self.mixer.sounds)
            new[j] = _replace(new[j], at=round(max(0.0, at), 3))
            self._sounds_do(tr("Move a sound"), new)

    def _sound_menu(self, j: int, where):
        sounds = self.mixer.sounds
        if not 0 <= j < len(sounds):
            return
        x = sounds[j]
        m = QMenu(self)
        head = m.addAction(Path(x.path).stem)
        head.setEnabled(False)

        def change(what: str, **kw):
            new = list(self.mixer.sounds)
            new[j] = _replace(new[j], **kw)
            self._sounds_do(what, new)

        at = self.seq.from_out(x.at) if self.seq.pieces else x.at
        m.addAction(tl.icon("play"), tr("Play from here")).triggered.connect(
            lambda: at is not None and self._play_from(at))
        here = self._out_now()
        m.addAction(tl.icon("left"), tr("Move it to the playhead")).triggered.connect(
            lambda: change(tr("Move a sound"), at=round(here, 3)))
        vm = m.addMenu(tl.icon("volume"), tr("Volume"))
        for v in (25, 50, 75, 100, 150, 200):
            act = vm.addAction(f"{v} %")
            act.setCheckable(True)
            act.setChecked(abs(x.gain * 100 - v) < 0.5)
            act.triggered.connect(lambda _=False, v=v: change(tr("Change a sound's volume"), gain=v / 100))
        m.addAction(tl.icon("copy"), tr("Again at the playhead")).triggered.connect(
            lambda: self._sounds_do(tr("Add a sound"), self.mixer.sounds + [_replace(x, at=round(here, 3))]))
        m.addSeparator()
        m.addAction(tl.icon("delete"), tr("Remove")).triggered.connect(
            lambda: self._sounds_do(tr("Remove a sound"), [y for k, y in enumerate(self.mixer.sounds) if k != j]))
        m.exec(where)

    def _add_music(self):
        start = self.s["editor_music_dir"] or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.MusicLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("Music under the clip"), start, SOUND_FILES)
        if not path:
            return
        path = os.path.normpath(path)
        self.s.set("editor_music_dir", str(Path(path).parent))
        self._use_music(path)

    def _use_music(self, path: str, was: edits.Music | None = None):
        """A song under the clip (was: as it was before, where it starts and fades, for Undo)."""
        old, self._music_aid = self._music_aid, None
        self.mixer.set_music(path, emit=False)
        if was is not None and self.mixer.music is not None:
            self.mixer.music = _replace(self.mixer.music, start=was.start, fade=was.fade, duck=was.duck)
            self.mixer._music_shift()
        if self.view is not None:
            self._music_aid = self.view.add_audio(path)
        self.mixer._changed()
        self._timeline_ui()
        if old is not None and old != self._music_aid and self.view is not None:
            self._sound_apply.stop()
            self._sound_changed()               # the mix with the new song first, then the old one goes
            self.view.remove_audio(old)

        def work():
            levels = exporter.track_levels(path, 1)
            self._ready.emit(lambda: self.mixer.music is not None and self.mixer.music.path == path and
                             self.mixer.set_music_levels(levels[0] if levels else []))
        threading.Thread(target=work, daemon=True).start()

    def _remove_music(self):
        aid, self._music_aid = self._music_aid, None
        self.mixer.set_music(None)
        self._sound_apply.stop()
        self._sound_changed()                   # the mix without it first: mpv keeps a track a mix still names
        if self.view is not None and aid is not None:
            self.view.remove_audio(aid)

    def _music_menu(self, row, where=None):
        mu = self.mixer.music
        if mu is None:
            return
        m = QMenu(self)
        here = self.seq.to_out(self.tv.pos) if self.seq.pieces else None
        at_start = m.addAction(tr("Start it with the part"))
        at_start.setCheckable(True)
        at_start.setChecked(mu.start <= 0)
        at_start.triggered.connect(lambda: self.mixer.set_music_options(start=0.0))
        at_here = m.addAction(tr("Start it here, at the playhead") + (tr("  ({clock} in)", clock=_clock(here)) if here else ""))
        at_here.setCheckable(True)
        at_here.setChecked(mu.start > 0)
        at_here.setEnabled(bool(here))
        at_here.triggered.connect(lambda: self.mixer.set_music_options(start=float(here or 0.0)))
        fade = m.addAction(tr("Fade it out at the end"))
        fade.setCheckable(True)
        fade.setChecked(mu.fade)
        fade.triggered.connect(lambda on: self.mixer.set_music_options(fade=bool(on)))
        if self.mixer._role("mic") is not None:
            duck = m.addAction(tr("Make it quieter while you talk"))
            duck.setCheckable(True)
            duck.setChecked(mu.duck)
            duck.triggered.connect(lambda on: self.mixer.set_music_options(duck=bool(on)))
        m.addSeparator()
        m.addAction(theme.icon("replace"), tr("Another song…")).triggered.connect(self._add_music)
        m.addAction(theme.icon("delete"), tr("Remove the music")).triggered.connect(self._remove_music)
        m.exec(where if where is not None else row.more.mapToGlobal(QPoint(0, row.more.height())))

    # ================================================================ the picture
    def _choose_lut(self):
        start = str(Path(self.lut_path).parent) if self.lut_path else (self.s["editor_lut_dir"] or "")
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("A colour look"), start, tr("Colour looks (*.cube)"))
        if path:
            self.lut_path = os.path.normpath(path)
            self.s.set("editor_lut_dir", str(Path(path).parent))
            self._edit_changed()

    def _colour_reset(self):
        for w in (self.bright, self.contrast, self.sat):
            _set(w, 0)
        _set(self.sharpen, False)
        self.lut_path = ""
        self._edit_changed()

    def _preview_picture(self):
        """The player shows the picture as it will be saved: zoom and upright crop, colour, look, sharper, text."""
        if self.view is None:
            return
        it = self.item
        pic = it is not None and it.kind not in ("screenshot", "audio") and self.preset not in ("copy", "audio")
        e = self._edit() if pic else edits.Edit()
        ov = getattr(self, "pic_overlay", None)
        mode = self._overlay_want(pic)
        if ov is not None:
            self._overlay_sync(ov, mode)
        self._pic_moves = pic and not mode and bool((e.zoom and e.zoom_move) or e.follow)
        self._crop_preview()
        self.view.set_colour(e.bright, e.contrast, e.sat)
        f = []
        if e.lut:
            f.append(f"lut3d=file={edits.esc(e.lut)}")
        if e.sharpen:
            f.append("unsharp=5:5:0.6:5:5:0")
        hidden = edits.hide_graph(e.hide, it.width, it.height) if pic and it.width else ""
        framed = ""
        fa = self._frame_aspect() if pic and it.width else 0.0
        if fa and not mode:                         # blurred sides, black bars or two parts: the frame as saved
            framed = edits.frame_preview(e, it.width, it.height, self.fill.currentData() or "crop", fa)
        self.view.set_filters(",".join(x for x in [hidden, framed, *f] if x))
        if ov is not None:
            if e.logo is not None:
                if self._logo_pix is None or self._logo_pix[0] != e.logo.path:
                    self._logo_pix = (e.logo.path, QPixmap(e.logo.path))
                ov.set_logo(self._logo_pix[1], e.logo.where, e.logo.size, e.logo.opacity)
            else:
                ov.set_logo(None)
        self._text_shown = None
        self._preview_text(self.view.time)
        self._inputs_rows = None
        self._inputs_preview(self.view.time)

    def _preview_text(self, t: float):
        """The words on the video at this moment (the player's time), drawn over the picture as the save has them."""
        ov = getattr(self, "pic_overlay", None)
        if self.view is None or ov is None:
            return
        if self._text_shown is None:
            self.view.set_text("")                      # (words drawn by mpv before 1.4)
            self._text_shown = True
        it = self.item
        shown, words = [], None
        if it is not None and it.width and self.preset not in ("copy", "audio") and \
                it.kind not in ("screenshot", "audio"):
            out = self.seq.to_out(t) if self.seq.pieces else None
            total = self._out_len()
            placing = ov.mode == "text"
            aspect = self._out_aspect()
            for i, d in enumerate(self.titles):
                if not d["text"].strip():
                    continue
                a = float(d["start"])
                b = float(d["end"]) if d["end"] and d["end"] > a else total
                now = out is not None and a <= out < b
                if now or (placing and i == self.title_i):      # placing: the one chosen too, whenever it shows
                    shown.append({**d, "i": i, "lines": self._wrap(d["text"], d["size"], aspect, d.get("font", ""),
                                                                    d.get("bold", True)),
                                  "age": out - a if now else 9.0, "length": b - a if now else 99.0})
            if out is not None and self.caption_lines and self.s["captions_look"] == "words":
                for a, b, ws, k in self._word_events(aspect):
                    if a <= out < b:
                        words = {"words": ws, "k": k, "size": int(self.s["captions_size"]) / 1000,
                                 "y": int(self.s["captions_y"]) / 100, "colour": self.s["captions_colour"],
                                 "font": self.s["captions_font"] or "",
                                 "age": out - a}
                        break
        ov.titles = self.titles
        ov.title_current = self.title_i
        ov.pics = self.pics
        ov.pic_current = self.pic_i
        ov.safe = 0 < self._frame_aspect() < 0.7
        ov.set_pics(self._pics_preview(out) if it is not None and it.width and self.preset not in ("copy", "audio")
                    and it.kind not in ("screenshot", "audio") else [])
        ov.set_words(shown, words)

    def _preview_cut(self, t: float):
        """A cut's flash, dip or punch, as the playhead passes it (in the saved video's seconds)."""
        ov = getattr(self, "pic_overlay", None)
        if self.view is None or ov is None:
            return
        kind = self.cut_look.currentData() or "none"
        flash, zoom = None, 1.0
        if kind != "none" and self.item is not None and self.preset not in ("copy", "audio") and self.seq.pieces:
            out = self.seq.to_out(t)
            if out is not None:
                speed = float(self.speed.currentData() or 1.0) or 1.0
                parts = self.seq.parts()
                k = getattr(self, "_cut_cache", None)
                if k is None or k[0] != parts:
                    k = self._cut_cache = (parts, edits.cut_times(parts, 1.0))
                strength = max((edits.cut_shape(kind, (out - c) / speed) for c in k[1]), default=0.0)
                if kind == "flash":
                    flash = ("#FFFFFF", 0.85 * strength)
                elif kind == "black":
                    flash = ("#000000", strength)
                elif kind == "punch":
                    zoom = 1 + 0.12 * strength
        ov.set_flash(flash if flash and flash[1] > 0.01 else None)
        self.view.set_zoom(zoom)
        colour = self.bar_box.currentData() or ""
        bar = None
        if colour and self.item is not None and self.preset not in ("copy", "audio", "gif") and self.seq.pieces:
            out = self.seq.to_out(t)
            total = self._out_len()
            if out is not None and total > 0:
                bar = (colour, out / total)
        ov.set_bar(bar)

    def _word_events(self, aspect: float) -> list:
        key = (len(self.caption_lines), id(self.caption_lines), tuple(self.seq.parts()), round(aspect, 3),
               self.s["captions_size"])
        c = getattr(self, "_word_cache", None)
        if c is None or c[0] != key:
            lines = edits.captions_out(edits.Edit(captions=[tuple(x) for x in self.caption_lines]), self.seq.parts())
            c = self._word_cache = (key, edits.word_events(lines, edits.word_chars(aspect, int(self.s["captions_size"])
                                                                                  / 1000)))
        return c[1]

    def _wrap(self, text: str, size: float, aspect: float, font: str = "", bold: bool = True) -> tuple:
        from .editor_overlay import wrap
        key = (text, round(size, 4), round(aspect, 3), font, bold)
        if key not in self._wrapped:
            if len(self._wrapped) > 200:
                self._wrapped.clear()
            self._wrapped[key] = wrap(text, size, aspect, font, bold)
        return self._wrapped[key]

    def _font_add_row(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(LABEL_W + 8, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.font_add)
        row.addStretch(1)
        return box

    def _font_file(self):
        """A font file of your own: kept by Hindsight, chosen for the words now."""
        start = self.s["editor_fonts_dir"] or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("A font"), start,
                                              tr("Fonts") + " (*.ttf *.otf *.ttc)")
        if path:
            self.s.set("editor_fonts_dir", str(Path(path).parent))
            self.use_font_file(os.path.normpath(path))

    def use_font_file(self, path: str) -> str:
        """A font file added and chosen for the words chosen (and the next ones): its family, "" if it isn't one."""
        try:
            fams = fonts.add_file(path)
        except OSError:
            fams = []
        if not fams:
            self.notify(tr("{name} isn't a font Hindsight can use.", name=Path(path).name), "warn")
            return ""
        for c in (self.text_font, self.caps_font):
            c.refill()
        if self.view is not None:
            self.view.set_sub_font(self.s["captions_font"], fonts.saves_dir(fonts.own_families()))
        self.text_font.set_family(fams[0])
        if self._title_now() is not None:
            self._title_field()
        else:
            self.s.set("title_style", {**self._title_style(), "font": fams[0]})
        self.notify(tr("{family} is ready to use.", family=fams[0]), "good")
        return fams[0]

    def _out_aspect(self) -> float:
        """The saved video's shape (width over height): framed to a shape, or the picture's after the crop."""
        fa = self._frame_aspect()
        if fa:
            return fa
        it = self.item
        if it is None or not it.width:
            return 16 / 9
        w, h = edits.cropped_size(edits.Edit(crop=tuple(self.crop_box) if self.crop_box else None), it.width, it.height)
        return w / max(1, h)

    def _out_len(self) -> float:
        try:
            return float(self.seq.out_length())
        except Exception:
            return 0.0

    def _out_now(self) -> float:
        out = self.seq.to_out(self.view.time) if self.view is not None and self.seq.pieces else None
        return float(out or 0.0)

    # ================================================================ words on the video
    def _title_now(self) -> dict | None:
        return self.titles[self.title_i] if 0 <= self.title_i < len(self.titles) else None

    def _title_style(self) -> dict:
        st = self.s["title_style"] if isinstance(self.s["title_style"], dict) else {}
        out = dict(TITLE_STYLE)
        out.update({k: st[k] for k in TITLE_STYLE if k in st})
        return out

    def _title_new(self, text: str, start: float, seconds: float) -> dict:
        total = self._out_len()
        end = round(min(total, start + seconds), 3) if seconds and total > start + 0.5 else 0.0
        st = self._title_style()
        return {"text": text, "x": 0.5, "y": 0.12, "size": float(st["size"]), "colour": st["colour"],
                "look": st["look"], "start": round(start, 3), "end": end if end < total - 0.01 else 0.0,
                "move": st["move"], "font": st["font"], "bold": bool(st["bold"])}

    # ================================================================ pictures of your own
    def _build_pics(self, il):
        """Pictures over the video (a still picture, or an animated GIF), each from its start to its end."""
        self.pics: list[dict] = []              # the keys of edits.Sticker
        self.pic_i = -1
        self.pics_fold = Fold(tr("Pictures on the video"), self.s, "editor_fold_pics")
        self.pics_fold.toggled.connect(lambda on: self._fold_mode("pics", on))
        note = theme.label(tr("A sticker, a logo, a reaction: drag a picture on the video to place it, its corner to "
                              "size it. GIFs move."), "Caption", "dim")
        note.setWordWrap(True)
        self.pic_add = button(tr("Add a picture…"), "ghost", "add")
        self.pic_add.setToolTip(tr("A picture or a GIF, from the playhead for 3 seconds"))
        self.pic_add.clicked.connect(self._pic_choose)
        self.pic_pick = Combo()
        self.pic_pick.setAccessibleName(tr("Which picture"))
        self.pic_pick.currentIndexChanged.connect(self._pic_pick)
        self.pic_size = _slider(3, 100, 30, tr("How big the picture is"))
        self.pic_size.valueChanged.connect(lambda v: self._pic_set(size=v / 100))
        self.pic_move = _combo(edits.TITLE_MOVES, tr("How the picture comes in"))
        self.pic_move.currentIndexChanged.connect(lambda _: self._pic_set(move=self.pic_move.currentData() or "none"))
        self.pic_from = theme.label("0:00.0", "Body")
        self.pic_from.setFont(look.tabular("Body"))
        self.pic_to = theme.label("", "Body")
        self.pic_to.setFont(look.tabular("Body"))
        times = []
        for lab, tip, fn in ((self.pic_from, tr("The picture comes up where the playhead is"), "start"),
                             (self.pic_to, tr("The picture goes away where the playhead is"), "end")):
            btn = button(tr("At the playhead"), "ghost", "flag")
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, fn=fn: self._pic_here(fn))
            box = QWidget()
            bl = QHBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(8)
            bl.addWidget(lab)
            bl.addWidget(btn)
            bl.addStretch(1)
            times.append(box)
        self.pic_remove = button(tr("Remove this picture"), "link")
        self.pic_remove.clicked.connect(self._pic_remove)
        add_row = QWidget()
        ar = QHBoxLayout(add_row)
        ar.setContentsMargins(0, 0, 0, 0)
        ar.setSpacing(8)
        ar.addWidget(self.pic_add)
        ar.addStretch(1)
        self.pics_fold.lay.addWidget(note)
        self.pics_fold.lay.addWidget(self._resettable(add_row, tr("Pictures on the video"), lambda: not self.pics,
                                                      self._pics_none))
        self.pic_pick_row = labelled(tr("This one"), self.pic_pick, LABEL_W)
        self.pics_fold.lay.addWidget(self.pic_pick_row)
        self.pic_rows = [
            self._r_value(labelled(tr("Size"), self.pic_size, LABEL_W), tr("Size"), self.pic_size, 30),
            self._r_value(labelled(tr("Comes in"), self.pic_move, LABEL_W), tr("Comes in"), self.pic_move, "none"),
            self._resettable(labelled(tr("From"), times[0], LABEL_W), tr("From"),
                             lambda: (self._pic_now() or {}).get("start", 0.0) == 0.0,
                             lambda: self._pic_set(start=0.0)),
            self._resettable(labelled(tr("To"), times[1], LABEL_W), tr("To"),
                             lambda: (self._pic_now() or {}).get("end", 0.0) == 0.0,
                             lambda: self._pic_set(end=0.0))]
        for w in self.pic_rows:
            self.pics_fold.lay.addWidget(w)
        self.pics_fold.lay.addWidget(self.pic_remove, 0, Qt.AlignmentFlag.AlignLeft)
        il.addWidget(self.pics_fold)
        self._pics_ui()

    def _pic_now(self) -> dict | None:
        return self.pics[self.pic_i] if 0 <= self.pic_i < len(self.pics) else None

    def _pics_ui(self):
        """The list of pictures, and the chosen one's choices."""
        self.pic_pick.blockSignals(True)
        self.pic_pick.clear()
        for i, d in enumerate(self.pics):
            self.pic_pick.addItem(f"{i + 1}.  {Path(d['path']).name}", i)
        self.pic_pick.setCurrentIndex(max(0, self.pic_i))
        self.pic_pick.blockSignals(False)
        d = self._pic_now()
        self.pic_pick_row.setVisible(len(self.pics) > 1)
        for w in self.pic_rows + [self.pic_remove]:
            w.setVisible(d is not None)
        if d is not None:
            for w, v in ((self.pic_size, round(d["size"] * 100)), (self.pic_move, d["move"])):
                _set(w, v)
            self.pic_from.setText(_clock(d["start"]))
            self.pic_to.setText(_clock(d["end"]) if d["end"] else tr("The end"))
        ov = getattr(self, "pic_overlay", None)
        if ov is not None:
            ov.pics = self.pics
            ov.pic_current = self.pic_i
        self._resets_ui()

    def _pic_choose(self):
        start = self.s["editor_pics_dir"] or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.PicturesLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("A picture on the video"), start,
                                              tr("Pictures") + f" ({pic_layer.PICTURE_FILES})")
        if not path:
            return
        path = os.path.normpath(path)
        self.s.set("editor_pics_dir", str(Path(path).parent))
        self.add_picture(path)

    def add_picture(self, path: str, at: float | None = None, seconds: float = 3.0) -> bool:
        """A picture over the video from a moment of the saved part (the playhead's) for a few seconds, in the
        middle."""
        if not pic_layer.frames(path):
            self.notify(tr("{name} can't be opened as a picture.", name=Path(path).name), "warn")
            return False
        at = round(self._out_now() if at is None else at, 3)
        end = at + seconds
        self.pics.append({"path": path, "x": 0.5, "y": 0.5, "size": 0.3, "start": at,
                          "end": 0.0 if end >= self._out_len() - 0.05 else round(end, 3), "move": "pop", "opacity": 1.0})
        self.pic_i = len(self.pics) - 1
        if not self.pics_fold.is_open:
            self.pics_fold.set_open(True)
        self._pics_ui()
        self._edit_changed()
        return True

    def _pic_set(self, **kw):
        d = self._pic_now()
        if d is None or all(d.get(k) == v for k, v in kw.items()):
            return
        d.update(kw)
        self._pics_ui()
        self._edit_changed()

    def _pic_here(self, which: str):
        d = self._pic_now()
        if d is None:
            return
        now = round(self._out_now(), 3)
        if which == "start":
            self._pic_set(start=now, end=d["end"] if not d["end"] or d["end"] > now + 0.1 else 0.0)
        elif now > 0.05:
            self._pic_set(end=now, start=d["start"] if d["start"] < now - 0.1 else round(max(0.0, now - 3.0), 3))

    def _pic_pick(self, _i=0):
        i = self.pic_pick.currentData()
        if isinstance(i, int) and 0 <= i < len(self.pics):
            self.pic_i = i
            self._pics_ui()
            self._edit_changed()

    def _pic_remove(self):
        if self._pic_now() is None:
            return
        del self.pics[self.pic_i]
        self.pic_i = min(self.pic_i, len(self.pics) - 1)
        self._pics_ui()
        self._edit_changed()

    def _pics_none(self):
        self.pics, self.pic_i = [], -1
        self._pics_ui()
        self._edit_changed()

    def _pics_preview(self, out: float | None) -> list[dict]:
        """The pictures shown at this moment of the saved part (placing: the chosen one too, whenever it shows)."""
        shown = []
        total = self._out_len()
        placing = getattr(self, "pic_overlay", None) is not None and self.pic_overlay.mode == "pics"
        for i, d in enumerate(self.pics):
            a = float(d["start"])
            b = float(d["end"]) if d["end"] and d["end"] > a else total
            now = out is not None and a <= out < b
            if now or (placing and i == self.pic_i):
                shown.append({**d, "i": i, "age": out - a if now else 9.0, "length": b - a if now else 99.0})
        return shown

    def _title_list(self):
        """The list of words to choose from, and the chosen one's choices."""
        self.text_pick.blockSignals(True)
        self.text_pick.clear()
        for i, t in enumerate(self.titles):
            words = t["text"].strip() or tr("(no words yet)")
            self.text_pick.addItem(f"{i + 1}.  {words[:28]}{'…' if len(words) > 28 else ''}", i)
        self.text_pick.setCurrentIndex(max(0, self.title_i))
        self.text_pick.blockSignals(False)
        self._title_load_fields()

    def _title_load_fields(self):
        t = self._title_now()
        d = t or self._title_new("", 0.0, 0.0)
        if self.text_edit.text() != d["text"]:
            self.text_edit.blockSignals(True)
            self.text_edit.setText(d["text"])
            self.text_edit.blockSignals(False)
        where = next((k for k, _n, y in edits.TITLE_PLACES if abs(d["x"] - 0.5) < 0.004 and abs(d["y"] - y) < 0.004),
                     "custom")
        self.text_font.set_family(d.get("font", ""))
        _set(self.text_bold, d.get("bold", True))
        for w, v in ((self.text_where, where), (self.text_look, d["look"]), (self.text_colour, d["colour"]),
                     (self.text_size, round(d["size"] * 100)), (self.text_move, d["move"])):
            _set(w, v)
        self.text_from.setText(_clock(d["start"]))
        self.text_to.setText(_clock(d["end"]) if d["end"] else tr("The end"))
        ov = getattr(self, "pic_overlay", None)
        if ov is not None:
            ov.title_current = self.title_i
        self._resets_ui()

    def _title_text(self, text: str):
        t = self._title_now()
        if t is None:
            if not text.strip():
                return
            self.titles.append(self._title_new(text, 0.0, 0.0))     # the first words: the whole video
            self.title_i = len(self.titles) - 1
            self._title_list()
        else:
            t["text"] = text
            i = self.text_pick.findData(self.title_i)
            if i >= 0:
                words = text.strip() or tr("(no words yet)")
                self.text_pick.setItemText(i, f"{self.title_i + 1}.  {words[:28]}{'…' if len(words) > 28 else ''}")
        self._edit_changed()

    def _title_field(self):
        t = self._title_now()
        if t is None:
            return
        where = self.text_where.currentData()
        y = next((y for k, _n, y in edits.TITLE_PLACES if k == where), None)
        if y is not None:
            t["x"], t["y"] = 0.5, y
        t["look"] = self.text_look.currentData() or "outline"
        t["colour"] = self.text_colour.currentData() or "#FFFFFF"
        t["size"] = self.text_size.value() / 100
        t["move"] = self.text_move.currentData() or "none"
        t["font"] = self.text_font.family()
        t["bold"] = self.text_bold.isChecked()
        self.s.set("title_style", {k: t[k] for k in TITLE_STYLE})      # the next words look the same
        self._edit_changed()

    def _title_set(self, **kw):
        t = self._title_now()
        if t is None:
            return
        t.update(kw)
        self._title_load_fields()
        self._edit_changed()

    def _title_pick(self, _i=0):
        i = self.text_pick.currentData()
        if isinstance(i, int) and 0 <= i < len(self.titles):
            self.title_i = i
            self._title_load_fields()
            self._edit_changed()

    def _title_add(self):
        self.titles.append(self._title_new("", self._out_now(), 3.0))
        self.title_i = len(self.titles) - 1
        if not self.text_fold.is_open:
            self.text_fold.set_open(True)
        self._title_list()
        self._edit_changed()
        self.text_edit.setFocus()

    def _title_remove(self):
        if self._title_now() is None:
            return
        del self.titles[self.title_i]
        self.title_i = min(self.title_i, len(self.titles) - 1)
        self._title_list()
        self._edit_changed()

    def _titles_none(self):
        self.titles, self.title_i = [], -1
        self._title_list()
        self._edit_changed()

    def _title_from_here(self):
        t = self._title_now()
        if t is None:
            return
        now = round(self._out_now(), 3)
        self._title_set(start=now, end=t["end"] if not t["end"] or t["end"] > now + 0.1 else 0.0)

    def _title_to_here(self):
        t = self._title_now()
        if t is None:
            return
        now = round(self._out_now(), 3)
        if now <= 0.05:
            return
        self._title_set(end=now, start=t["start"] if t["start"] < now - 0.1 else round(max(0.0, now - 3.0), 3))

    def _caps_look_chosen(self, look_key: str):
        """A line at a time (mpv shows them) or word by word (drawn over the picture)."""
        self._choice("captions_look", look_key)
        self._caps_state()
        self._caps_preview()
        self._preview_text(self.view.time if self.view is not None else 0.0)

    def _caps_font_chosen(self):
        self._choice("captions_font", self.caps_font.family())
        self._caps_preview()
        self._preview_text(self.view.time if self.view is not None else 0.0)

    def _caps_controls_load(self):
        self.caps_font.set_family(self.s["captions_font"])
        _set(self.caps_look, self.s["captions_look"])
        _set(self.caps_colour, self.s["captions_colour"])
        _set(self.caps_y, int(self.s["captions_y"]))
        _set(self.caps_size, int(self.s["captions_size"]))
        self._caps_state()

    # ================================================================ a frame
    def save_frame(self):
        it = self.item
        if it is None or self.view is None or it.kind in ("screenshot", "audio"):
            return
        t = self._recording_time()
        out = exporter._free(Path(it.path), f"frame {int(t // 60)}-{t % 60:04.1f}", ".png")
        src, hdr = it.path, bool(it.hdr)

        def work():
            args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{t:.3f}",
                    "-i", src, "-frames:v", "1", *(["-vf", exporter.TONEMAP] if hdr else []), str(out)]
            try:
                subprocess.run(args, capture_output=True, timeout=60, creationflags=paths.no_window())
            except (OSError, subprocess.TimeoutExpired):
                pass
            ok = out.exists() and out.stat().st_size > 0

            def done():
                if ok:
                    self.library.add(str(out))
                    self.notify(tr("Saved {name}, beside the clip.", name=out.name), "good")
                else:
                    self.notify(tr("This frame couldn't be saved as a picture."), "bad")
            self._ready.emit(done)
        threading.Thread(target=work, daemon=True).start()

    def _recording_time(self) -> float:
        """Where the picture shown comes from in the recording (the player plays the timeline)."""
        t = self.view.time if self.view is not None else 0.0
        if self.seq.pieces and self._played is not None:
            i, src = self.seq.src_at(t)
            if i >= 0:
                return src
        return t

    def use_as_cover(self):
        it = self.item
        if it is None or self.view is None or it.kind in ("screenshot", "audio"):
            return
        t = round(self._recording_time(), 3)
        if lib.write_meta(it.path, cover=t):
            it.cover = t
            self.library.add(it.path)
            self.notify(tr("The clip's card shows this frame now."), "good")
        else:
            self.notify(tr("The clip's picture couldn't be changed: is its folder read-only?"), "bad")

    # ================================================================ captions
    def _caps_state(self):
        busy = self.speech.busy
        have = bool(self.caption_lines)
        words = self.s["captions_look"] == "words"
        self.caps_where_row.setVisible(not words)
        self.caps_font_row.setVisible(words or bool(self.s["captions_burn"]))
        for w in self.caps_word_rows:
            w.setVisible(words)
        self.caps_make_box.setVisible(not have and not busy)
        self.caps_busy_box.setVisible(busy)
        self.caps_have_box.setVisible(have and not busy)
        if have:
            name = dict(speech.LANGUAGES).get(self.caption_lang, self.caption_lang)
            n = len(self.caption_lines)
            self.caps_summary.setText(trn("{n} line in {language}.", "{n} lines in {language}.", n, language=name)
                                      if name and self.caption_lang != "auto" else trn("{n} line.", "{n} lines.", n))

    def _caps_message(self, text: str, role: str = "dim"):
        self.caps_msg.setText(text)
        self.caps_msg.setProperty("role", role)
        self.caps_msg.style().unpolish(self.caps_msg)
        self.caps_msg.style().polish(self.caps_msg)
        self.caps_msg.setVisible(bool(text))

    def _make_captions(self):
        it = self.item
        if it is None or self.speech.busy:
            return
        self._caps_message("")
        if not speech.tool().exists():
            self._caps_message(tr("Captions need whisper.cpp, which isn't in this copy of Hindsight."), "bad")
            return
        if not speech.ready():
            if not ask(self, tr("Captions"), tr("Download the speech model?"),
                       tr("Captions are written by a speech model on this PC. It's {MODEL_MB} MB, downloaded once from Hugging Face; your clips stay here.", MODEL_MB=speech.MODEL_MB),
                       tr("Download"), tr("Not now")):
                return
            self._caps_then_make = True
            self.speech.download()
            self._caps_state()
            return
        track = int(self.caps_track.currentData() or 0)
        self._caps_for = it.path
        self._caps_track_used = track
        self.caps_bar.setValue(0)
        self.caps_busy_text.setText(tr("Getting the speech…"))
        parts = self.seq.parts() or [(0.0, float(it.duration or 0.0))]
        self.speech.start(it.path, track, min(a for a, _b in parts), max(b for _a, b in parts),
                          self.caps_lang.currentData() or "auto")
        self._caps_state()

    def _caps_progress(self, f: float, what: str):
        self.caps_bar.setValue(int(f * 1000))
        self.caps_busy_text.setText(f"{what} {int(f * 100)} %" if "%" not in what and "MB" not in what else what)

    def _caps_done(self, lines, lang: str, err: str):
        if lines is None:
            self._caps_then_make = False
            self._caps_message(err or tr("Stopped."), "bad" if err else "dim")
        elif self._caps_then_make:              # the model is here now: on to the captions
            self._caps_then_make = False
            self._caps_state()
            self._make_captions()
            return
        elif not lines:
            self._caps_message(tr("No speech was found in the part to save. Is it on another track?"), "warn")
        else:
            data = {"lines": lines, "lang": lang or "", "track": getattr(self, "_caps_track_used", 0)}
            lib.write_meta(self._caps_for, captions=data)
            if self.item is not None and self.item.path == self._caps_for:
                self.item.captions = data
                self.caption_lines, self.caption_lang = [list(x) for x in lines], lang or ""
                self._caps_message("")
        self._caps_state()
        self._caps_preview()
        self._update_hint()

    def _store_captions(self):
        it = self.item
        if it is None:
            return
        data = {"lines": self.caption_lines, "lang": self.caption_lang,
                "track": int(self.caps_track.currentData() or 0)} if self.caption_lines else None
        lib.write_meta(it.path, captions=data)
        it.captions = data or {}
        self._caps_state()
        self._caps_preview()
        self._update_hint()

    def _edit_captions(self):
        d = QDialog(self.window())
        d.setWindowTitle(tr("The captions' words"))
        lay = QVBoxLayout(d)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        t = theme.label(tr("One caption a line: when it's shown, then its words. Change the words, or the times "
                        "(minutes:seconds). A line taken out is gone."), "Body", "dim")
        t.setWordWrap(True)
        lay.addWidget(t)
        ed = QPlainTextEdit()
        ed.setPlainText(speech.to_text(self.caption_lines))
        ed.setFont(look.tabular("Body"))
        ed.setAccessibleName(tr("The captions"))
        lay.addWidget(ed, 1)
        box = QDialogButtonBox()
        box.addButton(tr("Save"), QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        box.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(d.accept)
        box.rejected.connect(d.reject)
        lay.addWidget(box)
        d.resize(620, 460)
        if d.exec():
            self.caption_lines = speech.from_text(ed.toPlainText(), self.caption_lines)
            self._store_captions()

    def _remove_captions(self):
        self.caption_lines, self.caption_lang = [], ""
        self._store_captions()
        self.notify(tr("The captions are gone from this clip."), "good")

    def _caps_preview(self):
        if self.view is None:
            return
        it = self.item
        lines = self.caption_lines if it is not None and it.kind not in ("screenshot", "audio") else []
        self._word_cache = None
        if not lines or self.s["captions_look"] == "words":
            self.view.set_subtitles("")
            return
        # in the player's time: the recording's, or the timeline's when it plays the pieces
        shown = [p.part() for p in self.seq.pieces] if self.seq.pieces and self._played is not None else \
            [(0.0, max(b for _a, b, _w in lines) + 1.0)]
        text = edits.captions_srt(edits.Edit(captions=[tuple(x) for x in lines]), shown)
        font = self.s["captions_font"] or ""
        self.view.set_sub_font(font, fonts.saves_dir({font} if font else ()))
        p = paths.cache_dir() / "captions" / "preview.srt"
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            p.write_text(text, encoding="utf-8")
        except OSError:
            return
        self.view.set_subtitles(str(p))

    # ================================================================ what's said under the ways to save
    def _extras_hint(self, job) -> tuple[list[str], str]:
        """More lines for the hint: (lines, "warn" when one is a warning)."""
        lines, role = [], ""
        e = job.edit
        if e.captions and not e.captions_burn and e.caption_look != "words" and job.preset == "share" and \
                job.tgt.key != "youtube":
            lines.append(tr("{name} doesn't show captions kept in the file: choose On the picture in Captions.", name=job.tgt.name))
            role = "warn"
        slowed = any(p.speed < 1 for p in edits.kept(job.start, job.end, e.keep))
        if e.smooth and job.preset not in ("copy", "audio") and (job.speed < 1 or slowed):
            lines.append(tr("Smooth slow motion takes a while to save: about half a minute for each second of the clip."))
        if job.preset == "copy" and not job.plays_as_recorded:
            lines.append(tr("Same quality saves every piece as recorded: speeds, backwards and stills are left out."))
            role = "warn"
        if job.preset == "copy" and len(job.parts) > 1:
            lines.append(tr("{count} pieces, each starting on the nearest second before.", count=len(job.parts)))
        if job.vertical and job.aspect < 1 and job.out_seconds > 180:
            lines.append(tr("Over 3 minutes: Shorts are 3 minutes at most, and TikTok and Reels show longer videos to "
                            "fewer new people."))
            role = "warn"
        return lines, role


def pauses_in(log: str, length: float) -> list[tuple[float, float]]:
    """The pauses FFmpeg's silencedetect found, from its log: [(start, end)] in the track's seconds (a pause still
    going at the end lasts to the end)."""
    out, start = [], None
    for line in log.splitlines():
        if "silence_start:" in line:
            try:
                start = float(line.split("silence_start:")[1].split()[0])
            except (ValueError, IndexError):
                start = None
        elif "silence_end:" in line and start is not None:
            try:
                end = float(line.split("silence_end:")[1].split()[0])
            except (ValueError, IndexError):
                continue
            out.append((max(0.0, start), end))
            start = None
    if start is not None and length > start:
        out.append((max(0.0, start), float(length)))
    return out
