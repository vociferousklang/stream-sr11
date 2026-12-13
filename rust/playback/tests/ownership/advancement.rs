use super::rig::*;
use super::*;
use sr11_playback::ownership::End;
use std::sync::atomic::Ordering;
#[test]
fn native_transition_and_duplicates_touch_revision_once() {
    let mut r = Rig::new(vec![A, C, D]);
    let revision = r.c.revision();
    r.send(track(9, 3));
    r.send(track(9, 3));
    r.progress(0);
    r.state(2);
    assert_eq!(r.c.current(), Some(C));
    assert_eq!(r.c.revision(), revision + 1);
    assert_eq!(r.c.begin_selection(4, revision).unwrap_err(), Block::Stale);
    r.send(track(10, 4));
    assert_eq!(r.c.current(), Some(D));
    assert_eq!(r.c.revision(), revision + 2);
    r.done();
}

#[test]
fn repeated_track_uses_verified_position() {
    let mut r = Rig::new(vec![A, B, C]);
    r.send(track(8, 1));
    assert_eq!(r.c.current(), Some(A));
    r.send(track(8, 2));
    assert_eq!(r.c.current(), Some(B));
    r.send(track(8, 2));
    assert_eq!(r.c.current(), Some(B));
    r.done();
}

#[test]
fn missing_wrong_or_ambiguous_identity_releases_control() {
    for wire in [
        track(9, 4),
        status(r#"{"song":{"id":9}}"#),
        status(r#"{"song":{"pos_id":3}}"#),
        track(10, 4),
    ] {
        let mut r = Rig::new(vec![A, C, D]);
        r.near_end();
        r.send(wire);
        assert_eq!(r.c.end(), Some(End::Diverted(A)));
        r.send(track(9, 3));
        assert_eq!(r.c.current(), None);
        r.done();
    }
    let mut r = Rig::new(vec![A, C, Entry { entry_id: 5, ..C }]);
    r.send(track(9, 3));
    assert_eq!(r.c.end(), Some(End::Diverted(A)));
    r.done();
}

#[test]
fn leaving_final_does_not_prove_completion() {
    let mut r = Rig::new(vec![A]);
    r.send(track(9, 3));
    assert_eq!(r.c.end(), Some(End::LeftFinal(A)));
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn final_inference_is_once_at_ten_seconds() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    let rev = r.c.revision();
    r.wait(9999);
    assert_eq!(r.c.current(), Some(A));
    r.progress(5700);
    r.wait(1);
    assert_eq!(r.c.end(), Some(End::Inferred(A)));
    assert_eq!(r.c.current(), None);
    r.wait(20000);
    assert_eq!(r.c.revision(), rev + 1);
    r.done();
}

#[test]
fn unknown_position_middle_pause_and_invalid_progress_do_not_finish() {
    let mut r = Rig::new(vec![A]);
    r.state(1);
    r.wait(30000);
    r.progress(6000);
    r.wait(30000);
    r.duration(0);
    r.wait(30000);
    r.duration(6000);
    for p in [3000, 5699, 6001] {
        r.progress(p);
        r.wait(30000);
    }
    assert_eq!(r.c.current(), Some(A));
    r.done();
}

#[test]
fn five_second_cap_and_transitional_state() {
    let mut r = Rig::new(vec![A]);
    r.duration(300000);
    r.state(2);
    r.progress(294999);
    r.wait(30000);
    assert_eq!(r.c.current(), Some(A));
    r.progress(295000);
    r.wait(10000);
    assert_eq!(r.c.end(), Some(End::Inferred(A)));
    r.done();
}

#[test]
fn resume_seek_and_new_progress_interrupt_timer() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    r.wait(9000);
    r.state(0);
    r.wait(20000);
    r.state(1);
    r.wait(9000);
    r.progress(5800);
    r.wait(9000);
    r.progress(1000);
    r.wait(30000);
    assert_eq!(r.c.current(), Some(A));
    r.done();
}

#[test]
fn nonfinal_silence_and_inherited_pause_do_not_finish() {
    let mut r = Rig::new(vec![A, C]);
    r.near_end();
    r.wait(30000);
    assert_eq!(r.c.current(), Some(A));
    r.send(track(9, 3));
    r.duration(6000);
    r.progress(6000);
    r.wait(30000);
    assert_eq!(r.c.current(), Some(C));
    r.done();
}

#[test]
fn partial_resume_blocks_completion_until_decoded() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    let resume = status(r#"{"state":0}"#);
    r.peer.write_all(&resume[..6]).unwrap();
    r.wait(11000);
    assert_eq!(r.c.current(), Some(A));
    r.send(resume[6..].to_vec());
    r.wait(30000);
    assert_eq!(r.c.current(), Some(A));
    r.done();
}

#[test]
fn edit_or_uncertainty_invalidates_watch() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    r.c.replace(vec![A, C]).unwrap();
    r.wait(30000);
    assert_eq!(r.c.end(), None);
    let t = r.c.begin_selection(1, r.c.revision()).unwrap();
    r.c.outcome(&t, Outcome::Uncertain).unwrap();
    r.send(track(9, 3));
    r.wait(30000);
    assert!(r.c.uncertain());
    assert_eq!(r.c.current(), None);
    assert_eq!(r.c.end(), None);
    r.done();
}

