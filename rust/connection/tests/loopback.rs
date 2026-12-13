use sr11_connection::{Drain, Error, Phase, Policy, Reason, Supervisor};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

const OK: &[u8] = b"a599000c0301";
const SECOND: Duration = Duration::from_secs(1);

fn setup(policy: Policy) -> (TcpListener, Arc<Supervisor>) {
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let sup = Supervisor::new(listener.local_addr().unwrap().port(), policy).unwrap();
    (listener, Arc::new(sup))
}

fn accept(listener: &TcpListener) -> TcpStream {
    listener.set_nonblocking(true).unwrap();
    let deadline = Instant::now() + SECOND * 3;
    loop {
        match listener.accept() {
            Ok((mut socket, _)) => {
                socket.set_nonblocking(false).unwrap();
                socket.set_read_timeout(Some(SECOND)).unwrap();
                let mut buf = [0; 12];
                socket.read_exact(&mut buf).unwrap();
                assert_eq!(&buf, b"0599000c0000");
                return socket;
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock && Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(1))
            }
            Err(e) => panic!("accept: {e}"),
        }
    }
}

fn start(s: &Arc<Supervisor>) -> thread::JoinHandle<Result<sr11_connection::State, Error>> {
    let s = s.clone();
    thread::spawn(move || s.connect(None))
}

