//! Write a Unicode ticket through a verified, live window on its own UI thread.

use std::{io, num::NonZeroIsize, ptr};
use windows_sys::Win32::{
    Foundation::{GetLastError, GlobalFree, HGLOBAL, HWND, SetLastError},
    System::{
        DataExchange::{CloseClipboard, EmptyClipboard, OpenClipboard, SetClipboardData},
        Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalUnlock},
        Threading::{GetCurrentProcessId, GetCurrentThreadId},
    },
    UI::WindowsAndMessaging::GetWindowThreadProcessId,
};

// Standard Win32 clipboard format CF_UNICODETEXT.
const CF_UNICODETEXT: u32 = 13;

struct GlobalMemory(HGLOBAL);
impl Drop for GlobalMemory {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: this guard owns an untransferred allocation.
            unsafe { GlobalFree(self.0) };
        }
    }
}

struct ClipboardGuard;
impl Drop for ClipboardGuard {
    fn drop(&mut self) {
        // SAFETY: this guard is created only after OpenClipboard succeeded.
        unsafe { CloseClipboard() };
    }
}

pub(super) fn write_text(owner: NonZeroIsize, text: &str) -> io::Result<()> {
    let hwnd = owner.get() as HWND;
    let mut pid = 0;
    // SAFETY: the handle is captured from the app's own window; validate it
    // before opening the clipboard, including callbacks after focus changes.
    let thread = unsafe { GetWindowThreadProcessId(hwnd, &mut pid) };
    if thread == 0
        || thread != unsafe { GetCurrentThreadId() }
        || pid != unsafe { GetCurrentProcessId() }
    {
        return Err(io::Error::other(
            "clipboard owner is no longer on the app UI thread",
        ));
    }
    if text.contains('\0') {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "clipboard text contains NUL",
        ));
    }
    let words: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
    // Allocate and fill before touching the existing clipboard. The system
    // takes ownership only after SetClipboardData succeeds.
    let mut memory = GlobalMemory(unsafe {
        GlobalAlloc(GMEM_MOVEABLE, std::mem::size_of_val(words.as_slice()))
    });
    if memory.0.is_null() {
        return Err(io::Error::last_os_error());
    }
    let buffer = unsafe { GlobalLock(memory.0) }.cast::<u16>();
    if buffer.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the movable block holds exactly the encoded NUL-terminated text.
    unsafe {
        ptr::copy_nonoverlapping(words.as_ptr(), buffer, words.len());
        SetLastError(0);
        if GlobalUnlock(memory.0) == 0 && GetLastError() != 0 {
            return Err(io::Error::last_os_error());
        }
        if OpenClipboard(hwnd) == 0 {
            return Err(io::Error::last_os_error());
        }
    }
    let _clipboard = ClipboardGuard;
    // SAFETY: the verified non-null owner opened the clipboard. The global
    // block is unlocked and still ours until a successful transfer.
    unsafe {
        if EmptyClipboard() == 0 || SetClipboardData(CF_UNICODETEXT, memory.0).is_null() {
            return Err(io::Error::last_os_error());
        }
    }
    memory.0 = ptr::null_mut();
    Ok(())
}
