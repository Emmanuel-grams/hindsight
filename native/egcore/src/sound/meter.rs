//! The meter (egmeter.h): loudness by ITU-R BS.1770-4 and EBU R 128 (momentary, short-term, integrated, loudness
//! range by EBU Tech 3342), true peak by four times oversampling, sample peaks, clips, VU, PPM and the RMS of the
//! K-System, correlation and balance.
//!
//! Everything is kept in 10 ms pieces. Momentary is the last 400 ms of them and short-term the last 3 s, so both move
//! a hundred times a second; the blocks for the integrated loudness and the short-term values for the range are taken
//! every 100 ms, as the recommendations say. Their loudness is counted in steps of 0.01 LU with the energy kept
//! exactly, so the gates cost no memory however long the measurement runs.
//!
//! The arithmetic is the C's, step for step and in the same order, with the C library's maths (cmath): the same
//! samples give the same numbers to the last bit. With one addition that changes none of them: the filters' memory
//! is cleared once it has run down to subnormal numbers (see `Meter::run_down`).

use super::dsp::cmath::{c_int, exp, log10, pow, sin, tan};
use std::f64::consts::PI;

const GH: usize = 8001; // steps of 0.01 LU from -70 to +10 LUFS
const GLOW: f64 = -70.0;
const SUBS: usize = 300; // 10 ms pieces in 3 s
const TPT: usize = 24; // taps for each phase of the oversampling filter
pub(crate) const NEG: f64 = -200.0; // nothing at all
const LVB: usize = 200; // the histogram of levels: half-dB steps from -100 to 0 dBFS

#[derive(Clone, Copy, Default)]
struct Biquad {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
}

/// One meter, for two channels. Big (about 200 KB): kept in a Box (`Meter::new`).
pub(crate) struct Meter {
    rate: i32,
    sub_n: i32,
    sub_i: i32,
    os: i32,
    k1: Biquad,
    k2: Biquad,
    kz: [[[f64; 2]; 2]; 2], // the K filter's memory: channel, stage, two values
    acc: [f64; 2],
    sub: [[f64; 2]; SUBS], // mean squares of the last 3 s of pieces
    s_w: i32,
    subs: i64, // pieces since the start
    step: i32,
    hi: [u32; GH], // how many 400 ms blocks and 3 s windows had this loudness
    hs: [u32; GH],
    hie: [f64; GH], // and their energies
    hse: [f64; GH],
    m: f64,
    s: f64,
    m_max: f64,
    s_max: f64,
    h: [f64; 64 * TPT], // the oversampling filter, phases interleaved
    tpbuf: [[f64; TPT]; 2],
    tp_i: i32,
    tp_poll: [f64; 2],
    pk_poll: [f64; 2],
    tp_max: [f64; 2],
    pk_max: [f64; 2],
    clips: [i64; 2],
    overs: [i64; 2],
    vu1: [f64; 2],
    vu2: [f64; 2],
    ppm: [f64; 2],
    ms: [f64; 2],
    a_vu: f64,
    a_ppm: f64,
    ppm_fall: f64,
    a_ms: f64,
    cxy: f64,
    cxx: f64,
    cyy: f64,
    a_c: f64,
    paused: bool,
    frames: i64,
    lv: [[u32; LVB + 2]; 2], // how many samples had each level; then those below -100 dBFS, then those at 0 dBFS or above
}

/// What the meter reads (MeterOut). Levels in dB (NEG, or twice it for amplitudes, when there's nothing).
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct MeterOut {
    pub m: f64,
    pub s: f64,
    pub i: f64,
    pub lra: f64,
    pub m_max: f64,
    pub s_max: f64,
    pub tp: [f64; 2],
    pub tp_max: [f64; 2],
    pub peak: [f64; 2],
    pub peak_max: [f64; 2],
    pub vu: [f64; 2],
    pub ppm: [f64; 2],
    pub rms: [f64; 2],
    pub corr: f64,
    pub balance: f64,
    pub seconds: f64,
    pub clips: [i64; 2],
    pub overs: [i64; 2],
    pub running: bool,
    pub oversampling: i32,
}

