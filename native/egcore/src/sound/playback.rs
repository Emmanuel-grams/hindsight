//! Playback and the rest of the sound that isn't capture: a take played on Windows' default output, the microphone
//! heard back as it comes (Settings › Sound), a watch for programs opening sound on an output, and the crash log
//! written when nothing else handled an exception.
//!
//! Ported from native/egcapture.c (egc_play…, egc_out_…, egc_watch_sessions, egc_sessions_seen, egc_crash_log): the
//! same exports, arguments, answers and timings. What changed is only what C couldn't promise:
//! - a monitor's handle is an id looked up in a registry, not a pointer, so a handle used during or after
//!   egc_out_close (or one never given out) is turned away instead of reaching freed memory;
//! - a thread that doesn't end within the 3 seconds it's given holds its own share of what it uses, so nothing is
//!   freed under it, and a late end can't touch what started after it;
//! - play, stop and position, and the session watch's on and off, can be called from any thread at once.
//!
//! Threads: the caller's (Python), one for the take being played, one per monitor and one for the session watch.
//! Each opens what it needs itself, in COM's multithreaded apartment, and catches its own panics.

use super::win::{finish, lock, mm_task, mm_untask, ComScope, Event};
use crate::guard;
use std::collections::BTreeMap;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicI64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, TryLockError};
use std::thread::JoinHandle;
use windows::core::GUID;
use windows::Win32::Media::Audio::{
    eConsole, eRender, IAudioClient, IAudioRenderClient, IAudioSessionControl, IAudioSessionManager2,
    IAudioSessionNotification, IAudioSessionNotification_Impl, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
    AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM, AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
    AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, DEVICE_STATE_ACTIVE, WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
    WAVEFORMATEXTENSIBLE_0,
};
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_ALL};
use windows_core::implement;
use windows_sys::Win32::Foundation::{EXCEPTION_ACCESS_VIOLATION, HANDLE, HMODULE, WAIT_OBJECT_0};
use windows_sys::Win32::Storage::FileSystem::{FlushFileBuffers, SetFilePointer, WriteFile, FILE_END};
use windows_sys::Win32::System::Diagnostics::Debug::{
    SetUnhandledExceptionFilter, EXCEPTION_POINTERS, EXCEPTION_RECORD,
};
use windows_sys::Win32::System::LibraryLoader::{
    GetModuleFileNameA, GetModuleHandleExA, GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
    GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
};
use windows_sys::Win32::System::SystemServices::DLL_PROCESS_DETACH;
use windows_sys::Win32::System::Threading::{
    WaitForMultipleObjects, WaitForSingleObject, INFINITE,
};

const WAIT_END_MS: u32 = 3000; // how long a stop waits for its thread, as the C did
const PLAY_BUFFER: i64 = 1_000_000; // the player's buffer: 100 ms (in 100 ns units)
const OUT_BUFFER: i64 = 200_000; // the monitor's: 20 ms, so it plays close behind the microphone
const FLOAT: GUID = GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71); // KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
const SILENT: u32 = 2; // AUDCLNT_BUFFERFLAGS_SILENT: Windows plays the buffer as silence, whatever is in it

/// 32-bit float at rate with ch channels (1 or 2): what both streams here hand Windows, which converts it to the
/// output's own mix.
fn float_format(rate: i32, ch: i32) -> WAVEFORMATEXTENSIBLE {
    let align = (4 * ch) as u16;
    WAVEFORMATEXTENSIBLE {
        Format: WAVEFORMATEX {
            wFormatTag: 0xFFFE, // WAVE_FORMAT_EXTENSIBLE
            nChannels: ch as u16,
            nSamplesPerSec: rate as u32,
            nAvgBytesPerSec: (rate as u32).wrapping_mul(align as u32),
            nBlockAlign: align,
            wBitsPerSample: 32,
            cbSize: 22,
        },
        Samples: WAVEFORMATEXTENSIBLE_0 { wValidBitsPerSample: 32 },
        dwChannelMask: match ch {
            1 => 4, // front centre
            2 => 3, // front left and right
            _ => 0,
        },
        SubFormat: FLOAT,
    }
}

/// Windows' default output, opened shared for floats at rate with ch channels (Windows converting the rate and the
/// channels to its mix), buffer long in 100 ns units. ev is set each time it wants more. Released in the order the C
/// released them: render client, client, device, enumerator.
struct Render {
    rc: IAudioRenderClient,
    ac: IAudioClient,
    _dev: IMMDevice,
    _en: IMMDeviceEnumerator,
    size: u32, // the buffer, in frames
}

fn open_render(rate: i32, ch: i32, buffer: i64, ev: &Event) -> Option<Render> {
    unsafe {
        let en: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).ok()?;
        let dev = en.GetDefaultAudioEndpoint(eRender, eConsole).ok()?;
        let ac: IAudioClient = dev.Activate(CLSCTX_ALL, None).ok()?;
        let w = float_format(rate, ch);
        let flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
            | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
        ac.Initialize(AUDCLNT_SHAREMODE_SHARED, flags, buffer, 0, &w as *const _ as *const WAVEFORMATEX, None).ok()?;
        let _ = ac.SetEventHandle(windows::Win32::Foundation::HANDLE(ev.0));
        let rc: IAudioRenderClient = ac.GetService().ok()?;
        let size = ac.GetBufferSize().unwrap_or(0);
        Some(Render { rc, ac, _dev: dev, _en: en, size })
    }
}

