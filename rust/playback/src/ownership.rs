//! Passive ownership model for simulated selections. No playback writes.
mod advancement;
mod modes;
mod store;
use crate::{Change, Observer};
pub use advancement::End;
use advancement::Watch;
pub(crate) use modes::shuffle_tail;
pub use modes::Repeat;
use sr11_connection::{Error, Owner, Policy, Reason, Supervisor};
use std::time::Instant;
use std::{sync::Arc, time::Duration};

#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entry {
    pub entry_id: u64,
    pub track_id: u64,
    /// Verified device context position, never inferred from queue order.
    pub position: Option<u64>,
}

#[derive(Clone, Debug)]
pub struct Ticket {
    identity: Arc<()>,
    generation: u64,
    revision: u64,
    entry: Entry,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    Confirmed,
    Rejected,
    Uncertain,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Block {
    Offline,
    Stale,
    Pending,
    UnknownEntry,
    MissingEvidence,
    UnreadEvents,
    DuplicateEntry,
    AmbiguousEntry,
}

struct Pending {
    ticket: Ticket,
    observed: bool,
    uncertain: bool,
}

/// Single writer. The network lease and queue ownership are separate.
/// The application supplies simulated outcomes explicitly, never inferred
/// from a progress sample, silence or a track match alone.
pub struct Controller {
    supervisor: Supervisor,
    owner: Owner,
    observer: Observer,
    generation: Option<u64>,
    revision: u64,
    entries: Vec<Entry>,
    original: Option<Vec<Entry>>,
    repeat: Repeat,
    current: Option<Entry>,
    pending: Option<Pending>,
    stopped: bool,
    watch: Watch,
    progress_seen: bool,
    clock: Box<dyn Fn() -> Instant + Send + Sync>,
}

impl Controller {
    pub fn new(port: u16, policy: Policy) -> Result<Self, Error> {
        Self::with_clock(port, policy, Instant::now)
    }
    /// Monotonic clock injection for deterministic simulated playback.
    pub fn with_clock(
        port: u16,
        policy: Policy,
        clock: impl Fn() -> Instant + Send + Sync + 'static,
    ) -> Result<Self, Error> {
        let supervisor = Supervisor::new(port, policy)?;
        let owner = supervisor.claim()?;
        Ok(Self {
            supervisor,
            owner,
            observer: Observer::default(),
            generation: None,
            revision: 0,
            entries: Vec::new(),
            original: None,
            repeat: Repeat::Off,
            current: None,
            pending: None,
            stopped: false,
            watch: Watch::default(),
            progress_seen: false,
            clock: Box::new(clock),
        })
    }
    pub fn connect(&mut self) -> Result<u64, Error> {
        if self.stopped {
            return Err(Error::Closed(Reason::Cancelled));
        }
        if let Some(g) = self.generation {
            return Ok(g);
        }
        let state = self.supervisor.connect(Some(&self.owner))?;
        if !state.current(state.generation) {
            return Err(Error::Busy);
        }
        self.observer
            .begin(state.generation)
            .map_err(|_| Error::Busy)?;
        self.generation = Some(state.generation);
        Ok(state.generation)
    }
    pub fn observer(&self) -> &Observer {
        &self.observer
    }
    pub fn revision(&self) -> u64 {
        self.revision
    }
    pub fn current(&self) -> Option<Entry> {
        self.current
    }
    pub fn uncertain(&self) -> bool {
        self.pending.as_ref().is_some_and(|p| p.uncertain)
    }

