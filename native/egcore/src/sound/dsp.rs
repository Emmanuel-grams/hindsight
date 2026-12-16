//! Sound worked out without any device, ported from egcapture.c (with egana.h, and the part of egmeter.h the analysis
//! needs): a device's samples turned into floats, a take's outline, its analysis (levels, loudness, noise, band, hum),
//! spectra for drawing, and the volume, channel choice, mixing and levels applied to blocks of sound on their way to a
//! recording, every 10 to 20 ms.
//!
//! The numbers are the C's to the bit. Sums run in the same order as there; sines, cosines, tangents, logarithms and
//! exponentials are ports of the very functions the C was linked with (Zig's compiler_rt, which has them from musl);
//! pow and atan2 are taken from Windows' ucrtbase.dll, where the C took them; doubles become integers the way the
//! processor turns them for the C; and where the C compiler worked a value out while compiling, that value is used.
//! Only where the C would read or write out of bounds, or divide by zero (inputs Hindsight never gives), does this
//! do something safe instead.
//!
//! Faster than the C without changing a bit: what doesn't change between blocks (windows, the FFT's twiddles, where
//! each column's lines are) is worked out once, the loops that run on every sample are written for each format, and
//! the analysis's meter keeps only what the analysis reads.

use crate::guard;
use std::f64::consts::PI;
use std::sync::OnceLock;

/// "Nothing at all", in dB (egmeter.h's NEG)
const NEG: f64 = -200.0;

// ------------------------------------------------------------------ the C library's maths

/// The maths functions the C was linked with, so the results are the same to the bit. sin, cos, tan, exp, log and
/// log10 are ports of Zig 0.17's compiler_rt (lib/compiler_rt/*.zig, from musl), which the C's DLL has inside it;
/// pow and atan2 are ucrtbase.dll's own, called where the C called them.
pub(crate) mod cmath {
    use std::ffi::CStr;
    use std::sync::OnceLock;

    /// The top 32 bits of a double.
    #[inline]
    fn hi_word(x: f64) -> u32 {
        (x.to_bits() >> 32) as u32
    }

    /// (int)x as the C compiles it (cvttsd2si): towards zero, and i32::MIN for NaN or anything out of range.
    #[inline]
    pub(crate) fn c_int(x: f64) -> i32 {
        if x > -2147483649.0 && x < 2147483648.0 {
            x as i32
        } else {
            i32::MIN
        }
    }

    /// (LONG64)x as the C compiles it: towards zero, and i64::MIN for NaN or anything out of range.
    #[inline]
    pub(crate) fn c_i64(x: f64) -> i64 {
        if x >= -9223372036854775808.0 && x < 9223372036854775808.0 {
            x as i64
        } else {
            i64::MIN
        }
    }

    /// rint, for |x| below 2^51: adding 1.5 · 2^52 leaves no fraction, so the addition rounds x to a whole number in the
    /// processor's rounding mode (to the nearest, ties to even, unless someone changed it), as lrint does.
    #[inline]
    pub(crate) fn rint_small(x: f64) -> f64 {
        const M: f64 = 6755399441055744.0;
        (x + M) - M
    }

    // ---- sin, cos, tan (compiler_rt trig.zig, rem_pio2.zig, sin.zig, cos.zig, tan.zig)

    fn k_cos(x: f64, y: f64) -> f64 {
        const C1: f64 = 4.16666666666666019037e-02;
        const C2: f64 = -1.38888888888741095749e-03;
        const C3: f64 = 2.48015872894767294178e-05;
        const C4: f64 = -2.75573143513906633035e-07;
        const C5: f64 = 2.08757232129817482790e-09;
        const C6: f64 = -1.13596475577881948265e-11;
        let z = x * x;
        let zs = z * z;
        let r = z * (C1 + z * (C2 + z * C3)) + zs * zs * (C4 + z * (C5 + z * C6));
        let hz = 0.5 * z;
        let w = 1.0 - hz;
        w + (((1.0 - w) - hz) + (z * r - x * y))
    }

    fn k_sin(x: f64, y: f64, iy: bool) -> f64 {
        const S1: f64 = -1.66666666666666324348e-01;
        const S2: f64 = 8.33333333332248946124e-03;
        const S3: f64 = -1.98412698298579493134e-04;
        const S4: f64 = 2.75573137070700676789e-06;
        const S5: f64 = -2.50507602534068634195e-08;
        const S6: f64 = 1.58969099521155010221e-10;
        let z = x * x;
        let w = z * z;
        let r = S2 + z * (S3 + z * S4) + z * w * (S5 + z * S6);
        let v = z * x;
        if !iy {
            x + v * (S1 + z * r)
        } else {
            x - ((z * (0.5 * y - v * r) - y) - v * S1)
        }
    }

    fn k_tan(x: f64, y: f64, odd: bool) -> f64 {
        const T: [f64; 13] = [
            3.33333333333334091986e-01,
            1.33333333333201242699e-01,
            5.39682539762260521377e-02,
            2.18694882948595424599e-02,
            8.86323982359930005737e-03,
            3.59207910759131235356e-03,
            1.45620945432529025516e-03,
            5.88041240820264096874e-04,
            2.46463134818469906812e-04,
            7.81794442939557092300e-05,
            7.14072491382608190305e-05,
            -1.85586374855275456654e-05,
            2.59073051863633712884e-05,
        ];
        const PIO4: f64 = 7.85398163397448278999e-01;
        const PIO4LO: f64 = 3.06161699786838301793e-17;
        let (mut x, mut y) = (x, y);
        let hx = hi_word(x);
        let big = (hx & 0x7fffffff) >= 0x3FE59428; // |x| >= 0.6744
        let mut sign = false;
        if big {
            sign = hx >> 31 != 0;
            if sign {
                x = -x;
                y = -y;
            }
            x = (PIO4 - x) + (PIO4LO - y);
            y = 0.0;
        }
        let z = x * x;
        let w = z * z;
        let r = T[1] + w * (T[3] + w * (T[5] + w * (T[7] + w * (T[9] + w * T[11]))));
        let v = z * (T[2] + w * (T[4] + w * (T[6] + w * (T[8] + w * (T[10] + w * T[12])))));
        let s = z * x;
        let r = y + z * (s * (r + v) + y) + s * T[0];
        let w = x + r;
        if big {
            let s = if odd { -1.0 } else { 1.0 };
            let v = s - 2.0 * (x + (r - w * w / (w + s)));
            return if sign { -v } else { v };
        }
        if !odd {
            return w;
        }
        let w0 = f64::from_bits(w.to_bits() & 0xffffffff00000000);
        let v = r - (w0 - x);
        let a = -1.0 / w;
        let a0 = f64::from_bits(a.to_bits() & 0xffffffff00000000);
        a0 + a * (1.0 + a0 * w0 + a0 * v)
    }

    const TOINT: f64 = 1.5 / f64::EPSILON;
    const PIO4: f64 = 0.785398163397448279; // 0x1.921fb54442d18p-1
    const INVPIO2: f64 = 6.36619772367581382433e-01;
    const PIO2_1: f64 = 1.57079632673412561417e+00;
    const PIO2_1T: f64 = 6.07710050650619224932e-11;
    const PIO2_2: f64 = 6.07710050630396597660e-11;
    const PIO2_2T: f64 = 2.02226624879595063154e-21;
    const PIO2_3: f64 = 2.02226624871116645580e-21;
    const PIO2_3T: f64 = 8.47842766036889956997e-32;

    fn medium(ix: u32, x: f64) -> (i32, f64, f64) {
        let mut f = x * INVPIO2 + TOINT - TOINT; // rint(x / (pi / 2))
        let mut n = f as i32;
        let mut r = x - f * PIO2_1;
        let mut w = f * PIO2_1T;
        if r - w < -PIO4 {
            n -= 1;
            f -= 1.0;
            r = x - f * PIO2_1;
            w = f * PIO2_1T;
        } else if r - w > PIO4 {
            n += 1;
            f += 1.0;
            r = x - f * PIO2_1;
            w = f * PIO2_1T;
        }
        let mut y0 = r - w;
        let mut ey = ((y0.to_bits() >> 52) & 0x7ff) as i32;
        let ex = (ix >> 20) as i32;
        if ex - ey > 16 {
            let t = r;
            w = f * PIO2_2;
            r = t - w;
            w = f * PIO2_2T - ((t - r) - w);
            y0 = r - w;
            ey = ((y0.to_bits() >> 52) & 0x7ff) as i32;
            if ex - ey > 49 {
                let t = r;
                w = f * PIO2_3;
                r = t - w;
                w = f * PIO2_3T - ((t - r) - w);
                y0 = r - w;
            }
        }
        (n, y0, (r - y0) - w)
    }

    /// x less a whole number n of pi/2, as y0 + y1; None past 2^20 · pi/2 (about 1.6 million), where sin, cos and tan
    /// take the libm crate's: musl's code, as zig's is, with its long reduction (__rem_pio2_large), so the same to the
    /// bit (Rust's own f64 methods call the C runtime the build links, which can differ in the last bit). The angles
    /// here stay within a few thousand; the meters' maths reach further.
    fn rem_pio2(x: f64) -> Option<(i32, f64, f64)> {
        let ui = x.to_bits();
        let sign = ui >> 63 != 0;
        let ix = ((ui >> 32) & 0x7fffffff) as u32;
        // a near-multiple k of pi/2, taken off in one go
        let near = |k: f64| -> (f64, f64) {
            if !sign {
                let z = x - k * PIO2_1;
                let y0 = z - k * PIO2_1T;
                (y0, (z - y0) - k * PIO2_1T)
            } else {
                let z = x + k * PIO2_1;
                let y0 = z + k * PIO2_1T;
                (y0, (z - y0) + k * PIO2_1T)
            }
        };
        let s = if sign { -1 } else { 1 };
        if ix <= 0x400f6a7a {
            // |x| ~<= 5pi/4
            if (ix & 0xfffff) == 0x921fb {
                return Some(medium(ix, x));
            }
            let k = if ix <= 0x4002d97c { 1 } else { 2 };
            let (y0, y1) = near(k as f64);
            return Some((s * k, y0, y1));
        }
        if ix <= 0x401c463b {
            // |x| ~<= 9pi/4
            let k = if ix <= 0x4015fdbc { 3 } else { 4 };
            if (k == 3 && ix == 0x4012d97c) || (k == 4 && ix == 0x401921fb) {
                return Some(medium(ix, x));
            }
            let (y0, y1) = near(k as f64);
            return Some((s * k, y0, y1));
        }
        if ix < 0x413921fb {
            return Some(medium(ix, x));
        }
        if ix >= 0x7ff00000 {
            let y0 = x - x;
            return Some((0, y0, y0));
        }
        None
    }

    pub(crate) fn cos(x: f64) -> f64 {
        let ix = hi_word(x) & 0x7fffffff;
        if ix <= 0x3fe921fb {
            if ix < 0x3e46a09e {
                return 1.0;
            }
            return k_cos(x, 0.0);
        }
        if ix >= 0x7ff00000 {
            return x - x;
        }
        match rem_pio2(x) {
            Some((n, y0, y1)) => match n & 3 {
                0 => k_cos(y0, y1),
                1 => -k_sin(y0, y1, true),
                2 => -k_cos(y0, y1),
                _ => k_sin(y0, y1, true),
            },
            None => libm::cos(x),
        }
    }

    pub(crate) fn sin(x: f64) -> f64 {
        let ix = hi_word(x) & 0x7fffffff;
        if ix <= 0x3fe921fb {
            if ix < 0x3e500000 {
                return x;
            }
            return k_sin(x, 0.0, false);
        }
        if ix >= 0x7ff00000 {
            return x - x;
        }
        match rem_pio2(x) {
            Some((n, y0, y1)) => match n & 3 {
                0 => k_sin(y0, y1, true),
                1 => k_cos(y0, y1),
                2 => -k_sin(y0, y1, true),
                _ => -k_cos(y0, y1),
            },
            None => libm::sin(x),
        }
    }

    pub(crate) fn tan(x: f64) -> f64 {
        let ix = hi_word(x) & 0x7fffffff;
        if ix <= 0x3fe921fb {
            if ix < 0x3e400000 {
                return x;
            }
            return k_tan(x, 0.0, false);
        }
        if ix >= 0x7ff00000 {
            return x - x;
        }
        match rem_pio2(x) {
            Some((n, y0, y1)) => k_tan(y0, y1, n & 1 != 0),
            None => libm::tan(x),
        }
    }

    // ---- exp (compiler_rt exp.zig, with std.math.ldexp)

    /// x · 2^n, rounded once (Zig's std.math.ldexp).
    fn ldexp(x: f64, n: i32) -> f64 {
        const MANT: u64 = (1 << 52) - 1;
        let repr = x.to_bits();
        let sign = repr & (1 << 63);
        if !x.is_finite() {
            return x;
        }
        let mut e = ((repr << 1) >> 53) as i32;
        if e == 0 {
            e += 11 - (repr << 1).leading_zeros() as i32;
        }
        if n >= 0 {
            if n > 2046 - e {
                return f64::from_bits(f64::INFINITY.to_bits() | sign);
            } else if e + n <= 0 {
                return f64::from_bits((repr << n) | sign);
            } else if e <= 0 {
                let mut r = ((n + e) as u64) << 52;
                r |= (repr << (1 - e)) & MANT;
                return f64::from_bits(r | sign);
            }
            f64::from_bits(repr + ((n as u64) << 52))
        } else {
            if n <= -e {
                if n < -(52 + e) {
                    return f64::from_bits(sign);
                }
                let shift = (-n).min(-(e + n) + 1) as u32;
                let exact_tie = repr.trailing_zeros() == shift - 1;
                let mut r = repr & MANT;
                r |= ((e > 0) as u64) << 52;
                r >>= shift - 1;
                r = ((r + 1) >> 1) & !(exact_tie as u64);
                return f64::from_bits(r | sign);
            }
            f64::from_bits(repr - (((-n) as u64) << 52))
        }
    }

    pub(crate) fn exp(x: f64) -> f64 {
        const HALF: [f64; 2] = [0.5, -0.5];
        const LN2HI: f64 = 6.93147180369123816490e-01;
        const LN2LO: f64 = 1.90821492927058770002e-10;
        const INVLN2: f64 = 1.44269504088896338700e+00;
        const P1: f64 = 1.66666666666666019037e-01;
        const P2: f64 = -2.77777777770155933842e-03;
        const P3: f64 = 6.61375632143793436117e-05;
        const P4: f64 = -1.65339022054652515390e-06;
        const P5: f64 = 4.13813679705723846039e-08;
        let mut hx = hi_word(x);
        let sign = (hx >> 31) as usize;
        hx &= 0x7FFFFFFF;
        if x.is_nan() {
            return x;
        }
        if hx >= 0x4086232B {
            if x > 709.782712893383973096 {
                return f64::INFINITY;
            }
            if x < -745.13321910194110842 {
                return 0.0;
            }
        }
        let (k, hi, lo, x) = if hx > 0x3FD62E42 {
            let k = if hx > 0x3FF0A2B2 { (INVLN2 * x + HALF[sign]) as i32 } else { 1 - sign as i32 - sign as i32 };
            let dk = k as f64;
            let hi = x - dk * LN2HI;
            let lo = dk * LN2LO;
            (k, hi, lo, hi - lo)
        } else if hx > 0x3E300000 {
            (0, x, 0.0, x)
        } else {
            return 1.0 + x;
        };
        let xx = x * x;
        let c = x - xx * (P1 + xx * (P2 + xx * (P3 + xx * (P4 + xx * P5))));
        let y = 1.0 + (x * c / (2.0 - c) - lo + hi);
        if k == 0 {
            y
        } else {
            ldexp(y, k)
        }
    }

