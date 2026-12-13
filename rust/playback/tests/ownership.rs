//! A local peer sends synthetic observations. Any playback write fails the test.
use sr11_connection::{Error, Policy, Reason};
use sr11_playback::{
    ownership::{Block, Controller, Entry, Outcome},
    Change,
};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::thread;
use std::time::Duration;

const T: Duration = Duration::from_secs(2);
const WAIT: Duration = Duration::from_millis(200);
const ID: &[u8] = b"a599000c0301";
const A: Entry = Entry {
    entry_id: 1,
    position: Some(1),
    track_id: 8,
};
const B: Entry = Entry {
    entry_id: 2,
    position: Some(2),
    track_id: 8,
};

fn status(body: &str) -> Vec<u8> {
    format!("a202{:04x}{}", body.len() + 8, body).into_bytes()
}
fn track(id: u64, pos: u64) -> Vec<u8> {
    status(&format!(r#"{{"song":{{"id":{id},"pos_id":{pos}}}}}"#))
}
fn setup() -> (TcpListener, Controller) {
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let mut c = Controller::new(
        listener.local_addr().unwrap().port(),
        Policy {
            attempts: 1,
            timeout: T,
            ..Policy::default()
        },
    )
    .unwrap();
    c.replace(vec![A, B]).unwrap();
    (listener, c)
}
fn connect(listener: &TcpListener, c: &mut Controller, wire: Vec<u8>) -> TcpStream {
    let mut peer = thread::scope(|scope| {
        let handle = scope.spawn(|| c.connect());
        listener.set_nonblocking(true).unwrap();
        let deadline = std::time::Instant::now() + T;
        let mut stream = loop {
            match listener.accept() {
                Ok((stream, _)) => break stream,
                Err(e)
                    if e.kind() == std::io::ErrorKind::WouldBlock
                        && std::time::Instant::now() < deadline =>
                {
                    thread::yield_now()
                }
                Err(e) => panic!("{e}"),
            }
        };
        stream.set_nonblocking(false).unwrap();
        stream.set_read_timeout(Some(T)).unwrap();
        let mut request = [0; 12];
        stream.read_exact(&mut request).unwrap();
        assert_eq!(&request, b"0599000c0000");
        stream.write_all(&wire).unwrap();
        handle.join().unwrap().unwrap();
        stream
    });
    peer.set_nodelay(true).unwrap();
    peer.flush().unwrap();
    peer
}
fn finish(mut peer: TcpStream, c: &mut Controller) {
    c.shutdown().unwrap();
    assert_eq!(peer.read(&mut [0]).unwrap(), 0);
}
fn observe(c: &mut Controller, peer: &mut TcpStream, wire: &[u8]) {
    peer.write_all(wire).unwrap();
    assert!(c.poll(WAIT).unwrap().is_some());
}

#[test]
fn preserves_notifications_across_identification_and_read_boundaries() {
    let (l, mut c) = setup();
    let mut peer = connect(
        &l,
        &mut c,
        [track(8, 1), ID.to_vec(), b"a10300100000".to_vec()].concat(),
    );
    assert_eq!(
        c.begin_selection(1, c.revision()).unwrap_err(),
        Block::UnreadEvents
    );
    assert!(matches!(
        c.poll(WAIT),
        Ok(Some(Change::Status { song_changed: true }))
    ));
    assert_eq!(c.poll(Duration::from_millis(15)).unwrap(), None);
    assert_eq!(
        c.begin_selection(1, c.revision()).unwrap_err(),
        Block::UnreadEvents
    );
    peer.write_all(b"00ff").unwrap();
    assert_eq!(c.poll(WAIT).unwrap(), Some(Change::Progress(255)));
    assert_eq!(c.observer().snapshot().unwrap()["revision"], 2);
    assert_eq!(c.current(), None);
    finish(peer, &mut c);
}

#[test]
fn external_handover_and_return_never_rearm() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let request = c.begin_selection(2, c.revision()).unwrap();
    observe(&mut c, &mut peer, &track(8, 2));
    assert_eq!(c.current(), None);
    c.outcome(&request, Outcome::Confirmed).unwrap();
    assert_eq!(c.current(), Some(B));
    observe(&mut c, &mut peer, &status(r#"{"state":1}"#));
    assert_eq!(c.current(), Some(B));
    observe(&mut c, &mut peer, &track(42, 1));
    assert_eq!(c.current(), None);
    observe(&mut c, &mut peer, &track(8, 2));
    assert_eq!(c.current(), None);
    assert_eq!(c.outcome(&request, Outcome::Confirmed), Err(Block::Stale));
    finish(peer, &mut c);
}

#[test]
fn matching_progress_or_cached_track_cannot_confirm() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    observe(&mut c, &mut peer, &track(8, 1));
    let ticket = c.begin_selection(1, c.revision()).unwrap();
    observe(&mut c, &mut peer, b"a10300100000000a");
    observe(&mut c, &mut peer, &status(r#"{"state":0}"#));
    assert_eq!(
        c.outcome(&ticket, Outcome::Confirmed),
        Err(Block::MissingEvidence)
    );
    assert!(c.uncertain());
    assert_eq!(
        c.begin_selection(1, c.revision()).unwrap_err(),
        Block::Pending
    );
    c.outcome(&ticket, Outcome::Rejected).unwrap();
    assert_eq!(c.current(), None);
    finish(peer, &mut c);
}

#[test]
fn superseded_outcomes_never_restore_ownership() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let r = c.revision();
    let ticket = c.begin_selection(1, r).unwrap();
    observe(&mut c, &mut peer, &track(8, 1));
    c.outcome(&ticket, Outcome::Uncertain).unwrap();
    c.replace(vec![B]).unwrap();
    assert_eq!(c.outcome(&ticket, Outcome::Confirmed), Err(Block::Stale));
    assert!(!c.uncertain());
    assert_eq!(c.current(), None);
    assert_eq!(c.begin_selection(2, r).unwrap_err(), Block::Stale);
    assert_eq!(
        c.begin_selection(1, c.revision()).unwrap_err(),
        Block::UnknownEntry
    );
    assert_eq!(c.replace(vec![B, B]), Err(Block::DuplicateEntry));
    let next = c.begin_selection(2, c.revision()).unwrap();
    assert_eq!(c.outcome(&ticket, Outcome::Rejected), Err(Block::Stale));
    c.outcome(&next, Outcome::Rejected).unwrap();
    finish(peer, &mut c);
}

#[test]
fn loss_reconnect_and_shutdown_invalidate_confirmations() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let first = c.begin_selection(1, c.revision()).unwrap();
    observe(&mut c, &mut peer, &track(8, 1));
    drop(peer);
    assert_eq!(c.poll(WAIT), Err(Error::Closed(Reason::PeerFin)));
    assert!(c.observer().snapshot().is_none());
    let peer = connect(&l, &mut c, ID.to_vec());
    assert_eq!(c.connect().unwrap(), 2);
    assert!(c.uncertain());
    assert_eq!(c.outcome(&first, Outcome::Confirmed), Err(Block::Stale));
    let second = c.begin_selection(2, c.revision()).unwrap();
    finish(peer, &mut c);
    assert_eq!(c.outcome(&second, Outcome::Confirmed), Err(Block::Stale));
    assert_eq!(c.connect(), Err(Error::Closed(Reason::Cancelled)));
    assert_eq!(c.current(), None);
}

#[test]
fn conflicting_position_before_confirmation_revokes() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let t = c.begin_selection(1, c.revision()).unwrap();
    observe(&mut c, &mut peer, &track(8, 1));
    observe(&mut c, &mut peer, &track(8, 2));
    assert_eq!(c.outcome(&t, Outcome::Confirmed), Err(Block::Stale));
    assert_eq!(c.current(), None);
    finish(peer, &mut c);
}

#[test]
fn malformed_notification_invalidates_active_session() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let t = c.begin_selection(1, c.revision()).unwrap();
    observe(&mut c, &mut peer, &track(8, 1));
    c.outcome(&t, Outcome::Confirmed).unwrap();
    peer.write_all(&status("[]")).unwrap();
    assert_eq!(c.poll(WAIT), Err(Error::Closed(Reason::ProtocolError)));
    assert_eq!(c.current(), None);
    assert!(c.observer().snapshot().is_none());
    finish(peer, &mut c);
}

