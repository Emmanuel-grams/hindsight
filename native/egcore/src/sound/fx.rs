//! Filters on a sound source, like OBS's: a chain run on the source's sound as it's recorded, in place. The port of
//! egcapture.c's egfx.h, with the same numbers out to the bit.
//!
//! The chain is given as text, a filter a line: "<id> <kind> <value> <value> ...". It can be changed while sound runs
//! through it: a filter that keeps its id and kind keeps what it has learnt and where it is (a compressor doesn't jump
//! while its threshold is dragged, noise suppression keeps the noise it measured). Kinds and their values:
//!
//!   gain        gain dB
//!   invert      -
//!   noise       suppression dB (0 or less): steady noise measured while it runs and taken out (11 ms late; told back)
//!   voice       strength % (0…100): AI noise suppression, RNNoise (voice.rs): what isn't a voice taken out, the dry
//!               sound mixed back in by what's left of 100 % (20 ms late at 48 kHz; told back)
//!   gate        open dB, close dB, attack ms, hold ms, release ms
//!   expander    ratio, threshold dB, attack ms, release ms, output gain dB
//!   compressor  ratio, threshold dB, attack ms, release ms, output gain dB
//!   limiter     threshold dB, release ms
//!   eq          low dB (below 800 Hz), middle dB, high dB (above 5 kHz)
//!   lowcut      frequency Hz (24 dB an octave)
//!   highcut     frequency Hz (24 dB an octave)
//!
//! Sound comes in the capture's own format (32-bit float, or 16, 24 or 32-bit integers) and goes back in it.
//!
//! Threads: a feed's thread runs a chain, the caller's changes it, the UI's reads its levels, and any of them may free
//! it. A handle is a number looked up in a list, not an address: one freed (or never given out) is in no list and
//! nothing is done, and a chain freed while another thread runs it or reads its levels lives until that call is done.
//! One lock per chain, as in the C.
//!
//! The same numbers as the C: the arithmetic is the same, in the same order, on the same types; pow and strtod are the
//! C runtime's own (Windows' ucrtbase.dll, which the C called); sin, cos, exp and log10 are ports of the ones the C was
//! linked with (zig 0.17.1's compiler_rt), which Windows' and Rust's own differ from in the last bit now and then.

use crate::guard;
use std::alloc::{alloc_zeroed, Layout};
use std::collections::BTreeMap;
use std::ffi::{c_char, c_void, CStr};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use windows_sys::Win32::System::LibraryLoader::{
    GetModuleHandleW, GetProcAddress, LoadLibraryExW, LOAD_LIBRARY_SEARCH_SYSTEM32,
};

const FX_MAX: usize = 32; // filters in a chain at most
const FX_CH: usize = 8; // channels that noise suppression and the biquads work on; any more go through as they are
const FX_P: usize = 6; // values a filter is given at most
const NS_N: usize = 512; // noise suppression's window: 10.7 ms at 48 kHz, half of it the step
const NS_H: usize = NS_N / 2;
const NS_B: usize = NS_N / 2 + 1;
const LINE: usize = 255; // a line of the chain's text is read this far
const PI: f64 = 3.14159265358979323846;
const HANDLE_BASE: usize = 0x6678_0000_0000; // handles count up from here ("fx"), well away from small numbers

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    Gain,
    Invert,
    Noise,
    Gate,
    Expander,
    Compressor,
    Limiter,
    Eq,
    Lowcut,
    Highcut,
    Voice,
}

const KINDS: [(&[u8], Kind); 11] = [
    (b"gain", Kind::Gain),
    (b"invert", Kind::Invert),
    (b"noise", Kind::Noise),
    (b"gate", Kind::Gate),
    (b"expander", Kind::Expander),
    (b"compressor", Kind::Compressor),
    (b"limiter", Kind::Limiter),
    (b"eq", Kind::Eq),
    (b"lowcut", Kind::Lowcut),
    (b"highcut", Kind::Highcut),
    (b"voice", Kind::Voice),
];

// ---- the C runtime's own functions

type PowFn = unsafe extern "C" fn(f64, f64) -> f64;
type StrtodFn = unsafe extern "C" fn(*const c_char, *mut *mut c_char) -> f64;
type IsspaceFn = unsafe extern "C" fn(i32) -> i32;

/// pow, strtod and isspace from Windows' C runtime, the ones the C called: the same decibels to the bit, and numbers
/// and spaces in the chain's text read the same way (in the same locale, too).
struct Crt {
    pow: PowFn,
    strtod: StrtodFn,
    isspace: IsspaceFn,
}

/// The C runtime, looked up once (Python has it loaded already). None if it can't be found: then no chain is made.
fn crt() -> Option<&'static Crt> {
    static CRT: OnceLock<Option<Crt>> = OnceLock::new();
    CRT.get_or_init(|| unsafe {
        let name: Vec<u16> = "ucrtbase.dll\0".encode_utf16().collect();
        let mut m = GetModuleHandleW(name.as_ptr());
        if m.is_null() {
            m = LoadLibraryExW(name.as_ptr(), std::ptr::null_mut(), LOAD_LIBRARY_SEARCH_SYSTEM32);
        }
        if m.is_null() {
            return None;
        }
        let pow = GetProcAddress(m, c"pow".as_ptr() as *const u8)?;
        let strtod = GetProcAddress(m, c"strtod".as_ptr() as *const u8)?;
        let isspace = GetProcAddress(m, c"isspace".as_ptr() as *const u8)?;
        type Proc = unsafe extern "system" fn() -> isize;
        Some(Crt {
            pow: std::mem::transmute::<Proc, PowFn>(pow),
            strtod: std::mem::transmute::<Proc, StrtodFn>(strtod),
            isspace: std::mem::transmute::<Proc, IsspaceFn>(isspace),
        })
    })
    .as_ref()
}

