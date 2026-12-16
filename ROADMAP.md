# Hindsight: sound and picture, what's missing

Written 2026-12-05 as a plan, after the editor's Sound panel, a track for each program and Sound only saves; built the
same day, all of it but "Not planned" and the one item marked *not built*. How the built items turned out, where it
differs from the plan, is under "How it turned out"; the plan below is kept as it was written.

Each item says what it is, why it's worth having, how it would be made, and its size:

- **S**: one setting or one FFmpeg filter, with its words and a test.
- **M**: a new panel, flow or part of the engine.
- **L**: a new component, a model file, or work across capture, editor and export.

The bundled FFmpeg (n9.0.2) already has every filter named below except speech to text: `arnndn`, `agate`,
`acompressor`, `alimiter`, `deesser`, `equalizer`, `highpass`, `loudnorm`, `speechnorm`, `afade`, `acrossfade`,
`adelay`, `sidechaincompress`, `fade`, `xfade`, `drawtext`, `chromakey`, `backgroundkey`, `lut3d`, `unsharp`, `zscale`,
`libplacebo`, `scale_d3d11`, `scale_cuda`. Already in Hindsight, so not listed: light noise reduction on the microphone
(`afftdn`), push to talk, microphone off, a track for the game and for each program, program volumes, the quality
steps, VFR, HDR, the webcam in a corner, GIF and the sharing sizes, upright 9:16, 0.25× to 2× speed, joining clips.

## How it turned out