impl MeterOut {
    /// The 40 numbers egc_meter gives Python (see audio.py's Meter): the levels, then the counts as doubles, then
    /// zeros.
    pub(crate) fn to_array(&self) -> [f64; 40] {
        let mut v = [0.0; 40];
        let first = [
            self.m, self.s, self.i, self.lra, self.m_max, self.s_max, self.tp[0], self.tp[1], self.tp_max[0],
            self.tp_max[1], self.peak[0], self.peak[1], self.peak_max[0], self.peak_max[1], self.vu[0], self.vu[1],
            self.ppm[0], self.ppm[1], self.rms[0], self.rms[1], self.corr, self.balance, self.seconds,
            self.clips[0] as f64, self.clips[1] as f64, self.overs[0] as f64, self.overs[1] as f64,
        ];
        v[..first.len()].copy_from_slice(&first);
        v
    }
}

fn m_db(x: f64) -> f64 {
    if x > 1e-20 {
        10.0 * log10(x)
    } else {
        NEG
    }
}

fn m_lufs(e: f64) -> f64 {
    if e > 1e-20 {
        -0.691 + 10.0 * log10(e)
    } else {
        NEG
    }
}

fn bessel0(x: f64) -> f64 {
    let (mut s, mut t) = (1.0, 1.0);
    for k in 1..40 {
        let a = x / (2 * k) as f64;
        t *= a * a;
        s += t;
    }
    s
}

#[inline(always)]
fn k_run(b: &Biquad, z: &mut [f64; 2], x: f64) -> f64 {
    let y = b.b0 * x + z[0];
    z[0] = b.b1 * x - b.a1 * y + z[1];
    z[1] = b.b2 * x - b.a2 * y;
    y
}

fn meter_hist(h: &mut [u32; GH], he: &mut [f64; GH], e: f64) {
    let l = m_lufs(e);
    if l <= GLOW {
        return;
    }
    let i = c_int((l - GLOW) * 100.0);
    // (C: i >= GH is the top step; a negative i only comes from an infinite energy, where the C wrote far outside
    // the array: the top step here)
    let i = if i < 0 || i as usize >= GH { GH - 1 } else { i as usize };
    h[i] = h[i].wrapping_add(1);
    he[i] += e;
}

impl Meter {
    /// A meter for this rate, measuring from silence. None if there's no memory for it.
    pub(crate) fn new(rate: i32) -> Option<Box<Meter>> {
        // all zeros is a valid Meter (numbers and arrays of numbers): allocated zeroed, never built on the stack
        let layout = std::alloc::Layout::new::<Meter>();
        let p = unsafe { std::alloc::alloc_zeroed(layout) } as *mut Meter;
        if p.is_null() {
            return None;
        }
        let mut m = unsafe { Box::from_raw(p) };
        m.init(rate);
        Some(m)
    }

    /// The filters and ballistics for a rate, then a reset (meter_init). Keeps `paused`.
    pub(crate) fn init(&mut self, rate: i32) {
        let paused = self.paused;
        // memset(m, 0): every field the C clears, then set below or by reset
        self.k1 = Biquad::default();
        self.k2 = Biquad::default();
        self.h = [0.0; 64 * TPT];
        self.a_vu = 0.0;
        self.a_ppm = 0.0;
        self.ppm_fall = 0.0;
        self.a_ms = 0.0;
        self.a_c = 0.0;
        self.tp_max = [0.0; 2];
        self.pk_max = [0.0; 2];
        self.rate = rate;
        self.paused = paused;
        self.sub_n = rate / 100;
        let rate_f = rate as f64;
        // the K filter: a shelf that lifts what's above 1.5 kHz by 4 dB, then a high-pass at 38 Hz (BS.1770-4, for
        // any rate)
        let (mut f0, g, mut q) = (1681.974450955533, 3.999843853973347, 0.7071752369554196);
        let mut k = tan(PI * f0 / rate_f);
        let vh = pow(10.0, g / 20.0);
        let vb = pow(vh, 0.4996667741545416);
        let mut a0 = 1.0 + k / q + k * k;
        self.k1.b0 = (vh + vb * k / q + k * k) / a0;
        self.k1.b1 = 2.0 * (k * k - vh) / a0;
        self.k1.b2 = (vh - vb * k / q + k * k) / a0;
        self.k1.a1 = 2.0 * (k * k - 1.0) / a0;
        self.k1.a2 = (1.0 - k / q + k * k) / a0;
        f0 = 38.13547087602444;
        q = 0.5003270373238773;
        k = tan(PI * f0 / rate_f);
        a0 = 1.0 + k / q + k * k;
        self.k2.b0 = 1.0;
        self.k2.b1 = -2.0;
        self.k2.b2 = 1.0;
        self.k2.a1 = 2.0 * (k * k - 1.0) / a0;
        self.k2.a2 = (1.0 - k / q + k * k) / a0;
        // true peak: four times as many samples below 96 kHz, twice below 192 kHz (BS.1770-4 annex 2); a
        // Kaiser-windowed sinc
        self.os = if rate < 96000 { 4 } else if rate < 192000 { 2 } else { 1 };
        let os = self.os;
        let n = os * TPT as i32;
        let c = (n - 1) as f64 / 2.0;
        let beta = 8.0;
        let i0 = bessel0(beta);
        for k in 0..n {
            let x = (k as f64 - c) / os as f64;
            let s = if x.abs() < 1e-12 { 1.0 } else { sin(PI * x) / (PI * x) };
            let r = (k as f64 - c) / c;
            let w = bessel0(beta * (1.0 - r * r).max(0.0).sqrt()) / i0;
            self.h[((k % os) * TPT as i32 + k / os) as usize] = s * w;
        }
        // ballistics: VU to 99 % in 300 ms (two equal poles), PPM rises in about 10 ms and falls 24 dB in 2.8 s, the
        // K-System's RMS in 600 ms
        self.a_vu = 1.0 - exp(-1.0 / (0.0452 * rate_f));
        self.a_ppm = 1.0 - exp(-1.0 / (0.0017 * rate_f));
        self.ppm_fall = pow(10.0, -(24.0 / 2.8) / 20.0 / rate_f);
        self.a_ms = 1.0 - exp(-1.0 / (0.13 * rate_f));
        self.a_c = 1.0 - exp(-1.0 / (0.3 * rate_f));
        self.reset();
    }