impl Crt {
    fn db(&self, db: f64) -> f64 {
        unsafe { (self.pow)(10.0, db / 20.0) }
    }
}

/// C's fmax as the C was built: the other one if either is NaN, else the larger (the first when they're equal).
#[inline(always)]
fn fmax(a: f64, b: f64) -> f64 {
    if a.is_nan() || b > a {
        b
    } else {
        a
    }
}

/// C's fmin, the same way.
#[inline(always)]
fn fmin(a: f64, b: f64) -> f64 {
    if a.is_nan() || b < a {
        b
    } else {
        a
    }
}

/// C's lrint: to the nearest whole number (halves to even, as the processor rounds), what the C runtime's does.
#[inline(always)]
fn lrint(x: f64) -> i32 {
    use std::arch::x86_64::{_mm_cvtsd_si32, _mm_set_sd};
    unsafe { _mm_cvtsd_si32(_mm_set_sd(x)) }
}

#[inline(always)]
fn llrint(x: f64) -> i64 {
    use std::arch::x86_64::{_mm_cvtsd_si64, _mm_set_sd};
    unsafe { _mm_cvtsd_si64(_mm_set_sd(x)) }
}

/// sin, cos, exp and log10 as the C had them: zig's compiler_rt, ported line for line in dsp's cmath (the meters
/// and analysis use the same ones), so they round the same.
use super::dsp::cmath as zig;

// ---- the FFT for noise suppression (radix 2, NS_N points)

struct Tables {
    win: [f64; NS_N], // the square root of a periodic Hann: on the way in and on the way out
    rev: [u16; NS_N], // bit-reversed order
    // the twiddles, stage after stage (1, 2, 4 ... 256 of them): the C's cos and sin tables at k × step, laid out in
    // the order the FFT takes them
    cos: [f64; NS_N - 1],
    sin_fwd: [f64; NS_N - 1], // -sin: forward
    sin_inv: [f64; NS_N - 1], // sin: inverse
}

fn tables() -> &'static Tables {
    static T: OnceLock<Tables> = OnceLock::new();
    T.get_or_init(|| {
        let mut t = Tables {
            win: [0.0; NS_N],
            rev: [0; NS_N],
            cos: [0.0; NS_N - 1],
            sin_fwd: [0.0; NS_N - 1],
            sin_inv: [0.0; NS_N - 1],
        };
        let bits = NS_N.trailing_zeros();
        for i in 0..NS_N {
            let mut r = 0;
            for b in 0..bits {
                if i >> b & 1 != 0 {
                    r |= 1 << (bits - 1 - b);
                }
            }
            t.rev[i] = r as u16;
            t.win[i] = (0.5 - 0.5 * zig::cos(2.0 * PI * i as f64 / NS_N as f64)).sqrt();
        }
        let (mut c, mut s) = ([0.0; NS_N / 2], [0.0; NS_N / 2]);
        for i in 0..NS_N / 2 {
            c[i] = zig::cos(2.0 * PI * i as f64 / NS_N as f64);
            s[i] = zig::sin(2.0 * PI * i as f64 / NS_N as f64);
        }
        let mut half = 1;
        while half < NS_N {
            let step = NS_N / (half * 2);
            for k in 0..half {
                t.cos[half - 1 + k] = c[k * step];
                t.sin_inv[half - 1 + k] = s[k * step];
                t.sin_fwd[half - 1 + k] = -s[k * step];
            }
            half *= 2;
        }
        t
    })
}

fn fft(re: &mut [f64; NS_N], im: &mut [f64; NS_N], inverse: bool, t: &Tables) {
    for i in 0..NS_N {
        let j = t.rev[i] as usize;
        if j > i {
            re.swap(i, j);
            im.swap(i, j);
        }
    }
    let sin = if inverse { &t.sin_inv } else { &t.sin_fwd };
    let mut half = 1;
    while half < NS_N {
        let len = half * 2;
        let (wr, wi) = (&t.cos[half - 1..len - 1], &sin[half - 1..len - 1]);
        for (rg, ig) in re.chunks_exact_mut(len).zip(im.chunks_exact_mut(len)) {
            let (ra, rb) = rg.split_at_mut(half);
            let (ia, ib) = ig.split_at_mut(half);
            let butterflies = ra.iter_mut().zip(ia.iter_mut()).zip(rb.iter_mut().zip(ib.iter_mut()));
            for (((ar, ai), (br, bi)), (&wr, &wi)) in butterflies.zip(wr.iter().zip(wi)) {
                let xr = *br * wr - *bi * wi;
                let xi = *br * wi + *bi * wr;
                *br = *ar - xr;
                *bi = *ai - xi;
                *ar += xr;
                *ai += xi;
            }
        }
        half = len;
    }
    if inverse {
        for v in re.iter_mut().chain(im.iter_mut()) {
            *v /= NS_N as f64;
        }
    }
}

