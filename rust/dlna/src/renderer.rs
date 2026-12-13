//! Single-writer control of a simulated SR11. All connections stay on loopback.
//! A successful SOAP response alone never confirms playback.
pub mod queue;
use super::{
    browse::{clock_ms, document, Song},
    http_url, matches_urn, Device, Discovery, Error,
};
use serde::Serialize;
use std::{
    collections::HashMap,
    net::Ipv4Addr,
    thread,
    time::{Duration, Instant},
};

const POLL: Duration = Duration::from_millis(100);
const SETTLE: Duration = Duration::from_secs(6);
/// Only an unconfirmed start with the requested URI may wait through STOPPED.
pub fn settling_start(state: State, elapsed: Duration) -> bool {
    state == State::Stopped && elapsed < Duration::from_secs(3)
}

const SOAP: &str = "http://schemas.xmlsoap.org/soap/envelope/";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum State {
    Empty,
    Stopped,
    Opening,
    Playing,
    Paused,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Snapshot {
    pub state: State,
    pub position_ms: Option<u64>,
    pub duration_ms: Option<u64>,
    pub owned: bool,
}
struct Reading {
    snapshot: Snapshot,
    uri: String,
}
struct Target {
    uri: String,
    duration: Option<u64>,
}

fn escape(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}
fn clock(ms: u64) -> String {
    let s = ms / 1000;
    format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
}
fn metadata(song: &Song) -> String {
    let (url, protocol) = song.resource();
    let mut xml = format!(
        r#"<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"><item id="1" parentID="0" restricted="1"><dc:title>{}</dc:title><upnp:class>object.item.audioItem.musicTrack</upnp:class>"#,
        escape(&song.title)
    );
    if let Some(name) = &song.artist {
        let name = escape(name);
        xml.push_str(&format!(
            "<dc:creator>{name}</dc:creator><upnp:artist>{name}</upnp:artist>"
        ));
    }
    if let Some(album) = &song.album {
        xml.push_str(&format!("<upnp:album>{}</upnp:album>", escape(album)));
    }
    let duration = song
        .duration_ms
        .map(|n| format!(" duration=\"{}\"", clock(n)))
        .unwrap_or_default();
    xml.push_str(&format!(
        "<res protocolInfo=\"{}\"{duration}>{}</res></item></DIDL-Lite>",
        escape(protocol),
        escape(url.as_str())
    ));
    xml
}

type Fields = HashMap<String, String>;
fn response(data: &[u8], service: &str, action: &str) -> Result<Fields, Error> {
    let doc = document(std::str::from_utf8(data).map_err(|_| Error::InvalidXml)?)?;
    let root = doc.root_element();
    if !root.has_tag_name((SOAP, "Envelope")) {
        return Err(Error::InvalidXml);
    }
    let body = root
        .children()
        .find(|n| n.has_tag_name((SOAP, "Body")))
        .ok_or(Error::InvalidXml)?;
    let mut answers = body.children().filter(|n| n.is_element());
    let reply = answers.next().ok_or(Error::InvalidXml)?;
    if answers.next().is_some()
        || !reply.has_tag_name((service, format!("{action}Response").as_str()))
    {
        return Err(Error::InvalidXml);
    }
    let mut fields = Fields::new();
    for n in reply.children().filter(|n| n.is_element()) {
        if fields
            .insert(
                n.tag_name().name().into(),
                n.text().unwrap_or("").trim().into(),
            )
            .is_some()
        {
            return Err(Error::InvalidXml);
        }
    }
    Ok(fields)
}

fn position(s: &str) -> Option<u64> {
    let mut parts = s.split(':');
    parts.next()?;
    let m = parts.next()?.parse::<u64>().ok()?;
    let sec = parts.next()?.split('.').next()?.parse::<u64>().ok()?;
    if m >= 60 || sec >= 60 {
        return None;
    }
    clock_ms(s)
}

impl State {
    pub fn parse(value: &str) -> Result<Self, Error> {
        match value {
            "NO_MEDIA_PRESENT" => Ok(Self::Empty),
            "STOPPED" => Ok(Self::Stopped),
            "PLAYING" => Ok(Self::Playing),
            "PAUSED_PLAYBACK" => Ok(Self::Paused),
            "TRANSITIONING" => Ok(Self::Opening),
            _ => Err(Error::UnknownState),
        }
    }
}

/// Pure clock interpretation shared by live reads and offline comparisons.
pub struct Timing {
    pub position_ms: Option<u64>,
    pub duration_ms: Option<u64>,
}
impl Timing {
    pub fn parse(relative: Option<&str>, duration: Option<&str>) -> Self {
        Self {
            position_ms: relative.and_then(position),
            duration_ms: duration.and_then(position).filter(|v| *v > 0),
        }
    }

    pub fn advances(previous: u64, current: u64) -> bool {
        current > previous && current - previous <= 3000
    }
}

/// Holds no playback queue. A caller serializes commands through &mut self.
/// Only tracks explicitly started through this handle can be controlled.
pub struct Renderer<'a> {
    net: &'a Discovery,
    device: Device,
    target: Option<Target>,
    uncertain: bool,
}

