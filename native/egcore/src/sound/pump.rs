//! The sound pump: each sound track of a recording fed into FFmpeg's pipe by a native thread of its own.
//!
//! This is engine.Feed's loop, moved out of Python: it reads its capture, puts each block where its stamps say it was
//! heard (silence where nothing was, the excess dropped where it ran ahead), applies the volume, the side of the
//! microphone and its filters, plays it back if asked, keeps a copy for measuring programs' lag, and writes it into
//! the pipe. Python no longer wakes every 10 or 20 ms for each track; it sets what the loop should do (volume, side,
//! filters, lag, timing), a few times a second, and the microphone's push to talk the moment it changes.
//!
//! Captures, filters and the playback are reached through the library's own exported functions by their handles: a
//! handle Python has closed meanwhile is simply refused by them, so nothing here can use one that's gone.
//!
//! What it does is engine.Feed._run's, step for step (read the Python first: its comments say why each step is so).
//! Two details matter: Python's round() rounds halves to even (round_ties_even here), and int() cuts toward zero.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;

use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, HANDLE};
use windows_sys::Win32::Storage::FileSystem::WriteFile;
use windows_sys::Win32::System::Pipes::ConnectNamedPipe;

use super::api;
use crate::{guard, nap, now};

/// Seconds sound may be off before it's put right (engine.TOLERANCE).
const TOLERANCE: f64 = 0.02;
/// How much of the copy kept for measuring lag (AudioHub.tap keeps 3 s).
const TAP_SECONDS: f64 = 3.0;

/// What Python sets: how the loop should treat what it reads. Read whole at the top of every pass.
#[derive(Clone, Copy)]
struct Params {
    source: usize,   // the capture's handle (0: none)
    mix: bool,       // the handle is a mix's (egs_mix_*), not a capture's
    fits: bool,      // its format is the track's (otherwise nothing is read: silence keeps time)
    gappy: bool,     // a loopback: nothing comes while it's quiet
    tap: bool,       // keep a copy for measuring programs' lag (AudioHub.tap)
    lag: f64,        // how much earlier than its stamps its sound goes (AudioHub.lag: programs' own)
    shift: f64,      // Settings › Sound › Timing, seconds (+ later)
    gain: f64,       // its volume (0: muted or off)
    gate: u8,        // the microphone: 0 always heard, 1 not heard, 2 heard until gate_until
    gate_until: f64, // (seconds on the performance counter)
    chan: i32,       // 0 as it is, 1 the left side for both, 2 the right, 3 find a side that stays silent
    fx: usize,       // its filters' handle (0: none)
    fx_late: i64,    // how late the filters give their sound out, in frames
    mon: usize,      // where it's heard back (an output's handle; 0: not)
    slot: bool,      // a program's track: note when there was sound in it
    every: f64,      // seconds between reads while sound comes
}

impl Default for Params {
    fn default() -> Self {
        Params {
            source: 0, mix: false, fits: false, gappy: false, tap: false, lag: 0.0, shift: 0.0, gain: 1.0, gate: 0,
            gate_until: 0.0, chan: 0, fx: 0, fx_late: 0, mon: 0, slot: false, every: 0.02,
        }
    }
}

struct Feed {
    pipe: Mutex<Option<HANDLE>>, // taken by the thread; closed when it ends
    t0: f64,
    rate: i64,
    channels: i32,
    bits: i32,
    float: bool,
    align: usize,
    params: Mutex<Params>,
    stop: AtomicBool,
    ended: AtomicBool,
    // what it has done (engine.Feed's counters)
    pos: AtomicI64,
    padded: AtomicI64,
    dropped: AtomicI64,
    gaps: AtomicI64,
    cuts: AtomicI64,
    heard_at: AtomicU64, // f64 bits: when its sound was last loud (slot tracks)
    heard_n: AtomicI64,  // how many times heard_at moved
    chan_now: AtomicI64, // the side found (chan 3)
    taps: Mutex<VecDeque<(f64, usize, Vec<u8>)>>, // when heard, the source read, the bytes
}

// The pipe's handle is only a number Windows gives; it's used by one thread at a time (the feed's, once taken).
unsafe impl Send for Feed {}
unsafe impl Sync for Feed {}

fn feeds() -> &'static Mutex<HashMap<usize, Arc<Feed>>> {
    static F: OnceLock<Mutex<HashMap<usize, Arc<Feed>>>> = OnceLock::new();
    F.get_or_init(|| Mutex::new(HashMap::new()))
}