/// Noise suppression's state, a channel each (up to FX_CH).
struct NoiseState {
    inp: [[f32; NS_N]; FX_CH], // the last window in: its second half fills as sound comes
    ola: [[f32; NS_N]; FX_CH], // windows added together
    out: [[f32; NS_H]; FX_CH], // finished: what goes out during this step
    re: [[f64; NS_N]; FX_CH],
    im: [[f64; NS_N]; FX_CH],
    noise: [f64; NS_B],
    prev_gain: [f64; NS_B],
    prev_post: [f64; NS_B],
    fill: usize, // samples in since the last window
    frames: i32, // windows done (the C's long: 32 bits on Windows; held at its top, where the C wrapped)
}

/// A new noise state, all zero; None without the memory for it (the filter then lets sound through, as in the C).
fn new_noise() -> Option<Box<NoiseState>> {
    let layout = Layout::new::<NoiseState>();
    // SAFETY: NoiseState is numbers only, for which all-zero bytes are a valid value; the memory comes from the global
    // allocator with NoiseState's own layout, as Box expects.
    unsafe {
        let p = alloc_zeroed(layout) as *mut NoiseState;
        if p.is_null() {
            None
        } else {
            Some(Box::from_raw(p))
        }
    }
}

/// One window: the noise measured (it follows the quietest the sound gets, slowly up when it's louder for long), each
/// band kept as much as the sound in it stands above the noise (a Wiener gain with decision-directed SNR), never less
/// than the suppression chosen.
fn ns_window(s: &mut NoiseState, ch: usize, floor_gain: f64, t: &Tables) {
    let mut pw = [0.0f64; NS_B];
    let mut g = [0.0f64; NS_B];
    for c in 0..ch {
        for ((re, im), (&v, &w)) in s.re[c].iter_mut().zip(s.im[c].iter_mut()).zip(s.inp[c].iter().zip(&t.win)) {
            *re = v as f64 * w;
            *im = 0.0;
        }
        fft(&mut s.re[c], &mut s.im[c], false, t);
    }
    for k in 0..NS_B {
        let mut p = 0.0;
        for c in 0..ch {
            p += s.re[c][k] * s.re[c][k] + s.im[c][k] * s.im[c][k];
        }
        pw[k] = p / ch as f64 + 1e-20;
    }
    s.frames = s.frames.saturating_add(1); // wrapped, it would start learning the noise again, ~250 days in
    let frames = s.frames;
    for k in 0..NS_B {
        let n = &mut s.noise[k];
        if frames <= 1 {
            *n = pw[k];
        } else if frames <= 20 {
            *n = (*n * frames.wrapping_sub(1) as f64 + fmin(pw[k], *n * 4.0)) / frames as f64; // the start
        } else if pw[k] < *n {
            *n = 0.7 * *n + 0.3 * pw[k]; // quieter: down quickly
        } else if pw[k] < *n * 4.0 {
            *n = 0.98 * *n + 0.02 * pw[k]; // about the noise: learnt slowly
        } else {
            *n *= 1.0015; // sound over it: drifts up (~1 dB a second)
        }
        let post = pw[k] / (*n * 2.0 + 1e-20); // over the measured noise: it varies
        let prio = 0.98 * s.prev_gain[k] * s.prev_gain[k] * s.prev_post[k] + 0.02 * fmax(post - 1.0, 0.0);
        let gain = prio / (1.0 + prio);
        s.prev_gain[k] = gain;
        s.prev_post[k] = post;
        g[k] = gain;
    }
    for k in 0..NS_B {
        // smoothed across bands: less "musical" noise
        let (a, b, c2) = (g[if k > 0 { k - 1 } else { k }], g[k], g[if k < NS_B - 1 { k + 1 } else { k }]);
        pw[k] = fmax(floor_gain, 0.25 * a + 0.5 * b + 0.25 * c2);
    }
    for c in 0..ch {
        for (k, (re, im)) in s.re[c].iter_mut().zip(s.im[c].iter_mut()).enumerate() {
            let gk = pw[if k < NS_B { k } else { NS_N - k }];
            *re *= gk;
            *im *= gk;
        }
        fft(&mut s.re[c], &mut s.im[c], true, t);
        for ((o, &re), &w) in s.ola[c].iter_mut().zip(&s.re[c]).zip(&t.win) {
            *o += (re * w) as f32;
        }
        s.out[c].copy_from_slice(&s.ola[c][..NS_H]);
        s.ola[c].copy_within(NS_H.., 0);
        s.ola[c][NS_H..].fill(0.0);
        s.inp[c].copy_within(NS_H.., 0);
    }
}

// ---- biquads (RBJ's cookbook)

#[derive(Clone, Copy, Default)]
struct Biquad {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
}

const HIGH_PASS: i32 = 0;
const LOW_PASS: i32 = 1;
const PEAK: i32 = 2;
const LOW_SHELF: i32 = 3; // and 4, a high shelf (q is the slope)

