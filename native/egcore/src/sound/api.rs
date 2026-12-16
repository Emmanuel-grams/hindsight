//! What the pump and the mix use of the rest of the sound library, in one place: captures by their numbers (a number
//! Python has closed, or never was one, reads nothing), and the maths, the filters and hearing yourself on blocks of
//! sound given as slices, so every length passed on is one that's really there.
//!
//! In the test build (feature "probe") only: when a stand-in egcapture.dll is loaded (the pump's tests: captures whose
//! blocks and stamps the test chooses, outputs that only count, the C's filters), captures, filters and outputs are
//! that library's, so the C-era Python feed and this pump can be run side by side on the same captures.

use std::ffi::c_void;

use super::capture::{capture, Clock};

/// The bytes waiting in a capture, oldest first, as many whole frames as fit in buf: (bytes, the first one's frame
/// number). (0, _) when nothing is waiting or the capture is gone.
pub(crate) fn read(h: usize, buf: &mut [u8]) -> (usize, i64) {
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        let mut first = 0i64;
        let n = unsafe { (f.read)(h, buf.as_mut_ptr(), buf.len().min(i32::MAX as usize) as i32, &mut first) };
        return (n.max(0) as usize, first);
    }
    capture(h).map_or((0, 0), |c| c.read(buf))
}

/// The capture's clock (all zeros once it's gone).
pub(crate) fn clock(h: usize) -> Clock {
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        let (mut frame, mut t) = (0i64, [0f64; 3]);
        unsafe { (f.clock)(h, &mut frame, t.as_mut_ptr()) };
        return Clock { frame, packet_time: t[0], start_time: t[1], first_time: t[2] };
    }
    capture(h).map(|c| c.clock()).unwrap_or_default()
}

/// The device has gone (unplugged, disabled, the audio service stopped): nothing more will come.
pub(crate) fn lost(h: usize) -> bool {
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        let mut s = [0i64; 7];
        unsafe { (f.status)(h, s.as_mut_ptr()) };
        return s[4] != 0;
    }
    capture(h).map_or(false, |c| c.status().lost)
}

/// egc_meter: 40 numbers (keeps the meter measuring).
pub(crate) fn meter(h: usize, out: &mut [f64; 40]) {
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        return unsafe { (f.meter)(h, out.as_mut_ptr()) };
    }
    unsafe { super::capture::egc_meter(h as *mut c_void, out.as_mut_ptr()) }
}

/// Volume and side on whole frames (egc_process).
pub(crate) fn process(block: &mut [u8], frames: i32, ch: i32, bits: i32, flt: i32, gain: f64, chan: i32) {
    debug_assert!(frames as usize * ch as usize * bits as usize / 8 <= block.len());
    unsafe { super::dsp::egc_process(block.as_mut_ptr(), frames, ch, bits, flt, gain, chan) }
}

/// A filter chain over whole frames (egc_fx_run; a chain that's gone does nothing).
pub(crate) fn fx_run(fx: usize, block: &mut [u8], frames: i32, ch: i32, bits: i32, flt: i32) {
    debug_assert!(frames as usize * ch as usize * bits as usize / 8 <= block.len());
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        return unsafe { (f.fx_run)(fx, block.as_mut_ptr(), frames, ch, bits, flt) };
    }
    unsafe { super::fx::egc_fx_run(fx as *mut c_void, block.as_mut_ptr(), frames, ch, bits, flt) }
}

/// To a hear-yourself output (egc_out_write; one that's gone takes nothing).
pub(crate) fn out_write(out: usize, block: &[u8], frames: i32, ch: i32, bits: i32, flt: i32) -> i32 {
    debug_assert!(frames as usize * ch as usize * bits as usize / 8 <= block.len());
    #[cfg(feature = "probe")]
    if let Some(f) = stand_in::fns() {
        return unsafe { (f.out_write)(out, block.as_ptr(), frames, ch, bits, flt) };
    }
    unsafe { super::playback::egc_out_write(out as *mut c_void, block.as_ptr(), frames, ch, bits, flt) }
}

/// dst += src * gain, sample by sample (egc_mix_add).
pub(crate) fn mix_add(dst: &mut [f32], src: &[f32], gain: f64) {
    let n = dst.len().min(src.len()).min(i32::MAX as usize);
    unsafe { super::dsp::egc_mix_add(dst.as_mut_ptr(), src.as_ptr(), n as i32, gain) }
}

/// Peak and mean square of each side of a block of floats (egc_levels): [peak L, peak R, ms L, ms R].
pub(crate) fn levels(x: &[f32], ch: usize) -> [f64; 4] {
    let mut out = [0f64; 4];
    if ch > 0 {
        let frames = (x.len() / ch).min(i32::MAX as usize);
        unsafe { super::dsp::egc_levels(x.as_ptr(), frames as i32, ch as i32, out.as_mut_ptr()) }
    }
    out
}

/// The bytes of a block of floats (any bytes are a float, and a float's bytes are bytes: nothing to check).
pub(crate) fn bytes_of(x: &mut [f32]) -> &mut [u8] {
    unsafe { std::slice::from_raw_parts_mut(x.as_mut_ptr() as *mut u8, std::mem::size_of_val(x)) }
}

/// The test build's stand-in egcapture.dll, if one is loaded (see the top of this file).
#[cfg(feature = "probe")]
mod stand_in {
    use std::sync::OnceLock;
    use windows_sys::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress};

    pub(super) struct Fns {
        pub read: unsafe extern "C" fn(usize, *mut u8, i32, *mut i64) -> i32,
        pub clock: unsafe extern "C" fn(usize, *mut i64, *mut f64),
        pub status: unsafe extern "C" fn(usize, *mut i64),
        pub meter: unsafe extern "C" fn(usize, *mut f64),
        pub fx_run: unsafe extern "C" fn(usize, *mut u8, i32, i32, i32, i32),
        pub out_write: unsafe extern "C" fn(usize, *const u8, i32, i32, i32, i32) -> i32,
    }

    pub(super) fn fns() -> Option<&'static Fns> {
        static F: OnceLock<Option<Fns>> = OnceLock::new();
        F.get_or_init(|| unsafe {
            let name: Vec<u16> = "egcapture.dll\0".encode_utf16().collect();
            let m = GetModuleHandleW(name.as_ptr());
            if m.is_null() {
                return None;
            }
            macro_rules! f {
                ($n:literal) => {
                    std::mem::transmute(GetProcAddress(m, concat!($n, "\0").as_ptr())?)
                };
            }
            Some(Fns {
                read: f!("egc_read"),
                clock: f!("egc_clock"),
                status: f!("egc_status"),
                meter: f!("egc_meter"),
                fx_run: f!("egc_fx_run"),
                out_write: f!("egc_out_write"),
            })
        })
        .as_ref()
    }
}
