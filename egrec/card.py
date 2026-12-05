"""Getting a capture card ready when it's chosen (on the Capture page or in Settings › Capture card): its best picture
and the recording device its sound comes in on are found in the background, then set with the card in one change."""
from __future__ import annotations

import threading

from PySide6.QtCore import QTimer

from . import audio, sources


def prepare(name: str, receiver, done):
    """Asks the card for its pictures and finds its sound (about a second, on a worker thread); then
    done({"card_device", "card_mode", ("card_audio")}) on receiver's thread: the changes to make."""
    s_modes: list = []

    def work():
        s_modes.extend(sources.card_modes(name))
        devs = audio.devices(False)
        sound = sources.card_sound_for(name, devs)
        changes = {"card_device": name, "card_mode": sources.mode_key(s_modes[0]) if s_modes else ""}
        if sound:
            changes["card_audio"] = sound
        QTimer.singleShot(0, receiver, lambda: done(changes, list(s_modes)))
    threading.Thread(target=work, daemon=True, name="card-modes").start()