fn biquad(kind: i32, rate: f64, f: f64, q: f64, db: f64, crt: &Crt) -> Biquad {
    let f = fmin(fmax(f, 10.0), rate * 0.45);
    let w = 2.0 * PI * f / rate;
    let (cw, sw) = (zig::cos(w), zig::sin(w));
    let a = unsafe { (crt.pow)(10.0, db / 40.0) };
    let alpha = sw / (2.0 * q);
    let (b0, b1, b2, a0, a1, a2);
    if kind == HIGH_PASS {
        b0 = (1.0 + cw) / 2.0;
        b1 = -(1.0 + cw);
        b2 = (1.0 + cw) / 2.0;
        a0 = 1.0 + alpha;
        a1 = -2.0 * cw;
        a2 = 1.0 - alpha;
    } else if kind == LOW_PASS {
        b0 = (1.0 - cw) / 2.0;
        b1 = 1.0 - cw;
        b2 = (1.0 - cw) / 2.0;
        a0 = 1.0 + alpha;
        a1 = -2.0 * cw;
        a2 = 1.0 - alpha;
    } else if kind == PEAK {
        b0 = 1.0 + alpha * a;
        b1 = -2.0 * cw;
        b2 = 1.0 - alpha * a;
        a0 = 1.0 + alpha / a;
        a1 = -2.0 * cw;
        a2 = 1.0 - alpha / a;
    } else {
        let s = 2.0 * a.sqrt() * (sw / 2.0) * ((a + 1.0 / a) * (1.0 / q - 1.0) + 2.0).sqrt();
        if kind == LOW_SHELF {
            b0 = a * ((a + 1.0) - (a - 1.0) * cw + s);
            b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cw);
            b2 = a * ((a + 1.0) - (a - 1.0) * cw - s);
            a0 = (a + 1.0) + (a - 1.0) * cw + s;
            a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cw);
            a2 = (a + 1.0) + (a - 1.0) * cw - s;
        } else {
            b0 = a * ((a + 1.0) + (a - 1.0) * cw + s);
            b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cw);
            b2 = a * ((a + 1.0) + (a - 1.0) * cw - s);
            a0 = (a + 1.0) - (a - 1.0) * cw + s;
            a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cw);
            a2 = (a + 1.0) - (a - 1.0) * cw - s;
        }
    }
    Biquad { b0: b0 / a0, b1: b1 / a0, b2: b2 / a0, a1: a1 / a0, a2: a2 / a0 }
}

/// How much a level falls back a sample to lose 1/e in ms (0: at once).
fn coef(ms: f64, rate: i32) -> f64 {
    if ms <= 0.0 {
        0.0
    } else {
        zig::exp(-1.0 / (ms / 1000.0 * rate as f64))
    }
}

// ---- filters

struct Fx {
    id: i32,
    kind: Kind,
    p: [f64; FX_P], // the values given
    k: [f64; 6],    // worked out from them
    bq: [Biquad; 3],
    nbq: usize,
    z: [[[f64; 2]; FX_CH]; 3], // the biquads' state, each channel
    env: f64,                  // dynamics: the level followed
    att: f64,                  // the gate's opening
    held: f64,                 // the gate's time held
    open: bool,
    ns: Option<Box<NoiseState>>,
    ai: Option<Box<super::voice::Voice>>,
}

impl Fx {
    fn new(id: i32, kind: Kind) -> Fx {
        Fx {
            id,
            kind,
            p: [0.0; FX_P],
            k: [0.0; 6],
            bq: [Biquad::default(); 3],
            nbq: 0,
            z: [[[0.0; 2]; FX_CH]; 3],
            env: 0.0,
            att: 0.0,
            held: 0.0,
            open: false,
            ns: None,
            ai: None,
        }
    }

    /// The same filter as `o` in the chain before: it carries on from where `o` was, with its own new values. `o` is
    /// marked taken (id -1), as the C marks it.
    fn carry_on(&mut self, o: &mut Fx) {
        self.id = o.id;
        self.kind = o.kind;
        self.k = o.k;
        self.bq = o.bq;
        self.nbq = o.nbq;
        self.z = o.z;
        self.env = o.env;
        self.att = o.att;
        self.held = o.held;
        self.open = o.open;
        self.ns = o.ns.take();
        self.ai = o.ai.take();
        o.id = -1;
    }

