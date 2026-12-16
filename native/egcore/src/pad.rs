//! The controller's inputs, for the command history: every change of direction or buttons, stamped on the
//! performance counter (the picture's clock), so a press held for one frame isn't missed and lands on its frame.
//!
//! One thread, only while Python asks for it (`egp_start` … `egp_stop`):
//! - Xbox controllers and others that speak XInput are asked every millisecond. A slot with nothing in it is asked
//!   again only every 3 seconds: asking an empty slot is slow.
//! - Arcade sticks, hitboxes and PlayStation controllers that aren't XInput come through Raw Input as HID game
//!   controllers (in the background too: RIDEV_INPUTSINK), their buttons, hat switch and stick read with the HID
//!   parser. XInput controllers also show up there; those are skipped (their device name has "IG_").
//! - The thread waits on a high-resolution waitable timer and on Raw Input at once, so it wakes every millisecond
//!   without changing Windows' timer resolution for every other program, and at once when a HID report comes.
//!
//! Python drains the changes with `egp_read`: a ring of the last RING changes, the oldest dropped if it's not read.

use crate::{guard, now};
use std::collections::VecDeque;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU64, Ordering};
use std::sync::Mutex;
use std::thread::JoinHandle;
use windows_sys::Win32::Devices::HumanInterfaceDevice::*;
use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Storage::FileSystem::*;
use windows_sys::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress, LoadLibraryW};
use windows_sys::Win32::System::Threading::*;
use windows_sys::Win32::UI::Input::XboxController::{XINPUT_GAMEPAD, XINPUT_STATE};
use windows_sys::Win32::UI::Input::*;
use windows_sys::Win32::UI::WindowsAndMessaging::*;

const RING: usize = 1 << 16;
const STICK: f64 = 0.5; // a stick counts as a direction past half its travel
const EMPTY_SLOT_S: f64 = 3.0;
pub const UP: u32 = 1;
pub const DOWN: u32 = 2;
pub const LEFT: u32 = 4;
pub const RIGHT: u32 = 8;
const HID_BASE: u32 = 16; // device numbers: XInput slots 0-3, HID devices from 16

/// One change: when, which device, the directions held (UP|DOWN|LEFT|RIGHT) and the buttons held (bit n: button n).
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct PadEvent {
    pub t: f64,
    pub dev: u32,
    pub dirs: u32,
    pub buttons: u32,
    pub pad: u32,
}

struct Device {
    id: u32,
    handle: isize,
    skip: bool, // an XInput controller seen through Raw Input
    name: String,
    vid: u32,
    pid: u32,
    buttons: u32, // how many buttons it has
    preparsed: Vec<u8>,
    hat: Option<(i32, i32)>,          // the hat switch's logical min and max
    x: Option<(i32, i32)>,
    y: Option<(i32, i32)>,
    state: (u32, u32),
}

static RINGBUF: Mutex<VecDeque<PadEvent>> = Mutex::new(VecDeque::new());
static DEVICES: Mutex<Vec<DeviceInfo>> = Mutex::new(Vec::new());
static STATES: Mutex<Vec<(u32, u32, u32)>> = Mutex::new(Vec::new()); // (dev, dirs, buttons) now
static THREAD: Mutex<Option<JoinHandle<()>>> = Mutex::new(None);
static STOP: AtomicBool = AtomicBool::new(false);
static LOOPS: AtomicU64 = AtomicU64::new(0);
static DROPPED: AtomicU64 = AtomicU64::new(0);
static READS: AtomicU64 = AtomicU64::new(0);
static WINDOW: AtomicIsize = AtomicIsize::new(0); // the thread's message window, to wake it for stopping

type GetState = unsafe extern "system" fn(u32, *mut XINPUT_STATE) -> u32;

