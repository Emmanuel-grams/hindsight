//! Sound devices and captures through WASAPI (egcapture.c's devices, captures and live meters): what an input device
//! takes in, what an output device plays (loopback), and one program's sound (process loopback).
//!
//! Capture keeps the device's own samples byte for byte: in shared mode the format Windows mixes in (32-bit float at
//! the device's rate), in exclusive mode the converter's own (16, 24 or 32-bit integers). Raw mode asks Windows to
//! leave out its effects (noise suppression, Voice Clarity, automatic gain, echo cancelling) where the driver allows
//! it. Loopback captures what an output device plays; when nothing plays Windows sends nothing, so silence is put in
//! its place to keep the clock.
//!
//! Threads: the callers' (Python's, and Hindsight's native sound feed), and one per capture that opens the device,
//! takes its packets, writes them into a ring and feeds the meter. The callers read the ring when they like; nothing
//! waits on them.
//!
//! Python holds a capture by a number, not a pointer: the number finds an `Arc<Capture>` in a registry, so a capture
//! closed on one thread while another reads it, meters it or asks its clock is only freed once the last of them is
//! done (the 1.1.0 crash was a read of a capture freed under it). A number that was closed, or never was, does nothing.
//!
//! What it gives is the C's to the bit (the meters and spectra too), with one difference on purpose: the live meter
//! no longer stops and starts again from silence at random while someone watches it (a bug in the C's idle test, see
//! `Capture::idle`).

use super::dsp::cmath::c_i64;
use super::meter::Meter;
use super::win::{finish, lock, mm_task, mm_untask, proc_address, ComScope, Event};
use crate::{guard, now};
use std::collections::BTreeMap;
use std::ffi::c_void;
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU32, AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::{Arc, Mutex, OnceLock, PoisonError, RwLock};
use std::thread::JoinHandle;
use std::time::Duration;
use windows::core::{Interface, IUnknown, GUID, HRESULT, PCWSTR, PROPVARIANT};
use windows::Win32::Foundation::{BOOL, HANDLE as WinHandle};
use windows::Win32::Media::Audio::{
    eCapture, eCommunications, eConsole, eRender, AudioCategory_Other, AudioClientProperties, AudioSessionState,
    AudioSessionStateActive, EDataFlow, IActivateAudioInterfaceAsyncOperation, IActivateAudioInterfaceCompletionHandler,
    IActivateAudioInterfaceCompletionHandler_Impl, IAudioCaptureClient, IAudioClient, IAudioClient2,
    IAudioSessionControl, IAudioSessionControl2, IAudioSessionManager2, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
    AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY, AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED,
    AUDCLNT_E_DEVICE_INVALIDATED, AUDCLNT_E_DEVICE_IN_USE, AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED,
    AUDCLNT_E_SERVICE_NOT_RUNNING, AUDCLNT_E_UNSUPPORTED_FORMAT, AUDCLNT_SHAREMODE, AUDCLNT_SHAREMODE_EXCLUSIVE,
    AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, AUDCLNT_STREAMFLAGS_LOOPBACK,
    AUDCLNT_STREAMOPTIONS_RAW, AUDCLNT_S_BUFFER_EMPTY, DEVICE_STATE_ACTIVE, WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
    WAVEFORMATEXTENSIBLE_0,
};
use windows::Win32::System::Com::{
    CoCreateInstance, CoTaskMemFree, CLSCTX_ALL, STGM_READ,
};
use windows::Win32::UI::Shell::PropertiesSystem::{IPropertyStore, PROPERTYKEY};
use windows_sys::Win32::Foundation::{HANDLE, WAIT_OBJECT_0};
use windows_sys::Win32::Storage::FileSystem::ReadFile;
use windows_sys::Win32::System::SystemInformation::GetTickCount;
use windows_sys::Win32::System::Threading::{WaitForMultipleObjects, WaitForSingleObject};

const HIST: usize = 65536; // frames kept for the spectrum, as left and right floats
const METER_IDLE_MS: u32 = 2500; // the meter and spectrum run only this long after someone last asked for them
const RING_SECONDS: i64 = 8;
const SILENCE_CHUNK: i64 = 4800; // silence goes in this many frames at a time
const HANDLE_BASE: usize = 0xCA_0000_0000; // captures' numbers start here: easy to tell from other handles

const NAME: PROPERTYKEY = key(0xA45C254E_DF1C_4EFD_8020_67D146A850E0, 14); // the device's friendly name
const ADAPTER: PROPERTYKEY = key(0x026E516E_B814_414B_83CD_856D6FEF4822, 2); // the adapter's friendly name
const DEVFORMAT: PROPERTYKEY = key(0xF19F064D_082C_4E27_BC73_6882A1BB8E4C, 0); // "Default format" in Sound settings
const FORMFACTOR: PROPERTYKEY = key(0x1DA5D803_D492_4EDD_8C23_E0C0FFEE7F0E, 0);
const RAWOK: PROPERTYKEY = key(0x8943B373_388C_4395_B557_BC6DBAFFAFDB, 2); // raw processing supported
const SUB_FLOAT: GUID = GUID::from_u128(0x00000003_0000_0010_8000_00AA00389B71);
const SUB_PCM: GUID = GUID::from_u128(0x00000001_0000_0010_8000_00AA00389B71);
const TAG_FLOAT: u16 = 3;
const VT_I4: u16 = 3;
const VT_BOOL: u16 = 11;
const VT_UI4: u16 = 19;
const VT_LPWSTR: u16 = 31;
const VT_BLOB: u16 = 65;
const TAG_EXTENSIBLE: u16 = 0xFFFE;

const S_OK: HRESULT = HRESULT(0);
const E_FAIL: HRESULT = HRESULT(0x80004005_u32 as i32);
const E_NOTIMPL: HRESULT = HRESULT(0x80004001_u32 as i32);
const E_NOINTERFACE: HRESULT = HRESULT(0x80004002_u32 as i32);
const E_POINTER: HRESULT = HRESULT(0x80004003_u32 as i32);
const E_PENDING: HRESULT = HRESULT(0x8000000A_u32 as i32);
const E_OUTOFMEMORY: HRESULT = HRESULT(0x8007000E_u32 as i32);
const E_TIMEOUT: HRESULT = HRESULT(0x800705B4_u32 as i32); // HRESULT_FROM_WIN32(ERROR_TIMEOUT)
const NO_ANSWER: &str = "The device didn't answer";

const fn key(fmtid: u128, pid: u32) -> PROPERTYKEY {
    PROPERTYKEY { fmtid: GUID::from_u128(fmtid), pid }
}

// ---------------------------------------------------------------- small Windows helpers

/// A property's value (windows-core's PROPVARIANT clears itself when dropped).
struct Prop(PROPVARIANT);

impl Prop {
    fn get(ps: &IPropertyStore, key: &PROPERTYKEY) -> Option<Prop> {
        unsafe { ps.GetValue(key) }.ok().map(Prop)
    }
    fn vt(&self) -> u16 {
        unsafe { self.0.as_raw().Anonymous.Anonymous.vt }
    }
    fn data(&self) -> &windows_core::imp::PROPVARIANT_0_0_0 {
        unsafe { &self.0.as_raw().Anonymous.Anonymous.Anonymous }
    }
}

/// Up to max UTF-16 units of a string that ends with a 0 (wcsncpy's reading).
unsafe fn wide_n(p: *const u16, max: usize) -> Vec<u16> {
    let mut v = Vec::new();
    if p.is_null() {
        return v;
    }
    while v.len() < max {
        let c = unsafe { *p.add(v.len()) };
        if c == 0 {
            break;
        }
        v.push(c);
    }
    v
}

/// A text into a caller's buffer of cap units as the C's wcsncpy(err, text, cap - 1) and err[cap - 1] = 0 leave it:
/// the text cut to cap - 1, the rest of the buffer zeros.
unsafe fn put_text(out: *mut u16, cap: i32, text: &str) {
    if out.is_null() || cap <= 0 {
        return;
    }
    let cap = cap as usize;
    let mut units = text.encode_utf16();
    for i in 0..cap {
        let c = if i + 1 < cap { units.next().unwrap_or(0) } else { 0 };
        unsafe { *out.add(i) = c };
        if c == 0 {
            // wcsncpy pads with zeros up to its count
            for j in i + 1..cap {
                unsafe { *out.add(j) = 0 };
            }
            break;
        }
    }
}

/// "What went wrong (0x88890008)": the C's message for an HRESULT.
fn say(what: &str, hr: HRESULT) -> String {
    format!("{} (0x{:08X})", what, hr.0 as u32)
}

