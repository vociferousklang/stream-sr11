use super::{describe, location, Device, Error, Role, MAX_SERVERS, MAX_XML};
use socket2::SockRef;
use std::{
    collections::HashSet,
    io::{self, Read, Write},
    net::{Ipv4Addr, SocketAddr, TcpStream, UdpSocket},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};
use url::Url;

const LOCAL: Ipv4Addr = Ipv4Addr::LOCALHOST;
const POLL: Duration = Duration::from_millis(50);
const RETRY: Duration = Duration::from_secs(2);
const HEADER: usize = 16384;

#[derive(Debug, Default)]
pub struct Report {
    pub devices: Vec<Device>,
    pub unreadable: usize,
    pub unsupported: usize,
    pub requests: usize,
}

#[derive(Default)]
pub struct Discovery {
    running: Mutex<()>,
    closed: AtomicBool,
}

fn transient(e: &io::Error) -> bool {
    matches!(
        e.kind(),
        io::ErrorKind::Interrupted | io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
    )
}

impl Discovery {
    pub fn close(&self) {
        self.closed.store(true, Ordering::Release)
    }
    pub(super) fn check(&self) -> Result<(), Error> {
        if self.closed.load(Ordering::Acquire) {
            Err(Error::Cancelled)
        } else {
            Ok(())
        }
    }

    /// SSDP only on loopback, TTL zero. No LAN fallback. Each search holds
    /// the lease through the description reads. Closing is permanent.
    pub fn search(
        &self,
        role: Role,
        port: u16,
        timeout: Duration,
        grace: Duration,
    ) -> Result<Report, Error> {
        let _lease = self.running.try_lock().map_err(|_| Error::Busy)?;
        self.check()?;
        if port == 0 || timeout.is_zero() || timeout > Duration::from_secs(60) {
            return Err(Error::InvalidConfig);
        }
        let socket = UdpSocket::bind((LOCAL, 0)).map_err(|_| Error::Transport)?;
        SockRef::from(&socket)
            .set_multicast_if_v4(&LOCAL)
            .map_err(|_| Error::Transport)?;
        socket
            .set_multicast_ttl_v4(0)
            .map_err(|_| Error::Transport)?;
        socket
            .set_multicast_loop_v4(true)
            .map_err(|_| Error::Transport)?;
        let mut result = Report::default();
        let mut answers = Vec::new();
        let mut next = Instant::now();
        let mut deadline = next + timeout;
        let mut buf = [0; 8193];
        let request = role.request();
        loop {
            self.check()?;
            let now = Instant::now();
            if now >= deadline {
                break;
            }
            if now >= next {
                socket
                    .send_to(
                        request.as_bytes(),
                        (Ipv4Addr::new(239, 255, 255, 250), port),
                    )
                    .map_err(|_| Error::Transport)?;
                result.requests += 1;
                next = now + RETRY;
            }
            socket
                .set_read_timeout(Some(POLL.min(deadline - now)))
                .map_err(|_| Error::Transport)?;
            let (n, sender) = match socket.recv_from(&mut buf) {
                Ok(pair) => pair,
                Err(e) if transient(&e) => continue,
                Err(_) => return Err(Error::Transport),
            };
            if sender.ip() != LOCAL {
                continue;
            }
            if let Some(url) = location(&buf[..n], role) {
                if answers.contains(&url) {
                    continue;
                }
                if answers.is_empty() {
                    deadline = deadline.min(Instant::now() + grace.min(timeout))
                }
                answers.push(url);
                if answers.len() >= MAX_SERVERS {
                    break;
                }
            }
        }
        let mut seen = HashSet::new();
        let http_end = Instant::now() + Duration::from_secs(5);
        // Preserve SSDP arrival order for duplicate IDs even when HTTP
        // responses arrive out of order. A stalled peer cannot monopolize
        // all description reads.
        let cursor = std::sync::atomic::AtomicUsize::new(0);
        let mut results = std::thread::scope(|scope| {
            let mut workers = Vec::new();
            for _ in 0..answers.len().min(8) {
                workers.push(scope.spawn(|| {
                    let mut records = Vec::new();
                    loop {
                        let index = cursor.fetch_add(1, Ordering::Relaxed);
                        let Some(url) = answers.get(index) else { break };
                        let record = self
                            .check()
                            .and_then(|_| self.fetch(url, http_end, None))
                            .and_then(|data| describe(LOCAL, url, &data, role));
                        records.push((index, record));
                    }
                    records
                }));
            }
            let mut all = Vec::new();
            for worker in workers {
                all.extend(worker.join().map_err(|_| Error::Transport)?);
            }
            Ok::<_, Error>(all)
        })?;
        results.sort_by_key(|(index, _)| *index);
        for (_, record) in results {
            match record {
                Ok(Some(device)) if role == Role::Server || device.sr11_candidate() => {
                    if seen.insert(device.id.clone()) {
                        result.devices.push(device)
                    }
                }
                Ok(_) => result.unsupported += 1,
                Err(Error::Cancelled) => return Err(Error::Cancelled),
                Err(_) => result.unreadable += 1,
            }
        }
        self.check()?;
        result
            .devices
            .sort_by_cached_key(|d| (d.name.to_lowercase(), d.id.clone()));
        Ok(result)
    }