    // ---- log10 (compiler_rt log10.zig) and log (compiler_rt log.zig, musl's table-driven one)

    pub(crate) fn log10(x: f64) -> f64 {
        const IVLN10HI: f64 = 4.34294481878168880939e-01;
        const IVLN10LO: f64 = 2.50829467116452752298e-11;
        const LOG10_2HI: f64 = 3.01029995663611771306e-01;
        const LOG10_2LO: f64 = 3.69423907715893078616e-13;
        const LG1: f64 = 6.666666666666735130e-01;
        const LG2: f64 = 3.999999999940941908e-01;
        const LG3: f64 = 2.857142874366239149e-01;
        const LG4: f64 = 2.222219843214978396e-01;
        const LG5: f64 = 1.818357216161805012e-01;
        const LG6: f64 = 1.531383769920937332e-01;
        const LG7: f64 = 1.479819860511658591e-01;
        let mut x = x;
        let ix = x.to_bits();
        let mut hx = (ix >> 32) as u32;
        let mut k: i32 = 0;
        if hx < 0x00100000 || hx >> 31 != 0 {
            if ix << 1 == 0 {
                return -1.0 / (x * x); // log(±0) = -inf
            }
            if hx >> 31 != 0 {
                return (x - x) / 0.0; // log(-x) = NaN
            }
            k -= 54; // subnormal: scale it up
            x *= 18014398509481984.0; // 0x1p54
            hx = hi_word(x);
        } else if hx >= 0x7FF00000 {
            return x;
        } else if hx == 0x3FF00000 && ix << 32 == 0 {
            return 0.0;
        }
        // x into [sqrt(2) / 2, sqrt(2)]
        hx = hx.wrapping_add(0x3FF00000 - 0x3FE6A09E);
        k += (hx >> 20) as i32 - 0x3FF;
        hx = (hx & 0x000FFFFF) + 0x3FE6A09E;
        // (the low word is the one x came with, even when it was scaled up above: Zig's port does so, unlike musl)
        x = f64::from_bits(((hx as u64) << 32) | (ix & 0xFFFFFFFF));

        let f = x - 1.0;
        let hfsq = 0.5 * f * f;
        let s = f / (2.0 + f);
        let z = s * s;
        let w = z * z;
        let t1 = w * (LG2 + w * (LG4 + w * LG6));
        let t2 = z * (LG1 + w * (LG3 + w * (LG5 + w * LG7)));
        let r = t2 + t1;
        let hi = f64::from_bits((f - hfsq).to_bits() & 0xFFFFFFFF00000000);
        let lo = f - hi - hfsq + s * (hfsq + r);
        let mut val_hi = hi * IVLN10HI;
        let dk = k as f64;
        let y = dk * LOG10_2HI;
        let mut val_lo = dk * LOG10_2LO + (lo + hi) * IVLN10LO + lo * IVLN10HI;
        let ww = y + val_hi;
        val_lo += (y - ww) + val_hi;
        val_hi = ww;
        val_lo + val_hi
    }

    pub(crate) fn log(x: f64) -> f64 {
        const LO: i64 = 0x3FEE000000000000; // 1 - 0x1p-4
        const HI: i64 = 0x3FF1090000000000; // 1 + 0x1.09p-4
        const ONE: i64 = 0x3FF0000000000000;
        let p1 = |i: usize| f64::from_bits(POLY1[i]);
        let p = |i: usize| f64::from_bits(POLY[i]);
        let mut ix = x.to_bits() as i64;
        if (LO..HI).contains(&ix) {
            if ix == ONE {
                return 0.0;
            }
            let r = x - 1.0;
            let r2 = r * r;
            let r3 = r * r2;
            let y = r3
                * (p1(1) + r * p1(2) + r2 * p1(3)
                    + r3 * (p1(4) + r * p1(5) + r2 * p1(6) + r3 * (p1(7) + r * p1(8) + r2 * p1(9) + r3 * p1(10))));
            let mut w = r * 134217728.0; // 0x1p27
            let rhi = r + w - w;
            let rlo = r - rhi;
            w = rhi * rhi * p1(0);
            let hi = r + w;
            let lo = r - hi + w + p1(0) * rlo * (rhi + r);
            return y + lo + hi;
        }
        let top = (ix as u64) >> 48;
        if !(0x0010..0x7ff0).contains(&top) {
            if ix << 1 == 0 {
                return -1.0 / (x * x);
            }
            if ix == f64::INFINITY.to_bits() as i64 {
                return x;
            }
            if top & 0x8000 != 0 || top & 0x7ff0 == 0x7ff0 {
                return (x - x) / 0.0;
            }
            ix = (x * 4503599627370496.0).to_bits() as i64 - (52 << 52); // subnormal: x · 0x1p52
        }
        let tmp = ix.wrapping_sub(0x3fe6000000000000);
        let i = ((tmp >> 45) & 127) as usize;
        let k = tmp >> 52;
        let iz = ix.wrapping_sub(k << 52);
        let invc = f64::from_bits(TAB[i][0]);
        let logc = f64::from_bits(TAB[i][1]);
        let z = f64::from_bits(iz as u64);
        let r = (z - f64::from_bits(TAB2[i][0]) - f64::from_bits(TAB2[i][1])) * invc;
        let kd = k as f64;
        let w = kd * f64::from_bits(0x3fe62e42fefa3800) + logc; // ln 2, high part
        let hi = w + r;
        let lo = w - hi + r + kd * f64::from_bits(0x3d2ef35793c76730); // ln 2, low part
        let r2 = r * r;
        lo + r2 * p(0) + r * r2 * (p(1) + r * p(2) + r2 * (p(3) + r * p(4))) + hi
    }

    // ---- pow and atan2: ucrtbase.dll's, as the C imported them

    type Fn2 = unsafe extern "C" fn(f64, f64) -> f64;