/// WASAPI's buffer (from GetBuffer) as n floats to write. Its memory is aligned (Windows hands out whole blocks); if
/// it ever weren't, None, and the caller writes nothing into it.
fn floats<'a>(buf: *mut u8, n: usize) -> Option<&'a mut [f32]> {
    if buf.is_null() || (buf as usize) % std::mem::align_of::<f32>() != 0 {
        return None;
    }
    Some(unsafe { std::slice::from_raw_parts_mut(buf as *mut f32, n) })
}

// ---------------------------------------------------------------- playback of a take

/// One take being played: its own copy of the samples, and where it is.
struct Playing {
    x: Vec<f32>,
    frames: i64,
    ch: usize,
    rate: i32,
    from: i64,           // the frame it started from
    played: AtomicI64,   // frames heard since (written, less what Windows still holds)
    active: AtomicBool,  // false once it has ended (or the output couldn't open)
    stop: Event,
}

struct Player {
    now: Arc<Playing>,
    thread: JoinHandle<()>,
}

static PLAYER: Mutex<Option<Player>> = Mutex::new(None); // play and stop, one at a time
static PLAYING: Mutex<Option<Arc<Playing>>> = Mutex::new(None); // what egc_play_pos reads (never held long)

fn play_thread(p: Arc<Playing>) {
    {
        let _com = ComScope::enter();
        guard((), || play_run(&p));
    }
    p.active.store(false, Ordering::SeqCst);
}

fn play_run(p: &Playing) {
    let Some(ev) = Event::new(false) else { return };
    let out_ch = p.ch.min(2); // more than two channels: the first two
    let Some(r) = open_render(p.rate, out_ch as i32, PLAY_BUFFER, &ev) else { return };
    let (mut pos, mut written) = (p.from, 0i64);
    let task = mm_task();
    let mut started = false;
    let waits = [p.stop.0, ev.0];
    loop {
        let Ok(pad) = (unsafe { r.ac.GetCurrentPadding() }) else { break }; // the device went
        p.played.store(written - pad as i64, Ordering::SeqCst);
        if pos >= p.frames && pad == 0 {
            break; // all of it heard
        }
        let room = r.size.wrapping_sub(pad);
        if room > 0 && pos < p.frames {
            let n = (room as i64).min(p.frames - pos) as u32;
            if let Ok(buf) = unsafe { r.rc.GetBuffer(n) } {
                let mut wrote = 0;
                if let Some(out) = floats(buf, n as usize * out_ch) {
                    let src = &p.x[pos as usize * p.ch..(pos as usize + n as usize) * p.ch];
                    for (o, f) in out.chunks_exact_mut(out_ch).zip(src.chunks_exact(p.ch)) {
                        o.copy_from_slice(&f[..out_ch]);
                    }
                    wrote = n;
                }
                let _ = unsafe { r.rc.ReleaseBuffer(wrote, 0) };
                pos += wrote as i64;
                written += wrote as i64;
            }
        }
        if !started {
            let _ = unsafe { r.ac.Start() };
            started = true;
        }
        if unsafe { WaitForMultipleObjects(2, waits.as_ptr(), 0, 200) } == WAIT_OBJECT_0 {
            break; // stopped
        }
    }
    let _ = unsafe { r.ac.Stop() };
    mm_untask(task);
}

/// Stops what plays (with PLAYER locked): its thread is told, and given up to 3 seconds to end.
fn stop_playing(p: &mut Option<Player>, join: bool) {
    if let Some(p) = p.take() {
        p.now.stop.set();
        finish(p.thread, WAIT_END_MS, join);
    }
    *lock(&PLAYING) = None;
}

/// Stops playing (nothing if nothing plays).
#[no_mangle]
pub extern "C" fn egc_play_stop() {
    guard((), || stop_playing(&mut lock(&PLAYER), true))
}

/// Plays frames of ch floats at rate on the default output, from the given second (0 when that's outside the take);
/// the data is copied. Stops what played before. 1 if it started.
///
/// # Safety
/// x must point to frames × ch floats.
#[no_mangle]
pub unsafe extern "C" fn egc_play(x: *const f32, frames: i64, ch: i32, rate: i32, from: f64) -> i32 {
    guard(0, || {
        let mut player = lock(&PLAYER);
        stop_playing(&mut player, true);
        if x.is_null() || frames <= 0 || ch <= 0 || rate <= 0 {
            return 0;
        }
        let Some(n) = (frames as u64).checked_mul(ch as u64).filter(|&n| n <= isize::MAX as u64 / 4) else { return 0 };
        let mut copy = Vec::new();
        if copy.try_reserve_exact(n as usize).is_err() {
            return 0; // too big to copy: as the C's malloc failing
        }
        copy.extend_from_slice(unsafe { std::slice::from_raw_parts(x, n as usize) });
        let mut start = (from * rate as f64) as i64;
        if start < 0 || start >= frames {
            start = 0;
        }
        let Some(stop) = Event::new(true) else { return 0 };
        let now = Arc::new(Playing { x: copy, frames, ch: ch as usize, rate, from: start, played: AtomicI64::new(0),
                                     active: AtomicBool::new(true), stop });
        *lock(&PLAYING) = Some(now.clone());
        let p = now.clone();
        match std::thread::Builder::new().name("egcore play".into()).spawn(move || play_thread(p)) {
            Ok(thread) => {
                *player = Some(Player { now, thread });
                1
            }
            Err(_) => {
                *lock(&PLAYING) = None;
                0
            }
        }
    })
}

