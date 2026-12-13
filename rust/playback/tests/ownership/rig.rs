use super::*;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};
use std::time::Instant;

pub(super) const C: Entry = Entry {
    entry_id: 3,
    track_id: 9,
    position: Some(3),
};
pub(super) const D: Entry = Entry {
    entry_id: 4,
    track_id: 10,
    position: None,
};

pub(super) struct Rig {
    pub(super) c: Controller,
    pub(super) peer: TcpStream,
    pub(super) millis: Arc<AtomicU64>,
}
impl Rig {
    pub(super) fn new(entries: Vec<Entry>) -> Self {
        let l = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let millis = Arc::new(AtomicU64::new(0));
        let ticks = millis.clone();
        let origin = Instant::now();
        let mut c = Controller::with_clock(
            l.local_addr().unwrap().port(),
            Policy {
                attempts: 1,
                timeout: T,
                ..Policy::default()
            },
            move || origin + Duration::from_millis(ticks.load(Ordering::Relaxed)),
        )
        .unwrap();
        c.replace(entries).unwrap();
        let mut peer = connect(&l, &mut c, ID.to_vec());
        let ticket = c.begin_selection(A.entry_id, c.revision()).unwrap();
        observe(&mut c, &mut peer, &track(8, 1));
        c.outcome(&ticket, Outcome::Confirmed).unwrap();
        Self { c, peer, millis }
    }
    pub(super) fn send(&mut self, wire: Vec<u8>) {
        observe(&mut self.c, &mut self.peer, &wire)
    }
    pub(super) fn progress(&mut self, p: u32) {
        self.send(format!("a1030010{p:08x}").into_bytes())
    }
    pub(super) fn state(&mut self, s: u8) {
        self.send(status(&format!(r#"{{"state":{s}}}"#)))
    }
    pub(super) fn duration(&mut self, d: u64) {
        self.send(status(&format!(
            r#"{{"song":{{"song_duration_time":{d}}}}}"#
        )))
    }
    pub(super) fn near_end(&mut self) {
        self.duration(6000);
        self.progress(5700);
        self.state(1)
    }
    pub(super) fn wait(&mut self, ms: u64) {
        self.millis.fetch_add(ms, Ordering::Relaxed);
        assert_eq!(self.c.poll(Duration::from_millis(3)).unwrap(), None);
    }
    pub(super) fn done(mut self) {
        finish(self.peer, &mut self.c)
    }
}
