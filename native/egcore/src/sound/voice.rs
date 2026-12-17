//! AI noise suppression: RNNoise (Xiph's model trained on voices, in Rust: the nnnoiseless crate, BSD-3-Clause), the
//! fx chain's "voice" kind. It takes out what isn't a voice (keyboards, clicks, fans, traffic, breathing) where the
//! "noise" kind only learns steady noise.
//!
//! RNNoise works on 48 kHz sound in blocks of 480 frames (10 ms). Sound at another rate goes there and back through a
//! resampler of its own (below), and so does the dry sound mixed back in by the strength chosen, so the two always
//! line up. A channel each, up to the chain's FX_CH.
//!
//! How late it gives the sound out, in the source's frames, is worked out exactly from the rates (`Plan`): the chain
//! reports it and the feed puts the sound back where it belongs. 959 frames at 48 kHz (20 ms): one block buffered and
//! RNNoise's own block of overlap, less the frame that's taken in before one is given out.

use nnnoiseless::DenoiseState;
use std::collections::VecDeque;

/// RNNoise's block: 480 frames, 10 ms at 48 kHz.
pub(crate) const BLOCK: usize = DenoiseState::FRAME_SIZE;
const RATE: i64 = 48000;
/// Phases a resampler may have at most (L and M of L/M): rates no device uses need more, and get no suppression.
const MOST_PHASES: i64 = 2000;
/// The longest resampling filter made (taps at the in-between rate).
const MOST_TAPS: usize = 400_000;
/// Stop band, dB: aliases and images under the quietest a 16-bit sample holds.
const STOP_DB: f64 = 90.0;
/// The loudest sample taken in (+36 dB over full scale): louder ones are held there, so RNNoise's sums never overflow.
const LOUDEST: f32 = 64.0;
/// RNNoise takes 16-bit numbers held in floats.
const SCALE: f32 = 32768.0;

fn gcd(a: i64, b: i64) -> i64 {
    if b == 0 {
        a
    } else {
        gcd(b, a % b)
    }
}

/// The zeroth modified Bessel function of the first kind (Kaiser's window), by its series.
fn bessel_i0(x: f64) -> f64 {
    let (mut sum, mut term, q) = (1.0f64, 1.0f64, x * x / 4.0);
    for k in 1..200 {
        term *= q / (k as f64 * k as f64);
        sum += term;
        if term < sum * 1e-17 {
            break;
        }
    }
    sum
}

/// A low-pass FIR at the in-between rate, linear phase, n taps, cutoff fc (cycles a sample), Kaiser's window for
/// STOP_DB; its taps add up to 1.
fn design(n: usize, fc: f64) -> Vec<f64> {
    let beta = 0.1102 * (STOP_DB - 8.7);
    let i0b = bessel_i0(beta);
    let mid = (n as f64 - 1.0) / 2.0;
    let mut h: Vec<f64> = (0..n)
        .map(|k| {
            let t = k as f64 - mid;
            let s = if t.abs() < 1e-12 {
                2.0 * fc
            } else {
                (2.0 * std::f64::consts::PI * fc * t).sin() / (std::f64::consts::PI * t)
            };
            let r = if mid > 0.0 { t / mid } else { 0.0 };
            let w = bessel_i0(beta * (1.0 - r * r).max(0.0).sqrt()) / i0b;
            s * w
        })
        .collect();
    let sum: f64 = h.iter().sum();
    if sum.abs() > 1e-12 {
        for v in h.iter_mut() {
            *v /= sum;
        }
    }
    h
}

/// How the sound goes through, worked out once for a rate.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Plan {
    /// up: rate × l / m = 48 kHz (and back: × m / l); 1 and 1 at 48 kHz
    pub l: i64,
    pub m: i64,
    /// the resampling filter's taps (at rate × l), 0 at 48 kHz
    pub taps: usize,
    /// zeros given out first, so a frame always has one to give back however the blocks fall
    pub lead: usize,
    /// how late the sound comes out, in the source's frames
    pub late: i64,
}

