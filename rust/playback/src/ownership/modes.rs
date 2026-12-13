//! Ordering and navigation only. Targets never dispatch playback commands.
use super::{Block, Controller, Entry, Watch};
use std::hash::{BuildHasher, RandomState};

#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Repeat {
    Off,
    One,
    All,
}

fn move_entry(order: &mut Vec<Entry>, id: u64, index: usize) {
    let from = order
        .iter()
        .position(|e| e.entry_id == id)
        .expect("validated queue membership");
    let entry = order.remove(from);
    order.insert(index.min(order.len()), entry);
}

/// Fisher-Yates for playback ordering only. This is not a cryptographic RNG.
pub(crate) fn shuffle_tail<T>(tail: &mut [T]) {
    let rng = RandomState::new();
    for i in (1..tail.len()).rev() {
        let j = (u128::from(rng.hash_one(i)) * (i + 1) as u128) >> 64;
        tail.swap(i, j as usize);
    }
}

impl Controller {
    pub fn entries(&self) -> &[Entry] {
        &self.entries
    }
    pub fn repeat(&self) -> Repeat {
        self.repeat
    }
    pub fn shuffled(&self) -> bool {
        self.original.is_some()
    }

    fn current_index(&self) -> Option<usize> {
        let current = self.current?;
        self.entries.iter().position(|e| *e == current)
    }

    /// A retained entry stays owned only while it remains unambiguous.
    /// Any edit makes an in-flight result stale, even if its target survived.
    fn edited(&mut self) {
        if self.pending.is_some()
            || self
                .current
                .is_some_and(|e| !self.entries.contains(&e) || self.ambiguous(e))
        {
            self.revoke();
        } else {
            self.revision += 1;
            self.watch = Watch::default();
            self.update_watch();
        }
    }

    pub fn set_repeat(&mut self, mode: Repeat) {
        if self.repeat != mode {
            self.repeat = mode;
            self.edited()
        }
    }

    pub fn set_shuffle(&mut self, enabled: bool) {
        if enabled == self.shuffled() {
            return;
        }
        if enabled {
            self.original = Some(self.entries.clone());
            let first = self.current_index().map_or(0, |i| i + 1);
            shuffle_tail(&mut self.entries[first..]);
        } else if let Some(original) = self.original.take() {
            self.entries = original;
        }
        self.edited()
    }

    pub fn insert(&mut self, entry: Entry, index: usize) -> Result<(), Block> {
        if self.entries.iter().any(|e| e.entry_id == entry.entry_id) {
            return Err(Block::DuplicateEntry);
        }
        self.entries.insert(index.min(self.entries.len()), entry);
        if let Some(original) = &mut self.original {
            original.push(entry)
        }
        self.edited();
        Ok(())
    }
    pub fn remove(&mut self, id: u64) -> Result<(), Block> {
        let index = self
            .entries
            .iter()
            .position(|e| e.entry_id == id)
            .ok_or(Block::UnknownEntry)?;
        self.entries.remove(index);
        if let Some(original) = &mut self.original {
            original.retain(|e| e.entry_id != id)
        }
        self.edited();
        Ok(())
    }
    pub fn reorder(&mut self, id: u64, index: usize) -> Result<(), Block> {
        if !self.entries.iter().any(|e| e.entry_id == id) {
            return Err(Block::UnknownEntry);
        }
        move_entry(&mut self.entries, id, index);
        if let Some(original) = &mut self.original {
            move_entry(original, id, index)
        }
        self.edited();
        Ok(())
    }
    pub fn clear_upcoming(&mut self) {
        self.entries
            .truncate(self.current_index().map_or(0, |i| i + 1));
        if self.shuffled() {
            self.original = Some(self.entries.clone())
        }
        self.edited()
    }

    /// User navigation ignores repeat-one. These are previews, not authority.
    pub fn next_target(&self) -> Option<Entry> {
        if self.pending.is_some() || self.stopped {
            return None;
        }
        let i = self.current_index().map_or(0, |i| i + 1);
        self.entries
            .get(i)
            .or_else(|| {
                if self.repeat == Repeat::All {
                    self.entries.first()
                } else {
                    None
                }
            })
            .copied()
    }
    pub fn previous_target(&self) -> Option<Entry> {
        if self.pending.is_some() || self.stopped {
            return None;
        }
        self.current_index()
            .and_then(|i| i.checked_sub(1))
            .and_then(|i| self.entries.get(i))
            .or_else(|| {
                if self.repeat == Repeat::All {
                    self.entries.last()
                } else {
                    None
                }
            })
            .copied()
    }
    /// Expected native successor. Repeat-one cannot authorize a change
    /// of identity, even if the incoming ID matches the same song.
    pub fn automatic_target(&self) -> Option<Entry> {
        let current = self.current?;
        if self.repeat == Repeat::One {
            return Some(current);
        }
        self.next_target()
    }
}