fn next_id() -> usize {
    static N: AtomicI64 = AtomicI64::new(0);
    N.fetch_add(1, Ordering::Relaxed) as usize + 1
}

fn get(id: usize) -> Option<Arc<Feed>> {
    feeds().lock().ok()?.get(&id).cloned()
}

fn write_all(pipe: HANDLE, mut data: &[u8]) -> bool {
    while !data.is_empty() {
        let mut done = 0u32;
        let n = data.len().min(1 << 30) as u32;
        if unsafe { WriteFile(pipe, data.as_ptr(), n, &mut done, std::ptr::null_mut()) } == 0 {
            return false;
        }
        data = &data[done as usize..];
    }
    true
}

/// Float sound louder than -70 dB somewhere (engine._loud: past 3e-4 either way).
fn loud(data: &[u8]) -> bool {
    data.chunks_exact(4).any(|b| {
        let v = f32::from_le_bytes([b[0], b[1], b[2], b[3]]);
        v > 3e-4 || v < -3e-4
    })
}

impl Feed {
    fn set_heard(&self, t: f64) {
        self.heard_at.store(t.to_bits(), Ordering::Relaxed);
        self.heard_n.fetch_add(1, Ordering::Relaxed);
    }

    /// Silence, `frames` of it, in steps of half a second (stopping between them if asked).
    fn zeros(&self, pipe: HANDLE, zero: &[u8], mut frames: i64) -> bool {
        let step = (self.rate / 2).max(1);
        while frames > 0 && !self.stop.load(Ordering::Relaxed) {
            let n = frames.min(step);
            if !write_all(pipe, &zero[..n as usize * self.align]) {
                return false;
            }
            self.pos.fetch_add(n, Ordering::Relaxed);
            self.padded.fetch_add(n, Ordering::Relaxed);
            frames -= n;
        }
        true
    }

    /// Everything waiting in its source, into buf: (bytes, the first frame's number).
    /// Everything waiting, read into buf: (bytes, the first frame's number). buf keeps its size from read to read
    /// (zeros put in only as it grows), so nothing is ever read through memory not yet written; this read's sound is
    /// buf[..the bytes returned].
    fn read(&self, p: &Params, buf: &mut Vec<u8>) -> (usize, i64) {
        let mut have = 0usize;
        let mut first = None;
        loop {
            if buf.len() - have < 1 << 16 {
                buf.resize(buf.len() + (1 << 18), 0);
            }
            let room = &mut buf[have..];
            let space = room.len();
            let (got, f) = if p.mix { super::mix::read(p.source, room) } else { api::read(p.source, room) };
            if got == 0 {
                break;
            }
            have += got;
            first.get_or_insert(f);
            if got < space {
                break;
            }
        }
        (have - have % self.align, first.unwrap_or(0))
    }

    fn clock(&self, p: &Params) -> (i64, f64, f64) {
        if p.mix {
            return super::mix::clock(p.source);
        }
        let k = api::clock(p.source);
        (k.frame, k.packet_time, k.start_time)
    }

    fn lost(&self, p: &Params) -> bool {
        if p.mix || p.source == 0 {
            return false;
        }
        api::lost(p.source)
    }

    /// The microphone's side ("auto": one that stays silent is left out), looked at once a second.
    fn side(&self, p: &Params, checked: &mut f64) -> i32 {
        if p.chan != 3 {
            return p.chan;
        }
        if self.channels < 2 || p.mix {
            return 0;
        }
        let t = now();
        if t - *checked > 1.0 {
            *checked = t;
            let mut m = [0f64; 40];
            api::meter(p.source, &mut m);
            let (l, r) = (m[18], m[19]);
            let c = &self.chan_now;
            if l > -75.0 && r < -110.0 {
                c.store(1, Ordering::Relaxed);
            } else if r > -75.0 && l < -110.0 {
                c.store(2, Ordering::Relaxed);
            } else if l > -110.0 && r > -110.0 {
                c.store(0, Ordering::Relaxed);
            }
        }
        self.chan_now.load(Ordering::Relaxed) as i32
    }

    fn gain(&self, p: &Params) -> f64 {
        match p.gate {
            1 => 0.0,
            2 if now() >= p.gate_until => 0.0,
            _ => p.gain,
        }
    }

