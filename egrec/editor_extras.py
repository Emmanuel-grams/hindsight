"""The clip editor's changes beyond the part to save: parts split off and left out; each track's menu (a part silenced
or turned down, clean-up, timing); music under the clip; the picture (zoom, colour, text, smooth slow motion, size,
frame rate, format); the save's sound (as loud as videos online, fades); captions; and saving a frame. Built into the
editor's panel and shown in its player as they'll be saved. The Editor class mixes this in."""
from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import replace as _replace
from pathlib import Path

from PySide6.QtCore import QPoint, QStandardPaths, Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QSlider, QToolButton,
                               QVBoxLayout, QWidget)

from . import captions as speech
from . import edits, exporter, hotkeys, look, paths
from . import eg_theme as theme
from . import library as lib
from .editor_tools import Fold, OffsetDialog, labelled
from .widgets import Segmented, ToggleSwitch, button

ZOOMS = [(1.0, "No zoom"), (1.25, "1.25×"), (1.5, "1.5×"), (2.0, "2×"), (3.0, "3×")]
SIZES = [(0, "As it is"), (1440, "1440p at most"), (1080, "1080p at most"), (720, "720p at most")]
RATES = [(0, "As it is"), (60, "60 frames a second"), (30, "30 frames a second")]
CODECS = [("h264", "H.264: plays everywhere"), ("hevc", "HEVC: smaller, newer players"),
          ("av1", "AV1: smallest, newest players")]
FADES = [(0.0, "No fade"), (0.3, "Short fade in and out"), (1.0, "Long fade in and out")]
PLACES = [("bottom", "At the bottom"), ("top", "At the top"), ("tl", "Top left"), ("tr", "Top right"),
          ("bl", "Bottom left"), ("br", "Bottom right")]
LENGTHS = [(3.0, "The first 3 seconds"), (5.0, "The first 5 seconds"), (10.0, "The first 10 seconds"),
           (0.0, "The whole time")]
PART_VOLUMES = [25, 50, 75, 100, 150, 200]
SOUND_FILES = "Sound (*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus);;All files (*)"
LABEL_W = 64


def _combo(items, name: str) -> QComboBox:
    c = QComboBox()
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
    w.blockSignals(False)


def _clock(t: float) -> str:
    from .clips_page import clock
    return clock(t)