    fn ucrt(name: &CStr) -> Option<Fn2> {
        use windows_sys::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress, LoadLibraryW};
        let dll: Vec<u16> = "ucrtbase.dll".encode_utf16().chain(Some(0)).collect();
        unsafe {
            let mut m = GetModuleHandleW(dll.as_ptr());
            if m.is_null() {
                m = LoadLibraryW(dll.as_ptr());
            }
            if m.is_null() {
                return None;
            }
            GetProcAddress(m, name.as_ptr() as *const u8)
                .map(|f| std::mem::transmute::<unsafe extern "system" fn() -> isize, Fn2>(f))
        }
    }

    /// pow(x, y) from ucrtbase.dll (musl's, should Windows somehow not have it: it may differ in the last bit).
    pub(crate) fn pow(x: f64, y: f64) -> f64 {
        static F: OnceLock<Option<Fn2>> = OnceLock::new();
        match F.get_or_init(|| ucrt(c"pow")) {
            Some(f) => unsafe { f(x, y) },
            None => libm::pow(x, y),
        }
    }

    /// atan2(y, x) from ucrtbase.dll (likewise).
    pub(crate) fn atan2(y: f64, x: f64) -> f64 {
        static F: OnceLock<Option<Fn2>> = OnceLock::new();
        match F.get_or_init(|| ucrt(c"atan2")) {
            Some(f) => unsafe { f(y, x) },
            None => libm::atan2(y, x),
        }
    }

    // log's tables, from compiler_rt log.zig (hex floats there, their bits here)
    const POLY1: [u64; 11] = [0xbfe0000000000000, 0x3fd5555555555577, 0xbfcffffffffffdcb, 0x3fc999999995dd0c, 0xbfc55555556745a7, 0x3fc24924a344de30, 0xbfbfffffa4423d65, 0x3fbc7184282ad6ca, 0xbfb999eb43b068ff, 0x3fb78182f7afd085, 0xbfb5521375d145cd];
    const POLY: [u64; 5] = [0xbfe0000000000001, 0x3fd555555551305b, 0xbfcfffffffeb4590, 0x3fc999b324f10111, 0xbfc55575e506c89f];
    const TAB: [[u64; 2]; 128] = [
        [0x3ff734f0c3e0de9f, 0xbfd7cc7f79e69000],
        [0x3ff713786a2ce91f, 0xbfd76feec20d0000],
        [0x3ff6f26008fab5a0, 0xbfd713e31351e000],
        [0x3ff6d1a61f138c7d, 0xbfd6b85b38287800],
        [0x3ff6b1490bc5b4d1, 0xbfd65d5590807800],
        [0x3ff69147332f0cba, 0xbfd602d076180000],
        [0x3ff6719f18224223, 0xbfd5a8ca86909000],
        [0x3ff6524f99a51ed9, 0xbfd54f4356035000],
        [0x3ff63356aa8f24c4, 0xbfd4f637c36b4000],
        [0x3ff614b36b9ddc14, 0xbfd49da7fda85000],
        [0x3ff5f66452c65c4c, 0xbfd445923989a800],
        [0x3ff5d867b5912c4f, 0xbfd3edf439b0b800],
        [0x3ff5babccb5b90de, 0xbfd396ce448f7000],
        [0x3ff59d61f2d91a78, 0xbfd3401e17bda000],
        [0x3ff5805612465687, 0xbfd2e9e2ef468000],
        [0x3ff56397cee76bd3, 0xbfd2941b3830e000],
        [0x3ff54725e2a77f93, 0xbfd23ec58cda8800],
        [0x3ff52aff42064583, 0xbfd1e9e129279000],
        [0x3ff50f22dbb2bddf, 0xbfd1956d2b48f800],
        [0x3ff4f38f4734ded7, 0xbfd141679ab9f800],
        [0x3ff4d843cfde2840, 0xbfd0edd094ef9800],
        [0x3ff4bd3ec078a3c8, 0xbfd09aa518db1000],
        [0x3ff4a27fc3e0258a, 0xbfd047e65263b800],
        [0x3ff4880524d48434, 0xbfcfeb224586f000],
        [0x3ff46dce1b192d0b, 0xbfcf474a7517b000],
        [0x3ff453d9d3391854, 0xbfcea4443d103000],
        [0x3ff43a2744b4845a, 0xbfce020d44e9b000],
        [0x3ff420b54115f8fb, 0xbfcd60a22977f000],
        [0x3ff40782da3ef4b1, 0xbfccc00104959000],
        [0x3ff3ee8f5d57fe8f, 0xbfcc202956891000],
        [0x3ff3d5d9a00b4ce9, 0xbfcb81178d811000],
        [0x3ff3bd60c010c12b, 0xbfcae2c9ccd3d000],
        [0x3ff3a5242b75dab8, 0xbfca45402e129000],
        [0x3ff38d22cd9fd002, 0xbfc9a877681df000],
        [0x3ff3755bc5847a1c, 0xbfc90c6d69483000],
        [0x3ff35dce49ad36e2, 0xbfc87120a645c000],
        [0x3ff34679984dd440, 0xbfc7d68fb4143000],
        [0x3ff32f5cceffcb24, 0xbfc73cb83c627000],
        [0x3ff3187775a10d49, 0xbfc6a39a9b376000],
        [0x3ff301c8373e3990, 0xbfc60b3154b7a000],
        [0x3ff2eb4ebb95f841, 0xbfc5737d76243000],
        [0x3ff2d50a0219a9d1, 0xbfc4dc7b8fc23000],
        [0x3ff2bef9a8b7fd2a, 0xbfc4462c51d20000],
        [0x3ff2a91c7a0c1bab, 0xbfc3b08abc830000],
        [0x3ff293726014b530, 0xbfc31b996b490000],
        [0x3ff27dfa5757a1f5, 0xbfc2875490a44000],
        [0x3ff268b39b1d3bbf, 0xbfc1f3b9f879a000],
        [0x3ff2539d838ff5bd, 0xbfc160c8252ca000],
        [0x3ff23eb7aac9083b, 0xbfc0ce7f57f72000],
        [0x3ff22a012ba940b6, 0xbfc03cdc49fea000],
        [0x3ff2157996cc4132, 0xbfbf57bdbc4b8000],
        [0x3ff201201dd2fc9b, 0xbfbe370896404000],
        [0x3ff1ecf4494d480b, 0xbfbd17983ef94000],
        [0x3ff1d8f5528f6569, 0xbfbbf9674ed8a000],
        [0x3ff1c52311577e7c, 0xbfbadc79202f6000],
        [0x3ff1b17c74cb26e9, 0xbfb9c0c3e7288000],
        [0x3ff19e010c2c1ab6, 0xbfb8a646b372c000],
        [0x3ff18ab07bb670bd, 0xbfb78d01b3ac0000],
        [0x3ff1778a25efbcb6, 0xbfb674f145380000],
        [0x3ff1648d354c31da, 0xbfb55e0e6d878000],
        [0x3ff151b990275fdd, 0xbfb4485cdea1e000],
        [0x3ff13f0ea432d24c, 0xbfb333d94d6aa000],
        [0x3ff12c8b7210f9da, 0xbfb22079f8c56000],
        [0x3ff11a3028ecb531, 0xbfb10e4698622000],
        [0x3ff107fbda8434af, 0xbfaffa6c6ad20000],
        [0x3ff0f5ee0f4e6bb3, 0xbfadda8d4a774000],
        [0x3ff0e4065d2a9fce, 0xbfabbcece4850000],
        [0x3ff0d244632ca521, 0xbfa9a1894012c000],
        [0x3ff0c0a77ce2981a, 0xbfa788583302c000],
        [0x3ff0af2f83c636d1, 0xbfa5715e67d68000],
        [0x3ff09ddb98a01339, 0xbfa35c8a49658000],
        [0x3ff08cabaf52e7df, 0xbfa149e364154000],
        [0x3ff07b9f2f4e28fb, 0xbf9e72c082eb8000],
        [0x3ff06ab58c358f19, 0xbf9a55f152528000],
        [0x3ff059eea5ecf92c, 0xbf963d62cf818000],
        [0x3ff04949cdd12c90, 0xbf9228fb8caa0000],
        [0x3ff038c6c6f0ada9, 0xbf8c317b20f90000],
        [0x3ff02865137932a9, 0xbf8419355daa0000],
        [0x3ff0182427ea7348, 0xbf781203c2ec0000],
        [0x3ff008040614b195, 0xbf60040979240000],
        [0x3fefe01ff726fa1a, 0x3f6feff384900000],
        [0x3fefa11cc261ea74, 0x3f87dc41353d0000],
        [0x3fef6310b081992e, 0x3f93cea3c4c28000],
        [0x3fef25f63ceeadcd, 0x3f9b9fc114890000],
        [0x3feee9c8039113e7, 0x3fa1b0d8ce110000],
        [0x3feeae8078cbb1ab, 0x3fa58a5bd001c000],
        [0x3fee741aa29d0c9b, 0x3fa95c8340d88000],
        [0x3fee3a91830a99b5, 0x3fad276aef578000],
        [0x3fee01e009609a56, 0x3fb07598e598c000],
        [0x3fedca01e577bb98, 0x3fb253f5e30d2000],
        [0x3fed92f20b7c9103, 0x3fb42edd8b380000],
        [0x3fed5cac66fb5cce, 0x3fb606598757c000],
        [0x3fed272caa5ede9d, 0x3fb7da76356a0000],
        [0x3fecf26e3e6b2ccd, 0x3fb9ab434e1c6000],
        [0x3fecbe6da2a77902, 0x3fbb78c7bb0d6000],
        [0x3fec8b266d37086d, 0x3fbd431332e72000],
        [0x3fec5894bd5d5804, 0x3fbf0a3171de6000],
        [0x3fec26b533bb9f8c, 0x3fc067152b914000],
        [0x3febf583eeece73f, 0x3fc147858292b000],
        [0x3febc4fd75db96c1, 0x3fc2266ecdca3000],
        [0x3feb951e0c864a28, 0x3fc303d7a6c55000],
        [0x3feb65e2c5ef3e2c, 0x3fc3dfc33c331000],
        [0x3feb374867c9888b, 0x3fc4ba366b7a8000],
        [0x3feb094b211d304a, 0x3fc5933928d1f000],
        [0x3feadbe885f2ef7e, 0x3fc66acd2418f000],
        [0x3feaaf1d31603da2, 0x3fc740f8ec669000],
        [0x3fea82e63fd358a7, 0x3fc815c0f51af000],
        [0x3fea5740ef09738b, 0x3fc8e92954f68000],
        [0x3fea2c2a90ab4b27, 0x3fc9bb3602f84000],
        [0x3fea01a01393f2d1, 0x3fca8bed1c2c0000],
        [0x3fe9d79f24db3c1b, 0x3fcb5b515c01d000],
        [0x3fe9ae2505c7b190, 0x3fcc2967ccbcc000],
        [0x3fe9852ef297ce2f, 0x3fccf635d5486000],
        [0x3fe95cbaeea44b75, 0x3fcdc1bd3446c000],
        [0x3fe934c69de74838, 0x3fce8c01b8cfe000],
        [0x3fe90d4f2f6752e6, 0x3fcf5509c0179000],
        [0x3fe8e6528effd79d, 0x3fd00e6c121fb800],
        [0x3fe8bfce9fcc007c, 0x3fd071b80e93d000],
        [0x3fe899c0dabec30e, 0x3fd0d46b9e867000],
        [0x3fe87427aa2317fb, 0x3fd13687334bd000],
        [0x3fe84f00acb39a08, 0x3fd1980d67234800],
        [0x3fe82a49e8653e55, 0x3fd1f8ffe0cc8000],
        [0x3fe8060195f40260, 0x3fd2595fd7636800],
        [0x3fe7e22563e0a329, 0x3fd2b9300914a800],
        [0x3fe7beb377dcb5ad, 0x3fd3187210436000],
        [0x3fe79baa679725c2, 0x3fd377266dec1800],
        [0x3fe77907f2170657, 0x3fd3d54ffbaf3000],
        [0x3fe756cadbd6130c, 0x3fd432eee32fe000],
    ];
    const TAB2: [[u64; 2]; 128] = [
        [0x3fe61000014fb66b, 0x3c7e026c91425b3c],
        [0x3fe63000034db495, 0x3c8dbfea48005d41],
        [0x3fe650000d94d478, 0x3c8e7fa786d6a5b7],
        [0x3fe67000074e6fad, 0x3c61fcea6b54254c],
        [0x3fe68ffffedf0fae, 0xbc7c7e274c590efd],
        [0x3fe6b0000763c5bc, 0xbc8ac16848dcda01],
        [0x3fe6d0001e5cc1f6, 0x3c833f1c9d499311],
        [0x3fe6efffeb05f63e, 0xbc7e80041ae22d53],
        [0x3fe710000e869780, 0x3c7bff6671097952],
        [0x3fe72ffffc67e912, 0x3c8c00e226bd8724],
        [0x3fe74fffdf81116a, 0xbc6e02916ef101d2],
        [0x3fe770000f679c90, 0xbc67fc71cd549c74],
        [0x3fe78ffffa7ec835, 0x3c81bec19ef50483],
        [0x3fe7affffe20c2e6, 0xbc707e1729cc6465],
        [0x3fe7cfffed3fc900, 0xbc808072087b8b1c],
        [0x3fe7efffe9261a76, 0x3c8dc0286d9df9ae],
        [0x3fe81000049ca3e8, 0x3c897fd251e54c33],
        [0x3fe8300017932c8f, 0xbc8afee9b630f381],
        [0x3fe850000633739c, 0x3c89bfbf6b6535bc],
        [0x3fe87000204289c6, 0xbc8bbf65f3117b75],
        [0x3fe88fffebf57904, 0xbc89006ea23dcb57],
        [0x3fe8b00022bc04df, 0xbc7d00df38e04b0a],
        [0x3fe8cfffe50c1b8a, 0xbc88007146ff9f05],
        [0x3fe8effffc918e43, 0x3c83817bd07a7038],
        [0x3fe910001efa5fc7, 0x3c893e9176dfb403],
        [0x3fe9300013467bb9, 0x3c7f804e4b980276],
        [0x3fe94fffe6ee076f, 0xbc8f7ef0d9ff622e],
        [0x3fe96fffde3c12d1, 0xbc7082aa962638ba],
        [0x3fe98ffff4458a0d, 0xbc87801b9164a8ef],
        [0x3fe9afffdd982e3e, 0xbc8740e08a5a9337],
        [0x3fe9cfffed49fb66, 0x3c3fce08c19be000],
        [0x3fe9f00020f19c51, 0xbc8a3faa27885b0a],
        [0x3fea10001145b006, 0x3c74ff489958da56],
        [0x3fea300007bbf6fa, 0x3c8cbeab8a2b6d18],
        [0x3fea500010971d79, 0x3c88fecadd787930],
        [0x3fea70001df52e48, 0xbc8f41763dd8abdb],
        [0x3fea90001c593352, 0xbc8ebf0284c27612],
        [0x3feab0002a4f3e4b, 0xbc69fd043cff3f5f],
        [0x3feacfffd7ae1ed1, 0xbc823ee7129070b4],
        [0x3feaefffee510478, 0x3c6a063ee00edea3],
        [0x3feb0fffdb650d5b, 0x3c5a06c8381f0ab9],
        [0x3feb2ffffeaaca57, 0xbc79011e74233c1d],
        [0x3feb4fffd995badc, 0xbc79ff1068862a9f],
        [0x3feb7000249e659c, 0x3c8aff45d0864f3e],
        [0x3feb8ffff9871640, 0x3c7cfe7796c2c3f9],
        [0x3febafffd204cb4f, 0xbc63ff27eef22bc4],
        [0x3febcfffd2415c45, 0xbc6cffb7ee3bea21],
        [0x3febeffff86309df, 0xbc814103972e0b5c],
        [0x3fec0fffe1b57653, 0x3c8bc16494b76a19],
        [0x3fec2ffff1fa57e3, 0xbc64feef8d30c6ed],
        [0x3fec4fffdcbfe424, 0xbc843f68bcec4775],
        [0x3fec6fffed54b9f7, 0x3c847ea3f053e0ec],
        [0x3fec8fffeb998fd5, 0x3c7383068df992f1],
        [0x3fecb0002125219a, 0xbc68fd8e64180e04],
        [0x3feccfffdd94469c, 0x3c8e7ebe1cc7ea72],
        [0x3fecefffeafdc476, 0x3c8ebe39ad9f88fe],
        [0x3fed1000169af82b, 0x3c757d91a8b95a71],
        [0x3fed30000d0ff71d, 0x3c89c1906970c7da],
        [0x3fed4fffea790fc4, 0xbc580e37c558fe0c],
        [0x3fed70002edc87e5, 0xbc7f80d64dc10f44],
        [0x3fed900021dc82aa, 0xbc747c8f94fd5c5c],
        [0x3fedafffd86b0283, 0x3c8c7f1dc521617e],
        [0x3fedd000296c4739, 0x3c88019eb2ffb153],
        [0x3fedefffe54490f5, 0x3c6e00d2c652cc89],
        [0x3fee0fffcdabf694, 0xbc7f8340202d69d2],
        [0x3fee2fffdb52c8dd, 0x3c7b00c1ca1b0864],
        [0x3fee4ffff24216ef, 0x3c72ffa8b094ab51],
        [0x3fee6fffe88a5e11, 0xbc57f673b1efbe59],
        [0x3fee9000119eff0d, 0xbc84808d5e0bc801],
        [0x3feeafffdfa51744, 0x3c780006d54320b5],
        [0x3feed0001a127fa1, 0xbc5002f860565c92],
        [0x3feef00007babcc4, 0xbc8540445d35e611],
        [0x3fef0ffff57a8d02, 0xbc4ffb3139ef9105],
        [0x3fef30001ee58ac7, 0x3c8a81acf2731155],
        [0x3fef4ffff5823494, 0x3c8a3f41d4d7c743],
        [0x3fef6ffffca94c6b, 0xbc6202f41c987875],
        [0x3fef8fffe1f9c441, 0x3c777dd1f477e74b],
        [0x3fefafffd2e0e37e, 0xbc6f01199a7ca331],
        [0x3fefd0001c77e49e, 0x3c7181ee4bceacb1],
        [0x3fefeffff7e0c331, 0xbc6e05370170875a],
        [0x3ff00ffff465606e, 0xbc8a7ead491c0ada],
        [0x3ff02ffff3867a58, 0xbc977f69c3fcb2e0],
        [0x3ff04ffffdfc0d17, 0x3c97bffe34cb945b],
        [0x3ff0700003cd4d82, 0x3c820083c0e456cb],
        [0x3ff08ffff9f2cbe8, 0xbc6dffdfbe37751a],
        [0x3ff0b000010cda65, 0xbc913f7faee626eb],
        [0x3ff0d00001a4d338, 0x3c807dfa79489ff7],
        [0x3ff0effffadafdfd, 0xbc77040570d66bc0],
        [0x3ff110000bbafd96, 0x3c8e80d4846d0b62],
        [0x3ff12ffffae5f45d, 0x3c9dbffa64fd36ef],
        [0x3ff150000dd59ad9, 0x3c9a0077701250ae],
        [0x3ff170000f21559a, 0x3c8dfdf9e2e3deee],
        [0x3ff18ffffc275426, 0x3c910030dc3b7273],
        [0x3ff1b000123d3c59, 0x3c997f7980030188],
        [0x3ff1cffff8299eb7, 0xbc65f932ab9f8c67],
        [0x3ff1effff48ad400, 0x3c937fbf9da75beb],
        [0x3ff210000c8b86a4, 0x3c9f806b91fd5b22],
        [0x3ff2300003854303, 0x3c93ffc2eb9fbf33],
        [0x3ff24fffffbcf684, 0x3c7601e77e2e2e72],
        [0x3ff26ffff52921d9, 0x3c7ffcbb767f0c61],
        [0x3ff2900014933a3c, 0xbc7202ca3c02412b],
        [0x3ff2b00014556313, 0xbc92808233f21f02],
        [0x3ff2cfffebfe523b, 0xbc88ff7e384fdcf2],
        [0x3ff2f0000bb8ad96, 0xbc85ff51503041c5],
        [0x3ff30ffffb7ae2af, 0xbc810071885e289d],
        [0x3ff32ffffeac5f7f, 0xbc91ff5d3fb7b715],
        [0x3ff350000ca66756, 0x3c957f82228b82bd],
        [0x3ff3700011fbf721, 0x3c8000bac40dd5cc],
        [0x3ff38ffff9592fb9, 0xbc943f9d2db2a751],
        [0x3ff3b00004ddd242, 0x3c857f6b707638e1],
        [0x3ff3cffff5b2c957, 0x3c7a023a10bf1231],
        [0x3ff3efffeab0b418, 0x3c987f6d66b152b0],
        [0x3ff410001532aff4, 0x3c67f8375f198524],
        [0x3ff4300017478b29, 0x3c8301e672dc5143],
        [0x3ff44fffe795b463, 0x3c89ff69b8b2895a],
        [0x3ff46fffe80475e0, 0xbc95c0b19bc2f254],
        [0x3ff48fffef6fc1e7, 0x3c9b4009f23a2a72],
        [0x3ff4afffe5bea704, 0xbc94ffb7bf0d7d45],
        [0x3ff4d000171027de, 0xbc99c06471dc6a3d],
        [0x3ff4f0000ff03ee2, 0x3c977f890b85531c],
        [0x3ff5100012dc4bd1, 0x3c6004657166a436],
        [0x3ff530001605277a, 0xbc96bfcece233209],
        [0x3ff54fffecdb704c, 0xbc8902720505a1d7],
        [0x3ff56fffef5f54a9, 0x3c9bbfe60ec96412],
        [0x3ff5900017e61012, 0x3c887ec581afef90],
        [0x3ff5b00003c93e92, 0xbc9f41080abf0cc0],
        [0x3ff5d0001d4919bc, 0xbc98812afb254729],
        [0x3ff5efffe7b87a89, 0xbc947eb780ed6904],
    ];
}

use cmath::{c_i64, c_int};

/// 20 log10 x: the dB of an amplitude
fn db(x: f64) -> f64 {
    if x > 1e-30 {
        20.0 * cmath::log10(x)
    } else {
        NEG
    }
}

/// 10 log10 p: the dB of a power
fn dbp(p: f64) -> f64 {
    if p > 1e-30 {
        10.0 * cmath::log10(p)
    } else {
        NEG
    }
}

// ------------------------------------------------------------------ FFT

/// The twiddles of every stage for one size, made by the C's own recurrence so they are the same to the bit: stage
/// len's are at len/2 - 1 onwards. Kept for each size up to 65,536 once it has been asked for.
struct Twiddles {
    re: Box<[f64]>,
    im: Box<[f64]>,
}

const TWIDDLE_BITS: usize = 16;
static TWIDDLES: [OnceLock<Twiddles>; TWIDDLE_BITS + 1] = [const { OnceLock::new() }; TWIDDLE_BITS + 1];

/// The twiddles of the stage of length len: (cr, ci) for k = 0..len/2, by rotating (1, 0) through -2 pi / len.
fn stage_twiddles(len: usize, re: &mut Vec<f64>, im: &mut Vec<f64>) {
    let a = -2.0 * PI / len as f64;
    let (wr, wi) = (cmath::cos(a), cmath::sin(a));
    let (mut cr, mut ci) = (1.0f64, 0.0f64);
    for _ in 0..len / 2 {
        re.push(cr);
        im.push(ci);
        let t = cr * wr - ci * wi;
        ci = cr * wi + ci * wr;
        cr = t;
    }
}

fn twiddles(bits: usize) -> &'static Twiddles {
    TWIDDLES[bits].get_or_init(|| {
        let n = 1usize << bits;
        let (mut re, mut im) = (Vec::with_capacity(n), Vec::with_capacity(n));
        let mut len = 2;
        while len <= n {
            stage_twiddles(len, &mut re, &mut im);
            len <<= 1;
        }
        Twiddles { re: re.into_boxed_slice(), im: im.into_boxed_slice() }
    })
}

