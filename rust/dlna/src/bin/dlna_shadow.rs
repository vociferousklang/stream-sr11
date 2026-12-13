//! Offline timing and transition comparison only. No URL, command or device input.
#![forbid(unsafe_code)]
use sr11_dlna::renderer::{queue::Progress, settling_start, Snapshot, State, Timing};
use std::io::{self, Read};
use std::time::{Duration, Instant};

fn number(n: Option<u64>) -> String {
    n.map_or_else(|| "-".to_owned(), |n| n.to_string())
}

fn flag(value: &str) -> Option<bool> {
    match value {
        "1" => Some(true),
        "0" => Some(false),
        _ => None,
    }
}

// Each line is self-contained so a lost batch cannot bridge an outage.
// History is limited to recent observations of the same playing entry.
fn decide(state: State, time: &Timing, context: &str) -> Option<&'static str> {
    let (context, startup) = match context.split_once('|') {
        Some((fields, age)) => (fields, Some(Duration::from_millis(age.parse().ok()?))),
        None => (context, None),
    };
    let mut parts = context.split(',');
    let relation = parts.next()?;
    let following = flag(parts.next()?)?;
    let recovery = flag(parts.next()?)?;
    let catalogue = match parts.next()? {
        "-" => None,
        ms => Some(ms.parse::<u64>().ok()?),
    };
    let mut progress = Progress::default();
    let now = Instant::now() + Duration::from_millis(3000);
    let mut last_age = 3000;
    for (i, sample) in parts.enumerate() {
        let mut values = sample.split('/');
        let age = values.next()?.parse::<u64>().ok()?;
        if i >= 16 || age > last_age || recovery {
            return None;
        }
        last_age = age;
        let clock = Timing::parse(Some(values.next()?), Some(values.next()?));
        if values.next().is_some() {
            return None;
        }
        progress.observe(
            &Snapshot {
                state: State::Playing,
                owned: true,
                position_ms: clock.position_ms,
                duration_ms: clock.duration_ms,
            },
            catalogue,
            now - Duration::from_millis(age),
        );
    }
    Some(match relation {
        "next" if following && progress.can_adopt(state, now) => "Adopt",
        "other" | "next" | "missing" => "Takeover",
        "same" if !recovery && startup.is_some_and(|age| settling_start(state, age)) => "Wait",
        "same" if matches!(state, State::Stopped | State::Empty) => {
            if !progress.completed(state, time.duration_ms, catalogue, now) {
                "Interrupt"
            } else if following {
                "Advance"
            } else {
                "Finish"
            }
        }
        "same" if recovery => "Recover",
        "same" => "Hold",
        _ => return None,
    })
}

fn compare(line: &str) -> Option<String> {
    let mut fields = line.split('\t');
    let state = State::parse(fields.next()?).ok()?;
    let time = Timing::parse(Some(fields.next()?), Some(fields.next()?));
    let previous = match fields.next()? {
        "-" => None,
        value => Some(value.parse::<u64>().ok()?),
    };
    let context = fields.next();
    if fields.next().is_some() {
        return None;
    }
    let moves = state == State::Playing
        && previous
            .zip(time.position_ms)
            .is_some_and(|(a, b)| Timing::advances(a, b));
    let mut output = format!(
        "{state:?}\t{}\t{}\t{}",
        number(time.position_ms),
        number(time.duration_ms),
        u8::from(moves)
    );
    if let Some(context) = context {
        output.push('\t');
        output.push_str(decide(state, &time, context)?);
    }
    Some(output)
}

fn main() -> io::Result<()> {
    let mut data = String::new();
    io::stdin().take(16385).read_to_string(&mut data)?;
    if data.len() > 16384 || data.lines().count() > 16 {
        return Err(io::ErrorKind::InvalidData.into());
    }
    for line in data.lines() {
        println!("{}", compare(line).ok_or(io::ErrorKind::InvalidData)?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn transitions_need_movement_and_ownership() {
        let t = Timing::parse(Some("0:00:00"), Some("0:03:00"));
        let samples = "1000/0:02:58/0:03:00,100/0:02:59/0:03:00";
        for (state, prefix, expected) in [
            (State::Stopped, "same,1", "Advance"),
            (State::Stopped, "same,0", "Finish"),
            (State::Playing, "next,1", "Adopt"),
            (State::Playing, "other,1", "Takeover"),
            (State::Empty, "same,1", "Interrupt"),
            (State::Paused, "next,1", "Takeover"),
        ] {
            assert_eq!(
                decide(state, &t, &format!("{prefix},0,180500,{samples}")),
                Some(expected)
            );
        }
    }
    #[test]
    fn startup_is_bounded_and_specific_to_the_selected_track() {
        let t = Timing::parse(None, Some("0:03:00"));
        for (context, result) in [
            ("same,0,0,180000|2999", "Wait"),
            ("same,0,0,180000|3000", "Interrupt"),
            ("same,0,1,180000|10", "Interrupt"),
            ("other,0,0,180000|10", "Takeover"),
            ("same,0,0,180000", "Interrupt"),
        ] {
            assert_eq!(decide(State::Stopped, &t, context), Some(result));
        }
        assert_eq!(
            decide(State::Empty, &t, "same,0,0,180000|1"),
            Some("Interrupt")
        );
    }
    #[test]
    fn outage_forbids_old_samples() {
        let t = Timing::parse(None, Some("0:03:00"));
        assert_eq!(
            decide(State::Playing, &t, "same,1,1,180000"),
            Some("Recover")
        );
        assert_eq!(
            decide(State::Stopped, &t, "same,1,1,180000"),
            Some("Interrupt")
        );
        for bad in [
            "same,1,1,180000,1/0:02:59/0:03:00",
            "same,1,0,1,3001/-/-",
            "same,1,0,1,1/-/-,2/-/-",
            "unknown,0,0,-",
        ] {
            assert_eq!(decide(State::Playing, &t, bad), None);
        }
    }
    #[test]
    fn clock_boundaries() {
        for (position, expected) in [
            ("0:00:00", "0\t-\t0"),
            ("0:00:03", "3000\t-\t1"),
            ("0:00:03.001", "3001\t-\t0"),
            ("0:60:00", "-\t-\t0"),
        ] {
            assert_eq!(
                compare(&format!("PLAYING\t{position}\t0:00:00\t0")),
                Some(format!("Playing\t{expected}"))
            );
        }
    }
    #[test]
    fn no_command_vocabulary() {
        for bad in [
            "Play\t0\t0\t0",
            "STOPPED\t0\t0\t-\textra",
            "PLAYING\t0\t0\tNaN",
        ] {
            assert!(compare(bad).is_none());
        }
        assert_eq!(
            compare("PAUSED_PLAYBACK\t0:00:02\t0:03:00\t0").unwrap(),
            "Paused\t2000\t180000\t0"
        );
    }
}
