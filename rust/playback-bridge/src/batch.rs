//! Scan the entire read before changing the observer. The caller owns the
//! partial tail and publishes the per-frame changes in delivery order.
use super::REGISTRY;
use sr11_decoder::{DecodeError, FrameDecoder};
use sr11_playback::{Change, Observer, Playback};
use std::{panic::catch_unwind, slice};

const UNAVAILABLE: i32 = -3;
const IGNORED: i64 = -7;
const INVALID: i64 = -8;

// Nonnegative values are progress in ms. Codes -1..-6 encode the playback
// label and whether a status patch starts a different track/queue position.
fn event(observer: &mut Observer, id: u64, wire: &[u8]) -> i64 {
    let command = wire[..4].try_into().unwrap();
    match observer.observe_parts(id, command, &wire[8..]) {
        Ok(Change::Progress(ms)) => i64::from(ms),
        Ok(Change::Status { song_changed }) => {
            let label = match observer.playback() {
                Playback::Playing => 0,
                Playback::Paused => 1,
                Playback::Unknown => 2,
            };
            -1 - label - if song_changed { 3 } else { 0 }
        }
        Ok(Change::Ignored) => IGNORED,
        Err(_) => INVALID,
    }
}

fn batch(id: u64, wire: &[u8], sizes: &mut [u16], results: &mut [i64]) -> i32 {
    let mut count = 0;
    match FrameDecoder::scan(wire, |n| {
        count += 1;
        sizes[count] = n;
    }) {
        Ok(pending) => sizes[0] = pending.unwrap_or(0),
        Err(DecodeError::InvalidHeader) => return -1,
        Err(DecodeError::ShortLength) => return -2,
        Err(_) => return UNAVAILABLE,
    }
    if count == 0 {
        return 0;
    }
    let Ok(mut registry) = REGISTRY.lock() else {
        return UNAVAILABLE;
    };
    let Some(observer) = registry.sessions.get_mut(&id) else {
        return UNAVAILABLE;
    };
    let mut offset = 0;
    for i in 1..=count {
        let end = offset + usize::from(sizes[i]);
        results[i] = event(observer, id, &wire[offset..end]);
        offset = end;
    }
    count as i32
}

/// One result per complete frame. On bridge failure discard the handle.
///
/// # Safety
/// The input is readable for len bytes. Both arrays are aligned, writable
/// for capacity elements, disjoint from each other and the input, and held
/// exclusively throughout the call.
#[no_mangle]
pub unsafe extern "C" fn sr11_playback_batch_v1(
    input: *const u8,
    len: usize,
    sizes: *mut u16,
    capacity: usize,
    id: u64,
    results: *mut i64,
) -> i32 {
    let slots = 1 + len / 8;
    if len > 1 << 20
        || capacity < slots
        || input.is_null()
        || sizes.is_null()
        || !sizes.is_aligned()
        || results.is_null()
        || !results.is_aligned()
    {
        return UNAVAILABLE;
    }
    catch_unwind(|| {
        // SAFETY: the adapter retains immutable bytes and separate ctypes arrays.
        let wire = unsafe { slice::from_raw_parts(input, len) };
        let lengths = unsafe { slice::from_raw_parts_mut(sizes, slots) };
        let changes = unsafe { slice::from_raw_parts_mut(results, slots) };
        batch(id, wire, lengths, changes)
    })
    .unwrap_or(UNAVAILABLE)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{sr11_playback_close_v1, sr11_playback_open_v1};
    #[test]
    fn malformed_tail_cannot_advance_state() {
        let id = sr11_playback_open_v1();
        let mut sizes = [0; 12];
        let mut events = [0; 12];
        assert_eq!(
            batch(
                id,
                b"a2020013{\"state\":1}xxxx0008",
                &mut sizes,
                &mut events
            ),
            -1
        );
        assert_eq!(
            batch(
                id,
                b"a2020010{\"id\":2}a1030010000003e8a599000c0",
                &mut sizes,
                &mut events
            ),
            2
        );
        assert_eq!(&sizes[..3], &[12, 16, 16]);
        assert_eq!(&events[1..3], &[-3, 1000]);
        sr11_playback_close_v1(id);
    }

    #[test]
    fn mixed_frame_order() {
        let id = sr11_playback_open_v1();
        let mut sizes = [0; 15];
        let mut events = [0; 15];
        let wire = b"a599000c0301A2020013{\"state\":0}a1030010FFFFFFFFa1030010+0000001a2020019{\"song\":{\"id\":2}}";
        assert_eq!(batch(id, wire, &mut sizes, &mut events), 5);
        assert_eq!(&events[1..6], &[-7, -1, 4294967295, -8, -4]);
        sr11_playback_close_v1(id);
    }
}
