//! Pure queue decisions. No controller references, clock, locks or persistence.
pub mod order;
pub use crate::ownership::Repeat;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Step {
    Stop,
    Adjacent,
    First,
    Last,
}

/// A manual skip may wrap. An observed device transition never wraps implicitly.
pub fn manual(forward: bool, adjacent: bool, repeat: Repeat) -> Step {
    if adjacent {
        Step::Adjacent
    } else if repeat != Repeat::All {
        Step::Stop
    } else if forward {
        Step::First
    } else {
        Step::Last
    }
}

#[derive(Debug, Default, Clone, Copy)]
pub struct Sample {
    pub state: Option<u32>,
    pub progress: Option<u32>,
}

fn near_end(progress: u32, duration: Option<u32>) -> bool {
    let Some(ms) = duration.filter(|&d| d > 0) else {
        return false;
    };
    let tolerance = (f64::from(ms) * 0.05).clamp(1., 5000.);
    f64::from(progress) >= f64::from(ms) - tolerance
}

#[derive(Debug, PartialEq, Eq)]
pub enum Transition {
    Advance,
    Finish,
    Detach,
    DetachWithHint,
}

/// The host already excluded stale, pending, detached and unchanged observations.
/// None means there is no next queue entry. Some(false) means it did not match.
pub fn transition(
    repeat: Repeat,
    next_matches: Option<bool>,
    previous: Sample,
    duration: Option<u32>,
    now: Sample,
) -> Transition {
    if next_matches == Some(true) && repeat != Repeat::One {
        return Transition::Advance;
    }
    if next_matches.is_none() && repeat == Repeat::Off {
        return Transition::Finish;
    }
    if previous.state == Some(0)
        && previous.progress.is_some_and(|p| near_end(p, duration))
        && (now.state == Some(2) || now.progress.is_some_and(|p| p <= 2000))
    {
        Transition::DetachWithHint
    } else {
        Transition::Detach
    }
}

/// Only the host measures the ten-second interval and commits completion.
pub fn watch_final(now: Sample, duration: Option<u32>) -> bool {
    matches!(now.state, Some(1 | 2)) && now.progress.is_none_or(|p| near_end(p, duration))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn manual_wrap_is_explicit() {
        assert_eq!(manual(true, false, Repeat::All), Step::First);
        assert_eq!(manual(false, false, Repeat::All), Step::Last);
        assert_eq!(manual(true, false, Repeat::One), Step::Stop);
        assert_eq!(manual(true, true, Repeat::One), Step::Adjacent);
    }
    #[test]
    fn hint_cannot_authorise_a_write() {
        let old = Sample {
            state: Some(0),
            progress: Some(195000),
        };
        let new = Sample {
            state: None,
            progress: Some(2000),
        };
        let decide = |r, n| transition(r, n, old, Some(200000), new);
        assert_eq!(decide(Repeat::Off, Some(true)), Transition::Advance);
        assert_eq!(decide(Repeat::One, Some(true)), Transition::DetachWithHint);
        assert_eq!(decide(Repeat::All, None), Transition::DetachWithHint);
        assert_eq!(decide(Repeat::Off, None), Transition::Finish);
        assert_eq!(decide(Repeat::Off, Some(false)), Transition::DetachWithHint);
    }
    #[test]
    fn finish_boundaries() {
        let watch = |p, d| {
            watch_final(
                Sample {
                    state: Some(1),
                    progress: p,
                },
                d,
            )
        };
        assert!(watch(None, None));
        assert!(!watch(Some(0), None));
        assert!(watch(Some(950), Some(1000)));
        assert!(!watch(Some(949), Some(1000)));
        assert!(!watch(Some(194999), Some(200000)));
        assert!(watch(Some(u32::MAX), Some(u32::MAX)));
    }
}
