<p align="center">
  <img src="brand/icons/02-screen/icon.png" width="128" alt="Hindsight icon">
</p>

# Hindsight

A light recorder and clipper for Windows, in the EG family's look: instant replay you can save with one key, screen and
window recording, a clip editor, and a microphone test that measures your sound without changing a single sample.

**[Download Hindsight for Windows](https://github.com/Emmanuel-grams/hindsight/releases/latest)**: Windows 10 (version
2004 or later) or Windows 11, 64-bit. The installer puts it in for you alone and doesn't ask for administrator rights;
installing a new version over an old one keeps your clips and settings. It isn't signed with a certificate, so Windows
may say it doesn't recognise the publisher: choose *More info*, then *Run anyway*.

<p align="center">
  <img src="docs/screenshots/capture.png" width="880" alt="Hindsight's Capture page: instant replay is on and keeps the last 2 minutes; a large preview shows a racing game; the latest clips are listed beside it">
</p>

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/screenshots/editor.png" alt="The clip editor: a racing game clip with a part left out of the middle, and its sound tracks (PC sound, the game, Discord, the microphone) under the timeline"><br><b>The clip editor.</b> A part left out of the middle, and each sound on a track of its own.</td>
    <td width="50%" valign="top"><img src="docs/screenshots/clips.png" alt="The Clips page: eight clips, recordings and a screenshot of a racing game, with their lengths, ages and sizes"><br><b>Clips.</b> Everything saved, newest first: clips, recordings, screenshots and sound.</td>
  </tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/screenshots/sound.png" alt="The Capture page's sound settings: PC sound with Discord and Spotify each at its own volume, and the microphone"><br><b>Sound.</b> Each program on a track of its own, at its own volume in recordings.</td>
    <td width="50%" valign="top"><img src="docs/screenshots/microphone.png" alt="The microphone test's result: it works, with a 50 Hz hum to fix; talking level, background, range and the other measurements"><br><b>Microphone test.</b> What's right and what to change, in plain words.</td>
  </tr>
</table>

The game in these pictures, Starfall Circuit, was made up for them.

## What it does

- **Instant replay.** Keeps the last 15 seconds to 20 minutes on the disk while you play (or a length of your own, from
  10 seconds to 3 hours: type `2:30`, `5m` or `1:00:00`); `Alt+F10` saves it as a clip. Clips are joined from one-second
  pieces in one go, without being encoded again, and the file is written once (its index goes in room kept at the
  front), so saving takes a moment and loses nothing: a 45-second clip in 0.2 s (1.7 s before), on the Clips page
  0.8 s after the key. Saves one after another queue and are written one at a time, so the drive isn't asked for several
  files at once. Settings › Instant replay › Kept on chooses the drive the pieces are written to: a fast one with room to
  spare, or Kept in memory (up to 1 to 4 GB) for no writing to the disk until a clip is saved (a recording is still
  written as it's made, so a long one keeps its start). Save the last 30 seconds and Save the
  last 2 minutes are keys of their own, and a clip can keep a few seconds after its key ("what happened next").
- **Instant replay goes on through changes.** A setting changed on the Capture page or in Settings, a game starting or
  ending (Leave out overlays) or FFmpeg stopping starts capture again, and the replay keeps what it holds: a clip joins
  the pieces from before and after, with a cut where capture started again (measured: a 41-second clip across it, no
  frame lost, about 25 ms of sound left out at the cut). PC sound or the microphone turned off and on, or another device
  in the same format, is taken as capture runs. A change that makes another kind of picture or sound (size, frame rate,
  quality, encoder, sound tracks added, how every screen is put together) can't be joined to what's held, so the replay
  starts over: Hindsight asks first, with a button that saves it as a clip and then makes the change (Settings › Instant
  replay › Ask before it starts over).
- **Recording.** `Alt+F9` starts and stops, `Alt+Shift+F9` pauses and carries on (the paused part is left out, to the
  second). A screen, a single window (Windows Graphics Capture), a part of a screen (drawn once, with Enter to take it),
  every screen at once, or a capture card; at its own size or smaller. Smaller is made on the graphics card when the
  encoder is too (Windows Graphics Capture; measured 1080p to 720p at 60 fps: 0.39 s of processor time in 6 s, against
  2.33 s on the processor). Long recordings can be split into a new file every 30 or 60 minutes or 4 GB, so one fault
  can't take hours with it. A key records sound only (PC sound, programs and microphone, no picture). The Timer
  records for 15 minutes to 2 hours and then stops, or starts at a time you choose. If Hindsight closes during a
  recording (a crash, the PC turned off), the next start saves what was recorded from its pieces, pauses and parts
  as they were, and says so.
- **Only when you play.** Instant replay on only while a game runs, or each game recorded from start to end; programs
  can be left out of or added to what counts as a game. Settings for each game give a game its own frame rate, quality
  and size, used while it runs (Settings › Instant replay).
- **Frame rate.** 30 to 240 fps, or Native: the refresh rate of the screen that's recorded, up to 240 (Windows' screen
  capture gives no more). Variable frame rate keeps a frame only when the picture changes, so a still screen takes
  almost no room (a key frame every second, so it still cuts well). The screen is grabbed four times as often as it's
  recorded and the grab nearest each frame's moment is kept, so at 60 fps no picture is lost or shown twice (measured
  on one screen: 60 new pictures a second; grabbed at just 60, about one in ten was a repeat). FFmpeg gets Windows'
  1 ms timer (`bin\egtimer.dll`) and keeps it while it has no window: without it, a grab could wait for Windows' next
  15.6 ms tick, and a frame was shown twice two or three times every 10 seconds. With it, a 240 Hz screen asked for 240
  grabs a second gave 239 (about 160 before), so higher rates keep more of what a game draws. FFmpeg runs a step above
  normal priority, so a game that keeps every processor core busy can't hold a grab back: with every core busy, picture
  in picture showed 18 to 36 frames twice in 10 seconds instead of 81 to 199 (one screen: none either way), and the
  load lost nothing.
