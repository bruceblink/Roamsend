//! Write a Unicode ticket through a verified, live window on its own UI thread.

use std::{io, num::NonZeroIsize, ptr, time::Instant};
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

struct ClipboardGuard(bool);
impl ClipboardGuard {
    fn close(mut self) -> io::Result<()> {
        // SAFETY: the current UI thread owns this open clipboard.
        if unsafe { CloseClipboard() } == 0 {
            return Err(io::Error::last_os_error());
        }
        self.0 = false;
        Ok(())
    }
}
impl Drop for ClipboardGuard {
    fn drop(&mut self) {
        // SAFETY: this guard is created only after OpenClipboard succeeded.
        if self.0 && unsafe { CloseClipboard() } == 0 {
            tracing::warn!(error = %io::Error::last_os_error(), "clipboard cleanup failed");
        }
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
    }
    let opened = Instant::now();
    // SAFETY: owner was validated as our live window on the current UI thread.
    if unsafe { OpenClipboard(hwnd) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let open_ms = opened.elapsed().as_millis();
    let clipboard = ClipboardGuard(true);
    // EmptyClipboard notifies the previous owner before our write. A stalled
    // owner message loop can delay this operation, with the clipboard open.
    let emptied = Instant::now();
    // SAFETY: the verified non-null owner opened the clipboard.
    if unsafe { EmptyClipboard() } == 0 {
        return Err(io::Error::last_os_error());
    }
    let empty_ms = emptied.elapsed().as_millis();
    let set = Instant::now();
    // SAFETY: the block is unlocked and still ours until a successful transfer.
    if unsafe { SetClipboardData(CF_UNICODETEXT, memory.0) }.is_null() {
        return Err(io::Error::last_os_error());
    }
    memory.0 = ptr::null_mut();
    let set_ms = set.elapsed().as_millis();
    let closed = Instant::now();
    let result = clipboard.close();
    tracing::info!(
        open_ms,
        empty_ms,
        set_ms,
        close_ms = closed.elapsed().as_millis(),
        close_ok = result.is_ok(),
        "ticket clipboard native write stages"
    );
    result
}
