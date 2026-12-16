//! Small Windows helpers the sound threads share: events, locks that outlive a caught panic, waiting for a thread,
//! COM on a thread, and the "Pro Audio" priority.

use std::os::windows::io::AsRawHandle;
use std::ptr::{null, null_mut};
use std::sync::{Mutex, MutexGuard, OnceLock, PoisonError};
use std::thread::JoinHandle;
use windows::Win32::Foundation::{S_FALSE, S_OK};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_MULTITHREADED};
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};
use windows_sys::Win32::System::Threading::{CreateEventW, SetEvent, WaitForSingleObject};

/// A Windows event, closed when dropped. WASAPI wakes a thread through one, so a stop is one too: a single wait takes
/// both.
pub(super) struct Event(pub(super) HANDLE);

// a kernel handle: any thread may set it or wait on it
unsafe impl Send for Event {}
unsafe impl Sync for Event {}

impl Event {
    pub(super) fn new(manual: bool) -> Option<Event> {
        let h = unsafe { CreateEventW(null(), manual as i32, 0, null()) };
        (!h.is_null()).then_some(Event(h))
    }
    pub(super) fn set(&self) {
        unsafe { SetEvent(self.0) };
    }
}

impl Drop for Event {
    fn drop(&mut self) {
        unsafe { CloseHandle(self.0) };
    }
}

/// A lock that a panic elsewhere (caught by guard) doesn't leave unusable.
pub(super) fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Waits up to ms for a thread to end, and joins it if it did (join = false where joining could hang: DllMain). One
/// that doesn't end (a driver that never answers) is let go: it holds its own Arc of everything it uses, so nothing is
/// freed under it.
pub(super) fn finish(th: JoinHandle<()>, ms: u32, join: bool) {
    let ended = unsafe { WaitForSingleObject(th.as_raw_handle() as HANDLE, ms) } == WAIT_OBJECT_0;
    if ended && join {
        let _ = th.join();
    }
}

/// COM on this thread while it lives (multithreaded, as every sound thread here), undone only if this did it. A
/// thread that already has COM another way (Qt's window thread is single-threaded) keeps it, and the calls go through
/// it as they are.
pub(super) struct ComScope(bool);

impl ComScope {
    pub(super) fn enter() -> ComScope {
        let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        ComScope(hr == S_OK || hr == S_FALSE)
    }
}

impl Drop for ComScope {
    fn drop(&mut self) {
        if self.0 {
            unsafe { CoUninitialize() };
        }
    }
}

/// A function of a system DLL, looked up by name (name ends in a 0).
pub(super) fn proc_address(dll: &str, name: &[u8]) -> Option<unsafe extern "system" fn() -> isize> {
    debug_assert!(name.last() == Some(&0));
    let w: Vec<u16> = dll.encode_utf16().chain(std::iter::once(0)).collect();
    let m = unsafe { LoadLibraryW(w.as_ptr()) };
    if m.is_null() {
        return None;
    }
    unsafe { GetProcAddress(m, name.as_ptr()) }
}

type AvSet = unsafe extern "system" fn(*const u16, *mut u32) -> HANDLE;
type AvRevert = unsafe extern "system" fn(HANDLE) -> i32;

/// avrt.dll's two functions, looked up once (no avrt: threads just aren't raised).
fn avrt() -> (Option<AvSet>, Option<AvRevert>) {
    static AVRT: OnceLock<(Option<AvSet>, Option<AvRevert>)> = OnceLock::new();
    *AVRT.get_or_init(|| unsafe {
        (
            proc_address("avrt.dll", b"AvSetMmThreadCharacteristicsW\0").map(|f| std::mem::transmute(f)),
            proc_address("avrt.dll", b"AvRevertMmThreadCharacteristics\0").map(|f| std::mem::transmute(f)),
        )
    })
}

/// This thread as one of Windows' "Pro Audio" tasks (MMCSS): it runs on time when the PC is busy, so a capture
/// doesn't miss packets and an output doesn't run dry. Null if that isn't possible; undo with mm_untask.
pub(super) fn mm_task() -> HANDLE {
    const PRO_AUDIO: [u16; 10] = {
        let s = b"Pro Audio\0";
        let mut w = [0u16; 10];
        let mut i = 0;
        while i < 10 {
            w[i] = s[i] as u16;
            i += 1;
        }
        w
    };
    match avrt().0 {
        Some(set) => {
            let mut idx = 0u32;
            unsafe { set(PRO_AUDIO.as_ptr(), &mut idx) }
        }
        None => null_mut(),
    }
}

pub(super) fn mm_untask(h: HANDLE) {
    if let (false, Some(revert)) = (h.is_null(), avrt().1) {
        unsafe { revert(h) };
    }
}