    fn run(&self) {
        let pipe = match self.pipe.lock().ok().and_then(|mut g| g.take()) {
            Some(h) => h,
            None => return,
        };
        let connected = unsafe { ConnectNamedPipe(pipe, std::ptr::null_mut()) } != 0
            || unsafe { GetLastError() } == 535; // ERROR_PIPE_CONNECTED
        if connected && !self.stop.load(Ordering::Relaxed) {
            self.pump(pipe);
        }
        unsafe { CloseHandle(pipe) };
        self.ended.store(true, Ordering::Relaxed);
    }

    fn pump(&self, pipe: HANDLE) {
        let rate = self.rate as f64;
        let align = self.align;
        let zero = vec![0u8; (self.rate / 2).max(1) as usize * align];
        let mut buf: Vec<u8> = Vec::with_capacity(1 << 20);
        let mut first_block = true;
        let mut late = 0i64;
        let mut lag = 0.0f64;
        let mut quiet = false;
        let mut slowest = 0.05f64;
        let mut checked = 0.0f64;
        let tol_frames = (TOLERANCE * rate) as i64;
        while !self.stop.load(Ordering::Relaxed) {
            let p = match self.params.lock() {
                Ok(g) => *g,
                Err(_) => return,
            };
            let has = p.fits && p.source != 0;
            let (len, first) = if has { self.read(&p, &mut buf) } else { (0, 0) };
            let mut n = (len / align) as i64;
            let fx_late = if p.fx != 0 { p.fx_late } else { 0 };
            if fx_late != late {
                late = fx_late;
                first_block = true; // noise suppression put on or taken off: back in time at once
            }
            let want = if has { p.lag } else { 0.0 };
            if want != lag && (quiet || (want - lag).abs() > 0.001) {
                lag = want;
                first_block = first_block || !quiet;
            }
            if n > 0 && p.gappy && p.fx == 0 && buf[..len].iter().all(|&b| b == 0) {
                quiet = true; // silence from a loopback: written as time passes, not as it came
                n = 0;
            }
            if n > 0 {
                let after_quiet = quiet;
                quiet = false;
                let (mut pf, mut pt, started) = self.clock(&p);
                if pt <= 0.0 {
                    pf = 0;
                    pt = started;
                }
                let heard = pt + (first - pf) as f64 / rate - if p.fx != 0 { late as f64 / rate } else { 0.0 };
                if p.tap {
                    if let Ok(mut q) = self.taps.lock() {
                        q.push_back((heard, p.source, buf[..len].to_vec()));
                        while q.front().map_or(false, |b| b.0 < heard - TAP_SECONDS) {
                            q.pop_front();
                        }
                    }
                }
                let when = heard - lag + p.shift;
                slowest = (now() - when).max(slowest - 0.0001);
                let ideal = ((when - self.t0) * rate).round_ties_even() as i64;
                let diff = ideal - self.pos.load(Ordering::Relaxed);
                let tol = if first_block || after_quiet { 0 } else { tol_frames };
                first_block = false;
                let mut off = 0usize;
                if diff > tol {
                    self.gaps.fetch_add(1, Ordering::Relaxed);
                    if !self.zeros(pipe, &zero, diff) {
                        return;
                    }
                } else if diff < -tol {
                    self.cuts.fetch_add(1, Ordering::Relaxed);
                    let drop = n.min(-diff);
                    off = drop as usize * align;
                    n -= drop;
                    self.dropped.fetch_add(drop, Ordering::Relaxed);
                    first_block = drop < -diff; // more than this block: the rest from the next
                }
                if n > 0 {
                    let block = &mut buf[off..off + n as usize * align];
                    let (ch, bits, flt) = (self.channels, self.bits, self.float as i32);
                    let side = self.side(&p, &mut checked);
                    let gain = self.gain(&p);
                    if p.fx != 0 {
                        // the filters before the volume, as on a mixer
                        api::process(block, n as i32, ch, bits, flt, 1.0, side);
                        api::fx_run(p.fx, block, n as i32, ch, bits, flt);
                        api::process(block, n as i32, ch, bits, flt, gain, 0);
                    } else {
                        api::process(block, n as i32, ch, bits, flt, gain, side);
                    }
                    if p.mon != 0 {
                        api::out_write(p.mon, block, n as i32, ch, bits, flt);
                    }
                    if p.slot && when - f64::from_bits(self.heard_at.load(Ordering::Relaxed)) >= 0.5 && loud(block) {
                        self.set_heard(when);
                    }
                    if !write_all(pipe, block) {
                        return;
                    }
                    self.pos.fetch_add(n, Ordering::Relaxed);
                }
                nap(p.every);
            } else {
                // nothing came (no source, or not open), or silence: keep time with silence, close behind the clock and
                // in small steps, as far behind as this source's sound has lately come late
                let hold = if quiet { (slowest + 0.01).clamp(0.02, 0.09) } else { 0.03 };
                let behind = ((now() - self.t0 - hold) * rate).round_ties_even() as i64 - self.pos.load(Ordering::Relaxed);
                if behind as f64 > rate * 0.01 && (quiet || !p.fits || p.source == 0 || self.lost(&p)) {
                    if !self.zeros(pipe, &zero, behind) {
                        return;
                    }
                    first_block = first_block || !quiet;
                }
                let idle = quiet || !p.fits || p.source == 0;
                nap(if idle { (0.08 - hold).clamp(0.01, 0.04) } else { 0.01 });
            }
        }
    }
}

