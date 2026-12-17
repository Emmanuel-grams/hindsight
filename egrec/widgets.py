"""Hindsight's own controls, painted from the EG tokens (eg_theme.tokens()) so every theme and state looks finished."""
from __future__ import annotations

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation,
                            Signal, QPropertyAnimation)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLayout,
                               QLineEdit, QPushButton, QSizePolicy, QSpinBox, QStyle, QStyleOptionButton,
                               QStyleOptionComboBox, QStyleOptionFocusRect, QStylePainter, QVBoxLayout, QWidget,
                               QGraphicsOpacityEffect)

from . import eg_theme as theme
from . import hotkeys
from .i18n import tr

NEG = -200.0


def ms(usual: int) -> int:
    """A duration, or none when Windows' animations are off."""
    return usual if theme.animations_allowed() else 0


def _ease(kind: str) -> QEasingCurve:
    x1, y1, x2, y2 = theme.EASE.get(kind, theme.EASE["move"])
    c = QEasingCurve(QEasingCurve.Type.BezierSpline)
    c.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))
    return c


class Anim:
    """An animated number that repaints a widget; finishes at once when motion is off."""

    def __init__(self, widget: QWidget, value: float = 0.0):
        self.w, self.value = widget, value
        self._a = QVariantAnimation(widget)
        self._a.valueChanged.connect(self._step)

    def _step(self, v):
        self.value = float(v)
        self.w.update()

    def to(self, target: float, duration: int = theme.FAST, kind: str = "move"):
        self._a.stop()
        d = ms(duration)
        if d <= 0 or abs(target - self.value) < 1e-6:
            self.value = target
            self.w.update()
            return
        self._a.setDuration(d)
        self._a.setEasingCurve(_ease(kind))
        self._a.setStartValue(self.value)
        self._a.setEndValue(float(target))
        self._a.start()


PAGE_MOST = 1896         # a page's widest content (the Capture page's cards at their widest, and its side column)


class PageWidth(QObject):
    """Keeps a scrolling page's content at most `most` wide on a big screen, centred (or against its left side), by
    its layout's side margins, so rows don't stretch until a switch is far from its words and lines are too long to
    read. margins: the layout's own left and right margins, kept as they are up to that width."""

    def __init__(self, scroll, layout, most: int, margins: tuple[int, int], centred: bool = True):
        super().__init__(scroll)
        self.scroll, self.lay, self.most, self.centred = scroll, layout, most, centred
        self.side = margins
        scroll.viewport().installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.Resize:
            self.fit()
        return False

    def fit(self):
        left, right = self.side
        extra = max(0, self.scroll.viewport().width() - left - right - self.most)
        a, b = (extra // 2, extra - extra // 2) if self.centred else (0, extra)
        m = self.lay.contentsMargins()
        want = (left + a, m.top(), right + b, m.bottom())
        if (m.left(), m.top(), m.right(), m.bottom()) != want:
            self.lay.setContentsMargins(*want)


class DropWhenNarrow(QObject):
    """Hides a row's less needed parts, a group at a time in the order given, while the row is narrower than it asks to
    be, and shows them again when there's room (the clip editor's play bar in a small window: its time was cut and the
    volume lay over it). Only what it hid itself is shown again."""

    def __init__(self, row: QWidget, groups: list[tuple[QWidget, ...]]):
        super().__init__(row)
        self.row, self.groups = row, groups
        self._dropped: set = set()
        row.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self.fit()
        return False

    def fit(self):
        lay = self.row.layout()
        gap = max(0, lay.spacing())

        def width(group):
            return sum(max(w.minimumSizeHint().width(), w.minimumWidth()) + gap for w in group)

        lay.invalidate()
        need = lay.minimumSize().width() + sum(width(g) for g in self.groups if g[0] in self._dropped)
        drop: set = set()
        for g in self.groups:
            if need <= self.row.width():
                break
            drop.update(g)
            need -= width(g)
        for g in self.groups:
            for w in g:
                if (w in drop) != (w in self._dropped):
                    w.setVisible(w not in drop)
        self._dropped = drop


class WordsWhenRoom(QObject):
    """Buttons that show only their icon, their words moved to the tool tip, while their row is narrower than it asks
    to be (the timeline's Add music and Reset sound in a small window, in the longer languages), and their words again
    when there's room; a Segmented among them (whole=True, with icons) shows only its icons the same way. Each one's
    width with its words is remembered, so the row doesn't flip back and forth."""

    def __init__(self, row: QWidget, buttons: tuple):
        super().__init__(row)
        self.row, self.buttons = row, buttons
        self._words = {b: b.text() if hasattr(b, "text") else "" for b in buttons}
        self._tips = {b: b.toolTip() for b in buttons}
        self._full: dict = {}           # a button's width with its words
        self._short = False
        row.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self.fit()
        return False

    def fit(self):
        lay = self.row.layout()
        lay.invalidate()
        shown = [b for b in self.buttons if b.isVisibleTo(self.row)]
        if not self._short:
            for b in shown:
                self._full[b] = b.minimumSizeHint().width()
            if lay.minimumSize().width() > self.row.width():
                self._set(True)
            return
        more = 0
        for b in shown:
            full = self._full.get(b) or (b.full_width() if isinstance(b, Segmented) else
                                         b.minimumSizeHint().width() + b.fontMetrics().horizontalAdvance(self._words[b]) + 8)
            more += max(0, full - b.minimumSizeHint().width())
        if lay.minimumSize().width() + more <= self.row.width():
            self._set(False)

    def _set(self, short: bool):
        self._short = short
        for b in self.buttons:
            if isinstance(b, Segmented):
                b.set_short(short)
                continue
            words = self._words[b]
            b.setText("" if short else words)
            b.setIconSize(QSize(15, 15) if short else QSize(19, 15))
            b.setStyleSheet("QPushButton { padding: 0 6px; }" if short else "")   # as small as the tool buttons
            tip = self._tips[b]
            b.setToolTip(f"{words}\n{tip}" if short and tip else words if short else tip)
            b.setAccessibleName(words)


class ResetButton(QPushButton):
    """↻ at the end of an option's row: the option back to how it starts. Always in its place (nothing moves when an
    option changes), dim and not clickable while there's nothing to reset."""

    def __init__(self, what: str):
        super().__init__()
        self.setProperty("kind", "ghost")
        self.setIcon(theme.icon("refresh"))
        self.setIconSize(QSize(13, 13))
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("Reset: {what}", what=what))
        self.setAccessibleName(tr("Reset: {what}", what=what))
        self.setStyleSheet("QPushButton { padding: 0; min-height: 0; }")
        self.setEnabled(False)