/// a + b as the processor adds with a first: when both are NaN, a's (made quiet) comes out. The compiler is free to
/// swap the two of a plain +, so where the C's order shows (two NaNs meeting), this keeps it.
#[inline(always)]
fn add_first(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        quiet(a)
    } else {
        a + b
    }
}

/// The FFT of re + i·im in place: egcapture.c's fft(), to the bit (the same butterflies with the same twiddles; the
/// twiddles are kept between calls instead of being made again for every block). The length must be a power of two
/// (0 and 1 leave it as it is), and re and im the same length; anything else is a bug and panics.
///
/// Even which NaN comes out is the C's: when a value is NaN, infinite or big enough to overflow (where NaNs can meet),
/// the additions keep the C's operand order (add_first); otherwise the order can't show and they're left plain.
pub(crate) fn fft(re: &mut [f64], im: &mut [f64]) {
    // (every stage at most multiplies the largest value by 1 + sqrt 2, so below 1e290 nothing reaches infinity)
    let ordinary = re.iter().chain(im.iter()).all(|x| x.abs() < 1e290);
    if ordinary {
        fft_with::<false>(re, im)
    } else {
        fft_with::<true>(re, im)
    }
}

fn fft_with<const EXACT: bool>(re: &mut [f64], im: &mut [f64]) {
    let n = re.len();
    assert!(im.len() == n && (n <= 1 || n.is_power_of_two()), "fft: lengths {} and {}", n, im.len());
    if n <= 1 {
        return;
    }
    // into bit-reversed order
    let mut j = 0usize;
    for i in 1..n {
        let mut bit = n >> 1;
        while j & bit != 0 {
            j ^= bit;
            bit >>= 1;
        }
        j ^= bit;
        if i < j {
            re.swap(i, j);
            im.swap(i, j);
        }
    }
    let bits = n.trailing_zeros() as usize;
    let (mut own_re, mut own_im) = (Vec::new(), Vec::new());
    let mut len = 2;
    while len <= n {
        let half = len / 2;
        let (tr, ti): (&[f64], &[f64]) = if bits <= TWIDDLE_BITS {
            let t = twiddles(bits);
            (&t.re[half - 1..len - 1], &t.im[half - 1..len - 1])
        } else {
            // bigger than any size kept: this stage's twiddles made here
            own_re.clear();
            own_im.clear();
            stage_twiddles(len, &mut own_re, &mut own_im);
            (&own_re, &own_im)
        };
        for (rb, ib) in re.chunks_exact_mut(len).zip(im.chunks_exact_mut(len)) {
            let (rp, rq) = rb.split_at_mut(half);
            let (ip, iq) = ib.split_at_mut(half);
            for k in 0..half {
                let (cr, ci) = (tr[k], ti[k]);
                let xr = rq[k] * cr - iq[k] * ci;
                if EXACT {
                    // the C's order: xi = (re·ci) + (im·cr), then xr + re[p] and xi + im[p]
                    let xi = add_first(rq[k] * ci, iq[k] * cr);
                    rq[k] = rp[k] - xr;
                    iq[k] = ip[k] - xi;
                    rp[k] = add_first(xr, rp[k]);
                    ip[k] = add_first(xi, ip[k]);
                } else {
                    let xi = rq[k] * ci + iq[k] * cr;
                    rq[k] = rp[k] - xr;
                    iq[k] = ip[k] - xi;
                    rp[k] += xr;
                    ip[k] += xi;
                }
            }
        }
        len <<= 1;
    }
}

// ------------------------------------------------------------------ analysis (egana.h)

/// The longest analysis, in frames
pub(crate) const ANA_MAX: i32 = 65536;
/// What a spectrum is of: both channels (their mean power), left, right, the middle, the sides, left and right each
/// (out and out2), or the phase between them (out, with the power of both in out2)
pub(crate) const CH_BOTH: i32 = 0;
pub(crate) const CH_LEFT: i32 = 1;
pub(crate) const CH_RIGHT: i32 = 2;
pub(crate) const CH_MID: i32 = 3;
#[allow(dead_code)]
pub(crate) const CH_SIDE: i32 = 4;
pub(crate) const CH_PAIR: i32 = 5;
pub(crate) const CH_PHASE: i32 = 6;
/// Windows: Hann, Blackman-Harris, flat top (any other number is Hann)
pub(crate) const WIN_HANN: i32 = 0;
pub(crate) const WIN_BH: i32 = 1;
pub(crate) const WIN_FLAT: i32 = 2;

fn ana_window(kind: i32, i: usize, n: usize) -> f64 {
    let x = 2.0 * PI * i as f64 / n as f64;
    match kind {
        WIN_BH => 0.35875 - 0.48829 * cmath::cos(x) + 0.14128 * cmath::cos(2.0 * x) - 0.01168 * cmath::cos(3.0 * x),
        WIN_FLAT => {
            0.21557895 - 0.41663158 * cmath::cos(x) + 0.277263158 * cmath::cos(2.0 * x)
                - 0.083578947 * cmath::cos(3.0 * x)
                + 0.006947368 * cmath::cos(4.0 * x)
        }
        _ => 0.5 - 0.5 * cmath::cos(x),
    }
}

/// The power of one line, and for the pairs that of the right and the cross product of left and right there
#[derive(Clone, Copy, Default)]
struct Bin {
    p: f64,
    q: f64,
    cr: f64,
    ci: f64,
}

/// What a column takes from the spectrum, the same for every block
#[derive(Clone, Copy)]
enum Col {
    /// narrower than a line: between line k and the next, x of the way
    Between { k: i32, x: f64 },
    /// lines from..to, which are all in the spectrum, counted as got (the C's loop can also count lines below 0,
    /// which add nothing, before them)
    Lines { from: usize, to: usize, got: i32 },
}

/// One analysis set up (egana.h's ana_core): the window, where every column's lines are, and room for the spectrum,
/// so that a run of blocks only fills it and does the FFT.
struct Ana {
    n: usize,
    chan: i32,
    reduce: bool,
    window: Vec<f64>,
    scale: f64,
    cols: Vec<Col>,
    re: Vec<f64>,
    im: Vec<f64>,
}

impl Ana {
    /// None where ana_core returns 0 before doing anything.
    #[allow(clippy::too_many_arguments)]
    fn new(n: i32, rate: i32, chan: i32, win: i32, reduce: bool, cols: i32, fmin: f64, fmax: f64) -> Option<Ana> {
        if n < 256 || n > ANA_MAX || (n & (n - 1)) != 0 || cols < 1 || fmin <= 0.0 || fmax <= fmin || rate <= 0 {
            return None;
        }
        let nu = n as usize;
        let mut wsum = 0.0;
        let window: Vec<f64> = (0..nu)
            .map(|i| {
                let w = ana_window(win, i, nu);
                wsum += w;
                w
            })
            .collect();
        let (nf, rf, cf) = (n as f64, rate as f64, cols as f64);
        let span = cmath::log(fmax / fmin);
        let half = (n / 2) as i64;
        let cols = (0..cols)
            .map(|c| {
                let f0 = fmin * cmath::exp(span * c as f64 / cf);
                let f1 = fmin * cmath::exp(span * (c + 1) as f64 / cf);
                let k0 = f0 * nf / rf;
                let k1 = f1 * nf / rf;
                if k1 - k0 < 1.0 {
                    let m = (k0 + k1) / 2.0;
                    let k = c_int(m.floor());
                    Col::Between { k, x: m - k as f64 }
                } else {
                    // the C's "for (k = ceil(k0); k < k1 && k <= n / 2; k++)": the lines it goes through
                    let start = c_int(k0.ceil()) as i64;
                    let stop = if k1.is_nan() {
                        start
                    } else if k1 > (half + 1) as f64 {
                        half + 1
                    } else {
                        (k1.ceil() as i64).min(half + 1)
                    }
                    .max(start);
                    Col::Lines {
                        from: start.max(0).min(stop) as usize,
                        to: stop.max(0) as usize,
                        got: (stop - start) as i32, // the C's int, which wraps if fmax is infinite
                    }
                }
            })
            .collect();
        Some(Ana { n: nu, chan, reduce, window, scale: 2.0 / wsum, cols, re: vec![0.0; nu], im: vec![0.0; nu] })
    }

    fn pair(&self) -> bool {
        self.chan == CH_BOTH || self.chan == CH_PAIR || self.chan == CH_PHASE
    }

    /// Puts n frames in, windowed (left(i) and right(i) give frame i's samples).
    #[inline]
    fn fill(&mut self, left: impl Fn(usize) -> f32, right: impl Fn(usize) -> f32) {
        let pair = self.pair();
        let chan = self.chan;
        for i in 0..self.n {
            let (w, l, r) = (self.window[i], left(i) as f64, right(i) as f64);
            if pair {
                self.re[i] = l * w;
                self.im[i] = r * w;
            } else {
                let v = match chan {
                    CH_LEFT => l,
                    CH_RIGHT => r,
                    CH_MID => (l + r) * 0.5,
                    _ => (l - r) * 0.5,
                };
                self.re[i] = v * w;
                self.im[i] = 0.0;
            }
        }
    }

    /// One line (egana.h's ana_line); the cross product only when it's wanted (the phase).
    #[inline]
    fn line(&self, k: i32, cross: bool) -> Bin {
        let n = self.n;
        let mut o = Bin::default();
        if k < 0 || k as usize > n / 2 {
            return o;
        }
        let k = k as usize;
        let (re, im, scale) = (&self.re, &self.im, self.scale);
        if self.pair() {
            let j = if k != 0 { n - k } else { 0 };
            let lr = (re[k] + re[j]) / 2.0; // left: (X[k] + conj X[n-k]) / 2
            let li = (im[k] - im[j]) / 2.0;
            let rr = (im[k] + im[j]) / 2.0; // right: (X[k] - conj X[n-k]) / 2i
            let ri = (re[j] - re[k]) / 2.0;
            let a = (lr * lr + li * li) * scale * scale;
            let b = (rr * rr + ri * ri) * scale * scale;
            if self.chan == CH_BOTH {
                o.p = (a + b) / 2.0;
            } else {
                o.p = a;
                o.q = b;
            }
            if cross {
                o.cr = lr * rr + li * ri; // left times the conjugate of right
                o.ci = li * rr - lr * ri;
            }
        } else {
            o.p = (re[k] * re[k] + im[k] * im[k]) * scale * scale;
        }
        if k == 0 || k == n / 2 {
            // the sum and the highest line have no mirror
            o.p /= 4.0;
            o.q /= 4.0;
        }
        o
    }

    /// The FFT of what was filled in, and the columns into out (and out2), as ana_core writes them.
    fn run(&mut self, out: &mut [f32], mut out2: Option<&mut [f32]>) {
        fft(&mut self.re, &mut self.im);
        let phase = self.chan == CH_PHASE;
        for (c, col) in self.cols.iter().enumerate() {
            let (mut p, mut q, mut cr, mut ci) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let got;
            match *col {
                Col::Between { k, x } => {
                    let a = self.line(k, phase);
                    let b = self.line(k.wrapping_add(1), phase);
                    p = a.p * (1.0 - x) + b.p * x;
                    q = a.q * (1.0 - x) + b.q * x;
                    cr = a.cr * (1.0 - x) + b.cr * x;
                    ci = a.ci * (1.0 - x) + b.ci * x;
                    got = 1;
                }
                Col::Lines { from, to, got: g } => {
                    for k in from..to {
                        let a = self.line(k as i32, phase);
                        if self.reduce {
                            p += a.p;
                            q += a.q;
                        } else {
                            if a.p > p {
                                p = a.p;
                            }
                            if a.q > q {
                                q = a.q;
                            }
                        }
                        cr += a.cr;
                        ci += a.ci;
                    }
                    got = g;
                    if self.reduce && got != 0 {
                        p /= got as f64;
                        q /= got as f64;
                    }
                }
            }
            if phase {
                out[c] = if got != 0 { (cmath::atan2(ci, cr) * 180.0 / PI) as f32 } else { 0.0 };
                if let Some(o2) = out2.as_deref_mut() {
                    o2[c] = (10.0 * cmath::log10(p + q + 1e-30)) as f32;
                }
            } else {
                out[c] = (10.0 * cmath::log10(p + 1e-30)) as f32;
                if let Some(o2) = out2.as_deref_mut() {
                    o2[c] = (10.0 * cmath::log10(q + 1e-30)) as f32;
                }
            }
        }
    }
}

/// egana.h's ana_core: the spectrum of n frames of lr (left and right by turns), in cols columns evenly spaced in
/// octaves from fmin to fmax, levels of sines in dB, into out (and out2 when given; see CH_*). n is a power of two from
/// 256 to 65,536; false (nothing written) where the C returns 0, or if lr, out or out2 are shorter than that.
#[allow(clippy::too_many_arguments, dead_code)]
pub(crate) fn ana_core(lr: &[f32], n: i32, rate: i32, chan: i32, win: i32, reduce: bool, out: &mut [f32],
                       out2: Option<&mut [f32]>, cols: i32, fmin: f64, fmax: f64) -> bool {
    let Some(mut a) = Ana::new(n, rate, chan, win, reduce, cols, fmin, fmax) else { return false };
    let cu = cols as usize;
    if lr.len() < 2 * a.n || out.len() < cu || out2.as_ref().is_some_and(|o| o.len() < cu) {
        return false;
    }
    a.fill(|i| lr[i * 2], |i| lr[i * 2 + 1]);
    a.run(&mut out[..cu], out2.map(|o| &mut o[..cu]));
    true
}

// ------------------------------------------------------------------ the meter, as the analysis uses it (egmeter.h)

const GH: usize = 8001; // steps of 0.01 LU from -70 to +10 LUFS
const GLOW: f64 = -70.0;
const SUBS: usize = 300; // 10 ms pieces in 3 s
const TPT: usize = 24; // taps for each phase of the oversampling filter

#[derive(Clone, Copy, Default)]
struct Biquad {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
}

#[inline]
fn k_run(b: &Biquad, z: &mut [f64; 2], x: f64) -> f64 {
    let y = b.b0 * x + z[0];
    z[0] = b.b1 * x - b.a1 * y + z[1];
    z[1] = b.b2 * x - b.a2 * y;
    y
}

fn m_lufs(e: f64) -> f64 {
    if e > 1e-20 {
        -0.691 + 10.0 * cmath::log10(e)
    } else {
        NEG
    }
}

fn m_db(x: f64) -> f64 {
    if x > 1e-20 {
        10.0 * cmath::log10(x)
    } else {
        NEG
    }
}

fn bessel0(x: f64) -> f64 {
    let (mut s, mut t) = (1.0f64, 1.0f64);
    for k in 1..40 {
        let h = x / (2 * k) as f64;
        t *= h * h;
        s += t;
    }
    s
}

