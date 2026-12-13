//! Pure policy for a host-owned LOCAL session. No network or thread ownership.
use crate::Reason;

pub fn current(connected: bool, active: u64, observed: u64) -> bool {
    connected && active == observed
}

#[derive(Debug, PartialEq)]
pub enum Recovery {
    Cancelled,
    Failed,
    Retry(f64),
}

#[derive(Clone, Copy)]
pub struct RetryPolicy {
    pub attempts: u32,
    pub initial: f64,
    pub cap: f64,
    pub multiplier: f64,
}

impl RetryPolicy {
    pub fn failure(self, reason: Reason, attempt: u32, cancelled: bool) -> Option<Recovery> {
        if attempt == 0
            || attempt > self.attempts
            || !self.initial.is_finite()
            || !self.cap.is_finite()
            || !self.multiplier.is_finite()
            || self.initial < 0.
            || self.initial > self.cap
            || self.multiplier < 1.
        {
            return None;
        }
        if cancelled || reason == Reason::Cancelled {
            return Some(Recovery::Cancelled);
        }
        if attempt == self.attempts || !reason.retryable() {
            return Some(Recovery::Failed);
        }
        let delay = if self.initial == 0. {
            0.
        } else {
            (self.initial * self.multiplier.powf(f64::from(attempt - 1))).min(self.cap)
        };
        Some(Recovery::Retry(delay))
    }
}

/// Called only after the owner explicitly requests a connection or scan.
pub fn settle(closed: f64, now: f64, interval: f64) -> Option<f64> {
    if !closed.is_finite() || !now.is_finite() || !interval.is_finite() || interval < 0. {
        return None;
    }
    Some((closed + interval - now).max(0.))
}

#[cfg(test)]
mod tests {
    use super::*;
    const P: RetryPolicy = RetryPolicy {
        attempts: 5,
        initial: 2.,
        cap: 4.,
        multiplier: 1.5,
    };
    #[test]
    fn bounded_transient_only() {
        for (n, delay) in [(1, 2.), (2, 3.), (3, 4.), (4, 4.)] {
            assert_eq!(
                P.failure(Reason::PeerRst, n, false),
                Some(Recovery::Retry(delay))
            );
        }
        assert_eq!(P.failure(Reason::PeerFin, 5, false), Some(Recovery::Failed));
        assert_eq!(
            P.failure(Reason::ProtocolError, 1, false),
            Some(Recovery::Failed)
        );
        assert_eq!(
            P.failure(Reason::Refused, 1, true),
            Some(Recovery::Cancelled)
        );
        assert_eq!(
            P.failure(Reason::Cancelled, 1, false),
            Some(Recovery::Cancelled)
        );
        assert_eq!(P.failure(Reason::Refused, 0, false), None);
    }
    #[test]
    fn generation_and_settle() {
        assert!(!current(false, 1, 1));
        assert!(!current(true, 2, 1));
        assert!(current(true, 2, 2));
        assert_eq!(settle(5., 6.5, 2.), Some(0.5));
        assert_eq!(settle(5., 8., 2.), Some(0.));
        assert_eq!(settle(f64::NAN, 1., 2.), None);
    }
}
