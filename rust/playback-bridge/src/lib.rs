//! Per-session playback observers. The host owns all I/O and output buffers.
#![deny(unsafe_op_in_unsafe_fn)]
mod batch;
mod order;
mod queue;
use sr11_decoder::Frame;
use sr11_playback::{Change, Error, Observer};
use std::collections::HashMap;
use std::panic::catch_unwind;
use std::sync::{LazyLock, Mutex};

const FAILED: i64 = -1;
const INVALID_PROGRESS: i64 = -2;
const MAX_PAYLOAD: usize = 65535 - 8;
const MAX_REPLY: usize = 1 << 20;

#[derive(Default)]
struct Registry {
    next: u64,
    sessions: HashMap<u64, Observer>,
}

static REGISTRY: LazyLock<Mutex<Registry>> = LazyLock::new(|| Mutex::new(Registry::default()));

/// Handles are monotonic integers, never exposed native pointers.
#[no_mangle]
pub extern "C" fn sr11_playback_open_v1() -> u64 {
    catch_unwind(|| {
        let mut registry = REGISTRY.lock().ok()?;
        let id = registry.next.checked_add(1)?;
        let mut observer = Observer::default();
        observer.begin(id).ok()?;
        registry.next = id;
        registry.sessions.insert(id, observer);
        Some(id)
    })
    .ok()
    .flatten()
    .unwrap_or(0)
}

#[no_mangle]
pub extern "C" fn sr11_playback_close_v1(id: u64) {
    let _ = catch_unwind(|| {
        if let Ok(mut registry) = REGISTRY.lock() {
            registry.sessions.remove(&id);
        }
    });
}

fn observe(id: u64, progress: bool, payload: &[u8], output: &mut [u8]) -> i64 {
    let Ok(mut registry) = REGISTRY.lock() else {
        return FAILED;
    };
    let Some(observer) = registry.sessions.get_mut(&id) else {
        return FAILED;
    };
    let frame = Frame {
        command: if progress { *b"a103" } else { *b"a202" },
        payload: payload.to_vec(),
    };
    match observer.observe(id, &frame) {
        Ok(Change::Progress(ms)) => i64::from(ms),
        Err(Error::InvalidProgress) => INVALID_PROGRESS,
        Ok(Change::Status { .. } | Change::Ignored) => {
            let Some(value) = observer.snapshot() else {
                return FAILED;
            };
            let mut writer = std::io::Cursor::new(output);
            if serde_json::to_writer(&mut writer, &value).is_err() {
                return FAILED;
            }
            writer.position() as i64
        }
        _ => FAILED,
    }
}

/// Return progress in milliseconds or the byte count of a status snapshot.
/// On FAILED discard the observer, even if it already consumed the frame.
///
/// # Safety
/// Input and output must be separate live allocations for the specified
/// lengths. Input must be readable and output exclusively writable until return.
#[no_mangle]
pub unsafe extern "C" fn sr11_playback_apply_v1(
    id: u64,
    progress: u8,
    input: *const u8,
    len: usize,
    output: *mut u8,
    capacity: usize,
) -> i64 {
    if input.is_null()
        || output.is_null()
        || len > MAX_PAYLOAD
        || capacity > MAX_REPLY
        || progress > 1
    {
        return FAILED;
    }
    catch_unwind(|| {
        // SAFETY: ctypes holds both allocated buffers throughout this call.
        let payload = unsafe { std::slice::from_raw_parts(input, len) };
        let target = unsafe { std::slice::from_raw_parts_mut(output, capacity) };
        observe(id, progress == 1, payload, target)
    })
    .unwrap_or(FAILED)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn independent_handles_and_stale_calls() {
        let a = sr11_playback_open_v1();
        let b = sr11_playback_open_v1();
        assert_ne!(a, b);
        assert_eq!(observe(a, true, b"ffffffff", &mut []), 4294967295);
        let mut out = [0; 512];
        let len = observe(b, false, br#"{"state":1}"#, &mut out);
        let snapshot: serde_json::Value = serde_json::from_slice(&out[..len as usize]).unwrap();
        assert!(snapshot["progress_ms"].is_null());
        assert_eq!(snapshot["revision"], 1);
        assert_eq!(snapshot["playback"], "paused");
        sr11_playback_close_v1(a);
        sr11_playback_close_v1(a);
        assert_eq!(observe(a, true, b"00000000", &mut []), FAILED);
        sr11_playback_close_v1(b);
    }

    #[test]
    fn bad_progress_and_short_output_are_distinct() {
        let id = sr11_playback_open_v1();
        assert_eq!(observe(id, true, b"+0000001", &mut []), INVALID_PROGRESS);
        assert_eq!(observe(id, false, b"{}", &mut [0; 4]), FAILED);
        sr11_playback_close_v1(id);
    }
}