/// egmeter.h's Meter with only what egc_analyze reads from it: the loudness (momentary's highest, integrated, the
/// range) and the true peak. The rest (VU, PPM, RMS, levels, correlation) doesn't change those, so it isn't kept.
struct Loudness {
    sub_n: i32,
    sub_i: i32,
    os: usize,
    k1: Biquad,
    k2: Biquad,
    kz: [[[f64; 2]; 2]; 2], // the K filter's memory: channel, stage, two values
    acc: [f64; 2],
    sub: [[f64; 2]; SUBS], // mean squares of the last 3 s of pieces
    s_w: usize,
    subs: i64, // pieces since the start
    step: i32,
    hi: Vec<u32>, // how many 400 ms blocks and 3 s windows had this loudness
    hs: Vec<u32>,
    hie: Vec<f64>, // and their energies
    hse: Vec<f64>,
    m_max: f64,
    h: [[f64; 4]; TPT], // the oversampling filter: for each tap, its value in each phase
    d: [[f64; 2 * TPT]; 2], // each channel's last TPT samples, twice over so the newest TPT are always in one run
    tp_i: usize,
    tp_poll: [f64; 2],
}

impl Loudness {
    /// meter_init
    fn new(rate: i32) -> Box<Loudness> {
        let rf = rate as f64;
        // the K filter: a shelf that lifts what's above 1.5 kHz by 4 dB, then a high-pass at 38 Hz (BS.1770-4)
        let (f0, q) = (1681.974450955533, 0.7071752369554196);
        // pow(10, G / 20) with G = 3.999843853973347, and pow(Vh, 0.4996667741545416): the C compiler worked these
        // out while compiling, so its values are used
        let vh = f64::from_bits(0x3ff95b9b16bf11c6);
        let vb = f64::from_bits(0x3ff423b88ee23b99);
        let k = cmath::tan(PI * f0 / rf);
        let a0 = 1.0 + k / q + k * k;
        let k1 = Biquad {
            b0: (vh + vb * k / q + k * k) / a0,
            b1: 2.0 * (k * k - vh) / a0,
            b2: (vh - vb * k / q + k * k) / a0,
            a1: 2.0 * (k * k - 1.0) / a0,
            a2: (1.0 - k / q + k * k) / a0,
        };
        let (f0, q) = (38.13547087602444, 0.5003270373238773);
        let k = cmath::tan(PI * f0 / rf);
        let a0 = 1.0 + k / q + k * k;
        let k2 = Biquad { b0: 1.0, b1: -2.0, b2: 1.0, a1: 2.0 * (k * k - 1.0) / a0, a2: (1.0 - k / q + k * k) / a0 };
        // true peak: four times as many samples below 96 kHz, twice below 192 kHz; a Kaiser-windowed sinc
        let os = if rate < 96000 { 4 } else if rate < 192000 { 2 } else { 1 };
        let big_n = os * TPT;
        let (c, beta) = ((big_n - 1) as f64 / 2.0, 8.0);
        let i0 = bessel0(beta);
        let mut h = [[0.0; 4]; TPT];
        for kk in 0..big_n {
            let x = (kk as f64 - c) / os as f64;
            let s = if x.abs() < 1e-12 { 1.0 } else { cmath::sin(PI * x) / (PI * x) };
            let r = (kk as f64 - c) / c;
            let w = bessel0(beta * (1.0 - r * r).max(0.0).sqrt()) / i0;
            h[kk / os][kk % os] = s * w;
        }
        Box::new(Loudness {
            sub_n: rate / 100,
            sub_i: 0,
            os,
            k1,
            k2,
            kz: [[[0.0; 2]; 2]; 2],
            acc: [0.0; 2],
            sub: [[0.0; 2]; SUBS],
            s_w: 0,
            subs: 0,
            step: 0,
            hi: vec![0; GH],
            hs: vec![0; GH],
            hie: vec![0.0; GH],
            hse: vec![0.0; GH],
            m_max: NEG,
            h,
            d: [[0.0; 2 * TPT]; 2],
            tp_i: 0,
            tp_poll: [0.0; 2],
        })
    }

    /// One channel's sample of a frame: its loudness, and the true peak through the oversampling filter.
    #[inline(always)]
    fn sample<const OS: usize>(&mut self, c: usize, v: f64) {
        let a = v.abs();
        let y = k_run(&self.k1, &mut self.kz[c][0], v);
        let k = k_run(&self.k2, &mut self.kz[c][1], y);
        self.acc[c] += k * k;
        let mut tp = a;
        if OS > 1 {
            let i = self.tp_i;
            let d = &mut self.d[c];
            d[i] = v;
            d[i + TPT] = v;
            let w = &d[i + 1..i + 1 + TPT]; // oldest to newest
            let mut y = [0.0f64; OS];
            for t in 0..TPT {
                let s = w[TPT - 1 - t];
                for (p, yp) in y.iter_mut().enumerate() {
                    *yp += self.h[t][p] * s;
                }
            }
            for yp in y {
                let yp = yp.abs();
                if yp > tp {
                    tp = yp;
                }
            }
        }
        if tp > self.tp_poll[c] {
            self.tp_poll[c] = tp;
        }
    }

    /// meter_run on frames from..to of x (ch channels each): the left, and the right (or silence when there's one
    /// channel: it adds exactly nothing, so it isn't worked through).
    fn run(&mut self, x: &[f32], ch: usize, from: usize, to: usize) {
        match (self.os, ch > 1) {
            (4, true) => self.run_os::<4, true>(x, ch, from, to),
            (4, false) => self.run_os::<4, false>(x, ch, from, to),
            (2, true) => self.run_os::<2, true>(x, ch, from, to),
            (2, false) => self.run_os::<2, false>(x, ch, from, to),
            (_, true) => self.run_os::<1, true>(x, ch, from, to),
            (_, false) => self.run_os::<1, false>(x, ch, from, to),
        }
    }

    fn run_os<const OS: usize, const TWO: bool>(&mut self, x: &[f32], ch: usize, from: usize, to: usize) {
        for f in x[from * ch..to * ch].chunks_exact(ch) {
            self.sample::<OS>(0, f[0] as f64);
            if TWO {
                self.sample::<OS>(1, f[1] as f64);
            }
            if OS > 1 {
                self.tp_i = (self.tp_i + 1) % TPT;
            }
            self.sub_i += 1;
            if self.sub_i >= self.sub_n {
                self.sub_i = 0;
                self.piece();
            }
        }
    }

    /// A 10 ms piece is full (meter_piece).
    fn piece(&mut self) {
        for c in 0..2 {
            self.sub[self.s_w][c] = self.acc[c] / self.sub_n as f64;
            self.acc[c] = 0.0;
        }
        self.s_w = (self.s_w + 1) % SUBS;
        self.subs += 1;
        let sum = |count: usize| -> f64 {
            let mut e = 0.0;
            for k in 1..=count {
                let j = (self.s_w + SUBS - k) % SUBS;
                e += self.sub[j][0] + self.sub[j][1];
            }
            e
        };
        let em = sum(40) / 40.0;
        let m = m_lufs(em);
        if self.subs >= 40 && m > self.m_max {
            self.m_max = m;
        }
        self.step += 1;
        if self.step >= 10 {
            // every 100 ms: a gating block, and a short-term value for the range
            self.step = 0;
            if self.subs >= 40 {
                hist(&mut self.hi, &mut self.hie, em);
            }
            if self.subs >= SUBS as i64 {
                let es = sum(SUBS) / SUBS as f64;
                hist(&mut self.hs, &mut self.hse, es);
            }
        }
    }