/// Memory the C would have had from malloc or calloc, zeroed, or None when there's none (the C's "Out of memory").
fn zeroed<T: Zero>(n: usize) -> Option<Box<[T]>> {
    if n == 0 {
        return Some(Box::default());
    }
    let layout = std::alloc::Layout::array::<T>(n).ok()?;
    let p = unsafe { std::alloc::alloc_zeroed(layout) } as *mut T;
    if p.is_null() {
        return None;
    }
    Some(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, n)) })
}

/// Numbers for which all zero bytes are a value.
unsafe trait Zero: Copy {}
unsafe impl Zero for u8 {}
unsafe impl Zero for f32 {}

// ---------------------------------------------------------------- MMCSS and process loopback, looked up when needed

type ActivateAsync =
    unsafe extern "system" fn(PCWSTR, *const GUID, *const c_void, *mut c_void, *mut *mut c_void) -> HRESULT;

/// ActivateAudioInterfaceAsync from Mmdevapi.dll (Windows 8 and newer; one program's sound from 10 2004).
fn activate_async() -> Option<ActivateAsync> {
    static F: OnceLock<Option<ActivateAsync>> = OnceLock::new();
    *F.get_or_init(|| {
        proc_address("Mmdevapi.dll", b"ActivateAudioInterfaceAsync\0").map(|f| unsafe { std::mem::transmute(f) })
    })
}

// ---------------------------------------------------------------- formats

fn read_format(p: *const WAVEFORMATEX) -> WAVEFORMATEXTENSIBLE {
    // the plain header always; the extensible part only when the format says it's there
    let mut w = WAVEFORMATEXTENSIBLE::default();
    unsafe {
        w.Format = std::ptr::read_unaligned(p);
        if { w.Format.wFormatTag } == TAG_EXTENSIBLE && { w.Format.cbSize } >= 22 {
            w = std::ptr::read_unaligned(p as *const WAVEFORMATEXTENSIBLE);
        }
    }
    w
}

fn is_float_format(f: &WAVEFORMATEXTENSIBLE) -> bool {
    let (tag, cb) = (f.Format.wFormatTag, f.Format.cbSize);
    if tag == TAG_FLOAT {
        return true;
    }
    if tag == TAG_EXTENSIBLE && cb >= 22 {
        return { f.SubFormat } == SUB_FLOAT;
    }
    false
}

fn valid_bits(f: &WAVEFORMATEXTENSIBLE) -> i32 {
    let (tag, cb) = (f.Format.wFormatTag, f.Format.cbSize);
    if tag == TAG_EXTENSIBLE && cb >= 22 {
        let samples = f.Samples;
        let v = unsafe { samples.wValidBitsPerSample } as i32;
        if v > 0 {
            return v;
        }
    }
    f.Format.wBitsPerSample as i32
}

/// The format chosen in the Sound control panel ("Default format"): what the converter works in.
fn device_format(ps: &IPropertyStore) -> Option<WAVEFORMATEXTENSIBLE> {
    let p = Prop::get(ps, &DEVFORMAT)?;
    if p.vt() != VT_BLOB {
        return None;
    }
    let blob = unsafe { p.data().blob };
    if (blob.cbSize as usize) < std::mem::size_of::<WAVEFORMATEX>() || blob.pBlobData.is_null() {
        return None;
    }
    let mut w = WAVEFORMATEXTENSIBLE::default();
    let n = (blob.cbSize as usize).min(std::mem::size_of::<WAVEFORMATEXTENSIBLE>());
    unsafe { std::ptr::copy_nonoverlapping(blob.pBlobData, &mut w as *mut _ as *mut u8, n) };
    Some(w)
}

fn wfx(rate: i32, ch: i32, bits: i32, valid: i32, flt: bool) -> WAVEFORMATEXTENSIBLE {
    let block = (bits / 8).wrapping_mul(ch) as u16;
    WAVEFORMATEXTENSIBLE {
        Format: WAVEFORMATEX {
            wFormatTag: TAG_EXTENSIBLE,
            nChannels: ch as u16,
            nSamplesPerSec: rate as u32,
            nAvgBytesPerSec: (rate as u32).wrapping_mul(block as u32),
            nBlockAlign: block,
            wBitsPerSample: bits as u16,
            cbSize: 22,
        },
        Samples: WAVEFORMATEXTENSIBLE_0 { wValidBitsPerSample: valid as u16 },
        dwChannelMask: match ch {
            1 => 4,
            2 => 3,
            4 => 0x33,
            6 => 0x3F,
            8 => 0x63F,
            _ => 0,
        },
        SubFormat: if flt { SUB_FLOAT } else { SUB_PCM },
    }
}

const XFORMATS: [(i32, i32, bool); 5] = [(32, 24, false), (24, 24, false), (32, 32, false), (16, 16, false), (32, 32, true)];

fn is_supported(ac: &IAudioClient, mode: AUDCLNT_SHAREMODE, w: &WAVEFORMATEXTENSIBLE) -> HRESULT {
    unsafe { ac.IsFormatSupported(mode, w as *const _ as *const WAVEFORMATEX, None) }
}

/// Exclusive mode: the device's own format if it takes it, else the best it takes at its own rate.
fn exclusive_format(ac: &IAudioClient, ps: Option<&IPropertyStore>) -> Result<WAVEFORMATEXTENSIBLE, HRESULT> {
    let (mut rate, mut ch) = (48000, 2);
    let mut first = AUDCLNT_E_UNSUPPORTED_FORMAT;
    if let Some(dev) = ps.and_then(device_format) {
        rate = dev.Format.nSamplesPerSec as i32;
        ch = dev.Format.nChannels as i32;
        first = is_supported(ac, AUDCLNT_SHAREMODE_EXCLUSIVE, &dev);
        if first == S_OK {
            return Ok(dev);
        }
        // the same, said the long way
        let w = wfx(rate, ch, dev.Format.wBitsPerSample as i32, valid_bits(&dev), is_float_format(&dev));
        if is_supported(ac, AUDCLNT_SHAREMODE_EXCLUSIVE, &w) == S_OK {
            return Ok(w);
        }
    }
    for c in [ch, 2, 1] {
        for (bits, valid, flt) in XFORMATS {
            let w = wfx(rate, c, bits, valid, flt);
            let hr = is_supported(ac, AUDCLNT_SHAREMODE_EXCLUSIVE, &w);
            if hr == S_OK {
                return Ok(w);
            }
            if first == AUDCLNT_E_UNSUPPORTED_FORMAT && hr != AUDCLNT_E_UNSUPPORTED_FORMAT && hr.is_err() {
                first = hr;
            }
        }
    }
    Err(if first.is_err() { first } else { AUDCLNT_E_UNSUPPORTED_FORMAT })
}

fn exclusive_error(hr: HRESULT) -> &'static str {
    if hr == AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED {
        "Exclusive use is turned off for this device in Windows' sound settings"
    } else if hr == AUDCLNT_E_DEVICE_IN_USE {
        "Another program is using the device"
    } else {
        "The device doesn't take any format in exclusive mode"
    }
}

fn initialize(ac: &IAudioClient, mode: AUDCLNT_SHAREMODE, flags: u32, buffer: i64, period: i64, f: *const WAVEFORMATEX) -> HRESULT {
    match unsafe { ac.Initialize(mode, flags, buffer, period, f, None) } {
        Ok(()) => S_OK,
        Err(e) => e.code(),
    }
}

fn find(en: &IMMDeviceEnumerator, id: &[u16], df: EDataFlow) -> Option<IMMDevice> {
    if !id.is_empty() {
        let z: Vec<u16> = id.iter().copied().chain(std::iter::once(0)).collect();
        return unsafe { en.GetDevice(PCWSTR(z.as_ptr())) }.ok();
    }
    unsafe { en.GetDefaultAudioEndpoint(df, eConsole) }.ok()
}

fn device_id(d: &IMMDevice) -> Option<Vec<u16>> {
    let p = unsafe { d.GetId() }.ok()?;
    let id = unsafe { wide_n(p.0, usize::MAX) };
    unsafe { CoTaskMemFree(Some(p.0 as *const c_void)) };
    Some(id)
}

// ---------------------------------------------------------------- devices

fn prop_string(ps: &IPropertyStore, key: &PROPERTYKEY, cap: usize) -> Vec<u16> {
    let Some(p) = Prop::get(ps, key) else { return Vec::new() };
    if p.vt() != VT_LPWSTR {
        return Vec::new();
    }
    unsafe { wide_n(p.data().pwszVal, cap - 1) }
}

