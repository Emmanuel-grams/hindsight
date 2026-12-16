//! The PC's sound made of every program's own sound, mixed at each program's chosen volume (audio.AppMix's mixing,
//! moved out of Python). Python still finds the programs with sound once a second and opens a process-loopback
//! capture for each (AppMix._find); it tells the mix each capture's handle, volume and filters. A native thread every
//! 10 ms puts each program's new sound where its stamps say, mixed into a 2 s window, and gives out what's 0.1 s
//! behind the present, numbered on one clock, read like a capture's (a feed reads it the same way).
//!
//! What it does is AppMix._mix's, step for step (read the Python: its comments say why), but for the window: a ring
//! that turns, where the Python moved 2 s of sound up every 10 ms. The sources are held locked for a whole pass, so
//! once Python has taken one out (egs_mix_drop returns) the mix never touches its capture again; what was given out
//! and the levels have locks of their own, so a feed or a meter never waits for a pass.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;

use super::api;
use crate::{guard, nap, now};

/// Seconds behind the present that sound is given out: a program's later than that is cut.
const DELAY: f64 = 0.1;

struct Src {
    gain: f64,
    fx: usize,
    fx_late: i64,
    pos: Option<i64>, // the frame its next sound goes at
    quiet: bool,
}

/// The mixing window, the mix thread's alone: a ring of win_frames frames, frame `base` at slot `head` (what's
/// given out is zeroed and the ring turns, nothing moved).
struct Window {
    base: i64,
    head: usize,
    win: Vec<f32>,
}

/// What it has given out, read by the feeds and the meters (locked only for a moment).
#[derive(Default)]
struct Levels {
    peak: [f64; 2],
    sq: [f64; 2],
    sq_n: i64,
    ms: f64, // the mix's power over the last 0.4 s or so
    base: i64,
}

struct Mix {
    rate: i64,
    channels: usize,
    t0: f64,
    win_frames: i64,
    sources: Mutex<HashMap<usize, Src>>,
    window: Mutex<Window>,
    out: Mutex<VecDeque<(i64, Vec<f32>)>>,
    levels: Mutex<Levels>,
    stop: AtomicBool,
}

fn mixes() -> &'static Mutex<HashMap<usize, Arc<Mix>>> {
    static M: OnceLock<Mutex<HashMap<usize, Arc<Mix>>>> = OnceLock::new();
    M.get_or_init(|| Mutex::new(HashMap::new()))
}

fn get(id: usize) -> Option<Arc<Mix>> {
    mixes().lock().ok()?.get(&id).cloned()
}