    /// Integrated loudness: blocks above -70 LUFS, then those above 10 LU below their mean (BS.1770-4).
    fn integrated(&self) -> f64 {
        let (mut e, mut n) = (0.0f64, 0i64);
        for i in 0..GH {
            e += self.hie[i];
            n += self.hi[i] as i64;
        }
        if n == 0 {
            return NEG;
        }
        let gate = m_lufs(e / n as f64) - 10.0;
        let from = c_int(((gate - GLOW) * 100.0).ceil()).max(0) as usize;
        let (mut e, mut n) = (0.0f64, 0i64);
        for i in from..GH {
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
        let (mut e, mut n) = (0.0f64, 0i64);
        for i in 0..GH {
            e += self.hse[i];
            n += self.hs[i] as i64;
        }
        if n == 0 {
            return 0.0;
        }
        let gate = m_lufs(e / n as f64) - 20.0;
        let from = c_int(((gate - GLOW) * 100.0).ceil()).max(0) as usize;
        let n: i64 = self.hs.iter().skip(from).map(|&v| v as i64).sum();
        if n == 0 {
            return 0.0;
        }
        let lo = c_i64((0.10 * (n - 1) as f64).floor());
        let hi = c_i64((0.95 * (n - 1) as f64).floor());
        let (mut seen, mut l10, mut l95) = (0i64, NEG, NEG);
        for i in from..GH {
            let h = self.hs[i] as i64;
            if h == 0 {
                continue;
            }
            let l = GLOW + (i as f64 + 0.5) / 100.0;
            if l10 == NEG && seen + h > lo {
                l10 = l;
            }
            if seen + h > hi {
                l95 = l;
                break;
            }
            seen += h;
        }
        if l95 > l10 {
            l95 - l10
        } else {
            0.0
        }
    }
}

/// Counts a block's loudness in the histogram (meter_hist). (A block of infinite energy, which only an infinite sample
/// can make, goes in the top step: the C would write far outside the histogram there.)
fn hist(h: &mut [u32], he: &mut [f64], e: f64) {
    let l = m_lufs(e);
    if l <= GLOW {
        return;
    }
    let i = (((l - GLOW) * 100.0) as i32).clamp(0, GH as i32 - 1) as usize;
    h[i] = h[i].wrapping_add(1);
    he[i] += e;
}

// ------------------------------------------------------------------ samples and analysis

/// A sample's bytes, little-endian, as a double, the way the C reads each format: 32-bit float, 16-bit, 24-bit, or
/// (any other size) a 32-bit integer.
#[inline(always)]
fn sample_value(b: [u8; 4], bits: i32, flt: bool) -> f64 {
    if flt {
        f32::from_le_bytes(b) as f64
    } else if bits == 16 {
        i16::from_le_bytes([b[0], b[1]]) as f64
    } else if bits == 24 {
        (i32::from_le_bytes([0, b[0], b[1], b[2]]) >> 8) as f64
    } else {
        i32::from_le_bytes(b) as f64
    }
}

/// How many bytes the C reads for a sample of this format.
fn sample_width(bits: i32, flt: bool) -> usize {
    if flt {
        4
    } else if bits == 16 {
        2
    } else if bits == 24 {
        3
    } else {
        4
    }
}

/// w bytes at off in buf; any that are outside it read as 0 (only formats the C doesn't support get there).
#[inline]
fn read_bytes(buf: &[u8], off: i128, w: usize) -> [u8; 4] {
    let mut b = [0u8; 4];
    for (t, v) in b.iter_mut().enumerate().take(w) {
        let o = off + t as i128;
        if o >= 0 && (o as usize) < buf.len() {
            *v = buf[o as usize];
        }
    }
    b
}

/// The size of a buffer of n items of size bytes, if it can be one.
fn buffer_len(n: i128, size: i128) -> Option<usize> {
    let total = n.checked_mul(size)?;
    if n < 0 || size < 0 || total > isize::MAX as i128 {
        return None;
    }
    Some(total as usize)
}

/// Native samples to floats, every channel, as they are (integers scaled exactly): frames × ch samples of bits bits
/// (flt: 32-bit float) from src into dst.
///
/// # Safety
/// src must hold frames × ch × (bits / 8) bytes and dst room for frames × ch floats.
#[no_mangle]
pub unsafe extern "C" fn egc_to_float(src: *const u8, frames: i64, ch: i32, bits: i32, flt: i32, dst: *mut f32) {
    guard((), || {
        if src.is_null() || dst.is_null() || frames <= 0 || ch <= 0 {
            return;
        }
        let flt = flt != 0;
        let bps = bits / 8;
        let n = frames as i128 * ch as i128;
        let (Some(nu), Some(total)) = (buffer_len(n, 4).map(|b| b / 4), buffer_len(n, bps.max(0) as i128)) else {
            return;
        };
        let dst = std::slice::from_raw_parts_mut(dst, nu);
        let src = std::slice::from_raw_parts(src, total);
        let w = sample_width(bits, flt);
        if flt && bps == 4 {
            // the floats as they are, bit for bit
            std::ptr::copy_nonoverlapping(src.as_ptr(), dst.as_mut_ptr() as *mut u8, total);
        } else if !flt && bits == 16 {
            for (d, s) in dst.iter_mut().zip(src.chunks_exact(2)) {
                *d = (i16::from_le_bytes([s[0], s[1]]) as f64 / 32768.0) as f32;
            }
        } else if !flt && bits == 24 {
            for (d, s) in dst.iter_mut().zip(src.chunks_exact(3)) {
                *d = (((i32::from_le_bytes([0, s[0], s[1], s[2]])) >> 8) as f64 / 8388608.0) as f32;
            }
        } else if !flt && bps == 4 {
            for (d, s) in dst.iter_mut().zip(src.chunks_exact(4)) {
                *d = (i32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64 / 2147483648.0) as f32;
            }
        } else {
            // any other size: each sample's first w bytes, every bps bytes, as the C reads them (within the buffer)
            for (i, d) in dst.iter_mut().enumerate() {
                let b = read_bytes(src, i as i128 * bps as i128, w);
                *d = if flt {
                    f32::from_le_bytes(b)
                } else {
                    let v = sample_value(b, bits, false);
                    let scale = if bits == 16 { 32768.0 } else if bits == 24 { 8388608.0 } else { 2147483648.0 };
                    (v / scale) as f32
                };
            }
        }
    })
}

/// The smallest and the largest of 0 and the samples in s (NaN left out). Kept in 8 lanes so it runs on vectors: each
/// lane only takes a sample strictly below or above what it has, so the lanes' results joined are the same as one
/// pass's, to the bit.
#[inline]
fn min_max(s: &[f32]) -> (f32, f32) {
    let (mut lo, mut hi) = ([0.0f32; 8], [0.0f32; 8]);
    let mut chunks = s.chunks_exact(8);
    for c in &mut chunks {
        for l in 0..8 {
            let v = c[l];
            lo[l] = if v < lo[l] { v } else { lo[l] };
            hi[l] = if v > hi[l] { v } else { hi[l] };
        }
    }
    for &v in chunks.remainder() {
        if v < lo[0] {
            lo[0] = v;
        }
        if v > hi[0] {
            hi[0] = v;
        }
    }
    let (mut a, mut b) = (0.0f32, 0.0f32);
    for l in 0..8 {
        if lo[l] < a {
            a = lo[l];
        }
        if hi[l] > b {
            b = hi[l];
        }
    }
    (a, b)
}

/// The smallest and largest sample in each of cols columns (all channels).
///
/// # Safety
/// x must hold frames × ch floats, mins and maxs room for cols each.
#[no_mangle]
pub unsafe extern "C" fn egc_envelope(x: *const f32, frames: i64, ch: i32, cols: i32, mins: *mut f32, maxs: *mut f32) {
    guard((), || {
        if mins.is_null() || maxs.is_null() || cols <= 0 {
            return;
        }
        let mins = std::slice::from_raw_parts_mut(mins, cols as usize);
        let maxs = std::slice::from_raw_parts_mut(maxs, cols as usize);
        let len = if frames > 0 && ch > 0 { buffer_len(frames as i128 * ch as i128, 4).map(|b| b / 4) } else { None };
        let (Some(len), false) = (len, x.is_null()) else {
            // nothing to read: every column is 0, as the C's are with no frames
            mins.fill(0.0);
            maxs.fill(0.0);
            return;
        };
        let x = std::slice::from_raw_parts(x, len);
        let (f, chu) = (frames as i128, ch as usize);
        for k in 0..cols as usize {
            let a = f * k as i128 / cols as i128;
            let mut b = f * (k as i128 + 1) / cols as i128;
            if b <= a {
                b = a + 1;
            }
            if b > f {
                b = f;
            }
            let (lo, hi) = min_max(&x[a as usize * chu..b as usize * chu]);
            mins[k] = lo;
            maxs[k] = hi;
        }
    })
}

/// The mean power spectrum (dB per line, a sine reads its level) of a mono mix of x's frames a..b, Hann windows half
/// overlapping, into out (n/2 + 1 lines); how many windows (0 if [a, b) is shorter than one).
fn mean_spectrum(x: &[f32], a: i64, b: i64, ch: usize, n: usize, out: &mut [f64]) -> i32 {
    if b - a < n as i64 {
        return 0;
    }
    let (mut re, mut im, mut acc) = (vec![0.0f64; n], vec![0.0f64; n], vec![0.0f64; n / 2 + 1]);
    let mut wsum = 0.0;
    let window: Vec<f64> = (0..n)
        .map(|i| {
            let w = 0.5 - 0.5 * cmath::cos(2.0 * PI * i as f64 / n as f64);
            wsum += w;
            w
        })
        .collect();
    let g = 2.0 / wsum;
    let mut blocks = 0;
    let mut s = a;
    while s + n as i64 <= b {
        let base = s as usize * ch;
        for i in 0..n {
            let mut v = 0.0f64;
            for c in 0..ch {
                v += x[base + i * ch + c] as f64;
            }
            re[i] = v / ch as f64 * window[i];
            im[i] = 0.0;
        }
        fft(&mut re, &mut im);
        for k in 0..=n / 2 {
            acc[k] += (re[k] * re[k] + im[k] * im[k]) * g * g / 2.0;
        }
        blocks += 1;
        if blocks > 4000 {
            break;
        }
        s += (n / 2) as i64;
    }
    for k in 0..=n / 2 {
        out[k] = dbp(acc[k] / (if blocks != 0 { blocks } else { 1 }) as f64);
    }
    blocks
}

/// Is s a whole number (s == floor(s)), quickly: below 2^52 a double with a fraction loses it going to an integer
/// and back; from 2^52 every double is whole. NaN isn't.
#[inline(always)]
fn whole(s: f64) -> bool {
    if s.abs() < 4503599627370496.0 {
        (s as i64) as f64 == s
    } else {
        s == s.floor()
    }
}

/// The whole take's counts (egc_analyze's first pass), over the first C channels.
struct TakeStats {
    pk: [f64; 2],
    sum: [f64; 2],
    sq: [f64; 2],
    clips: i64,
    clip_events: i64,
    zeros: i64,
    nonzero: i64,
    all16: bool,
    all24: bool,
}

fn take_stats<const C: usize>(x: &[f32], ch: usize) -> TakeStats {
    let mut t = TakeStats {
        pk: [0.0; 2],
        sum: [0.0; 2],
        sq: [0.0; 2],
        clips: 0,
        clip_events: 0,
        zeros: 0,
        nonzero: 0,
        all16: true,
        all24: true,
    };
    let mut run = [0i64; 2];
    for f in x.chunks_exact(ch) {
        for c in 0..C {
            let v = f[c] as f64;
            let a = v.abs();
            if a > t.pk[c] {
                t.pk[c] = a;
            }
            t.sum[c] += v;
            t.sq[c] += v * v;
            if a >= 0.99997 {
                t.clips += 1;
                run[c] += 1;
                if run[c] == 3 {
                    t.clip_events += 1;
                }
            } else {
                run[c] = 0;
            }
            if v == 0.0 {
                t.zeros += 1;
            } else {
                t.nonzero += 1;
                if t.all16 && !whole(v * 32768.0) {
                    t.all16 = false;
                }
                if t.all24 && !whole(v * 8388608.0) {
                    t.all24 = false;
                }
            }
        }
    }
    t
}

/// egc_analyze's work on a take of frames × ch floats (frames, ch and rate above 0), into out (64, all 0).
#[allow(clippy::too_many_arguments)]
fn analyze(x: &[f32], frames: i64, ch: usize, rate: i32, q0: f64, q1: f64, t0: f64, t1: f64, out: &mut [f64]) {
    let rf = rate as f64;
    let (mut qa, mut qb, mut ta, mut tb) = (c_i64(q0 * rf), c_i64(q1 * rf), c_i64(t0 * rf), c_i64(t1 * rf));
    if qa < 0 {
        qa = 0;
    }
    if qb > frames {
        qb = frames;
    }
    if ta < 0 {
        ta = 0;
    }
    if tb > frames {
        tb = frames;
    }
    let cc = ch.min(2);
    let ff = frames as f64;
    out[0] = ff / rf;
    // whole take: peaks, DC, clipping, digital silence, resolution
    let t = if cc > 1 { take_stats::<2>(x, ch) } else { take_stats::<1>(x, ch) };
    out[1] = db(if cc > 1 { t.pk[0].max(t.pk[1]) } else { t.pk[0] });
    out[2] = db(t.pk[0]);
    out[3] = db(if cc > 1 { t.pk[1] } else { t.pk[0] });
    out[5] = dbp((t.sq[0] + if cc > 1 { t.sq[1] } else { t.sq[0] }) / 2.0 / ff);
    out[12] = t.clips as f64;
    out[13] = t.clip_events as f64;
    out[14] = t.sum[0] / ff;
    out[15] = (if cc > 1 { t.sum[1] } else { t.sum[0] }) / ff;
    out[23] = if t.nonzero < 1000 {
        0.0
    } else if t.all16 {
        16.0
    } else if t.all24 {
        24.0
    } else {
        32.0
    };
    out[27] = t.zeros as f64 / (ff * cc as f64);
    // loudness and true peak of the talking part, through the meter (mono counts once)
    if tb > ta {
        let (a, b) = (ta as usize, tb as usize);
        let mut m = Loudness::new(rate);
        m.run(x, ch, a, b);
        let tp = [2.0 * m_db(m.tp_poll[0]), 2.0 * m_db(m.tp_poll[1])];
        out[4] = tp[0].max(tp[1]);
        out[6] = m.integrated();
        out[7] = m.m_max;
        out[8] = m.range();
        // talking: RMS per channel, correlation, balance, peak
        let (mut sl, mut sr, mut slr, mut tpk) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
        if cc > 1 {
            for f in x[a * ch..b * ch].chunks_exact(ch) {
                let (l, r) = (f[0] as f64, f[1] as f64);
                sl += l * l;
                sr += r * r;
                slr += l * r;
                if l.abs() > tpk {
                    tpk = l.abs();
                }
                if r.abs() > tpk {
                    tpk = r.abs();
                }
            }
        } else {
            // the right is the left: the same sums
            for f in x[a * ch..b * ch].chunks_exact(ch) {
                let l = f[0] as f64;
                sl += l * l;
                if l.abs() > tpk {
                    tpk = l.abs();
                }
            }
            sr = sl;
            slr = sl;
        }
        let tn = (tb - ta) as f64;
        out[18] = dbp(sl / tn);
        out[19] = dbp(sr / tn);
        out[16] = if sl * sr > 1e-30 { slr / (sl * sr).sqrt() } else { 0.0 };
        out[17] = if sl > 1e-30 && sr > 1e-30 { 10.0 * cmath::log10(sr / sl) } else { 0.0 };
        out[29] = db(tpk);
    }
    // the quiet part: the noise
    let mut noise = NEG;
    if qb > qa {
        let (a, b) = (qa as usize, qb as usize);
        let (mut nl, mut nr, mut npk) = (0.0f64, 0.0f64, 0.0f64);
        for f in x[a * ch..b * ch].chunks_exact(ch) {
            let l = f[0] as f64;
            let r = if cc > 1 { f[1] as f64 } else { l };
            nl += l * l;
            nr += r * r;
            if l.abs() > npk {
                npk = l.abs();
            }
            if r.abs() > npk {
                npk = r.abs();
            }
        }
        let qn = (qb - qa) as f64;
        out[25] = dbp(nl / qn);
        out[26] = dbp(nr / qn);
        noise = dbp((nl + nr) / 2.0 / qn);
        out[9] = noise;
        out[30] = db(npk);
    } else {
        out[9] = NEG;
    }
    // the level while talking, from the loudest windows of 50 ms (speech has pauses)
    if tb > ta {
        let w = (rate / 20) as i64; // (the C divides by it: a rate below 20 is taken as no windows)
        let nw = if w > 0 { (tb - ta) / w } else { 0 };
        if nw > 0 {
            let wu = w as usize;
            let e: Vec<f64> = (0..nw as usize)
                .map(|k| {
                    let from = ta as usize + k * wu;
                    let mut s = 0.0f64;
                    for f in x[from * ch..(from + wu) * ch].chunks_exact(ch) {
                        for &v in &f[..cc] {
                            s += v as f64 * v as f64;
                        }
                    }
                    s / (w as f64 * cc as f64)
                })
                .collect();
            // windows more than 10 dB above the noise count as talking
            let gate = if noise > NEG { cmath::pow(10.0, (noise + 10.0) / 10.0) } else { 1e-9 };
            let (mut s, mut m) = (0.0f64, 0i64);
            for &v in &e {
                if v > gate {
                    s += v;
                    m += 1;
                }
            }
            out[10] = if m != 0 { dbp(s / m as f64) } else { NEG };
            out[28] = m as f64 / nw as f64; // how much of the talking part was talking
        }
        out[11] = if out[10] > NEG && noise > NEG { out[10] - noise } else { 0.0 };
        out[24] = if out[29] > NEG && out[10] > NEG { out[29] - out[10] } else { 0.0 };
    }
    // the band: a cliff of 40 dB or more within a third of an octave means the sound was made at a lower rate
    {
        let n = 8192usize;
        let mut sp = vec![0.0f64; n / 2 + 1];
        let (a, b) = if ta < tb { (ta, tb) } else { (0, frames) };
        if mean_spectrum(x, a, b, ch, n, &mut sp) != 0 {
            let (nyq, nf) = (rf / 2.0, n as f64);
            let half = (n / 2) as i32;
            let mut bw = 0.0;
            let mut fc = 2500.0f64;
            while fc < nyq * 0.8 {
                // 1/24 octave steps
                let b0 = c_int(fc / 1.12 * nf / rf);
                let b1 = c_int(fc * nf / rf);
                let c0 = c_int(fc * 1.12 * nf / rf);
                let c1 = c_int(fc * 1.5 * nf / rf).min(half);
                if b1 > b0 && c1 > c0 {
                    let mut below = 0.0;
                    for &v in &sp[b0 as usize..b1 as usize] {
                        below += v;
                    }
                    below /= (b1 - b0) as f64;
                    let mut above = NEG;
                    for &v in &sp[c0 as usize..c1 as usize] {
                        if v > above {
                            above = v;
                        }
                    }
                    if below - above >= 40.0 && below > -140.0 {
                        bw = fc;
                        break;
                    }
                }
                fc *= 1.0293;
            }
            out[20] = bw;
        }
    }
    // hum: a line at 50 or 60 Hz (or their harmonics) standing out of the quiet part
    if qb > qa && qb - qa >= 16384 {
        let n = 16384usize;
        let mut sp = vec![0.0f64; n / 2 + 1];
        if mean_spectrum(x, qa, qb, ch, n, &mut sp) != 0 {
            let nf = n as f64;
            // (lines past the spectrum, which only a rate far from any real one asks for, are left out: the C reads
            // outside it there)
            let line = |j: i32| -> Option<f64> { if j >= 0 { sp.get(j as usize).copied() } else { None } };
            let (mut best, mut best_f, mut best_l) = (0.0f64, 0.0f64, NEG);
            for base in [50, 60] {
                for hmn in 1..=3 {
                    let f = (base * hmn) as f64;
                    let k = c_int(f * nf / rf + 0.5);
                    let mut peak = NEG;
                    for j in k.wrapping_sub(1)..=k.wrapping_add(1) {
                        if let Some(v) = line(j) {
                            if v > peak {
                                peak = v;
                            }
                        }
                    }
                    // the neighbourhood: 10 to 25 Hz away on both sides
                    let (mut s, mut m) = (0.0f64, 0i32);
                    for j in c_int((f - 25.0) * nf / rf)..=c_int((f + 25.0) * nf / rf) {
                        let d = (j as f64 * rf / nf - f).abs();
                        if d >= 10.0 && j > 0 {
                            if let Some(v) = line(j) {
                                s += v;
                                m += 1;
                            }
                        }
                    }
                    let prom = if m != 0 { peak - s / m as f64 } else { 0.0 };
                    if prom > best {
                        best = prom;
                        best_f = base as f64;
                        best_l = peak;
                    }
                }
            }
            if best >= 12.0 && best_l > -110.0 {
                out[21] = best_f;
                out[22] = best;
            }
        }
    }
}

/// Analysis of a take: x is frames of ch floats at rate. The quiet part is [q0, q1) seconds, the talking part
/// [t0, t1). out (64 doubles), see audio.py's Analysis. 1, or 0 when there's nothing to analyse.
///
/// # Safety
/// x must hold frames × ch floats, out room for 64 doubles.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn egc_analyze(x: *const f32, frames: i64, ch: i32, rate: i32, q0: f64, q1: f64, t0: f64, t1: f64,
                                     out: *mut f64) -> i32 {
    if out.is_null() {
        return 0;
    }
    guard(0, || {
        let out = std::slice::from_raw_parts_mut(out, 64);
        out.fill(0.0);
        if x.is_null() || frames <= 0 || ch <= 0 || rate <= 0 {
            return 0;
        }
        let Some(len) = buffer_len(frames as i128 * ch as i128, 4).map(|b| b / 4) else { return 0 };
        let x = std::slice::from_raw_parts(x, len);
        analyze(x, frames, ch as usize, rate, q0, q1, t0, t1, out);
        1
    })
}