#[test]
fn concurrent_callers_share_one_socket() {
    let (l, s) = setup(Policy::default());
    let gate = Arc::new(Barrier::new(8));
    let callers: Vec<_> = (0..8)
        .map(|_| {
            let gate = gate.clone();
            let s = s.clone();
            thread::spawn(move || {
                gate.wait();
                s.connect(None).unwrap().generation
            })
        })
        .collect();
    let mut peer = accept(&l);
    peer.write_all(OK).unwrap();
    for caller in callers {
        assert_eq!(caller.join().unwrap(), 1)
    }
    assert_eq!(
        l.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
    assert!(matches!(s.claim(), Err(Error::Busy)));
    s.release(None, Reason::ClientRequest, None).unwrap();
    assert_eq!(peer.read(&mut [0]).unwrap(), 0);
}

#[test]
fn owner_loss_release_and_stale_events() {
    let (l, s) = setup(Policy::default());
    let owner = s.claim().unwrap();
    let foreign = Supervisor::new(1, Policy::default())
        .unwrap()
        .claim()
        .unwrap();
    assert!(matches!(s.claim(), Err(Error::Busy)));
    assert!(matches!(s.connect(None), Err(Error::Busy)));
    assert!(matches!(s.connect(Some(&foreign)), Err(Error::Busy)));
    let server = thread::spawn(move || {
        for _ in 0..2 {
            let mut peer = accept(&l);
            peer.write_all(OK).unwrap();
            assert_eq!(peer.read(&mut [0]).unwrap(), 0);
        }
    });
    let token = Some(&owner);
    assert!(s.connect(token).unwrap().current(1));
    assert!(s.attached_state(&owner).unwrap().current(1));
    assert_eq!(s.detach(&owner), Err(Error::Busy));
    assert_eq!(
        s.release(None, Reason::ClientRequest, None),
        Err(Error::Busy)
    );
    assert_eq!(
        s.release(token, Reason::ClientRequest, Some(Duration::ZERO)),
        Err(Error::InvalidConfig)
    );
    s.mark_lost(token, 1, Reason::PeerFin).unwrap();
    assert!(matches!(s.attached_state(&owner), Err(Error::Busy)));
    assert_eq!(s.connect(token).unwrap().phase, Phase::Disconnected);
    s.release(token, Reason::PeerFin, None).unwrap();
    let state = s.connect(token).unwrap();
    assert!(state.current(2));
    assert_eq!(s.note_activity(token, 1).unwrap().activity, state.activity);
    assert!(s.note_activity(token, 2).unwrap().activity >= state.activity);
    assert!(s.mark_lost(token, 1, Reason::PeerRst).unwrap().current(2));
    assert_eq!(
        s.release(token, Reason::ClientRequest, Some(SECOND))
            .unwrap(),
        Some(Drain::RemoteEof)
    );
    s.detach(&owner).unwrap();
    assert!(matches!(s.connect(token), Err(Error::Busy)));
    server.join().unwrap();
}

#[test]
fn cancellation_during_identification_is_sticky() {
    let (l, s) = setup(Policy::default());
    let task = start(&s);
    let mut peer = accept(&l);
    s.cancel();
    assert_eq!(
        task.join().unwrap().unwrap_err(),
        Error::Closed(Reason::Cancelled)
    );
    assert_eq!(peer.read(&mut [0]).unwrap(), 0);
    assert_eq!(s.snapshot().unwrap().generation, 0);
    assert_eq!(
        s.connect(None).unwrap_err(),
        Error::Closed(Reason::Cancelled)
    );
    s.reset_cancellation().unwrap();
    let task = start(&s);
    let mut peer = accept(&l);
    peer.write_all(OK).unwrap();
    assert!(task.join().unwrap().unwrap().current(1));
}

#[test]
fn backoff_interrupts_promptly() {
    let (l, s) = setup(Policy {
        initial: SECOND * 10,
        ..Policy::default()
    });
    let task = start(&s);
    drop(accept(&l));
    thread::sleep(Duration::from_millis(30));
    let now = Instant::now();
    s.cancel();
    assert_eq!(
        task.join().unwrap().unwrap_err(),
        Error::Closed(Reason::Cancelled)
    );
    assert!(now.elapsed() < SECOND);
    assert_eq!(s.snapshot().unwrap().attempt, 1);
}

#[test]
fn silence_exhausts_attempts() {
    let (l, s) = setup(Policy {
        attempts: 2,
        initial: Duration::ZERO,
        timeout: Duration::from_millis(100),
        ..Policy::default()
    });
    let task = start(&s);
    let _first = accept(&l);
    let _second = accept(&l);
    assert_eq!(
        task.join().unwrap().unwrap_err(),
        Error::Closed(Reason::ConnectTimeout)
    );
    assert_eq!(s.snapshot().unwrap().attempt, 2);
}

#[test]
fn graceful_timeout_releases_slot() {
    let (l, s) = setup(Policy::default());
    let task = start(&s);
    let mut peer = accept(&l);
    peer.write_all(OK).unwrap();
    task.join().unwrap().unwrap();
    let result = s
        .release(None, Reason::ClientRequest, Some(Duration::from_millis(40)))
        .unwrap();
    assert_eq!(result, Some(Drain::TimedOut));
    assert!(s.claim().is_ok());
}

#[test]
fn retry_waits_grow_to_cap_and_stop_on_success() {
    let (l, s) = setup(Policy {
        attempts: 4,
        initial: Duration::from_millis(20),
        cap: Duration::from_millis(30),
        ..Policy::default()
    });
    let task = start(&s);
    let mut peer = accept(&l);
    for expected in [20, 30, 30] {
        let start = Instant::now();
        drop(peer);
        peer = accept(&l);
        assert!(start.elapsed() >= Duration::from_millis(expected));
    }
    peer.write_all(OK).unwrap();
    let state = task.join().unwrap().unwrap();
    assert_eq!(state.attempt, 4);
    assert!(state.current(1));
    assert!(state.retry_at.is_none());
}

#[test]
fn cancel_before_connect_does_not_dial() {
    let (listener, s) = setup(Policy::default());
    s.cancel();
    assert_eq!(
        s.connect(None).unwrap_err(),
        Error::Closed(Reason::Cancelled)
    );
    listener.set_nonblocking(true).unwrap();
    assert_eq!(
        listener.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
    assert_eq!(s.snapshot().unwrap().attempt, 0);
}

#[test]
fn drain_reports_partial_final_frame() {
    let (l, s) = setup(Policy::default());
    let task = start(&s);
    let mut peer = accept(&l);
    peer.write_all(OK).unwrap();
    task.join().unwrap().unwrap();
    peer.write_all(b"a599000c03").unwrap();
    peer.shutdown(std::net::Shutdown::Write).unwrap();
    assert_eq!(
        s.release(None, Reason::ClientRequest, Some(SECOND))
            .unwrap(),
        Some(Drain::Failed(Reason::ProtocolError))
    );
    assert!(!s.snapshot().unwrap().current(1));
}
