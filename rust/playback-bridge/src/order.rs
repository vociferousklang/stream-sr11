//! One scratch buffer split into live and saved slots. No retained pointers.
use sr11_playback::queue::order::{apply, Edit, LIMIT};

/// Returns the common length of the two result orders or -1 on failure.
/// # Safety
/// The caller provides 2 * capacity initialised, exclusively borrowed u32s.
#[no_mangle]
pub unsafe extern "C" fn sr11_queue_order_v1(
    data: *mut u32,
    capacity: usize,
    n: usize,
    shuffled: u8,
    op: u8,
    a: usize,
    b: usize,
) -> i64 {
    if data.is_null()
        || !data.is_aligned()
        || capacity == 0
        || capacity > LIMIT
        || n > capacity
        || shuffled > 1
    {
        return -1;
    }
    std::panic::catch_unwind(|| {
        let edit = match op {
            0 => Edit::Insert(a, b),
            1 => Edit::Remove(a),
            2 => Edit::Move(a, b),
            3 => Edit::Keep(a),
            4 => Edit::Shuffle(a),
            5 => Edit::Injected(a),
            6 => Edit::Restore,
            7 => Edit::Replace(a),
            _ => return -1,
        };
        // SAFETY: capacity is bounded above and Python owns the whole allocation.
        let buf = unsafe { std::slice::from_raw_parts_mut(data, capacity * 2) };
        let (live, saved) = buf.split_at_mut(capacity);
        let Some((next, base)) = apply(&saved[..n], shuffled == 1, edit, &live[..n]) else {
            return -1;
        };
        if next.len() > capacity || next.len() != base.len() {
            return -1;
        }
        live[..next.len()].copy_from_slice(&next);
        saved[..base.len()].copy_from_slice(&base);
        next.len() as i64
    })
    .unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn insufficient_output_is_unchanged() {
        let mut buf = [0, 1, 0, 1];
        // SAFETY: four initialised slots for capacity two.
        let result = unsafe { sr11_queue_order_v1(buf.as_mut_ptr(), 2, 2, 0, 0, 1, 1) };
        assert_eq!(result, -1);
        assert_eq!(buf, [0, 1, 0, 1]);
    }
}
