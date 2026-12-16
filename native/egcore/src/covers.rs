//! Hide chosen windows: the programs chosen in Settings are covered in recordings and instant replay wherever they
//! are on the recorded screens, following them as they move, and only where they can be seen (a window on top of
//! them isn't covered).
//!
//! Windows' own "leave this window out of captures" can only be set by a program on its own windows, so their place
//! is covered instead: FFmpeg's graph has pairs of filled boxes (drawbox) for each screen, and its zmq filter takes
//! commands for them on 127.0.0.1 while it runs. A thread here follows the windows through Windows' event hooks
//! (moves, sizes, shown, hidden, minimized, cloaked, brought to the front), works out what is visible of each chosen
//! window, and moves the covers.
//!
//! A cover never leaves its window uncovered in between: each cover is a pair of boxes. The box not in use is moved
//! to the new place and switched on, and only once FFmpeg has taken that is the old one switched off. Each step is
//! sent over several connections at once, which FFmpeg's zmq filter takes in the same frame (measured: 8 commands in
//! one frame on 8 connections, against one a frame on one).

use crate::guard;
use std::cell::RefCell;
use std::collections::HashMap;
use std::ffi::c_void;
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Graphics::Dwm::DwmGetWindowAttribute;
use windows_sys::Win32::System::Threading::*;
use windows_sys::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent, HWINEVENTHOOK};
use windows_sys::Win32::UI::HiDpi::{SetThreadDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
use windows_sys::Win32::UI::WindowsAndMessaging::*;

const DWMWA_EXTENDED_FRAME_BOUNDS: u32 = 9;
const DWMWA_CLOAKED: u32 = 14;
const WDA_MONITOR_: u32 = 1;
const WDA_EXCLUDEFROMCAPTURE_: u32 = 0x11;
const WS_EX_LAYERED_: u32 = 0x0008_0000;
const WS_EX_TRANSPARENT_: u32 = 0x0000_0020;
const MARGIN: i32 = 2; // pixels of the picture a cover goes past its window (scaling blurs an edge by a pixel)
const POOL: usize = 16; // connections to each FFmpeg graph: commands sent at once
const MAX_SLOTS: usize = 32;

/// A rectangle, right and bottom not included.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Rect {
    pub l: i32,
    pub t: i32,
    pub r: i32,
    pub b: i32,
}

impl Rect {
    pub fn new(l: i32, t: i32, r: i32, b: i32) -> Rect {
        Rect { l, t, r, b }
    }
    pub fn empty(&self) -> bool {
        self.r <= self.l || self.b <= self.t
    }
    pub fn area(&self) -> i64 {
        if self.empty() {
            0
        } else {
            (self.r - self.l) as i64 * (self.b - self.t) as i64
        }
    }
    pub fn inter(&self, o: &Rect) -> Rect {
        Rect::new(self.l.max(o.l), self.t.max(o.t), self.r.min(o.r), self.b.min(o.b))
    }
    pub fn bound(&self, o: &Rect) -> Rect {
        Rect::new(self.l.min(o.l), self.t.min(o.t), self.r.max(o.r), self.b.max(o.b))
    }
    /// What is left of self with o taken out: up to four rectangles that don't overlap.
    pub fn minus(&self, o: &Rect) -> Vec<Rect> {
        let i = self.inter(o);
        if i.empty() {
            return vec![*self];
        }
        let mut out = Vec::with_capacity(4);
        if i.t > self.t {
            out.push(Rect::new(self.l, self.t, self.r, i.t));
        }
        if i.b < self.b {
            out.push(Rect::new(self.l, i.b, self.r, self.b));
        }
        if i.l > self.l {
            out.push(Rect::new(self.l, i.t, i.l, i.b));
        }
        if i.r < self.r {
            out.push(Rect::new(i.r, i.t, self.r, i.b));
        }
        out
    }
}

/// One FFmpeg graph's picture: which part of the desktop it shows, where that lands in its frames, how many covers.
#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct CoverArea {
    pub port: i32,
    pub slots: i32,
    pub dl: i32,
    pub dt: i32,
    pub dr: i32,
    pub db: i32,
    pub fx: f64,
    pub fy: f64,
    pub fw: f64,
    pub fh: f64,
    pub w: i32,
    pub h: i32,
}

/// The visible parts (desktop pixels) mapped into an area's frame, a little larger, within the frame.
pub fn map_to_frame(a: &CoverArea, parts: &[Rect]) -> Vec<Rect> {
    let desk = Rect::new(a.dl, a.dt, a.dr, a.db);
    let (dw, dh) = ((a.dr - a.dl).max(1) as f64, (a.db - a.dt).max(1) as f64);
    let frame = Rect::new(0, 0, a.w, a.h);
    let mut out = Vec::new();
    for p in parts {
        let q = p.inter(&desk);
        if q.empty() {
            continue;
        }
        let x0 = a.fx + (q.l - a.dl) as f64 * a.fw / dw;
        let x1 = a.fx + (q.r - a.dl) as f64 * a.fw / dw;
        let y0 = a.fy + (q.t - a.dt) as f64 * a.fh / dh;
        let y1 = a.fy + (q.b - a.dt) as f64 * a.fh / dh;
        let r = Rect::new(
            x0.floor() as i32 - MARGIN,
            y0.floor() as i32 - MARGIN,
            x1.ceil() as i32 + MARGIN,
            y1.ceil() as i32 + MARGIN,
        )
        .inter(&frame);
        if !r.empty() {
            out.push(r);
        }
    }
    out
}