// ---------------------------------------------------------------- what Python calls

/// A feed for one track: writes into `pipe` (Hindsight's server end of a named pipe, handed over: the feed closes it
/// when it ends) once FFmpeg has opened it. t0: the recording's start (performance counter seconds); the track's
/// format. Starts at once (waiting for FFmpeg); returns its handle, 0 if it couldn't.
#[no_mangle]
pub extern "C" fn egs_feed_new(pipe: usize, t0: f64, rate: i32, channels: i32, bits: i32, float: i32, align: i32) -> usize {
    guard(0, || {
        if pipe == 0 || rate <= 0 || channels <= 0 || align <= 0 || (bits != 16 && bits != 24 && bits != 32) {
            return 0;
        }
        let f = Arc::new(Feed {
            pipe: Mutex::new(Some(pipe as HANDLE)),
            t0,
            rate: rate as i64,
            channels,
            bits,
            float: float != 0,
            align: align as usize,
            params: Mutex::new(Params::default()),
            stop: AtomicBool::new(false),
            ended: AtomicBool::new(false),
            pos: AtomicI64::new(0),
            padded: AtomicI64::new(0),
            dropped: AtomicI64::new(0),
            gaps: AtomicI64::new(0),
            cuts: AtomicI64::new(0),
            heard_at: AtomicU64::new(0f64.to_bits()),
            heard_n: AtomicI64::new(0),
            chan_now: AtomicI64::new(0),
            taps: Mutex::new(VecDeque::new()),
        });
        let id = next_id();
        let run = f.clone();
        let started = thread::Builder::new().name("sound-feed".into()).spawn(move || {
            let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run.run()));
            if r.is_err() {
                // the pipe's handle is closed by run() on every way out but a panic: close it here
                if let Ok(mut g) = run.pipe.lock() {
                    if let Some(h) = g.take() {
                        unsafe { CloseHandle(h) };
                    }
                }
                run.ended.store(true, Ordering::Relaxed);
            }
        });
        if started.is_err() {
            if let Ok(mut g) = f.pipe.lock() {
                g.take(); // not handed over: Python still has it
            }
            return 0;
        }
        if let Ok(mut m) = feeds().lock() {
            m.insert(id, f);
        }
        id
    })
}

/// What the feed does now (see Params). Numbers: source, mix (0/1), fits, gappy, tap, gate, chan, fx, fx_late, mon,
/// slot as ints in `ints` (11); lag, shift, gain, gate_until, every in `reals` (5).
#[no_mangle]
pub extern "C" fn egs_feed_set(id: usize, ints: *const i64, reals: *const f64) -> i32 {
    guard(0, || {
        if ints.is_null() || reals.is_null() {
            return 0;
        }
        let f = match get(id) {
            Some(f) => f,
            None => return 0,
        };
        let i = unsafe { std::slice::from_raw_parts(ints, 11) };
        let r = unsafe { std::slice::from_raw_parts(reals, 5) };
        let p = Params {
            source: i[0].max(0) as usize,
            mix: i[1] != 0,
            fits: i[2] != 0,
            gappy: i[3] != 0,
            tap: i[4] != 0,
            gate: i[5].clamp(0, 2) as u8,
            chan: i[6].clamp(0, 3) as i32,
            fx: i[7].max(0) as usize,
            fx_late: i[8].max(0),
            mon: i[9].max(0) as usize,
            slot: i[10] != 0,
            lag: if r[0].is_finite() { r[0] } else { 0.0 },
            shift: if r[1].is_finite() { r[1].clamp(-1.0, 1.0) } else { 0.0 },
            gain: if r[2].is_finite() { r[2].max(0.0) } else { 0.0 },
            gate_until: if r[3].is_nan() { 0.0 } else { r[3] },
            every: if r[4].is_finite() { r[4].clamp(0.001, 0.1) } else { 0.02 },
        };
        let done = match f.params.lock() {
            Ok(mut g) => {
                *g = p;
                1
            }
            Err(_) => 0,
        };
        done
    })
}