def hline() -> QFrame:
    f = QFrame()
    f.setObjectName("hline")
    f.setFixedHeight(1)
    return f


def vline() -> QFrame:
    f = QFrame()
    f.setObjectName("vline")
    f.setFixedWidth(1)
    return f


def card(margins=(16, 14, 16, 16), spacing=10) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return f, lay


def accent_button(text: str) -> QPushButton:
    b = QPushButton(text)
    b.setProperty("accent", "true")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setMinimumHeight(theme.H_CONTROL)
    return b


def button(text: str, kind: str | None = None, icon: str | None = None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if icon:
        b.setIcon(theme.icon(icon))
        # a glyph drawn in the middle of a wider box: a little more room between the icon and the words
        b.setIconSize(QSize(19, 15) if text else QSize(15, 15))
    b.setMinimumHeight(theme.H_CONTROL)
    return b


class Question(QDialog):
    """A question in Hindsight's own look (not Windows' message box): a heading, what it means, and a button that says
    what it does beside one that doesn't."""

    def __init__(self, parent, title: str, heading: str, text: str, yes: str, no: str = ""):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(theme.label(heading, "Subtitle"))
        body = theme.label(text, "Body", "dim")
        body.setWordWrap(True)
        body.setMinimumWidth(400)
        body.setMaximumWidth(460)
        lay.addWidget(body)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        ok, cancel = accent_button(yes), button(no or tr("Cancel"))
        row.addWidget(ok)
        row.addWidget(cancel)
        lay.addSpacing(6)
        lay.addLayout(row)
        ok.setDefault(True)
        ok.setFocus()
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)


def ask(parent, title: str, heading: str, text: str, yes: str, no: str = "") -> bool:
    """Question(...) asked; True for yes."""
    return Question(parent.window() if parent is not None else None, title, heading, text, yes, no).exec() ==         QDialog.DialogCode.Accepted


class ToolStrip(QWidget):
    """Buttons with icons in a row that show their words when there's room and only their icons when there isn't, so
    they never hold a card wider than its window (their tooltips and names still say what they do)."""

    def __init__(self, spacing: int = 6):
        super().__init__()
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(spacing)
        self.lay.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)     # its own hints decide, below
        self.items: list[list] = []                     # [button, words]
        self.compact = False
        self._full = self._small = 0

    def add(self, b: QPushButton):
        if not b.accessibleName():
            b.setAccessibleName(b.text())
        self.items.append([b, b.text()])
        self.lay.addWidget(b)
        b.installEventFilter(self)
        self._measure()

    def set_text(self, b: QPushButton, words: str):
        for it in self.items:
            if it[0] is b and it[1] != words:
                it[1] = words
                self._measure()

    def _square(self, b: QPushButton) -> int:
        return max(30, b.minimumHeight())                # as an icon button: square

    def _measure(self):
        full = small = 0
        shown = [it for it in self.items if not it[0].isHidden()]
        for b, words in shown:
            b.setMinimumWidth(0)
            b.setMaximumWidth(16777215)
            b.setText(words)
            b.setIconSize(QSize(19, 15))
            full += b.sizeHint().width()
            small += self._square(b)
        gaps = self.lay.spacing() * max(0, len(shown) - 1)
        self._full, self._small = full + gaps, small + gaps
        self.compact = False                            # (as measured: words showing)
        self._apply()
        self.updateGeometry()

    def _apply(self):
        compact = self.width() < self._full
        if compact == self.compact:
            return
        self.compact = compact
        for b, words in self.items:
            b.setText("" if compact else words)
            b.setIconSize(QSize(15, 15) if compact else QSize(19, 15))
            if compact:
                b.setFixedWidth(self._square(b))
            else:
                b.setMinimumWidth(0)
                b.setMaximumWidth(16777215)

    def sizeHint(self) -> QSize:
        return QSize(self._full, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(self._small, super().minimumSizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._apply()

    def showEvent(self, e):
        super().showEvent(e)
        self._measure()                                 # with the window's style sheet, as it's drawn

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._measure()
        return False

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._measure()


# ---------------------------------------------------------------- toggle switch

class WrapCheck(QCheckBox):
    """A check box whose words go on to more lines where they don't fit. A QCheckBox keeps them on one line and asks for
    all of their width, so in a narrow panel (the clip editor's) one long one made the whole panel wider than it's
    shown, and every row lost its right end. The box sits by the first line; a click anywhere on the words ticks it."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._words = QLabel(text, self)
        self._words.setWordWrap(True)
        self._words.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAccessibleName(text)

    def text(self) -> str:
        return self._words.text()

    def setText(self, text: str):
        self._words.setText(text)
        self.setAccessibleName(text)
        self.updateGeometry()
        self._place()

    def _box(self):
        """The box's rectangle, and where the words start."""
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        r = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self)
        return r, r.width() + self.style().pixelMetric(QStyle.PixelMetric.PM_CheckBoxLabelSpacing, opt, self)

    def _line(self) -> int:
        return self._words.fontMetrics().height()

    def sizeHint(self):
        r, indent = self._box()
        s = self._words.sizeHint()
        return QSize(indent + s.width(), max(r.height(), s.height()))

    def minimumSizeHint(self):
        r, indent = self._box()
        return QSize(indent + self._words.minimumSizeHint().width(), max(r.height(), self._line()))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        r, indent = self._box()
        top = max(0, (r.height() - self._line()) // 2)
        return max(r.height(), top + self._words.heightForWidth(max(1, w - indent)))

    def _place(self):
        r, indent = self._box()
        top = max(0, (r.height() - self._line()) // 2)
        w = max(1, self.width() - indent)
        self._words.setGeometry(indent, top, w, self._words.heightForWidth(w))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.EnabledChange:          # words as faint as other things that can't be used
            self._words.setProperty("role", None if self.isEnabled() else "hint")
            self._words.style().unpolish(self._words)
            self._words.style().polish(self._words)
        elif e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._words.setFont(self.font())
            self.updateGeometry()
            self._place()

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, e):
        p = QStylePainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        r, _ = self._box()
        r.moveTop(max(0, (self._line() - r.height()) // 2))         # beside the first line
        opt.rect = r
        if self.hasFocus():                                          # a keyboard's focus: the accent edge, as fields have
            opt.state |= QStyle.StateFlag.State_MouseOver
        p.drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, opt)
        if self.hasFocus() and opt.state & QStyle.StateFlag.State_HasFocus:
            f = QStyleOptionFocusRect()
            f.initFrom(self)
            f.rect = self._words.geometry().adjusted(-2, -1, 2, 1)
            p.drawPrimitive(QStyle.PrimitiveElement.PE_FrameFocusRect, f)


class ToggleSwitch(QAbstractButton):
    """38 × 22: a pill track, border-coloured when off and accent when on, a white knob that slides."""

    def __init__(self, parent=None, checked: bool = False, name: str = ""):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(name)
        self._pos = Anim(self, 1.0 if checked else 0.0)
        self._hover = Anim(self, 0.0)
        self.toggled.connect(lambda on: self._pos.to(1.0 if on else 0.0, theme.FAST, "move"))
        theme.notifier.changed.connect(self.update)

    def setChecked(self, on: bool):
        super().setChecked(on)
        if hasattr(self, "_pos"):
            self._pos.value = 1.0 if on else 0.0
            self.update()

    def sizeHint(self):
        return QSize(40, 24)

    def enterEvent(self, e):
        self._hover.to(1.0, theme.FASTER, "fade")

    def leaveEvent(self, e):
        self._hover.to(0.0, theme.FAST, "fade")

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, (self.height() - 20) / 2, 38, 20)
        t = self._pos.value
        on_col = k.accent if self.isEnabled() else k.text3
        track = theme.blend(k.field, on_col, t) if t > 0 else QColor(k.field)
        border = theme.blend(theme.blend(k.border, k.text, .25 * self._hover.value), on_col, t)
        p.setPen(QPen(border, 1.2))
        p.setBrush(track)
        p.drawRoundedRect(r, 10, 10)
        rad = 6.0 + 1.0 * self._hover.value
        cx = r.left() + 10 + t * (r.width() - 20)
        knob = theme.blend(k.text2, k.onAccent, t) if self.isEnabled() else k.text3
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(knob)
        p.drawEllipse(QPointF(cx, r.center().y()), rad, rad)
        if self.hasFocus() and self.focusPolicy() != Qt.FocusPolicy.NoFocus and self.property("kbfocus"):
            p.setPen(QPen(k.accent, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(-2, -2, 2, 2), 12, 12)

    def focusInEvent(self, e):
        self.setProperty("kbfocus", e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason))
        super().focusInEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle()
            return
        super().keyPressEvent(e)


# ---------------------------------------------------------------- segmented control

class Combo(QComboBox):
    """A drop-down whose shown text ends in … when it's too long for its width (Qt cuts it off mid-letter), with the
    whole of it as its tip. Otherwise painted as QComboBox paints itself."""

    def paintEvent(self, e):
        if self.isEditable():
            return super().paintEvent(e)
        p = QStylePainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        if self.currentIndex() < 0 and self.placeholderText():
            opt.palette.setBrush(opt.palette.ColorRole.ButtonText, opt.palette.placeholderText())
            opt.currentText = self.placeholderText()
        r = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt, QStyle.SubControl.SC_ComboBoxEditField,
                                        self)
        room = r.width() - (opt.iconSize.width() + 4 if not opt.currentIcon.isNull() else 0) - 4
        whole = opt.currentText
        opt.currentText = self.fontMetrics().elidedText(whole, Qt.TextElideMode.ElideRight, max(0, room))
        cut = opt.currentText != whole
        if cut != getattr(self, "_cut", False) or (cut and self.toolTip() != whole):
            self._cut = cut                             # the whole text as its tip while it's cut short
            if cut:
                self._tip = self.toolTip() if not getattr(self, "_tip_set", False) else self._tip
                self._tip_set = True
                self.setToolTip(whole)
            elif getattr(self, "_tip_set", False):
                self.setToolTip(self._tip)
                self._tip_set = False
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)