impl Plan {
    /// None: a rate this can't take (under 8 kHz, over 768 kHz, or a ratio needing too many phases).
    pub(crate) fn of(rate: i32) -> Option<Plan> {
        let r = rate as i64;
        if !(8000..=768_000).contains(&r) {
            return None;
        }
        let g = gcd(RATE, r);
        let (l, m) = (RATE / g, r / g);
        if l > MOST_PHASES || m > MOST_PHASES {
            return None;
        }
        // the filter: Kaiser's length for a transition from 90 % to 100 % of the lower Nyquist, then made a little
        // longer so the whole delay comes to whole frames of the source: (taps - 1) + 480 m ≡ 0 (mod l)
        let mut taps = 0usize;
        let mut whole = BLOCK as i64 * m; // the delay there and back, at the in-between rate
        if l != 1 || m != 1 {
            let inner = (r * l) as f64;
            let nyq = (r.min(RATE) as f64) / 2.0;
            let dw = 2.0 * std::f64::consts::PI * (0.1 * nyq) / inner;
            let need = ((STOP_DB - 8.0) / (2.285 * dw)).ceil() as i64 + 1;
            let rem = (-(BLOCK as i64) * m).rem_euclid(l); // (taps - 1) mod l
            let mut t1 = need - 1;
            t1 += (rem - t1.rem_euclid(l)).rem_euclid(l);
            taps = (t1 + 1) as usize;
            if taps > MOST_TAPS {
                return None;
            }
            whole += t1; // (taps - 1) / 2 each way
        }
        debug_assert_eq!(whole % l, 0);
        let lead = lead_for(l, m);
        Some(Plan { l, m, taps, lead, late: lead as i64 + whole / l })
    }
}

/// The zeros to give out first: the most frames ever given in before the one that comes out for them is ready,
/// counted as the blocks fall (they repeat every lcm(480, l) frames at 48 kHz; three rounds of that are looked at).
fn lead_for(l: i64, m: i64) -> usize {
    let resampled = l != 1 || m != 1;
    let period48 = BLOCK as i64 / gcd(BLOCK as i64, l) * l;
    let frames = (period48 * m / l) * 3 + 4 * BLOCK as i64 * m / l + 64;
    let mut most = 0i64;
    for n in 0..frames {
        let up = if resampled { ((n + 1) * l + m - 1) / m } else { n + 1 }; // 48 kHz frames made from n + 1
        let made48 = up / BLOCK as i64 * BLOCK as i64; // given out by RNNoise
        let made = if !resampled {
            made48
        } else if made48 == 0 {
            0
        } else {
            (made48 * m + l - 1) / l
        };
        most = most.max(n + 1 - made);
    }
    most.max(0) as usize
}

/// A streaming rational resampler: in at one rate, × up / down out, polyphase.
struct Stream {
    up: i64,
    down: i64,
    /// the taps of each phase, reversed (oldest first), with the stage's gain
    phases: Vec<Box<[f32]>>,
    /// the frames taken in, twice over (k and k + len), so the last few are always in one piece
    hist: Box<[f32]>,
    len: usize,
    at: usize, // where the newest is (0..len)
    n: i64,    // frames taken in
    out: i64,  // frames given out
}

impl Stream {
    fn new(proto: &[f64], up: i64, down: i64, gain: f64) -> Stream {
        let n = proto.len();
        let mut phases = Vec::with_capacity(up as usize);
        let mut most = 1usize;
        for p in 0..up as usize {
            let mut taps: Vec<f32> = (p..n).step_by(up as usize).map(|k| (proto[k] * gain) as f32).collect();
            taps.reverse();
            most = most.max(taps.len());
            phases.push(taps.into_boxed_slice());
        }
        Stream { up, down, phases, hist: vec![0.0; 2 * most].into_boxed_slice(), len: most, at: most - 1, n: 0, out: 0 }
    }