class EditorExtras:
    # ================================================================ building (from Editor.__init__)
    def _build_parts(self, il):
        """Under Start here / End here: split, leave out; the links come with Use the whole clip."""
        row = QHBoxLayout()
        row.setSpacing(6)
        self.split_btn = button("Split here", None, "cut")
        self.split_btn.clicked.connect(self.split_here)
        self.drop_btn = button("Leave out", None, "hide")
        self.drop_btn.clicked.connect(self.drop_part)
        row.addWidget(self.split_btn)
        row.addWidget(self.drop_btn)
        il.addLayout(row)
        self.parts_note = theme.label("", "Caption", "dim")
        self.parts_note.setWordWrap(True)
        il.addWidget(self.parts_note)
        self.join_btn = button("Join the parts again", "link")
        self.join_btn.setToolTip("No splits: the part to save in one piece again")
        self.join_btn.clicked.connect(self.join_parts)
        self.timeline.partsChanged.connect(self._parts_changed)
        self._seg_shown = -1
        self._skip_to: float | None = None

    def _build_picture(self, il):
        """After Speed: smooth slow motion, the size, frame rate and format, then zoom, colour and text."""
        self.smooth = QCheckBox("Smooth slow motion")
        self.smooth.setToolTip("Makes frames in between, so slow motion doesn't stutter. Saving takes much longer.")
        self.smooth.toggled.connect(lambda _: self._edit_changed())
        self.smooth_row = labelled("", self.smooth, LABEL_W)
        il.addWidget(self.smooth_row)
        self.size_box = _combo(SIZES, "Picture size")
        self.size_box.setToolTip("Smaller pictures make smaller files; it's never made bigger than it is")
        self.size_box.activated.connect(lambda _: self._choice("export_short", int(self.size_box.currentData())))
        self.rate_box = _combo(RATES, "Frame rate")
        self.rate_box.setToolTip("Fewer frames a second make a smaller file; it's never more than it was recorded at")
        self.rate_box.activated.connect(lambda _: self._choice("export_fps", int(self.rate_box.currentData())))
        self.codec_box = _combo(CODECS, "Format")
        self.codec_box.setToolTip("HEVC and AV1 look as good in a smaller file; older phones and programs may not "
                                  "play them. Sites like YouTube take all three.")
        self.codec_box.activated.connect(lambda _: self._choice("export_codec", self.codec_box.currentData()))
        self.size_row = labelled("Size", self.size_box, LABEL_W)
        self.rate_row = labelled("Frames", self.rate_box, LABEL_W)
        self.codec_row = labelled("Format", self.codec_box, LABEL_W)
        for w in (self.size_row, self.rate_row, self.codec_row):
            il.addWidget(w)
        # zoom
        self.zoom_fold = Fold("Zoom", self.s, "editor_fold_zoom")
        self.zoom_box = _combo(ZOOMS, "Zoom")
        self.zoom_box.setToolTip("Closer in on one part of the picture, for the whole part saved")
        self.zoom_x = _slider(0, 100, 50, "Zoom: from the left to the right")
        self.zoom_y = _slider(0, 100, 50, "Zoom: from the top to the bottom")
        self.zoom_box.currentIndexChanged.connect(lambda _: self._edit_changed())
        self.zoom_x.valueChanged.connect(lambda _: self._edit_changed())
        self.zoom_y.valueChanged.connect(lambda _: self._edit_changed())
        self.zoom_x_row = labelled("Across", self.zoom_x, LABEL_W)
        self.zoom_y_row = labelled("Down", self.zoom_y, LABEL_W)
        for w in (labelled("Zoom", self.zoom_box, LABEL_W), self.zoom_x_row, self.zoom_y_row):
            self.zoom_fold.lay.addWidget(w)
        il.addWidget(self.zoom_fold)
        # colour
        self.colour_fold = Fold("Colour", self.s, "editor_fold_colour")
        self.bright = _slider(-100, 100, 0, "Brightness")
        self.contrast = _slider(-100, 100, 0, "Contrast")
        self.sat = _slider(-100, 100, 0, "Colour strength")
        for w, tip in ((self.bright, "Darker to the left, lighter to the right"),
                       (self.contrast, "Flatter to the left, more contrast to the right"),
                       (self.sat, "Greyer to the left, more colourful to the right")):
            w.setToolTip(tip)
            w.valueChanged.connect(lambda _: self._edit_changed())
        self.lut_path = ""
        self.lut_btn = button("Choose a look…", "ghost", "palette")
        self.lut_btn.setToolTip("A colour look from a .cube file (a LUT), as colour graders and cameras make them")
        self.lut_btn.clicked.connect(self._choose_lut)
        self.lut_clear = theme.icon_button("close", "No look", 12)
        self.lut_clear.setFixedSize(24, 24)
        self.lut_clear.clicked.connect(lambda: (setattr(self, "lut_path", ""), self._edit_changed()))
        lut_row = QWidget()
        lr = QHBoxLayout(lut_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(4)
        lr.addWidget(self.lut_btn, 1)
        lr.addWidget(self.lut_clear)
        self.sharpen = QCheckBox("Sharper")
        self.sharpen.setToolTip("Edges a little crisper: good for a picture made smaller")
        self.sharpen.toggled.connect(lambda _: self._edit_changed())
        self.colour_reset = button("As recorded", "link")
        self.colour_reset.clicked.connect(self._colour_reset)
        for w in (labelled("Light", self.bright, LABEL_W), labelled("Contrast", self.contrast, LABEL_W),
                  labelled("Colour", self.sat, LABEL_W), labelled("Look", lut_row, LABEL_W),
                  labelled("", self.sharpen, LABEL_W), self.colour_reset):
            self.colour_fold.lay.addWidget(w)
        il.addWidget(self.colour_fold)
        # text
        self.text_fold = Fold("Text on the picture", self.s, "editor_fold_text")
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText("A title, a name, a score…")
        self.text_edit.setAccessibleName("Words on the picture")
        self.text_edit.setMaxLength(120)
        self.text_edit.setClearButtonEnabled(True)
        self.text_edit.textChanged.connect(lambda _: self._edit_changed())
        self.text_where = _combo(PLACES, "Where the words are")
        self.text_long = _combo(LENGTHS, "How long the words are shown")
        self.text_where.currentIndexChanged.connect(lambda _: self._edit_changed())
        self.text_long.currentIndexChanged.connect(lambda _: self._edit_changed())
        for w in (labelled("Words", self.text_edit, LABEL_W), labelled("Where", self.text_where, LABEL_W),
                  labelled("Shown", self.text_long, LABEL_W)):
            self.text_fold.lay.addWidget(w)
        il.addWidget(self.text_fold)
        self._text_shown = None

    def _build_sound(self, il):
        """Under the sound choice: as loud as videos online, and fades."""
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = theme.label("As loud as videos online", "Body")
        self.loud = ToggleSwitch(checked=bool(self.s["export_loud"]), name="As loud as videos online")
        self.loud.toggled.connect(lambda on: self._choice("export_loud", bool(on)))
        row.addWidget(lab, 1)
        row.addWidget(self.loud)
        il.addLayout(row)
        self.loud_note = theme.label("", "Caption", "dim")
        self.loud_note.setWordWrap(True)
        il.addWidget(self.loud_note)
        self.fade_box = _combo(FADES, "Fade")
        self.fade_box.setToolTip("The sound fades in at the start and out at the end")
        self.fade_box.activated.connect(lambda _: self._choice("export_fade", float(self.fade_box.currentData())))
        il.addWidget(labelled("Fade", self.fade_box, LABEL_W))
        self.fade_picture = QCheckBox("The picture fades from and to black too")
        self.fade_picture.toggled.connect(lambda on: self._choice("export_fade_picture", bool(on)))
        self.fade_picture_row = labelled("", self.fade_picture, LABEL_W)
        il.addWidget(self.fade_picture_row)

    def _build_captions(self, il):
        self.speech = speech.Maker()
        self.speech.progress.connect(self._caps_progress)
        self.speech.done.connect(self._caps_done)
        self.caption_lines: list = []
        self.caption_lang = ""
        self._caps_then_make = False
        self._caps_for = ""
        self.caps_fold = Fold("Captions", self.s, "editor_fold_captions")
        cl = self.caps_fold.lay
        # none yet
        self.caps_make_box = QWidget()
        mk = QVBoxLayout(self.caps_make_box)
        mk.setContentsMargins(0, 0, 0, 0)
        mk.setSpacing(8)
        intro = theme.label("What's said in the part to save, written down here on this PC.", "Caption", "dim")
        intro.setWordWrap(True)
        mk.addWidget(intro)
        self.caps_track = QComboBox()
        self.caps_track.setAccessibleName("The track with the speech")
        self.caps_track_row = labelled("From", self.caps_track, LABEL_W)
        mk.addWidget(self.caps_track_row)
        self.caps_lang = _combo(speech.LANGUAGES, "Language spoken")
        mk.addWidget(labelled("Language", self.caps_lang, LABEL_W))
        self.caps_make = button("Make captions", None, "captions")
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
        self.caps_cancel = button("Cancel", "link")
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
        self.caps_mode = Segmented(["In the file", "On the picture"])
        self.caps_mode.setAccessibleName("Where the captions go")
        self.caps_mode.setToolTip("In the file: a captions track viewers turn on or off (YouTube, VLC, phones).\n"
                                  "On the picture: always seen, also where captions aren't shown (Discord, X).")
        self.caps_mode.set_current(1 if self.s["captions_burn"] else 0, animate=False)
        self.caps_mode.changed.connect(lambda i: self._choice("captions_burn", i == 1))
        hv.addWidget(self.caps_mode)
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.caps_edit = button("Edit the words", "ghost", "edit")
        self.caps_edit.clicked.connect(self._edit_captions)
        self.caps_remove = button("Remove", "ghost", "delete")
        self.caps_remove.setToolTip("Takes the captions away from this clip")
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
        b = theme.icon_button("camera", "This frame", 16)
        b.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        m = QMenu(b)
        self.frame_save_act = m.addAction(theme.icon("save"), "Save this frame as a picture")
        self.frame_save_act.triggered.connect(self.save_frame)
        self.frame_cover_act = m.addAction(theme.icon("image"), "Use it as the clip's picture")
        self.frame_cover_act.setToolTip("The clip's card in Clips shows this frame")
        self.frame_cover_act.triggered.connect(self.use_as_cover)
        b.setMenu(m)
        b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.frame_btn = b
        return b

    # ================================================================ a clip opened
    def _extras_load(self, item):
        """A clip opened: its own changes start afresh (the ways to save stay as chosen)."""
        for w, v in ((self.zoom_box, 1.0), (self.zoom_x, 50), (self.zoom_y, 50), (self.bright, 0), (self.contrast, 0),
                     (self.sat, 0), (self.sharpen, False), (self.text_edit, ""), (self.text_where, "bottom"),
                     (self.text_long, 3.0), (self.smooth, False)):
            _set(w, v)
        self.lut_path = ""
        self._music_aid = None
        self._text_shown = None
        self._skip_to = None
        self._seg_shown = -1
        caps = getattr(item, "captions", None) or {}
        self.caption_lines = [list(x) for x in (caps.get("lines") or []) if len(x) == 3]
        self.caption_lang = str(caps.get("lang") or "")
        self.caps_msg.hide()
        titles = list(item.tracks or [])
        self.caps_track.blockSignals(True)
        self.caps_track.clear()
        for i, t in enumerate(titles):
            self.caps_track.addItem(t, i)
        want = caps.get("track")
        if not isinstance(want, int) or not 0 <= want < len(titles):
            want = titles.index("Microphone") if "Microphone" in titles else 0
        self.caps_track.setCurrentIndex(max(0, self.caps_track.findData(want)))
        self.caps_track.blockSignals(False)
        self.caps_track_row.setVisible(len(titles) > 1)
        self.caps_fold.setVisible(bool(titles) and item.kind not in ("screenshot", "audio"))
        self.caps_make.setEnabled(bool(titles))
        _set(self.loud, self.s["export_loud"])
        _set(self.fade_box, float(self.s["export_fade"] or 0.0))
        _set(self.fade_picture, self.s["export_fade_picture"])
        _set(self.size_box, int(self.s["export_short"] or 0))
        _set(self.rate_box, int(self.s["export_fps"] or 0))
        _set(self.codec_box, self.s["export_codec"] or "h264")
        self.caps_mode.set_current(1 if self.s["captions_burn"] else 0, animate=False)
        self._parts_ui()
        self._caps_state()
        self._extras_state()

    def _extras_loaded(self):
        """The player has the file: what it shows and plays beside the clip itself."""
        if self.view is None:
            return
        if self.mixer.music is not None:
            self._music_aid = self.view.add_audio(self.mixer.music.path)
        self._caps_preview()
        self._preview_picture()

    # ================================================================ state
    def _edit(self) -> edits.Edit:
        """Everything changed, for the save."""
        tl = self.timeline
        e = edits.Edit()
        e.keep = tl.kept_parts()
        e.fx = self.mixer.export_fx(self.sound.currentData() == "heard")
        e.music = self.mixer.edit_music()
        e.loud = self.loud.isChecked() and self.preset != "gif"
        e.fade = float(self.fade_box.currentData() or 0.0)
        e.fade_picture = self.fade_picture.isChecked() and e.fade > 0
        z = float(self.zoom_box.currentData() or 1.0)
        e.zoom = (z, self.zoom_x.value() / 100, self.zoom_y.value() / 100) if z > 1 else None
        e.bright, e.contrast, e.sat = self.bright.value(), self.contrast.value(), self.sat.value()
        e.lut = self.lut_path if self.lut_path and os.path.exists(self.lut_path) else ""
        e.sharpen = self.sharpen.isChecked()
        words = self.text_edit.text().strip()
        e.text = edits.Text(words, self.text_where.currentData() or "bottom",
                            float(self.text_long.currentData() or 0.0)) if words else None
        e.captions = [tuple(x) for x in self.caption_lines]
        e.captions_burn = self.caps_mode.current == 1 or self.preset == "gif"
        e.captions_lang = self.caption_lang if self.caption_lang not in ("", "auto") else ""
        e.smooth = self.smooth.isChecked() and float(self.speed.currentData() or 1.0) < 1
        e.codec = self.codec_box.currentData() or "h264"
        e.short = int(self.size_box.currentData() or 0)
        e.fps = int(self.rate_box.currentData() or 0)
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
        self.smooth_row.setVisible(not copy and not audio and float(self.speed.currentData() or 1.0) < 1)
        pic = not copy and not audio and self.item is not None and self.item.kind not in ("screenshot", "audio")
        for f in (self.zoom_fold, self.colour_fold, self.text_fold):
            f.setEnabled(pic)
            f.setToolTip("" if pic else "Same quality keeps the picture as it was recorded: choose High quality, "
                                        "For sharing or GIF to change it" if copy else "")
        zoomed = float(self.zoom_box.currentData() or 1.0) > 1
        self.zoom_x_row.setVisible(zoomed)
        self.zoom_y_row.setVisible(zoomed)
        self.lut_clear.setVisible(bool(self.lut_path))
        self.lut_btn.setText(Path(self.lut_path).stem if self.lut_path else "Choose a look…")
        self.colour_reset.setVisible(bool(self.bright.value() or self.contrast.value() or self.sat.value() or
                                          self.lut_path or self.sharpen.isChecked()))
        self.loud.setEnabled(not gif)
        target = edits.LOUD_SOUND if audio else edits.LOUD_VIDEO
        self.loud_note.setText(f"Evened out to {target:g} LUFS, the loudness " +
                               ("podcasts and music sites use." if audio else "YouTube, Discord and most sites use."))
        self.loud_note.setVisible(self.loud.isChecked() and not gif)
        fade = float(self.fade_box.currentData() or 0.0) > 0
        self.fade_picture_row.setVisible(fade and not copy and not audio)

    # ================================================================ parts
    def split_here(self):
        if self.view is not None and self.timeline.duration and self.item and self.item.kind != "screenshot":
            if not self.timeline.split_at(self.view.time):
                self.notify("Move the playhead away from the ends and the other splits to split here.", "warn")

    def drop_part(self):
        if self.view is None or not self.timeline.duration:
            return
        why = self.timeline.toggle_drop(self.timeline.seg_at(self.view.time))
        if why:
            self.notify(why, "warn")

    def join_parts(self):
        self.timeline.join_parts()

    def _parts_changed(self):
        self._seg_shown = -1
        self._parts_ui()
        self._range_changed(self.timeline.a, self.timeline.b)

    def _parts_ui(self):
        tl = self.timeline
        segs = tl.segments()
        n = len(segs)
        i = min(tl.seg_at(tl.pos), n - 1)
        out = n > 1 and i in tl.dropped
        self.drop_btn.setText("Keep this part" if out else "Leave out")
        theme.set_button_icon(self.drop_btn, "eye" if out else "hide")
        self.drop_btn.setEnabled(n > 1)
        self.join_btn.setVisible(n > 1)
        if n > 1:
            gone = len(tl.dropped)
            self.parts_note.setText(f"{n} parts" + (f", {gone} left out" if gone else "") +
                                    ". Underlined: the part at the playhead.")
        self.parts_note.setVisible(n > 1)

    def _extras_tick(self, t: float):
        """As the clip plays: past the parts left out, the text when it's shown, which part the playhead is in."""
        tl = self.timeline
        if self.view is not None and not self.view.paused:
            to = tl.skip_from(t)
            if to is not None:
                if self._skip_to is None or abs(self._skip_to - to) > 0.01:
                    self._skip_to = to
                    self.view.seek(to)
            else:
                self._skip_to = None
        i = tl.seg_at(t)
        if i != self._seg_shown:
            self._seg_shown = i
            self._parts_ui()
        self._preview_text(t)

    def _dropped_spans(self) -> list[tuple[float, float]]:
        return [(a, b) for a, b, d in self.timeline.segments() if d]

    # ================================================================ the tracks' menus
    def _row_menu(self, row):
        if row.role == "music":
            self._music_menu(row)
            return
        from .clips_page import part_gain, with_part
        m = QMenu(self)
        m.setToolTipsVisible(True)
        tl = self.timeline
        t = self.view.time if self.view else 0.0
        segs = tl.segments()
        a, b, _d = segs[min(tl.seg_at(t), len(segs) - 1)]
        if len(segs) > 1:
            head = m.addAction(f"The part at the playhead, {_clock(a)} – {_clock(b)}")
            head.setEnabled(False)
            g = part_gain(row.fx, a, b)
            sil = m.addAction(theme.icon("mute"), "Silence this part")
            sil.setCheckable(True)
            sil.setChecked(g <= 0)
            sil.triggered.connect(lambda on: row.set_fx(with_part(row.fx, a, b, 0.0 if on else 1.0)))
            sub = m.addMenu(theme.icon("volume"), "This part's volume")
            grp = QActionGroup(sub)
            for pct in PART_VOLUMES:
                act = sub.addAction(f"{pct} %" + ("  (as recorded)" if pct == 100 else ""))
                act.setCheckable(True)
                act.setChecked(abs(g * 100 - pct) < 0.5)
                grp.addAction(act)
                act.triggered.connect(lambda _=False, v=pct: row.set_fx(with_part(row.fx, a, b, v / 100)))
        else:
            hint = m.addAction(theme.icon("cut"), f"Split the clip first ({hotkeys.tip(self.s, 'key_split')}) to "
                                                  "silence or turn down a part")
            hint.setEnabled(False)
        m.addSeparator()
        clean = m.addMenu(theme.icon("equalizer"), "Clean up")
        clean.setToolTipsVisible(True)
        for key, name, text in edits.CLEAN:
            act = clean.addAction(name)
            act.setCheckable(True)
            act.setChecked(key in row.fx.clean)
            act.setToolTip(text)
            act.triggered.connect(lambda on, k=key: self._clean(row, k, on))
        off = row.fx.offset
        mv = m.addAction(theme.icon("stopwatch"), "Move in time…" + (
            f"  ({abs(off) * 1000:.0f} ms {'later' if off > 0 else 'earlier'})" if off else ""))
        mv.triggered.connect(lambda: self._offset(row))
        m.addSeparator()
        back = m.addAction(theme.icon("undo"), "Back as recorded")
        back.setEnabled(not row.fx.is_default())
        back.triggered.connect(lambda: row.set_fx(edits.TrackFx()))
        m.exec(row.more.mapToGlobal(QPoint(0, row.more.height())))

    def _clean(self, row, key: str, on: bool):
        keys = [k for k in row.fx.clean if k != key]
        if on:
            if key in ("strong", "light"):              # one kind of noise removal at a time
                keys = [k for k in keys if k not in ("strong", "light")]
            keys.append(key)
        order = [k for k, _n, _t in edits.CLEAN]
        row.set_fx(_replace(row.fx, clean=sorted(keys, key=order.index)))

    def _offset(self, row):
        was = row.fx
        d = OffsetDialog(self.window(), row.title, was.offset, toggle=lambda: self.view and self.view.toggle())
        d.moved.connect(lambda s: row.set_fx(_replace(row.fx, offset=s)))
        if not d.exec():
            row.set_fx(was)

    # ================================================================ music
    def _add_music(self):
        start = self.s["editor_music_dir"] or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.MusicLocation)
        path, _ = QFileDialog.getOpenFileName(self.window(), "Music under the clip", start, SOUND_FILES)
        if not path:
            return
        path = os.path.normpath(path)
        self.s.set("editor_music_dir", str(Path(path).parent))
        old, self._music_aid = self._music_aid, None
        self.mixer.set_music(path, emit=False)
        if self.view is not None:
            self._music_aid = self.view.add_audio(path)
        self.mixer.set_span(self.timeline.duration, self.timeline.a, self.timeline.b, self._dropped_spans())
        self.mixer._changed()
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

    def _music_menu(self, row):
        mu = self.mixer.music
        if mu is None:
            return
        m = QMenu(self)
        tl = self.timeline
        t = self.view.time if self.view else 0.0
        here = edits.to_output(edits.kept(tl.a, tl.b, tl.kept_parts()), t)
        at_start = m.addAction("Start it with the part")
        at_start.setCheckable(True)
        at_start.setChecked(mu.start <= 0)
        at_start.triggered.connect(lambda: self.mixer.set_music_options(start=0.0))
        at_here = m.addAction("Start it here, at the playhead" + (f"  ({_clock(here)} in)" if here else ""))
        at_here.setCheckable(True)
        at_here.setChecked(mu.start > 0)
        at_here.setEnabled(bool(here))
        at_here.triggered.connect(lambda: self.mixer.set_music_options(start=float(here or 0.0)))
        fade = m.addAction("Fade it out at the end")
        fade.setCheckable(True)
        fade.setChecked(mu.fade)
        fade.triggered.connect(lambda on: self.mixer.set_music_options(fade=bool(on)))
        m.addSeparator()
        m.addAction(theme.icon("replace"), "Another song…").triggered.connect(self._add_music)
        m.addAction(theme.icon("delete"), "Remove the music").triggered.connect(self._remove_music)
        m.exec(row.more.mapToGlobal(QPoint(0, row.more.height())))

    # ================================================================ the picture
    def _choose_lut(self):
        start = str(Path(self.lut_path).parent) if self.lut_path else (self.s["editor_lut_dir"] or "")
        path, _ = QFileDialog.getOpenFileName(self.window(), "A colour look", start, "Colour looks (*.cube)")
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
        self._crop_preview()
        self.view.set_colour(e.bright, e.contrast, e.sat)
        f = []
        if e.lut:
            f.append(f"lut3d=file={edits.esc(edits.safe_file(e.lut))}")
        if e.sharpen:
            f.append("unsharp=5:5:0.6:5:5:0")
        self.view.set_filters(",".join(f))
        self._text_shown = None
        self._preview_text(self.view.time)

    def _preview_text(self, t: float):
        if self.view is None:
            return
        it = self.item
        words = self.text_edit.text().strip()
        show, where, aspect = "", "bottom", 16 / 9
        if words and it is not None and it.width and self.preset not in ("copy", "audio") and \
                it.kind not in ("screenshot", "audio"):
            tl = self.timeline
            out = edits.to_output(edits.kept(tl.a, tl.b, tl.kept_parts()), t)
            secs = float(self.text_long.currentData() or 0.0)
            speed = float(self.speed.currentData() or 1.0)
            if out is not None and (secs <= 0 or out / max(0.05, speed) < secs):
                show = words
            where = self.text_where.currentData() or "bottom"
            vertical = self.preset not in ("copy", "audio") and (self.shape.current == 1 or (
                self.preset == "share" and exporter.TARGET.get(self.target.currentData() or "",
                                                               exporter.TARGETS[0]).vertical))
            aspect = 9 / 16 if vertical and self.fill.current == 0 else it.width / max(1, it.height)
        state = (show, where, round(aspect, 3))
        if state != self._text_shown:
            self._text_shown = state
            self.view.set_text(show, where, aspect)

    # ================================================================ a frame
    def save_frame(self):
        it = self.item
        if it is None or self.view is None or it.kind in ("screenshot", "audio"):
            return
        t = self.view.time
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
                    self.notify(f"Saved {out.name}, beside the clip.", "good")
                else:
                    self.notify("This frame couldn't be saved as a picture.", "bad")
            self._ready.emit(done)
        threading.Thread(target=work, daemon=True).start()

    def use_as_cover(self):
        it = self.item
        if it is None or self.view is None or it.kind in ("screenshot", "audio"):
            return
        if lib.write_meta(it.path, cover=round(self.view.time, 3)):
            it.cover = round(self.view.time, 3)
            self.library.add(it.path)
            self.notify("The clip's card shows this frame now.", "good")
        else:
            self.notify("The clip's picture couldn't be changed: is its folder read-only?", "bad")

    # ================================================================ captions
    def _caps_state(self):
        busy = self.speech.busy
        have = bool(self.caption_lines)
        self.caps_make_box.setVisible(not have and not busy)
        self.caps_busy_box.setVisible(busy)
        self.caps_have_box.setVisible(have and not busy)
        if have:
            name = dict(speech.LANGUAGES).get(self.caption_lang, self.caption_lang)
            n = len(self.caption_lines)
            self.caps_summary.setText(f"{n} line{'s' if n != 1 else ''}" +
                                      (f" in {name}" if name and self.caption_lang != "auto" else "") + ".")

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
            self._caps_message("Captions need whisper.cpp, which isn't in this copy of Hindsight.", "bad")
            return
        if not speech.ready():
            box = QMessageBox(self.window())
            box.setWindowTitle("Download the speech model?")
            box.setText(f"Captions are written by a speech model on this PC. It's {speech.MODEL_MB} MB, downloaded "
                        "once from Hugging Face; your clips stay here.")
            dl = box.addButton("Download", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(dl)
            box.exec()
            if box.clickedButton() is not dl:
                return
            self._caps_then_make = True
            self.speech.download()
            self._caps_state()
            return
        track = int(self.caps_track.currentData() or 0)
        self._caps_for = it.path
        self._caps_track_used = track
        self.caps_bar.setValue(0)
        self.caps_busy_text.setText("Getting the speech…")
        self.speech.start(it.path, track, self.timeline.a, self.timeline.b, self.caps_lang.currentData() or "auto")
        self._caps_state()

    def _caps_progress(self, f: float, what: str):
        self.caps_bar.setValue(int(f * 1000))
        self.caps_busy_text.setText(f"{what} {int(f * 100)} %" if "%" not in what and "MB" not in what else what)

    def _caps_done(self, lines, lang: str, err: str):
        if lines is None:
            self._caps_then_make = False
            self._caps_message(err or "Stopped.", "bad" if err else "dim")
        elif self._caps_then_make:              # the model is here now: on to the captions
            self._caps_then_make = False
            self._caps_state()
            self._make_captions()
            return
        elif not lines:
            self._caps_message("No speech was found in the part to save. Is it on another track?", "warn")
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
        d.setWindowTitle("The captions' words")
        lay = QVBoxLayout(d)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        t = theme.label("One caption a line: when it's shown, then its words. Change the words, or the times "
                        "(minutes:seconds). A line taken out is gone.", "Body", "dim")
        t.setWordWrap(True)
        lay.addWidget(t)
        ed = QPlainTextEdit()
        ed.setPlainText(speech.to_text(self.caption_lines))
        ed.setFont(look.tabular("Body"))
        ed.setAccessibleName("The captions")
        lay.addWidget(ed, 1)
        box = QDialogButtonBox()
        box.addButton("Save", QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        box.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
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
        self.notify("The captions are gone from this clip.", "good")

    def _caps_preview(self):
        if self.view is None:
            return
        it = self.item
        lines = self.caption_lines if it is not None and it.kind not in ("screenshot", "audio") else []
        if not lines:
            self.view.set_subtitles("")
            return
        text = edits.captions_srt(edits.Edit(captions=[tuple(x) for x in lines]),
                                  [(0.0, max(b for _a, b, _w in lines) + 1.0)])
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
        if e.captions and not e.captions_burn and job.preset == "share" and job.tgt.key != "youtube":
            lines.append(f"{job.tgt.name} doesn't show captions kept in the file: choose On the picture in Captions.")
            role = "warn"
        if e.smooth and job.preset not in ("copy", "audio") and job.speed < 1:
            lines.append("Smooth slow motion takes a while to save: about half a minute for each second of the clip.")
        if job.preset == "copy" and len(job.parts) > 1:
            lines.append(f"{len(job.parts)} parts, each starting on the nearest second before.")
        return lines, role
