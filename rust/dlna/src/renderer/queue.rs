//! Caller-driven playback. A queue has exclusive access to its renderer.
//! Drop performs no I/O. Call disable_preload before releasing a queue
//! to withdraw a successor already sent to the renderer.
use super::{metadata, Error, Renderer, Snapshot, Song, State, Target, SETTLE};
use serde::Serialize;
use std::time::{Duration, Instant};

const FRESH: Duration = Duration::from_secs(3);

#[derive(Debug, PartialEq, Eq, Serialize)]
pub enum Event {
    Playing,
    Paused,
    Opening,
    Advanced,
    Finished,
    Interrupted,
    Inactive,
}

// Stage 5C encodes DIDL durations as whole seconds. Some servers supply
// fractional catalogue durations, while the renderer echoes the encoded value.
fn matching_duration(reported: Option<u64>, catalogue: Option<u64>) -> Option<u64> {
    let d = reported?;
    let expected = catalogue?;
    (d > 0 && (d == expected || d == expected / 1000 * 1000)).then_some(d)
}

#[derive(Default)]
pub struct Progress {
    last: Option<(u64, Instant)>,
    moving: bool,
    duration: Option<u64>,
}
impl Progress {
    pub fn observe(&mut self, s: &Snapshot, duration: Option<u64>, now: Instant) {
        let (Some(p), Some(d)) = (s.position_ms, matching_duration(s.duration_ms, duration)) else {
            *self = Self::default();
            return;
        };
        if s.state != State::Playing || !s.owned || p > d {
            *self = Self::default();
            return;
        }
        if self.duration != Some(d) {
            *self = Self::default();
            self.duration = Some(d);
        }
        if let Some((old, then)) = self.last {
            let age = now.duration_since(then);
            if p == old && age <= FRESH {
                return; // Identical clock readings must never refresh old evidence.
            }
            self.moving = age <= FRESH && p > old && u128::from(p - old) <= age.as_millis() + 1000;
        }
        self.last = Some((p, now));
    }

    /// First-stage decisions only. The caller still verifies a new URI and
    /// movement before committing any handoff.
    pub fn can_adopt(&self, state: State, now: Instant) -> bool {
        state == State::Playing && self.duration.is_some_and(|d| self.ended(d, now))
    }

    pub fn completed(
        &self,
        state: State,
        reported: Option<u64>,
        catalogue: Option<u64>,
        now: Instant,
    ) -> bool {
        state == State::Stopped
            && matching_duration(reported, catalogue).is_some_and(|d| self.ended(d, now))
    }