    /// One frame in; each frame it makes goes to `put`.
    #[inline]
    fn push(&mut self, x: f32, mut put: impl FnMut(f32)) {
        self.at += 1;
        if self.at == self.len {
            self.at = 0;
        }
        self.hist[self.at] = x;
        self.hist[self.at + self.len] = x;
        let n = self.n;
        self.n += 1;
        // every output m with floor(m·down / up) == n: the newest frame in is the last it needs
        loop {
            let t = self.out * self.down;
            if t / self.up > n {
                break;
            }
            let phase = (t - n * self.up) as usize;
            let taps = &self.phases[phase];
            let end = self.at + self.len + 1;
            let x = &self.hist[end - taps.len()..end];
            let mut acc = [0.0f32; 4];
            let mut ch = taps.chunks_exact(4).zip(x.chunks_exact(4));
            for (a, b) in &mut ch {
                acc[0] += a[0] * b[0];
                acc[1] += a[1] * b[1];
                acc[2] += a[2] * b[2];
                acc[3] += a[3] * b[3];
            }
            let rest = taps.len() / 4 * 4;
            let mut y = (acc[0] + acc[1]) + (acc[2] + acc[3]);
            for (a, b) in taps[rest..].iter().zip(&x[rest..]) {
                y += a * b;
            }
            put(y);
            self.out += 1;
        }
        // the counts kept small: both move on by whole rounds, which leaves every floor the same
        if self.n >= 1 << 40 {
            let k = self.n / self.down;
            self.n -= k * self.down;
            self.out -= k * self.up;
        }
    }
}

/// One channel's way through.
struct Lane {
    up: Option<Stream>,
    down: Option<Stream>,
    rnn: Box<DenoiseState<'static>>,
    inb: [f32; BLOCK],  // the block filling, ×32768
    prev: [f32; BLOCK], // the block before: the dry sound that lines up with what RNNoise gives out now
    wet: [f32; BLOCK],
    fill: usize,
    done: VecDeque<f32>, // at the source's rate, ready to give out
}

/// The voice filter's state: its plan and a lane for each channel.
pub(crate) struct Voice {
    plan: Plan,
    proto: Vec<f64>,
    lanes: Vec<Lane>,
}

impl Voice {
    /// None: a rate it can't take (the filter then lets the sound through, as noise suppression without memory does).
    pub(crate) fn new(rate: i32) -> Option<Voice> {
        let plan = Plan::of(rate)?;
        let proto = if plan.taps > 0 {
            let r = rate as f64;
            let inner = r * plan.l as f64;
            let nyq = r.min(RATE as f64) / 2.0;
            design(plan.taps, 0.95 * nyq / inner)
        } else {
            Vec::new()
        };
        Some(Voice { plan, proto, lanes: Vec::new() })
    }

    /// How late it gives the sound out, in the source's frames.
    pub(crate) fn late(&self) -> i64 {
        self.plan.late
    }

    fn lane(&self) -> Lane {
        let p = &self.plan;
        let (up, down) = if p.taps > 0 {
            (Some(Stream::new(&self.proto, p.l, p.m, p.l as f64)), Some(Stream::new(&self.proto, p.m, p.l, p.m as f64)))
        } else {
            (None, None)
        };
        let mut done = VecDeque::with_capacity(p.lead + 2 * BLOCK * (p.m as usize).max(1) / (p.l as usize).max(1) + 8);
        done.extend(std::iter::repeat_n(0.0f32, p.lead));
        Lane { up, down, rnn: DenoiseState::new(), inb: [0.0; BLOCK], prev: [0.0; BLOCK], wet: [0.0; BLOCK], fill: 0,
               done }
    }