/// At most n rectangles covering all of rects: the two whose joining covers the least extra are joined, until few
/// enough are left (covering a little more, never less).
pub fn fit_slots(mut rects: Vec<Rect>, n: usize) -> Vec<Rect> {
    rects.retain(|r| !r.empty());
    if n == 0 {
        return Vec::new();
    }
    if rects.len() > 256 {
        // something odd (hundreds of pieces): one cover over all of them
        let all = rects.iter().skip(1).fold(rects[0], |acc, r| acc.bound(r));
        return vec![all];
    }
    // pieces inside another are dropped first
    let mut i = 0;
    while i < rects.len() {
        let r = rects[i];
        if rects.iter().enumerate().any(|(j, o)| j != i && o.inter(&r) == r && (o != &r || j < i)) {
            rects.remove(i);
        } else {
            i += 1;
        }
    }
    while rects.len() > n {
        let mut best = (i64::MAX, 0, 1);
        for a in 0..rects.len() {
            for b in a + 1..rects.len() {
                let u = rects[a].bound(&rects[b]);
                let extra = u.area() - rects[a].area() - rects[b].area() + rects[a].inter(&rects[b]).area();
                if extra < best.0 {
                    best = (extra, a, b);
                }
            }
        }
        let (_, a, b) = best;
        let u = rects[a].bound(&rects[b]);
        rects.remove(b);
        rects[a] = u;
    }
    rects
}

/// The covers in slot order, keeping a slot where its rectangle hasn't changed (so nothing is sent for it).
pub fn assign(prev: &[Option<Rect>], want: &[Rect]) -> Vec<Option<Rect>> {
    let n = prev.len();
    let mut out: Vec<Option<Rect>> = vec![None; n];
    let mut left: Vec<Rect> = Vec::new();
    for r in want {
        if let Some(i) = prev.iter().enumerate().position(|(i, p)| *p == Some(*r) && out[i].is_none()) {
            out[i] = Some(*r);
        } else {
            left.push(*r);
        }
    }
    // the rest go to the slots whose old place overlaps them most, then to free ones
    for r in left {
        let mut best: Option<(i64, usize)> = None;
        for i in 0..n {
            if out[i].is_some() {
                continue;
            }
            let score = prev[i].map(|p| p.inter(&r).area()).unwrap_or(-1);
            if best.map(|(s, _)| score > s).unwrap_or(true) {
                best = Some((score, i));
            }
        }
        if let Some((_, i)) = best {
            out[i] = Some(r);
        }
    }
    out
}

// ---------------------------------------------------------------- the windows

struct WinInfo {
    wr: RECT,
    bounds: Rect,
    cloaked: bool,
    frame: bool, // a Store app's frame (see owner_of)
    seen: Instant,
}

/// "ApplicationFrameWindow" and "Windows.UI.Core.CoreWindow", as Windows takes them.
const FRAME_CLASS: [u16; 23] = wide_lit(b"ApplicationFrameWindow");
const CORE_CLASS: [u16; 27] = wide_lit(b"Windows.UI.Core.CoreWindow");

const fn wide_lit<const N: usize>(s: &[u8]) -> [u16; N] {
    let mut out = [0u16; N];
    let mut i = 0;
    while i < s.len() {
        out[i] = s[i] as u16;
        i += 1;
    }
    out
}

/// The window whose program a window belongs to. A Store app's window is a frame of ApplicationFrameHost.exe's (the
/// same program for every Store app) with the app's own window inside it while the app runs: that one's.
fn owner_of(hwnd: HWND, frame: bool) -> HWND {
    if frame {
        let inner = unsafe { FindWindowExW(hwnd, std::ptr::null_mut(), CORE_CLASS.as_ptr(), std::ptr::null()) };
        if !inner.is_null() {
            return inner;
        }
    }
    hwnd
}

thread_local! {
    static WIN_CACHE: RefCell<HashMap<isize, WinInfo>> = RefCell::new(HashMap::new());
    static PROCS: RefCell<HashMap<u32, (isize, String)>> = RefCell::new(HashMap::new());
    static CHANGED: RefCell<Vec<isize>> = RefCell::new(Vec::new());
}

unsafe extern "system" fn collect(hwnd: HWND, lp: LPARAM) -> BOOL {
    let v = &mut *(lp as *mut Vec<isize>);
    v.push(hwnd as isize);
    1
}

/// The program's file name, lowercased. Its process is kept open while its windows are seen, so its number can't be
/// given to another program meanwhile.
fn program_of(pid: u32) -> String {
    PROCS.with(|p| {
        let mut p = p.borrow_mut();
        if let Some((_, name)) = p.get(&pid) {
            return name.clone();
        }
        let mut name = String::new();
        let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if !h.is_null() {
            let mut buf = [0u16; 1024];
            let mut n = buf.len() as u32;
            if unsafe { QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, buf.as_mut_ptr(), &mut n) } != 0 {
                let full = String::from_utf16_lossy(&buf[..n as usize]);
                name = full.rsplit(['\\', '/']).next().unwrap_or("").to_lowercase();
            }
            p.insert(pid, (h as isize, name.clone()));
        }
        name
    })
}