/// Where playback is, in seconds of the take; -1 when it has ended (or nothing plays).
#[no_mangle]
pub extern "C" fn egc_play_pos() -> f64 {
    guard(-1.0, || match &*lock(&PLAYING) {
        Some(p) if p.active.load(Ordering::SeqCst) && p.rate != 0 => {
            (p.from + p.played.load(Ordering::SeqCst)) as f64 / p.rate as f64
        }
        _ => -1.0,
    })
}

/// When the DLL is unloaded while the process goes on (FreeLibrary), playback stops first, as egcapture.dll's did.
/// The thread is waited for (up to 3 seconds), never joined: under the loader lock that would hang.
#[no_mangle]
pub extern "system" fn DllMain(_module: *mut c_void, reason: u32, reserved: *mut c_void) -> i32 {
    if reason == DLL_PROCESS_DETACH && reserved.is_null() {
        guard((), || {
            let mut p = match PLAYER.try_lock() {
                Ok(p) => p,
                Err(TryLockError::Poisoned(e)) => e.into_inner(),
                Err(TryLockError::WouldBlock) => return, // a call still under way: nothing safe to do
            };
            stop_playing(&mut p, false);
        });
    }
    1
}

// ---------------------------------------------------------------- hearing yourself (Settings › Sound)
//
// A stream to Windows' default output, always stereo float: the caller writes blocks as they come (the microphone's,
// in its own format), a thread plays them a moment later. About 25 ms wait before playing starts again after a gap,
// and never more than about 70 ms, so the delay doesn't grow; when nothing comes it plays silence.

/// A second of stereo frames; w and r only grow (frames written and read since the start).
struct Ring {
    buf: Box<[f32]>,
    size: i64,
    w: i64,
    r: i64,
}

struct Out {
    rate: i32,
    ring: Mutex<Ring>,
    vol: AtomicI32,   // the volume, in thousandths
    state: AtomicI32, // 0 starting, 1 playing, -1 ended (device gone, or it couldn't open)
    stop: Event,
    wait_ms: AtomicI32, // how much is let come before playing starts (again): 25, or less for a steady writer
    played: AtomicI64,  // frames played from the ring
    gaps: AtomicI64,    // times it ran dry while playing (a writer too slow, or not writing)
}

struct Monitor {
    out: Arc<Out>,
    thread: JoinHandle<()>,
}

/// The monitors open, by the handle Python holds: an id, never a pointer, and never given twice.
static OUTS: Mutex<BTreeMap<usize, Monitor>> = Mutex::new(BTreeMap::new());
static NEXT_OUT: AtomicUsize = AtomicUsize::new(1);

fn out_get(h: *mut c_void) -> Option<Arc<Out>> {
    if h.is_null() {
        return None;
    }
    lock(&OUTS).get(&(h as usize)).map(|m| m.out.clone())
}

/// Floats, zeroed, or None when there isn't the memory (as calloc failing; a vec! would end the process).
fn zeroed(n: usize) -> Option<Box<[f32]>> {
    let layout = std::alloc::Layout::array::<f32>(n).ok()?;
    if layout.size() == 0 {
        return Some(Box::new([]));
    }
    let p = unsafe { std::alloc::alloc_zeroed(layout) } as *mut f32;
    if p.is_null() {
        return None;
    }
    Some(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, n)) })
}

/// n bytes from at; past the end of the block (a format that doesn't match its size), zeros.
#[inline]
fn bytes<const N: usize>(data: &[u8], at: usize) -> [u8; N] {
    let mut v = [0u8; N];
    match data.get(at..).and_then(|s| s.get(..N)) {
        Some(s) => v.copy_from_slice(s),
        None => {
            for (d, s) in v.iter_mut().zip(data.get(at..).unwrap_or(&[])) {
                *d = *s;
            }
        }
    }
    v
}

/// One sample at byte at, as a float: as egc_to_float has it (integers scaled exactly; float as it is).
#[inline]
fn sample(data: &[u8], at: usize, bits: i32, flt: bool) -> f32 {
    if flt {
        f32::from_le_bytes(bytes::<4>(data, at))
    } else if bits == 16 {
        (i16::from_le_bytes(bytes::<2>(data, at)) as f64 / 32768.0) as f32
    } else if bits == 24 {
        let s = bytes::<3>(data, at);
        let y = ((s[0] as u32) << 8 | (s[1] as u32) << 16 | (s[2] as u32) << 24) as i32;
        ((y >> 8) as f64 / 8388608.0) as f32
    } else {
        (i32::from_le_bytes(bytes::<4>(data, at)) as f64 / 2147483648.0) as f32
    }
}