impl<'a> Renderer<'a> {
    pub fn new(net: &'a Discovery, device: Device) -> Result<Self, Error> {
        if !device.sr11_candidate()
            || !matches_urn(&device.service_type, "service", "AVTransport")
            || device.address != Ipv4Addr::LOCALHOST
            || device.control_url.host_str() != Some("127.0.0.1")
        {
            return Err(Error::InvalidConfig);
        }
        http_url(device.control_url.clone())?;
        Ok(Self {
            net,
            device,
            target: None,
            uncertain: false,
        })
    }
    pub fn uncertain(&self) -> bool {
        self.uncertain
    }

    fn ask(
        &self,
        action: &'static str,
        args: &[(&str, &str)],
        deadline: Instant,
    ) -> Result<Fields, Error> {
        let kind = &self.device.service_type;
        let mut body = format!(
            r#"<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{SOAP}" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action} xmlns:u="{kind}"><InstanceID>0</InstanceID>"#
        );
        for (key, value) in args {
            body.push_str(&format!("<{key}>{}</{key}>", escape(value)))
        }
        body.push_str(&format!("</u:{action}></s:Body></s:Envelope>"));
        if body.len() > 1024 * 1024 {
            return Err(Error::TooLarge);
        }
        let data = self.net.fetch(
            &self.device.control_url,
            deadline,
            Some((kind, action, &body)),
        )?;
        response(&data, kind, action)
    }
    fn read(&self, deadline: Instant) -> Result<Reading, Error> {
        let t = self.ask("GetTransportInfo", &[], deadline)?;
        let state = State::parse(
            t.get("CurrentTransportState")
                .map(String::as_str)
                .unwrap_or(""),
        )?;
        let p = self.ask("GetPositionInfo", &[], deadline)?;
        let uri = p.get("TrackURI").cloned().unwrap_or_default();
        let timing = Timing::parse(
            p.get("RelTime").map(String::as_str),
            p.get("TrackDuration").map(String::as_str),
        );
        let owned = self.target.as_ref().is_some_and(|t| t.uri == uri)
            && !matches!(state, State::Stopped | State::Empty);
        Ok(Reading {
            snapshot: Snapshot {
                state,
                position_ms: timing.position_ms,
                duration_ms: timing.duration_ms,
                owned,
            },
            uri,
        })
    }

    /// Read-only synchronization. An external selection revokes the target.
    pub fn sync(&mut self) -> Result<Snapshot, Error> {
        let mut state = self.checked_read(Instant::now() + SETTLE)?;
        if self.uncertain {
            state.owned = false;
        }
        Ok(state)
    }
    fn checked_read(&mut self, deadline: Instant) -> Result<Snapshot, Error> {
        let r = self.read(deadline)?;
        self.check_target(r)
    }