class FontCombo(Combo):
    """A font: Hindsight's own first, then every installed and added one, each name shown in its own font. Only the
    chosen one is listed until the list is opened or the box gets the keyboard (hundreds of fonts: built when
    wanted, not with the editor)."""

    def __init__(self, name: str, own_label: str, parent=None):
        super().__init__(parent)
        self.setAccessibleName(name)
        self._own_label = own_label
        self._filled = False
        self.addItem(own_label, "")
        self.view().setUniformItemSizes(True)

    def family(self) -> str:
        return self.currentData() or ""

    def set_family(self, family: str):
        """Shown as chosen, without a signal (added to the list if it isn't in it yet)."""
        self.blockSignals(True)
        i = self.findData(family or "")
        if i < 0:
            self._add(family)
            i = self.count() - 1
        self.setCurrentIndex(i)
        self.blockSignals(False)

    def refill(self):
        """Fonts added: listed again when it's next opened."""
        self._filled = False

    def _add(self, family: str):
        from . import fonts
        self.addItem(family, family)
        if fonts.readable(family):
            f = QFont(family)
            f.setPixelSize(max(12, self.fontMetrics().height() - 2))
            self.setItemData(self.count() - 1, f, Qt.ItemDataRole.FontRole)

    def fill(self):
        if self._filled:
            return
        from . import fonts
        cur = self.family()
        self.blockSignals(True)
        self.clear()
        self.addItem(self._own_label, "")
        for fam in fonts.families():
            self._add(fam)
        i = self.findData(cur)
        if i < 0 and cur:
            self._add(cur)                          # (a font since uninstalled: still shown as chosen)
            i = self.count() - 1
        self.setCurrentIndex(max(0, i))
        self.blockSignals(False)
        self._filled = True

    def showPopup(self):
        self.fill()
        super().showPopup()

    def focusInEvent(self, e):
        self.fill()
        super().focusInEvent(e)