    /// Replacing the list also resets the shuffle baseline and disarms playback.
    /// A superseded request must still be accounted for before another starts.
    pub fn replace(&mut self, entries: Vec<Entry>) -> Result<(), Block> {
        let mut ids = std::collections::HashSet::new();
        if entries.iter().any(|e| !ids.insert(e.entry_id)) {
            return Err(Block::DuplicateEntry);
        }
        self.revoke();
        self.original = None;
        self.entries = entries;
        Ok(())
    }
    pub fn revoke(&mut self) {
        self.revision += 1;
        self.current = None;
        self.watch = Watch::default();
        if let Some(p) = &mut self.pending {
            p.uncertain = true
        }
    }
    fn require_quiet(&mut self, generation: u64) -> Result<(), Block> {
        match self.supervisor.quiet(&self.owner, generation) {
            Ok(true) => Ok(()),
            Ok(false) => Err(Block::UnreadEvents),
            Err(e) => {
                let reason = if let Error::Closed(reason) = e {
                    reason
                } else {
                    Reason::TransportError
                };
                let _ = self.disconnect(reason);
                Err(Block::Offline)
            }
        }
    }
    fn ambiguous(&self, entry: Entry) -> bool {
        self.entries.iter().any(|other| {
            other.entry_id != entry.entry_id
                && other.track_id == entry.track_id
                && (entry.position.is_none()
                    || other.position.is_none()
                    || other.position == entry.position)
        })
    }
    pub fn begin_selection(
        &mut self,
        entry_id: u64,
        expected_revision: u64,
    ) -> Result<Ticket, Block> {
        let generation = self.generation.ok_or(Block::Offline)?;
        if self.revision != expected_revision {
            return Err(Block::Stale);
        }
        if self.pending.is_some() {
            return Err(Block::Pending);
        }
        let entry = *self
            .entries
            .iter()
            .find(|e| e.entry_id == entry_id)
            .ok_or(Block::UnknownEntry)?;
        if self.ambiguous(entry) {
            return Err(Block::AmbiguousEntry);
        }
        self.require_quiet(generation)?;
        self.revoke();
        self.progress_seen = false;
        if let Some(state) = self.observer.active.as_mut() {
            state.track_state = None;
        }
        let ticket = Ticket {
            identity: Arc::new(()),
            generation,
            revision: self.revision,
            entry,
        };
        self.pending = Some(Pending {
            ticket: ticket.clone(),
            observed: false,
            uncertain: false,
        });
        Ok(ticket)
    }
    /// Confirmations must have both a matching request and a subsequent
    /// device ID observation. Superseded results can only clear a block.
    pub fn outcome(&mut self, ticket: &Ticket, result: Outcome) -> Result<(), Block> {
        let pending = self.pending.as_mut().ok_or(Block::Stale)?;
        if !Arc::ptr_eq(&pending.ticket.identity, &ticket.identity) {
            return Err(Block::Stale);
        }
        if result == Outcome::Uncertain {
            pending.uncertain = true;
            return Ok(());
        }
        let stale = self.generation != Some(ticket.generation) || self.revision != ticket.revision;
        if !stale && result == Outcome::Confirmed && !pending.observed {
            pending.uncertain = true;
            return Err(Block::MissingEvidence);
        }
        if !stale && result == Outcome::Confirmed {
            self.require_quiet(ticket.generation)?;
        }
        self.pending = None;
        if stale {
            return Err(Block::Stale);
        }
        self.revision += 1;
        if result == Outcome::Confirmed {
            self.current = Some(ticket.entry);
            self.update_watch();
        }
        Ok(())
    }
    pub fn disconnect(&mut self, reason: Reason) -> Result<(), Error> {
        if let Some(generation) = self.generation.take() {
            self.revoke();
            self.observer
                .disconnect(generation)
                .map_err(|_| Error::Busy)?;
            self.supervisor.release(Some(&self.owner), reason, None)?;
        }
        Ok(())
    }
    pub fn shutdown(&mut self) -> Result<(), Error> {
        self.stopped = true;
        self.disconnect(Reason::ClientRequest)
    }
    /// Poll one passive event. The supervisor enforces a 250 ms maximum.
    pub fn poll(&mut self, timeout: Duration) -> Result<Option<Change>, Error> {
        let generation = self.generation.ok_or(Error::Busy)?;
        let frame = match self.supervisor.receive(&self.owner, generation, timeout) {
            Ok(Some(f)) => f,
            Ok(None) => {
                self.check_end()?;
                return Ok(None);
            }
            Err(Error::Closed(reason)) => {
                self.disconnect(reason)?;
                return Err(Error::Closed(reason));
            }
            Err(e) => return Err(e),
        };
        let event = match self.observer.observe(generation, &frame) {
            Ok(event) => event,
            Err(_) => {
                self.disconnect(Reason::ProtocolError)?;
                return Err(Error::Closed(Reason::ProtocolError));
            }
        };
        if let Change::Status { song_changed } = event {
            let state = self.observer.active.as_ref().expect("active generation");
            let track = state
                .status
                .get("song")
                .and_then(|s| s.get("id"))
                .and_then(|id| id.as_u64());
            if let Some(p) = &mut self.pending {
                if p.ticket.revision == self.revision {
                    if p.observed && song_changed {
                        self.revoke();
                    } else if track == Some(p.ticket.entry.track_id)
                        && state.explicit_track
                        && (p.ticket.entry.position.is_none()
                            || p.ticket.entry.position == state.explicit_position)
                    {
                        p.observed = true;
                    } else if song_changed {
                        self.revoke();
                    }
                }
            } else if let Some(current) = self.current {
                if song_changed {
                    self.follow(
                        current,
                        track.filter(|_| state.explicit_track),
                        state.explicit_position,
                    );
                }
            }
        }
        match event {
            Change::Progress(_) => self.progress_seen = true,
            Change::Status { song_changed: true } => self.progress_seen = false,
            _ => {}
        }
        self.update_watch();
        Ok(Some(event))
    }
}
