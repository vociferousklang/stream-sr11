//! Scalar-only queue ABI. -1 denotes missing sample fields or an invalid result.
use sr11_playback::queue::{manual, transition, watch_final, Repeat, Sample, Step, Transition};

fn repeat(mode: i64) -> Option<Repeat> {
    match mode {
        0 => Some(Repeat::Off),
        1 => Some(Repeat::One),
        2 => Some(Repeat::All),
        _ => None,
    }
}

fn field(value: i64) -> Option<u32> {
    u32::try_from(value).ok()
}

#[no_mangle]
pub extern "C" fn sr11_queue_step_v1(mode: i64, forward: i64, adjacent: i64) -> i64 {
    let Some(r) = repeat(mode) else { return -1 };
    if !matches!(forward, 0 | 1) || !matches!(adjacent, 0 | 1) {
        return -1;
    }
    match manual(forward == 1, adjacent == 1, r) {
        Step::Stop => 0,
        Step::Adjacent => 1,
        Step::First => 2,
        Step::Last => 3,
    }
}

#[no_mangle]
pub extern "C" fn sr11_queue_transition_v1(
    mode: i64,
    matched: i64,
    old: i64,
    progress: i64,
    duration: i64,
    state: i64,
    position: i64,
) -> i64 {
    let Some(r) = repeat(mode) else { return -1 };
    let next = match matched {
        -1 => None,
        0 => Some(false),
        1 => Some(true),
        _ => return -1,
    };
    if !valid(&[old, progress, duration, state, position]) {
        return -1;
    }
    let previous = Sample {
        state: field(old),
        progress: field(progress),
    };
    let now = Sample {
        state: field(state),
        progress: field(position),
    };
    match transition(r, next, previous, field(duration), now) {
        Transition::Advance => 0,
        Transition::Finish => 1,
        Transition::Detach => 2,
        Transition::DetachWithHint => 3,
    }
}

fn valid(fields: &[i64]) -> bool {
    fields
        .iter()
        .all(|&v| (-1..=i64::from(u32::MAX)).contains(&v))
}

#[no_mangle]
pub extern "C" fn sr11_queue_watch_v1(state: i64, progress: i64, duration: i64) -> i64 {
    if !valid(&[state, progress, duration]) {
        return -1;
    }
    i64::from(watch_final(
        Sample {
            state: field(state),
            progress: field(progress),
        },
        field(duration),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn invalid_values_rejected() {
        assert_eq!(sr11_queue_step_v1(3, 1, 0), -1);
        assert_eq!(sr11_queue_transition_v1(1, 2, 0, 0, 0, 0, 0), -1);
        assert_eq!(sr11_queue_watch_v1(1, -2, 0), -1);
        assert_eq!(sr11_queue_watch_v1(1, 0, 1 << 32), -1);
    }
}