fn prop_uint(ps: &IPropertyStore, key: &PROPERTYKEY, dflt: i32) -> i32 {
    let Some(p) = Prop::get(ps, key) else { return dflt };
    let v = p.data();
    match p.vt() {
        VT_UI4 => unsafe { v.ulVal as i32 },
        VT_BOOL => unsafe { (v.boolVal != 0) as i32 },
        VT_I4 => unsafe { v.lVal },
        _ => dflt,
    }
}

/// The mix format's rate and channels, or (0, 0).
fn mix_of(ac: &IAudioClient) -> (i32, i32) {
    let mut mix: *mut WAVEFORMATEX = null_mut();
    let hr = unsafe { (ac.vtable().GetMixFormat)(ac.as_raw(), &mut mix) };
    if mix.is_null() {
        return (0, 0);
    }
    let f = unsafe { std::ptr::read_unaligned(mix) };
    unsafe { CoTaskMemFree(Some(mix as *const c_void)) };
    if hr.is_err() {
        return (0, 0);
    }
    (f.nSamplesPerSec as i32, f.nChannels as i32)
}

/// One line per device, as egc_devices gives them (each ends in a newline; a line the C couldn't print is left out).
fn device_lines(output: bool) -> Vec<Vec<u16>> {
    let _com = ComScope::enter();
    let mut lines = Vec::new();
    let Ok(en) = (unsafe { CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) }) else {
        return lines;
    };
    let df = if output { eRender } else { eCapture };
    // the defaults, as the C keeps them: the first 299 units of their ids (empty when there's none)
    let mut defaults: [Vec<u16>; 2] = [Vec::new(), Vec::new()];
    for (role, r) in [eConsole, eCommunications].into_iter().enumerate() {
        if let Ok(d) = unsafe { en.GetDefaultAudioEndpoint(df, r) } {
            if let Some(mut id) = device_id(&d) {
                id.truncate(299);
                defaults[role] = id;
            }
        }
    }
    let Ok(col) = (unsafe { en.EnumAudioEndpoints(df, DEVICE_STATE_ACTIVE) }) else { return lines };
    let count = unsafe { col.GetCount() }.unwrap_or(0);
    for i in 0..count {
        let Ok(d) = (unsafe { col.Item(i) }) else { continue };
        let id = device_id(&d);
        let (mut name, mut adapter) = (Vec::new(), Vec::new());
        let (mut dev, mut raw, mut ff) = (None, 0, 10);
        if let Ok(ps) = unsafe { d.OpenPropertyStore(STGM_READ) } {
            name = prop_string(&ps, &NAME, 256);
            adapter = prop_string(&ps, &ADAPTER, 256);
            dev = device_format(&ps);
            raw = prop_uint(&ps, &RAWOK, 0);
            ff = prop_uint(&ps, &FORMFACTOR, 10);
        }
        let (mix_rate, mix_ch) = match unsafe { d.Activate::<IAudioClient>(CLSCTX_ALL, None) } {
            Ok(c) => mix_of(&c),
            Err(_) => (0, 0),
        };
        for c in name.iter_mut().chain(adapter.iter_mut()) {
            if *c == '\t' as u16 || *c == '\n' as u16 {
                *c = ' ' as u16;
            }
        }
        let is = |k: usize| id.as_ref().map_or(0, |a| (*a == defaults[k]) as i32);
        let (rate, ch, bits, valid, flt) = match &dev {
            Some(w) => (w.Format.nSamplesPerSec as i32, w.Format.nChannels as i32, w.Format.wBitsPerSample as i32,
                        valid_bits(w), is_float_format(w) as i32),
            None => (mix_rate, mix_ch, 32, 32, 1),
        };
        let mut line: Vec<u16> = Vec::with_capacity(200);
        line.extend_from_slice(id.as_deref().unwrap_or(&[]));
        line.push('\t' as u16);
        line.extend_from_slice(&name);
        line.push('\t' as u16);
        line.extend_from_slice(&adapter);
        let rest = format!("\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t1\n", is(0), is(1), mix_rate, mix_ch, rate, ch,
                           bits, valid, flt, raw, ff);
        line.extend(rest.encode_utf16());
        if line.len() < 1400 {
            // (the C prints each line into 1400 units; one that doesn't fit is left out)
            lines.push(line);
        }
    }
    lines
}

/// Lines into a caller's buffer as the C writes them: while they fit with their ending 0; the units written, or
/// -(units needed + 1).
unsafe fn put_lines(lines: &[Vec<u16>], out: *mut u16, cap: i32) -> i32 {
    if !out.is_null() && cap > 0 {
        unsafe { *out = 0 };
    }
    let mut len: i64 = 0;
    for l in lines {
        let k = l.len() as i64;
        if !out.is_null() && len + k < cap as i64 {
            unsafe {
                std::ptr::copy_nonoverlapping(l.as_ptr(), out.add(len as usize), l.len());
                *out.add((len + k) as usize) = 0;
            }
        }
        len += k;
    }
    if !out.is_null() && len < cap as i64 {
        len as i32
    } else {
        -(len as i32 + 1)
    }
}

/// One line per device, fields separated by tabs: id, name, adapter, default (console), default (communications),
/// mix rate, mix channels, device rate, device channels, device bits, device valid bits, device float, raw supported,
/// form factor, state. flow: 0 = inputs (microphones), 1 = outputs (for loopback). Returns the characters written, or
/// -needed.
///
/// # Safety
/// out must point to room for cap UTF-16 units (or be null, to ask the length).
#[no_mangle]
pub unsafe extern "C" fn egc_devices(flow: i32, out: *mut u16, cap: i32) -> i32 {
    guard(-1, || {
        let lines = device_lines(flow != 0);
        unsafe { put_lines(&lines, out, cap) }
    })
}

/// The programs that have sound on any output: one line each, "pid<TAB>playing now (0/1)".
///
/// # Safety
/// out must point to room for cap UTF-16 units (or be null, to ask the length).
#[no_mangle]
pub unsafe extern "C" fn egc_sessions(out: *mut u16, cap: i32) -> i32 {
    guard(-1, || {
        let lines = session_lines();
        unsafe { put_lines(&lines, out, cap) }
    })
}

fn session_lines() -> Vec<Vec<u16>> {
    let _com = ComScope::enter();
    let mut lines = Vec::new();
    let Ok(en) = (unsafe { CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) }) else {
        return lines;
    };
    let Ok(col) = (unsafe { en.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) }) else { return lines };
    let count = unsafe { col.GetCount() }.unwrap_or(0);
    for i in 0..count {
        let Ok(d) = (unsafe { col.Item(i) }) else { continue };
        let Ok(mgr) = (unsafe { d.Activate::<IAudioSessionManager2>(CLSCTX_ALL, None) }) else { continue };
        let Ok(se) = (unsafe { mgr.GetSessionEnumerator() }) else { continue };
        let n = unsafe { se.GetCount() }.unwrap_or(0);
        for k in 0..n {
            let Ok(sc) = (unsafe { se.GetSession(k) }) else { continue };
            let Ok(sc2) = sc.cast::<IAudioSessionControl2>() else { continue };
            // as the C: whatever they leave in pid and state, their HRESULTs aside (a session of several processes
            // says AUDCLNT_S_NO_SINGLE_PROCESS and gives the first)
            let mut pid = 0u32;
            let mut st = AudioSessionState(0);
            unsafe {
                let _ = (sc2.vtable().GetProcessId)(sc2.as_raw(), &mut pid);
                let _ = (sc.vtable().GetState)(sc.as_raw(), &mut st);
            }
            if pid != 0 && unsafe { sc2.IsSystemSoundsSession() } != S_OK {
                lines.push(format!("{}\t{}\n", pid, (st == AudioSessionStateActive) as i32).encode_utf16().collect());
            }
        }
    }
    lines
}

// ---------------------------------------------------------------- one program's sound (process loopback)
//
// Windows 10 2004 and newer mix a program and the programs it started (Discord's, Chrome's sound helpers) into a
// stream of their own: ActivateAudioInterfaceAsync on the virtual device "VAD\Process_Loopback". The answer comes on
// another thread, through a small COM object of ours. The format is ours to choose: 48 kHz stereo float.

/// An audio client handed over from the thread Windows answers on (COM objects of the multithreaded apartment may be
/// used on any of its threads, and the capture thread is one).
struct Handover(Option<IAudioClient>);
unsafe impl Send for Handover {}

#[windows_core::implement(IActivateAudioInterfaceCompletionHandler)]
struct Activation {
    done: Option<Event>,
    result: Mutex<(HRESULT, Handover)>,
}

