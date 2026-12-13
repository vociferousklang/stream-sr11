//! Passive queue following. No observation requests a transport command.
use super::{Controller, Entry, Repeat};
use crate::State;
use sr11_connection::{Error, Reason};
use std::time::{Duration, Instant};

/// Why the last owned queue entry was released. Neither final case proves
/// that all audio played or that the SR11 stopped.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    Inferred(Entry),
    LeftFinal(Entry),
    Diverted(Entry),
}

#[derive(Default)]
pub(super) struct Watch {
    candidate: Option<(Instant, u64, u32, u64)>,
    pub(super) end: Option<End>,
}

fn evidence(state: &State) -> Option<(u64, u32, u64)> {
    let code = state.track_state?;
    if !matches!(code, 1 | 2) {
        return None;
    }
    let progress = state.progress_ms?;
    let duration = state
        .status
        .get("song")?
        .get("song_duration_time")?
        .as_u64()?;
    let tolerance = (duration / 20).clamp(1, 5000);
    if duration == 0 || u64::from(progress) > duration || duration - u64::from(progress) > tolerance
    {
        return None;
    }
    Some((duration, progress, code))
}

impl Controller {
    pub fn end(&self) -> Option<End> {
        self.watch.end
    }

    pub(super) fn follow(&mut self, current: Entry, track: Option<u64>, position: Option<u64>) {
        let next = self.automatic_target();
        if let Some(entry) = next {
            if entry != current
                && track == Some(entry.track_id)
                && (entry.position.is_none() || entry.position == position)
                && !self.ambiguous(entry)
            {
                self.current = Some(entry);
                self.revision += 1;
                self.watch = Watch::default();
                return;
            }
        }
        self.revoke();
        self.watch.end = Some(if next.is_some() || self.repeat != Repeat::Off {
            End::Diverted(current)
        } else {
            End::LeftFinal(current)
        });
    }

    /// Only fresh observations may start or reset the ten-second window.
    pub(super) fn update_watch(&mut self) {
        let Some(current) = self.current else { return };
        let sample = self.observer.active.as_ref().and_then(evidence);
        if self.repeat != Repeat::Off
            || self.entries.last() != Some(&current)
            || self.pending.is_some()
            || !self.progress_seen
        {
            self.watch.candidate = None;
            return;
        }
        match sample {
            Some((duration, progress, code)) => {
                if !matches!(self.watch.candidate,Some((_,d,p,c)) if (d,p,c)==(duration,progress,code))
                {
                    self.watch.candidate = Some(((self.clock)(), duration, progress, code));
                }
            }
            None => self.watch.candidate = None,
        }
    }

    /// Only a quiet, fully drained session may publish a timed inference.
    pub(super) fn check_end(&mut self) -> Result<(), Error> {
        let (Some(current), Some((since, ..))) = (self.current, self.watch.candidate) else {
            return Ok(());
        };
        if (self.clock)().saturating_duration_since(since) < Duration::from_secs(10) {
            return Ok(());
        }
        let generation = self.generation.ok_or(Error::Busy)?;
        match self.supervisor.quiet(&self.owner, generation) {
            Ok(false) => return Ok(()),
            Ok(true) => {}
            Err(e) => {
                let reason = if let Error::Closed(reason) = e {
                    reason
                } else {
                    Reason::TransportError
                };
                self.disconnect(reason)?;
                return Err(e);
            }
        }
        self.revoke();
        self.watch.end = Some(End::Inferred(current));
        Ok(())
    }
}