    /// The values given made into what the filter uses.
    fn prepare(&mut self, rate: i32, crt: &Crt) {
        let p = self.p;
        let r = rate as f64;
        self.nbq = 0;
        match self.kind {
            Kind::Gain => self.k[0] = crt.db(p[0]),
            Kind::Noise => self.k[0] = crt.db(fmin(p[0], 0.0)),
            Kind::Gate => {
                self.k[0] = crt.db(p[0]);
                self.k[1] = crt.db(p[1]);
                self.k[2] = if p[2] > 0.0 { 1.0 / (p[2] / 1000.0 * r) } else { 1.0 }; // opening a sample
                self.k[3] = p[3] / 1000.0; // held, seconds
                self.k[4] = if p[4] > 0.0 { 1.0 / (p[4] / 1000.0 * r) } else { 1.0 }; // closing a sample
                self.k[5] = coef(20.0, rate); // the level it follows falls back in ~20 ms
            }
            Kind::Expander | Kind::Compressor => {
                self.k[0] = fmax(p[0], 1.0);
                self.k[1] = p[1];
                self.k[2] = coef(p[2], rate);
                self.k[3] = coef(p[3], rate);
                self.k[4] = p[4];
            }
            Kind::Limiter => {
                self.k[0] = crt.db(fmin(p[0], 0.0));
                self.k[1] = coef(fmax(p[1], 1.0), rate);
            }
            Kind::Eq => {
                self.bq[0] = biquad(LOW_SHELF, r, 800.0, 1.0, p[0], crt);
                self.bq[1] = biquad(PEAK, r, 2000.0, 0.5, p[1], crt);
                self.bq[2] = biquad(LOW_SHELF + 1, r, 5000.0, 1.0, p[2], crt);
                self.nbq = 3;
            }
            Kind::Lowcut | Kind::Highcut => {
                // two Butterworth stages: 24 dB an octave
                let pass = if self.kind == Kind::Lowcut { HIGH_PASS } else { LOW_PASS };
                self.bq[0] = biquad(pass, r, p[0], 0.5412, 0.0, crt);
                self.bq[1] = biquad(pass, r, p[0], 1.3066, 0.0, crt);
                self.nbq = 2;
            }
            Kind::Voice => self.k[0] = fmin(fmax(p[0], 0.0), 100.0) / 100.0,
            Kind::Invert => {}
        }
    }

    /// The filter run on x: frames × ch floats, interleaved.
    fn run(&mut self, x: &mut [f32], ch: usize, rate: i32, crt: &Crt, t: &Tables) {
        // the loudest of a frame's channels
        let loudest = |frame: &[f32]| frame.iter().fold(0.0, |cur, &v| fmax(cur, (v as f64).abs()));
        match self.kind {
            Kind::Gain => {
                let g = self.k[0] as f32;
                for v in x.iter_mut() {
                    *v *= g;
                }
            }
            Kind::Invert => {
                for v in x.iter_mut() {
                    *v = -*v;
                }
            }
            Kind::Noise => {
                let Some(s) = self.ns.as_deref_mut() else { return };
                let nc = ch.min(FX_CH);
                for frame in x.chunks_exact_mut(ch) {
                    for (c, v) in frame[..nc].iter_mut().enumerate() {
                        let got = *v;
                        *v = s.out[c][s.fill];
                        s.inp[c][NS_H + s.fill] = got;
                    }
                    s.fill += 1;
                    if s.fill == NS_H {
                        ns_window(s, nc, self.k[0], t);
                        s.fill = 0;
                    }
                }
            }
            Kind::Voice => {
                if let Some(v) = self.ai.as_deref_mut() {
                    v.run(x, ch, ch.min(FX_CH), self.k[0] as f32);
                }
            }
            Kind::Gate => {
                let dt = 1.0 / rate as f64;
                for frame in x.chunks_exact_mut(ch) {
                    let cur = loudest(frame);
                    self.env = fmax(cur, self.env * self.k[5]);
                    if !self.open && self.env > self.k[0] {
                        self.open = true;
                    } else if self.open && self.env < self.k[1] {
                        self.open = false;
                        self.held = 0.0;
                    }
                    if self.open {
                        self.att = fmin(1.0, self.att + self.k[2]);
                    } else {
                        self.held += dt;
                        if self.held > self.k[3] {
                            self.att = fmax(0.0, self.att - self.k[4]);
                        }
                    }
                    let a = self.att as f32;
                    for v in frame.iter_mut() {
                        *v *= a;
                    }
                }
            }
            Kind::Expander | Kind::Compressor => {
                let (ratio, thr, up, down, out) = (self.k[0], self.k[1], self.k[2], self.k[3], self.p[4]);
                let comp = self.kind == Kind::Compressor;
                for frame in x.chunks_exact_mut(ch) {
                    let cur = loudest(frame);
                    self.env = if cur > self.env { cur + up * (self.env - cur) } else { cur + down * (self.env - cur) };
                    let lv = 20.0 * zig::log10(self.env + 1e-12);
                    let g = if comp {
                        if lv > thr { (1.0 - 1.0 / ratio) * (thr - lv) } else { 0.0 }
                    } else if lv < thr {
                        fmax((ratio - 1.0) * (lv - thr), -96.0)
                    } else {
                        0.0
                    };
                    let m = crt.db(g + out) as f32;
                    for v in frame.iter_mut() {
                        *v *= m;
                    }
                }
            }
            Kind::Limiter => {
                let (thr, rel) = (self.k[0], self.k[1]);
                for frame in x.chunks_exact_mut(ch) {
                    let cur = loudest(frame);
                    self.env = fmax(cur, self.env * rel);
                    if self.env > thr {
                        let m = (thr / self.env) as f32;
                        for v in frame.iter_mut() {
                            *v *= m;
                        }
                    }
                }
            }
            Kind::Eq | Kind::Lowcut | Kind::Highcut => {
                for (q, z) in self.bq[..self.nbq].iter().zip(self.z.iter_mut()) {
                    for (c, z) in z.iter_mut().enumerate().take(ch) {
                        let (mut s1, mut s2) = (z[0], z[1]);
                        for v in x[c..].iter_mut().step_by(ch) {
                            let d = *v as f64;
                            let y = q.b0 * d + s1;
                            s1 = q.b1 * d - q.a1 * y + s2;
                            s2 = q.b2 * d - q.a2 * y;
                            *v = y as f32;
                        }
                        if !s1.is_finite() || !s2.is_finite() {
                            s1 = 0.0;
                            s2 = 0.0;
                        }
                        *z = [s1, s2];
                    }
                }
            }
        }
    }
}