    fn check_target(&mut self, r: Reading) -> Result<Snapshot, Error> {
        if matches!(r.snapshot.state, State::Empty | State::Stopped) {
            self.target = None
        } else if self.target.as_ref().is_some_and(|t| t.uri != r.uri) {
            self.target = None;
            return Err(Error::TakenOver);
        }
        Ok(r.snapshot)
    }
    fn ready(&self) -> Result<(), Error> {
        self.net.check()?;
        if self.uncertain {
            return Err(Error::Uncertain);
        }
        Ok(())
    }
    fn owned(&mut self) -> Result<Snapshot, Error> {
        self.ready()?;
        let now = self.sync()?;
        if !now.owned {
            return Err(Error::NotPlaying);
        }
        Ok(now)
    }
    fn wait(&self, deadline: Instant) -> Result<(), Error> {
        self.net.check()?;
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(Error::Unconfirmed);
        }
        if left <= POLL {
            return Err(Error::Unconfirmed);
        }
        thread::sleep(POLL);
        self.net.check()?;
        if Instant::now() >= deadline {
            return Err(Error::Unconfirmed);
        }
        Ok(())
    }
    /// Require two plausible samples for the same URI. The simulator can
    /// report PLAYING and stale elapsed time while it opens the next song.
    fn moving(&mut self, starting: bool) -> Result<Snapshot, Error> {
        self.confirm_motion(starting).map(|(snapshot, _)| snapshot)
    }

    // The queue needs both verified readings when a short track finishes
    // before its first regular poll. Never infer movement from a single time.
    fn confirm_motion(&mut self, starting: bool) -> Result<(Snapshot, queue::Progress), Error> {
        let mut progress = queue::Progress::default();
        let start = Instant::now();
        let deadline = start + SETTLE;
        let mut previous = None;
        loop {
            let reading = self.read(deadline)?;
            if starting
                && settling_start(reading.snapshot.state, start.elapsed())
                && self
                    .target
                    .as_ref()
                    .is_some_and(|target| target.uri == reading.uri)
            {
                previous = None;
                progress = queue::Progress::default();
                self.wait(deadline)?;
                continue;
            }
            let s = self.check_target(reading)?;
            if !s.owned {
                return Err(Error::Unconfirmed);
            }
            let duration_ok = match (self.target.as_ref().and_then(|t| t.duration), s.duration_ms) {
                (Some(a), Some(b)) => a.abs_diff(b) <= 1500,
                _ => true,
            };
            let sample = s.position_ms.filter(|p| {
                s.state == State::Playing
                    && duration_ok
                    && (!starting || u128::from(*p) <= start.elapsed().as_millis() + 2000)
            });
            if sample.is_some() {
                progress.observe(
                    &s,
                    self.target.as_ref().and_then(|t| t.duration),
                    Instant::now(),
                );
            } else {
                progress = queue::Progress::default();
            }
            if let (Some(a), Some(b)) = (previous, sample) {
                if Timing::advances(a, b) {
                    return Ok((s, progress));
                }
            }
            previous = sample;
            self.wait(deadline)?;
        }
    }

    // A failed or ambiguous write is never replayed. Observations remain
    // available. The caller must explicitly abandon the handle to start over.
    fn write(&mut self, action: &'static str, args: &[(&str, &str)]) -> Result<(), Error> {
        self.uncertain = true;
        self.ask(action, args, Instant::now() + SETTLE)?;
        Ok(())
    }
    fn confirmed(&mut self, s: Snapshot) -> Result<Snapshot, Error> {
        self.uncertain = false;
        Ok(s)
    }
    fn validate_song(song: &Song) -> Result<(), Error> {
        let uri = song.resource().0;
        if uri.host_str() != Some("127.0.0.1") || uri.scheme() != "http" {
            return Err(Error::InvalidUrl);
        }
        Ok(())
    }
    pub fn start(&mut self, song: &Song) -> Result<Snapshot, Error> {
        self.start_with_progress(song).map(|(snapshot, _)| snapshot)
    }

    fn start_with_progress(&mut self, song: &Song) -> Result<(Snapshot, queue::Progress), Error> {
        self.ready()?;
        Self::validate_song(song)?;
        let current = self.sync()?;
        match current.state {
            State::Empty | State::Stopped => {}
            _ if !current.owned => return Err(Error::TakenOver),
            State::Paused => {
                self.resume()?;
            }
            State::Playing | State::Opening => {
                self.moving(false)?;
            }
        }
        self.select(song)
    }

    // Both explicit and queued starts check their own preconditions before selection.
    fn select(&mut self, song: &Song) -> Result<(Snapshot, queue::Progress), Error> {
        self.ready()?;
        Self::validate_song(song)?;
        let uri = song.resource().0;
        self.write(
            "SetAVTransportURI",
            &[
                ("CurrentURI", uri.as_str()),
                ("CurrentURIMetaData", &metadata(song)),
            ],
        )?;
        // A different controller may have supplied another URI between
        // SetAVTransportURI and Play. Never start a known mismatch.
        let selected = self.ask("GetPositionInfo", &[], Instant::now() + SETTLE)?;
        if selected.get("TrackURI").map(String::as_str) != Some(uri.as_str()) {
            self.target = None;
            return Err(Error::Unconfirmed);
        }
        self.target = Some(Target {
            uri: uri.to_string(),
            duration: song.duration_ms,
        });
        self.write("Play", &[("Speed", "1")])?;
        let (s, progress) = self.confirm_motion(true)?;
        Ok((self.confirmed(s)?, progress))
    }
    pub fn pause(&mut self) -> Result<Snapshot, Error> {
        let s = self.owned()?;
        if s.state == State::Paused {
            return Ok(s);
        }
        if s.state != State::Playing {
            return Err(Error::NotPlaying);
        }
        self.write("Pause", &[])?;
        self.await_state(State::Paused, None)
    }
    pub fn resume(&mut self) -> Result<Snapshot, Error> {
        let s = self.owned()?;
        if s.state == State::Playing {
            return self.moving(false);
        }
        if s.state != State::Paused {
            return Err(Error::NotPlaying);
        }
        self.write("Play", &[("Speed", "1")])?;
        let s = self.moving(false)?;
        self.confirmed(s)
    }
    pub fn seek(&mut self, ms: u64) -> Result<Snapshot, Error> {
        let s = self.owned()?;
        if !matches!(s.state, State::Paused | State::Playing) {
            return Err(Error::NotPlaying);
        }
        let duration = s
            .duration_ms
            .or_else(|| self.target.as_ref().and_then(|t| t.duration))
            .ok_or(Error::InvalidConfig)?;
        let target = ms.min(duration.saturating_sub(1000)) / 1000 * 1000;
        self.write("Seek", &[("Unit", "REL_TIME"), ("Target", &clock(target))])?;
        self.await_state(s.state, Some(target))
    }
    pub fn stop(&mut self) -> Result<Snapshot, Error> {
        let s = self.owned()?;
        if s.state == State::Paused {
            return Err(Error::Paused);
        }
        self.moving(false)?;
        self.write("Stop", &[])?;
        self.await_state(State::Stopped, None)
    }
    fn await_state(&mut self, state: State, target: Option<u64>) -> Result<Snapshot, Error> {
        let deadline = Instant::now() + SETTLE;
        loop {
            let s = self.checked_read(deadline)?;
            if state == State::Stopped && matches!(s.state, State::Empty | State::Stopped) {
                return self.confirmed(s);
            }
            if !s.owned {
                return Err(Error::Unconfirmed);
            }
            if s.state == state
                && target.is_none_or(|t| {
                    s.position_ms
                        .is_some_and(|p| p == t || (state == State::Playing && p == t + 1000))
                })
            {
                return self.confirmed(s);
            }
            self.wait(deadline)?;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const SERVICE: &str = "urn:schemas-upnp-org:service:AVTransport:1";

    fn device() -> Device {
        Device {
            id: "fixture".into(),
            name: "FiiO SR11".into(),
            model: None,
            address: Ipv4Addr::LOCALHOST,
            service_type: SERVICE.into(),
            control_url: "http://127.0.0.1:8000/control".parse().unwrap(),
        }
    }

    #[test]
    fn validates_transport_and_loopback_before_use() {
        let net = Discovery::default();
        assert!(Renderer::new(&net, device()).is_ok());
        for invalid in [
            Device {
                name: "TV".into(),
                ..device()
            },
            Device {
                service_type: "urn:schemas-upnp-org:service:ContentDirectory:1".into(),
                ..device()
            },
            Device {
                address: Ipv4Addr::UNSPECIFIED,
                ..device()
            },
            Device {
                control_url: "http://other.invalid/control".parse().unwrap(),
                ..device()
            },
            Device {
                control_url: "https://127.0.0.1/control".parse().unwrap(),
                ..device()
            },
        ] {
            assert!(Renderer::new(&net, invalid).is_err())
        }
    }

    #[test]
    fn position_zero_is_distinct_from_missing_time() {
        assert_eq!(position("0:00:00"), Some(0));
        assert_eq!(position("1:02:03.4567"), Some(3723456));
        assert_eq!(clock(3723456), "1:02:03");
        for bad in [
            "",
            "NOT_IMPLEMENTED",
            "1:60:00",
            "0:00:60",
            "0:1",
            "0:00:-1",
        ] {
            assert!(position(bad).is_none());
        }
    }

    fn envelope(body: &str) -> String {
        format!(r#"<s:Envelope xmlns:s="{SOAP}"><s:Body>{body}</s:Body></s:Envelope>"#)
    }
    #[test]
    fn requires_exact_soap_reply() {
        let valid = format!(r#"<u:PlayResponse xmlns:u="{SERVICE}"/>"#);
        assert!(response(envelope(&valid).as_bytes(), SERVICE, "Play")
            .unwrap()
            .is_empty());
        for bad in [
            valid.replace("Play", "Stop"),
            valid.replace("AVTransport", "ContentDirectory"),
            format!("{valid}{valid}"),
            "<s:Fault/>".into(),
            String::new(),
        ] {
            assert_eq!(
                response(envelope(&bad).as_bytes(), SERVICE, "Play"),
                Err(Error::InvalidXml)
            );
        }
    }
    #[test]
    fn duplicate_state_fields_are_rejected() {
        let xml = envelope(&format!(
            r#"<u:GetTransportInfoResponse xmlns:u="{SERVICE}"><CurrentTransportState>PLAYING</CurrentTransportState><CurrentTransportState>STOPPED</CurrentTransportState></u:GetTransportInfoResponse>"#
        ));
        assert_eq!(
            response(xml.as_bytes(), SERVICE, "GetTransportInfo"),
            Err(Error::InvalidXml)
        );
    }
    #[test]
    fn close_blocks_control_without_dialling() {
        let net = Discovery::default();
        let mut r = Renderer::new(&net, device()).unwrap();
        net.close();
        assert_eq!(r.sync(), Err(Error::Cancelled));
        assert_eq!(r.pause(), Err(Error::Cancelled));
        assert_eq!(r.resume(), Err(Error::Cancelled));
        assert_eq!(r.seek(0), Err(Error::Cancelled));
        assert_eq!(r.stop(), Err(Error::Cancelled));
        assert!(!r.uncertain());
    }
}