/// A spectrum of [a, b) seconds for drawing: cols columns from fmin to fmax, the mean of half-overlapping windows of
/// n frames, dBFS of sines. How many windows went in (0: none, and out is -200 throughout, or untouched when cols is
/// below 1 or [a, b) is shorter than a window).
///
/// # Safety
/// x must hold frames × ch floats, out room for cols floats.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn egc_spectrum_of(x: *const f32, frames: i64, ch: i32, rate: i32, a: f64, b: f64, n: i32,
                                         out: *mut f32, cols: i32, fmin: f64, fmax: f64) -> i32 {
    guard(0, || {
        let rf = rate as f64;
        let mut fa = c_i64(a * rf);
        let mut fb = c_i64(b * rf);
        if fa < 0 {
            fa = 0;
        }
        if fb > frames {
            fb = frames;
        }
        if fb.wrapping_sub(fa) < n as i64 || n < 256 || n > ANA_MAX {
            return 0;
        }
        if cols <= 0 || out.is_null() {
            return 0;
        }
        let cu = cols as usize;
        let out = std::slice::from_raw_parts_mut(out, cu);
        let len = if ch > 0 && !x.is_null() { buffer_len(frames as i128 * ch as i128, 4).map(|b| b / 4) } else { None };
        let ana = Ana::new(n, rate, CH_BOTH, WIN_HANN, true, cols, fmin, fmax);
        let (Some(mut ana), Some(len)) = (ana, len) else {
            out.fill(-200.0);
            return 0;
        };
        let x = std::slice::from_raw_parts(x, len);
        let (chu, nu) = (ch as usize, n as usize);
        let mut acc = vec![0.0f64; cu];
        let mut col = vec![0.0f32; cu];
        let mut blocks = 0;
        let mut s = fa;
        while s + n as i64 <= fb && blocks < 2000 {
            let base = s as usize * chu;
            let block = &x[base..base + nu * chu];
            if chu > 1 {
                ana.fill(|i| block[i * chu], |i| block[i * chu + 1]);
            } else {
                ana.fill(|i| block[i], |i| block[i]);
            }
            ana.run(&mut col, None);
            for k in 0..cu {
                acc[k] += cmath::pow(10.0, (col[k] / 10.0) as f64);
            }
            blocks += 1;
            s += (n / 2) as i64;
        }
        for k in 0..cu {
            out[k] = if blocks != 0 { (10.0 * cmath::log10(acc[k] / blocks as f64 + 1e-30)) as f32 } else { -200.0 };
        }
        blocks
    })
}

// ------------------------------------------------------------------ on the way to a recording

/// A 16-bit sample of x, kept in range (lrint for what's in it)
#[inline(always)]
fn to_i16(x: f64) -> i16 {
    (if x > 32767.0 {
        32767
    } else if x < -32768.0 {
        -32768
    } else {
        cmath::rint_small(x) as i32
    }) as i16
}

/// A 24-bit sample of x, kept in range
#[inline(always)]
fn to_i24(x: f64) -> i32 {
    if x > 8388607.0 {
        8388607
    } else if x < -8388608.0 {
        -8388608
    } else {
        cmath::rint_small(x) as i32
    }
}

/// A 32-bit sample of x, kept in range
#[inline(always)]
fn to_i32(x: f64) -> i32 {
    if x > 2147483647.0 {
        2147483647
    } else if x < -2147483648.0 {
        i32::MIN
    } else {
        cmath::rint_small(x) as i32
    }
}

/// x in the format, as bytes (only the first sample_width of them count)
#[inline(always)]
fn sample_bytes(x: f64, bits: i32, flt: bool) -> [u8; 4] {
    if flt {
        (x as f32).to_le_bytes()
    } else if bits == 16 {
        let b = to_i16(x).to_le_bytes();
        [b[0], b[1], 0, 0]
    } else if bits == 24 {
        to_i24(x).to_le_bytes()
    } else {
        to_i32(x).to_le_bytes()
    }
}

/// x × gain as the C multiplies a sample when no channel is chosen: x first, so when both are NaN it is x's that
/// comes out, made quiet as the processor does (the compiler may skip the widening that would do it, so it's done here).
#[inline(always)]
fn mul_sample_first(x: f64, gain: f64) -> f64 {
    if x.is_nan() {
        quiet(x)
    } else {
        x * gain
    }
}

/// A NaN as the processor passes one on: with its quiet bit set.
#[inline(always)]
fn quiet(x: f64) -> f64 {
    f64::from_bits(x.to_bits() | 1 << 51)
}

/// gain × x as the C multiplies a chosen channel's sample: gain first, so a NaN gain (made quiet) is what comes out.
#[inline(always)]
fn mul_gain_first(gain: f64, x: f64) -> f64 {
    if gain.is_nan() {
        quiet(gain)
    } else {
        x * gain
    }
}

/// egc_process for samples of SIZE bytes, each frame exactly ch of them: the formats Hindsight records.
#[inline(always)]
fn process_frames<const SIZE: usize>(buf: &mut [u8], ch: usize, from: usize, gain: f64, chan: i32,
                                     read: impl Fn(&[u8]) -> f64, write: impl Fn(&mut [u8], f64)) {
    if chan == 0 {
        for s in buf.chunks_exact_mut(SIZE) {
            let x = mul_sample_first(read(s), gain);
            write(s, x);
        }
    } else {
        // every channel takes the left's (or the right's) sample
        for f in buf.chunks_exact_mut(SIZE * ch) {
            let x = mul_gain_first(gain, read(&f[from * SIZE..from * SIZE + SIZE]));
            for s in f.chunks_exact_mut(SIZE) {
                write(s, x);
            }
        }
    }
}

/// In place, in the device's own format: the volume (1 = as it is), and which channel the others take (0 as they are,
/// 1 every channel takes the left, 2 every channel takes the right). Integers are kept in range.
///
/// # Safety
/// buf must hold frames × ch × (bits / 8) bytes.
#[no_mangle]
pub unsafe extern "C" fn egc_process(buf: *mut u8, frames: i32, ch: i32, bits: i32, flt: i32, gain: f64, chan: i32) {
    if gain == 1.0 && chan == 0 {
        return;
    }
    guard((), || {
        let bps = bits / 8;
        if buf.is_null() || frames <= 0 || ch <= 0 || bps <= 0 {
            return; // nothing in the buffer the C would touch
        }
        let flt = flt != 0;
        let Some(total) = buffer_len(frames as i128 * ch as i128, bps as i128) else { return };
        let buf = std::slice::from_raw_parts_mut(buf, total);
        let chu = ch as usize;
        let from = if chan == 2 && ch > 1 { 1 } else { 0 };
        let w = sample_width(bits, flt);
        if flt && bps == 4 {
            process_frames::<4>(buf, chu, from, gain, chan, |s| f32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64,
                                |s, x| s.copy_from_slice(&(x as f32).to_le_bytes()));
        } else if !flt && bits == 16 {
            process_frames::<2>(buf, chu, from, gain, chan, |s| i16::from_le_bytes([s[0], s[1]]) as f64,
                                |s, x| s.copy_from_slice(&to_i16(x).to_le_bytes()));
        } else if !flt && bits == 24 {
            process_frames::<3>(buf, chu, from, gain, chan, |s| (i32::from_le_bytes([0, s[0], s[1], s[2]]) >> 8) as f64,
                                |s, x| s.copy_from_slice(&to_i24(x).to_le_bytes()[..3]));
        } else if !flt && bps == 4 {
            process_frames::<4>(buf, chu, from, gain, chan, |s| i32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64,
                                |s, x| s.copy_from_slice(&to_i32(x).to_le_bytes()));
        } else {
            // any other size: the C's steps one by one, reading and writing only inside the buffer
            let (bpsi, chi) = (bps as i128, ch as i128);
            let len = buf.len();
            for i in 0..frames as i128 {
                let f = i * bpsi * chi;
                let mut src = 0.0;
                for c in 0..chi {
                    let s = f + c * bpsi;
                    if chan != 0 && c == 0 {
                        src = sample_value(read_bytes(buf, f + from as i128 * bpsi, w), bits, flt);
                    }
                    let x = if chan != 0 {
                        mul_gain_first(gain, src)
                    } else {
                        mul_sample_first(sample_value(read_bytes(buf, s, w), bits, flt), gain)
                    };
                    for (t, v) in sample_bytes(x, bits, flt).iter().enumerate().take(w) {
                        let o = s + t as i128;
                        if o >= 0 && (o as usize) < len {
                            buf[o as usize] = *v;
                        }
                    }
                }
            }
        }
    })
}

// ------------------------------------------------------------------ programs' sound mixed (Python's AppMix)

/// dst + src × g as the C works it out: (src × g) + dst, the first operand first each time, so that when two NaNs meet
/// the same one comes out as there (a signalling NaN in src comes out quiet, as from the processor).
#[inline(always)]
fn mix_one(d: f32, s: f32, g: f32) -> f32 {
    let p = if s.is_nan() { f32::from_bits(s.to_bits() | 1 << 22) } else { s * g };
    if p.is_nan() {
        p
    } else {
        p + d
    }
}

/// dst += src × gain, n floats.
///
/// # Safety
/// dst and src must hold n floats each.
#[no_mangle]
pub unsafe extern "C" fn egc_mix_add(dst: *mut f32, src: *const f32, n: i32, gain: f64) {
    guard((), || {
        if dst.is_null() || src.is_null() || n <= 0 {
            return;
        }
        let g = gain as f32;
        let nu = n as usize;
        let (d0, s0) = (dst as usize, src as usize);
        if d0 < s0 + nu * 4 && s0 < d0 + nu * 4 {
            // they overlap: one at a time, as the C goes
            for i in 0..nu {
                *dst.add(i) = mix_one(*dst.add(i), *src.add(i), g);
            }
            return;
        }
        let dst = std::slice::from_raw_parts_mut(dst, nu);
        let src = std::slice::from_raw_parts(src, nu);
        let done = mix_fast(dst, src, g);
        for (d, s) in dst[done..].iter_mut().zip(&src[done..]) {
            *d = mix_one(*d, *s, g);
        }
    })
}

/// egc_mix_add's work 16 floats at a time, four side by side as the C's own loop goes; returns how many it did.
/// The two instructions are written out so the operands are in the C's order ((src × g) + dst, the first one first)
/// and the processor keeps the same NaN as there when two meet; the compiler would be free to swap them.
#[cfg(target_arch = "x86_64")]
fn mix_fast(dst: &mut [f32], src: &[f32], g: f32) -> usize {
    use std::arch::asm;
    use std::arch::x86_64::*;
    let n = dst.len().min(src.len()) / 16 * 16;
    // SAFETY: SSE is part of every x86-64 processor, and every load and store is within the first n floats of each.
    unsafe {
        let gv = _mm_set1_ps(g);
        let (d, s) = (dst.as_mut_ptr(), src.as_ptr());
        let mut i = 0;
        while i < n {
            let (mut r0, mut r1, mut r2, mut r3) =
                (_mm_loadu_ps(s.add(i)), _mm_loadu_ps(s.add(i + 4)), _mm_loadu_ps(s.add(i + 8)), _mm_loadu_ps(s.add(i + 12)));
            let (d0, d1, d2, d3) =
                (_mm_loadu_ps(d.add(i)), _mm_loadu_ps(d.add(i + 4)), _mm_loadu_ps(d.add(i + 8)), _mm_loadu_ps(d.add(i + 12)));
            asm!(
                "mulps {r0}, {g}", "mulps {r1}, {g}", "mulps {r2}, {g}", "mulps {r3}, {g}",
                "addps {r0}, {d0}", "addps {r1}, {d1}", "addps {r2}, {d2}", "addps {r3}, {d3}",
                r0 = inout(xmm_reg) r0, r1 = inout(xmm_reg) r1, r2 = inout(xmm_reg) r2, r3 = inout(xmm_reg) r3,
                g = in(xmm_reg) gv,
                d0 = in(xmm_reg) d0, d1 = in(xmm_reg) d1, d2 = in(xmm_reg) d2, d3 = in(xmm_reg) d3,
                options(pure, nomem, nostack, preserves_flags),
            );
            _mm_storeu_ps(d.add(i), r0);
            _mm_storeu_ps(d.add(i + 4), r1);
            _mm_storeu_ps(d.add(i + 8), r2);
            _mm_storeu_ps(d.add(i + 12), r3);
            i += 16;
        }
    }
    n
}

#[cfg(not(target_arch = "x86_64"))]
fn mix_fast(_: &mut [f32], _: &[f32], _: f32) -> usize {
    0
}

/// The loudest sample and the mean square of the first two channels (the left's for both when there's one):
/// out[0..1] peak, out[2..3] mean square.
///
/// # Safety
/// x must hold frames × ch floats, out room for 4 doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_levels(x: *const f32, frames: i32, ch: i32, out: *mut f64) {
    if out.is_null() {
        return;
    }
    guard((), || {
        let (mut pk, mut sq) = ([0.0f64; 2], [0.0f64; 2]);
        let len = if frames > 0 && ch > 0 && !x.is_null() {
            buffer_len(frames as i128 * ch as i128, 4).map(|b| b / 4)
        } else {
            None
        };
        if let Some(len) = len {
            let x = std::slice::from_raw_parts(x, len);
            if ch == 1 {
                // both are the left: the same sums
                for &v in x {
                    let v = v as f64;
                    if v.abs() > pk[0] {
                        pk[0] = v.abs();
                    }
                    sq[0] += v * v;
                }
                pk[1] = pk[0];
                sq[1] = sq[0];
            } else {
                for f in x.chunks_exact(ch as usize) {
                    for c in 0..2 {
                        let v = f[c] as f64;
                        if v.abs() > pk[c] {
                            pk[c] = v.abs();
                        }
                        sq[c] += v * v;
                    }
                }
            }
            // A NaN sample makes the sum NaN. The C adds to the sum (its first operand) and keeps the first NaN
            // sample's NaN from then on; which one the loop above kept is up to the compiler, so it's put right here.
            for c in 0..2 {
                if sq[c].is_nan() {
                    let col = if ch > 1 { c } else { 0 };
                    if let Some(v) = x.iter().skip(col).step_by(ch as usize).find(|v| v.is_nan()) {
                        sq[c] = quiet(*v as f64);
                    }
                }
            }
        }
        let out = std::slice::from_raw_parts_mut(out, 4);
        out[0] = pk[0];
        out[1] = pk[1];
        out[2] = if frames != 0 { sq[0] / frames as f64 } else { 0.0 };
        out[3] = if frames != 0 { sq[1] / frames as f64 } else { 0.0 };
    })
}

#[cfg(test)]
mod tests {
    use super::cmath;
    use super::PI;