/// The chain from its text, read as the C read it: a line at a time (a line over 255 long is read in pieces, as the
/// C did), each line sscanf's "%d %31s" and then up to FX_P numbers by strtod, lines that don't read left out, up to
/// FX_MAX filters. None: no memory for it.
fn parse(spec: &[u8], crt: &Crt) -> Option<Vec<Fx>> {
    let mut out: Vec<Fx> = Vec::new();
    out.try_reserve_exact(FX_MAX).ok()?;
    let newline = |from: usize| spec[from..].iter().position(|&b| b == b'\n').map(|i| from + i);
    let mut s = 0;
    let mut nl = newline(0); // the first line end at or after s
    while s < spec.len() && out.len() < FX_MAX {
        if nl.is_some_and(|e| e < s) {
            nl = newline(s);
        }
        let len = (nl.unwrap_or(spec.len()) - s).min(LINE);
        let mut line = [0u8; LINE + 1];
        line[..len].copy_from_slice(&spec[s..s + len]);
        s += len + nl.is_some() as usize;
        if let Some(f) = parse_line(&line, len, crt) {
            out.push(f);
        }
    }
    Some(out)
}

/// One line: "%d %31s" as the C runtime's sscanf reads it, the kind, then the numbers.
///
/// sscanf's own quirks are kept, so the same lines read the same: it skips spaces as the locale has them (0xA0 is one
/// in Windows-1252, the locale Python sets), but a word ends only at a space under 0x80 (it tests the byte as a signed
/// char), and a 0xFF just after the number's digits goes with them (as a signed char it's EOF, which isn't put back).
fn parse_line(line: &[u8; LINE + 1], len: usize, crt: &Crt) -> Option<Fx> {
    let space = |b: u8| unsafe { (crt.isspace)(b as i32) } != 0;
    let ends_word = |b: u8| b < 0x80 && space(b);
    let mut i = 0;
    // %d: a sign and digits. One too big for 64 bits becomes the largest (or smallest) there is, and the int keeps its
    // low 32 bits, as the C runtime does it.
    while i < len && space(line[i]) {
        i += 1;
    }
    let neg = i < len && line[i] == b'-';
    if i < len && (line[i] == b'-' || line[i] == b'+') {
        i += 1;
    }
    let digits = i;
    let (mut num, mut over) = (0u64, false);
    while i < len && line[i].is_ascii_digit() {
        let d = (line[i] - b'0') as u64;
        over |= num > u64::MAX / 10 || num * 10 > u64::MAX - d;
        num = num.wrapping_mul(10).wrapping_add(d);
        i += 1;
    }
    if i == digits {
        return None;
    }
    if i < len && line[i] == 0xFF {
        i += 1;
    }
    let value = if over || (neg && num > 1 << 63) || (!neg && num > i64::MAX as u64) {
        if neg { i64::MIN } else { i64::MAX }
    } else if neg {
        (num as i64).wrapping_neg()
    } else {
        num as i64
    };
    // " %31s": the kind, a word of up to 31
    while i < len && space(line[i]) {
        i += 1;
    }
    let word = i;
    while i < len && i - word < 31 && !ends_word(line[i]) {
        i += 1;
    }
    if i == word {
        return None;
    }
    let kind = KINDS.iter().find(|(name, _)| *name == &line[word..i])?.1;
    let mut f = Fx::new(value as i32, kind);
    // the numbers, up to FX_P (any that aren't finite: 0)
    let base = line.as_ptr();
    let mut rest = i;
    for p in f.p.iter_mut() {
        let mut after: *mut c_char = std::ptr::null_mut();
        // SAFETY: line ends in a 0 at len, and strtod reads no further than that
        let v = unsafe { (crt.strtod)(base.add(rest) as *const c_char, &mut after) };
        let end = (after as usize).wrapping_sub(base as usize);
        if after.is_null() || end <= rest || end > len {
            break;
        }
        *p = if v.is_finite() { v } else { 0.0 };
        rest = end;
    }
    Some(f)
}

// ---- the sound's formats

#[derive(Clone, Copy)]
enum Format {
    Float,
    I16,
    I24,
    I32(usize), // the bytes a sample takes: 4, or more (the C read and wrote the first 4 of each)
}

impl Format {
    /// The format egc_fx_run is told, or None where the C would read or write past the sound it's given (integers of
    /// other sizes than 16, 24 and 32 bits or more, and floats said to be under 32 bits): nothing is done then.
    fn of(bits: i32, flt: bool) -> Option<Format> {
        match (flt, bits) {
            (true, b) if b >= 32 => Some(Format::Float),
            (false, 16) => Some(Format::I16),
            (false, 24) => Some(Format::I24),
            (false, b) if b >= 32 => Some(Format::I32((b / 8) as usize)),
            _ => None,
        }
    }

    fn bytes(self) -> usize {
        match self {
            Format::Float => 4,
            Format::I16 => 2,
            Format::I24 => 3,
            Format::I32(n) => n,
        }
    }