impl Mix {
    /// One pass. buf is floats so that every sample read into it is where a float may be read (a byte buffer could
    /// put them anywhere).
    fn pass(&self, buf: &mut Vec<f32>) {
        let rate = self.rate as f64;
        let ch = self.channels;
        let align = 4 * ch;
        let tol = (0.04 * rate) as i64;
        let wf = self.win_frames;
        let mut w = match self.window.lock() {
            Ok(w) => w,
            Err(_) => return,
        };
        {
            // held for the whole pass: once Python has taken a source out, its capture is never touched again
            let mut srcs = match self.sources.lock() {
                Ok(s) => s,
                Err(_) => return,
            };
            for (&cap, src) in srcs.iter_mut() {
                // everything waiting (whole frames: a capture gives no less), into buf's bytes. buf keeps its size
                // from pass to pass (zeros put in only as it grows), so nothing is read through memory not yet written
                let mut have = 0usize; // bytes
                let mut first = None;
                loop {
                    if buf.len() * 4 - have < 1 << 16 {
                        buf.resize(buf.len() + (1 << 14), 0.0);
                    }
                    let bytes = api::bytes_of(buf);
                    let room = (bytes.len() - have) / align * align;
                    let (got, f) = api::read(cap, &mut bytes[have..have + room]);
                    if got == 0 {
                        break;
                    }
                    have += got;
                    first.get_or_insert(f);
                    if got < room {
                        break;
                    }
                }
                let len = have - have % align;
                let n = (len / align) as i64;
                if n == 0 {
                    continue;
                }
                let data = &mut buf[..len / 4];
                let first = first.unwrap_or(0);
                let k = api::clock(cap);
                let (mut pf, mut pt) = (k.frame, k.packet_time);
                if pt <= 0.0 {
                    pf = 0;
                    pt = k.start_time;
                }
                let late = if src.fx != 0 { src.fx_late } else { 0 };
                let ideal = ((pt + (first - pf) as f64 / rate - self.t0) * rate).round_ties_even() as i64 - late;
                let silent = data.iter().all(|v| v.to_bits() == 0);
                if src.pos.map_or(true, |p| (ideal - p).abs() > tol) || (src.quiet && !silent) {
                    src.pos = Some(ideal);
                }
                src.quiet = silent;
                let start = src.pos.unwrap_or(ideal);
                src.pos = Some(start + n);
                if silent && src.fx == 0 {
                    continue; // nothing to add (filters go on: their tail may still sound)
                }
                let a = start.max(w.base);
                let b = (start + n).min(w.base + wf);
                if src.fx != 0 {
                    api::fx_run(src.fx, api::bytes_of(data), n as i32, ch as i32, 32, 1); // before its volume
                }
                if b <= a || src.gain <= 0.0 {
                    continue;
                }
                // into the ring: up to its end, the rest from its start
                let mut from = (a - start) as usize * ch;
                let mut slot = (w.head + (a - w.base) as usize) % wf as usize;
                let mut left = (b - a) as usize;
                while left > 0 {
                    let run = left.min(wf as usize - slot);
                    api::mix_add(&mut w.win[slot * ch..(slot + run) * ch], &data[from..from + run * ch], src.gain);
                    from += run * ch;
                    left -= run;
                    slot = 0;
                }
            }
        }
        let target = ((now() - self.t0 - DELAY) * rate).round_ties_even() as i64;
        if target <= w.base {
            return;
        }
        let n = (target - w.base).min(wf) as usize;
        let mut block = Vec::with_capacity(n * ch);
        let mut slot = w.head;
        let mut left = n;
        while left > 0 {
            let run = left.min(wf as usize - slot);
            let r = slot * ch..(slot + run) * ch;
            block.extend_from_slice(&w.win[r.clone()]);
            w.win[r].fill(0.0);
            left -= run;
            slot = (slot + run) % wf as usize;
        }
        w.head = slot;
        let lv = api::levels(&block, ch);
        let base = w.base;
        w.base += n as i64;
        if target > w.base {
            w.base = target; // it fell more than the window behind: a gap (silence)
        }
        if let Ok(mut l) = self.levels.lock() {
            for c in 0..2 {
                l.peak[c] = l.peak[c].max(lv[c]);
                l.sq[c] += lv[2 + c] * n as f64;
            }
            l.sq_n += n as i64;
            let k = (n as f64 / (0.4 * rate)).min(1.0);
            l.ms += ((lv[2] + lv[3]) / 2.0 - l.ms) * k;
            l.base = w.base;
        }
        if let Ok(mut o) = self.out.lock() {
            o.push_back((base, block));
            // nobody reading (no recording): what's older than the window isn't kept
            while o.len() > 1 && o.front().map_or(false, |f| f.0 < base - wf) {
                o.pop_front();
            }
        }
    }

    fn run(&self) {
        let mut buf: Vec<f32> = Vec::with_capacity(1 << 16);
        while !self.stop.load(Ordering::Relaxed) {
            nap(0.01);
            if self.stop.load(Ordering::Relaxed) {
                break;
            }
            self.pass(&mut buf);
        }
    }
}

// ---------------------------------------------------------------- for the feeds

/// What's been given out since the last read, as one run in a row, as many whole frames as fit in buf (a block that
/// doesn't fit is split): (bytes written, the number of its first frame).
pub(crate) fn read(id: usize, buf: &mut [u8]) -> (usize, i64) {
    let m = match get(id) {
        Some(m) => m,
        None => return (0, 0),
    };
    let ch = m.channels;
    let mut out = match m.out.lock() {
        Ok(o) => o,
        Err(_) => return (0, 0),
    };
    let room = buf.len() / (4 * ch) * ch; // floats, whole frames
    let mut done = 0usize; // floats
    let mut first = 0i64;
    let mut end = None;
    while let Some((f, b)) = out.front_mut() {
        if end.map_or(false, |e| e != *f) {
            break; // not in a row with what's taken: the next read
        }
        if end.is_none() {
            first = *f;
        }
        let take = b.len().min(room - done);
        if take == 0 {
            break;
        }
        for (d, v) in buf[done * 4..(done + take) * 4].chunks_exact_mut(4).zip(&b[..take]) {
            d.copy_from_slice(&v.to_ne_bytes());
        }
        done += take;
        let frames = (take / ch) as i64;
        if take == b.len() {
            end = Some(*f + frames);
            out.pop_front();
        } else {
            b.drain(..take);
            *f += frames;
            break;
        }
    }
    (done * 4, first)
}


/// (0, t0, t0): its frames are numbered from t0, the moment it started.
pub(crate) fn clock(id: usize) -> (i64, f64, f64) {
    match get(id) {
        Some(m) => (0, m.t0, m.t0),
        None => (0, 0.0, 0.0),
    }
}

// ---------------------------------------------------------------- what Python calls

