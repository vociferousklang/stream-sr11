//! Passive playback observations, scoped to a single supervisor's generations.
//! The queue module is pure policy. The host owns transport and dispatch.
#![forbid(unsafe_code)]
pub mod queue;
use serde_json::{json, Map, Value};
use sr11_decoder::Frame;

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    StaleGeneration,
    InvalidStatus,
    InvalidSong,
    InvalidProgress,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Change {
    Ignored,
    Status { song_changed: bool },
    Progress(u32),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Playback {
    Playing,
    Paused,
    Unknown,
}

#[derive(Default)]
struct State {
    status: Map<String, Value>,
    progress_ms: Option<u32>,
    revision: u64,
    track_state: Option<u64>,
    explicit_track: bool,
    explicit_position: Option<u64>,
}

/// Call begin only after identification. Disconnect invalidates the entire
/// snapshot. A generation can never be reused on the same observer.
#[derive(Default)]
pub struct Observer {
    generation: u64,
    active: Option<State>,
}

impl Observer {
    pub fn begin(&mut self, generation: u64) -> Result<(), Error> {
        if generation <= self.generation {
            return Err(Error::StaleGeneration);
        }
        self.generation = generation;
        self.active = Some(State::default());
        Ok(())
    }
    pub fn disconnect(&mut self, generation: u64) -> Result<(), Error> {
        self.current(generation)?;
        self.active = None;
        Ok(())
    }
    fn current(&mut self, generation: u64) -> Result<&mut State, Error> {
        if generation != self.generation {
            return Err(Error::StaleGeneration);
        }
        self.active.as_mut().ok_or(Error::StaleGeneration)
    }
    /// Process complete decoded frames in wire order. Reject malformed
    /// notifications before mutating any part of the previous snapshot.
    pub fn observe(&mut self, generation: u64, frame: &Frame) -> Result<Change, Error> {
        self.observe_parts(generation, frame.command, &frame.payload)
    }

    /// Borrow a frame directly from the decoder's validated input slice.
    pub fn observe_parts(
        &mut self,
        generation: u64,
        command: [u8; 4],
        payload: &[u8],
    ) -> Result<Change, Error> {
        let state = self.current(generation)?;
        match &command.map(|b| b.to_ascii_lowercase()) {
            b"a202" => state.status_update(payload),
            b"a103" => {
                if payload.len() != 8 || !payload.iter().all(u8::is_ascii_hexdigit) {
                    return Err(Error::InvalidProgress);
                }
                let hex = std::str::from_utf8(payload).map_err(|_| Error::InvalidProgress)?;
                let ms = u32::from_str_radix(hex, 16).map_err(|_| Error::InvalidProgress)?;
                state.progress_ms = Some(ms);
                state.revision += 1;
                Ok(Change::Progress(ms))
            }
            _ => Ok(Change::Ignored),
        }
    }
    pub fn playback(&self) -> Playback {
        match self
            .active
            .as_ref()
            .and_then(|s| s.status.get("state"))
            .and_then(Value::as_f64)
        {
            Some(0.0) => Playback::Playing,
            Some(1.0) => Playback::Paused,
            _ => Playback::Unknown,
        }
    }
    /// Independent copy with the same fields as PlaybackState.snapshot().
    pub fn snapshot(&self) -> Option<Value> {
        let state = self.active.as_ref()?;
        let playback = match self.playback() {
            Playback::Playing => "playing",
            Playback::Paused => "paused",
            Playback::Unknown => "unknown",
        };
        Some(
            json!({"status":state.status,"progress_ms":state.progress_ms,
                    "revision":state.revision,"playback":playback}),
        )
    }
}

impl State {
    fn status_update(&mut self, payload: &[u8]) -> Result<Change, Error> {
        if payload.is_empty() {
            return Ok(Change::Ignored);
        }
        let mut patch: Map<String, Value> =
            serde_json::from_slice(payload).map_err(|_| Error::InvalidStatus)?;
        if patch.is_empty() {
            return Ok(Change::Ignored);
        }
        let mut song_changed = false;
        let mut explicit_track = false;
        let mut explicit_position = None;
        if let Some(raw) = patch.remove("song") {
            let song = match raw {
                Value::Object(map) => map,
                Value::String(s) => serde_json::from_str(&s).map_err(|_| Error::InvalidSong)?,
                _ => return Err(Error::InvalidSong),
            };
            explicit_track = song.contains_key("id");
            explicit_position = song.get("pos_id").and_then(Value::as_u64);
            let mut old = match self.status.remove("song") {
                Some(Value::Object(map)) => map,
                _ => Map::new(),
            };
            song_changed = ["id", "pos_id"].iter().any(|&k| {
                song.get(k)
                    .is_some_and(|v| v != old.get(k).unwrap_or(&Value::Null))
            });
            if song_changed {
                old.clear();
                self.progress_ms = None;
            }
            old.extend(song);
            self.status.insert("song".into(), Value::Object(old));
        }
        // Merged UI metadata can retain the previous song's state. For
        // completion decisions only trust state reported for this identity.
        if song_changed || patch.contains_key("state") {
            self.track_state = patch.get("state").and_then(Value::as_u64);
        }
        self.explicit_track = explicit_track;
        self.explicit_position = explicit_position;
        self.status.extend(patch);
        self.revision += 1;
        Ok(Change::Status { song_changed })
    }
}
pub mod ownership;