fn forget_programs(seen: &[u32]) {
    PROCS.with(|p| {
        p.borrow_mut().retain(|pid, (h, _)| {
            let keep = seen.contains(pid);
            if !keep {
                unsafe { CloseHandle(*h as HANDLE) };
            }
            keep
        })
    });
}

/// Where a window is as it is seen (without the invisible borders it has for resizing), whether it's cloaked (on
/// another virtual desktop, or a suspended app) and whether it's a Store app's frame: asked of the window manager
/// only when the window has moved or changed, otherwise remembered.
fn window_info(hwnd: HWND, wr: RECT, now: Instant) -> (Rect, bool, bool) {
    let key = hwnd as isize;
    let changed = CHANGED.with(|c| c.borrow().contains(&key));
    let cached = WIN_CACHE.with(|c| {
        c.borrow().get(&key).and_then(|w| {
            let same = w.wr.left == wr.left && w.wr.top == wr.top && w.wr.right == wr.right && w.wr.bottom == wr.bottom;
            if same && !changed && now.duration_since(w.seen) < Duration::from_secs(2) {
                Some((w.bounds, w.cloaked, w.frame))
            } else {
                None
            }
        })
    });
    if let Some(v) = cached {
        return v;
    }
    let mut r = RECT { left: 0, top: 0, right: 0, bottom: 0 };
    let ok = unsafe {
        DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS as _, &mut r as *mut RECT as *mut c_void, 16)
    } >= 0;
    let bounds = if ok { Rect::new(r.left, r.top, r.right, r.bottom) } else { Rect::new(wr.left, wr.top, wr.right, wr.bottom) };
    let mut cl = 0u32;
    let cloaked =
        unsafe { DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED as _, &mut cl as *mut u32 as *mut c_void, 4) } >= 0 && cl != 0;
    let mut class = [0u16; 32];
    let n = unsafe { GetClassNameW(hwnd, class.as_mut_ptr(), class.len() as i32) } as usize;
    let frame = n == FRAME_CLASS.len() - 1 && class[..n] == FRAME_CLASS[..n];
    WIN_CACHE.with(|c| {
        c.borrow_mut().insert(key, WinInfo { wr, bounds, cloaked, frame, seen: now });
    });
    (bounds, cloaked, frame)
}

/// Whether a window hides what is behind it in a capture: shown in captures, and not see-through.
fn opaque(hwnd: HWND, ex: u32) -> bool {
    if ex & WS_EX_TRANSPARENT_ != 0 {
        return false;
    }
    if ex & WS_EX_LAYERED_ != 0 {
        let (mut key, mut alpha, mut flags) = (0u32, 0u8, 0u32);
        let ok = unsafe { GetLayeredWindowAttributes(hwnd, &mut key, &mut alpha, &mut flags) } != 0;
        // drawn with see-through pixels of its own (UpdateLayeredWindow, which this can't read), or faded, or
        // with a see-through colour: not opaque
        if !ok || flags & LWA_COLORKEY != 0 || (flags & LWA_ALPHA != 0 && alpha < 255) {
            return false;
        }
    }
    true
}

/// The visible parts of the chosen programs' windows, in desktop pixels, not overlapping.
pub fn visible(names: &[String]) -> Vec<Rect> {
    let mut hwnds: Vec<isize> = Vec::with_capacity(512);
    unsafe { EnumWindows(Some(collect), &mut hwnds as *mut Vec<isize> as LPARAM) };
    let now = Instant::now();
    let mut above: Vec<Rect> = Vec::new(); // what is in front, top first
    let mut out: Vec<Rect> = Vec::new();
    let mut pids: Vec<u32> = Vec::new();
    let mut alive: Vec<isize> = Vec::with_capacity(hwnds.len());
    for &k in &hwnds {
        let hwnd = k as HWND;
        unsafe {
            if IsWindowVisible(hwnd) == 0 || IsIconic(hwnd) != 0 {
                continue;
            }
        }
        let mut wr = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if unsafe { GetWindowRect(hwnd, &mut wr) } == 0 || wr.right <= wr.left || wr.bottom <= wr.top {
            continue;
        }
        alive.push(k);
        let (bounds, cloaked, frame) = window_info(hwnd, wr, now);
        if cloaked || bounds.empty() {
            continue;
        }
        let mut aff = 0u32;
        unsafe { GetWindowDisplayAffinity(hwnd, &mut aff) };
        if aff == WDA_EXCLUDEFROMCAPTURE_ {
            continue; // not in captures at all: neither covered nor in front of anything
        }
        let mut pid = 0u32;
        unsafe { GetWindowThreadProcessId(owner_of(hwnd, frame), &mut pid) };
        let chosen = pid != 0 && {
            if !pids.contains(&pid) {
                pids.push(pid);
            }
            let name = program_of(pid);
            !name.is_empty() && names.iter().any(|n| *n == name)
        };
        if chosen && aff != WDA_MONITOR_ {
            let mut parts = vec![bounds];
            for o in &above {
                if parts.is_empty() {
                    break;
                }
                parts = parts.iter().flat_map(|p| p.minus(o)).collect();
            }
            out.extend(parts);
            above.push(bounds); // whatever is behind it is covered where it is anyway
        } else if chosen || opaque(hwnd, unsafe { GetWindowLongW(hwnd, GWL_EXSTYLE) } as u32) {
            above.push(bounds);
        }
    }
    forget_programs(&pids);
    WIN_CACHE.with(|c| c.borrow_mut().retain(|k, _| alive.contains(k)));
    CHANGED.with(|c| c.borrow_mut().clear());
    out
}

