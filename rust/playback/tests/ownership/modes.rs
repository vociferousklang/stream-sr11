use super::{rig::*, *};
use sr11_playback::ownership::{End, Repeat};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
};

const KEY: &str = "fictional-profile-generation-1";
struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::temp_dir().join(format!(
            "sr11-queue-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
    fn path(&self) -> PathBuf {
        self.0.join("queue.json")
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn shuffle_preserves_played_prefix_and_restores() {
    let mut r = Rig::new(vec![A, B, C, D]);
    r.send(track(8, 2));
    for _ in 0..32 {
        r.c.set_shuffle(true);
        let rev = r.c.revision();
        r.c.set_shuffle(true);
        assert_eq!(rev, r.c.revision());
        assert_eq!(r.c.current(), Some(B));
        assert_eq!(&r.c.entries()[..2], &[A, B]);
        let mut suffix = r.c.entries()[2..].to_vec();
        suffix.sort_by_key(|e| e.entry_id);
        assert_eq!(suffix, [C, D]);
        r.c.set_shuffle(false);
        assert_eq!(r.c.entries(), [A, B, C, D]);
    }
    r.done();
}

#[test]
fn shuffled_order_drives_observed_advancement() {
    let mut r = Rig::new(vec![A, B, C, D]);
    r.c.set_shuffle(true);
    let order = r.c.entries().to_vec();
    for expected in &order[1..] {
        assert_eq!(r.c.automatic_target(), Some(*expected));
        r.send(track(expected.track_id, expected.position.unwrap_or(4)));
        assert_eq!(r.c.current(), Some(*expected));
    }
    r.done();
}

#[test]
fn repeat_one_distinguishes_manual_skip_from_native_change() {
    let mut r = Rig::new(vec![A, B]);
    r.c.set_repeat(Repeat::One);
    assert_eq!(r.c.next_target(), Some(B));
    assert_eq!(r.c.automatic_target(), Some(A));
    r.progress(0);
    r.send(track(8, 1));
    assert_eq!(r.c.current(), Some(A));
    r.send(track(8, 2));
    assert_eq!(r.c.end(), Some(End::Diverted(A)));
    assert_eq!(r.c.automatic_target(), None);
    r.done();
}

#[test]
fn repeat_all_wraps_only_on_matching_event() {
    let mut r = Rig::new(vec![A, C]);
    r.c.set_repeat(Repeat::All);
    assert_eq!(r.c.previous_target(), Some(C));
    r.send(track(9, 3));
    assert_eq!(r.c.next_target(), Some(A));
    r.near_end();
    r.wait(30000);
    assert_eq!(r.c.current(), Some(C));
    r.send(track(8, 1));
    r.send(track(8, 1));
    assert_eq!(r.c.current(), Some(A));
    r.send(track(9, 3));
    r.send(track(42, 4));
    assert_eq!(r.c.end(), Some(End::Diverted(C)));
    r.done();
}

#[test]
fn repeat_suppresses_completion_and_off_starts_new_window() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    r.wait(9000);
    for mode in [Repeat::One, Repeat::All] {
        r.c.set_repeat(mode);
        r.wait(30000);
        assert_eq!(r.c.automatic_target(), Some(A));
        assert_eq!(r.c.end(), None);
    }
    r.c.set_repeat(Repeat::Off);
    assert_eq!(r.c.next_target(), None);
    r.wait(9999);
    assert_eq!(r.c.current(), Some(A));
    r.wait(1);
    assert_eq!(r.c.end(), Some(End::Inferred(A)));
    r.done();
}

#[test]
fn edits_update_both_orders_and_disarm_removed_current() {
    let mut r = Rig::new(vec![A, B, C]);
    r.c.set_shuffle(true);
    r.c.insert(D, 1).unwrap();
    assert_eq!(r.c.next_target(), Some(D));
    r.c.remove(B.entry_id).unwrap();
    r.c.reorder(C.entry_id, 1).unwrap();
    assert_eq!(r.c.next_target(), Some(C));
    r.c.set_shuffle(false);
    assert_eq!(r.c.entries(), [A, C, D]);
    r.c.remove(A.entry_id).unwrap();
    assert_eq!(r.c.current(), None);
    r.send(track(9, 3));
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn clear_upcoming_never_resurrects_removed_tracks() {
    let mut r = Rig::new(vec![A, B, C, D]);
    r.send(track(8, 2));
    r.c.set_shuffle(true);
    r.c.clear_upcoming();
    r.c.set_shuffle(false);
    assert_eq!(r.c.entries(), [A, B]);
    assert_eq!(r.c.current(), Some(B));
    assert_eq!(r.c.next_target(), None);
    r.c.revoke();
    r.c.clear_upcoming();
    r.c.set_repeat(Repeat::All);
    assert_eq!(r.c.next_target(), None);
    assert_eq!(r.c.previous_target(), None);
    r.done();
}

#[test]
fn failed_edits_are_atomic_and_ambiguous_insert_disarms() {
    let mut r = Rig::new(vec![A, C]);
    let rev = r.c.revision();
    assert_eq!(r.c.insert(A, 0), Err(Block::DuplicateEntry));
    assert_eq!(r.c.remove(77), Err(Block::UnknownEntry));
    assert_eq!(r.c.reorder(77, 0), Err(Block::UnknownEntry));
    assert_eq!(r.c.revision(), rev);
    assert_eq!(r.c.entries(), [A, C]);
    r.c.insert(Entry { entry_id: 7, ..A }, usize::MAX).unwrap();
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn stale_confirmation_after_mode_edit_never_grants_ownership() {
    let mut r = Rig::new(vec![A, C]);
    let t = r.c.begin_selection(3, r.c.revision()).unwrap();
    r.send(track(9, 3));
    r.c.set_shuffle(true);
    assert!(r.c.uncertain());
    assert_eq!(r.c.next_target(), None);
    assert_eq!(r.c.outcome(&t, Outcome::Confirmed), Err(Block::Stale));
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn saved_shuffle_and_repeat_restore_disarmed() {
    let tmp = Temp::new();
    let path = tmp.path();
    let mut r = Rig::new(vec![A, B, C, D]);
    r.c.save_queue(&path, KEY).unwrap();
    r.c.set_shuffle(true);
    r.c.set_repeat(Repeat::All);
    r.c.save_queue(&path, KEY).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o077, 0);
    }
    let (_, mut fresh) = setup();
    fresh.restore_queue(&path, KEY).unwrap();
    assert!(fresh.shuffled());
    assert_eq!(fresh.entries(), r.c.entries());
    assert_eq!(fresh.repeat(), Repeat::All);
    assert_eq!(fresh.current(), None);
    assert_eq!(fresh.automatic_target(), None);
    fresh.set_shuffle(false);
    assert_eq!(fresh.entries(), [A, B, C, D]);
    r.c.restore_queue(&path, KEY).unwrap();
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn bad_snapshots_cannot_replace_active_queue() {
    let tmp = Temp::new();
    let path = tmp.path();
    let mut r = Rig::new(vec![A, C]);
    let rev = r.c.revision();
    r.c.save_queue(&path, KEY).unwrap();
    assert!(r.c.restore_queue(&path, "another-device").is_err());
    let good: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for (field, value) in [
        ("version", serde_json::json!(2)),
        ("original", serde_json::json!([1, 1])),
        ("original", serde_json::json!([1, 90])),
        ("original", serde_json::json!([1])),
        ("repeat", serde_json::json!("forever")),
        ("entries", serde_json::json!([A, A])),
        ("active", serde_json::json!(true)),
    ] {
        let mut bad = good.clone();
        bad[field] = value;
        fs::write(&path, bad.to_string()).unwrap();
        assert!(r.c.restore_queue(&path, KEY).is_err());
    }
    fs::write(&path, "{").unwrap();
    assert!(r.c.restore_queue(&path, KEY).is_err());
    assert_eq!(r.c.revision(), rev);
    assert_eq!(r.c.current(), Some(A));
    assert_eq!(r.c.entries(), [A, C]);
    r.done();
}

#[test]
fn pending_selection_blocks_snapshot_changes() {
    let tmp = Temp::new();
    let path = tmp.path();
    let mut r = Rig::new(vec![A, C]);
    r.c.save_queue(&path, KEY).unwrap();
    let previous = fs::read(&path).unwrap();
    let t = r.c.begin_selection(3, r.c.revision()).unwrap();
    r.c.outcome(&t, Outcome::Uncertain).unwrap();
    assert!(r.c.save_queue(&path, KEY).is_err());
    assert!(r.c.restore_queue(&path, KEY).is_err());
    assert_eq!(fs::read(&path).unwrap(), previous);
    assert!(r.c.uncertain());
    r.done();
}