class Segmented(QWidget):
    """2–5 mutually exclusive options in a well; the chosen one is a lighter pill that slides."""
    changed = Signal(int)

    def __init__(self, options: list[str], parent=None, current: int = 0, icons: list[str] | None = None,
                 snug: bool = False, whole: bool = False):
        super().__init__(parent)
        self.options, self.icons = options, icons or []
        self.snug = snug                    # each part as wide as its words (else all as wide as the widest)
        self.whole = whole                  # never narrower than it asks (its row makes room, or shows only icons)
        self.short = False                  # only its icons (WordsWhenRoom, in a row short of room)
        self.current = current
        self.hover = -1
        self._x = Anim(self, float(current))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(theme.H_CONTROL)
        self.setAccessibleName(" / ".join(options))
        theme.notifier.changed.connect(self.update)

    def _needs(self, short: bool | None = None) -> list[int]:
        if (self.short if short is None else short) and self.icons:
            return [30] * len(self.options)
        fm = QFontMetrics(theme.font("Body"))
        return [fm.horizontalAdvance(o) + 28 + (20 if self.icons else 0) for o in self.options]

    def _width(self, short: bool | None = None) -> int:
        need = self._needs(short)
        return (sum(need) if self.snug else max(need) * len(need)) + 6

    def sizeHint(self):
        return QSize(self._width(), theme.H_CONTROL)

    def minimumSizeHint(self):
        return self.sizeHint() if self.whole else super().minimumSizeHint()

    def full_width(self) -> int:
        """Its width with its words."""
        return self._width(False)

    def set_short(self, short: bool):
        if short != self.short and self.icons:
            self.short = short
            self.updateGeometry()
            self.update()

    def set_current(self, i: int, animate: bool = True):
        i = max(0, min(len(self.options) - 1, i))
        if i == self.current:
            return
        self.current = i
        if animate:
            self._x.to(float(i), theme.NORMAL, "move")
        else:
            self._x.value = float(i)
            self.update()
        self.changed.emit(i)

    def _edges(self) -> list[float]:
        """Where each part starts, and where the last ends."""
        n, room = len(self.options), self.width() - 6
        if not self.snug:
            return [3 + room * i / n for i in range(n + 1)]
        need = self._needs()
        x, out = 3.0, [3.0]
        for v in need:
            x += room * v / sum(need)
            out.append(x)
        return out

    def _seg(self, i: int | float) -> QRectF:
        """Part i; between two (the pill on its way) part way from one to the other."""
        ed = self._edges()
        n = len(self.options)
        a = max(0, min(n - 1, int(i)))
        f = max(0.0, min(1.0, i - a)) if a < n - 1 else 0.0
        b = min(n - 1, a + 1)
        x = ed[a] + (ed[b] - ed[a]) * f
        w = (ed[a + 1] - ed[a]) + ((ed[b + 1] - ed[b]) - (ed[a + 1] - ed[a])) * f
        return QRectF(x, 3, w, self.height() - 6)

    def _at(self, x: float) -> int:
        ed = self._edges()
        return next((i for i in range(len(self.options)) if ed[i] <= x < ed[i + 1]), -1)

    def mouseMoveEvent(self, e):
        h = self._at(e.position().x())
        if h != self.hover:
            self.hover = h
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._at(e.position().x())
        if i >= 0:
            self.set_current(i)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set_current(self.current - 1)
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set_current(self.current + 1)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(k.border, 1))
        p.setBrush(k.field)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), theme.R_CONTROL, theme.R_CONTROL)
        if 0 <= self.hover != self.current:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(k.hover)
            p.drawRoundedRect(self._seg(self.hover), 4, 4)
        pill = self._seg(self._x.value)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.blend(k.field, k.text, .13) if k.dark else QColor("white"))
        p.drawRoundedRect(pill, 4, 4)
        if not k.dark:
            p.setPen(QPen(k.border, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(pill.adjusted(.5, .5, -.5, -.5), 4, 4)
        p.setFont(theme.font("Body"))
        fm = QFontMetrics(theme.font("Body"))
        # the icons go first when the words don't fit beside them; then the words are shortened with …
        icons = bool(self.icons) and all(fm.horizontalAdvance(o) + 34 <= self._seg(i).width()
                                         for i, o in enumerate(self.options))
        for i, o in enumerate(self.options):
            r = self._seg(i)
            col = k.text if i == self.current else k.text2
            if not self.isEnabled():
                col = k.text3
            if self.short and i < len(self.icons):                  # only the icons (the words are in its tool tip)
                theme.paint_icon(p, QRectF(r.center().x() - 7, r.center().y() - 7, 14, 14), self.icons[i], col)
                continue
            icon = icons and i < len(self.icons) and self.icons[i]
            room = int(r.width()) - 12 - (22 if icon else 0)          # too narrow for the words: shortened with …
            o = fm.elidedText(o, Qt.TextElideMode.ElideRight, max(0, room))
            if icon:
                tw = fm.horizontalAdvance(o) + 22
                x0 = r.center().x() - tw / 2
                theme.paint_icon(p, QRectF(x0, r.center().y() - 7, 14, 14), self.icons[i], col)
                p.setPen(col)
                p.drawText(QRectF(x0 + 22, r.top(), tw, r.height()), int(Qt.AlignmentFlag.AlignVCenter), o)
            else:
                p.setPen(col)
                p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), o)
        if self.hasFocus():
            p.setPen(QPen(k.accent, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), theme.R_CONTROL, theme.R_CONTROL)


# ---------------------------------------------------------------- level meter

def level_colour(db: float) -> QColor:
    k = theme.tokens()
    return k.bad if db > -3 else k.warn if db > -12 else k.good