/// A mix at this rate and channel count (32-bit float), its frames numbered from t0 (performance counter seconds:
/// Python's AppMix.t0, the same moment). Returns its handle, 0 if it couldn't.
#[no_mangle]
pub extern "C" fn egs_mix_new(rate: i32, channels: i32, t0: f64) -> usize {
    guard(0, || {
        if !(8000..=384000).contains(&rate) || !(1..=32).contains(&channels) || !t0.is_finite() {
            return 0;
        }
        let win_frames = rate as i64 * 2;
        let m = Arc::new(Mix {
            rate: rate as i64,
            channels: channels as usize,
            t0,
            win_frames,
            sources: Mutex::new(HashMap::new()),
            window: Mutex::new(Window { base: 0, head: 0, win: vec![0.0; win_frames as usize * channels as usize] }),
            out: Mutex::new(VecDeque::new()),
            levels: Mutex::new(Levels::default()),
            stop: AtomicBool::new(false),
        });
        static N: AtomicI64 = AtomicI64::new(0);
        let id = N.fetch_add(1, Ordering::Relaxed) as usize + 1;
        let run = m.clone();
        let ok = thread::Builder::new()
            .name("sound-mix".into())
            .spawn(move || {
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run.run()));
            })
            .is_ok();
        if !ok {
            return 0;
        }
        if let Ok(mut all) = mixes().lock() {
            all.insert(id, m);
        }
        id
    })
}

/// A program's capture in the mix, or its volume and filters changed (fx: the filters' handle, 0 none; fx_late: how
/// late they give their sound out, in frames).
#[no_mangle]
pub extern "C" fn egs_mix_source(id: usize, cap: usize, gain: f64, fx: usize, fx_late: i64) -> i32 {
    guard(0, || {
        let m = match get(id) {
            Some(m) => m,
            None => return 0,
        };
        if cap == 0 {
            return 0;
        }
        let gain = if gain.is_finite() { gain.max(0.0) } else { 0.0 };
        let mut s = match m.sources.lock() {
            Ok(s) => s,
            Err(_) => return 0,
        };
        let src = s.entry(cap).or_insert(Src { gain, fx: 0, fx_late: 0, pos: None, quiet: false });
        src.gain = gain;
        src.fx = fx;
        src.fx_late = fx_late.max(0);
        1
    })
}

/// A program's capture taken out: once this returns, the mix doesn't touch it again (it may be closed).
#[no_mangle]
pub extern "C" fn egs_mix_drop(id: usize, cap: usize) -> i32 {
    guard(0, || match get(id).and_then(|m| m.sources.lock().ok().map(|mut s| s.remove(&cap).is_some())) {
        Some(true) => 1,
        _ => 0,
    })
}

/// Read what's been given out (see `read`).
#[no_mangle]
pub extern "C" fn egs_mix_read(id: usize, buf: *mut u8, cap: i32, first: *mut i64) -> i32 {
    guard(0, || {
        if buf.is_null() || cap <= 0 {
            return 0;
        }
        // buf: Python's, cap bytes long
        let (n, f) = read(id, unsafe { std::slice::from_raw_parts_mut(buf, cap as usize) });
        if !first.is_null() {
            unsafe { *first = f };
        }
        n as i32
    })
}

/// Its levels into out (6): peak left and right since the last reset, mean power left and right since then, the
/// power over the last 0.4 s or so, frames given out. reset: start the peak and mean again after reading.
#[no_mangle]
pub extern "C" fn egs_mix_levels(id: usize, out: *mut f64, reset: i32) -> i32 {
    guard(0, || {
        let m = match get(id) {
            Some(m) => m,
            None => return 0,
        };
        let mut l = match m.levels.lock() {
            Ok(l) => l,
            Err(_) => return 0,
        };
        if !out.is_null() {
            let n = l.sq_n.max(1) as f64;
            let v = [l.peak[0], l.peak[1], l.sq[0] / n, l.sq[1] / n, l.ms, l.base as f64];
            unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), out, 6) };
        }
        if reset != 0 {
            l.peak = [0.0; 2];
            l.sq = [0.0; 2];
            l.sq_n = 0;
        }
        1
    })
}

/// Stops it and lets go of it; its sources' captures are Python's to close.
#[no_mangle]
pub extern "C" fn egs_mix_close(id: usize) -> i32 {
    guard(0, || match mixes().lock().ok().and_then(|mut m| m.remove(&id)) {
        Some(m) => {
            m.stop.store(true, Ordering::Relaxed);
            // its sources gone at once, the pass under way finished first (the lock): Python may close them now
            if let Ok(mut s) = m.sources.lock() {
                s.clear();
            }
            1
        }
        None => 0,
    })
}
