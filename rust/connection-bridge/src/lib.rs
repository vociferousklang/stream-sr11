//! Scalar ABI. No socket, address, session pointer or command crosses the bridge.
#![forbid(unsafe_op_in_unsafe_fn)]
use sr11_connection::{
    runtime::{current, settle, Recovery, RetryPolicy},
    Reason,
};

/// Nonnegative seconds for retry, -1 terminal, -2 cancelled, -3 invalid input.
#[no_mangle]
pub extern "C" fn sr11_connection_failure_v1(
    code: u8,
    attempt: u32,
    attempts: u32,
    cancelled: u8,
    initial: f64,
    cap: f64,
    multiplier: f64,
) -> f64 {
    let reason = match code {
        0 => Reason::ClientRequest,
        1 => Reason::PeerFin,
        2 => Reason::PeerRst,
        3 => Reason::Refused,
        4 => Reason::ConnectTimeout,
        5 => Reason::RequestTimeout,
        6 => Reason::Eof,
        7 => Reason::TransportError,
        8 => Reason::ProtocolError,
        9 => Reason::Cancelled,
        _ => return -3.,
    };
    if cancelled > 1 {
        return -3.;
    }
    let policy = RetryPolicy {
        attempts,
        initial,
        cap,
        multiplier,
    };
    match policy.failure(reason, attempt, cancelled == 1) {
        Some(Recovery::Retry(delay)) => delay,
        Some(Recovery::Failed) => -1.,
        Some(Recovery::Cancelled) => -2.,
        None => -3.,
    }
}

#[no_mangle]
pub extern "C" fn sr11_connection_current_v1(connected: u8, active: u64, observed: u64) -> i32 {
    if connected > 1 {
        return -1;
    }
    i32::from(current(connected == 1, active, observed))
}

#[no_mangle]
pub extern "C" fn sr11_connection_settle_v1(closed: f64, now: f64, interval: f64) -> f64 {
    settle(closed, now, interval).unwrap_or(-1.)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn invalid_codes_and_max_generation() {
        assert_eq!(sr11_connection_failure_v1(255, 1, 2, 0, 0., 2., 2.), -3.);
        assert_eq!(sr11_connection_current_v1(1, u64::MAX, 0), 0);
        assert_eq!(sr11_connection_current_v1(1, u64::MAX, u64::MAX), 1);
        assert_eq!(sr11_connection_current_v1(2, 1, 1), -1);
    }
}