    fn ended(&self, duration: u64, now: Instant) -> bool {
        self.last.is_some_and(|(p, then)| {
            let age = now.duration_since(then);
            self.moving
                && age <= FRESH
                && p <= duration
                && duration - p <= 2000
                && u128::from(duration - p) <= age.as_millis() + 1000
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum Preload {
    Disabled,
    Waiting,
    Armed,
    Refused,
    Unknown,
}

pub enum Command {
    Pause,
    Resume,
    Seek(u64),
    Stop,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Lifecycle {
    Active,
    // No more automatic writes. Only another explicit Stop or withdrawal
    // can be attempted after a failed preflight read.
    StopRequested,
    Inactive,
}

pub struct Queue<'q, 'net> {
    renderer: &'q mut Renderer<'net>,
    current: &'q Song,
    upcoming: &'q [Song],
    index: usize,
    lifecycle: Lifecycle,
    preload: Preload,
    progress: Progress,
    snapshot: Option<Snapshot>,
}

impl<'q, 'net> Queue<'q, 'net> {
    pub fn begin(renderer: &'q mut Renderer<'net>, songs: &'q [Song]) -> Result<Self, Error> {
        let first = songs.first().ok_or(Error::InvalidConfig)?;
        let (s, progress) = renderer.start_with_progress(first)?;
        Ok(Self {
            renderer,
            current: first,
            upcoming: &songs[1..],
            index: 0,
            lifecycle: Lifecycle::Active,
            preload: Preload::Disabled,
            progress,
            snapshot: Some(s),
        })
    }
    /// Opt in explicitly. Preloading starts only on a subsequent steady tick.
    pub fn begin_with_preload(
        renderer: &'q mut Renderer<'net>,
        songs: &'q [Song],
    ) -> Result<Self, Error> {
        let mut q = Self::begin(renderer, songs)?;
        q.preload = Preload::Waiting;
        Ok(q)
    }

    /// Replace only the unplayed suffix. The caller retains the songs.
    /// Commit the local edit only after any old preload has been withdrawn.
    pub fn replace_upcoming(&mut self, songs: &'q [Song]) -> Result<(), Error> {
        if self.lifecycle != Lifecycle::Active {
            return Err(Error::NotPlaying);
        }
        self.renderer.ready()?;
        for song in songs {
            Renderer::validate_song(song)?;
        }
        if self.preload == Preload::Armed {
            self.disable_preload()?;
            self.preload = Preload::Waiting;
        }
        self.upcoming = songs;
        Ok(())
    }

    pub fn remaining(&self) -> usize {
        self.upcoming.len()
    }

    pub fn preload(&self) -> Preload {
        if self.upcoming.is_empty() && self.preload == Preload::Waiting {
            Preload::Disabled
        } else {
            self.preload
        }
    }

    fn set_next(&mut self, next: Option<&Song>) -> Result<(), Error> {
        let (uri, xml) = match next {
            Some(song) => {
                Renderer::validate_song(song)?;
                (song.resource().0.as_str(), metadata(song))
            }
            None => ("", String::new()),
        };
        self.renderer.ready()?;
        match self.renderer.write(
            "SetNextAVTransportURI",
            &[("NextURI", uri), ("NextURIMetaData", &xml)],
        ) {
            Ok(()) => {
                // Only the request was acknowledged. Playback is confirmed later.
                self.renderer.uncertain = false;
                self.preload = if next.is_some() {
                    Preload::Armed
                } else {
                    Preload::Disabled
                };
                Ok(())
            }
            Err(Error::PreloadRefused) if next.is_some() => {
                self.renderer.uncertain = false;
                self.preload = Preload::Refused;
                Ok(())
            }
            Err(e) => {
                self.lifecycle = Lifecycle::Inactive;
                self.preload = Preload::Unknown;
                Err(e)
            }
        }
    }

    /// Clear a queued successor while we still own the playing stream.
    pub fn disable_preload(&mut self) -> Result<(), Error> {
        if self.preload == Preload::Unknown {
            return Err(Error::Uncertain);
        }
        if self.preload == Preload::Armed {
            if self.lifecycle == Lifecycle::Inactive {
                return Err(Error::NotPlaying);
            }
            self.progress = Progress::default();
            self.snapshot = None;
            let settled = self.renderer.owned().and_then(|s| {
                if s.state == State::Paused {
                    return Err(Error::Paused);
                }
                self.renderer.moving(false)
            });
            if let Err(err) = settled {
                if self.renderer.target.is_none() || err == Error::Cancelled {
                    self.lifecycle = Lifecycle::Inactive;
                }
                return Err(err);
            }
            self.set_next(None)?;
        }
        self.preload = Preload::Disabled;
        Ok(())
    }

    fn maybe_arm(&mut self, s: &Snapshot) -> Result<(), Error> {
        if self.preload != Preload::Waiting
            || !self.progress.moving
            || s.duration_ms
                .zip(s.position_ms)
                .is_none_or(|(d, p)| d.saturating_sub(p) <= 5000)
        {
            return Ok(());
        }
        let Some(next) = self.upcoming.first() else {
            return Ok(());
        };
        if next.resource().0 == self.current.resource().0 || next.duration_ms.is_none() {
            return Ok(());
        }
        self.set_next(Some(next))
    }

    fn adopt(&mut self, uri: String, state: State) -> Result<Event, Error> {
        self.renderer.target = None;
        let next = self
            .upcoming
            .first()
            .filter(|n| n.resource().0.as_str() == uri);
        let Some(next) = next.filter(|_| {
            self.preload == Preload::Armed && self.progress.can_adopt(state, Instant::now())
        }) else {
            return Err(Error::TakenOver);
        };
        // Ignore the stale first position. Verify clock movement on the new URI
        // without issuing SetAVTransportURI or Play.
        self.lifecycle = Lifecycle::Inactive;
        self.renderer.target = Some(Target {
            uri,
            duration: next.duration_ms,
        });
        let s = match self.renderer.confirm_motion(true) {
            Ok(pair) if matching_duration(pair.0.duration_ms, next.duration_ms).is_some() => pair,
            result => {
                self.renderer.target = None;
                return Err(result.err().unwrap_or(Error::Unconfirmed));
            }
        };
        Ok(self.advance(s))
    }

    fn advance(&mut self, (started, progress): (Snapshot, Progress)) -> Event {
        self.index += 1;
        self.current = &self.upcoming[0];
        self.upcoming = &self.upcoming[1..];
        self.progress = progress;
        self.snapshot = Some(started);
        self.lifecycle = Lifecycle::Active;
        if matches!(self.preload, Preload::Armed | Preload::Waiting) {
            self.preload = Preload::Waiting;
        }
        Event::Advanced
    }

    pub fn index(&self) -> usize {
        self.index
    }
    pub fn snapshot(&self) -> Option<&Snapshot> {
        self.snapshot.as_ref()
    }
    pub fn uncertain(&self) -> bool {
        self.renderer.uncertain()
    }

    /// Explicit input invalidates any previous end-of-track evidence.
    pub fn control(&mut self, command: Command) -> Result<Snapshot, Error> {
        if self.lifecycle == Lifecycle::Inactive
            || (self.lifecycle == Lifecycle::StopRequested && !matches!(command, Command::Stop))
        {
            return Err(Error::NotPlaying);
        }
        self.progress = Progress::default();
        self.snapshot = None;
        let result = match command {
            Command::Pause => self.renderer.pause(),
            Command::Resume => self.renderer.resume(),
            Command::Seek(ms) => self.renderer.seek(ms),
            Command::Stop => {
                // Record the user's intent before the first network operation.
                // A failed read must never leave polling free to advance.
                self.lifecycle = Lifecycle::StopRequested;
                self.disable_preload()?;
                let stopped = self.renderer.stop();
                if stopped.is_ok() {
                    self.lifecycle = Lifecycle::Inactive;
                }
                stopped
            }
        };
        match &result {
            Ok(s) => self.snapshot = Some(s.clone()),
            Err(_) if self.uncertain() || self.renderer.target.is_none() => {
                self.lifecycle = Lifecycle::Inactive
            }
            _ => {}
        }
        result
    }

    /// One poll per caller tick. A read failure permits a fresh read next tick.
    /// No failed selection is retried, even if its reply was lost.
    pub fn tick(&mut self) -> Result<Event, Error> {
        if self.lifecycle != Lifecycle::Active {
            return Ok(Event::Inactive);
        }
        self.snapshot = None;
        let result = self.poll();
        if let Err(e) = &result {
            self.progress = Progress::default();
            if matches!(e, Error::Cancelled | Error::TakenOver) || self.uncertain() {
                self.lifecycle = Lifecycle::Inactive;
            }
        }
        result
    }

    fn poll(&mut self) -> Result<Event, Error> {
        self.renderer.ready()?;
        let reading = self.renderer.read(Instant::now() + SETTLE)?;
        let s = reading.snapshot;
        if self
            .renderer
            .target
            .as_ref()
            .is_none_or(|t| t.uri != reading.uri)
        {
            return self.adopt(reading.uri, s.state);
        }
        let duration = self.current.duration_ms;
        if matches!(s.state, State::Empty | State::Stopped) {
            self.lifecycle = Lifecycle::Inactive;
            self.renderer.target = None;
            let complete =
                self.progress
                    .completed(s.state, s.duration_ms, duration, Instant::now());
            let reported = s.duration_ms;
            self.snapshot = Some(s);
            if !complete {
                return Ok(Event::Interrupted);
            }
            let Some(next) = self.upcoming.first() else {
                return Ok(Event::Finished);
            };
            // Consume the transition before any I/O. Check for another controller
            // one last time, including a replacement that is itself stopped.
            self.snapshot = None;
            let check = self.renderer.read(Instant::now() + SETTLE)?;
            if check.snapshot.state != State::Stopped
                || check.uri != reading.uri
                || check.snapshot.duration_ms != reported
            {
                return Err(Error::TakenOver);
            }
            // A slow confirmation can itself outlive the movement evidence.
            if !reported.is_some_and(|d| self.progress.ended(d, Instant::now())) {
                return Err(Error::Unconfirmed);
            }
            let started = self.renderer.select(next)?;
            return Ok(self.advance(started));
        }
        self.progress.observe(&s, duration, Instant::now());
        self.maybe_arm(&s)?;
        let event = match s.state {
            State::Playing => Event::Playing,
            State::Opening => Event::Opening,
            State::Paused => Event::Paused,
            _ => unreachable!(),
        };
        self.snapshot = Some(s);
        Ok(event)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample(p: u64) -> Snapshot {
        Snapshot {
            state: State::Playing,
            owned: true,
            position_ms: Some(p),
            duration_ms: Some(10000),
        }
    }
    #[test]
    fn duration_accepts_only_exact_or_encoded_values() {
        for d in [180000, 180500] {
            assert_eq!(matching_duration(Some(d), Some(180500)), Some(d));
        }
        for d in [0, 179999, 180001, 181000] {
            assert_eq!(matching_duration(Some(d), Some(180500)), None);
        }
    }
    #[test]
    fn stale_and_stationary_clocks_expire() {
        let t = Instant::now();
        let mut p = Progress::default();
        p.observe(&sample(8000), Some(10000), t);
        assert!(!p.ended(10000, t + FRESH));
        p.observe(&sample(9000), Some(10000), t + Duration::from_secs(1));
        assert!(p.ended(10000, t + FRESH));
        p.observe(&sample(9000), Some(10000), t + FRESH);
        assert!(!p.ended(10000, t + Duration::from_secs(5)));
    }
    #[test]
    fn jump_cannot_supply_movement() {
        let t = Instant::now();
        let mut p = Progress::default();
        p.observe(&sample(1000), Some(10000), t);
        p.observe(&sample(9000), Some(10000), t + Duration::from_secs(1));
        assert!(!p.ended(10000, t + Duration::from_secs(2)));
    }
    #[test]
    fn missing_or_changed_evidence_disarms() {
        for s in [
            Snapshot {
                owned: false,
                ..sample(9000)
            },
            Snapshot {
                state: State::Paused,
                ..sample(9000)
            },
            Snapshot {
                duration_ms: None,
                ..sample(9000)
            },
            Snapshot {
                duration_ms: Some(11000),
                ..sample(9000)
            },
            Snapshot {
                position_ms: None,
                ..sample(9000)
            },
            sample(7000),
        ] {
            let t = Instant::now();
            let mut p = Progress::default();
            p.observe(&sample(8000), Some(10000), t);
            p.observe(&sample(9000), Some(10000), t + Duration::from_secs(1));
            p.observe(&s, Some(10000), t + Duration::from_secs(2));
            assert!(!p.ended(10000, t + FRESH));
        }
    }
}