    fn read(self, b: &[u8], x: &mut [f32]) {
        match self {
            Format::Float => {
                for (v, s) in x.iter_mut().zip(b.chunks_exact(4)) {
                    *v = f32::from_ne_bytes([s[0], s[1], s[2], s[3]]);
                }
            }
            Format::I16 => {
                for (v, s) in x.iter_mut().zip(b.chunks_exact(2)) {
                    *v = i16::from_le_bytes([s[0], s[1]]) as f32 / 32768.0;
                }
            }
            Format::I24 => {
                for (v, s) in x.iter_mut().zip(b.chunks_exact(3)) {
                    *v = (i32::from_le_bytes([0, s[0], s[1], s[2]]) >> 8) as f32 / 8388608.0;
                }
            }
            Format::I32(n) => {
                for (v, s) in x.iter_mut().zip(b.chunks_exact(n)) {
                    *v = (i32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64 / 2147483648.0) as f32;
                }
            }
        }
    }

    /// The floats back as the format's samples, as the C did: limited to -1..1, then rounded. (A float just under 1
    /// rounds up to 32768 in 16 bits, which wraps round to -32768, and the same in 24 bits: kept, to match the C.)
    fn write(self, x: &[f32], b: &mut [u8]) {
        let limit = |v: f32| (if v > 1.0 { 1.0 } else if v < -1.0 { -1.0 } else { v }) as f64;
        match self {
            Format::Float => {
                for (v, s) in x.iter().zip(b.chunks_exact_mut(4)) {
                    s.copy_from_slice(&v.to_ne_bytes());
                }
            }
            Format::I16 => {
                for (&v, s) in x.iter().zip(b.chunks_exact_mut(2)) {
                    let x = limit(v);
                    // (capped after rounding too: just under 1.0 rounds up to 32768, which the C let wrap round
                    // to -32768, a click at full volume)
                    let y = (if x >= 1.0 { 32767 } else { lrint(x * 32768.0).min(32767) }) as i16;
                    s.copy_from_slice(&y.to_le_bytes());
                }
            }
            Format::I24 => {
                for (&v, s) in x.iter().zip(b.chunks_exact_mut(3)) {
                    let x = limit(v);
                    let y = if x >= 1.0 { 8388607 } else { lrint(x * 8388608.0).min(8388607) };
                    s[0] = y as u8;
                    s[1] = (y >> 8) as u8;
                    s[2] = (y >> 16) as u8;
                }
            }
            Format::I32(n) => {
                for (&v, s) in x.iter().zip(b.chunks_exact_mut(n)) {
                    let x = limit(v);
                    let y = if x >= 1.0 { 2147483647 } else { llrint(x * 2147483648.0).min(2147483647) as i32 };
                    s[..4].copy_from_slice(&y.to_le_bytes());
                }
            }
        }
    }
}

// ---- chains

struct Chain {
    rate: i32,
    fx: Vec<Fx>,
    buf: Vec<f32>,       // integer formats: the sound as floats while the filters run
    peak: [[f64; 2]; 2], // after the filters, since each of two readers last asked
    sq: [[f64; 2]; 2],
    sq_n: [i64; 2],
}

impl Chain {
    /// The chain run on frames × ch samples at data, in place.
    ///
    /// SAFETY: data holds frames × ch samples of fmt, frames × ch × fmt.bytes() bytes, and no more than isize::MAX.
    unsafe fn run(&mut self, data: *mut u8, frames: usize, ch: usize, fmt: Format, crt: &Crt) {
        let n = frames * ch;
        let t = tables();
        let Chain { rate, fx, buf, peak, sq, sq_n } = self;
        // floats are filtered where they are, unless they're not on a 4-byte boundary: then (as integers are) in buf
        let direct = matches!(fmt, Format::Float) && data as usize % std::mem::align_of::<f32>() == 0;
        let mut bytes: &mut [u8] = &mut [];
        let x: &mut [f32] = if direct {
            std::slice::from_raw_parts_mut(data as *mut f32, n)
        } else {
            if buf.len() < n {
                if buf.try_reserve_exact(n - buf.len()).is_err() {
                    return;
                }
                buf.resize(n, 0.0);
            }
            bytes = std::slice::from_raw_parts_mut(data, n * fmt.bytes());
            fmt.read(bytes, &mut buf[..n]);
            &mut buf[..n]
        };
        for f in fx.iter_mut() {
            f.run(x, ch, *rate, crt, t);
        }
        // how loud it came out: peak and sum of squares, the first two channels (mono: the one twice)
        for c in 0..2 {
            let (mut p0, mut p1, mut s0, mut s1) = (peak[0][c], peak[1][c], sq[0][c], sq[1][c]);
            for &v in x[if c < ch { c } else { 0 }..].iter().step_by(ch) {
                let v = if v.is_finite() { v } else { 0.0 };
                let (a, q) = ((v as f64).abs(), v as f64 * v as f64);
                if a > p0 {
                    p0 = a;
                }
                if a > p1 {
                    p1 = a;
                }
                s0 += q;
                s1 += q;
            }
            (peak[0][c], peak[1][c], sq[0][c], sq[1][c]) = (p0, p1, s0, s1);
        }
        sq_n[0] = sq_n[0].wrapping_add(frames as i64);
        sq_n[1] = sq_n[1].wrapping_add(frames as i64);
        if !direct {
            fmt.write(x, bytes);
        }
    }
}