/// The microphone's gate alone, the moment it changes: 0 always heard, 1 not heard, 2 heard until `until`.
#[no_mangle]
pub extern "C" fn egs_feed_gate(id: usize, gate: i32, until: f64) -> i32 {
    guard(0, || {
        let f = match get(id) {
            Some(f) => f,
            None => return 0,
        };
        let mut g = match f.params.lock() {
            Ok(g) => g,
            Err(_) => return 0,
        };
        g.gate = gate.clamp(0, 2) as u8;
        g.gate_until = if until.is_nan() { 0.0 } else { until };
        1
    })
}

/// Its counters, into `out` (8): frames written, silence put in, dropped, gaps, cuts, ended (0/1), times heard_at
/// moved, the microphone side found; `heard` gets when its sound was last loud.
#[no_mangle]
pub extern "C" fn egs_feed_stats(id: usize, out: *mut i64, heard: *mut f64) -> i32 {
    guard(0, || {
        let f = match get(id) {
            Some(f) => f,
            None => return 0,
        };
        if !out.is_null() {
            let o = unsafe { std::slice::from_raw_parts_mut(out, 8) };
            o[0] = f.pos.load(Ordering::Relaxed);
            o[1] = f.padded.load(Ordering::Relaxed);
            o[2] = f.dropped.load(Ordering::Relaxed);
            o[3] = f.gaps.load(Ordering::Relaxed);
            o[4] = f.cuts.load(Ordering::Relaxed);
            o[5] = f.ended.load(Ordering::Relaxed) as i64;
            o[6] = f.heard_n.load(Ordering::Relaxed);
            o[7] = f.chan_now.load(Ordering::Relaxed);
        }
        if !heard.is_null() {
            unsafe { *heard = f64::from_bits(f.heard_at.load(Ordering::Relaxed)) };
        }
        1
    })
}

/// The oldest block kept for measuring lag, taken out: its bytes into buf (up to cap), when it was heard into `when`,
/// the handle of the source it was read from into `source`. Returns its size; 0 when none is waiting; -size when buf
/// is too small (it stays).
#[no_mangle]
pub extern "C" fn egs_feed_tap(id: usize, buf: *mut u8, cap: i32, when: *mut f64, source: *mut usize) -> i32 {
    guard(0, || {
        let f = match get(id) {
            Some(f) => f,
            None => return 0,
        };
        let mut q = match f.taps.lock() {
            Ok(q) => q,
            Err(_) => return 0,
        };
        let size = match q.front() {
            Some((_, _, b)) => b.len(),
            None => return 0,
        };
        if buf.is_null() || cap < 0 || size > cap as usize {
            return -(size.min(i32::MAX as usize) as i32);
        }
        let (t, src, b) = q.pop_front().unwrap();
        unsafe {
            std::ptr::copy_nonoverlapping(b.as_ptr(), buf, b.len());
            if !when.is_null() {
                *when = t;
            }
            if !source.is_null() {
                *source = src;
            }
        }
        b.len() as i32
    })
}

/// Stops it: it leaves its loop at its next step and closes its pipe. (If it waits for FFmpeg to open the pipe,
/// Python connects to the pipe itself to free it: Pipe.unblock.) Its counters can still be read.
#[no_mangle]
pub extern "C" fn egs_feed_stop(id: usize) -> i32 {
    guard(0, || match get(id) {
        Some(f) => {
            f.stop.store(true, Ordering::Relaxed);
            1
        }
        None => 0,
    })
}

/// Lets go of it (stopped first, if it wasn't): its handle is no good after.
#[no_mangle]
pub extern "C" fn egs_feed_free(id: usize) -> i32 {
    guard(0, || {
        match feeds().lock().ok().and_then(|mut m| m.remove(&id)) {
            Some(f) => {
                f.stop.store(true, Ordering::Relaxed);
                1
            }
            None => 0,
        }
    })
}