/// A block in the capture's own format into the ring as stereo floats: the first two channels, or the one for both.
/// What doesn't fit, the oldest, goes. A block longer than the ring would only leave its last second, so only that
/// is converted (what's left is the same).
fn put(ring: &mut Ring, data: &[u8], frames: usize, ch: usize, bits: i32, flt: bool) {
    let size = ring.size as usize;
    let bps = (bits / 8).max(0) as usize;
    let right = if ch > 1 { 1 } else { 0 };
    let skip = frames.saturating_sub(size);
    let mut k = ((ring.w + skip as i64) % ring.size) as usize;
    for i in skip..frames {
        let at = i * ch;
        ring.buf[k * 2] = sample(data, at * bps, bits, flt);
        ring.buf[k * 2 + 1] = sample(data, (at + right) * bps, bits, flt);
        k += 1;
        if k == size {
            k = 0;
        }
    }
    ring.w += frames as i64;
    if ring.w - ring.r > ring.size {
        ring.r = ring.w - ring.size; // nobody played them in time: the oldest go
    }
}

/// What the output plays next, out of the ring: nothing until target frames have come (so one late block doesn't
/// leave a gap), never more than most behind (the oldest dropped, down to target), then all there is, at the volume
/// g. Writes n stereo frames into out (room frames long) and returns n; the rest is the caller's silence.
fn take(ring: &mut Ring, primed: &mut bool, target: i64, most: i64, room: usize, g: f32, out: &mut [f32]) -> usize {
    let mut have = ring.w - ring.r;
    if !*primed && have >= target {
        *primed = true;
    }
    if *primed && have > most {
        ring.r = ring.w - target;
        have = target;
    }
    let n = if *primed { (have.max(0) as usize).min(room) } else { 0 };
    let size = ring.size as usize;
    let mut k = (ring.r % ring.size) as usize;
    for o in out[..n * 2].chunks_exact_mut(2) {
        o[0] = ring.buf[k * 2] * g;
        o[1] = ring.buf[k * 2 + 1] * g;
        k += 1;
        if k == size {
            k = 0;
        }
    }
    ring.r += n as i64;
    if *primed && ring.w == ring.r {
        *primed = false; // ran dry: wait for a little again
    }
    n
}

fn out_thread(o: Arc<Out>) {
    {
        let _com = ComScope::enter();
        guard((), || out_run(&o));
    }
    o.state.store(-1, Ordering::SeqCst);
}

fn out_run(o: &Out) {
    let Some(ev) = Event::new(false) else { return };
    let Some(r) = open_render(o.rate, 2, OUT_BUFFER, &ev) else { return };
    let task = mm_task();
    let (mut primed, mut started, mut played) = (false, false, false);
    let waits = [o.stop.0, ev.0];
    o.state.store(1, Ordering::SeqCst);
    loop {
        let Ok(pad) = (unsafe { r.ac.GetCurrentPadding() }) else { break }; // the device went
        let room = r.size.wrapping_sub(pad);
        if room > 0 {
            let Ok(buf) = (unsafe { r.rc.GetBuffer(room) }) else { break };
            let mut flags = SILENT;
            if let Some(out) = floats(buf, room as usize * 2) {
                let g = o.vol.load(Ordering::Relaxed) as f32 / 1000.0;
                let wait = o.wait_ms.load(Ordering::Relaxed) as i64;
                let (target, most) = (o.rate as i64 * wait / 1000, o.rate as i64 * (wait + 45) / 1000);
                let n = take(&mut lock(&o.ring), &mut primed, target, most, room as usize, g, out);
                o.played.fetch_add(n as i64, Ordering::Relaxed);
                if played && n < room as usize {
                    o.gaps.fetch_add(1, Ordering::Relaxed); // silence in the sound once it had begun: a gap heard
                }
                played |= n > 0;
                out[n * 2..].fill(0.0);
                flags = 0;
            }
            let _ = unsafe { r.rc.ReleaseBuffer(room, flags) };
        }
        if !started {
            let _ = unsafe { r.ac.Start() };
            started = true;
        }
        if unsafe { WaitForMultipleObjects(2, waits.as_ptr(), 0, 200) } == WAIT_OBJECT_0 {
            break; // closed
        }
    }
    let _ = unsafe { r.ac.Stop() };
    mm_untask(task);
}

/// Opens a monitor playing at rate (the capture's) on Windows' default output; null if it can't start. The output
/// opens on its own thread: egc_out_state says when it plays, or that it couldn't.
#[no_mangle]
pub extern "C" fn egc_out_open(rate: i32) -> *mut c_void {
    guard(std::ptr::null_mut(), || {
        if rate <= 0 {
            return std::ptr::null_mut();
        }
        let Some(buf) = zeroed(rate as usize * 2) else { return std::ptr::null_mut() }; // a second
        let Some(stop) = Event::new(true) else { return std::ptr::null_mut() };
        let out = Arc::new(Out { rate, ring: Mutex::new(Ring { buf, size: rate as i64, w: 0, r: 0 }),
                                 vol: AtomicI32::new(1000), state: AtomicI32::new(0), stop,
                                 wait_ms: AtomicI32::new(25), played: AtomicI64::new(0), gaps: AtomicI64::new(0) });
        let o = out.clone();
        let Ok(thread) = std::thread::Builder::new().name("egcore monitor".into()).spawn(move || out_thread(o)) else {
            return std::ptr::null_mut();
        };
        let id = NEXT_OUT.fetch_add(1, Ordering::Relaxed);
        lock(&OUTS).insert(id, Monitor { out, thread });
        id as *mut c_void
    })
}