    /// Runs on x (frames × ch, interleaved), in place, the first nc channels; strength 0…1 (the denoised share).
    pub(crate) fn run(&mut self, x: &mut [f32], ch: usize, nc: usize, strength: f32) {
        while self.lanes.len() < nc {
            let l = self.lane();
            self.lanes.push(l);
        }
        let s = if strength.is_finite() { strength.clamp(0.0, 1.0) } else { 1.0 };
        for (c, lane) in self.lanes.iter_mut().enumerate().take(nc) {
            for v in x[c..].iter_mut().step_by(ch) {
                let got = if v.is_finite() { v.clamp(-LOUDEST, LOUDEST) } else { 0.0 };
                *v = lane.step(got, s);
            }
        }
    }
}

impl Lane {
    #[inline]
    fn step(&mut self, x: f32, s: f32) -> f32 {
        let Lane { up, down, rnn, inb, prev, wet, fill, done } = self;
        let mut block = |y: f32| {
            inb[*fill] = y * SCALE;
            *fill += 1;
            if *fill == BLOCK {
                *fill = 0;
                rnn.process_frame(&mut wet[..], &inb[..]);
                if wet.iter().any(|v| !v.is_finite()) {
                    // never seen, but RNNoise's state would stay broken: it starts again, and the dry sound goes out
                    **rnn = *DenoiseState::new();
                    wet.copy_from_slice(&prev[..]);
                }
                for (w, d) in wet.iter_mut().zip(prev.iter()) {
                    *w = (s * *w + (1.0 - s) * *d) / SCALE;
                }
                prev.copy_from_slice(&inb[..]);
                match down.as_mut() {
                    Some(dn) => {
                        for &w in wet.iter() {
                            dn.push(w, |o| done.push_back(o));
                        }
                    }
                    None => done.extend(wet.iter().copied()),
                }
            }
        };
        match up.as_mut() {
            Some(u) => u.push(x, &mut block),
            None => block(x),
        }
        done.pop_front().unwrap_or(0.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plans() {
        let p = Plan::of(48000).unwrap();
        assert_eq!((p.l, p.m, p.taps, p.lead, p.late), (1, 1, 0, 479, 959));
        for r in [8000, 11025, 16000, 22050, 24000, 32000, 44100, 88200, 96000, 176400, 192000, 384000] {
            let p = Plan::of(r).unwrap();
            assert_eq!(((p.taps as i64 - 1) + BLOCK as i64 * p.m) % p.l, 0, "{r}");
        }
        assert!(Plan::of(7999).is_none());
        assert!(Plan::of(22222).is_none());
    }

    /// The amplitude of a sine of frequency f (cycles a sample) in x, by least squares on sin and cos.
    fn amp(x: &[f32], f: f64) -> f64 {
        let (mut ss, mut cc, mut sc, mut xs, mut xc) = (0.0, 0.0, 0.0, 0.0, 0.0);
        for (i, &v) in x.iter().enumerate() {
            let w = 2.0 * std::f64::consts::PI * f * i as f64;
            let (s, c) = (w.sin(), w.cos());
            ss += s * s;
            cc += c * c;
            sc += s * c;
            xs += v as f64 * s;
            xc += v as f64 * c;
        }
        let det = ss * cc - sc * sc;
        let a = (xs * cc - xc * sc) / det;
        let b = (xc * ss - xs * sc) / det;
        (a * a + b * b).sqrt()
    }

    /// The amplitude at f (cycles a sample) through a 4-term Blackman-Harris window (side lobes 92 dB down), for
    /// small tones beside a big one.
    fn amp_bh(x: &[f32], f: f64) -> f64 {
        let n = x.len() as f64;
        let (mut re, mut im, mut ws) = (0.0, 0.0, 0.0);
        for (i, &v) in x.iter().enumerate() {
            let t = 2.0 * std::f64::consts::PI * i as f64 / (n - 1.0);
            let w = 0.35875 - 0.48829 * t.cos() + 0.14128 * (2.0 * t).cos() - 0.01168 * (3.0 * t).cos();
            let ph = 2.0 * std::f64::consts::PI * f * i as f64;
            re += w * v as f64 * ph.cos();
            im -= w * v as f64 * ph.sin();
            ws += w;
        }
        2.0 * (re * re + im * im).sqrt() / ws
    }

    fn sine(n: usize, f: f64, a: f32) -> Vec<f32> {
        (0..n).map(|i| a * (2.0 * std::f64::consts::PI * f * i as f64).sin() as f32).collect()
    }

    const RATES: [i32; 13] = [8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 384000];

    #[test]
    fn stream_lengths() {
        // as many out as ceil(n × up / down), after any number in, in pieces of any size, over a long run
        for r in RATES {
            let p = Plan::of(r).unwrap();
            if p.taps == 0 {
                continue;
            }
            let v = Voice::new(r).unwrap();
            let mut up = Stream::new(&v.proto, p.l, p.m, p.l as f64);
            let mut got = 0i64;
            let mut n = 0i64;
            for k in 0..20000 {
                up.push(0.0, |_| got += 1);
                n += 1;
                if k % 997 == 0 || k == 19999 {
                    assert_eq!(got, (n * p.l + p.m - 1) / p.m, "rate {r} after {n}");
                }
            }
        }
    }

    #[test]
    fn stream_counts_stay_right_past_renumbering() {
        let v = Voice::new(44100).unwrap();
        let p = &v.plan;
        let mut up = Stream::new(&v.proto, p.l, p.m, p.l as f64);
        up.n = (1 << 40) - 5 * p.m; // just before the counts are made small again
        up.out = (up.n * p.l + p.m - 1) / p.m;
        let (n0, o0) = (up.n, up.out);
        let mut got = 0i64;
        for _ in 0..20 * p.m {
            up.push(0.0, |_| got += 1);
        }
        let n = n0 + 20 * p.m;
        assert_eq!(o0 + got, (n * p.l + p.m - 1) / p.m);
        assert!(up.n < 1 << 40);
    }

    #[test]
    fn dry_is_the_input_late_by_late() {
        // strength 0: what comes out is what went in, `late` frames later, for sound in the pass band (and exactly the
        // same numbers at 48 kHz)
        for r in RATES {
            let mut v = Voice::new(r).unwrap();
            let late = v.late() as usize;
            let rf = r as f64;
            let n = late + r as usize / 2 + 4096;
            let top = rf.min(48000.0) / 2.0 * 0.88;
            for f in [100.0, 1000.0, 5000.0f64.min(top), top] {
                let mut x = sine(n, f / rf, 0.5);
                let src = x.clone();
                v = Voice::new(r).unwrap();
                v.run(&mut x, 1, 1, 0.0);
                let a = &x[late + 2048..];
                let b = &src[2048..n - late];
                let err: f64 = a.iter().zip(b).map(|(p, q)| ((p - q) as f64).powi(2)).sum::<f64>() / a.len() as f64;
                let db = 10.0 * (err / 0.125).log10();
                assert!(db < -70.0, "rate {r} f {f}: {db:.1} dB off");
                if r == 48000 {
                    assert!(a.iter().zip(b).all(|(p, q)| p == q), "48 kHz: not exact");
                }
                // and one frame earlier or later is clearly worse: the delay is the one said
                if r != 48000 && f >= 1000.0 {
                    let a1 = &x[late + 2049..];
                    let e1: f64 = a1.iter().zip(b).map(|(p, q)| ((p - q) as f64).powi(2)).sum::<f64>() / a1.len() as f64;
                    assert!(e1 > err * 10.0, "rate {r} f {f}: one frame later fits as well");
                }
            }
        }
    }

    #[test]
    fn pass_band_flat_and_stop_band_down() {
        for r in RATES {
            let p = Plan::of(r).unwrap();
            if p.taps == 0 {
                continue;
            }
            let rf = r as f64;
            let nyq = rf.min(48000.0) / 2.0;
            let v = Voice::new(r).unwrap();
            // there and back: flat to 0.01 dB up to 90 % of the lower Nyquist
            for k in 1..=18 {
                let f = nyq * 0.9 * k as f64 / 18.0;
                let mut x = sine(r as usize / 4 + v.late() as usize + 2000, f / rf, 0.5);
                let mut w = Voice::new(r).unwrap();
                w.run(&mut x, 1, 1, 0.0);
                let a = amp(&x[v.late() as usize + 2000..], f / rf);
                let db = 20.0 * (a / 0.5).log10();
                assert!(db.abs() < 0.01, "rate {r} {f:.0} Hz: {db:.4} dB");
            }
            // up: images of a tone under the pass band's edge at least 85 dB down at 48 kHz
            if r < 48000 {
                let f = nyq * 0.85;
                let mut up = Stream::new(&v.proto, p.l, p.m, p.l as f64);
                let mut y = Vec::new();
                for s in sine(r as usize / 2, f / rf, 0.5) {
                    up.push(s, |o| y.push(o));
                }
                let y = &y[4000..];
                let main = amp(y, f / 48000.0);
                assert!((20.0 * (main / 0.5).log10()).abs() < 0.01, "rate {r}: up gain");
                for img in [rf - f, rf + f] {
                    if img < 24000.0 {
                        let a = amp_bh(y, img / 48000.0);
                        assert!(20.0 * (a / 0.5).log10() < -85.0, "rate {r}: image at {img:.0} Hz");
                    }
                }
            }
            // down from a rate over 48 kHz: a tone over 24 kHz doesn't fold back
            if r > 48000 {
                let f = 30000.0;
                let mut up = Stream::new(&v.proto, p.l, p.m, p.l as f64);
                let mut y = Vec::new();
                for s in sine(r as usize / 2, f / rf, 0.5) {
                    up.push(s, |o| y.push(o));
                }
                let a = amp_bh(&y[4000..], (48000.0 - f) / 48000.0);
                assert!(20.0 * (a / 0.5).log10() < -85.0, "rate {r}: alias of 30 kHz");
            }
        }
    }

    #[test]
    fn never_nan_or_broken() {
        for r in [16000, 44100, 48000] {
            let mut v = Voice::new(r).unwrap();
            let mut x: Vec<f32> = (0..r as usize).map(|i| match i % 7 {
                0 => f32::NAN,
                1 => f32::INFINITY,
                2 => f32::NEG_INFINITY,
                3 => 1e30,
                4 => -1.0,
                5 => 1.0,
                _ => 0.25,
            }).collect();
            v.run(&mut x, 1, 1, 1.0);
            assert!(x.iter().all(|v| v.is_finite()), "rate {r}");
            // then ordinary sound still comes through, finite
            let mut y = sine(r as usize, 440.0 / r as f64, 0.3);
            v.run(&mut y, 1, 1, 1.0);
            assert!(y.iter().all(|v| v.is_finite() && v.abs() < 70.0));
            // silence in: silence out
            let mut z = vec![0.0f32; r as usize];
            let mut w = Voice::new(r).unwrap();
            w.run(&mut z, 1, 1, 1.0);
            assert!(z.iter().all(|v| v.abs() < 1e-6), "rate {r}: silence");
        }
    }

    #[test]
    fn channels_apart() {
        // stereo: each channel its own; a channel past nc goes through untouched
        let mut v = Voice::new(48000).unwrap();
        let n = 48000;
        let mut x = vec![0.0f32; n * 3];
        for i in 0..n {
            x[i * 3] = 0.5 * (i as f32 * 0.05).sin();
            x[i * 3 + 1] = 0.0;
            x[i * 3 + 2] = 0.7;
        }
        v.run(&mut x, 3, 2, 0.0);
        assert!((0..n).all(|i| x[i * 3 + 1] == 0.0));
        assert!((0..n).all(|i| x[i * 3 + 2] == 0.7));
        assert!((959..n).all(|i| x[i * 3] == 0.5 * ((i - 959) as f32 * 0.05).sin()));
    }
}