impl IActivateAudioInterfaceCompletionHandler_Impl for Activation_Impl {
    fn ActivateCompleted(&self, op: Option<&IActivateAudioInterfaceAsyncOperation>) -> windows_core::Result<()> {
        guard((), || {
            let mut hr = E_FAIL;
            let mut client = None;
            match op {
                Some(op) => {
                    let mut unk: *mut c_void = null_mut();
                    let r = unsafe { (op.vtable().GetActivateResult)(op.as_raw(), &mut hr, &mut unk) };
                    if r.is_err() {
                        hr = r;
                    }
                    // (owned from here: released at the end of this block)
                    let unk = (!unk.is_null()).then(|| unsafe { IUnknown::from_raw(unk) });
                    if hr.is_ok() {
                        match &unk {
                            Some(u) => {
                                let mut p: *mut c_void = null_mut();
                                hr = unsafe { u.query(&IAudioClient::IID, &mut p) };
                                if hr.is_ok() && !p.is_null() {
                                    client = Some(unsafe { IAudioClient::from_raw(p) });
                                }
                            }
                            None => hr = E_NOINTERFACE,
                        }
                    }
                }
                None => hr = E_POINTER,
            }
            *lock(&self.result) = (hr, Handover(client));
            if let Some(e) = &self.done {
                e.set();
            }
        });
        Ok(())
    }
}

/// exclude: everything the PC plays except that program instead.
fn activate_process(pid: u32, exclude: bool) -> Result<IAudioClient, HRESULT> {
    let Some(activate) = activate_async() else { return Err(E_NOTIMPL) };
    // AUDIOCLIENT_ACTIVATION_PARAMS: PROCESS_LOOPBACK, then AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS
    #[repr(C)]
    struct Params {
        kind: i32,
        pid: u32,
        mode: i32,
    }
    let params = Params { kind: 1, pid, mode: exclude as i32 };
    // a PROPVARIANT holding a BLOB that points at params (ours, never cleared: the blob isn't COM's memory)
    #[repr(C)]
    struct BlobVariant {
        vt: u16,
        reserved: [u16; 3],
        size: u32,
        data: *const u8,
    }
    let pv = BlobVariant { vt: VT_BLOB, reserved: [0; 3], size: std::mem::size_of::<Params>() as u32,
                           data: &params as *const _ as *const u8 };
    let obj = windows_core::ComObject::new(Activation { done: Event::new(true), result: Mutex::new((E_PENDING, Handover(None))) });
    let handler: IActivateAudioInterfaceCompletionHandler = obj.to_interface();
    let path: Vec<u16> = "VAD\\Process_Loopback\0".encode_utf16().collect();
    let mut op: *mut c_void = null_mut();
    let mut hr = unsafe {
        activate(PCWSTR(path.as_ptr()), &IAudioClient::IID, &pv as *const _ as *const c_void, handler.as_raw(), &mut op)
    };
    // (ours to release, whatever happens)
    let _op = (!op.is_null()).then(|| unsafe { IUnknown::from_raw(op) });
    let mut client = None;
    if hr.is_ok() {
        let h = obj.done.as_ref().map_or(null_mut(), |e| e.0);
        if unsafe { WaitForSingleObject(h, 5000) } == WAIT_OBJECT_0 {
            let mut r = lock(&obj.result);
            hr = r.0;
            if hr.is_ok() {
                client = r.1 .0.take();
            }
        } else {
            hr = E_TIMEOUT;
        }
    }
    match client {
        Some(c) if hr.is_ok() => Ok(c),
        _ => Err(if hr.is_ok() { E_FAIL } else { hr }),
    }
}

// ---------------------------------------------------------------- a capture

/// A capture's format, as egc_open's info gives it.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Format {
    pub rate: i32,
    pub channels: i32,
    /// bits per sample as stored: 16, 24 or 32
    pub bits: i32,
    /// bits that carry sound (24 in a 32-bit container, say)
    pub valid_bits: i32,
    /// 32-bit float (else integers)
    pub float: bool,
    /// bytes per frame: bits / 8 * channels
    pub align: i32,
    /// the mode used: 0 shared, 1 shared without Windows' effects (raw), 2 exclusive
    pub mode: i32,
    /// the device took raw mode
    pub raw_accepted: bool,
}

/// egc_status's numbers.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Status {
    /// frames captured, silence included
    pub frames: i64,
    /// packets Windows marked as coming after a gap
    pub glitches: i64,
    /// frames lost because nobody read them in time (the ring keeps 8 s)
    pub overrun: i64,
    /// frames of silence put in (loopback while nothing plays)
    pub silence: i64,
    /// the device went away (unplugged, disabled, Windows' audio service stopped): nothing more will come
    pub lost: bool,
    pub packets: i64,
    /// frames waiting to be read
    pub waiting: i64,
}

/// egc_clock's numbers, in seconds of the performance counter (crate::now, Python's time.perf_counter()).
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub(crate) struct Clock {
    /// the newest packet's first frame
    pub frame: i64,
    /// when that packet was recorded (Windows' stamp, else when it was taken)
    pub packet_time: f64,
    /// when capture started
    pub start_time: f64,
    /// when the first packet came (-1 until one has)
    pub first_time: f64,
}

/// The ring of bytes as they came, and the counters, under one lock (the C's lock).
struct State {
    ring: Box<[u8]>, // empty until the device is open
    cap: i64,        // its size in bytes: 8 s
    align: i64,
    wr: i64, // bytes written and read since the start
    rd: i64,
    frames: i64, // frames captured, silence included
    pkt_frame: i64, // the newest packet: its first frame, and when it was recorded
    pkt_time: f64,
    start_time: f64,
    first_time: f64,
    overrun: i64,
    silence: i64,
    packets: i64,
}

impl State {
    /// bytes in (None: zeros); when nobody read in time, the oldest go, whole frames.
    fn put(&mut self, data: Option<&[u8]>, bytes: i64) {
        let used = self.wr - self.rd;
        if used + bytes > self.cap {
            let mut drop = used + bytes - self.cap;
            drop += (self.align - drop % self.align) % self.align;
            self.rd += drop;
            self.overrun += drop / self.align;
        }
        let mut done = 0i64;
        while done < bytes {
            let at = self.wr % self.cap;
            let n = (bytes - done).min(self.cap - at);
            let to = &mut self.ring[at as usize..(at + n) as usize];
            match data {
                Some(d) => to.copy_from_slice(&d[done as usize..(done + n) as usize]),
                None => to.fill(0),
            }
            self.wr += n;
            done += n;
        }
    }

    /// What egc_read gives for room of max bytes: what's waiting, at most max, in whole frames.
    fn readable(&self, max: i64) -> i64 {
        let mut avail = (self.wr - self.rd).min(max);
        avail -= avail % self.align;
        avail
    }

    /// The oldest bytes into dst (no more than readable gives), from the ring.
    fn take(&mut self, dst: &mut [u8]) {
        let mut done = 0usize;
        while done < dst.len() {
            let at = (self.rd % self.cap) as usize;
            let n = (dst.len() - done).min(self.cap as usize - at);
            dst[done..done + n].copy_from_slice(&self.ring[at..at + n]);
            self.rd += n as i64;
            done += n;
        }
    }
}

/// The meter and the spectrum's history (the C's mlock): kept only while someone asks for them (a meter on screen,
/// the loud-moment watcher...). The loudness and true peak of every sample were most of a capture's processor time,
/// for nothing while recording.
struct Metering {
    on: bool, // measuring now; off, it starts again from silence when asked for
    meter: Option<Box<Meter>>,
    hist: Box<[f32]>, // HIST frames, left and right
    hist_w: usize,
    hist_n: i64,
}

/// One capture, shared by its thread, the registry and whoever is calling on it at the moment.
pub(crate) struct Capture {
    format: OnceLock<Format>, // set by the thread once the device is open
    state: Mutex<State>,
    metering: Mutex<Metering>,
    meter_on: AtomicBool,  // metering.on, readable without the lock (only written under it)
    meter_seen: AtomicU32, // GetTickCount() when last asked for (0: never)
    glitches: AtomicI64,
    lost: AtomicBool,
    running: AtomicBool,
    stop: Event,
    thread: Mutex<Option<JoinHandle<()>>>,
    /// hearing yourself (egc_listen): each packet, as it comes, through a filter chain (fx.rs's handle, 0 for none)
    /// to an output (playback.rs's egc_out_*, 0: off)
    tap_out: AtomicUsize,
    tap_fx: AtomicUsize,
}

static CAPTURES: RwLock<BTreeMap<usize, Arc<Capture>>> = RwLock::new(BTreeMap::new());
static NEXT: AtomicUsize = AtomicUsize::new(1);