    /// Back to silence, the same rate (meter_reset).
    pub(crate) fn reset(&mut self) {
        self.kz = [[[0.0; 2]; 2]; 2];
        self.sub = [[0.0; 2]; SUBS];
        self.hi.fill(0);
        self.hs.fill(0);
        self.hie.fill(0.0);
        self.hse.fill(0.0);
        self.tpbuf = [[0.0; TPT]; 2];
        self.acc = [0.0; 2];
        self.sub_i = 0;
        self.s_w = 0;
        self.step = 0;
        self.tp_i = 0;
        self.subs = 0;
        self.frames = 0;
        self.m = NEG;
        self.s = NEG;
        self.m_max = NEG;
        self.s_max = NEG;
        for c in 0..2 {
            self.tp_poll[c] = 0.0;
            self.pk_poll[c] = 0.0;
            self.tp_max[c] = 0.0;
            self.pk_max[c] = 0.0;
            self.clips[c] = 0;
            self.overs[c] = 0;
            self.vu1[c] = 0.0;
            self.vu2[c] = 0.0;
            self.ppm[c] = 0.0;
            self.ms[c] = 0.0;
        }
        self.cxy = 0.0;
        self.cxx = 0.0;
        self.cyy = 0.0;
        self.lv = [[0; LVB + 2]; 2];
    }

    /// A 10 ms piece is full.
    fn piece(&mut self) {
        let w = self.s_w as usize;
        for c in 0..2 {
            self.sub[w][c] = self.acc[c] / self.sub_n as f64;
            self.acc[c] = 0.0;
        }
        self.s_w = (self.s_w + 1) % SUBS as i32;
        self.subs += 1;
        let (mut em, mut es) = (0.0, 0.0);
        let s_w = self.s_w as usize;
        for k in 1..=SUBS {
            let j = (s_w + SUBS - k) % SUBS;
            let v = self.sub[j][0] + self.sub[j][1];
            if k <= 40 {
                em += v;
            }
            es += v;
        }
        em /= 40.0;
        es /= SUBS as f64;
        self.m = m_lufs(em);
        self.s = m_lufs(es);
        if self.subs >= 40 && self.m > self.m_max {
            self.m_max = self.m;
        }
        if self.subs >= SUBS as i64 && self.s > self.s_max {
            self.s_max = self.s;
        }
        self.step += 1;
        if self.step >= 10 {
            // every 100 ms: a gating block, and a short-term value for the range
            self.step = 0;
            if self.subs >= 40 {
                meter_hist(&mut self.hi, &mut self.hie, em);
            }
            if self.subs >= SUBS as i64 {
                meter_hist(&mut self.hs, &mut self.hse, es);
            }
        }
    }