#[test]
fn replaying_same_entry_requires_fresh_end_evidence() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    r.wait(9000);
    let t = r.c.begin_selection(1, r.c.revision()).unwrap();
    r.send(track(8, 1));
    r.c.outcome(&t, Outcome::Confirmed).unwrap();
    r.state(1);
    r.wait(20000);
    assert_eq!(r.c.current(), Some(A));
    assert_eq!(r.c.end(), None);
    r.done();
}

#[test]
fn socket_loss_is_not_completion() {
    let mut r = Rig::new(vec![A]);
    r.near_end();
    r.millis.fetch_add(11000, Ordering::Relaxed);
    r.peer.shutdown(std::net::Shutdown::Write).unwrap();
    assert_eq!(
        r.c.poll(WAIT),
        Err(sr11_connection::Error::Closed(
            sr11_connection::Reason::PeerFin
        ))
    );
    assert_eq!(r.c.end(), None);
    assert_eq!(r.c.current(), None);
    r.done();
}

#[test]
fn state_two_and_progress_reset_never_skip_an_entry() {
    let mut r = Rig::new(vec![A, C, D]);
    r.duration(6000);
    r.progress(5999);
    r.state(2);
    r.progress(0);
    r.wait(30000);
    assert_eq!(r.c.current(), Some(A));
    r.send(track(10, 4));
    assert_eq!(r.c.end(), Some(End::Diverted(A)));
    r.done();
}

#[test]
fn local_boundary_clears_position_and_adopts_expected_successor_once() {
    // Stage 7B reduced observation, with the identities mapped to rig entries.
    let mut r = Rig::new(vec![A, C, D]);
    let revision = r.c.revision();
    r.send(status(r#"{"state":0,"song":{"id":8,"pos_id":1}}"#));
    for ms in (162_874..=202_874).step_by(1000) {
        r.progress(ms);
    }
    r.state(1);
    assert_eq!(r.c.current(), Some(A));
    assert_eq!(r.c.revision(), revision);
    assert_eq!(r.c.observer().snapshot().unwrap()["progress_ms"], 202_874);

    r.send(status(r#"{"state":null,"song":{"id":9,"pos_id":3}}"#));
    assert_eq!(r.c.current(), Some(C));
    assert_eq!(r.c.revision(), revision + 1);
    assert!(r.c.observer().snapshot().unwrap()["progress_ms"].is_null());
    r.state(0);
    assert!(r.c.observer().snapshot().unwrap()["progress_ms"].is_null());
    for ms in [0, 1000, 2000] {
        r.progress(ms);
    }
    r.send(status(r#"{"state":0,"song":{"id":9,"pos_id":3}}"#));
    assert_eq!(r.c.observer().snapshot().unwrap()["progress_ms"], 2000);
    assert_eq!(r.c.current(), Some(C));
    assert_eq!(r.c.revision(), revision + 1);
    r.done();
}