#[test]
fn duplicate_track_needs_a_distinct_verified_position() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    c.replace(vec![
        A,
        Entry {
            position: None,
            ..B
        },
    ])
    .unwrap();
    assert_eq!(
        c.begin_selection(1, c.revision()).unwrap_err(),
        Block::AmbiguousEntry
    );
    c.replace(vec![A, B]).unwrap();
    let t = c.begin_selection(2, c.revision()).unwrap();
    observe(&mut c, &mut peer, &track(8, 1));
    assert_eq!(c.outcome(&t, Outcome::Confirmed), Err(Block::Stale));
    assert_eq!(c.current(), None);
    finish(peer, &mut c);
}

#[test]
fn complete_events_on_both_sides_of_identity_preserve_order() {
    let (l, mut c) = setup();
    let peer = connect(
        &l,
        &mut c,
        [
            track(8, 1),
            ID.to_vec(),
            b"a1030010000000ff".to_vec(),
            track(8, 2),
        ]
        .concat(),
    );
    assert!(matches!(
        c.poll(WAIT),
        Ok(Some(Change::Status { song_changed: true }))
    ));
    assert_eq!(c.poll(WAIT).unwrap(), Some(Change::Progress(255)));
    assert!(matches!(
        c.poll(WAIT),
        Ok(Some(Change::Status { song_changed: true }))
    ));
    let s = c.observer().snapshot().unwrap();
    assert_eq!(s["revision"], 3);
    assert!(s["progress_ms"].is_null());
    assert_eq!(s["status"]["song"]["pos_id"], 2);
    finish(peer, &mut c);
}

#[test]
fn uncertain_result_needs_matching_ticket_and_evidence() {
    let (l, mut c) = setup();
    let mut peer = connect(&l, &mut c, ID.to_vec());
    let t = c.begin_selection(1, c.revision()).unwrap();
    c.outcome(&t, Outcome::Uncertain).unwrap();
    assert!(c.uncertain());
    observe(&mut c, &mut peer, &track(8, 1));
    assert_eq!(c.current(), None);
    assert_eq!(
        c.begin_selection(2, c.revision()).unwrap_err(),
        Block::Pending
    );
    c.outcome(&t, Outcome::Confirmed).unwrap();
    assert_eq!(c.current(), Some(A));
    c.revoke();
    assert_eq!(c.outcome(&t, Outcome::Confirmed), Err(Block::Stale));
    assert_eq!(c.current(), None);
    finish(peer, &mut c);
}
#[path = "ownership/advancement.rs"]
mod advancement;
#[path = "ownership/modes.rs"]
mod modes;
#[path = "ownership/rig.rs"]
mod rig;