/// The capture behind a number Python holds (egc_open's handle), while it's open: None once egc_close has taken it
/// (or for a number that never was one). The Arc keeps it alive for as long as it's held, closed or not; after
/// egc_close nothing more comes in, and what was read stays read.
pub(crate) fn capture(handle: usize) -> Option<Arc<Capture>> {
    CAPTURES.read().unwrap_or_else(PoisonError::into_inner).get(&handle).cloned()
}

impl Capture {
    fn new(stop: Event) -> Capture {
        Capture {
            format: OnceLock::new(),
            state: Mutex::new(State {
                ring: Box::default(),
                cap: 0,
                align: 0,
                wr: 0,
                rd: 0,
                frames: 0,
                pkt_frame: 0,
                pkt_time: 0.0,
                start_time: 0.0,
                first_time: 0.0,
                overrun: 0,
                silence: 0,
                packets: 0,
            }),
            metering: Mutex::new(Metering { on: false, meter: None, hist: Box::default(), hist_w: 0, hist_n: 0 }),
            meter_on: AtomicBool::new(false),
            meter_seen: AtomicU32::new(0),
            glitches: AtomicI64::new(0),
            lost: AtomicBool::new(false),
            running: AtomicBool::new(false),
            stop,
            thread: Mutex::new(None),
            tap_out: AtomicUsize::new(0),
            tap_fx: AtomicUsize::new(0),
        }
    }

    /// The format the bytes come in (rate, channels, bits, valid bits, float, bytes per frame, mode, raw accepted).
    pub(crate) fn format(&self) -> Format {
        self.format.get().copied().unwrap_or_default()
    }

    /// egc_read: the bytes waiting, oldest first, as many whole frames as fit in buf, taken out of the ring. Returns
    /// (bytes copied, the number of the first frame given: frames count from the start of the capture, silence
    /// included). With nothing waiting: (0, the number the next frame will have). Doesn't allocate or wait for
    /// anything but the capture thread's short hold of the ring.
    #[allow(dead_code)]
    pub(crate) fn read(&self, buf: &mut [u8]) -> (usize, i64) {
        let mut s = lock(&self.state);
        if s.ring.is_empty() {
            return (0, 0);
        }
        let avail = s.readable(buf.len().min(i64::MAX as usize) as i64);
        let first = s.rd / s.align;
        if avail > 0 {
            s.take(&mut buf[..avail as usize]);
        }
        (avail.max(0) as usize, first)
    }

    /// egc_status: frames captured, glitches, frames lost unread, silence put in, device gone, packets, frames
    /// waiting.
    pub(crate) fn status(&self) -> Status {
        let s = lock(&self.state);
        Status {
            frames: s.frames,
            glitches: self.glitches.load(Ordering::Relaxed),
            overrun: s.overrun,
            silence: s.silence,
            lost: self.lost.load(Ordering::Relaxed),
            packets: s.packets,
            waiting: if s.align != 0 { (s.wr - s.rd) / s.align } else { 0 },
        }
    }

    /// egc_clock: the newest packet's first frame and when it was recorded, when capture started and when the first
    /// packet came.
    pub(crate) fn clock(&self) -> Clock {
        let s = lock(&self.state);
        Clock { frame: s.pkt_frame, packet_time: s.pkt_time, start_time: s.start_time, first_time: s.first_time }
    }

    /// The capture thread is taking packets: false once closed, or once the device has gone (status().lost).
    #[allow(dead_code)]
    pub(crate) fn running(&self) -> bool {
        self.running.load(Ordering::Relaxed)
    }

    /// A packet heard at once (egc_listen): copied (zeros for a silent one), run through the filters, written to the
    /// output, on the capture's own thread, so it plays as soon after it came as it can. A chain or an output closed
    /// meanwhile is simply not found (their handles are looked up, never held).
    fn hear(&self, fmt: &Format, src: Option<&[u8]>, n: usize, buf: &mut Vec<u8>) {
        let bytes = n * fmt.align.max(0) as usize;
        buf.clear();
        if buf.try_reserve(bytes).is_err() {
            return;
        }
        if let Some(b) = src {
            buf.extend_from_slice(&b[..bytes.min(b.len())]);
        }
        buf.resize(bytes, 0);
        let (frames, ch, bits, flt) = (n as i32, fmt.channels, fmt.bits, fmt.float as i32);
        let fx = self.tap_fx.load(Ordering::Relaxed);
        if fx != 0 {
            unsafe { super::fx::egc_fx_run(fx as *mut c_void, buf.as_mut_ptr(), frames, ch, bits, flt) };
        }
        let out = self.tap_out.load(Ordering::Relaxed);
        if out != 0 {
            unsafe { super::playback::egc_out_write(out as *mut c_void, buf.as_ptr(), frames, ch, bits, flt) };
        }
    }

    /// Someone asks for the meter or the spectrum (under the metering lock): measuring goes on, or starts again from
    /// silence (not from levels left from minutes ago).
    fn touch(&self, m: &mut Metering) {
        self.meter_seen.store(unsafe { GetTickCount() } | 1, Ordering::Relaxed);
        if !m.on {
            if let Some(mt) = m.meter.as_mut() {
                mt.reset();
            }
            m.hist.fill(0.0);
            m.hist_w = 0;
            m.hist_n = 0;
            m.on = true;
            self.meter_on.store(true, Ordering::Relaxed);
        }
    }

    /// Nobody has asked for the meter or the spectrum for METER_IDLE_MS.
    ///
    /// Not quite the C's test, which is a bug there: it stamps the time asked as GetTickCount() | 1 (0 meaning never),
    /// one more than the clock on an even tick, and a packet in that same tick (15.6 ms) found the clock 1 behind the
    /// stamp: the unsigned difference came out near 2^32, past the limit, and the meter stopped and started again
    /// from silence at the next ask, every few seconds at random while someone watched it (the integrated loudness,
    /// the range, the maximums and the spectrum's history lost). Here that one-behind counts as just now.
    fn idle(&self) -> bool {
        let seen = self.meter_seen.load(Ordering::Relaxed);
        let ago = unsafe { GetTickCount() }.wrapping_sub(seen);
        seen == 0 || (ago > METER_IDLE_MS && ago != u32::MAX)
    }

    /// n frames (data: the device's bytes; None: silence) to the meter and the spectrum's history, if someone has
    /// asked for them lately.
    fn feed(&self, fmt: &Format, conv: &mut Vec<f64>, data: Option<&[u8]>, n: usize) {
        if n == 0 {
            return;
        }
        if self.idle() {
            // nobody has asked lately (looked at again under the lock, in case someone asked just now)
            if self.meter_on.load(Ordering::Relaxed) {
                let mut m = lock(&self.metering);
                if self.idle() {
                    m.on = false;
                    self.meter_on.store(false, Ordering::Relaxed);
                }
            }
            return;
        }
        if conv.len() < 2 * n {
            conv.clear();
            if conv.try_reserve_exact(2 * n).is_err() {
                return;
            }
            conv.resize(2 * n, 0.0);
        }
        let conv = &mut conv[..2 * n];
        match data {
            Some(d) => to_stereo(d, n, fmt.channels, fmt.bits, fmt.float, conv),
            None => conv.fill(0.0),
        }
        let mut held = lock(&self.metering);
        let m = &mut *held;
        if !m.on {
            return;
        }
        if let Some(mt) = m.meter.as_mut() {
            mt.run(conv, n, fmt.rate);
        }
        if m.hist.len() == HIST * 2 {
            let (mut i, mut w) = (0, m.hist_w);
            while i < n {
                let run = (n - i).min(HIST - w);
                for (h, c) in m.hist[w * 2..(w + run) * 2].iter_mut().zip(&conv[i * 2..(i + run) * 2]) {
                    *h = *c as f32;
                }
                i += run;
                w = (w + run) % HIST;
            }
            m.hist_w = w;
        }
        m.hist_n += n as i64;
    }
}