/// frames in the capture's own format (ch channels, bits, float or not): the first two channels, or the one for both.
/// Returns frames, or 0 when nothing was taken (no such monitor, nothing given, or its output has ended).
///
/// # Safety
/// src must point to frames × ch samples of bits / 8 bytes.
#[no_mangle]
pub unsafe extern "C" fn egc_out_write(h: *mut c_void, src: *const u8, frames: i32, ch: i32, bits: i32,
                                       flt: i32) -> i32 {
    guard(0, || {
        let Some(o) = out_get(h) else { return 0 };
        if src.is_null() || frames <= 0 || ch <= 0 || o.state.load(Ordering::SeqCst) < 0 {
            return 0;
        }
        let bps = (bits / 8).max(0) as usize;
        let Some(len) = (frames as usize).checked_mul(ch as usize).and_then(|n| n.checked_mul(bps)) else { return 0 };
        if len > isize::MAX as usize {
            return 0;
        }
        let data = unsafe { std::slice::from_raw_parts(src, len) };
        put(&mut lock(&o.ring), data, frames as usize, ch as usize, bits, flt != 0);
        frames
    })
}

/// A volume in thousandths: 0 to 4 (4000), as the C kept it.
fn thousandths(v: f64) -> i32 {
    if v < 0.0 {
        0
    } else if v > 4.0 {
        4000
    } else {
        (v * 1000.0) as i32 // NaN: 0, silence
    }
}

/// The monitor's volume (1 = as it comes, up to 4).
#[no_mangle]
pub extern "C" fn egc_out_volume(h: *mut c_void, v: f64) {
    guard((), || {
        if let Some(o) = out_get(h) {
            o.vol.store(thousandths(v), Ordering::Relaxed);
        }
    })
}

/// How much sound the monitor lets come before it plays (again), in ms (5 to 70; 25 when opened). A writer as steady as
/// the capture's own thread (egc_listen) can take less, and is heard sooner.
#[no_mangle]
pub extern "C" fn egc_out_wait(h: *mut c_void, ms: i32) {
    guard((), || {
        if let Some(o) = out_get(h) {
            o.wait_ms.store(ms.clamp(5, 70), Ordering::Relaxed);
        }
    })
}

/// The monitor's numbers into out[4]: frames written, frames played, times the output was given less than it had room
/// for once sound had begun (a gap heard), frames waiting.
///
/// # Safety
/// out: room for 4 int64s.
#[no_mangle]
pub unsafe extern "C" fn egc_out_stats(h: *mut c_void, out: *mut i64) {
    guard((), || {
        if out.is_null() {
            return;
        }
        let v = match out_get(h) {
            Some(o) => {
                let (w, r) = {
                    let ring = lock(&o.ring);
                    (ring.w, ring.r)
                };
                [w, o.played.load(Ordering::Relaxed), o.gaps.load(Ordering::Relaxed), w - r]
            }
            None => [0; 4],
        };
        for (i, x) in v.iter().enumerate() {
            unsafe { out.add(i).write_unaligned(*x) };
        }
    })
}

/// 0 starting, 1 playing, -1 ended (the output went, or never opened; also for a handle that isn't open).
#[no_mangle]
pub extern "C" fn egc_out_state(h: *mut c_void) -> i32 {
    guard(-1, || out_get(h).map_or(-1, |o| o.state.load(Ordering::SeqCst)))
}

/// Closes a monitor: its thread stops (waited for up to 3 seconds) and the handle is no longer known. A write or a
/// state still under way on another thread finishes on its own share of it.
#[no_mangle]
pub extern "C" fn egc_out_close(h: *mut c_void) {
    guard((), || {
        if h.is_null() {
            return;
        }
        let m = lock(&OUTS).remove(&(h as usize));
        if let Some(m) = m {
            m.out.stop.set();
            finish(m.thread, WAIT_END_MS, true);
        }
    })
}

// ---------------------------------------------------------------- programs starting their sound
//
// Windows says when a program opens sound on an output (IAudioSessionNotification), so its track can start at once
// instead of at the next look round. A count the caller compares; the outputs there when the watch started are
// watched.

static SEEN: AtomicI32 = AtomicI32::new(0);

struct Watch {
    stop: Arc<Event>,
    thread: JoinHandle<()>,
}

static WATCH: Mutex<Option<Watch>> = Mutex::new(None);

#[implement(IAudioSessionNotification)]
struct SessionNote;

impl IAudioSessionNotification_Impl for SessionNote_Impl {
    fn OnSessionCreated(&self, _new: Option<&IAudioSessionControl>) -> windows_core::Result<()> {
        SEEN.fetch_add(1, Ordering::SeqCst);
        Ok(())
    }
}

fn watch_thread(stop: Arc<Event>) {
    {
        let _com = ComScope::enter();
        guard((), || watch_run(&stop));
    }
}