/// The covers for each area now: slots × (x, y, w, h), w = 0 where a slot is free.
pub fn plan(names: &[String], areas: &[CoverArea]) -> Vec<Vec<Option<Rect>>> {
    let parts = visible(names);
    areas
        .iter()
        .map(|a| {
            let n = (a.slots.max(0) as usize).min(MAX_SLOTS);
            let rects = fit_slots(map_to_frame(a, &parts), n);
            let mut v: Vec<Option<Rect>> = rects.into_iter().map(Some).collect();
            v.resize(n, None);
            v
        })
        .collect()
}

// ---------------------------------------------------------------- ZMTP 3, a REQ socket (only what FFmpeg needs)

struct Conn {
    s: TcpStream,
}

fn patient_read(s: &mut TcpStream, buf: &mut [u8], stop: &AtomicBool) -> io::Result<()> {
    let mut got = 0;
    while got < buf.len() {
        match s.read(&mut buf[got..]) {
            Ok(0) => return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "closed")),
            Ok(n) => got += n,
            Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {
                if stop.load(Ordering::Relaxed) {
                    return Err(io::Error::new(io::ErrorKind::Interrupted, "stopped"));
                }
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

fn frame_bytes(body: &[u8], more: bool, command: bool) -> Vec<u8> {
    let flags = (more as u8) | if command { 4 } else { 0 };
    let mut v = Vec::with_capacity(body.len() + 9);
    if body.len() > 255 {
        v.push(flags | 2);
        v.extend_from_slice(&(body.len() as u64).to_be_bytes());
    } else {
        v.push(flags);
        v.push(body.len() as u8);
    }
    v.extend_from_slice(body);
    v
}

impl Conn {
    fn open(port: u16, stop: &AtomicBool) -> io::Result<Conn> {
        let addr = SocketAddr::from(([127, 0, 0, 1], port));
        let s = TcpStream::connect_timeout(&addr, Duration::from_millis(500))?;
        s.set_nodelay(true)?;
        s.set_read_timeout(Some(Duration::from_millis(200)))?;
        let mut c = Conn { s };
        let mut greet = [0u8; 64];
        greet[0] = 0xFF;
        greet[9] = 0x7F;
        greet[10] = 3;
        greet[12..16].copy_from_slice(b"NULL");
        c.s.write_all(&greet)?;
        let mut peer = [0u8; 64];
        patient_read(&mut c.s, &mut peer, stop)?;
        if peer[0] != 0xFF || peer[9] != 0x7F || peer[10] < 3 || &peer[12..16] != b"NULL" {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "not ZMTP 3"));
        }
        let mut ready = Vec::new();
        ready.push(5u8);
        ready.extend_from_slice(b"READY");
        ready.push(11u8);
        ready.extend_from_slice(b"Socket-Type");
        ready.extend_from_slice(&3u32.to_be_bytes());
        ready.extend_from_slice(b"REQ");
        c.s.write_all(&frame_bytes(&ready, false, true))?;
        let (flags, body) = c.read_frame(stop)?;
        if flags & 4 == 0 || body.len() < 6 || &body[1..6] != b"READY" {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "no READY"));
        }
        Ok(c)
    }

    fn read_frame(&mut self, stop: &AtomicBool) -> io::Result<(u8, Vec<u8>)> {
        let mut f = [0u8; 1];
        patient_read(&mut self.s, &mut f, stop)?;
        let n = if f[0] & 2 != 0 {
            let mut b = [0u8; 8];
            patient_read(&mut self.s, &mut b, stop)?;
            u64::from_be_bytes(b)
        } else {
            let mut b = [0u8; 1];
            patient_read(&mut self.s, &mut b, stop)?;
            b[0] as u64
        };
        if n > 1 << 20 {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "frame too large"));
        }
        let mut body = vec![0u8; n as usize];
        patient_read(&mut self.s, &mut body, stop)?;
        Ok((f[0], body))
    }

    fn send(&mut self, text: &str) -> io::Result<()> {
        let mut msg = vec![1u8, 0u8]; // the empty frame a REQ socket puts first
        msg.extend_from_slice(&frame_bytes(text.as_bytes(), false, false));
        self.s.write_all(&msg)
    }

    /// The reply's last frame: FFmpeg's "0 …" when the command was taken.
    fn reply(&mut self, stop: &AtomicBool) -> io::Result<Vec<u8>> {
        loop {
            let (flags, body) = self.read_frame(stop)?;
            if flags & 1 == 0 {
                return Ok(body);
            }
        }
    }
}

// ---------------------------------------------------------------- one graph's covers

#[derive(Clone, Copy, Default, PartialEq)]
struct BoxState {
    r: Rect,
    on: bool,
}

struct AreaShared {
    want: Mutex<(u64, Vec<Option<Rect>>)>,
    wake: Condvar,
}