/// The device's samples as left and right doubles: the first two channels, mono twice; integers scaled exactly.
fn to_stereo(src: &[u8], n: usize, ch: i32, bits: i32, flt: bool, dst: &mut [f64]) {
    fn each(src: &[u8], n: usize, bps: usize, ch: usize, dst: &mut [f64], f: impl Fn(&[u8]) -> f64) {
        let align = bps * ch;
        let second = if ch > 1 { bps } else { 0 };
        for (frame, out) in src.chunks_exact(align).zip(dst.chunks_exact_mut(2)).take(n) {
            out[0] = f(&frame[..bps]);
            out[1] = f(&frame[second..second + bps]);
        }
    }
    let (bps, ch) = ((bits / 8) as usize, ch as usize);
    if bps == 0 || ch == 0 {
        return;
    }
    if flt {
        each(src, n, bps, ch, dst, |s| f32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64);
    } else if bits == 16 {
        each(src, n, bps, ch, dst, |s| i16::from_le_bytes([s[0], s[1]]) as f64 / 32768.0);
    } else if bits == 24 {
        each(src, n, bps, ch, dst, |s| {
            let y = ((s[0] as u32) << 8 | (s[1] as u32) << 16 | (s[2] as u32) << 24) as i32;
            (y >> 8) as f64 / 8388608.0
        });
    } else {
        each(src, n, bps, ch, dst, |s| i32::from_le_bytes([s[0], s[1], s[2], s[3]]) as f64 / 2147483648.0);
    }
}

/// What to open.
struct Request {
    id: Vec<u16>, // a device's id (at most 299 units, as the C keeps it); empty: the default device
    loopback: bool,
    mode_want: i32,
    pid: u32, // one program's sound (and its children's) instead of a device; exclude: all but it
    exclude: bool,
    app_rate: i32, // the format a program's sound is asked for (0: 48 kHz stereo)
    app_ch: i32,
}

/// The open device: released in this order (the C's) when it goes.
struct Session {
    cc: IAudioCaptureClient,
    ac: IAudioClient,
    _ps: Option<IPropertyStore>,
    _d: Option<IMMDevice>,
    _en: IMMDeviceEnumerator,
    fmt: Format,
}

/// Opens the device for the capture thread; Err holds the sentence for the caller.
fn open(cap: &Capture, req: &Request, ev: HANDLE) -> Result<Session, String> {
    let en: IMMDeviceEnumerator = unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
        .map_err(|e| say("Windows' sound system isn't available", e.code()))?;
    let mut d = None;
    let mut ps = None;
    let ac: IAudioClient;
    let mut fmt = Format::default();
    let block: i32; // the stream's own bytes per frame
    if req.pid != 0 {
        ac = activate_process(req.pid, req.exclude).map_err(|hr| {
            say(if hr == E_NOTIMPL {
                "This version of Windows can't record one program's sound"
            } else {
                "The program's sound can't be recorded"
            }, hr)
        })?;
        let ar = if req.app_rate > 0 { req.app_rate } else { 48000 };
        let ach = if req.app_ch > 0 { req.app_ch } else { 2 };
        let w = wfx(ar, ach, 32, 32, true);
        let hr = initialize(&ac, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_LOOPBACK,
                            2000000, 0, &w as *const _ as *const WAVEFORMATEX);
        if hr.is_err() {
            return Err(say("The program's sound can't be started", hr));
        }
        fmt = Format { rate: ar, channels: ach, bits: 32, valid_bits: 32, float: true, ..fmt };
        block = w.Format.nBlockAlign as i32;
    } else {
        let dev = find(&en, &req.id, if req.loopback { eRender } else { eCapture })
            .ok_or_else(|| say("The device isn't there", E_FAIL))?;
        ps = unsafe { dev.OpenPropertyStore(STGM_READ) }.ok();
        let mut client: IAudioClient = unsafe { dev.Activate(CLSCTX_ALL, None) }
            .map_err(|e| say("The device can't be opened", e.code()))?;
        if req.mode_want == 2 && !req.loopback {
            let w = exclusive_format(&client, ps.as_ref()).map_err(|hr| say(exclusive_error(hr), hr))?;
            let (mut def, mut min) = (0i64, 0i64);
            let _ = unsafe { client.GetDevicePeriod(Some(&mut def as *mut i64), Some(&mut min as *mut i64)) };
            if def < 100000 {
                def = 100000; // at least 10 ms: Python reads every 20
            }
            let wp = &w as *const _ as *const WAVEFORMATEX;
            let mut hr = initialize(&client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, def, def, wp);
            if hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED {
                let f = unsafe { client.GetBufferSize() }.unwrap_or(0);
                def = c_i64(10000.0 * 1000.0 / w.Format.nSamplesPerSec as f64 * f as f64 + 0.5);
                match unsafe { dev.Activate::<IAudioClient>(CLSCTX_ALL, None) } {
                    Ok(c) => {
                        client = c;
                        hr = initialize(&client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, def, def, wp);
                    }
                    Err(e) => hr = e.code(),
                }
            }
            if hr.is_err() {
                return Err(say(exclusive_error(hr), hr));
            }
            fmt.rate = w.Format.nSamplesPerSec as i32;
            fmt.channels = w.Format.nChannels as i32;
            fmt.bits = w.Format.wBitsPerSample as i32;
            fmt.valid_bits = valid_bits(&w);
            fmt.float = is_float_format(&w);
            fmt.mode = 2;
            block = w.Format.nBlockAlign as i32;
        } else {
            if req.mode_want == 1 && !req.loopback {
                if let Ok(ac2) = client.cast::<IAudioClient2>() {
                    let p = AudioClientProperties {
                        cbSize: std::mem::size_of::<AudioClientProperties>() as u32,
                        bIsOffload: BOOL(0),
                        eCategory: AudioCategory_Other,
                        Options: AUDCLNT_STREAMOPTIONS_RAW,
                    };
                    fmt.raw_accepted = unsafe { ac2.SetClientProperties(&p) }.is_ok();
                }
                fmt.mode = fmt.raw_accepted as i32;
            }
            let mut mix: *mut WAVEFORMATEX = null_mut();
            let hr = unsafe { (client.vtable().GetMixFormat)(client.as_raw(), &mut mix) };
            if hr.is_err() || mix.is_null() {
                if !mix.is_null() {
                    unsafe { CoTaskMemFree(Some(mix as *const c_void)) };
                }
                return Err(say("The device's format can't be read", hr));
            }
            let flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | if req.loopback { AUDCLNT_STREAMFLAGS_LOOPBACK } else { 0 };
            let hr = initialize(&client, AUDCLNT_SHAREMODE_SHARED, flags, 2000000, 0, mix);
            let f = read_format(mix);
            unsafe { CoTaskMemFree(Some(mix as *const c_void)) };
            fmt.rate = f.Format.nSamplesPerSec as i32;
            fmt.channels = f.Format.nChannels as i32;
            fmt.bits = f.Format.wBitsPerSample as i32;
            fmt.valid_bits = valid_bits(&f);
            fmt.float = is_float_format(&f);
            block = f.Format.nBlockAlign as i32;
            if hr.is_err() {
                return Err(say("The device can't be started", hr));
            }
            if !req.loopback {
                // A microphone that is Windows' communications device, opened, would have Windows turn every other
                // sound down as for a call (Sound settings › Communications, 80 % by default): a recording isn't a
                // call. Asked before the stream starts, as it must be; nothing else changes if it can't be.
                let sc = unsafe { client.GetService::<IAudioSessionControl>() };
                if let Ok(sc2) = sc.and_then(|s| s.cast::<IAudioSessionControl2>()) {
                    let _ = unsafe { sc2.SetDuckingPreference(BOOL(1)) };
                }
            }
        }
        ac = client;
        d = Some(dev);
    }
    let known = (fmt.float && fmt.bits == 32) || (!fmt.float && matches!(fmt.bits, 16 | 24 | 32));
    fmt.align = (fmt.bits / 8).wrapping_mul(fmt.channels);
    // (beyond the C: a frame we'd read must fit in the frames Windows hands over, or we'd read past its buffer)
    if !known || fmt.rate <= 0 || fmt.align <= 0 || fmt.align > block {
        return Err(say("The device's format isn't one Hindsight knows", AUDCLNT_E_UNSUPPORTED_FORMAT));
    }
    let _ = unsafe { ac.SetEventHandle(WinHandle(ev)) };
    let cc: IAudioCaptureClient = unsafe { ac.GetService() }.map_err(|e| say("The device can't be read", e.code()))?;
    let ring_cap = fmt.rate as i64 * fmt.align as i64 * RING_SECONDS;
    let ring = usize::try_from(ring_cap).ok().and_then(zeroed::<u8>);
    let hist = zeroed::<f32>(HIST * 2);
    let meter = Meter::new(fmt.rate);
    let (Some(ring), Some(hist), Some(meter)) = (ring, hist, meter) else {
        return Err(say("Out of memory", E_OUTOFMEMORY));
    };
    {
        let mut m = lock(&cap.metering);
        m.meter = Some(meter);
        m.hist = hist;
    }
    {
        let mut s = lock(&cap.state);
        s.ring = ring;
        s.cap = ring_cap;
        s.align = fmt.align as i64;
    }
    if let Err(e) = unsafe { ac.Start() } {
        return Err(say("The device can't be started", e.code()));
    }
    {
        let mut s = lock(&cap.state);
        s.start_time = now();
        s.first_time = -1.0;
    }
    let _ = cap.format.set(fmt);
    cap.running.store(true, Ordering::Relaxed);
    Ok(Session { cc, ac, _ps: ps, _d: d, _en: en, fmt })
}