/// The chains given out, by handle: HANDLE_BASE and up, never the same twice.
static CHAINS: Mutex<BTreeMap<usize, Arc<Mutex<Chain>>>> = Mutex::new(BTreeMap::new());
static NEXT: AtomicUsize = AtomicUsize::new(1);

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// The chain a handle stands for, while it's in use here (None: freed, or never given out).
fn chain_of(h: *mut c_void) -> Option<Arc<Mutex<Chain>>> {
    lock(&CHAINS).get(&(h as usize)).cloned()
}

/// A new chain, empty, for sound at rate (not given: 48000). Null if it can't be made.
#[no_mangle]
pub extern "C" fn egc_fx_new(rate: i32) -> *mut c_void {
    guard(std::ptr::null_mut(), || {
        if crt().is_none() {
            return std::ptr::null_mut();
        }
        tables();
        let chain = Chain {
            rate: if rate > 0 { rate } else { 48000 },
            fx: Vec::new(),
            buf: Vec::new(),
            peak: [[0.0; 2]; 2],
            sq: [[0.0; 2]; 2],
            sq_n: [0; 2],
        };
        let h = HANDLE_BASE + NEXT.fetch_add(1, Ordering::Relaxed);
        lock(&CHAINS).insert(h, Arc::new(Mutex::new(chain)));
        h as *mut c_void
    })
}

/// The chain from its text (see the top). Returns how late the sound comes out of it, in frames (noise suppression and
/// the AI's, added up).
#[no_mangle]
pub unsafe extern "C" fn egc_fx_set(h: *mut c_void, spec: *const c_char) -> i32 {
    guard(0, || {
        let (Some(chain), Some(crt)) = (chain_of(h), crt()) else { return 0 };
        let text = if spec.is_null() { &[][..] } else { CStr::from_ptr(spec).to_bytes() };
        let Some(mut fx) = parse(text, crt) else { return 0 };
        let mut late = 0;
        let old = {
            let mut c = lock(&chain);
            let rate = c.rate;
            for f in fx.iter_mut() {
                if let Some(o) = c.fx.iter_mut().find(|o| o.id == f.id && o.kind == f.kind) {
                    let p = f.p; // the same filter: it keeps its state
                    f.carry_on(o);
                    f.p = p;
                }
                if f.kind == Kind::Noise {
                    if f.ns.is_none() {
                        f.ns = new_noise();
                    }
                    late += NS_N as i32;
                }
                if f.kind == Kind::Voice {
                    if f.ai.is_none() {
                        f.ai = super::voice::Voice::new(rate).map(Box::new);
                    }
                    late += f.ai.as_ref().map_or(0, |v| v.late() as i32);
                }
                f.prepare(rate, crt);
            }
            std::mem::replace(&mut c.fx, fx)
        };
        drop(old); // freed after the lock, as in the C
        late
    })
}

/// The chain run on sound in the capture's own format, in place: frames × ch samples of bits each, 32-bit floats when
/// flt, else integers.
#[no_mangle]
pub unsafe extern "C" fn egc_fx_run(h: *mut c_void, data: *mut u8, frames: i32, ch: i32, bits: i32, flt: i32) {
    guard((), || {
        if frames <= 0 || ch <= 0 || data.is_null() {
            return;
        }
        let Some(fmt) = Format::of(bits, flt != 0) else { return };
        let (frames, ch) = (frames as usize, ch as usize);
        match (frames * ch).checked_mul(fmt.bytes()) {
            Some(b) if b <= isize::MAX as usize => {}
            _ => return,
        }
        let (Some(chain), Some(crt)) = (chain_of(h), crt()) else { return };
        lock(&chain).run(data, frames, ch, fmt, crt);
    })
}

/// How loud it was after the filters since this reader (0 or 1) last asked: peak and RMS of the first two channels,
/// linear, into out[4].
#[no_mangle]
pub unsafe extern "C" fn egc_fx_levels(h: *mut c_void, reader: i32, out: *mut f64) {
    guard((), || {
        if out.is_null() {
            return;
        }
        let Some(chain) = chain_of(h) else { return };
        let r = if reader != 0 { 1 } else { 0 };
        let mut v = [0.0; 4];
        {
            let mut c = lock(&chain);
            for ch in 0..2 {
                v[ch] = c.peak[r][ch];
                v[2 + ch] = if c.sq_n[r] != 0 { (c.sq[r][ch] / c.sq_n[r] as f64).sqrt() } else { 0.0 };
                c.peak[r][ch] = 0.0;
                c.sq[r][ch] = 0.0;
            }
            c.sq_n[r] = 0;
        }
        for (i, x) in v.iter().enumerate() {
            out.add(i).write_unaligned(*x);
        }
    })
}

/// The chain let go of. Another thread still running it or reading its levels finishes first; after that the handle
/// means nothing.
#[no_mangle]
pub extern "C" fn egc_fx_free(h: *mut c_void) {
    guard((), || {
        let gone = lock(&CHAINS).remove(&(h as usize));
        drop(gone);
    })
}
