//! Explicit experimental snapshots, separate from the application's SQLite files.
use super::{Controller, Entry, Repeat};
use std::{
    collections::HashMap,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::Path,
};

const LIMIT: u64 = 16 * 1024 * 1024;

#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Saved {
    version: u32,
    catalogue: String,
    entries: Vec<Entry>,
    original: Option<Vec<u64>>,
    repeat: Repeat,
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid queue or mismatched catalogue",
    )
}

impl Controller {
    fn can_store(&self, key: &str) -> io::Result<()> {
        if key.trim().is_empty() {
            return Err(invalid());
        }
        if self.pending.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "resolve the pending selection first",
            ));
        }
        Ok(())
    }
    /// Supply a dedicated private path and an opaque key for this device
    /// profile and catalogue generation. One writer per snapshot.
    pub fn save_queue(&self, path: &Path, key: &str) -> io::Result<()> {
        self.can_store(key)?;
        let data = serde_json::to_vec(&Saved {
            version: 1,
            catalogue: key.into(),
            entries: self.entries.clone(),
            original: self
                .original
                .as_ref()
                .map(|v| v.iter().map(|e| e.entry_id).collect()),
            repeat: self.repeat,
        })?;
        if data.len() as u64 > LIMIT {
            return Err(invalid());
        }
        let mut name = path.file_name().ok_or_else(invalid)?.to_owned();
        name.push(format!(".{}.tmp", std::process::id()));
        let temp = path.with_file_name(name);
        let mut options = OpenOptions::new();
        options.create_new(true).write(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut output = options.open(&temp)?;
        let result = (|| {
            output.write_all(&data)?;
            output.sync_all()?;
            drop(output);
            fs::rename(&temp, path)
        })();
        if result.is_err() {
            let _ = fs::remove_file(temp);
        }
        result
    }

    /// Fully validate before mutation. Never restore active control, a
    /// pending request, a session generation or an old queue revision.
    pub fn restore_queue(&mut self, path: &Path, key: &str) -> io::Result<()> {
        self.can_store(key)?;
        let mut bytes = Vec::new();
        File::open(path)?.take(LIMIT + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > LIMIT {
            return Err(invalid());
        }
        let saved: Saved = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        if saved.version != 1 || saved.catalogue != key {
            return Err(invalid());
        }
        let mut by_id: HashMap<_, _> = saved.entries.iter().map(|e| (e.entry_id, *e)).collect();
        if by_id.len() != saved.entries.len() {
            return Err(invalid());
        }
        let original = if let Some(ids) = saved.original {
            if ids.len() != by_id.len() {
                return Err(invalid());
            }
            Some(
                ids.into_iter()
                    .map(|id| by_id.remove(&id).ok_or_else(invalid))
                    .collect::<io::Result<Vec<_>>>()?,
            )
        } else {
            None
        };
        self.revoke();
        self.entries = saved.entries;
        self.original = original;
        self.repeat = saved.repeat;
        Ok(())
    }
}