- **Every screen at once.** Side by side, one above the other, picture in picture, or the screen you're using. Picture
  in picture and "the screen you're using" follow you: when you click a window on the other screen, that screen becomes
  the big one, as it happens, in the recording too. Each screen is grabbed on its own, still or not, so the recording
  stays smooth, always at a constant frame rate (two 1080p screens at 60 fps, 10-second runs read back frame by frame:
  one screen, side by side and "the screen you're using" showed no frame twice in 18 runs; picture in picture once in
  five, and up to seven times in 10 s while the graphics card was busier). "The
  screen you're using" stays on the graphics card when the screens are the same size and the encoder is NVENC (about a
  quarter of one core); the others are put together by the processor (two 1080p60 screens: about two cores), and each
  picture is first copied off the graphics card, which waits when a game keeps the card busy.
  A screen on a second graphics card gives a picture only when it changes, so while it's still, the recording waits.
- **HDR.** When Windows shows a screen in HDR, it can be recorded in HDR: 10-bit HEVC or AV1 with HDR10 colour tags.
  Off, it's recorded in SDR, as most people see it. Exports for sharing turn HDR clips into SDR, so they look right
  everywhere.
- **Webcam.** Your camera in the recordings and clips: dragged anywhere (it snaps to the corners, edges and middle),
  its size, mirrored, zoomed in, as it is or rounded, square or round, with a thin border. Its background can be taken
  out: a green screen, a plain wall (from a picture of the wall taken in Settings › Camera, with you out of it), or
  anything behind you, found by a person model on the graphics card (Robust Video Matting through DirectML, in a helper
  process: 30 fps at 640 × 360 to 1280 × 720, about 320 MB of memory and half a core while capture runs with it). Its
  timing can be moved, as most cameras are a little late. If the camera stops or is taken by another program,
  recording carries on without it.
- **Capture card.** A console's picture through a capture card, as a source of its own: its picture modes (size, frame
  rate, format) and its sound on a track of its own, with a volume, its timing and a switch to hear it on this PC.
- **Clicks and keys.** For tutorials: a ring where you click (a colour for each button) and the keys you press in a
  corner, in recordings of a screen. Off at first.