/// Sets running back to false however the thread ends.
struct Running<'a>(&'a AtomicBool);

impl Drop for Running<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Relaxed);
    }
}

/// The capture thread: opens the device, says how that went, then takes packets until told to stop.
fn capture_thread(cap: Arc<Capture>, req: Request, ready: SyncSender<Result<Format, String>>) {
    let _com = ComScope::enter();
    let ev = Event::new(false);
    let evh = ev.as_ref().map_or(null_mut(), |e| e.0);
    let s = match open(&cap, &req, evh) {
        Ok(s) => s,
        Err(msg) => {
            let _ = ready.send(Err(msg));
            return;
        }
    };
    let _running = Running(&cap.running);
    let _ = ready.send(Ok(s.fmt));
    drop(ready);
    let task = mm_task();
    pump(&cap, &s, req.loopback, evh);
    mm_untask(task);
    let _ = unsafe { s.ac.Stop() };
    cap.running.store(false, Ordering::Relaxed);
    drop(s); // the device before its event (ev) and COM (_com), as the C
}

/// Silence for frames the device didn't send (loopback while nothing plays), in pieces of SILENCE_CHUNK.
fn put_silence(cap: &Capture, fmt: &Format, conv: &mut Vec<f64>, frames: &mut i64, mut n: i64) {
    while n > 0 {
        let k = n.min(SILENCE_CHUNK);
        {
            let mut s = lock(&cap.state);
            s.put(None, k * fmt.align as i64);
            s.frames += k;
            s.silence += k;
        }
        *frames += k;
        cap.feed(fmt, conv, None, k as usize);
        n -= k;
    }
}

/// Takes the device's packets into the ring until stop is set or the device goes.
fn pump(cap: &Capture, s: &Session, loopback: bool, ev: HANDLE) {
    let fmt = s.fmt;
    let rate = fmt.rate as i64;
    let align = fmt.align as usize;
    let start_time = lock(&cap.state).start_time;
    let waits = [cap.stop.0, ev];
    let (vt, raw) = (s.cc.vtable(), s.cc.as_raw());
    let mut frames = 0i64; // only this thread changes it: its own copy, to read without the lock
    let mut first_time = -1.0f64;
    let mut conv: Vec<f64> = Vec::new();
    let mut heard: Vec<u8> = Vec::new(); // a packet on its way to be heard (and filtered first)
    let mut hr;
    loop {
        if unsafe { WaitForMultipleObjects(2, waits.as_ptr(), 0, 10) } == WAIT_OBJECT_0 {
            break;
        }
        let mut got = false;
        loop {
            let mut next = 0u32;
            hr = unsafe { (vt.GetNextPacketSize)(raw, &mut next) };
            if hr.is_err() {
                break;
            }
            if next == 0 && fmt.mode != 2 {
                break;
            }
            let (mut data, mut n, mut flags, mut devpos, mut qpc) = (null_mut::<u8>(), 0u32, 0u32, 0u64, 0u64);
            hr = unsafe { (vt.GetBuffer)(raw, &mut data, &mut n, &mut flags, &mut devpos, &mut qpc) };
            if hr == AUDCLNT_S_BUFFER_EMPTY || n == 0 {
                if hr.is_ok() && n == 0 {
                    let _ = unsafe { (vt.ReleaseBuffer)(raw, 0) };
                }
                break;
            }
            if hr.is_err() {
                break;
            }
            got = true;
            let t = if qpc != 0 { qpc as f64 / 1e7 } else { now() };
            if first_time < 0.0 {
                first_time = t;
                lock(&cap.state).first_time = t;
            } else if flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY.0 as u32 != 0 {
                cap.glitches.fetch_add(1, Ordering::Relaxed);
            }
            // loopback after a pause: what wasn't played was silence; keep the clock
            if loopback {
                let gap = c_i64((t - start_time) * rate as f64) - frames;
                if gap > rate / 50 {
                    put_silence(cap, &fmt, &mut conv, &mut frames, gap);
                }
            }
            let silent = flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0;
            let bytes = n as usize * align;
            // (a buffer marked silent may hold anything: zeros go in, as the C; a missing one too)
            let src = if silent || data.is_null() { None } else { Some(unsafe { std::slice::from_raw_parts(data, bytes) }) };
            {
                let mut st = lock(&cap.state);
                st.pkt_frame = frames;
                st.pkt_time = t;
                frames += n as i64;
                st.frames = frames;
                st.packets += 1;
                st.put(src, bytes as i64);
            }
            cap.feed(&fmt, &mut conv, src, n as usize);
            if cap.tap_out.load(Ordering::Relaxed) != 0 {
                cap.hear(&fmt, src, n as usize, &mut heard);
            }
            let _ = unsafe { (vt.ReleaseBuffer)(raw, n) };
            if fmt.mode == 2 {
                break;
            }
        }
        if hr == AUDCLNT_E_DEVICE_INVALIDATED || hr == AUDCLNT_E_SERVICE_NOT_RUNNING {
            cap.lost.store(true, Ordering::Relaxed);
            break;
        }
        // loopback while nothing plays: Windows sends nothing at all
        if loopback && !got {
            let gap = c_i64((now() - start_time) * rate as f64) - rate / 50 - frames;
            if gap > rate / 20 {
                put_silence(cap, &fmt, &mut conv, &mut frames, gap);
            }
        }
    }
}

/// Starts a capture's thread and waits (8 s at most) for it to say how opening went.
unsafe fn start(req: Request, info: *mut i32, err: *mut u16, errcap: i32) -> *mut c_void {
    let Some(stop) = Event::new(true) else {
        unsafe { put_text(err, errcap, NO_ANSWER) };
        return null_mut();
    };
    let cap = Arc::new(Capture::new(stop));
    let (tx, rx) = sync_channel(1);
    let theirs = cap.clone();
    let spawned = std::thread::Builder::new()
        .name("egcore capture".into())
        .spawn(move || guard((), move || capture_thread(theirs, req, tx)));
    let Ok(th) = spawned else {
        unsafe { put_text(err, errcap, NO_ANSWER) };
        return null_mut();
    };
    match rx.recv_timeout(Duration::from_millis(8000)) {
        Ok(Ok(f)) => {
            *lock(&cap.thread) = Some(th);
            let h = HANDLE_BASE + NEXT.fetch_add(1, Ordering::Relaxed);
            CAPTURES.write().unwrap_or_else(PoisonError::into_inner).insert(h, cap);
            if !info.is_null() {
                let v = [f.rate, f.channels, f.bits, f.valid_bits, f.float as i32, f.align, f.mode, f.raw_accepted as i32];
                unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), info, v.len()) };
            }
            h as *mut c_void
        }
        r => {
            let msg = match r {
                Ok(Err(m)) => m,
                _ => NO_ANSWER.to_string(),
            };
            unsafe { put_text(err, errcap, &msg) };
            cap.stop.set();
            finish(th, 3000, true);
            null_mut()
        }
    }
}

/// Opens a device. info (8 ints): rate, channels, bits, valid bits, float, bytes per frame, mode used (0 shared, 1 raw,
/// 2 exclusive), raw accepted. mode: 0 shared, 1 shared without Windows' effects, 2 exclusive. id: the device's (an
/// empty one: the default). loopback: what an output device plays. Returns NULL and a sentence in err when it can't.
///
/// # Safety
/// id: a string ending in 0, or null. info: room for 8 ints, or null. err: room for errcap units, or null.
#[no_mangle]
pub unsafe extern "C" fn egc_open(id: *const u16, loopback: i32, mode: i32, info: *mut i32, err: *mut u16,
                                  errcap: i32) -> *mut c_void {
    guard(null_mut(), || unsafe {
        let id = wide_n(id, 299);
        start(Request { id, loopback: loopback != 0, mode_want: mode, pid: 0, exclude: false, app_rate: 0, app_ch: 0 },
              info, err, errcap)
    })
}