fn send_wave(conns: &mut Vec<Conn>, cmds: &[String], stop: &AtomicBool) -> io::Result<()> {
    for chunk in cmds.chunks(conns.len().max(1)) {
        for (c, cmd) in conns.iter_mut().zip(chunk) {
            c.send(cmd)?;
        }
        for c in conns.iter_mut().take(chunk.len()) {
            let r = c.reply(stop)?;
            COMMANDS.fetch_add(1, Ordering::Relaxed);
            if !r.starts_with(b"0 ") {
                REFUSED.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
    Ok(())
}

fn box_cmds(name: &str, from: &BoxState, to: Rect) -> Vec<String> {
    let mut v = Vec::new();
    let (x, y, w, h) = (to.l, to.t, (to.r - to.l).max(1), (to.b - to.t).max(1));
    if from.r.l != x {
        v.push(format!("drawbox@{name} x {x}"));
    }
    if from.r.t != y {
        v.push(format!("drawbox@{name} y {y}"));
    }
    if from.r.r - from.r.l != w {
        v.push(format!("drawbox@{name} w {w}"));
    }
    if from.r.b - from.r.t != h {
        v.push(format!("drawbox@{name} h {h}"));
    }
    v
}

fn area_thread(port: u16, n: usize, shared: Arc<AreaShared>, initial: Vec<Option<Rect>>, stop: Arc<AtomicBool>) {
    let off = Rect::new(0, 0, 2, 2);
    // each slot's two boxes as the graph has them: the first one on where the slot was covered at the start
    let mut boxes: Vec<[BoxState; 2]> = initial
        .iter()
        .map(|r| match r {
            Some(r) => [BoxState { r: *r, on: true }, BoxState { r: off, on: false }],
            None => [BoxState { r: off, on: false }, BoxState { r: off, on: false }],
        })
        .collect();
    boxes.resize(n, [BoxState { r: off, on: false }; 2]);
    let mut done_version = 0u64;
    let mut conns: Vec<Conn> = Vec::new();
    while !stop.load(Ordering::Relaxed) {
        let (version, want) = {
            let mut g = shared.want.lock().unwrap_or_else(|e| e.into_inner());
            while g.0 == done_version && !stop.load(Ordering::Relaxed) {
                g = shared.wake.wait_timeout(g, Duration::from_millis(250)).unwrap_or_else(|e| e.into_inner()).0;
            }
            (g.0, g.1.clone())
        };
        if stop.load(Ordering::Relaxed) {
            break;
        }
        if conns.len() < POOL {
            match Conn::open(port, &stop) {
                Ok(c) => {
                    conns.push(c);
                    while conns.len() < POOL {
                        match Conn::open(port, &stop) {
                            Ok(c) => conns.push(c),
                            Err(_) => break,
                        }
                    }
                    CONNECTED.fetch_add(1, Ordering::Relaxed);
                }
                Err(_) => {
                    std::thread::sleep(Duration::from_millis(100)); // FFmpeg isn't listening yet
                    continue;
                }
            }
        }
        let t0 = Instant::now();
        // 1: the boxes not in use moved to their new places, while off
        let mut w1 = Vec::new();
        let mut w2 = Vec::new();
        let mut w3 = Vec::new();
        let mut next = boxes.clone();
        for i in 0..n {
            let target = want.get(i).copied().flatten();
            let [a, b] = boxes[i];
            let on = if a.on { Some(0) } else if b.on { Some(1) } else { None };
            match (target, on) {
                (Some(r), Some(k)) if boxes[i][k].r == r => {}
                (Some(r), on) => {
                    let spare = match on {
                        Some(0) => 1,
                        _ => 0,
                    };
                    let name = format!("hide{i}{}", if spare == 0 { 'a' } else { 'b' });
                    w1.extend(box_cmds(&name, &boxes[i][spare], r));
                    w2.push(format!("drawbox@{name} enable 1"));
                    next[i][spare] = BoxState { r, on: true };
                    if let Some(k) = on {
                        let old = format!("hide{i}{}", if k == 0 { 'a' } else { 'b' });
                        w3.push(format!("drawbox@{old} enable 0"));
                        next[i][k].on = false;
                    }
                }
                (None, Some(k)) => {
                    let old = format!("hide{i}{}", if k == 0 { 'a' } else { 'b' });
                    w3.push(format!("drawbox@{old} enable 0"));
                    next[i][k].on = false;
                }
                (None, None) => {}
            }
        }
        // the spare boxes are moved and switched on together: should those land in two frames, a box shows for one
        // frame where it was or half moved, which only covers more; the old boxes go off only after
        w1.extend(w2);
        let mut ok = true;
        for wave in [&w1, &w3] {
            if wave.is_empty() {
                continue;
            }
            if send_wave(&mut conns, wave, &stop).is_err() {
                ok = false;
                break;
            }
        }
        if ok {
            boxes = next;
            done_version = version;
            LAST_US.store(t0.elapsed().as_micros() as u64, Ordering::Relaxed);
        } else {
            // FFmpeg went (or is stopping): the state of the boxes isn't known any more, so start over
            conns.clear();
            if !stop.load(Ordering::Relaxed) {
                std::thread::sleep(Duration::from_millis(100));
            }
            break;
        }
    }
}

// ---------------------------------------------------------------- the tracker

static RUNNING: Mutex<Option<Tracker>> = Mutex::new(None);
static NAMES: Mutex<Vec<String>> = Mutex::new(Vec::new()); // the programs covered, changed while it runs
static DIRTY: AtomicBool = AtomicBool::new(true);
static TRACK_TID: AtomicU32 = AtomicU32::new(0);
static COMPUTES: AtomicU64 = AtomicU64::new(0);
static COMMANDS: AtomicU64 = AtomicU64::new(0);
static REFUSED: AtomicU64 = AtomicU64::new(0);
static CONNECTED: AtomicU64 = AtomicU64::new(0);
static LAST_US: AtomicU64 = AtomicU64::new(0);
static EVENTS: AtomicU64 = AtomicU64::new(0);

struct Tracker {
    stop: Arc<AtomicBool>,
    threads: Vec<JoinHandle<()>>,
}

unsafe extern "system" fn on_event(_h: HWINEVENTHOOK, event: u32, hwnd: HWND, obj: i32, child: i32, _t: u32, _ms: u32) {
    EVENTS.fetch_add(1, Ordering::Relaxed);
    let system = event < 0x8000;
    if !system {
        if obj != 0 || child != 0 || hwnd.is_null() || GetAncestor(hwnd, GA_ROOT) != hwnd {
            return; // a caret, a cursor, a control inside a window: nothing moved
        }
    }
    if !hwnd.is_null() {
        CHANGED.with(|c| {
            let mut c = c.borrow_mut();
            if c.len() < 4096 {
                c.push(hwnd as isize);
            }
        });
    }
    DIRTY.store(true, Ordering::Relaxed);
}

fn track(areas: Vec<CoverArea>, shared: Vec<Arc<AreaShared>>, stop: Arc<AtomicBool>) {
    follow_test_desktop();
    unsafe { SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
    TRACK_TID.store(unsafe { GetCurrentThreadId() }, Ordering::Relaxed);
    let mut msg: MSG = unsafe { std::mem::zeroed() };
    unsafe { PeekMessageW(&mut msg, std::ptr::null_mut(), 0, 0, PM_NOREMOVE) }; // the thread's message queue
    // foreground, move/size start and end, minimize start and end; shown, hidden, destroyed, z-order; moved; cloaked
    let ranges = [(0x0003u32, 0x0003u32), (0x000A, 0x000B), (0x0016, 0x0017), (0x8001, 0x8004), (0x800B, 0x800B),
                  (0x8017, 0x8018)];
    let hooks: Vec<HWINEVENTHOOK> = ranges
        .iter()
        .map(|&(a, b)| unsafe { SetWinEventHook(a, b, std::ptr::null_mut(), Some(on_event), 0, 0, WINEVENT_OUTOFCONTEXT) })
        .collect();
    let mut last = Instant::now() - Duration::from_secs(1);
    let mut prev: Vec<Vec<Option<Rect>>> = areas.iter().map(|a| vec![None; (a.slots.max(0) as usize).min(MAX_SLOTS)]).collect();
    let mut versions = vec![0u64; areas.len()];
    let mut first = true;
    while !stop.load(Ordering::Relaxed) {
        let since = last.elapsed();
        let dirty = DIRTY.load(Ordering::Relaxed);
        let due = if dirty { Duration::from_millis(8).saturating_sub(since) } else { Duration::from_millis(250).saturating_sub(since) };
        if !due.is_zero() {
            unsafe { MsgWaitForMultipleObjectsEx(0, std::ptr::null(), due.as_millis().max(1) as u32, QS_ALLINPUT, MWMO_INPUTAVAILABLE) };
        }
        unsafe {
            while PeekMessageW(&mut msg, std::ptr::null_mut(), 0, 0, PM_REMOVE) != 0 {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
        if stop.load(Ordering::Relaxed) {
            break;
        }
        let since = last.elapsed();
        if !(DIRTY.load(Ordering::Relaxed) && since >= Duration::from_millis(8)) && since < Duration::from_millis(250) {
            continue;
        }
        DIRTY.store(false, Ordering::Relaxed);
        last = Instant::now();
        COMPUTES.fetch_add(1, Ordering::Relaxed);
        let names = NAMES.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let parts = if names.is_empty() { Vec::new() } else { visible(&names) };
        for (i, a) in areas.iter().enumerate() {
            let n = prev[i].len();
            let rects = fit_slots(map_to_frame(a, &parts), n);
            let slots = assign(&prev[i], &rects);
            if slots != prev[i] || first {
                prev[i] = slots.clone();
                versions[i] += 1;
                let mut g = shared[i].want.lock().unwrap_or_else(|e| e.into_inner());
                *g = (versions[i], slots);
                shared[i].wake.notify_all();
            }
        }
        first = false;
    }
    for h in hooks {
        if !h.is_null() {
            unsafe { UnhookWinEvent(h) };
        }
    }
    forget_programs(&[]);
    WIN_CACHE.with(|c| c.borrow_mut().clear());
    TRACK_TID.store(0, Ordering::Relaxed);
}

/// For tests: EGCORE_COVERS_DESKTOP names a desktop (one nobody sees) whose windows are followed instead of the
/// screen's, so a test can make and move windows without showing any. Called first on a thread of its own.
fn follow_test_desktop() {
    use windows_sys::Win32::System::StationsAndDesktops::{OpenDesktopW, SetThreadDesktop};
    if let Ok(name) = std::env::var("EGCORE_COVERS_DESKTOP") {
        let w: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
        // DESKTOP_READOBJECTS | DESKTOP_HOOKCONTROL | DESKTOP_ENUMERATE
        let h = unsafe { OpenDesktopW(w.as_ptr(), 0, 0, 0x0001 | 0x0008 | 0x0040) };
        if !h.is_null() {
            unsafe { SetThreadDesktop(h) };
        }
    }
}

// ---------------------------------------------------------------- what Python calls

unsafe fn names_from(p: *const u16) -> Vec<String> {
    if p.is_null() {
        return Vec::new();
    }
    let mut n = 0usize;
    while *p.add(n) != 0 && n < 1 << 16 {
        n += 1;
    }
    let s = String::from_utf16_lossy(std::slice::from_raw_parts(p, n));
    s.split('\n').map(|x| x.trim().to_lowercase()).filter(|x| !x.is_empty()).collect()
}

unsafe fn areas_from(p: *const CoverArea, n: i32) -> Vec<CoverArea> {
    if p.is_null() || n <= 0 || n > 16 {
        return Vec::new();
    }
    std::slice::from_raw_parts(p, n as usize).to_vec()
}

/// The visible parts of the chosen programs' windows now: up to cap rectangles (left, top, right, bottom, in
/// desktop pixels) into out; the number found (more than cap when they didn't all fit), or -1.
#[no_mangle]
pub unsafe extern "C" fn egv_visible(names: *const u16, out: *mut i32, cap: i32) -> i32 {
    guard(-1, || {
        let names = names_from(names);
        let parts = std::thread::scope(|s| s.spawn(|| {
            follow_test_desktop();
            SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let v = visible(&names);
            forget_programs(&[]);
            v
        }).join().unwrap_or_default());
        if !out.is_null() {
            for (i, r) in parts.iter().take(cap.max(0) as usize).enumerate() {
                let o = out.add(i * 4);
                *o = r.l;
                *o.add(1) = r.t;
                *o.add(2) = r.r;
                *o.add(3) = r.b;
            }
        }
        parts.len() as i32
    })
}

/// The covers each area's graph starts with: for each area, slots × (x, y, w, h) into out (w = 0: a free slot).
#[no_mangle]
pub unsafe extern "C" fn egv_plan(names: *const u16, areas: *const CoverArea, n: i32, out: *mut i32) -> i32 {
    guard(-1, || {
        let names = names_from(names);
        let areas = areas_from(areas, n);
        if areas.is_empty() || out.is_null() {
            return -1;
        }
        let plans = std::thread::scope(|s| s.spawn(|| {
            follow_test_desktop();
            SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let p = plan(&names, &areas);
            forget_programs(&[]);
            p
        }).join().unwrap_or_default());
        let mut k = 0usize;
        for (a, slots) in areas.iter().zip(plans.iter()) {
            for i in 0..(a.slots.max(0) as usize).min(MAX_SLOTS) {
                let r = slots.get(i).copied().flatten();
                let v = r.map(|r| [r.l, r.t, r.r - r.l, r.b - r.t]).unwrap_or([0, 0, 0, 0]);
                for x in v {
                    *out.add(k) = x;
                    k += 1;
                }
            }
        }
        0
    })
}

/// Starts following the windows for the graphs in areas, whose covers start as in initial (as egv_plan gave).
/// Stops what ran before. 0, or -1.
#[no_mangle]
pub unsafe extern "C" fn egv_start(names: *const u16, areas: *const CoverArea, n: i32, initial: *const i32) -> i32 {
    guard(-1, || {
        egv_stop();
        let names = names_from(names);
        let areas = areas_from(areas, n);
        if areas.is_empty() || names.is_empty() {
            return -1;
        }
        let stop = Arc::new(AtomicBool::new(false));
        let mut threads = Vec::new();
        let mut shared = Vec::new();
        let mut k = 0usize;
        for a in &areas {
            let slots = (a.slots.max(0) as usize).min(MAX_SLOTS);
            let mut init = Vec::with_capacity(slots);
            for _ in 0..slots {
                let v = if initial.is_null() { [0; 4] } else { [*initial.add(k), *initial.add(k + 1), *initial.add(k + 2), *initial.add(k + 3)] };
                k += 4;
                init.push(if v[2] > 0 && v[3] > 0 { Some(Rect::new(v[0], v[1], v[0] + v[2], v[1] + v[3])) } else { None });
            }
            let sh = Arc::new(AreaShared { want: Mutex::new((0, init.clone())), wake: Condvar::new() });
            shared.push(sh.clone());
            let (st, port) = (stop.clone(), a.port as u16);
            threads.push(std::thread::Builder::new().name("covers: send".into()).spawn(move || {
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| area_thread(port, slots, sh, init, st)));
            }).ok());
        }
        let st = stop.clone();
        let ar = areas.clone();
        *NAMES.lock().unwrap_or_else(|e| e.into_inner()) = names;
        threads.push(std::thread::Builder::new().name("covers: windows".into()).spawn(move || {
            let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| track(ar, shared, st)));
        }).ok());
        DIRTY.store(true, Ordering::Relaxed);
        *RUNNING.lock().unwrap_or_else(|e| e.into_inner()) =
            Some(Tracker { stop, threads: threads.into_iter().flatten().collect() });
        0
    })
}

/// The programs covered from now on, while it runs (none: every cover off).
#[no_mangle]
pub unsafe extern "C" fn egv_names(names: *const u16) {
    guard((), || {
        *NAMES.lock().unwrap_or_else(|e| e.into_inner()) = names_from(names);
        DIRTY.store(true, Ordering::Relaxed);
        let tid = TRACK_TID.load(Ordering::Relaxed);
        if tid != 0 {
            PostThreadMessageW(tid, WM_NULL, 0, 0);
        }
    })
}

/// Stops following windows; returns once its threads have ended.
#[no_mangle]
pub extern "C" fn egv_stop() {
    guard((), || {
        let t = RUNNING.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(t) = t {
            t.stop.store(true, Ordering::Relaxed);
            let tid = TRACK_TID.load(Ordering::Relaxed);
            if tid != 0 {
                unsafe { PostThreadMessageW(tid, WM_NULL, 0, 0) };
            }
            for h in t.threads {
                let _ = h.join();
            }
        }
    })
}

/// Counts since loading: [times worked out, commands sent, commands refused, graphs connected, the last change's
/// microseconds, window events seen].
#[no_mangle]
pub unsafe extern "C" fn egv_stats(out: *mut f64) {
    guard((), || {
        if out.is_null() {
            return;
        }
        let v = [COMPUTES.load(Ordering::Relaxed), COMMANDS.load(Ordering::Relaxed), REFUSED.load(Ordering::Relaxed),
                 CONNECTED.load(Ordering::Relaxed), LAST_US.load(Ordering::Relaxed), EVENTS.load(Ordering::Relaxed)];
        for (i, x) in v.iter().enumerate() {
            *out.add(i) = *x as f64;
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn minus_covers_everything_left() {
        let a = Rect::new(0, 0, 100, 80);
        let o = Rect::new(30, 20, 60, 50);
        let parts = a.minus(&o);
        assert_eq!(parts.iter().map(|p| p.area()).sum::<i64>(), a.area() - o.area());
        for (i, p) in parts.iter().enumerate() {
            assert!(p.inter(&o).empty());
            for q in &parts[i + 1..] {
                assert!(p.inter(q).empty());
            }
        }
        assert_eq!(a.minus(&Rect::new(200, 200, 300, 300)), vec![a]);
        assert!(a.minus(&Rect::new(-5, -5, 200, 200)).is_empty());
    }

    #[test]
    fn every_pixel_checked() {
        // a window behind three others: the pixels left are exactly those not under any of them
        let w = Rect::new(10, 10, 70, 50);
        let os = [Rect::new(0, 0, 30, 30), Rect::new(50, 20, 90, 40), Rect::new(25, 35, 55, 60)];
        let mut parts = vec![w];
        for o in &os {
            parts = parts.iter().flat_map(|p| p.minus(o)).collect();
        }
        for y in 0..100 {
            for x in 0..100 {
                let px = Rect::new(x, y, x + 1, y + 1);
                let want = !w.inter(&px).empty() && os.iter().all(|o| o.inter(&px).empty());
                let got = parts.iter().filter(|p| !p.inter(&px).empty()).count();
                assert_eq!(got, want as usize, "pixel {x},{y}");
            }
        }
    }

    #[test]
    fn fitting_never_uncovers() {
        let mut rs = Vec::new();
        for i in 0..20 {
            rs.push(Rect::new(i * 13 % 200, i * 7 % 120, i * 13 % 200 + 15 + i, i * 7 % 120 + 9 + i));
        }
        for n in [1usize, 2, 4, 8, 16, 32] {
            let f = fit_slots(rs.clone(), n);
            assert!(f.len() <= n);
            for r in &rs {
                let mut left = vec![*r];
                for c in &f {
                    left = left.iter().flat_map(|p| p.minus(c)).collect();
                }
                assert!(left.is_empty(), "uncovered with {n} slots");
            }
        }
    }

    #[test]
    fn mapping_scales_and_grows() {
        let a = CoverArea { port: 0, slots: 8, dl: 1920, dt: 0, dr: 3840, db: 1080, fx: 0.0, fy: 0.0, fw: 1280.0,
                            fh: 720.0, w: 1280, h: 720 };
        let m = map_to_frame(&a, &[Rect::new(1920 + 300, 150, 1920 + 600, 450), Rect::new(0, 0, 100, 100)]);
        assert_eq!(m, vec![Rect::new(200 - MARGIN, 100 - MARGIN, 400 + MARGIN, 300 + MARGIN)]);
        let edge = map_to_frame(&a, &[Rect::new(3800, 1000, 3900, 1200)]);
        assert_eq!(edge, vec![Rect::new(1253 - MARGIN, 666 - MARGIN, 1280, 720)]);
    }

    #[test]
    fn assignment_keeps_unchanged_slots() {
        let p = vec![Some(Rect::new(0, 0, 10, 10)), Some(Rect::new(20, 0, 30, 10)), None];
        let a = assign(&p, &[Rect::new(20, 0, 30, 10), Rect::new(5, 5, 15, 15)]);
        assert_eq!(a[1], Some(Rect::new(20, 0, 30, 10)));
        assert_eq!(a[0], Some(Rect::new(5, 5, 15, 15)));
        assert_eq!(a[2], None);
    }
}