fn watch_run(stop: &Event) {
    let note: IAudioSessionNotification = SessionNote.into();
    let mut mgrs: Vec<IAudioSessionManager2> = Vec::with_capacity(32);
    let en: Option<IMMDeviceEnumerator> = unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }.ok();
    let col = en.as_ref().and_then(|en| unsafe { en.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) }.ok());
    if let Some(col) = &col {
        let count = unsafe { col.GetCount() }.unwrap_or(0);
        for i in 0..count {
            if mgrs.len() >= 32 {
                break;
            }
            let Ok(d) = (unsafe { col.Item(i) }) else { continue };
            if let Ok(mgr) = unsafe { d.Activate::<IAudioSessionManager2>(CLSCTX_ALL, None) } {
                if unsafe { mgr.RegisterSessionNotification(&note) }.is_ok() {
                    // notifications start once the sessions have been listed
                    let _ = unsafe { mgr.GetSessionEnumerator() };
                    mgrs.push(mgr);
                }
            }
        }
    }
    unsafe { WaitForSingleObject(stop.0, INFINITE) };
    for m in mgrs {
        let _ = unsafe { m.UnregisterSessionNotification(&note) };
    }
}

/// on: start watching (again, to take in outputs added since); off: stop.
#[no_mangle]
pub extern "C" fn egc_watch_sessions(on: i32) {
    guard((), || {
        let mut w = lock(&WATCH);
        if let Some(old) = w.take() {
            old.stop.set();
            finish(old.thread, WAIT_END_MS, true);
        }
        if on != 0 {
            let Some(stop) = Event::new(true).map(Arc::new) else { return };
            let s = stop.clone();
            let spawned = std::thread::Builder::new().name("egcore sessions".into()).spawn(move || watch_thread(s));
            if let Ok(thread) = spawned {
                *w = Some(Watch { stop, thread });
            }
        }
    })
}

/// Programs that opened sound on a watched output since the DLL loaded.
#[no_mangle]
pub extern "C" fn egc_sessions_seen() -> i32 {
    guard(0, || SEEN.load(Ordering::SeqCst))
}

// ---------------------------------------------------------------- the crash log
//
// Written only for an exception nothing handled (Windows' last chance before the process ends): the code, the module
// and offset it happened in, then the Python stack of the thread it happened on and of the others. Python's own
// faulthandler is a first-chance handler on Windows: it wrote every access violation a driver or a shell extension
// (the folder picker's) raised and caught itself as "fatal", reading every thread's stack while they ran, and that
// read crashed Hindsight (in python312.dll's _Py_DumpTraceback, 2026-12-06).
//
// The handler runs in a process that has crashed: no allocation, no lock (one may be held by the thread that
// crashed), only atomics read and Windows' file calls, as the C did.

type PyDump = unsafe extern "C" fn(i32, *mut c_void);
type PyDumpAll = unsafe extern "C" fn(i32, *mut c_void, *mut c_void) -> *const u8;
type PyTstate = unsafe extern "C" fn() -> *mut c_void;
type Filter = unsafe extern "system" fn(*const EXCEPTION_POINTERS) -> i32;

static CRASH_FILE: AtomicUsize = AtomicUsize::new(0);
static CRASH_FD: AtomicI32 = AtomicI32::new(-1);
static PY_DUMP: AtomicUsize = AtomicUsize::new(0);
static PY_DUMP_ALL: AtomicUsize = AtomicUsize::new(0);
static PY_TSTATE: AtomicUsize = AtomicUsize::new(0);
static CRASH_PREV: AtomicUsize = AtomicUsize::new(0);
static CRASHED: AtomicBool = AtomicBool::new(false);

const LINE: usize = 260 + 160; // MAX_PATH + 160, as the C's

/// A line built on the stack, cut short rather than overflowing.
struct Line {
    buf: [u8; LINE],
    len: usize,
}

impl Line {
    fn push(&mut self, s: &[u8]) {
        for &b in s {
            if let Some(d) = self.buf.get_mut(self.len) {
                *d = b;
                self.len += 1;
            }
        }
    }
    /// "0x" and the value in capitals, no leading zeros.
    fn hex(&mut self, mut v: usize) {
        let mut tmp = [0u8; 16];
        let mut n = 0;
        loop {
            if let Some(t) = tmp.get_mut(n) {
                *t = b"0123456789ABCDEF"[v & 15];
            }
            n += 1;
            v >>= 4;
            if v == 0 || n >= 16 {
                break;
            }
        }
        self.push(b"0x");
        while n > 0 {
            n -= 1;
            if let Some(&t) = tmp.get(n) {
                self.push(&[t]);
            }
        }
    }
    fn text(&self) -> &[u8] {
        self.buf.get(..self.len).unwrap_or(&[])
    }
}

fn crash_put(file: HANDLE, s: &[u8]) {
    let mut n = 0u32;
    unsafe {
        SetFilePointer(file, 0, std::ptr::null_mut(), FILE_END);
        WriteFile(file, s.as_ptr(), s.len() as u32, &mut n, std::ptr::null_mut());
    }
}