class LevelMeter(QWidget):
    """Horizontal peak meter for one or two channels: RMS as the bar, the peak as a thin mark, a peak hold, a clip light.
    Scale -60 … 0 dBFS. Green to -12, amber to -3, red above (and nothing told by colour alone: the number is shown)."""

    LOW = -60.0

    def __init__(self, parent=None, channels: int = 2, show_scale: bool = False, compact: bool = False):
        super().__init__(parent)
        self.channels = channels
        self.show_scale = show_scale
        self.compact = compact
        self.peak = [NEG, NEG]
        self.rms = [NEG, NEG]
        self.hold = [NEG, NEG]
        self._hold_t = [0, 0]
        self.clipped = False
        self.active = False
        self.setMinimumWidth(120)
        self.setFixedHeight((10 if compact else 14) + (14 if show_scale else 0))
        self.setAccessibleName(tr("Level"))
        theme.notifier.changed.connect(self.update)

    def set_levels(self, peak: tuple[float, float], rms: tuple[float, float], clipped: bool = False):
        import time
        now = time.monotonic()
        self.active = True
        for c in range(2):
            # the bar falls back at 24 dB/s, as a PPM does, so it doesn't flicker
            self.peak[c] = max(peak[c], self.peak[c] - 0.8)
            self.rms[c] = max(rms[c], self.rms[c] - 0.8)
            if peak[c] >= self.hold[c] or now - self._hold_t[c] > 1.5:
                self.hold[c] = peak[c]
                self._hold_t[c] = now
        if clipped:
            self.clipped = True
        self.setAccessibleDescription(tr("{number:.0f} dB", number=max(self.peak)))
        self.update()

    def clear(self):
        self.peak = [NEG, NEG]
        self.rms = [NEG, NEG]
        self.hold = [NEG, NEG]
        self.clipped = False
        self.active = False
        self.update()

    def mousePressEvent(self, e):
        self.clipped = False
        self.update()

    def _x(self, db: float, w: float) -> float:
        return max(0.0, min(1.0, (db - self.LOW) / -self.LOW)) * w

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar_h = self.height() - (14 if self.show_scale else 0)
        clip_w = 8
        w = self.width() - clip_w - 4
        r = QRectF(0, 0, w, bar_h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.field)
        p.drawRoundedRect(r, 3, 3)
        n = self.channels
        gap = 1 if n > 1 else 0
        ch_h = (bar_h - 2 - gap * (n - 1)) / n
        zones = ((-60, -12, k.good), (-12, -3, k.warn), (-3, 0, k.bad))
        for c in range(n):
            y = 1 + c * (ch_h + gap)
            # dim zones behind, so the scale reads even when quiet
            for lo, hi, col in zones:
                x0, x1 = self._x(lo, w - 2), self._x(hi, w - 2)
                p.setBrush(theme.alpha(col, .10 if k.dark else .14))
                p.drawRect(QRectF(1 + x0, y, x1 - x0, ch_h))
            if not self.active:
                continue
            for value, strength in ((self.rms[c], .95), (self.peak[c], .45)):
                xv = self._x(value, w - 2)
                for lo, hi, col in zones:
                    x0, x1 = self._x(lo, w - 2), self._x(hi, w - 2)
                    if xv <= x0:
                        break
                    p.setBrush(theme.alpha(col, strength))
                    p.drawRect(QRectF(1 + x0, y, min(xv, x1) - x0, ch_h))
            hx = self._x(self.hold[c], w - 2)
            if self.hold[c] > self.LOW:
                p.setBrush(level_colour(self.hold[c]))
                p.drawRect(QRectF(1 + hx - 1.5, y, 2, ch_h))
        # the clip light
        p.setBrush(k.bad if self.clipped else k.field)
        p.drawRoundedRect(QRectF(self.width() - clip_w, 0, clip_w, bar_h), 2, 2)
        if self.show_scale:
            p.setPen(k.text2)
            f = theme.font("Caption")
            f.setPixelSize(10)
            p.setFont(f)
            for db in (-60, -48, -36, -24, -12, -6, -3, 0):
                x = 1 + self._x(db, w - 2)
                txt = str(db)
                fm = QFontMetrics(f)
                tw = fm.horizontalAdvance(txt)
                tx = min(max(0, x - tw / 2), w - tw)
                p.drawText(QPointF(tx, self.height() - 2), txt)


# ---------------------------------------------------------------- the big round buttons