    /// Measures n frames of left and right by turns (buf holds at least 2n numbers).
    pub(crate) fn run(&mut self, buf: &[f64], n: usize, rate: i32) {
        if n == 0 {
            return;
        }
        if self.rate != rate {
            self.init(rate);
        }
        if self.paused {
            return;
        }
        let os = self.os as usize;
        for f in buf[..n * 2].chunks_exact(2) {
            let x = [f[0], f[1]];
            let tp_i = self.tp_i as usize;
            for c in 0..2 {
                let v = x[c];
                let a = v.abs();
                // loudness
                let k = {
                    let [z1, z2] = &mut self.kz[c];
                    let y = k_run(&self.k1, z1, v);
                    k_run(&self.k2, z2, y)
                };
                self.acc[c] += k * k;
                // peaks
                if a > self.pk_poll[c] {
                    self.pk_poll[c] = a;
                }
                if a >= 1.0 {
                    self.clips[c] += 1;
                }
                let mut tp = a;
                if os > 1 {
                    let b = &mut self.tpbuf[c];
                    b[tp_i] = v;
                    for p in 0..os {
                        let h = &self.h[p * TPT..p * TPT + TPT];
                        // the C walks the taps from the newest sample back round the ring: the same sums in the same
                        // order, in two straight runs
                        let (h_new, h_old) = h.split_at(tp_i + 1);
                        let mut y = 0.0;
                        for (hv, bv) in h_new.iter().zip(b[..=tp_i].iter().rev()) {
                            y += hv * bv;
                        }
                        for (hv, bv) in h_old.iter().zip(b[tp_i + 1..].iter().rev()) {
                            y += hv * bv;
                        }
                        let y = y.abs();
                        if y > tp {
                            tp = y;
                        }
                    }
                }
                if tp > self.tp_poll[c] {
                    self.tp_poll[c] = tp;
                }
                let lv = &mut self.lv[c];
                let at = if a >= 1.0 {
                    LVB + 1
                } else if a < 1e-5 {
                    LVB
                } else {
                    let b = c_int((20.0 * log10(a) + 100.0) * 2.0);
                    if b < 0 {
                        0
                    } else if b as usize >= LVB {
                        LVB - 1
                    } else {
                        b as usize
                    }
                };
                lv[at] = lv[at].wrapping_add(1);
                if tp > 1.0 {
                    self.overs[c] += 1;
                }
                // VU (rectified, two poles), PPM (quick up, slow down), the RMS of the K-System
                self.vu1[c] += self.a_vu * (a - self.vu1[c]);
                self.vu2[c] += self.a_vu * (self.vu1[c] - self.vu2[c]);
                if a > self.ppm[c] {
                    self.ppm[c] += self.a_ppm * (a - self.ppm[c]);
                } else {
                    self.ppm[c] *= self.ppm_fall;
                }
                self.ms[c] += self.a_ms * (v * v - self.ms[c]);
            }
            if os > 1 {
                self.tp_i = (self.tp_i + 1) % TPT as i32;
            }
            self.cxy += self.a_c * (x[0] * x[1] - self.cxy);
            self.cxx += self.a_c * (x[0] * x[0] - self.cxx);
            self.cyy += self.a_c * (x[1] * x[1] - self.cyy);
            self.sub_i += 1;
            if self.sub_i >= self.sub_n {
                self.sub_i = 0;
                self.piece();
            }
        }
        self.frames += n as i64;
        self.run_down();
    }

    /// Clears what of the filters' memory has run down below the smallest normal number (2.2e-308).
    ///
    /// In silence after sound the K filter, VU, PPM, RMS and correlation decay towards zero and reach subnormal
    /// numbers, which the processor works with dozens of times slower, for as long as the silence lasts (the meter
    /// then took 4 to 6 times its usual time). The C does the same, but its meter stopped and started again every few
    /// seconds (the idle test's bug, see capture.rs), which hid it. Cleared after each packet, they stay at zero.
    ///
    /// No reading changes: every level, the correlation and the balance read as nothing below 1e-20 or so, a
    /// subnormal K-filter value squared is 0 either way, and once sound comes back (even a float's smallest sample
    /// is 1.4e-45) a remainder of 1e-308 is far below the last bit of anything it's added to.
    fn run_down(&mut self) {
        fn clear(x: &mut f64) {
            if x.abs() < f64::MIN_POSITIVE {
                *x = 0.0;
            }
        }
        for z in self.kz.iter_mut().flatten().flatten() {
            clear(z);
        }
        for c in 0..2 {
            clear(&mut self.vu1[c]);
            clear(&mut self.vu2[c]);
            clear(&mut self.ppm[c]);
            clear(&mut self.ms[c]);
        }
        clear(&mut self.cxy);
        clear(&mut self.cxx);
        clear(&mut self.cyy);
    }