/// XInputGetState, looked up when reading starts (no XInput on the PC: Raw Input alone). EGCORE_XINPUT names another
/// DLL to take it from: a stand-in controller for tests.
fn xinput() -> Option<GetState> {
    let mut names: Vec<String> = std::env::var("EGCORE_XINPUT").ok().into_iter().collect();
    names.extend(["xinput1_4.dll".to_string(), "xinput9_1_0.dll".to_string()]);
    for n in names {
        let w = wide(&n);
        let m = unsafe { LoadLibraryW(w.as_ptr()) };
        if m.is_null() {
            continue;
        }
        if let Some(f) = unsafe { GetProcAddress(m, c"XInputGetState".as_ptr() as *const u8) } {
            return Some(unsafe { std::mem::transmute::<unsafe extern "system" fn() -> isize, GetState>(f) });
        }
    }
    None
}

#[derive(Clone)]
struct DeviceInfo {
    id: u32,
    kind: &'static str,
    name: String,
    vid: u32,
    pid: u32,
    buttons: u32,
}

fn push(e: PadEvent) {
    if let Ok(mut r) = RINGBUF.lock() {
        if r.len() >= RING {
            r.pop_front();
            DROPPED.fetch_add(1, Ordering::Relaxed);
        }
        r.push_back(e);
    }
    if let Ok(mut s) = STATES.lock() {
        match s.iter_mut().find(|x| x.0 == e.dev) {
            Some(x) => *x = (e.dev, e.dirs, e.buttons),
            None => s.push((e.dev, e.dirs, e.buttons)),
        }
    }
}

fn note_device(d: DeviceInfo) {
    if let Ok(mut v) = DEVICES.lock() {
        match v.iter_mut().find(|x| x.id == d.id) {
            Some(x) => *x = d,
            None => v.push(d),
        }
    }
}

/// A stick's position (-1..1 each way, y up) as directions: one of eight, past STICK.
pub fn stick_dirs(x: f64, y: f64) -> u32 {
    if (x * x + y * y).sqrt() < STICK {
        return 0;
    }
    let octant = ((y.atan2(x) / std::f64::consts::FRAC_PI_4).round() as i32).rem_euclid(8);
    [RIGHT, UP | RIGHT, UP, UP | LEFT, LEFT, DOWN | LEFT, DOWN, DOWN | RIGHT][octant as usize]
}

/// A hat switch's value as directions: min is up, then clockwise in eight steps; anything else is let go.
pub fn hat_dirs(v: i32, min: i32, max: i32) -> u32 {
    if v < min || v > max || max - min < 7 {
        return 0;
    }
    [UP, UP | RIGHT, RIGHT, DOWN | RIGHT, DOWN, DOWN | LEFT, LEFT, UP | LEFT][((v - min) % 8) as usize]
}

/// XInput's buttons in Hindsight's order: A B X Y LB RB LT RT View Menu LS RS.
pub fn xinput_buttons(w: u16, lt: u8, rt: u8) -> u32 {
    const MAP: [(u16, u32); 10] = [
        (0x1000, 0), (0x2000, 1), (0x4000, 2), (0x8000, 3), (0x0100, 4), (0x0200, 5),
        (0x0020, 8), (0x0010, 9), (0x0040, 10), (0x0080, 11),
    ];
    let mut b = 0;
    for (bit, n) in MAP {
        if w & bit != 0 {
            b |= 1 << n;
        }
    }
    if lt > 127 {
        b |= 1 << 6;
    }
    if rt > 127 {
        b |= 1 << 7;
    }
    b
}

fn xinput_dirs(g: &XINPUT_GAMEPAD) -> u32 {
    let w = g.wButtons;
    let mut d = 0;
    if w & 0x0001 != 0 { d |= UP; }
    if w & 0x0002 != 0 { d |= DOWN; }
    if w & 0x0004 != 0 { d |= LEFT; }
    if w & 0x0008 != 0 { d |= RIGHT; }
    d | stick_dirs(g.sThumbLX as f64 / 32767.0, g.sThumbLY as f64 / 32767.0)
}