/// "Windows fatal exception 0xC0000005 in python312.dll+0x1A2B3, reading 0x1" for an exception record.
fn crash_line(line: &mut Line, code: u32, addr: usize, params: Option<(usize, usize)>) {
    let mut path = [0u8; 260];
    let unknown = b"an unknown module";
    path[..unknown.len()].copy_from_slice(unknown);
    let mut m: HMODULE = std::ptr::null_mut();
    let found = unsafe {
        GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           addr as *const u8, &mut m)
    } != 0;
    if found && !m.is_null() {
        unsafe { GetModuleFileNameA(m, path.as_mut_ptr(), path.len() as u32) };
    }
    let path = &path[..path.iter().position(|&c| c == 0).unwrap_or(path.len())];
    let base = match path.iter().rposition(|&c| c == b'\\') {
        Some(i) => path.get(i + 1..).unwrap_or(&[]),
        None => path,
    };
    line.push(b"\nWindows fatal exception ");
    line.hex(code as usize);
    line.push(b" in ");
    line.push(base);
    line.push(b"+");
    line.hex(addr.wrapping_sub(m as usize));
    if let Some((how, at)) = params {
        line.push(match how {
            1 => b", writing ",
            8 => b", running ",
            _ => b", reading ",
        });
        line.hex(at);
    }
    line.push(b"\n");
}

/// Windows' last chance for an exception nothing handled: the report, once, then whatever handler was there before.
unsafe extern "system" fn crash_filter(e: *const EXCEPTION_POINTERS) -> i32 {
    let file = CRASH_FILE.load(Ordering::SeqCst) as HANDLE;
    if !CRASHED.swap(true, Ordering::SeqCst) && !file.is_null() {
        let r: *const EXCEPTION_RECORD = if e.is_null() { std::ptr::null() } else { (*e).ExceptionRecord };
        if let Some(r) = r.as_ref() {
            let code = r.ExceptionCode as u32;
            let params = (r.ExceptionCode == EXCEPTION_ACCESS_VIOLATION && r.NumberParameters >= 2)
                .then(|| (r.ExceptionInformation[0], r.ExceptionInformation[1]));
            let mut line = Line { buf: [0; LINE], len: 0 };
            crash_line(&mut line, code, r.ExceptionAddress as usize, params);
            crash_put(file, line.text());
        }
        let fd = CRASH_FD.load(Ordering::SeqCst);
        let dump = PY_DUMP.load(Ordering::SeqCst);
        let dump_all = PY_DUMP_ALL.load(Ordering::SeqCst);
        let tstate = PY_TSTATE.load(Ordering::SeqCst);
        let ts = if tstate != 0 { std::mem::transmute::<usize, PyTstate>(tstate)() } else { std::ptr::null_mut() };
        if !ts.is_null() && dump != 0 {
            std::mem::transmute::<usize, PyDump>(dump)(fd, ts); // "Stack (most recent call first):" and its lines
        } else {
            crash_put(file, b"(on a thread that isn't running Python)\n");
        }
        FlushFileBuffers(file);
        if dump_all != 0 {
            // the process ends anyway: the others, for what they were doing
            crash_put(file, b"All threads:\n");
            std::mem::transmute::<usize, PyDumpAll>(dump_all)(fd, std::ptr::null_mut(), ts);
            FlushFileBuffers(file);
        }
    }
    match CRASH_PREV.load(Ordering::SeqCst) {
        0 => 0, // EXCEPTION_CONTINUE_SEARCH
        prev => std::mem::transmute::<usize, Filter>(prev)(e),
    }
}

