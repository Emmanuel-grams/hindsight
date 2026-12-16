//! Hindsight's native layer, in Rust.
//!
//! Python loads `egcore.dll` with ctypes and calls the `extern "C"` functions below. Every one of them runs its body
//! inside `guard`, which catches a panic and returns a value saying it failed: a bug in here never unwinds into
//! Python or takes the process down. Threads started here catch their own panics the same way.
//!
//! Built with: `cargo build --release` in native/egcore (the DLL lands in target/release; setup.ps1 copies it to bin).

mod covers;
mod sound;
mod pad;

use std::panic::{catch_unwind, AssertUnwindSafe};

/// Runs `f`, giving `fail` instead if it panics.
pub(crate) fn guard<T>(fail: T, f: impl FnOnce() -> T) -> T {
    catch_unwind(AssertUnwindSafe(f)).unwrap_or(fail)
}

/// Seconds on Windows' performance counter: the clock Python's time.perf_counter() reads, and Hindsight's sessions.
pub(crate) fn now() -> f64 {
    use windows_sys::Win32::System::Performance::{QueryPerformanceCounter, QueryPerformanceFrequency};
    use std::sync::OnceLock;
    static FREQ: OnceLock<f64> = OnceLock::new();
    let freq = *FREQ.get_or_init(|| {
        let mut f = 0i64;
        unsafe { QueryPerformanceFrequency(&mut f) };
        if f > 0 { f as f64 } else { 1e7 }
    });
    let mut c = 0i64;
    unsafe { QueryPerformanceCounter(&mut c) };
    c as f64 / freq
}

/// Sleeps this thread for `secs`, to within a fraction of a millisecond, on a high-resolution timer kept for the
/// thread (std's sleep makes a new one every call: on the sound threads, which wake hundreds of times a second, that
/// was a good part of their work). Falls back to std's sleep if the timer can't be had.
pub(crate) fn nap(secs: f64) {
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::Threading::{
        CreateWaitableTimerExW, SetWaitableTimer, WaitForSingleObject, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, INFINITE,
        TIMER_ALL_ACCESS,
    };
    struct Timer(HANDLE);
    impl Drop for Timer {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe { CloseHandle(self.0) };
            }
        }
    }
    thread_local! {
        static TIMER: Timer = Timer(unsafe {
            CreateWaitableTimerExW(std::ptr::null(), std::ptr::null(), CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                                   TIMER_ALL_ACCESS)
        });
    }
    if !(secs > 0.0) {
        return;
    }
    let secs = secs.min(3600.0);
    let done = TIMER
        .try_with(|t| {
            if t.0.is_null() {
                return false;
            }
            let due = -((secs * 1e7).round() as i64).max(1); // relative, in 100 ns
            unsafe {
                SetWaitableTimer(t.0, &due, 0, None, std::ptr::null(), 0) != 0 && WaitForSingleObject(t.0, INFINITE) == 0
            }
        })
        .unwrap_or(false);
    if !done {
        std::thread::sleep(std::time::Duration::from_secs_f64(secs));
    }
}

/// The library's version, for Python to check it loaded the one it expects (3: the sound is in it).
#[no_mangle]
pub extern "C" fn egx_version() -> i32 {
    3
}

/// Seconds on the performance counter (see `now`).
#[no_mangle]
pub extern "C" fn egx_now() -> f64 {
    guard(0.0, now)
}

pub use covers::*;
pub use pad::*;