    pub(super) fn fetch(
        &self,
        url: &Url,
        deadline: Instant,
        soap: Option<(&str, &str, &str)>,
    ) -> Result<Vec<u8>, Error> {
        self.check()?;
        let port = url.port_or_known_default().ok_or(Error::InvalidUrl)?;
        let peer = SocketAddr::from((LOCAL, port));
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(Error::Timeout);
        }
        let mut stream = TcpStream::connect_timeout(&peer, left.min(Duration::from_millis(250)))
            .map_err(|_| Error::Transport)?;
        stream
            .set_write_timeout(Some(POLL))
            .map_err(|_| Error::Transport)?;
        let target = &url[url::Position::BeforePath..url::Position::AfterQuery];
        let request = if let Some((kind, action, body)) = soap {
            format!("POST {target} HTTP/1.0\r\nHost: {peer}\r\nConnection: close\r\nContent-Type: text/xml; charset=\"utf-8\"\r\nSOAPAction: \"{kind}#{action}\"\r\nContent-Length: {}\r\n\r\n{body}",body.len())
        } else {
            format!("GET {target} HTTP/1.0\r\nHost: {peer}\r\nConnection: close\r\n\r\n")
        };
        stream
            .write_all(request.as_bytes())
            .map_err(|_| Error::Transport)?;
        let mut bytes = Vec::new();
        let mut buf = [0; 8192];
        let mut body = None;
        loop {
            self.check()?;
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(Error::Timeout);
            }
            stream
                .set_read_timeout(Some(left.min(POLL)))
                .map_err(|_| Error::Transport)?;
            let n = match stream.read(&mut buf) {
                Ok(n) => n,
                Err(e) if transient(&e) => continue,
                Err(_) => return Err(Error::Transport),
            };
            bytes.extend_from_slice(&buf[..n]);
            if body.is_none() {
                body = parse_headers(&bytes)?
            }
            if let Some((start, length, fault)) = body {
                let size = bytes.len() - start;
                if size > MAX_XML {
                    return Err(Error::TooLarge);
                }
                if length.is_some_and(|len| size > len) {
                    return Err(Error::InvalidHttp);
                }
                if length == Some(size) || (n == 0 && length.is_none()) {
                    bytes.drain(..start);
                    if fault {
                        return Err(classify_fault(soap.map(|(_, action, _)| action), &bytes));
                    }
                    return Ok(bytes);
                }
            }
            if n == 0 {
                return Err(Error::InvalidHttp);
            }
        }
    }
}

// Only the explicit rejection used by tests/fake_dlna.py is understood.
// A generic 500 or malformed response might follow an applied command.
fn classify_fault(action: Option<&str>, body: &[u8]) -> Error {
    if action == Some("SetNextAVTransportURI") && body == b"<fault/>" {
        Error::PreloadRefused
    } else {
        Error::InvalidHttp
    }
}

type HeaderInfo = (usize, Option<usize>, bool);
// HTTP/1.0 descriptions: accept a single length or EOF. Fail closed on
// redirects, ambiguous lengths, compression and transfer coding.
fn parse_headers(data: &[u8]) -> Result<Option<HeaderInfo>, Error> {
    let mut headers = [httparse::EMPTY_HEADER; 64];
    let mut response = httparse::Response::new(&mut headers);
    let start = match response.parse(data).map_err(|_| Error::InvalidHttp)? {
        httparse::Status::Partial if data.len() < HEADER => return Ok(None),
        httparse::Status::Complete(n) if n <= HEADER => n,
        _ => return Err(Error::TooLarge),
    };
    if !matches!(response.code, Some(200 | 500)) {
        return Err(Error::InvalidHttp);
    }
    let mut length = None;
    for h in response.headers.iter() {
        if h.name.eq_ignore_ascii_case("content-length") {
            if length.is_some() || !h.value.iter().all(u8::is_ascii_digit) {
                return Err(Error::InvalidHttp);
            }
            let n = std::str::from_utf8(h.value)
                .ok()
                .and_then(|s| s.parse::<usize>().ok())
                .ok_or(Error::InvalidHttp)?;
            if n > MAX_XML {
                return Err(Error::TooLarge);
            }
            length = Some(n)
        } else if h.name.eq_ignore_ascii_case("transfer-encoding")
            || (h.name.eq_ignore_ascii_case("content-encoding")
                && !h.value.eq_ignore_ascii_case(b"identity"))
        {
            return Err(Error::InvalidHttp);
        }
    }
    Ok(Some((start, length, response.code == Some(500))))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn refusal_requires_the_fixture_fault_and_action() {
        let next = Some("SetNextAVTransportURI");
        assert_eq!(classify_fault(next, b"<fault/>"), Error::PreloadRefused);
        assert_eq!(classify_fault(next, b"<fault"), Error::InvalidHttp);
        assert_eq!(
            classify_fault(Some("Play"), b"<fault/>"),
            Error::InvalidHttp
        );
        assert_eq!(classify_fault(None, b"<fault/>"), Error::InvalidHttp);
    }
    #[test]
    fn rejects_redirects_and_ambiguous_framing() {
        for header in [
            "302 Found\r\nLocation: http://example.invalid/",
            "200 OK\r\nContent-Length: 3\r\nContent-Length: 3",
            "200 OK\r\nTransfer-Encoding: chunked",
            "200 OK\r\nContent-Length: -1",
            "200 OK\r\nContent-Encoding: gzip",
        ] {
            assert_eq!(
                parse_headers(format!("HTTP/1.1 {header}\r\n\r\n").as_bytes()),
                Err(Error::InvalidHttp)
            );
        }
    }
    #[test]
    fn accepts_partial_then_complete_headers_and_limits_lengths() {
        assert_eq!(parse_headers(b"HTTP/1.1 200 O"), Ok(None));
        let bytes = b"HTTP/1.1 200 OK\r\nContent-Length: 200\r\n\r\n";
        assert_eq!(
            parse_headers(bytes),
            Ok(Some((bytes.len(), Some(200), false)))
        );
        assert_eq!(
            parse_headers(b"HTTP/1.0 200 OK\r\nContent-Length: 8388609\r\n\r\n"),
            Err(Error::TooLarge)
        );
    }
}
