//! Compatibility client clipboard boundary. Rune owns the future native UI.

use super::*;

impl AlterSendmeApp {
    /// Windows GPUI Fast 0.1.19 opens the clipboard without an owner HWND.
    /// EmptyClipboard then clears the owner and SetClipboardData can fail.
    pub(super) fn write_ticket_clipboard(&self, ticket: &str, _cx: &mut Context<Self>) -> bool {
        #[cfg(windows)]
        {
            match self
                .clipboard_owner
                .ok_or_else(|| std::io::Error::other("missing clipboard owner"))
                .and_then(|owner| windows_clipboard::write_text(owner, ticket))
            {
                Ok(()) => true,
                Err(error) => {
                    // Only the OS error is logged, never the bearer ticket.
                    tracing::warn!(error = %error, "ticket clipboard write failed");
                    false
                }
            }
        }
        #[cfg(not(windows))]
        {
            _cx.write_to_clipboard(ticket.to_owned().into());
            true
        }
    }
}

#[cfg(windows)]
#[path = "windows_clipboard.rs"]
mod windows_clipboard;

#[cfg(windows)]
pub(super) fn window_owner(window: &Window) -> Option<std::num::NonZeroIsize> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    match HasWindowHandle::window_handle(window).ok()?.as_raw() {
        RawWindowHandle::Win32(handle) => Some(handle.hwnd),
        _ => None,
    }
}