// ---------------------------------------------------------------- the thread
thread_local! {
    static HID: std::cell::RefCell<Vec<Device>> = const { std::cell::RefCell::new(Vec::new()) };
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn device_name(h: isize) -> String {
    let mut n = 0u32;
    unsafe { GetRawInputDeviceInfoW(h as _, RIDI_DEVICENAME, std::ptr::null_mut(), &mut n) };
    if n == 0 || n > 4096 {
        return String::new();
    }
    let mut buf = vec![0u16; n as usize];
    let got = unsafe { GetRawInputDeviceInfoW(h as _, RIDI_DEVICENAME, buf.as_mut_ptr() as *mut c_void, &mut n) };
    if got == u32::MAX {
        return String::new();
    }
    String::from_utf16_lossy(&buf[..buf.iter().position(|&c| c == 0).unwrap_or(buf.len())])
}

fn product(path: &str) -> String {
    let p = wide(path);
    let f = unsafe {
        CreateFileW(p.as_ptr(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE, std::ptr::null(), OPEN_EXISTING, 0,
                    std::ptr::null_mut())
    };
    if f == INVALID_HANDLE_VALUE {
        return String::new();
    }
    let mut buf = [0u16; 128];
    let ok = unsafe { HidD_GetProductString(f, buf.as_mut_ptr() as *mut c_void, (buf.len() * 2) as u32) };
    unsafe { CloseHandle(f) };
    if ok == 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buf[..buf.iter().position(|&c| c == 0).unwrap_or(buf.len())]).trim().to_string()
}

fn open_device(h: isize, id: u32) -> Device {
    let name = device_name(h);
    let mut d = Device { id, handle: h, skip: name.to_ascii_uppercase().contains("IG_"), name: String::new(), vid: 0,
                         pid: 0, buttons: 0, preparsed: Vec::new(), hat: None, x: None, y: None, state: (0, 0) };
    if d.skip {
        return d;
    }
    let mut info: RID_DEVICE_INFO = unsafe { std::mem::zeroed() };
    info.cbSize = std::mem::size_of::<RID_DEVICE_INFO>() as u32;
    let mut n = info.cbSize;
    if unsafe { GetRawInputDeviceInfoW(h as _, RIDI_DEVICEINFO, &mut info as *mut _ as *mut c_void, &mut n) } != u32::MAX
        && info.dwType == RIM_TYPEHID
    {
        let hid = unsafe { info.Anonymous.hid };
        d.vid = hid.dwVendorId;
        d.pid = hid.dwProductId;
    }
    d.name = product(&name);
    if d.name.is_empty() {
        d.name = format!("{:04X}:{:04X}", d.vid, d.pid);
    }
    let mut n = 0u32;
    unsafe { GetRawInputDeviceInfoW(h as _, RIDI_PREPARSEDDATA, std::ptr::null_mut(), &mut n) };
    if n == 0 || n > 1 << 20 {
        d.skip = true;
        return d;
    }
    d.preparsed = vec![0u8; n as usize];
    if unsafe { GetRawInputDeviceInfoW(h as _, RIDI_PREPARSEDDATA, d.preparsed.as_mut_ptr() as *mut c_void, &mut n) }
        == u32::MAX
    {
        d.skip = true;
        return d;
    }
    let pp = d.preparsed.as_mut_ptr() as PHIDP_PREPARSED_DATA;
    let mut caps: HIDP_CAPS = unsafe { std::mem::zeroed() };
    if unsafe { HidP_GetCaps(pp, &mut caps) } != HIDP_STATUS_SUCCESS {
        d.skip = true;
        return d;
    }
    // buttons on the Button page (9): how many
    let mut nb = caps.NumberInputButtonCaps;
    if nb > 0 {
        let mut bc: Vec<HIDP_BUTTON_CAPS> = vec![unsafe { std::mem::zeroed() }; nb as usize];
        if unsafe { HidP_GetButtonCaps(HidP_Input, bc.as_mut_ptr(), &mut nb, pp) } == HIDP_STATUS_SUCCESS {
            for c in &bc[..nb as usize] {
                if c.UsagePage == 9 {
                    let top = if c.IsRange != 0 { unsafe { c.Anonymous.Range.UsageMax } } else { unsafe { c.Anonymous.NotRange.Usage } };
                    d.buttons = d.buttons.max(top as u32).min(32);
                }
            }
        }
    }
    let mut nv = caps.NumberInputValueCaps;
    if nv > 0 {
        let mut vc: Vec<HIDP_VALUE_CAPS> = vec![unsafe { std::mem::zeroed() }; nv as usize];
        if unsafe { HidP_GetValueCaps(HidP_Input, vc.as_mut_ptr(), &mut nv, pp) } == HIDP_STATUS_SUCCESS {
            for c in &vc[..nv as usize] {
                if c.UsagePage != 1 {
                    continue;
                }
                let u = if c.IsRange != 0 { unsafe { c.Anonymous.Range.UsageMin } } else { unsafe { c.Anonymous.NotRange.Usage } };
                let range = (c.LogicalMin, c.LogicalMax);
                match u {
                    0x39 => d.hat = Some(range),
                    0x30 => d.x = Some(range),
                    0x31 => d.y = Some(range),
                    _ => {}
                }
            }
        }
    }
    note_device(DeviceInfo { id, kind: "hid", name: d.name.clone(), vid: d.vid, pid: d.pid, buttons: d.buttons });
    d
}

fn axis(pp: PHIDP_PREPARSED_DATA, report: &mut [u8], usage: u16, range: (i32, i32)) -> Option<f64> {
    let mut v = 0u32;
    let ok = unsafe { HidP_GetUsageValue(HidP_Input, 1, 0, usage, &mut v, pp, report.as_mut_ptr() as _, report.len() as u32) };
    if ok != HIDP_STATUS_SUCCESS || range.1 <= range.0 {
        return None;
    }
    // logical ranges can be unsigned in the report (0..65535) while the caps say signed: read it in the range's width
    let (lo, hi) = (range.0 as i64, range.1 as i64);
    let mut x = v as i64;
    if lo < 0 && x > hi {
        let bits = 64 - (hi - lo).leading_zeros() as i64;
        x -= 1 << bits;
    }
    Some(((x - lo) as f64 / (hi - lo) as f64) * 2.0 - 1.0)
}

fn read_report(d: &mut Device, report: &mut [u8]) -> Option<(u32, u32)> {
    let pp = d.preparsed.as_mut_ptr() as PHIDP_PREPARSED_DATA;
    let mut usages = [0u16; 64];
    let mut n = usages.len() as u32;
    let mut buttons = 0u32;
    if unsafe { HidP_GetUsages(HidP_Input, 9, 0, usages.as_mut_ptr(), &mut n, pp, report.as_mut_ptr() as _, report.len() as u32) }
        == HIDP_STATUS_SUCCESS
    {
        for &u in &usages[..n as usize] {
            if (1..=32).contains(&u) {
                buttons |= 1 << (u - 1);
            }
        }
    }
    let mut dirs = 0;
    if let Some((lo, hi)) = d.hat {
        let mut v = 0u32;
        if unsafe { HidP_GetUsageValue(HidP_Input, 1, 0, 0x39, &mut v, pp, report.as_mut_ptr() as _, report.len() as u32) }
            == HIDP_STATUS_SUCCESS
        {
            dirs |= hat_dirs(v as i32, lo, hi);
        }
    }
    if let (Some(xr), Some(yr)) = (d.x, d.y) {
        if let (Some(x), Some(y)) = (axis(pp, report, 0x30, xr), axis(pp, report, 0x31, yr)) {
            dirs |= stick_dirs(x, -y); // HID's y grows downwards
        }
    }
    Some((dirs, buttons))
}

fn on_input(lparam: LPARAM) {
    let h = lparam as HRAWINPUT;
    let mut size = 0u32;
    let header = std::mem::size_of::<RAWINPUTHEADER>() as u32;
    unsafe { GetRawInputData(h, RID_INPUT, std::ptr::null_mut(), &mut size, header) };
    if size == 0 || size > 1 << 16 {
        return;
    }
    let mut buf = vec![0u64; (size as usize).div_ceil(8)]; // aligned for RAWINPUT
    if unsafe { GetRawInputData(h, RID_INPUT, buf.as_mut_ptr() as *mut c_void, &mut size, header) } == u32::MAX {
        return;
    }
    let raw = unsafe { &*(buf.as_ptr() as *const RAWINPUT) };
    if raw.header.dwType != RIM_TYPEHID {
        return;
    }
    let t = now();
    let dev = raw.header.hDevice as isize;
    let hid = unsafe { &raw.data.hid };
    let (each, count) = (hid.dwSizeHid as usize, hid.dwCount as usize);
    let start = unsafe { (hid.bRawData.as_ptr() as *const u8).offset_from(buf.as_ptr() as *const u8) } as usize;
    let total = buf.len() * 8;
    HID.with(|list| {
        let mut list = list.borrow_mut();
        let i = match list.iter().position(|d| d.handle == dev) {
            Some(i) => i,
            None => {
                let id = HID_BASE + list.len() as u32;
                list.push(open_device(dev, id));
                list.len() - 1
            }
        };
        let d = &mut list[i];
        if d.skip || each == 0 {
            return;
        }
        let bytes = unsafe { std::slice::from_raw_parts_mut(buf.as_ptr() as *mut u8, total) };
        for k in 0..count {
            let a = start + k * each;
            if a + each > total {
                break;
            }
            if let Some(st) = read_report(d, &mut bytes[a..a + each]) {
                if st != d.state {
                    d.state = st;
                    push(PadEvent { t, dev: d.id, dirs: st.0, buttons: st.1, pad: 0 });
                }
            }
        }
    });
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if msg == WM_INPUT {
        guard((), || on_input(lparam));
    } else if msg == WM_INPUT_DEVICE_CHANGE && wparam as u32 == GIDC_REMOVAL {
        let h = lparam as isize;
        guard((), || {
            HID.with(|list| {
                if let Some(d) = list.borrow_mut().iter_mut().find(|d| d.handle == h) {
                    if d.state != (0, 0) {
                        d.state = (0, 0);
                        push(PadEvent { t: now(), dev: d.id, dirs: 0, buttons: 0, pad: 0 });
                    }
                    d.handle = -1; // a new handle if it comes back
                }
            })
        });
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn run() {
    let class = wide("EGRecPadInput");
    let inst = unsafe { GetModuleHandleW(std::ptr::null()) };
    let wc = WNDCLASSW { style: 0, lpfnWndProc: Some(wndproc), cbClsExtra: 0, cbWndExtra: 0, hInstance: inst,
                         hIcon: std::ptr::null_mut(), hCursor: std::ptr::null_mut(), hbrBackground: std::ptr::null_mut(),
                         lpszMenuName: std::ptr::null(), lpszClassName: class.as_ptr() };
    unsafe { RegisterClassW(&wc) }; // fails harmlessly when it's already there
    let hwnd = unsafe {
        CreateWindowExW(0, class.as_ptr(), class.as_ptr(), 0, 0, 0, 0, 0, HWND_MESSAGE, std::ptr::null_mut(), inst,
                        std::ptr::null())
    };
    let mut devs = [
        RAWINPUTDEVICE { usUsagePage: 1, usUsage: 4, dwFlags: RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, hwndTarget: hwnd },
        RAWINPUTDEVICE { usUsagePage: 1, usUsage: 5, dwFlags: RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, hwndTarget: hwnd },
    ];
    WINDOW.store(hwnd as isize, Ordering::Release);
    let get_state = xinput();
    let raw_ok = !hwnd.is_null()
        && unsafe { RegisterRawInputDevices(devs.as_ptr(), 2, std::mem::size_of::<RAWINPUTDEVICE>() as u32) } != 0;
    let mut timer = unsafe {
        CreateWaitableTimerExW(std::ptr::null(), std::ptr::null(), CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS)
    };
    if timer.is_null() {
        timer = unsafe { CreateWaitableTimerExW(std::ptr::null(), std::ptr::null(), 0, TIMER_ALL_ACCESS) };
    }
    // Windows' timers come in steps (half a millisecond on many PCs): asking for 1 ms gives 1.5, for 0.5 gives 1.0. So
    // each wait asks for what's left to the next millisecond less how late the timer has been coming (learnt as it
    // goes), and a wake that still comes early (Raw Input) doesn't read XInput: about 1000 reads a second, one wake-up
    // each, whatever the steps are (a periodic timer drifts to ~1.4 ms)
    let mut last_read = 0.0f64;
    let mut late = 0.0005f64; // seconds the timer comes after what's asked, smoothed
    #[derive(Clone, Copy, Default)]
    struct Slot {
        again: f64,        // an empty slot: when to ask again
        packet: u32,       // XInput's count of changes, last seen
        state: (u32, u32),
        connected: bool,
    }
    let mut slots = [Slot::default(); 4];
    let wake = QS_RAWINPUT | QS_POSTMESSAGE;
    while !STOP.load(Ordering::Acquire) {
        // an XInput controller in: every millisecond. None: only Raw Input (which wakes it at once) and a look at the
        // empty slots every few seconds, so reading with nothing connected costs nothing
        if slots.iter().any(|s| s.connected) && !timer.is_null() {
            let before = now();
            let ask = (last_read + 0.001 - before - late).max(0.00005);
            let due: i64 = -((ask * 1e7) as i64).max(500);
            let woke = unsafe {
                SetWaitableTimer(timer, &due, 0, None, std::ptr::null(), 0);
                MsgWaitForMultipleObjectsEx(1, &timer, 20, wake, MWMO_INPUTAVAILABLE)
            };
            if woke == WAIT_OBJECT_0 {
                late += ((now() - before - ask).clamp(0.0, 0.002) - late) * 0.05;
            }
        } else if !hwnd.is_null() {
            let next = slots.iter().map(|s| s.again).fold(f64::INFINITY, f64::min);
            let ms = ((next - now()) * 1000.0).clamp(1.0, 250.0) as u32;
            unsafe { MsgWaitForMultipleObjectsEx(0, std::ptr::null(), if get_state.is_some() { ms } else { 250 }, wake,
                                                 MWMO_INPUTAVAILABLE) };
        } else {
            crate::nap(0.001); // (no window to wait on: a plain 1 ms, on the thread's own timer)
        }
        LOOPS.fetch_add(1, Ordering::Relaxed);
        if !hwnd.is_null() {
            let mut msg: MSG = unsafe { std::mem::zeroed() };
            while unsafe { PeekMessageW(&mut msg, hwnd, 0, 0, PM_REMOVE) } != 0 {
                unsafe { DispatchMessageW(&msg) };
            }
        }
        let t = now();
        let Some(get_state) = get_state else { continue };
        if t < last_read + 0.00095 && slots.iter().any(|s| s.connected) {
            continue; // woken early (Raw Input, or the timer's step): XInput at its millisecond only
        }
        last_read = t;
        READS.fetch_add(1, Ordering::Relaxed);
        for (i, s) in slots.iter_mut().enumerate() {
            if !s.connected && t < s.again {
                continue;
            }
            let mut st: XINPUT_STATE = unsafe { std::mem::zeroed() };
            if unsafe { get_state(i as u32, &mut st) } != 0 {
                s.again = t + EMPTY_SLOT_S;
                if s.connected {
                    s.connected = false;
                    if s.state != (0, 0) {
                        s.state = (0, 0);
                        push(PadEvent { t, dev: i as u32, dirs: 0, buttons: 0, pad: 0 });
                    }
                }
                continue;
            }
            if !s.connected {
                s.connected = true;
                s.packet = st.dwPacketNumber.wrapping_sub(1); // read it now, whatever its count
                note_device(DeviceInfo { id: i as u32, kind: "xinput", name: String::new(), vid: 0, pid: 0, buttons: 12 });
            }
            if st.dwPacketNumber == s.packet {
                continue;
            }
            s.packet = st.dwPacketNumber;
            let g = st.Gamepad;
            let now_state = (xinput_dirs(&g), xinput_buttons(g.wButtons, g.bLeftTrigger, g.bRightTrigger));
            if now_state != s.state {
                s.state = now_state;
                push(PadEvent { t, dev: i as u32, dirs: now_state.0, buttons: now_state.1, pad: 0 });
            }
        }
    }
    if raw_ok {
        for d in devs.iter_mut() {
            d.dwFlags = RIDEV_REMOVE;
            d.hwndTarget = std::ptr::null_mut();
        }
        unsafe { RegisterRawInputDevices(devs.as_ptr(), 2, std::mem::size_of::<RAWINPUTDEVICE>() as u32) };
    }
    if !timer.is_null() {
        unsafe { CloseHandle(timer) };
    }
    WINDOW.store(0, Ordering::Release);
    if !hwnd.is_null() {
        unsafe { DestroyWindow(hwnd) };
    }
    HID.with(|l| l.borrow_mut().clear());
}

// ---------------------------------------------------------------- what Python calls
/// Starts reading (if it isn't already). 1: reading.
#[no_mangle]
pub extern "C" fn egp_start() -> i32 {
    guard(0, || {
        let mut th = match THREAD.lock() {
            Ok(t) => t,
            Err(_) => return 0,
        };
        if th.as_ref().is_some_and(|h| !h.is_finished()) {
            return 1;
        }
        STOP.store(false, Ordering::Release);
        match std::thread::Builder::new().name("egcore pad".into()).spawn(|| guard((), run)) {
            Ok(h) => {
                *th = Some(h);
                1
            }
            Err(_) => 0,
        }
    })
}

/// Stops reading and waits for the thread (at most a few milliseconds).
#[no_mangle]
pub extern "C" fn egp_stop() {
    guard((), || {
        STOP.store(true, Ordering::Release);
        let w = WINDOW.load(Ordering::Acquire);
        if w != 0 {
            unsafe { PostMessageW(w as HWND, WM_NULL, 0, 0) }; // out of its wait now
        }
        let h = THREAD.lock().ok().and_then(|mut t| t.take());
        if let Some(h) = h {
            let _ = h.join();
        }
        if let Ok(mut s) = STATES.lock() {
            s.clear();
        }
    })
}

/// 1 while reading.
#[no_mangle]
pub extern "C" fn egp_running() -> i32 {
    guard(0, || THREAD.lock().map(|t| t.as_ref().is_some_and(|h| !h.is_finished()) as i32).unwrap_or(0))
}

/// The changes since the last call, oldest first, into out (room for cap). Returns how many.
///
/// # Safety
/// out must point to room for cap PadEvents.
#[no_mangle]
pub unsafe extern "C" fn egp_read(out: *mut PadEvent, cap: i32) -> i32 {
    if out.is_null() || cap <= 0 {
        return 0;
    }
    guard(0, || {
        let mut r = match RINGBUF.lock() {
            Ok(r) => r,
            Err(_) => return 0,
        };
        let n = r.len().min(cap as usize);
        for (i, e) in r.drain(..n).enumerate() {
            unsafe { *out.add(i) = e };
        }
        n as i32
    })
}

/// The directions and buttons a device holds now. 1 if it's known.
///
/// # Safety
/// dirs and buttons must be valid pointers.
#[no_mangle]
pub unsafe extern "C" fn egp_state(dev: u32, dirs: *mut u32, buttons: *mut u32) -> i32 {
    if dirs.is_null() || buttons.is_null() {
        return 0;
    }
    guard(0, || {
        let s = match STATES.lock() {
            Ok(s) => s,
            Err(_) => return 0,
        };
        match s.iter().find(|x| x.0 == dev) {
            Some(x) => {
                unsafe {
                    *dirs = x.1;
                    *buttons = x.2;
                }
                1
            }
            None => 0,
        }
    })
}

/// The devices seen while reading, as UTF-8 JSON into out:
/// [{"id": 16, "kind": "hid", "name": "…", "vid": 3853, "pid": 193, "buttons": 13}, …]. Returns the length it needs.
///
/// # Safety
/// out must point to room for cap bytes (or be null with cap 0, to ask the length).
#[no_mangle]
pub unsafe extern "C" fn egp_devices(out: *mut u8, cap: i32) -> i32 {
    guard(-1, || {
        let list = DEVICES.lock().map(|v| v.clone()).unwrap_or_default();
        let items: Vec<String> = list
            .iter()
            .map(|d| {
                let name: String = d.name.chars().flat_map(|c| match c {
                    '"' => vec!['\\', '"'],
                    '\\' => vec!['\\', '\\'],
                    c if (c as u32) < 0x20 => vec![' '],
                    c => vec![c],
                }).collect();
                format!("{{\"id\": {}, \"kind\": \"{}\", \"name\": \"{}\", \"vid\": {}, \"pid\": {}, \"buttons\": {}}}",
                        d.id, d.kind, name, d.vid, d.pid, d.buttons)
            })
            .collect();
        let s = format!("[{}]", items.join(", "));
        let b = s.as_bytes();
        if !out.is_null() && cap as usize >= b.len() {
            unsafe { std::ptr::copy_nonoverlapping(b.as_ptr(), out, b.len()) };
        }
        b.len() as i32
    })
}

/// How the reading goes: [wake-ups, changes dropped unread, XInput reads].
///
/// # Safety
/// out must point to room for 3 doubles.
#[no_mangle]
pub unsafe extern "C" fn egp_stats(out: *mut f64) {
    if out.is_null() {
        return;
    }
    guard((), || unsafe {
        *out = LOOPS.load(Ordering::Relaxed) as f64;
        *out.add(1) = DROPPED.load(Ordering::Relaxed) as f64;
        *out.add(2) = READS.load(Ordering::Relaxed) as f64;
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sticks() {
        assert_eq!(stick_dirs(0.0, 0.0), 0);
        assert_eq!(stick_dirs(0.3, 0.3), 0);
        assert_eq!(stick_dirs(1.0, 0.0), RIGHT);
        assert_eq!(stick_dirs(0.0, 1.0), UP);
        assert_eq!(stick_dirs(-0.7, -0.7), DOWN | LEFT);
        assert_eq!(stick_dirs(0.92, 0.38), RIGHT); // 22.4°: still right
        assert_eq!(stick_dirs(0.92, 0.40), UP | RIGHT); // 23.5°: up-right
    }

    #[test]
    fn hats() {
        assert_eq!(hat_dirs(0, 0, 7), UP);
        assert_eq!(hat_dirs(2, 0, 7), RIGHT);
        assert_eq!(hat_dirs(5, 0, 7), DOWN | LEFT);
        assert_eq!(hat_dirs(8, 0, 7), 0); // the null state: let go
        assert_eq!(hat_dirs(1, 1, 8), UP);
        assert_eq!(hat_dirs(15, 0, 7), 0);
    }

    #[test]
    fn buttons() {
        assert_eq!(xinput_buttons(0x1000, 0, 0), 1);
        assert_eq!(xinput_buttons(0x0020 | 0x8000, 0, 255), (1 << 8) | (1 << 3) | (1 << 7));
        assert_eq!(xinput_buttons(0, 127, 128), 1 << 7);
    }
}