    /// Integrated loudness: blocks above -70 LUFS, then those above 10 LU below their mean (BS.1770-4).
    fn integrated(&self) -> f64 {
        let (mut e, mut n) = (0.0, 0i64);
        for i in 0..GH {
            e += self.hie[i];
            n += self.hi[i] as i64;
        }
        if n == 0 {
            return NEG;
        }
        let gate = m_lufs(e / n as f64) - 10.0;
        let from = c_int(((gate - GLOW) * 100.0).ceil()).max(0) as usize;
        e = 0.0;
        n = 0;
        for i in from.min(GH)..GH {
            e += self.hie[i];
            n += self.hi[i] as i64;
        }
        if n != 0 {
            m_lufs(e / n as f64)
        } else {
            NEG
        }
    }

    /// Loudness range: short-term values above -70 LUFS and above 20 LU below their mean; from the 10th to the 95th
    /// percentile (Tech 3342).
    fn range(&self) -> f64 {
        let (mut e, mut n) = (0.0, 0i64);
        for i in 0..GH {
            e += self.hse[i];
            n += self.hs[i] as i64;
        }
        if n == 0 {
            return 0.0;
        }
        let gate = m_lufs(e / n as f64) - 20.0;
        let from = (c_int(((gate - GLOW) * 100.0).ceil()).max(0) as usize).min(GH);
        n = 0;
        for i in from..GH {
            n += self.hs[i] as i64;
        }
        if n == 0 {
            return 0.0;
        }
        let lo = (0.10 * (n - 1) as f64).floor() as i64;
        let hi = (0.95 * (n - 1) as f64).floor() as i64;
        let mut seen = 0i64;
        let (mut l10, mut l95) = (NEG, NEG);
        for i in from..GH {
            let c = self.hs[i] as i64;
            if c == 0 {
                continue;
            }
            let l = GLOW + (i as f64 + 0.5) / 100.0;
            if l10 == NEG && seen + c > lo {
                l10 = l;
            }
            if seen + c > hi {
                l95 = l;
                break;
            }
            seen += c;
        }
        if l95 > l10 {
            l95 - l10
        } else {
            0.0
        }
    }

    /// What it reads now; the peaks since the last read start again (meter_read).
    pub(crate) fn read(&mut self) -> MeterOut {
        let mut o = MeterOut {
            m: if self.subs != 0 { self.m } else { NEG },
            s: if self.subs != 0 { self.s } else { NEG },
            m_max: self.m_max,
            s_max: self.s_max,
            i: self.integrated(),
            lra: self.range(),
            ..MeterOut::default()
        };
        for c in 0..2 {
            if self.tp_poll[c] > self.tp_max[c] {
                self.tp_max[c] = self.tp_poll[c];
            }
            if self.pk_poll[c] > self.pk_max[c] {
                self.pk_max[c] = self.pk_poll[c];
            }
            o.tp[c] = 2.0 * m_db(self.tp_poll[c]);
            o.peak[c] = 2.0 * m_db(self.pk_poll[c]);
            o.tp_max[c] = 2.0 * m_db(self.tp_max[c]);
            o.peak_max[c] = 2.0 * m_db(self.pk_max[c]);
            o.vu[c] = 2.0 * m_db(self.vu2[c] * 1.1107207345); // a sine reads its RMS
            o.ppm[c] = 2.0 * m_db(self.ppm[c]);
            o.rms[c] = m_db(self.ms[c]);
            o.clips[c] = self.clips[c];
            o.overs[c] = self.overs[c];
            self.tp_poll[c] = 0.0;
            self.pk_poll[c] = 0.0;
        }
        let (mut l, mut r) = (0.0, 0.0);
        for j in 0..SUBS {
            l += self.sub[j][0];
            r += self.sub[j][1];
        }
        o.balance = if l > 1e-12 && r > 1e-12 { 10.0 * log10(r / l) } else { 0.0 };
        o.corr = if self.cxx * self.cyy > 1e-18 { self.cxy / (self.cxx * self.cyy).sqrt() } else { 0.0 };
        o.seconds = if self.rate != 0 { self.frames as f64 / self.rate as f64 } else { 0.0 };
        o.running = !self.paused;
        o.oversampling = self.os;
        o
    }
}