- **The graphics card does the work.** NVIDIA NVENC, AMD AMF or Intel Quick Sync, found by trying each one; H.264, HEVC
  or AV1 (Settings › Video › Video format: on game footage AV1 gave the same picture in files about 40 % smaller than
  H.264, HEVC about 45 % smaller at nearly the same picture; saves for sharing stay H.264). The processor (x264) only
  when there's no other way: if the card's encoder doesn't start in one format, instant replay goes on in another of
  the card's, and says so. Settings › Video › Advanced encoding: constant quality,
  around a bitrate or a steady bitrate; key pictures every 0.5, 1 or 2 seconds; speed against quality, B-frames and
  look-ahead. When the encoder falls behind, the Capture page says frames are being lost and what to change. Sound as
  192 kbit/s AAC (up to 320) or FLAC, the sound as it was captured.
- **Quality and size.** Standard, High, Very high, Near lossless or Lossless. Lossless loses nothing to compression
  and keeps every pixel's own colour (4:4:4): H.264 or HEVC on an NVIDIA card (AV1 can't be lossless, so it's H.264
  then), or the processor (x264); AMD's and Intel's encoders give Near lossless instead. The files are huge (about 4 to
  5 GB a minute of a game at 1080p60, a few MB for a still desktop) and play in Hindsight and VLC, not everywhere;
  saves for sharing are made small as usual. Size: Native, 2160p to 720p, or a custom width × height that the picture
  fits inside keeping its shape (never stretched, never made larger than the screen).
- **Microphone off and push to talk.** `Alt+F7` turns the microphone off and on (its track stays, silent). Push to
  talk: the microphone is heard only while you hold a key or a mouse side button, and a quarter of a second after.
- **Mute buttons.** Each sound on the Capture page (PC sound, each program, each microphone, the capture card) has a
  mute button: its track stays in recordings and clips, silent, and instant replay carries on without starting over.
- **Filters on every sound.** The + and ⋯ beside each sound on the Capture page add filters, as in OBS: noise
  suppression, noise gate, expander, compressor, limiter, a 3-band equalizer, low cut, high cut, gain and polarity, as
  many as you like, in the order you choose, each with its settings and a switch. Changes are heard at once and
  instant replay carries on; filters can be copied from one sound and pasted on another.
- **A clean voice.** Background noise taken out lightly (steady hiss) or strongly (RNNoise: fans, keyboards and hum go,
  the voice stays); a noise gate whose level comes from the Microphone page's test; quiet words louder and loud ones
  not clipped; less rumble, a clearer voice, softer S sounds. Hear the microphone in your headphones as it's recorded.
  The game and music can go down while you talk (in the mix track only). A second microphone gets a track of its own,
  and PC sound, each microphone and the camera can each be moved in time (−1000 to +1000 ms), for a late Bluetooth
  headset.
- **Sound kept apart.** The mix, the PC's sound and the microphone as named tracks of their own, so the balance can be
  changed later. The game gets a track of its own too (the program in full screen, or in front and playing sound), and
  so does each program under PC sound on the Capture page, found there or added, such as Discord or Spotify, six, eight
  or twelve at a time: Windows hands over each program's own sound (process loopback, Windows 10 2004 or later). A clip
  keeps only the programs' tracks with a program heard in it, named after it ("Spotify", or "Spotify and Discord" when
  one followed the other). A program that starts playing gets its track as soon as Windows says it opened sound; one
  more than there are places for stays in PC sound. Settings › Sound › Each program on its own track turns this off.
  Sound and picture share one clock (measured: within a frame), and each program's track lines up with PC sound to the
  millisecond: Windows stamps a program's own sound 10 to 20 ms later than the PC's, so Hindsight finds the program
  in PC sound as it records and puts its track back where it was heard.
- **Each program's volume in recordings.** Under PC sound on the Capture page, the programs playing sound are listed on
  their own, each with a meter of how loud it is in the recordings, a volume (the slider goes from 0 to 200 %; any
  number can be typed beside it, 350 % or more) and a switch to leave it out; one that isn't listed can be added. What you hear doesn't change. While one is turned up, down or off, PC sound
  is made of the programs' own sound, mixed in `egcore.dll`, so Windows' own sounds (notifications) are left out
  (measured with Spotify: 200 % gave +6.0 dB, 100 % 0.0 dB, off silence).
