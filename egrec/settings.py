"""Settings, kept as JSON in %APPDATA%\\Hindsight\\settings.json. One object for the whole app; changed() tells the rest."""
from __future__ import annotations

import json

from PySide6.QtCore import QObject, QTimer, Signal

from . import paths
from .hotkeys import ACTIONS, OLD_DEFAULTS

DEFAULTS = {
    # appearance
    "theme": "dark",
    "accent": "orange",
    # what is captured
    "source": "screen",             # screen | window | screens (every screen at once) | region (a part of a screen)
                                    # | card (a capture card)
    "region": [],                   # the part of a screen: x, y, width, height in Windows' pixels across the desktop
    "monitor": 0,                   # index of the display (ddagrab output index)
    "layout": "side",               # every screen at once: side | stack | pip | follow (the screen you're using)
    "pip_main": 0,                  # picture in picture: the big screen
    "pip_swap": True,               # picture in picture: the screen you're using becomes the big one
    "pip_corner": "tr",             # where the small one goes: tl | tr | bl | br (the camera is bottom right)
    "window_title": "",             # for window capture: the title it had, and the program
    "window_exe": "",
    "fps": 60,                      # 0: the screen's own refresh rate (up to 240)
    "vfr": False,                   # variable frame rate: a frame only when the picture changes
    "hdr": False,                   # keep HDR when Windows shows the screen in HDR (10-bit HEVC or AV1)
    # a capture card (a console's picture through HDMI), as the source "card"
    "card_device": "",              # its DirectShow name
    "card_mode": "",                # its picture: "1920x1080@60/nv12" (size, frames a second, pixel format or mjpeg);
                                    # "" as the card gives it
    "card_sound": True,             # its sound on a track of its own (and in the mix)
    "card_audio": "",               # the Windows recording device its sound comes in on
    "card_volume": 100,
    "card_muted": False,            # its track silent (the Capture page's mute button): nothing restarts
    "card_monitor": False,          # hear it on Windows' default output while capture runs
    # webcam in a corner
    "webcam": "",                   # DirectShow camera name; "" = none
    "webcam_corner": "br",          # tl | tr | bl | br
    "webcam_size": 25,              # its height, in % of the picture's
    "webcam_x": 1.0,                # put anywhere (webcam_corner "free"): across and down the room there is, 0..1
    "webcam_y": 1.0,
    "webcam_mirror": False,
    "webcam_zoom": 100,             # %: 100 | 125 | 150 | 200
    "webcam_shape": "as_is",        # as_is (the camera's own) | rounded | square | round
    "webcam_border": 0,             # a thin white border: 0 | 2 | 4 | 8 (pixels at 1080p)
    "webcam_key": "off",            # its background taken out: off | green (a green screen) | wall (a plain wall)
                                    # | person (anything behind you, by a person model: personkey)
    "webcam_wall_at": 0.0,          # when the wall's picture was taken (camera.wall_path)
    "resolution": "native",         # native | 2160 | 1440 | 1080 | 720 | custom
    "custom_size": "1600x900",      # Size › Custom: the picture fits inside it, keeping its shape (engine._fit)
    "cursor": True,
    "show_clicks": False,           # for tutorials: a ring where you click, in recordings of a screen
    "show_keys": False,             # and the keys you press, in a corner
    "keys_corner": "bl",            # tl | tr | bl | br
    "game_only": False,             # leave out overlays: while a game fills the screen, record only the game's window
    "hide_from_capture": True,      # Hindsight's windows don't show up in recordings (nor in other programs' captures)
    "cover_on": False,              # cover the programs below in recordings, instant replay and screenshots
    "cover_programs": [],           # their file names: ["Discord.exe", "1Password.exe"] (matched in any case)
    # the preview
    "preview": True,                # on the Capture page
    "preview_fps": 120,             # 120 is about 25 ms behind the screen, 60 about 50, 30 about 85
    "pip_geometry": [],             # picture in picture: x, y, width, height
    "pip_opacity": 100,
    # encoding
    "encoder": "auto",              # auto | nvenc | amf | qsv | x264
    "codec": "h264",                # h264 | hevc | av1
    "quality": "high",              # standard | high | very_high | near_lossless | lossless
    "container": "mp4",             # mp4 | mkv
    "rate_control": "quality",      # Advanced encoding: quality | vbr (around a bitrate) | cbr (a steady bitrate)
    "enc_mbps": 20,                 # the bitrate, for vbr and cbr
    "keyframe_s": 1.0,              # seconds between key pictures: 0.5 | 1 | 2
    "enc_speed": "auto",            # speed against quality: "auto" or 1 (fastest) .. 7 (best)
    "enc_bframes": "auto",          # "auto" or 0 .. 4
    "enc_lookahead": False,
    "settings_advanced_open": False,    # Settings › Video › Advanced encoding shown
    "audio_bitrate": 192,
    "audio_lossless": False,        # FLAC instead of AAC: the sound as captured, about five times larger
    # sound
    "system_audio": True,
    "system_muted": False,          # PC sound's mute button: silence on its track (and the game's and programs'), the
                                    # capture goes on as it is
    "system_device": "",            # "" = Windows' default output
    "system_volume": 100,
    "mic": True,
    "mic_device": "",               # "" = Windows' default input
    "mic_volume": 100,
    "mic_channel": "auto",          # auto | left | right | both
    "mic_noise": "off",             # background noise taken out while recording: off | light | strong
    "mic_gate": False,              # silence between words while recording
    "mic_gate_db": -45.0,           # the gate's level, set by the microphone test (between the room and the voice)
    "mic_gate_tested": False,       # mic_gate_db came from a test
    "mic_even": False,              # quiet words louder, loud ones not clipped
    "mic_tone": [],                 # rumble | clear | deess
    "duck": False,                  # PC sound lower while the microphone is heard (in the mix track only)
    "mic_monitor": False,           # hear the microphone on Windows' default output while capture runs
    "mic_monitor_volume": 100,
    "mic_hear_volume": 100,         # the Microphone page's Hear yourself (on only while the page is shown, never kept)
    "mic_hear_filters": False,      # ...with the microphone's filters on (else as the microphone sends it)
    "mic2": False,                  # a second microphone: on a track of its own, and in the mix
    "mic2_device": "",
    "mic2_volume": 100,
    "mic2_muted": False,
    "sync_system_ms": 0,            # moved in time in recordings (+ later, - earlier): PC sound (with the game's and
    "sync_mic_ms": 0,               # programs' tracks), the microphone, the second one, the camera's picture
    "sync_mic2_ms": 0,
    "sync_cam_ms": 0,
    "sync_card_ms": 0,              # the capture card's sound, moved the same way
    "mic_muted": False,             # the microphone key turned it off (silence, the track stays)
    "ptt": False,                   # push to talk: the microphone is heard only while the key is held
    "ptt_key": "",                  # a key ("V", "Ctrl+Space") or a mouse side button ("Mouse 4")
    "ptt_release": 250,             # ms it stays on after the key is let go, so the last word isn't cut
    "separate_tracks": True,        # mixed + PC sound + microphone as tracks 1, 2, 3
    "game_track": True,             # with separate tracks: the game's own sound on a track of its own
    "program_tracks": True,         # and each program with sound (up to six at once), named in clips after the program
    "program_slots": 6,             # how many programs at once: 6 | 8 | 12
    "app_tracks": [],               # (once: programs chosen for tracks of their own; they move to app_volumes as added)
    "app_volumes": [],              # programs turned up, down or off in recordings: [{"exe", "name", "volume" (%), "on",
                                    # "added", "path"}]
    "sound_filters": {},            # each sound's own filters, like OBS's (egrec/filters.py): {source: [filter]}
    # instant replay
    "replay_on_start": True,
    "replay_seconds": 120,
    "replay_memory": False,         # instant replay's pieces kept in memory, not on the disk
    "replay_memory_gb": 2,          # up to this much (1 to 4)
    "save_after_s": 0,              # a clip keeps this many seconds after its key too ("what happened next")
    "auto_clip": False,             # a clip saves itself when it gets loud (egrec/loud.py): a shout, an explosion
    "auto_clip_source": "either",   # what is listened to: mic | pc | either
    "auto_clip_sensitivity": "medium",  # low | medium | high: how much louder than usual counts
    "auto_clip_seconds": 30,        # how long those clips are: two thirds before the moment, a third after
    "play_mode": "off",             # off | replay (instant replay only while a game runs) | record (each game recorded)
    "games_skip": "",               # program files never counted as games, separated by commas
    "games_add": "",                # program files always counted as games while they run, even in a window
    "split": "off",                 # long recordings in parts: off | 30m | 60m | 4gb
    "game_profiles": [],            # settings for each game, used while it runs: [{"exe", "name", "path", "fps" (0 is
                                    # native), "quality", "resolution"}], "" (or missing) for as set
    "ask_replay_restart": True,     # ask before a change makes instant replay start over (and lose what it holds)
    "buffer_folder": "",            # where the replay keeps its pieces ("": %LOCALAPPDATA%\Hindsight\buffer)
    # where files go
    "folder": "",                   # "" = Videos\Hindsight
    "storage_gb": 0,                # clips and recordings together stay under this; the oldest go to the Recycle Bin
    "storage_days": 0,              # and none is kept longer than this (0: no limit); starred ones always stay
    "name_pattern": "{source} {date} {time}",
    "screenshot_copy": True,        # a screenshot is copied to the clipboard as well as saved
    # keys: hotkeys.ACTIONS (hotkey_save… work everywhere, key_… inside the window), added below
    # behaviour
    "close_to_tray": True,
    "app_sound_lag_ms": 10.0,       # how late Windows' stamps put a program's own sound (AudioHub.lag), as last measured
    "hide_clip": "capture",         # a clip open in the editor when the window is closed or minimized: stopped, and
                                    # back to capture (the Capture page) | clips (the list), or stay (left as it is)
    "start_with_windows": False,
    "start_minimized": True,        # started with Windows: in the tray, no window (what the installer promises)
    "notify_overlay": True,
    "fps_counter": False,           # the frame-rate counter in a corner (egrec/fps.py)
    "fps_corner": "top_left",       # top_left | top_right | bottom_left | bottom_right
    # the controller's command history (egrec/padlog.py, padview.py)
    "inputs_on": False,             # every change of the controller kept with clips and recordings
    "inputs_live": False,           # shown at the side of the screen while playing
    "inputs_live_side": "left",     # left | right
    "inputs_live_size": "m",        # s | m | l
    "inputs_live_lines": 12,
    "inputs_notation": "arrows",    # arrows | numbers (the 1–9 notation)
    "inputs_set": "xbox",           # the buttons' built-in look: xbox | playstation | names
    "inputs_looks": {},             # a button's own look: {"A": {"text": "LP"}} or {"LT": {"picture": "LT-ab12.png"}}
    "inputs_pictures_dir": "",      # where button pictures were last chosen from
    "language": "",                 # "" the language of Windows | en | es | pt-BR | fr | de (from the next start)
    "notify_sound": True,
    # microphone page
    "mictest_mode": 1,              # 0 shared, 1 raw (no Windows effects), 2 exclusive
    "mictest_device": "",
    "micrec_format": "wav",         # wav | flac
    # window
    "geometry": "",
    "first_run": True,
    "preview_large": False,         # the Capture page's preview, large across the page
    "update_check": False,          # ask once a day whether there's a newer Hindsight
    "update_seen": "",
    "update_auto": True,            # a newer version downloaded, checked and installed by itself (when Hindsight starts)
    "update_ready": {},             # one downloaded and checked: {"version", "file", "size", "sha256", "page", "tried"}
    # saving a part (the last choices)
    "export_preset": "copy",        # copy | high | share | gif
    "export_target": "discord",     # exporter.TARGETS
    "export_mb": 20,                # the size for "custom"
    "export_shape": "keep",         # keep | vertical | square | portrait (edits.SHAPES)
    "export_fill": "crop",          # framed to a shape: crop | blur | bars | split (edits.FILLS)
    "export_split": [],             # split: [top box, bottom box, the top's share of the height]; [] the first layout
    "export_speed": 1.0,
    "gif_width": 480,
    "gif_fps": 15,
    "export_audio_format": "mp3",   # Sound only: mp3 | m4a | wav | flac
    "editor_sound_open": True,      # the clip editor's sound tracks shown under the timeline
    "export_loud": False,           # saved as loud as videos online (-14 LUFS; Sound only -16)
    "export_fade": 0.0,             # seconds of fade at each end of a saved part
    "export_fade_picture": False,   # the picture fades from and to black too
    "export_codec": "h264",         # High quality and YouTube: h264 | hevc | av1
    "export_short": 0,              # the picture's short side at most (0: as it is)
    "export_fps": 0,                # frames a second at most (0: as it is)
    "editor_fold_zoom": False,      # the clip editor's folding sections, open or closed
    "editor_fold_colour": False,
    "editor_fold_text": False,
    "editor_fold_pics": False,
    "editor_fold_hide": False,
    "editor_fold_crop": False,
    "editor_fold_pauses": False,
    "editor_looks": [],             # looks of your own: [{"name", "values"}] (the shape, fill, captions, cuts, bar, words)
    "title_style": {},              # new words on the video look like this: {"look", "colour", "size", "move", "font", "bold"}
    "captions_look": "line",        # line | words: a line at a time, or word by word on the video (edits.CAPTION_LOOKS)
    "captions_colour": "#FFD400",   # word by word: the word being said
    "captions_y": 70,               # word by word: their middle, in % of the height
    "captions_size": 85,            # word by word: in thousandths of the video's shorter side
    "captions_font": "",            # a font's family; "": Hindsight's own (EG Tessel)
    "editor_fold_logo": False,
    "editor_fold_captions": False,
    "editor_fold_inputs": False,
    "inputs_side": "left",          # the command history in a save: left | right
    "inputs_size": "m",             # s | m | l
    "inputs_lines": 12,
    "inputs_counts": True,          # how many frames each line lasted
    "captions_burn": False,         # captions drawn on the picture, not a track viewers can turn off
    "editor_sfx_dir": "",                   # where the last sound effect came from
    "editor_pics_dir": "",                  # where the last picture on the video came from
    "editor_fonts_dir": "",                 # where the last font file added came from
    "editor_music_dir": "",         # where music under a clip was last chosen from
    "editor_lut_dir": "",           # where a colour look (.cube) was last chosen from
    "editor_save_dir": "",          # where the editor's Save as last saved to
    "editor_snap": True,            # the timeline's drags snap to cuts, the playhead, In, Out and markers
    "editor_split": [],             # the editor's picture and timeline: their heights, as last dragged
    "editor_keys": 1,               # 1: the editor has Premiere Pro's keys (older settings are brought up to them)
}
DEFAULTS.update({a.setting: a.default for a in ACTIONS})
DEFAULTS.update({"pad_" + a.setting: "" for a in ACTIONS if a.scope == "everywhere"})    # controller buttons


