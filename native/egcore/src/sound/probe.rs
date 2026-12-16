//! Test-only exports (cargo feature "probe", never in Hindsight's build): the meter, the spectrum's maths, the
//! samples' conversion and the C library's maths run on numbers a test gives, to compare with the C's to the bit.

use super::capture::probe_to_stereo;
use super::dsp::{ana_core, fft};
use super::dsp::cmath;
use super::meter::Meter;
use std::ffi::c_void;

/// 0 log10, 1 sin, 2 cos, 3 tan, 4 exp, 5 log, 6 pow, 7 atan2 (of y = x, x = y), 8 floor, 9 ceil.
#[no_mangle]
pub extern "C" fn egc_probe_math(which: i32, x: f64, y: f64) -> f64 {
    match which {
        0 => cmath::log10(x),
        1 => cmath::sin(x),
        2 => cmath::cos(x),
        3 => cmath::tan(x),
        4 => cmath::exp(x),
        5 => cmath::log(x),
        6 => cmath::pow(x, y),
        7 => cmath::atan2(x, y),
        8 => x.floor(),
        9 => x.ceil(),
        _ => f64::NAN,
    }
}

/// The same over an array, summed, for timing without ctypes in between.
///
/// # Safety
/// x and y: n doubles each.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_math_many(which: i32, x: *const f64, y: *const f64, n: i32) -> f64 {
    if x.is_null() || y.is_null() || n <= 0 {
        return 0.0;
    }
    let (x, y) = (std::slice::from_raw_parts(x, n as usize), std::slice::from_raw_parts(y, n as usize));
    x.iter().zip(y).map(|(&a, &b)| egc_probe_math(which, a, b)).sum()
}

/// The spectrum's FFT alone, times over, for timing.
///
/// # Safety
/// re and im: n doubles each.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_fft(re: *mut f64, im: *mut f64, n: i32, times: i32) {
    if re.is_null() || im.is_null() || n <= 0 {
        return;
    }
    let (re, im) = (std::slice::from_raw_parts_mut(re, n as usize), std::slice::from_raw_parts_mut(im, n as usize));
    for _ in 0..times {
        fft(re, im);
    }
}

#[no_mangle]
pub extern "C" fn egc_probe_meter_new(rate: i32) -> *mut c_void {
    Meter::new(rate).map_or(std::ptr::null_mut(), |m| Box::into_raw(m) as *mut c_void)
}

/// # Safety
/// m from egc_probe_meter_new; buf: 2n doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_meter_run(m: *mut c_void, buf: *const f64, n: i32, rate: i32) {
    if m.is_null() || buf.is_null() || n <= 0 {
        return;
    }
    let m = unsafe { &mut *(m as *mut Meter) };
    m.run(unsafe { std::slice::from_raw_parts(buf, 2 * n as usize) }, n as usize, rate);
}

/// # Safety
/// m from egc_probe_meter_new; out: 40 doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_meter_read(m: *mut c_void, out: *mut f64) {
    let m = unsafe { &mut *(m as *mut Meter) };
    let v = m.read().to_array();
    unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), out, 40) };
}

/// # Safety
/// m from egc_probe_meter_new.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_meter_reset(m: *mut c_void) {
    unsafe { &mut *(m as *mut Meter) }.reset();
}

/// # Safety
/// m from egc_probe_meter_new, not used after.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_meter_free(m: *mut c_void) {
    if !m.is_null() {
        drop(unsafe { Box::from_raw(m as *mut Meter) });
    }
}

/// # Safety
/// lr: 2n floats; out, out2 (or null): cols floats.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_spectrum(lr: *const f32, n: i32, rate: i32, chan: i32, win: i32, reduce: i32,
                                            out: *mut f32, out2: *mut f32, cols: i32, fmin: f64, fmax: f64) -> i32 {
    if lr.is_null() || out.is_null() || n <= 0 || cols <= 0 {
        return 0;
    }
    let lr = unsafe { std::slice::from_raw_parts(lr, 2 * n as usize) };
    let out = unsafe { std::slice::from_raw_parts_mut(out, cols as usize) };
    let out2 = (!out2.is_null()).then(|| unsafe { std::slice::from_raw_parts_mut(out2, cols as usize) });
    ana_core(lr, n, rate, chan, win, reduce != 0, out, out2, cols, fmin, fmax) as i32
}

/// # Safety
/// src: n frames of ch samples of bits; dst: 2n doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_probe_to_stereo(src: *const u8, n: i32, ch: i32, bits: i32, flt: i32, dst: *mut f64) {
    let bytes = n as usize * ch as usize * (bits / 8) as usize;
    let src = unsafe { std::slice::from_raw_parts(src, bytes) };
    let dst = unsafe { std::slice::from_raw_parts_mut(dst, 2 * n as usize) };
    probe_to_stereo(src, n as usize, ch, bits, flt != 0, dst);
}