    /// A small, fixed random sequence (xorshift64*).
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545F4914F6CDD1D)
        }
        fn unit(&mut self) -> f64 {
            (self.next() >> 11) as f64 / (1u64 << 53) as f64
        }
        fn range(&mut self, a: f64, b: f64) -> f64 {
            a + (b - a) * self.unit()
        }
    }

    type F1 = unsafe extern "C" fn(f64) -> f64;
    type F2 = unsafe extern "C" fn(f64, f64) -> f64;

    /// The C library's own functions, from tests/cmath_ref.dll (built like egcapture.dll), named by EGCORE_CMATH_REF.
    fn reference() -> Option<windows_sys::Win32::Foundation::HMODULE> {
        use windows_sys::Win32::System::LibraryLoader::LoadLibraryW;
        let path = std::env::var("EGCORE_CMATH_REF").ok()?;
        let w: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
        let m = unsafe { LoadLibraryW(w.as_ptr()) };
        (!m.is_null()).then_some(m)
    }

    fn func<T>(m: windows_sys::Win32::Foundation::HMODULE, name: &std::ffi::CStr) -> T {
        use windows_sys::Win32::System::LibraryLoader::GetProcAddress;
        let f = unsafe { GetProcAddress(m, name.as_ptr() as *const u8) }.expect("missing");
        unsafe { std::mem::transmute_copy(&f) }
    }

    fn same(a: f64, b: f64) -> bool {
        a.to_bits() == b.to_bits() || (a.is_nan() && b.is_nan())
    }

    /// Inputs for a function: random across the given ranges, random bit patterns, and the awkward ones.
    fn inputs(rng: &mut Rng, ranges: &[(f64, f64)], n: usize) -> Vec<f64> {
        let mut v = vec![0.0, -0.0, f64::INFINITY, f64::NEG_INFINITY, f64::NAN, f64::MIN_POSITIVE, 5e-324, -5e-324,
                         1.0, -1.0, f64::MAX, f64::MIN, 1e-300, 1e300];
        for k in -64..=64 {
            let c = k as f64 * PI / 4.0;
            for d in [-1e-9, -1e-15, 0.0, 1e-15, 1e-9] {
                v.push(c + d);
                v.push(f64::from_bits(c.to_bits().wrapping_add(1)));
                v.push(f64::from_bits(c.to_bits().wrapping_sub(1)));
            }
        }
        for &(a, b) in ranges {
            for _ in 0..n {
                v.push(rng.range(a, b));
            }
        }
        for _ in 0..n {
            v.push(f64::from_bits(rng.next()));
        }
        v
    }

    #[test]
    fn maths_match_the_c_library() {
        let Some(m) = reference() else {
            eprintln!("EGCORE_CMATH_REF not set: skipped");
            return;
        };
        let mut rng = Rng(0x9E3779B97F4A7C15);
        let n = 400_000;
        let trig = [(-7.0, 7.0), (-30.0, 30.0), (-6000.0, 6000.0), (-1.6e6, 1.6e6), (-1e-6, 1e-6), (0.0, 0.8)];
        let checks: [(&str, F1, fn(f64) -> f64, Vec<(f64, f64)>); 6] = [
            ("cos", func(m, c"ref_cos"), cmath::cos, trig.to_vec()),
            ("sin", func(m, c"ref_sin"), cmath::sin, trig.to_vec()),
            ("tan", func(m, c"ref_tan"), cmath::tan, trig.to_vec()),
            ("exp", func(m, c"ref_exp"), cmath::exp, vec![(-750.0, 750.0), (0.0, 12.0), (1.0, 1.08), (-1.08, -1.0),
                                                          (-1e-8, 1e-8), (-0.4, 0.4)]),
            ("log", func(m, c"ref_log"), cmath::log, vec![(0.0, 2.0), (0.9, 1.1), (0.0, 1e-300), (1.0, 1e6)]),
            ("log10", func(m, c"ref_log10"), cmath::log10, vec![(0.0, 2.0), (0.9, 1.1), (0.0, 1e-300), (1.0, 1e6),
                                                                (1e-30, 1e-29)]),
        ];
        for (name, r, f, ranges) in checks {
            let xs = inputs(&mut rng, &ranges, n);
            let (mut bad, mut huge, mut huge_bad) = (0, 0, 0);
            for &x in &xs {
                let (a, b) = (unsafe { r(x) }, f(x));
                // sin, cos and tan past 2^20 pi/2 are Rust's own (see rem_pio2): counted, not required
                if name.len() == 3 && name != "exp" && name != "log" && x.abs() >= 1647099.0 && x.is_finite() {
                    huge += 1;
                    huge_bad += !same(a, b) as i32;
                    continue;
                }
                if !same(a, b) {
                    if bad < 5 {
                        eprintln!("{name}({x:e} = {:#x}): C {a:e} ({:#x}), Rust {b:e} ({:#x})", x.to_bits(), a.to_bits(),
                                  b.to_bits());
                    }
                    bad += 1;
                }
            }
            eprintln!("{name}: {} inputs, {bad} differ ({huge} past 2^20 pi/2 not required, {huge_bad} of them differ)",
                      xs.len() - huge);
            assert_eq!(bad, 0, "{name}");
        }
        // pow and atan2 are ucrtbase's in both: checked anyway
        let (rp, ra): (F2, F2) = (func(m, c"ref_pow"), func(m, c"ref_atan2"));
        for _ in 0..n {
            let (x, y) = (rng.range(-50.0, 50.0), rng.range(-5.0, 5.0));
            assert!(same(unsafe { rp(10.0, x) }, cmath::pow(10.0, x)));
            assert!(same(unsafe { ra(x, y) }, cmath::atan2(x, y)));
        }
        // casts and rounding: (int), (LONG64), lrint and llrint against the C's
        let ri: unsafe extern "C" fn(f64) -> i32 = func(m, c"ref_int");
        let rl: unsafe extern "C" fn(f64) -> i64 = func(m, c"ref_i64");
        let lr: unsafe extern "C" fn(f64) -> i32 = func(m, c"ref_lrint");
        let llr: unsafe extern "C" fn(f64) -> i64 = func(m, c"ref_llrint");
        let mut xs = inputs(&mut rng, &[(-3e9, 3e9), (-1e19, 1e19), (-40000.0, 40000.0), (-3.0, 3.0)], n);
        xs.extend((-20..20).map(|k| k as f64 + 0.5));
        xs.extend([2147483647.5, 2147483648.0, -2147483648.5, -2147483649.0, 9.3e18, -9.3e18]);
        for &x in &xs {
            assert_eq!(unsafe { ri(x) }, cmath::c_int(x), "(int){x:e}");
            assert_eq!(unsafe { rl(x) }, cmath::c_i64(x), "(LONG64){x:e}");
            if x.abs() < 2147483647.0 {
                assert_eq!(unsafe { lr(x) }, cmath::rint_small(x) as i32, "lrint({x:e})");
                assert_eq!(unsafe { llr(x) }, cmath::rint_small(x) as i64, "llrint({x:e})");
            }
        }
        // what lrint and llrint give for NaN: egc_process keeps the low 16, 24 or 32 bits, which must be 0 as here
        eprintln!("lrint(NaN) = {:#x}, llrint(NaN) = {:#x}", unsafe { lr(f64::NAN) }, unsafe { llr(f64::NAN) });
        assert_eq!(unsafe { lr(f64::NAN) } & 0xFFFFFF, 0);
        assert_eq!(unsafe { llr(f64::NAN) } & 0xFFFFFFFF, 0);
    }

    #[test]
    fn constants_the_c_compiler_folded() {
        // pi · f0 for the K filter's two stages, as in egcapture.dll
        assert_eq!((PI * 1681.974450955533).to_bits(), 0x40b4a4141dbaf1ba);
        assert_eq!((PI * 38.13547087602444).to_bits(), 0x405df39763fa798b);
    }

    /// ana_core against the C's own (tests/ana_ref.dll: egcapture.c with an export added, named by EGCORE_ANA_REF), for
    /// every channel mode and window, both ways of reducing, with and without out2, over sizes, rates, column counts
    /// and ranges, valid or not: the same return and the same floats to the bit. The one thing let through: where the
    /// input has NaN and infinite samples both, a NaN out can have the other sign (the C's compiler picked which of
    /// two NaNs each of its additions keeps; nothing in the C says), and those are counted apart.
    #[test]
    fn ana_core_matches_the_c() {
        use windows_sys::Win32::System::LibraryLoader::LoadLibraryW;
        type Ref = unsafe extern "C" fn(*const f32, i32, i32, i32, i32, i32, *mut f32, *mut f32, i32, f64, f64) -> i32;
        let Ok(path) = std::env::var("EGCORE_ANA_REF") else {
            eprintln!("EGCORE_ANA_REF not set: skipped");
            return;
        };
        let w: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
        let m = unsafe { LoadLibraryW(w.as_ptr()) };
        assert!(!m.is_null(), "can't load {path}");
        let r: Ref = func(m, c"ref_ana_core");
        let mut rng = Rng(0x5eed_a5a5_1234_9876);
        let (mut cases, mut bad, mut nan_sign) = (0, 0, 0);
        let mut check = |lr: &[f32], n: i32, rate: i32, chan: i32, win: i32, reduce: bool, two: bool, cols: i32,
                         fmin: f64, fmax: f64| {
            let cu = cols.max(0) as usize;
            let (mut o1, mut o2) = (vec![7.0f32; cu], vec![7.0f32; cu]);
            let (mut p1, mut p2) = (vec![7.0f32; cu], vec![7.0f32; cu]);
            let rc = unsafe {
                r(lr.as_ptr(), n, rate, chan, win, reduce as i32, o1.as_mut_ptr(),
                  if two { o2.as_mut_ptr() } else { std::ptr::null_mut() }, cols, fmin, fmax)
            };
            let rr = super::ana_core(lr, n, rate, chan, win, reduce, &mut p1, two.then_some(&mut p2[..]), cols, fmin, fmax);
            let same = (rc != 0) == rr
                && o1.iter().zip(&p1).all(|(a, b)| a.to_bits() == b.to_bits())
                && o2.iter().zip(&p2).all(|(a, b)| a.to_bits() == b.to_bits());
            cases += 1;
            let nan_only = (rc != 0) == rr
                && o1.iter().zip(&p1).chain(o2.iter().zip(&p2))
                    .all(|(a, b)| a.to_bits() == b.to_bits() || (a.is_nan() && b.is_nan()));
            if !same && nan_only && lr.iter().any(|v| v.is_nan()) && lr.iter().any(|v| v.is_infinite()) {
                nan_sign += 1;
            } else if !same {
                bad += 1;
                if bad <= 5 {
                    let i = (0..cu).find(|&i| o1[i].to_bits() != p1[i].to_bits() || o2[i].to_bits() != p2[i].to_bits());
                    eprintln!("differ: n {n} rate {rate} chan {chan} win {win} reduce {reduce} out2 {two} cols {cols} \
                               {fmin}..{fmax}: C {rc} Rust {rr}, first column {i:?}: C {:?} Rust {:?}",
                              i.map(|i| (o1[i], o2[i])), i.map(|i| (p1[i], p2[i])));
                }
            }
        };
        // signals: noise, two sines (one per side) with some noise, and noise with NaN and infinite samples
        let signal = |rng: &mut Rng, kind: i32, n: usize| -> Vec<f32> {
            (0..2 * n)
                .map(|i| {
                    let t = (i / 2) as f64 / 48000.0;
                    let v = match kind {
                        0 => rng.range(-0.5, 0.5),
                        1 => {
                            let f = if i % 2 == 0 { 1000.0 } else { 3150.7 };
                            0.5 * (2.0 * PI * f * t).sin() + rng.range(-1e-4, 1e-4)
                        }
                        _ => match rng.next() % 997 {
                            0 => f64::NAN,
                            1 => f64::INFINITY,
                            _ => rng.range(-0.5, 0.5),
                        },
                    };
                    v as f32
                })
                .collect()
        };
        let ranges = [(20.0, 20000.0), (20.0, 24000.0), (1.0, 1e6), (1e-3, 5.0), (440.0, 441.0), (0.0, 100.0),
                      (100.0, 100.0), (-5.0, 100.0), (f64::NAN, 100.0), (20.0, f64::NAN), (5000.0, 30.0)];
        for n in [256, 1024, 8192] {
            for kind in 0..3 {
                let lr = signal(&mut rng, kind, n as usize);
                for chan in -1..=7 {
                    for win in [0, 1, 2, 3] {
                        for reduce in [false, true] {
                            for two in [false, true] {
                                for (rate, cols, (fmin, fmax)) in [(48000, 7, ranges[0]), (44100, 300, ranges[1]),
                                                                   (96000, 1, ranges[2]), (8000, 50, ranges[3]),
                                                                   (48000, 2000, ranges[4])] {
                                    check(&lr, n, rate, chan, win, reduce, two, cols, fmin, fmax);
                                }
                            }
                        }
                    }
                }
                // what the C refuses, and ranges odd but accepted
                for &(fmin, fmax) in &ranges {
                    for (rate, cols) in [(48000, 64), (0, 64), (-48000, 64), (48000, 0), (48000, -3), (1, 5)] {
                        check(&lr, n, rate, 0, 0, true, true, cols, fmin, fmax);
                        check(&lr, n, rate, CH_PHASE_T, 2, false, true, cols, fmin, fmax);
                    }
                }
            }
        }
        // the largest size, and sizes the C refuses
        let lr = signal(&mut rng, 1, 65536);
        for chan in 0..=6 {
            for win in 0..3 {
                check(&lr, 65536, 48000, chan, win, chan % 2 == 0, true, 400, 20.0, 20000.0);
            }
        }
        for n in [0, 1, 128, 255, 300, 4097, 131072, -256] {
            check(&lr, n, 48000, 0, 0, true, true, 64, 20.0, 20000.0);
        }
        eprintln!("ana_core: {cases} cases, {bad} differ, {nan_sign} differ only in a NaN's sign");
        assert_eq!(bad, 0);
    }
    const CH_PHASE_T: i32 = super::CH_PHASE;

    /// fft against the C's (tests/ana_ref.dll, EGCORE_ANA_REF): every size up to 2^16, random values, and NaNs of both
    /// signs and infinities mixed in.
    #[test]
    fn fft_matches_the_c() {
        use windows_sys::Win32::System::LibraryLoader::LoadLibraryW;
        type Ref = unsafe extern "C" fn(*mut f64, *mut f64, i32);
        let Ok(path) = std::env::var("EGCORE_ANA_REF") else {
            eprintln!("EGCORE_ANA_REF not set: skipped");
            return;
        };
        let w: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
        let m = unsafe { LoadLibraryW(w.as_ptr()) };
        let r: Ref = func(m, c"ref_fft");
        let mut rng = Rng(77);
        let (mut cases, mut bad, mut nan_sign) = (0, 0, 0);
        for bits in 0..=16 {
            let n = 1usize << bits;
            for kind in 0..4 {
                let v = |rng: &mut Rng| -> f64 {
                    let x = rng.range(-1.0, 1.0);
                    match (kind, rng.next() % 61) {
                        (1, 0) => f64::NAN,
                        (2, 0) => f64::INFINITY,
                        (2, 1) => f64::NEG_INFINITY,
                        (3, 0) => f64::NAN,
                        (3, 1) => -f64::NAN,
                        (3, 2) => f64::INFINITY,
                        (3, 3) => f64::NEG_INFINITY,
                        _ => x,
                    }
                };
                let re: Vec<f64> = (0..n).map(|_| v(&mut rng)).collect();
                let im: Vec<f64> = (0..n).map(|_| v(&mut rng)).collect();
                let (mut cr, mut ci, mut rr, mut ri) = (re.clone(), im.clone(), re.clone(), im.clone());
                unsafe { r(cr.as_mut_ptr(), ci.as_mut_ptr(), n as i32) };
                super::fft(&mut rr, &mut ri);
                cases += 1;
                let pairs = || cr.iter().zip(&rr).chain(ci.iter().zip(&ri));
                if !pairs().all(|(a, b)| a.to_bits() == b.to_bits()) {
                    if pairs().all(|(a, b)| a.to_bits() == b.to_bits() || (a.is_nan() && b.is_nan())) {
                        nan_sign += 1;
                    } else {
                        bad += 1;
                        eprintln!("fft differs: n {n} kind {kind}");
                    }
                }
            }
        }
        eprintln!("fft: {cases} cases, {bad} differ, {nan_sign} differ only in which NaN");
        assert_eq!(bad, 0);
    }

    #[test]
    fn fft_of_an_impulse_is_flat() {
        for bits in [0, 1, 2, 8, 12, 17] {
            let n = 1usize << bits;
            let (mut re, mut im) = (vec![0.0; n], vec![0.0; n]);
            re[0] = 1.0;
            super::fft(&mut re, &mut im);
            assert!(re.iter().all(|&v| v == 1.0) && im.iter().all(|&v| v == 0.0), "n = {n}");
        }
    }
}