- **Preview and picture in picture.** The Capture page shows what's being captured, live (about 25 ms behind the
  screen at 120 fps; 60 or 30 fps use less), small beside the page or big across it. Pop it out into a small window
  that stays on top of every app, never takes the focus from a game, keeps its shape when resized, and is never
  recorded. Hindsight's own windows are left out of recordings, clips and screenshots too. Record Hindsight's windows
  (on the Capture page and in Settings › Video, off at first) puts them in, and lets Hindsight be chosen as the window
  to capture.
- **Leave out overlays.** While a game fills the screen, only the game's own window is recorded, so overlay windows,
  notifications and other programs on top of it aren't. Overlays a game draws into its own picture (Steam's) can only be
  turned off in their own settings.
- **Markers and screenshots.** `Alt+F8` marks a moment, `Alt+F12` saves a picture.
- **Clips from loud moments.** Off at first (Settings › Instant replay): a shout into the microphone, or an explosion
  or a crowd in the game, saves a clip by itself, two thirds before the moment and a third after. Loud is measured
  against what has been usual for that sound in the last minute, so a quiet player and a loud game both work without
  setting a level.
- **The panel over the game.** `Alt+F11` opens a panel on the game's screen: save a clip, record, a screenshot, the
  microphone, instant replay, the last clip and the frame-rate counter, chosen with 1 to 7 or the arrows; `Esc` gives
  the game its keyboard back. It's never in a recording. A game in exclusive full screen may minimise when it opens
  (most games today use borderless full screen, which doesn't).
- **Frame-rate counter.** How many frames a second the game in front draws, in a corner of its screen, counted the way
  a capture sees them: up to the screen's refresh rate, and a dash over a game in exclusive full screen. About 6 % of
  one core while it shows.
- **Clips page.** Every clip, recording, screenshot, voice take and sound file, with search, filters and stars. Choose
  two or more and join them into one video (as they are when they match, in a moment; encoded again when they don't;
  with a short crossfade if you like), or save each with one choice (all for Discord, say). *Copy for Discord* makes a copy
  small enough for Discord, in H.264 so it plays on phones too, ready to paste in a chat, and *Make playable on iPhones and Macs* fixes an HEVC
  clip from before 1.4 in a moment, without encoding it again. Delete goes to the Recycle
  Bin, with Undo. The left column has each game's clips and collections of your own: drag clips onto one (a clip can
  be in several). The Capture page's Latest has the same right-click menu: open, show in the folder, rename, copy,
  delete.
- **The editor** plays frame-exact, shows a filmstrip and the sound's shape, and edits as Premiere Pro does: the
  recording is cut into pieces that can be moved, trimmed, rolled, slipped, duplicated, deleted (the rest moves up, no
  gaps) or left out, with the Selection, Rolling edit, Slip, Razor, Hand and Zoom tools, `J` `K` `L`, In and Out,
  markers, snapping and undo. The clip's sound is under the timeline, as on the Capture page: PC sound with each program
  in it (Discord apart from the game), and the microphone, each with a meter as the clip plays, a volume from 0 to
  200 %, a mute button, and headphones that pick it: *All tracks* plays every track that isn't muted, *Selected* only
  those picked (any of them together; Ctrl+click hears one alone), and a program picked with PC sound isn't heard
  twice. A file from another program starts as players play it, its first track picked. Turning a program up, down or
  off makes PC sound out of the programs' own tracks, as recording does. What you hear is what *What you hear* saves; a part can
  also keep every track, one of them, or no sound. Each track can be cleaned up (the voice filters above), moved in
  time, and turned up, down or silent in parts of the clip; music can go under it. Parts can be taken out of the
  middle, and saved as one. The picture can be zoomed in on one part (from a moment, moving there slowly or at once),
  coloured (brighter, contrast, colour, or a LUT file) and sharpened, parts hidden behind a black, blurred or pixelated
  box, and a picture on top (a logo); captions come from what's said (whisper.cpp on this PC, a 148 MB speech model
  downloaded the first time), as a track or drawn on the picture, a line at a time or word by word. Fades at the ends,
  as loud as videos online (−14 LUFS), smooth slow motion, a frame saved as a picture.