/// file: the log's handle (for the lines written here); fd: the same file as Python's C runtime knows it (for Python's
/// stack dumps); the three Python functions by address (ctypes.pythonapi): _Py_DumpTraceback,
/// _Py_DumpTracebackThreads and PyGILState_GetThisThreadState. Returns 1.
#[no_mangle]
pub extern "C" fn egc_crash_log(file: *mut c_void, fd: i32, dump: *mut c_void, dump_all: *mut c_void,
                                tstate: *mut c_void) -> i32 {
    guard(0, || {
        CRASH_FILE.store(file as usize, Ordering::SeqCst);
        CRASH_FD.store(fd, Ordering::SeqCst);
        PY_DUMP.store(dump as usize, Ordering::SeqCst);
        PY_DUMP_ALL.store(dump_all as usize, Ordering::SeqCst);
        PY_TSTATE.store(tstate as usize, Ordering::SeqCst);
        let prev = unsafe { SetUnhandledExceptionFilter(Some(crash_filter)) }.map_or(0, |f| f as usize);
        // set up twice, the handler would be its own "previous" and call itself until the stack ran out: keep the
        // one from before
        if prev != crash_filter as Filter as usize {
            CRASH_PREV.store(prev, Ordering::SeqCst);
        }
        1
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ring(size: i64) -> Ring {
        Ring { buf: zeroed(size as usize * 2).unwrap(), size, w: 0, r: 0 }
    }

    #[test]
    fn samples_in_every_format() {
        assert_eq!(sample(&0.25f32.to_le_bytes(), 0, 32, true), 0.25);
        assert_eq!(sample(&(-16384i16).to_le_bytes(), 0, 16, false), -0.5);
        assert_eq!(sample(&[0x00, 0x00, 0x40], 0, 24, false), 0.5);
        assert_eq!(sample(&[0xFF, 0xFF, 0xFF], 0, 24, false), (-1.0f64 / 8388608.0) as f32);
        assert_eq!(sample(&i32::MIN.to_le_bytes(), 0, 32, false), -1.0);
        // past the block's end: zeros, never a read beyond it
        assert_eq!(sample(&[0x00, 0x40], 0, 32, false), (0x4000 as f64 / 2147483648.0) as f32);
        assert_eq!(sample(&[], 0, 32, true), 0.0);
    }

    #[test]
    fn put_keeps_the_newest_second() {
        let mut r = ring(4);
        let block: Vec<u8> = (1..=6i16).flat_map(|v| (v * 1000).to_le_bytes()).collect(); // 6 mono frames
        put(&mut r, &block, 6, 1, 16, false);
        assert_eq!((r.w, r.r), (6, 2));
        let want: Vec<f32> = [5, 6, 3, 4].iter().map(|&v| (v as f64 * 1000.0 / 32768.0) as f32).collect();
        for (k, w) in want.iter().enumerate() {
            assert_eq!(r.buf[k * 2], *w);
            assert_eq!(r.buf[k * 2 + 1], *w); // mono: the one for both
        }
        // stereo out of 4 channels: the first two
        let mut r = ring(8);
        let f: Vec<u8> = [0.1f32, 0.2, 0.3, 0.4].iter().flat_map(|v| v.to_le_bytes()).collect();
        put(&mut r, &f, 1, 4, 32, true);
        assert_eq!((r.buf[0], r.buf[1]), (0.1, 0.2));
    }

    #[test]
    fn take_primes_trims_and_runs_dry() {
        let (target, most) = (25, 70);
        let mut r = ring(1000);
        let mut out = vec![9.0f32; 2 * 480];
        let mut primed = false;
        r.w = 24;
        assert_eq!(take(&mut r, &mut primed, target, most, 480, 1.0, &mut out), 0); // not yet 25
        assert!(!primed);
        r.w = 25;
        assert_eq!(take(&mut r, &mut primed, target, most, 10, 1.0, &mut out), 10);
        assert!(primed);
        assert_eq!(r.r, 10);
        r.w = 200; // 190 waiting: past 70, down to 25
        assert_eq!(take(&mut r, &mut primed, target, most, 480, 1.0, &mut out), 25);
        assert_eq!(r.r, 200);
        assert!(!primed); // ran dry
        // the volume
        r.buf[2 * (200 % 1000) as usize] = 0.5;
        r.w = 230;
        assert_eq!(take(&mut r, &mut primed, target, most, 1, 2.0, &mut out), 1);
        assert_eq!(out[0], 1.0);
    }

    #[test]
    fn volumes() {
        assert_eq!(thousandths(-1.0), 0);
        assert_eq!(thousandths(0.5), 500);
        assert_eq!(thousandths(1.2345), 1234);
        assert_eq!(thousandths(9.0), 4000);
        assert_eq!(thousandths(f64::NAN), 0);
    }

    #[test]
    fn crash_lines() {
        let mut l = Line { buf: [0; LINE], len: 0 };
        l.hex(0);
        l.push(b" ");
        l.hex(0xC0000005);
        l.push(b" ");
        l.hex(usize::MAX);
        assert_eq!(l.text(), b"0x0 0xC0000005 0xFFFFFFFFFFFFFFFF");
        let mut l = Line { buf: [0; LINE], len: 0 };
        crash_line(&mut l, 0xC0000005, 8, Some((8, 8)));
        assert_eq!(l.text(), b"\nWindows fatal exception 0xC0000005 in an unknown module+0x8, running 0x8\n");
        let mut l = Line { buf: [0; LINE], len: 0 };
        for _ in 0..100 {
            l.push(b"0123456789");
        }
        assert_eq!(l.len, LINE); // cut short, never past the end
    }

    /// The conversion against egcapture.dll's own egc_to_float: tests/make_vectors.py writes the file this reads
    /// (EGCORE_VECTORS names it; without it there's nothing to compare).
    #[test]
    fn samples_match_the_c() {
        let Ok(path) = std::env::var("EGCORE_VECTORS") else { return };
        let data = std::fs::read(path).unwrap();
        // records: bits i32, flt i32, count i32, bytes (count × bits/8), floats (count × 4)
        let (mut at, mut checked) = (0usize, 0usize);
        let i32_at = |d: &[u8], a: usize| i32::from_le_bytes(d[a..a + 4].try_into().unwrap());
        while at < data.len() {
            let (bits, flt, count) = (i32_at(&data, at), i32_at(&data, at + 4) != 0, i32_at(&data, at + 8) as usize);
            at += 12;
            let bps = (bits / 8) as usize;
            let raw = &data[at..at + count * bps];
            at += count * bps;
            for i in 0..count {
                let want = f32::from_le_bytes(data[at + i * 4..at + i * 4 + 4].try_into().unwrap());
                let got = sample(raw, i * bps, bits, flt);
                assert_eq!(got.to_bits(), want.to_bits(), "bits {bits} float {flt} sample {i}");
                checked += 1;
            }
            at += count * 4;
        }
        assert!(checked > 0);
        eprintln!("{checked} samples match egc_to_float");
    }
}