- **Strong noise removal**: `arnndn` with `bin\bd.rnnn` (GregorR/rnnoise-models, "beguiling-drafter", a model for a
  voice in a recording; its author says the models aren't subject to copyright).
- **A plain wall removed**: not `backgroundkey`, which takes the first frame it sees as the background, so it can't
  know when you're out of the picture. Instead Settings › Camera takes a picture of the wall after a 3-2-1 countdown
  (you step aside), and the camera is keyed against it (`blend=difference`, a level, a little blur, `alphamerge`).
- **Any background removed**: Robust Video Matting (MobileNetV3, half precision, 7.5 MB, GPL-3.0) on ONNX Runtime with
  DirectML, in a helper process of its own (Hindsight started with `--person-key`) that reads the camera, so the app
  never waits for it; its RGBA frames reach the recording's FFmpeg through a named pipe. Measured on an RTX card:
  6.7 ms a frame at 640 × 360, 8.2 at 1280 × 720 (the processor: 41 ms); 30 fps at both, about 320 MB of memory (most
  of it Direct3D 12 and DirectML) and 40 to 70 % of one core while capture runs with it. If it stops, the camera is
  shown as it is, with a notice.
- **Scaling on the graphics card**: smaller than the screen with the graphics card's encoder, Windows Graphics Capture
  makes the picture smaller on the card: 1080p to 720p at 60 fps with NVENC took 0.39 s of processor time in 6 s,
  against 2.33 s scaled on the processor. `scale_d3d11` can't take `ddagrab`'s frames (this FFmpeg stops with an
  error). The processor scales only when the frames are there anyway (the camera, an encoder on the processor).
- **Dropped frames**: watched on the encoder's side: when it falls more than 1.5 s behind the screen, the Capture page
  says frames are being lost and what to change. A capture that gives fewer frames than asked isn't counted, and the
  clip's details don't show frames asked for and written.
- **Clicks and keys**: drawn as see-through windows over the screen, which the capture records with it (not in FFmpeg);
  the mouse and keys are read by polling (`GetAsyncKeyState`, 0.07 ms a look), not a hook, so no game sees a hook.
- **A capture card**: its picture through DirectShow, its modes read from the card; its sound from the Windows recording
  device that belongs to it, on a track of its own. Tried only with a stand-in picture here: there's no capture card on
  this PC.
- **Webcam**: the shapes, border, zoom, mirror, place and keys were checked with a stand-in picture; there's no camera
  on this PC.
- **Zoom that moves over time**: under Zoom in, four ways: the whole time, slowly closer over the part, closer at a
  moment (in 0.4 s), or along points you set on the timeline (up to 60), moving between them a fraction of a pixel at a
  time (FFmpeg's `perspective`, worked out for each frame).
- **Better screenshots** (2026-12-16): the whole screen (`Alt+F12`) and an area drawn on the screen (`Alt+Shift+F12`),
  each copied to the clipboard as well as saved (a setting, on). Taken through Windows Graphics Capture as Windows
  composes the screen (Desktop Duplication if that can't); a screen in HDR is taken in 16 bits and tone-mapped, so
  ordinary white stays white and the highlights roll off instead of washing the picture out.
- **Hide chosen windows** (2026-12-16): covered with a plain colour (not blurred), following each window as it moves and
  only where it can be seen; FFmpeg draws the boxes and egcore moves them as the windows move. Covering needs the
  picture on the processor: at 1080p 60 fps, 3 % of a core on the graphics card, 36 % on the processor, the same with
  covers none of which shows, 56 % with two large ones showing (1.3 million pixels).
- **Send a clip to your phone** (2026-12-16): a QR code (written in Hindsight, nothing installed) for a page served on
  the local network only (bound to this PC's address there, only private addresses may ask). The link has a random part,
  and works while the code is shown, until the clip has been sent once, and for 15 minutes if nobody opens it.
- **A command history for the controller, and your own button pictures** (2026-12-16): as planned on 2026-12-06.
  Kept as data (`<video>.inputs` beside each clip, a few KB a minute; cuts, speed, joins and Save over carry it),
  read by egcore about a thousand times a second while it's on, and drawn by one drawing live over the game, in the
  editor's player and in saves. Button pictures: built-in sets (Xbox, PlayStation shapes, plain names), words or a
  picture of your own for any button, sets imported from and exported to a folder or a .zip. Tried with a stand-in
  controller; there's no real pad, stick or hitbox here.
- **The person cut-out, lighter** (2026-12-16): the model's first and last steps (the camera's bytes to the model's
  numbers and back) put into the model itself, so they run on the graphics card, and the helper writes straight into the
  recording's pipe. At 1280 × 720, 30 fps on an RTX card: 70 % of a core before, about a third of that now.
- **Sound in Rust** (2026-12-16): `egcore.dll` now holds all of Hindsight's sound: what `egcapture.c` did (devices,
  captures, meters, spectra, analysis, filters, playback, hearing yourself), ported function by function and compared
  with the C: the maths, meters, spectra and filters to the bit (millions of cases), captures byte for byte, live. The
  feeds that write each track into FFmpeg and the programs' mix moved out of Python into it too: a native thread for
  each track, the mix every 10 ms. Captures, filters and outputs are numbers looked up on every call, so one closed on
  one thread while another uses it is never freed under it (the 1.1.0 crash). Ten tracks fed, on a quiet PC: 3.6 to
  4.0 % of a core in Python before, 1.3 % now. Found and fixed on the way: the live meter started again from silence
  every few seconds (its idle test); a sample just under full volume, written back as 16 or 24 bits by the filters,
  wrapped round to the opposite extreme (a click); the programs' mix kept everything it gave out when nobody read it
  (about 380 KB a second); infinite samples wrote past the meter's histogram.
- **Screen capture of our own**: not built. It was to be done only if FFmpeg's stalls turned out to matter, and they've
  never been reported.

## Sound when recording

- **Strong noise removal (RNNoise)** `M`. Fans, keyboards and hum go, the voice stays; the light filter there now only
  takes steady hiss. `arnndn` with a voice model shipped in `bin` (a model whose licence lets it be shipped). Reduce
  background noise becomes Off, Light (now), Strong. Measure the CPU per microphone.
- **Noise gate** `S`. Silence between words, so the room isn't heard while you listen. `agate`; its threshold comes
  from the room level the Microphone page's test already measures ("Set from my test").
- **Even out my voice** `S`. Quiet words louder, shouting not clipped. `acompressor` then `alimiter` at −1 dB;
  one switch, no knobs, maybe Light and Strong.
- **Voice tone** `S`. Off, Less rumble (`highpass` 80 Hz: desk knocks, hum), Clearer (a little presence boost),
  De-ess (`deesser`). Presets only, no equaliser to learn.
- **Sync offset for each source** `S`. A Bluetooth headset or some USB microphones arrive late: −500 to +500 ms per
  sound source (and for the webcam's picture), applied as the timestamps are written, so it's free. The Microphone page
  could measure it with a clap.
- **Hear the microphone** `M`. Your voice in your headphones as it's recorded, with the filters above, so you hear what
  they do. A WASAPI render stream from the mic feed; latency to measure (Windows' own "Listen to this device" skips the
  filters).
- **Lower the game while you talk** `M`. In recordings only: the game and music go down while the microphone has a
  voice (`sidechaincompress` keyed by the mic). Off by default; how much (a little, a lot).
- **A second microphone** `M`. Two people, or a headset and a desk mic, each on its own track. The capture form gets
  one more track; the editor's Sound panel shows it.
- **Program tracks, better** `M`.
  - A new program's first moments (up to about 2 s) are now only in PC sound: Windows' session notifications
    (`IAudioSessionNotification`) instead of looking every 2 s would bring that under half a second.
  - More than six at once: the rest stay only in PC sound. A setting (6, 8, 12) once the cost of each silent track is
    measured.
- **Sound only recording** `M`. PC sound, programs and microphone with no picture, for a call or a podcast: the same
  engine with no video stream, saved as M4A, FLAC or MKV with all tracks.
- **Track format** `S`. 320 kbit/s AAC, and lossless (PCM or FLAC in MKV) for people who edit elsewhere.

## Sound in the editor and in saves

- **As loud as videos online** `S`. One switch in Save as: `loudnorm` in two passes to −14 LUFS (YouTube, Discord), with
  a true peak limit of −1 dB; −16 for Sound only. The measuring pass took 1.9 s for a 1-minute clip.
- **Fade in and out** `S`. The sound (`afade`) and, if wanted, the picture (`fade`) at the part's ends: none, short
  (0.3 s), long (1 s).
- **Silence a part of a track** `M`. Choose a stretch on the timeline and leave it out of one track (a name said aloud,
  a Discord message). mpv's `lavfi-complex` already mixes the tracks, so a `volume=0:enable='between(t,a,b)'` hears it
  at once; the save uses the same filter.
- **Clean the microphone after the fact** `M`. Noise removal, gate and evening out from above, on the microphone track
  of a clip already saved, heard while it plays (mpv runs the same filters) and kept on saving.
- **Move a track in time** `S`. A microphone a little late in one clip: nudge it ±ms in the Sound panel (`adelay` or a
  trim), heard at once.
- **A sound shape for each track** `M`. The timeline shows one shape today. Each row of the Sound panel could show its
  own, small, from the levels the meters already read.
- **Titles in Sound only files** `S`. The files carry no title tag yet; players would show "Discord" or "Microphone".
- **Turn a part up or down** `L`. Volume that changes over time (a loud explosion down, a quiet line up): points on a
  track's line. Needs the timeline to hold edits; best after "More than one cut".
- **Music under a clip** `L`. Add a sound file as one more track, its volume and start, faded at the end.

## Picture when recording

- **Advanced encoding** `M`, behind an "Advanced" fold in Settings › Video:
  - how it's measured: constant quality (now), a bitrate, or a steady bitrate;
  - keyframe interval (now one a second), which decides how exactly Same quality saves can cut;
  - speed against quality (NVENC `p1` to `p7`, now `p4`; AMF and Quick Sync have their own), B-frames, look-ahead;
  - the MB a minute each choice gives, shown beside it.
- **Dropped frames** `M`. When the encoder or the capture can't keep up, say so on the Capture page and in the clip's
  details (frames asked for, frames written), with what to change (a lower fps, a quicker setting). Today it goes
  unnoticed.
- **Scaling on the graphics card** `S`. When the size is smaller than the screen, check that it's scaled by
  `scale_d3d11` (or `scale_cuda`) and not on the processor; measure both.
- **Only when you play** `M`. Instant replay on only while a game runs, or recording starts and stops with a game
  (detection exists for the game track). A list of games to leave out, and to add.
- **Save lengths** `S`. More keys: save the last 30 seconds, the last 2 minutes, all of it; and a setting to keep
  recording a few seconds after the key ("what happened next").
- **Instant replay in memory** `L`. The pieces kept in memory instead of on the disk, for people who mind SSD wear: up
  to a size (1 to 4 GB), with the memory used shown beside it.
- **A part of the screen** `M`. Draw a rectangle once, and only that part is recorded (a window that moves, a
  1080p part of a 4K screen). `ddagrab` crops on the graphics card.
- **Split long recordings** `S`. A new file every 30 or 60 minutes or 4 GB, so one fault can't take hours with it and
  files stay easy to send.
- **Clicks and keys** `M`. For tutorials: a ring where you click, and the keys you press shown in a corner. Drawn on the
  graphics card with the pointer, left out by default.
- **Webcam**:
  - mirror, crop and zoom, a round or rounded frame, a thin border `S`;
  - drag it anywhere, not only the four corners `M`;
  - green screen (`chromakey`) `S`, a plain wall removed (`backgroundkey`) `M`;
  - any background removed with a person model (an ONNX segmentation model on the graphics card) `L`;
  - a capture card (a console) as a source of its own, with its sound on its own track `M`.
- **Settings for each game** `L`. A different fps, quality or size for one game, switched as it starts.

## Picture in the editor and in saves

- **More than one cut** `M`. Take parts out of the middle: several parts on the timeline, saved as one. Same quality
  joins the parts at keyframes (as joining clips does), the others cut exactly.
- **Zoom in** `M`. A fixed part of the picture, larger (a minimap, a chat). The upright crop already does this for 9:16;
  any shape and size is the next step. Zoom that moves over time `L`.
- **Captions** `L`. Words from the voice, as subtitles in the file or burned in: speech to text on this PC with
  whisper.cpp (this FFmpeg has no `whisper` filter), a model of 75 to 470 MB downloaded on first use. Works best on
  the microphone track alone, which Hindsight now has.
- **Text on the picture** `S`. A title at the start, or your name in a corner (`drawtext`), in EG Tessel.
- **Colour** `S`. Brighter, more contrast, more colour (`eq`), or a LUT file (`lut3d`); sharper when made smaller
  (`unsharp`).
- **More sharing choices** `S`. HEVC or AV1 for High quality and YouTube (smaller files), 30 or 60 fps by choice, and
  1440p.
- **Smooth joins** `S`. When joining clips, a short crossfade (`xfade`, `acrossfade`) instead of a hard cut.
- **A picture of this frame** `S`. Save the frame shown in the editor as a PNG, and choose it as the clip's cover.
- **Save several at once** `M`. Choose clips on the Clips page and save each with one choice (all for Discord, say).
- **Slow motion from more frames** `L`. A 120 or 240 fps clip played at 0.25× is smooth already; made-up frames for 60 fps
  clips (`minterpolate`) are very slow on the processor. Later, if at all.

## Planned, not built yet

Asked about, kept for later:

- **A program's own sounds apart** `M` to `L` (asked 2026-12-05; kept here, not built). Under a program on the Capture
  page (Discord, say), a row for each sound it plays (the voice chat, a stream someone shares), each with its own mute
  and volume in recordings. What Windows allows decides how far it can go:
  - Windows records sound by program (process loopback), not by stream inside a program. A sound played by a process
    of its own (a helper process) can get a row of its own as programs do now: `M`.
  - Sounds in one process but in separate audio sessions (the extra sliders in Windows' volume mixer) can only be
    turned up or down for everything, what you hear included; a recording can't keep them apart.
  - Discord most likely mixes the call and a Go Live stream into one sound in its voice engine (WebRTC) before Windows
    gets it, and browsers play every tab from one audio process. Then only taking voices apart from everything else
    after the fact can help: a speech-separation model on the program's track, in the editor (`L`). It can't tell a
    streamer's voice from a friend's.
  - First step: during a call with a stream open, list Discord's processes and audio sessions and which of them make
    sound (reading only), to know which case it is.
- **Screen capture of our own** `L`. FFmpeg's grabbers stall on a still picture for a screen on a second graphics card,
  and for a single window or a scaled screen on a hardware encoder. Capturing through Windows directly (Desktop
  Duplication and Windows.Graphics.Capture, in C++ as OBS does), handing frames to the encoder on the card, would end
  those stalls. Only if they turn out to matter: they've never been reported.

## Not planned

- **Plugins (VST)**: a third-party plugin runs inside the capture and can crash it; the filters above cover what people
  use them for.
- **Uploading to sites**: accounts, sign-in and each site's rules to keep up with; Copy and the sharing sizes cover it.
- **Stabilising**: there's no shake in a screen recording.
- **Realtime graphics priority**: Hindsight doesn't ask for it (it can make games stutter).
