use serde_json::json;
use sr11_decoder::Frame;
use sr11_playback::{Change, Error, Observer, Playback};

fn frame(command: &[u8; 4], payload: &str) -> Frame {
    Frame {
        command: *command,
        payload: payload.as_bytes().to_vec(),
    }
}
fn active() -> Observer {
    let mut o = Observer::default();
    o.begin(1).unwrap();
    o.observe(
        1,
        &frame(
            b"a202",
            r#"{"state":0,"song":{"id":3,"pos_id":4,"title":"A"}}"#,
        ),
    )
    .unwrap();
    o.observe(1, &frame(b"a103", "000003e8")).unwrap();
    o
}

#[test]
fn partial_status_and_pause_retain_progress() {
    let mut o = active();
    let mut copy = o.snapshot().unwrap();
    copy["status"]["song"]["id"] = json!(99);
    let change = o
        .observe(
            1,
            &frame(b"A202", r#"{"state":1,"song":"{\"title\":\"音楽\"}"}"#),
        )
        .unwrap();
    assert_eq!(
        change,
        Change::Status {
            song_changed: false
        }
    );
    assert_eq!(
        o.snapshot().unwrap(),
        json!({"status":{"song":{"id":3,"pos_id":4,"title":"音楽"},"state":1},
        "progress_ms":1000,"revision":3,"playback":"paused"})
    );
}

#[test]
fn either_identity_change_resets_metadata() {
    for song in [json!({"id":7}), json!({"pos_id":5,"id":3})] {
        let mut o = active();
        let patch = json!({"song":song});
        assert_eq!(
            o.observe(1, &frame(b"a202", &patch.to_string())),
            Ok(Change::Status { song_changed: true })
        );
        let s = o.snapshot().unwrap();
        assert_eq!(s["status"]["song"], song);
        assert!(s["progress_ms"].is_null());
        assert_eq!(o.playback(), Playback::Playing);
    }
}

#[test]
fn invalid_messages_are_atomic() {
    let mut o = active();
    let before = o.snapshot();
    for data in [
        "[]",
        "null",
        "{",
        r#"{"state":1,"song":"[]"}"#,
        r#"{"song":null}"#,
        r#"{"song":"{"}"#,
    ] {
        assert!(o.observe(1, &frame(b"a202", data)).is_err());
        assert_eq!(o.snapshot(), before);
    }
    for data in ["", "+0000001", "zzzzzzzz", "000000001", "0000001"] {
        assert_eq!(
            o.observe(1, &frame(b"a103", data)),
            Err(Error::InvalidProgress)
        );
        assert_eq!(o.snapshot(), before);
    }
}

#[test]
fn stale_and_disconnected_events_cannot_repopulate_state() {
    let mut o = active();
    let stale = frame(b"a103", "00000001");
    o.disconnect(1).unwrap();
    assert_eq!(o.observe(1, &stale), Err(Error::StaleGeneration));
    assert!(o.snapshot().is_none());
    assert_eq!(o.begin(1), Err(Error::StaleGeneration));
    o.begin(2).unwrap();
    let fresh = o.snapshot();
    assert_eq!(fresh.as_ref().unwrap()["revision"], 0);
    assert_eq!(o.disconnect(1), Err(Error::StaleGeneration));
    assert_eq!(o.observe(1, &stale), Err(Error::StaleGeneration));
    assert_eq!(o.observe(3, &stale), Err(Error::StaleGeneration));
    assert_eq!(o.snapshot(), fresh);
}

#[test]
fn no_guesses_for_unknown_states() {
    let mut o = active();
    for state in [json!(2), json!(false), json!("0"), json!(null)] {
        o.observe(1, &frame(b"a202", &json!({"state":state}).to_string()))
            .unwrap();
        assert_eq!(o.playback(), Playback::Unknown);
    }
}

#[test]
fn seek_and_repeated_samples_advance_revision() {
    let mut o = active();
    for ms in [u32::MAX, 0, 0, 1] {
        assert_eq!(
            o.observe(1, &frame(b"A103", &format!("{ms:08X}"))),
            Ok(Change::Progress(ms))
        );
    }
    let before = o.snapshot();
    assert_eq!(before.as_ref().unwrap()["revision"], 6);
    for f in [
        frame(b"a202", "{}"),
        frame(b"a202", ""),
        frame(b"0599", "0000"),
    ] {
        assert_eq!(o.observe(1, &f), Ok(Change::Ignored));
    }
    assert_eq!(o.snapshot(), before);
}
