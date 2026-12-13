//! Stateless binding for a trusted in-process caller. Never retains caller memory.
#![deny(unsafe_op_in_unsafe_fn)]
use sr11_decoder::{DecodeError, FrameDecoder};
use std::panic::catch_unwind;
use std::slice;

const MAX_BYTES: usize = 1 << 20;
const UNAVAILABLE: i32 = -3;

fn decode(input: &[u8], output: &mut [u16]) -> i32 {
    let mut count = 0;
    let pending = FrameDecoder::scan(input, |length| {
        count += 1;
        output[count] = length;
    });
    match pending {
        Ok(length) => {
            output[0] = length.unwrap_or(0);
            count as i32
        }
        Err(DecodeError::InvalidHeader) => -1,
        Err(DecodeError::ShortLength) => -2,
        Err(_) => UNAVAILABLE,
    }
}

/// Return the number of complete frames or a negative error. On success
/// output[0] is the pending frame length (zero until a header is complete).
/// The remaining slots contain total wire lengths in order.
///
/// # Safety
/// The caller supplies disjoint live buffers for this call: input points to
/// len readable bytes and output to capacity writable, aligned u16 elements.
/// No concurrent mutation of input or access to output is permitted.
#[no_mangle]
pub unsafe extern "C" fn sr11_decode_v1(
    input: *const u8,
    len: usize,
    output: *mut u16,
    capacity: usize,
) -> i32 {
    if len > MAX_BYTES
        || input.is_null()
        || output.is_null()
        || !output.is_aligned()
        || capacity < 1 + len / 8
    {
        return UNAVAILABLE;
    }
    catch_unwind(|| {
        // SAFETY: the Python adapter keeps immutable bytes and a separate
        // ctypes u16 array alive. Both lengths are bounded above.
        let bytes = unsafe { slice::from_raw_parts(input, len) };
        let lengths = unsafe { slice::from_raw_parts_mut(output, 1 + len / 8) };
        decode(bytes, lengths)
    })
    .unwrap_or(UNAVAILABLE)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frames_and_partial_tail() {
        let mut out = [0; 4];
        assert_eq!(decode(b"a599000c0301a1030010ab", &mut out), 1);
        assert_eq!(&out[..2], &[16, 12]);
        assert_eq!(decode(b"abcD0008abcd0008ab", &mut out), 2);
        assert_eq!(&out[..3], &[0, 8, 8]);
    }

    #[test]
    fn invalid_data_is_not_a_bridge_failure() {
        assert_eq!(decode(b"a1030008abcd0007", &mut [0; 3]), -2);
        assert_eq!(decode(b"X0010008", &mut [0; 2]), -1);
    }

    #[test]
    fn small_output_is_rejected_before_writing() {
        let mut output = [77u16];
        // SAFETY: both buffers satisfy the declared sizes.
        let code = unsafe { sr11_decode_v1(b"abcd0008".as_ptr(), 8, output.as_mut_ptr(), 1) };
        assert_eq!(code, UNAVAILABLE);
        assert_eq!(output, [77]);
    }
}