class Settings(QObject):
    changed = Signal(str)            # the key

    def __init__(self):
        super().__init__()
        self.path = paths.data_dir() / "settings.json"
        self.values = dict(DEFAULTS)
        stored = paths.load_json(self.path, {})       # the one before (.bak) if this one was damaged
        if isinstance(stored, dict):
            self.values.update({k: v for k, v in stored.items() if k in DEFAULTS})
        else:
            stored = {}
        if stored and "system_muted" not in stored and self.values.get("system_audio") is False:
            # the Capture page's PC sound switch is a mute button now: switched off there, it's muted (the same silence,
            # and turning it back on no longer starts capture again). The microphone's stays as it was: muted, it
            # would be open (Windows shows it's in use), which someone who switched it off didn't ask for.
            self.values["system_audio"] = True
            self.values["system_muted"] = True
        if stored and int(stored.get("editor_keys", 0) or 0) < 1:
            # the clip editor took Premiere Pro's keys: a key still at its old default gets the new one
            for key, old in OLD_DEFAULTS:
                if self.values.get(key) == old:
                    self.values[key] = DEFAULTS[key]
            self.values["editor_keys"] = 1
        if stored and "first_run" not in stored:
            self.values["first_run"] = False    # settings from an earlier version: Hindsight is known, no welcome
        if isinstance(self.values.get("mic_noise"), bool):          # once on or off; now off, light or strong
            self.values["mic_noise"] = "light" if self.values["mic_noise"] else "off"
        old = [a for a in self.values.get("app_tracks") or [] if isinstance(a, dict) and a.get("exe")]
        if old:
            # programs once chosen for tracks of their own: every program has one now; these stay in the Capture
            # page's list of programs, as added there
            vols = list(self.values.get("app_volumes") or [])
            have = {str(a.get("exe", "")).lower() for a in vols}
            vols += [{"exe": a["exe"], "name": a.get("name") or a["exe"], "volume": 100, "added": True}
                     for a in old if a["exe"].lower() not in have]
            self.values["app_volumes"] = vols
            self.values["app_tracks"] = []
        self._save_timer = QTimer(self, singleShot=True, interval=400, timeout=self.save)

    def __getitem__(self, key):
        return self.values.get(key, DEFAULTS.get(key))

    def get(self, key, default=None):
        return self.values.get(key, default if default is not None else DEFAULTS.get(key))

    def set(self, key, value):
        if self.values.get(key) == value:
            return
        self.values[key] = value
        self._save_timer.start()
        self.changed.emit(key)

    def save(self):
        try:
            paths.save_text(self.path, json.dumps(self.values, indent=1), keep=True)
        except OSError:
            pass

    def output_folder(self):
        p = self.values.get("folder") or ""
        out = paths.Path(p) if p else paths.videos_dir()
        out.mkdir(parents=True, exist_ok=True)
        return out