class RoundAction(QAbstractButton):
    """A round button with a symbol, a title and a caption beside it: Record / Stop, Save clip."""

    def __init__(self, kind: str = "record", parent=None):
        super().__init__(parent)
        self.kind = kind            # record | stop
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._hover = Anim(self, 0.0)
        self._pulse = 0.0
        self._pulse_timer = QTimer(self, interval=50, timeout=self._tick)
        self.setFixedSize(64, 64)
        theme.notifier.changed.connect(self.update)

    def set_kind(self, kind: str):
        self.kind = kind
        self.setAccessibleName(tr("Stop recording") if kind == "stop" else tr("Start recording"))
        if kind == "stop" and theme.animations_allowed():
            self._pulse_timer.start()
        else:
            self._pulse_timer.stop()
            self._pulse = 0.0
        self.update()

    def _tick(self):
        self._pulse = (self._pulse + 0.05) % 1.0
        self.update()

    def enterEvent(self, e):
        self._hover.to(1.0, theme.FASTER, "fade")

    def leaveEvent(self, e):
        self._hover.to(0.0, theme.FAST, "fade")

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        red = QColor(k.bad)
        if self.kind == "stop" and self._pulse:
            ring = theme.alpha(red, .35 * (1 - self._pulse))
            p.setPen(QPen(ring, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            g = 3 * self._pulse
            p.drawEllipse(r.adjusted(-g, -g, g, g))
        base = theme.blend(k.raised, k.text, .06 * self._hover.value) if k.dark else theme.blend(QColor("white"), k.text, .04 * self._hover.value)
        if self.isDown():
            base = theme.blend(base, k.text, .08)
        p.setPen(QPen(theme.blend(k.border, red, .5 * self._hover.value), 1.2))
        p.setBrush(base)
        p.drawEllipse(r)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(red if self.isEnabled() else k.text3)
        c = r.center()
        if self.kind == "stop":
            s = 18
            p.drawRoundedRect(QRectF(c.x() - s / 2, c.y() - s / 2, s, s), 4, 4)
        else:
            rad = 13 + 1.5 * self._hover.value
            p.drawEllipse(c, rad, rad)
        if self.hasFocus() and self.property("kbfocus"):
            p.setPen(QPen(k.accent, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r.adjusted(-3, -3, 3, 3))

    def focusInEvent(self, e):
        self.setProperty("kbfocus", e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason))
        super().focusInEvent(e)


# ---------------------------------------------------------------- navigation rail

class Rail(QWidget):
    """The left rail: the app's pages as icon + caption buttons, a pill that slides to the current one, settings below."""
    changed = Signal(int)
    extra = Signal(str)

    W = 72

    def __init__(self, pages: list[tuple[str, str]], bottom: list[tuple[str, str, str]], parent=None):
        super().__init__(parent)
        self.setObjectName("rail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.pages, self.bottom = pages, bottom
        self.current = 0
        self.chosen_bottom: str | None = None     # a bottom item shown as a page (Settings)
        self.hover = None
        self.badges: dict[int, QColor] = {}
        self._y = Anim(self, float(self.TOP))
        self._h = Anim(self, float(self.ITEM_H))
        self.setFixedWidth(self.W)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        theme.notifier.changed.connect(self.update)

    TOP, ITEM_H, GAP = 52, 58, 4

    def _item(self, i: int | float) -> QRectF:
        return QRectF(8, self.TOP + i * (self.ITEM_H + self.GAP), self.W - 16, self.ITEM_H)

    def _bottom_item(self, j: int) -> QRectF:
        n = len(self.bottom)
        return QRectF(8, self.height() - 12 - (n - j) * (self.ITEM_H - 10 + self.GAP), self.W - 16, self.ITEM_H - 10)

    def item_at(self, pos) -> tuple[str, int] | None:
        for i in range(len(self.pages)):
            if self._item(i).contains(pos):
                return ("page", i)
        for j in range(len(self.bottom)):
            if self._bottom_item(j).contains(pos):
                return ("bottom", j)
        return None

    def _pill_to(self, r: QRectF, animate: bool):
        if animate:
            self._y.to(r.top(), theme.NORMAL, "move")
            self._h.to(r.height(), theme.NORMAL, "move")
        else:
            self._y.value, self._h.value = r.top(), r.height()
            self.update()

    def set_current(self, i: int, animate: bool = True):
        if i == self.current and self.chosen_bottom is None:
            return
        self.current = i
        self.chosen_bottom = None
        self._pill_to(self._item(i), animate)

    def choose_bottom(self, key: str, animate: bool = True):
        """Marks a bottom item (Settings) as the page on show."""
        j = [b[0] for b in self.bottom].index(key)
        self.chosen_bottom = key
        self._pill_to(self._bottom_item(j), animate)

    def resizeEvent(self, e):
        if self.chosen_bottom:
            self.choose_bottom(self.chosen_bottom, False)

    def set_badge(self, i: int, colour: QColor | None):
        if colour is None:
            self.badges.pop(i, None)
        else:
            self.badges[i] = colour
        self.update()

    def mouseMoveEvent(self, e):
        h = self.item_at(e.position())
        if h != self.hover:
            self.hover = h
            self.setCursor(Qt.CursorShape.PointingHandCursor if h else Qt.CursorShape.ArrowCursor)
            self.setToolTip("")
            if h:
                if h[0] == "page":
                    self.setToolTip(self.pages[h[1]][2] if len(self.pages[h[1]]) > 2 else "")
                else:
                    self.setToolTip(self.bottom[h[1]][2])
            self.update()

    def leaveEvent(self, e):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        h = self.item_at(e.position())
        if not h:
            return
        if h[0] == "page":
            self.set_current(h[1])
            self.changed.emit(h[1])
        else:
            self.extra.emit(self.bottom[h[1]][0])

    def empty_at(self, pos) -> bool:
        return self.item_at(pos) is None

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Down:
            i = min(len(self.pages) - 1, self.current + 1)
        elif e.key() == Qt.Key.Key_Up:
            i = max(0, self.current - 1)
        else:
            return super().keyPressEvent(e)
        self.set_current(i)
        self.changed.emit(i)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # the mark: the app's icon, at 24 px, a size it is drawn for at 100, 125, 150 and 200 % (24, 30, 36, 48 px)
        from .look import app_icon
        mark = app_icon().pixmap(QSize(24, 24), self.devicePixelRatioF())
        p.drawPixmap(QRectF((self.W - 24) / 2, 15, 24, 24), mark, QRectF(mark.rect()))
        p.setPen(Qt.PenStyle.NoPen)
        pill = QRectF(8, self._y.value, self.W - 16, self._h.value)
        p.setBrush(k.accentSoft)
        p.drawRoundedRect(pill, 8, 8)
        p.setBrush(k.accent)
        p.drawRoundedRect(QRectF(2, pill.center().y() - 9, 3, 18), 1.5, 1.5)
        cap = theme.font("Caption")
        for i, page in enumerate(self.pages):
            glyph, text = page[0], page[1]
            r = self._item(i)
            sel = i == self.current and self.chosen_bottom is None
            if self.hover == ("page", i) and not sel:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(k.hover)
                p.drawRoundedRect(r, 8, 8)
            col = k.accentText if sel else (k.text if self.hover == ("page", i) else k.text2)
            theme.paint_icon(p, QRectF(r.center().x() - 10, r.top() + 10, 20, 20), glyph, col)
            p.setFont(cap)
            p.setPen(k.text if sel else col)
            p.drawText(QRectF(r.left() - 4, r.top() + 34, r.width() + 8, 16), int(Qt.AlignmentFlag.AlignHCenter), text)
            if i in self.badges:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.badges[i])
                p.drawEllipse(QPointF(r.center().x() + 12, r.top() + 11), 4, 4)
        for j, (key, glyph, tip) in enumerate(self.bottom):
            r = self._bottom_item(j)
            sel = key == self.chosen_bottom
            if self.hover == ("bottom", j) and not sel:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(k.hover)
                p.drawRoundedRect(r, 8, 8)
            col = k.accentText if sel else k.text if self.hover == ("bottom", j) else k.text2
            theme.paint_icon(p, QRectF(r.center().x() - 9, r.center().y() - 9, 18, 18), glyph, col)


# ---------------------------------------------------------------- messages

class Toast(QWidget):
    """Bottom centre of a page: an icon tinted by kind, a sentence, maybe one action; ~3.8 s, hover keeps it."""
    action = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setObjectName("toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 8, 8)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        self.text = QLabel()
        self.text.setMaximumWidth(420)
        self.text.setWordWrap(True)
        self.btn = button("", "ghost")
        self.btn.clicked.connect(self._act)
        self.close_btn = theme.icon_button("close", tr("Close"), 12)
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.clicked.connect(self.hide)
        lay.addWidget(self.icon)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.btn)
        lay.addWidget(self.close_btn)
        self._timer = QTimer(self, singleShot=True, interval=3800, timeout=self._leave)
        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self._fade = QPropertyAnimation(self._fx, b"opacity", self)
        self._cb = None
        self.hide()

    def show_message(self, text: str, kind: str = "info", action: str = "", callback=None, seconds: float = 3.8):
        glyph = {"good": "check", "warn": "warning", "bad": "error", "info": "info"}.get(kind, "info")
        tint = {"good": "good", "warn": "warn", "bad": "bad", "info": "info"}.get(kind, "info")
        self.icon.setPixmap(theme.icon(glyph, tint).pixmap(16, 16))
        self.text.setText(text)
        self.btn.setVisible(bool(action))
        self.btn.setText(action)
        self._cb = callback
        self.setAccessibleName(text)
        self.adjustSize()
        self.place()
        self._fade.stop()
        self._fx.setOpacity(1.0)
        self.show()
        self.raise_()
        self._timer.start(int(seconds * 1000))

    def place(self):
        par = self.parentWidget()
        if par:
            self.adjustSize()
            w = min(self.sizeHint().width(), par.width() - 48)
            self.resize(w, self.sizeHint().height())
            self.move((par.width() - w) // 2, par.height() - self.height() - 20)

    def _act(self):
        if self._cb:
            self._cb()
        self.hide()

    def enterEvent(self, e):
        self._timer.stop()

    def leaveEvent(self, e):
        self._timer.start(1500)

    def _leave(self):
        d = ms(theme.FAST)
        if not d:
            self.hide()
            return
        self._fade.setDuration(d)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.finished.connect(self.hide)
        self._fade.start()


class EmptyState(QWidget):
    """Centred: a large dim icon, a Subtitle, a line or two of text2, at most one button."""

    def __init__(self, glyph: str, title: str, text: str, action: str = "", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(8)
        self.glyph = glyph
        ic = QLabel()
        ic.setFixedSize(56, 56)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ic = ic
        self._paint_icon()
        theme.notifier.changed.connect(self._paint_icon)
        t = theme.label(title, "Subtitle")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d = theme.label(text, "Body", "dim")
        d.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d.setWordWrap(True)
        d.setMaximumWidth(420)
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(4)
        lay.addWidget(t)
        lay.addWidget(d, 0, Qt.AlignmentFlag.AlignHCenter)
        self.button = None
        if action:
            self.button = button(action)
            lay.addSpacing(8)
            lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)

    def _paint_icon(self):
        self._ic.setPixmap(theme.icon(self.glyph, "dim").pixmap(48, 48))


# ---------------------------------------------------------------- a field that takes a key combination

class KeyField(QLineEdit):
    """An action's keys ("Alt+F10"). Click it, or Enter or Space when it has the focus, then press the new keys: any key,
    Del and Backspace too, alone or with Ctrl, Alt, Shift and Win. Esc leaves it as it was. The × (or Del while it isn't
    listening) turns the action off."""
    keysChanged = Signal(str)
    listening = Signal(bool)            # while it is, the keys that work everywhere are let go, so they can be pressed here

    def __init__(self, keys: str = "", parent=None, mouse: bool = False):
        self._listening = False                         # before anything: QLineEdit sends events while it's set up
        self.mouse = mouse                              # mouse side buttons count too (push to talk)
        super().__init__(parent)
        self.setReadOnly(True)
        self.keys = keys or ""
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.off = self.addAction(theme.icon("close", "dim"), QLineEdit.ActionPosition.TrailingPosition)
        self.off.setToolTip(tr("Turn off"))
        self.off.triggered.connect(self._turn_off)
        theme.notifier.changed.connect(lambda: self.off.setIcon(theme.icon("close", "dim")))
        self._show()

    def set_keys(self, keys: str):
        self.keys = keys or ""
        self._show()

    def _show(self):
        if self._listening:
            return
        self.setText(hotkeys.show(self.keys))
        self.setPlaceholderText("")
        self.off.setVisible(bool(self.keys))
        self.setToolTip(tr("Click, then press the keys") if self.isEnabled() else "")

    def listen(self):
        if self._listening:
            return
        self._listening = True
        self.off.setVisible(False)
        self.setText("")
        self.setPlaceholderText(tr("Press a key or a mouse side button…") if self.mouse else tr("Press keys…"))
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.listening.emit(True)

    def _stop(self):
        if not self._listening:
            return
        self._listening = False
        self.listening.emit(False)
        self._show()

    def _take(self, keys: str):
        self.keys = keys
        self._stop()
        self.keysChanged.emit(keys)

    def _turn_off(self):
        self._stop()
        self.keys = ""
        self._show()
        self.keysChanged.emit("")

    def mousePressEvent(self, e):
        if self._listening and self.mouse:
            b = {Qt.MouseButton.BackButton: "Mouse 4", Qt.MouseButton.ForwardButton: "Mouse 5",
                 Qt.MouseButton.MiddleButton: "Middle mouse"}.get(e.button())
            if b:
                e.accept()
                self._take(b)
                return
        if e.button() == Qt.MouseButton.LeftButton:
            self.listen()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._stop()

    def event(self, e):
        if self._listening:
            t = e.type()
            if t == QEvent.Type.ShortcutOverride:       # Ctrl+S, Esc, Del… come here, not to the window's keys
                e.accept()
                return True
            if t == QEvent.Type.KeyPress:               # Tab too, which would otherwise move the focus
                self.keyPressEvent(e)
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self._listening:
            k, plain = e.key(), not (e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
            if plain and k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space, Qt.Key.Key_F2):
                self.listen()
            elif plain and k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.keys:
                self._turn_off()
            else:
                super().keyPressEvent(e)
            return
        e.accept()
        if e.key() == Qt.Key.Key_Escape and not (e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
            self._stop()
            return
        keys = hotkeys.event_keys(e)
        if keys is None:
            mods = hotkeys.held(e.modifiers(), e.nativeVirtualKey())
            if e.nativeVirtualKey() in hotkeys.MODIFIER_KEYS or not e.nativeVirtualKey():
                self.setPlaceholderText(f"{mods}+…" if mods else tr("Press keys…"))
            else:
                self.setPlaceholderText(tr("That key can't be used"))
            return
        self._take(keys)

    def keyReleaseEvent(self, e):
        if not self._listening:
            super().keyReleaseEvent(e)
            return
        e.accept()
        if e.nativeVirtualKey() == 0x2C:                # Print Screen: Windows only tells when it's let go
            self._take(hotkeys.event_keys(e) or "Print Screen")
            return
        mods = hotkeys.held(e.modifiers())
        self.setPlaceholderText(f"{mods}+…" if mods else tr("Press keys…"))


class PadField(QLineEdit):
    """An action's controller buttons ("View + A"). Click it, or Enter or Space when it has the focus, then press the
    buttons together on the controller and let go. Esc leaves it as it was; the × (or Del) turns it off."""
    buttonsChanged = Signal(str)

    def __init__(self, pads, value: str = "", parent=None):
        self._listening = False
        super().__init__(parent)
        self.pads = pads
        self.value = value or ""
        self.setReadOnly(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.off = self.addAction(theme.icon("close", "dim"), QLineEdit.ActionPosition.TrailingPosition)
        self.off.setToolTip(tr("Turn off"))
        self.off.triggered.connect(lambda: self._take(""))
        theme.notifier.changed.connect(lambda: self.off.setIcon(theme.icon("close", "dim")))
        pads.heard.connect(self._heard)
        pads.held.connect(self._held)
        pads.s.changed.connect(lambda k: k in ("inputs_set", "inputs_looks") and self.update())
        self._show()

    def set_value(self, value: str):
        self.value = value or ""
        self._show()

    def _show(self):
        if self._listening:
            return
        self.setPlaceholderText("")
        self.setText("" if self.value else tr("None"))     # buttons are drawn as they look (paintEvent)
        self.setAccessibleDescription(self.value or tr("None"))
        self.off.setVisible(bool(self.value))
        self.setToolTip((self.value + "\n" if self.value else "") + tr("Click, then press buttons on the controller"))
        self.update()

    def _look(self):
        """The buttons' looks from Settings › Button pictures (made again when they change)."""
        from . import padview
        st = self.pads.s
        key = (st["inputs_set"], repr(sorted(dict(st["inputs_looks"]).items())))
        if getattr(self, "_look_for", None) != key:
            self._look_for, self._look_now = key, padview.Look(st)
        return self._look_now

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._listening or not self.value:
            return
        from . import gamepad
        names = gamepad.split(self.value)
        if not names:
            return
        look = self._look()
        h = max(12.0, self.height() * 0.64)
        wide = [h if n in ("A", "B", "X", "Y", "Up", "Down", "Left", "Right") and not look.words(n) else h * 1.7
                for n in names]
        plus = h * 0.6
        room = self.width() - (28 if self.off.isVisible() else 8)
        total = sum(wide) + plus * (len(names) - 1)
        x = max(4.0, (room - total) / 2)
        y = (self.height() - h) / 2
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        k = theme.tokens()
        for i, (n, w) in enumerate(zip(names, wide)):
            if i:
                p.setPen(k.text2)
                p.drawText(QRectF(x, y, plus, h), Qt.AlignmentFlag.AlignCenter, "+")
                x += plus
            look.draw_button(p, QRectF(x, y, w, h), n)
            x += w
        p.end()

    def listen(self):
        if self._listening:
            return
        self._listening = True
        self.off.setVisible(False)
        self.setText("")
        self.setPlaceholderText(tr("Press buttons on the controller…") if self.pads.any_connected or self.pads.dll is None
                                else tr("Connect a controller, then press…"))
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.pads.listen(True)

    def _stop(self):
        if not self._listening:
            return
        self._listening = False
        self.pads.listen(False)
        self._show()

    def _held(self, names: str):
        if self._listening:
            self.setPlaceholderText(names + " …")

    def _heard(self, names: str):
        if self._listening:
            self._take(names)

    def _take(self, value: str):
        self._stop()
        self.value = value
        self._show()
        self.buttonsChanged.emit(value)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.listen()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._stop()

    def keyPressEvent(self, e):
        k = e.key()
        if self._listening:
            e.accept()
            if k == Qt.Key.Key_Escape:
                self._stop()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.listen()
        elif k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.value:
            self._take("")
        else:
            super().keyPressEvent(e)


class DurationSpin(QSpinBox):
    """A length of time in seconds, shown and typed as minutes and seconds ("2:30") or hours ("1:05:00")."""

    def __init__(self, low: int = 10, high: int = 3 * 3600, step: int = 15, parent=None):
        super().__init__(parent)
        self.setRange(low, high)
        self.setSingleStep(step)
        self.setAccelerated(True)
        self.setKeyboardTracking(False)              # typed: taken on Enter or when it loses the focus
        self.setFixedWidth(112)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def textFromValue(self, v: int) -> str:
        v = int(v)
        return f"{v // 3600}:{v // 60 % 60:02d}:{v % 60:02d}" if v >= 3600 else f"{v // 60}:{v % 60:02d}"

    @staticmethod
    def parse(text: str) -> int | None:
        t = text.strip().lower().replace(" ", "")
        if not t:
            return None
        try:
            if ":" in t:
                parts = [int(p or 0) for p in t.split(":")]
                if len(parts) > 3 or any(p < 0 for p in parts):
                    return None
                v = 0
                for p in parts:
                    v = v * 60 + p
                return v
            if t.endswith("h"):
                return int(float(t[:-1]) * 3600)
            if t.endswith(("min", "m")):
                return int(float(t.rstrip("min")) * 60)
            if t.endswith("s"):
                return int(float(t[:-1]))
            return int(float(t) * 60)                 # a plain number: minutes
        except ValueError:
            return None

    def valueFromText(self, text: str) -> int:
        v = self.parse(text)
        return self.value() if v is None else max(self.minimum(), min(self.maximum(), v))

    def validate(self, text: str, pos: int):
        from PySide6.QtGui import QValidator
        if not text.strip():
            return QValidator.State.Intermediate, text, pos
        ok = all(c in "0123456789:.hmins " for c in text.lower())
        return (QValidator.State.Acceptable if ok and self.parse(text) is not None else
                QValidator.State.Intermediate if ok else QValidator.State.Invalid), text, pos


class Badge(QLabel):
    """A small pill of text: "REC 00:12", "Replay on"."""

    def __init__(self, text: str = "", role: str = "info", parent=None):
        super().__init__(text, parent)
        self.role = role
        self.setFont(theme.font("Caption"))
        self.setContentsMargins(8, 2, 8, 2)
        theme.notifier.changed.connect(self._style)
        self._style()

    def set_role(self, role: str):
        self.role = role
        self._style()

    def _style(self):
        k = theme.tokens()
        c = {"good": k.good, "warn": k.warn, "bad": k.bad, "info": k.info, "accent": k.accentText, "dim": k.text2}.get(self.role, k.info)
        bg = theme.alpha(c, .16)
        self.setStyleSheet(f"QLabel {{ color: {c.name()}; background: rgba({bg.red()},{bg.green()},{bg.blue()},{bg.alpha()});"
                           f" border-radius: 9px; }}")