- **Short videos** (TikTok, Shorts, Reels): upright 9:16, square or 4:5, filled by cropping (a free crop with handles),
  blurred sides, bars, or the game with the camera above it. Words on the video in any font (Windows' own, or a font
  file Hindsight keeps a copy of), bold or not, with colour emoji, looks, moves and times; pictures, stickers and GIFs
  on top; each piece at its own speed, backwards, a frozen frame or an instant replay; sound effects on a lane of
  their own; cut looks (a flash, black, a punch in); pauses cut out where nobody talks; music that goes down when
  someone does; a bar that fills as it plays; a guide to the parts apps cover; looks of your own saved by name, with
  undo. One save can make other shapes as well (the upright one beside the wide one). It saves a part:
  - *Same quality*: no new encoding, instant (the cuts fall on key pictures).
  - *High quality*: cut to the exact frame, encoded again.
  - *For sharing*: Discord (under 20 MB), Discord with Nitro Basic (50 MB) or Nitro (500 MB), WhatsApp (720p, under
    100 MB), email (under 18 MB, for a 25 MB mail), X (1080p, under 512 MB; 2:20 without Premium), YouTube (the bitrate
    YouTube recommends), TikTok, Shorts and Reels (upright 1080 × 1920), or a size of your own. Lower sizes and frame
    rates are chosen only when the size limit asks for them, and the file is checked against the limit. High quality
    and YouTube can be HEVC or AV1 (smaller files); any of them at most 1440p, 1080p or 720p, and 30 or 60 fps.
  - *GIF*: 320, 480 or 640 px wide, 10 to 25 fps, with a palette made for the clip.
  - *Sound only*: what you hear, one track, or each track in a file of its own, as MP3, M4A, WAV or FLAC. One track as
    M4A at normal speed is copied as it was recorded, with no new encoding.
  - *Upright 9:16*, cropped (drag to choose the part, or let it follow the action; the player shows it as you drag)
    or with blurred sides; and 0.25×, 0.5× or 2× speed, the sound kept at its pitch.
- **Storage limit.** Settings › Files keeps clips and recordings under a size (25 GB to 1 TB) or for a time (a week to a
  year): past it, the oldest go to the Recycle Bin. Starred ones, the one that's open and anything just saved stay.
- **Controller buttons.** The keys that work everywhere can also be buttons held together on an Xbox controller (or one
  that works like one): `View + A`, say. Windows is asked about the controller only while a button is set.