/// One program's sound, with the programs it started (exclude: everything but them). Always 48 kHz stereo float.
///
/// # Safety
/// As egc_open.
#[no_mangle]
pub unsafe extern "C" fn egc_open_app(pid: u32, exclude: i32, info: *mut i32, err: *mut u16, errcap: i32) -> *mut c_void {
    guard(null_mut(), || unsafe {
        // like the PC's sound: nothing comes while it's quiet, so silence keeps the clock
        start(Request { id: Vec::new(), loopback: true, mode_want: 0, pid, exclude: exclude != 0, app_rate: 0, app_ch: 0 },
              info, err, errcap)
    })
}

/// The same, in a format of the caller's choosing (float; the rate and channels of the device the rest is recorded
/// from, so programs' sound can stand in for it).
///
/// # Safety
/// As egc_open.
#[no_mangle]
pub unsafe extern "C" fn egc_open_app_fmt(pid: u32, exclude: i32, rate: i32, ch: i32, info: *mut i32, err: *mut u16,
                                          errcap: i32) -> *mut c_void {
    guard(null_mut(), || unsafe {
        start(Request { id: Vec::new(), loopback: true, mode_want: 0, pid, exclude: exclude != 0, app_rate: rate,
                        app_ch: ch }, info, err, errcap)
    })
}

/// Bytes as the device gave them; first: the number of the first frame given. Returns the bytes copied.
///
/// # Safety
/// buf: room for maxbytes bytes. first: an int64, or null.
#[no_mangle]
pub unsafe extern "C" fn egc_read(h: *mut c_void, buf: *mut u8, maxbytes: i32, first: *mut i64) -> i32 {
    guard(0, || {
        let Some(c) = capture(h as usize) else { return 0 };
        let mut s = lock(&c.state);
        if s.ring.is_empty() {
            return 0;
        }
        let avail = s.readable(maxbytes as i64);
        if !first.is_null() {
            unsafe { *first = s.rd / s.align };
        }
        if avail > 0 {
            if buf.is_null() {
                return 0;
            }
            s.take(unsafe { std::slice::from_raw_parts_mut(buf, avail as usize) });
        }
        avail as i32
    })
}

/// out (7 int64s): frames captured, glitches, frames lost because nobody read, frames of silence put in, device gone
/// (0/1), packets, frames waiting to be read.
///
/// # Safety
/// out: room for 7 int64s.
#[no_mangle]
pub unsafe extern "C" fn egc_status(h: *mut c_void, out: *mut i64) {
    guard((), || {
        if out.is_null() {
            return;
        }
        let Some(c) = capture(h as usize) else { return };
        let s = c.status();
        let v = [s.frames, s.glitches, s.overrun, s.silence, s.lost as i64, s.packets, s.waiting];
        unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), out, v.len()) };
    })
}

/// The newest packet: its first frame and when it was recorded, plus when capture started and the first packet came
/// (QPC seconds).
///
/// # Safety
/// frame: an int64. times: room for 3 doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_clock(h: *mut c_void, frame: *mut i64, times: *mut f64) {
    guard((), || {
        if frame.is_null() || times.is_null() {
            return;
        }
        let Some(c) = capture(h as usize) else { return };
        let k = c.clock();
        unsafe {
            *frame = k.frame;
            *times = k.packet_time;
            *times.add(1) = k.start_time;
            *times.add(2) = k.first_time;
        }
    })
}

/// Seconds on the performance counter: the clock of egc_clock (Python's time.perf_counter()).
#[no_mangle]
pub extern "C" fn egc_now() -> f64 {
    guard(0.0, now)
}

/// n bytes from a pipe or file into buf, as many reads as it takes (FFmpeg writes a picture 32 KB at a time): one call
/// for a whole picture of the preview, not one from Python for each piece. Returns the bytes read: fewer at the end.
///
/// # Safety
/// handle: a readable file or pipe handle. buf: room for n bytes.
#[no_mangle]
pub unsafe extern "C" fn egc_read_full(handle: *mut c_void, buf: *mut u8, n: i32) -> i32 {
    guard(0, || {
        if buf.is_null() {
            return 0;
        }
        let mut got = 0i32;
        while got < n {
            let mut k = 0u32;
            let ok = unsafe { ReadFile(handle as HANDLE, buf.add(got as usize), (n - got) as u32, &mut k, null_mut()) };
            if ok == 0 || k == 0 {
                break;
            }
            got += k as i32;
        }
        got
    })
}

/// The meter as egmeter.h reads it: 40 doubles (see audio.py's Meter).
///
/// # Safety
/// out: room for 40 doubles.
#[no_mangle]
pub unsafe extern "C" fn egc_meter(h: *mut c_void, out: *mut f64) {
    guard((), || {
        if out.is_null() {
            return;
        }
        let Some(c) = capture(h as usize) else { return };
        let o = {
            let mut m = lock(&c.metering);
            c.touch(&mut m);
            match m.meter.as_mut() {
                Some(mt) => mt.read(),
                None => return,
            }
        };
        let v = o.to_array();
        unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), out, v.len()) };
    })
}

/// The meter from silence again.
#[no_mangle]
pub extern "C" fn egc_meter_reset(h: *mut c_void) {
    guard((), || {
        let Some(c) = capture(h as usize) else { return };
        let mut m = lock(&c.metering);
        c.touch(&mut m);
        if let Some(mt) = m.meter.as_mut() {
            mt.reset();
        }
    })
}

/// The spectrum of the newest n frames (a power of two, 256..65536) in cols columns from fmin to fmax, levels of sines
/// in dBFS. chan: 0 both, 1 left, 2 right, 3 middle, 4 sides, 5 the pair (out2: right), 6 phase; win: 0 Hann,
/// 1 Blackman-Harris, 2 flat-top. Returns 0 until there's enough (the first call starts measuring).
///
/// # Safety
/// out (and out2 unless null): room for cols floats.
#[no_mangle]
pub unsafe extern "C" fn egc_spectrum(h: *mut c_void, n: i32, chan: i32, win: i32, out: *mut f32, out2: *mut f32,
                                      cols: i32, fmin: f64, fmax: f64) -> i32 {
    guard(0, || {
        let Some(c) = capture(h as usize) else { return 0 };
        if n < 256 || n as usize > HIST {
            return 0;
        }
        let n = n as usize;
        // (room only: filled by copying, not cleared first, as the C's malloc)
        let mut tmp: Vec<f32> = Vec::new();
        if tmp.try_reserve_exact(2 * n).is_err() {
            return 0;
        }
        let have = {
            let mut m = lock(&c.metering);
            c.touch(&mut m);
            let have = m.hist_n >= n as i64 && m.hist.len() == HIST * 2;
            if have {
                // the newest n frames, oldest first
                let start = (m.hist_w + HIST - n) % HIST;
                let first = n.min(HIST - start);
                tmp.extend_from_slice(&m.hist[start * 2..(start + first) * 2]);
                tmp.extend_from_slice(&m.hist[..(n - first) * 2]);
            }
            have
        };
        if !have || cols < 1 || out.is_null() {
            return 0;
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out, cols as usize) };
        let out2 = (!out2.is_null()).then(|| unsafe { std::slice::from_raw_parts_mut(out2, cols as usize) });
        super::dsp::ana_core(&tmp, n as i32, c.format().rate, chan, win, true, out, out2, cols, fmin, fmax) as i32
    })
}

/// Hearing yourself as the sound comes: each packet the capture takes is run through the filter chain fx (egc_fx_new's
/// handle; null for none) and written to the output out (egc_out_open's; null: stop). On the capture's own thread,
/// packet by packet, so it's heard as soon as can be. Returns 1, or 0 for a capture that isn't open.
#[no_mangle]
pub extern "C" fn egc_listen(h: *mut c_void, out: *mut c_void, fx: *mut c_void) -> i32 {
    guard(0, || {
        let Some(c) = capture(h as usize) else { return 0 };
        c.tap_fx.store(fx as usize, Ordering::Relaxed);
        c.tap_out.store(out as usize, Ordering::Relaxed);
        1
    })
}

/// Stops a capture and lets it go: its thread is waited for (5 s at most), the memory is freed once no other call
/// is using it. The number means nothing after.
#[no_mangle]
pub extern "C" fn egc_close(h: *mut c_void) {
    guard((), || {
        let c = CAPTURES.write().unwrap_or_else(PoisonError::into_inner).remove(&(h as usize));
        let Some(c) = c else { return };
        c.stop.set();
        let th = lock(&c.thread).take();
        if let Some(th) = th {
            finish(th, 5000, true);
        }
    })
}

#[cfg(feature = "probe")]
pub(super) fn probe_to_stereo(src: &[u8], n: usize, ch: i32, bits: i32, flt: bool, dst: &mut [f64]) {
    to_stereo(src, n, ch, bits, flt, dst)
}
