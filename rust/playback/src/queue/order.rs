//! The current order is numbered 0..n for each edit. Saved positions refer
//! to those same entries, including distinct occurrences of a track.
use crate::ownership::shuffle_tail;

pub const LIMIT: usize = 65536;

pub enum Edit {
    Insert(usize, usize),
    Remove(usize),
    Move(usize, usize),
    Keep(usize),
    Shuffle(usize),
    Injected(usize),
    Restore,
    Replace(usize),
}

fn permutation(values: &[u32]) -> bool {
    let mut seen = vec![false; values.len()];
    for &value in values {
        let Some(slot) = seen.get_mut(value as usize) else {
            return false;
        };
        if std::mem::replace(slot, true) {
            return false;
        }
    }
    true
}

/// Only Injected uses the supplied permutation. It supports deterministic
/// host shuffle functions without re-running them on a fallback.
pub fn apply(
    saved: &[u32],
    shuffled: bool,
    edit: Edit,
    supplied: &[u32],
) -> Option<(Vec<u32>, Vec<u32>)> {
    let n = saved.len();
    if n > LIMIT || !permutation(saved) {
        return None;
    }
    let mut live: Vec<u32> = (0..n as u32).collect();
    let mut base = saved.to_vec();
    match edit {
        Edit::Insert(index, count) if index <= n && count <= LIMIT - n => {
            let added = n as u32..(n + count) as u32;
            live.splice(index..index, added.clone());
            let at = if shuffled { n } else { index };
            base.splice(at..at, added);
        }
        Edit::Remove(index) if index < n => {
            let id = live.remove(index);
            base.retain(|v| *v != id);
        }
        Edit::Move(from, to) if from < n && to < n => {
            let id = live.remove(from);
            live.insert(to, id);
            if shuffled {
                base.retain(|v| *v != id);
                base.insert(to, id);
            } else {
                base.clone_from(&live)
            }
        }
        Edit::Keep(count) if count <= n => {
            live.truncate(count);
            base.clone_from(&live);
        }
        Edit::Shuffle(start) if !shuffled && start <= n => {
            base.clone_from(&live);
            shuffle_tail(&mut live[start..]);
        }
        Edit::Injected(start) if !shuffled && start <= n => {
            if supplied.len() != n || !permutation(supplied) || supplied[..start] != live[..start] {
                return None;
            }
            base.clone_from(&live);
            live.copy_from_slice(supplied);
        }
        Edit::Restore if shuffled => live.clone_from(&base),
        Edit::Replace(count) if count <= LIMIT => {
            live = (0..count as u32).collect();
            base.clone_from(&live);
        }
        _ => return None,
    }
    Some((live, base))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn saved_edits_follow_identity() {
        let run = |edit| apply(&[2, 0, 1], true, edit, &[]).unwrap();
        assert_eq!(
            run(Edit::Insert(1, 2)),
            (vec![0, 3, 4, 1, 2], vec![2, 0, 1, 3, 4])
        );
        assert_eq!(run(Edit::Move(2, 1)), (vec![0, 2, 1], vec![0, 2, 1]));
        assert_eq!(run(Edit::Remove(0)), (vec![1, 2], vec![2, 1]));
        assert_eq!(run(Edit::Keep(2)), (vec![0, 1], vec![0, 1]));
        assert_eq!(run(Edit::Restore), (vec![2, 0, 1], vec![2, 0, 1]));
    }
    #[test]
    fn reject_bad_input() {
        assert!(apply(&[0, 0], false, Edit::Keep(1), &[]).is_none());
        assert!(apply(&[0, 1], false, Edit::Injected(1), &[1, 0]).is_none());
        assert!(apply(&[0], false, Edit::Insert(0, LIMIT), &[]).is_none());
        assert!(apply(&[], false, Edit::Remove(0), &[]).is_none());
    }
    #[test]
    fn shuffle_protects_history() {
        let ids: Vec<_> = (0..50).collect();
        for start in 0..=ids.len() {
            let (live, base) = apply(&ids, false, Edit::Shuffle(start), &[]).unwrap();
            assert_eq!(base, ids);
            assert_eq!(live[..start], ids[..start]);
            assert!(permutation(&live));
        }
    }
}