- **Microphone page.** A live meter and spectrum, and an 11-second test: first the room, then your voice. It tells you in
  plain words what's right and what to change: how loud you are, the background, voice over background, clipping, the
  highest sound (a Bluetooth headset shows up here), mains hum, the real bit depth, left and right. Shared, Raw (without
  Windows' effects) or Exclusive (bit for bit). Voice recordings are saved as WAV or FLAC, in the microphone's own
  format; a FLAC is kept only after it decodes to exactly the same samples.
- **Quiet when it's idle.** With instant replay off and the window closed it uses no processor time at all. With instant
  replay on: about 7 % of one core for Hindsight and 4 % for the encoder (NVENC, 1080p).
- **When something is saved**, a small note in the corner of the screen (it's left out of the recordings) and a short
  chime. Both can be turned off.
- **The EG look.** EG Tessel, Dark, Graphite, Midnight, Light and high contrast, seven accent colours, Windows 11 motion.
- **Languages.** English, Español, Português (Brasil), Français and Deutsch (Settings › Appearance › Language). Windows'
  language is used when it's one of them; a change shows after Hindsight starts again. Key names (`Ctrl`, `Alt`…) and
  controller buttons stay as they're written on them.
- **Start with Windows.** Settings › Startup and messages: Hindsight starts in the tray when you sign in, and
  Windows' own switch for it (Task Manager › Startup apps) is turned on with it. Closing or minimizing the window with
  a clip open in the editor stops the clip and goes back to Capture, or to the clips, or leaves it playing (your
  choice there); its changes are kept.
- **Your settings in one file.** Settings › About › *Back up…* keeps every setting, key and sound filter, each
  game's settings, your collections and stars, to keep or take to another PC; *Restore* takes what fits that PC.

Nothing you record leaves your PC.

## Keys

| | |
|---|---|
| `Alt+F10` | Save a clip |
| `Alt+F9` | Start or stop recording |
| `Alt+Shift+F9` | Pause or resume recording |
| `Alt+F7` | Microphone off or on |
| `Alt+Shift+F10` | Turn instant replay on or off |
| `Alt+F8` | Mark a moment |
| `Alt+F12` | Take a screenshot |
| `Alt+F11` | Open the panel over the game |
| `Ctrl+1` `Ctrl+2` `Ctrl+3` | Capture, Clips, Microphone |
| `Ctrl+,` | Settings |

In the editor: `Space` plays, `J` `K` `L` play backward, stop and forward (again: faster), the arrows step a frame
(with `Shift` five frames, with `Ctrl` five seconds), `Up` and `Down` go to the cuts, `Home` and `End`, `I` and `O` set
the part, `[` and `]` go to its ends, `X` marks the piece at the playhead, `Ctrl+K` cuts there, `Shift+Del` deletes the
pieces selected, `Q` and `W` trim to the playhead, `M` adds a marker, `S` turns snapping on or off, `V` `N` `Y` `C` `H`
`Z` choose a tool, `Ctrl+Z` undoes, `Ctrl+S` saves over the clip (the old one goes to the Recycle Bin), `Ctrl+Shift+S`
saves as a new file where you choose, `F` (or a double click on the picture) shows it full screen, pixel for pixel, and
`Esc` goes back (then to the clips). On the Clips page: `Del`
deletes, `F2` renames, `Ctrl+C` copies the file, `Ctrl+F` searches.

From a Stream Deck button, a shortcut or a script, `Hindsight.exe` does what a key would, in the copy that's running:
`--save-clip`, `--save-30`, `--save-120`, `--record`, `--record-for 30` (minutes, then it stops), `--record-sound`,
`--replay`, `--marker`, `--screenshot`, `--pause`, `--mute`, `--panel`, `--fps` and `--pip`.

Every one of them can be changed in Settings › Keys: click a key, then press the new one. Any key works, alone or with
`Ctrl`, `Alt`, `Shift` or `Win`, including `Del`, `Ins`, `Home`, the number pad, `F13`–`F24`, `Print Screen` and the media
keys. An action can have two keys (`J` or `Ctrl+Left`), × turns a key off, ↻ puts the usual one back, and Hindsight
tells you when a key is already used by another program. A key another action has moves to the one you're setting, and
a note says so, with Undo. The search box at the top of Settings finds any setting by its words ("bitrate", "webcam",
"start over").

## Where files go

`Videos\Hindsight`, with `Clips`, `Recordings`, `Screenshots`, `Microphone` and `Exports` inside (Settings › Files
changes it). Settings are in `%APPDATA%\Hindsight`.

Hindsight was called EG Recorder until December 2026. The first time Hindsight starts, it closes a copy of EG Recorder
that is still open and moves its settings and its `Videos\EG Recorder` folder across, clips, stars and all.

## Running from source

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
.venv\Scripts\pythonw.exe run.pyw
```

It needs Python 3.10 or newer and Rust (from https://rustup.rs; the `stable-x86_64-pc-windows-gnu` toolchain needs no
Visual Studio).

`setup.ps1` makes the Python environment, builds `bin\egcore.dll` (Hindsight's native layer, in Rust, `native\egcore`:
the sound - devices, captures and their meters, each program's own sound and the mix of programs at their own volumes,
the filters, playback, and the feeds that write each track into FFmpeg - the controller's inputs, and the window covers)
with cargo, compiles `bin\egtimer.dll` (Windows' 1 ms timer inside the recording FFmpeg, loaded as a frei0r plugin,
`native\egtimer.c`) with Zig, and downloads FFmpeg and libmpv into `bin` (each checked against its published SHA-256), whisper.cpp into
`bin\whisper` (captions), and two models: the noise model for voices (`bin\bd.rnnn`, RNNoise, 300 KB) and the camera's
person model (`bin\rvm_mobilenetv3_fp16.onnx`, Robust Video Matting, 7.5 MB), each checked against the SHA-256 written
in `setup.ps1`. EG Tessel is copied from the EG font family folder beside this one; without it Hindsight uses Segoe UI.
The person model runs on ONNX Runtime with DirectML (`onnxruntime-directml` and `numpy`, in `requirements.txt`), in a
helper process: Hindsight started again with `--person-key`.

`build.ps1` makes `dist\Hindsight\Hindsight.exe`, which needs no Python, and `installer\make_installer.ps1` turns
that into `releases\Hindsight-Setup-<version>.exe` with Inno Setup 7 (`-Build` runs `build.ps1` first). The installer
needs no administrator rights (it installs for you alone unless you choose everyone), can start Hindsight when you
sign in, and leaves your clips, recordings and settings in place when it is uninstalled.

Looking for a newer version: Settings › About › Look for updates (off at first) asks GitHub once a day for the newest
release's number, and *Look now* asks at once; nothing else leaves the PC. A newer version is only offered when its
installer comes with `Hindsight-Setup-<version>.exe.sig`: its version, size and SHA-256, signed with Hindsight's release
key (Ed25519, `egrec\ed25519.py`; the public half is `PUBLIC_KEY` in `egrec\updates.py`). So whoever could publish a
release here still couldn't offer an installer of their own, or pass an old one off as new. *Install updates by
themselves* (on unless turned off) downloads a newer signed version in the background, checks its size and SHA-256,
and installs it the next time Hindsight starts (or at once, with *Restart now*), never while it records.

### Making a release

The version is `VERSION` in `egrec\updates.py`; the installer and About take it from there.

```powershell
installer\make_installer.ps1 -Build
.venv\Scripts\python.exe tools\release.py sign
.venv\Scripts\python.exe tools\release.py publish --notes-file notes.md
```

`sign` writes the `.sig` beside the installer in `releases\`; `publish` checks it as Hindsight will, then makes the
GitHub release `v<version>` with both files. The release key lives outside the project, in
`%LOCALAPPDATA%\Hindsight release\release-signing.key`, encrypted for the Windows account that made it (DPAPI).
`tools\release.py backup FILE` writes it out for safe keeping and `restore FILE` takes it back on another PC; without it
no update can be signed, and copies already out there would need one update by hand.

## When something goes wrong

Hindsight writes what went wrong in a log on your PC (`%LOCALAPPDATA%\Hindsight\logs\hindsight.log`; Settings ›
About › *Open the log folder*): its own faults, FFmpeg's last words when it stops, and the warnings it showed. Nothing
is sent anywhere. To report a problem, [open an issue](https://github.com/Emmanuel-grams/hindsight/issues) and attach
the log if you're happy to share it: it holds file paths, which can include your Windows user name.

## Checks

- `tests\test_audio.py`: the sound layer on this PC's real devices (capture modes, loopback, meter, analysis, WAV).
  It opens the default microphone in each mode.
- `tests\test_updates.py`: the update check's signatures (RFC 8032's examples, every kind of change to a signed
  installer refused, unsigned and swapped installers not offered), with no network.
- `tools\mic_check.py`: the microphone test against takes with known values (a good microphone, a quiet one in a noisy
  room, Bluetooth headsets at 8 and 16 kHz, mains hum).
- `tools\sync_test.py`: sound against picture in a clip the running Hindsight saves (a square flashes as a beep plays).
  Measured on one screen at 60 fps: every flash and beep paired, the sound about one frame after the picture (a median
  of 12 to 18 ms over four runs). Every screen side by side: the same (16 ms, two runs). Since FFmpeg grabs on time
  (the 1 ms timer): 20 to 29 ms, three runs.

## Licence

GNU GPL 3 (LICENSE). FFmpeg and libmpv are GPL builds; EG Tessel is under the SIL Open Font License 1.1; whisper.cpp
and ONNX Runtime are under the MIT licence; Rust's standard library and the crates in `egcore.dll` (windows, windows-sys,
libm, rustfft and the rest) are under the MIT licence (and Apache 2.0), nnnoiseless (RNNoise) under the BSD 3-clause
licence; the person model (Robust Video Matting) is under the GNU GPL 3; the noise
model's author says it isn't subject to copyright. `build.ps1` puts each licence in `licenses`.
