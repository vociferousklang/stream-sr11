use super::{Drain, Reason};
use sr11_decoder::{Frame, FrameDecoder};
use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpStream};
use std::time::{Duration, Instant};

// Exact identity exchange from streamsr11/protocol.py.
const IDENTIFY: &[u8] = b"0599000c0000";
const POLL: Duration = Duration::from_millis(25);

fn classify(error: io::Error) -> Reason {
    use io::ErrorKind::*;
    match error.kind() {
        ConnectionRefused => Reason::Refused,
        WouldBlock | TimedOut => Reason::ConnectTimeout,
        ConnectionReset => Reason::PeerRst,
        UnexpectedEof => Reason::Eof,
        _ => Reason::TransportError,
    }
}

pub(super) struct Session {
    stream: TcpStream,
    decoder: FrameDecoder,
    pending: VecDeque<Frame>,
}
impl Session {
    pub(super) fn open(
        port: u16,
        timeout: Duration,
        cancelled: impl Fn() -> bool,
    ) -> Result<Self, Reason> {
        let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        let mut stream = TcpStream::connect_timeout(&address, timeout).map_err(classify)?;
        if cancelled() {
            return Err(Reason::Cancelled);
        }
        stream.set_write_timeout(Some(timeout)).map_err(classify)?;
        stream.write_all(IDENTIFY).map_err(classify)?;
        let mut session = Self {
            stream,
            decoder: FrameDecoder::default(),
            pending: VecDeque::new(),
        };
        let mut pending_bytes = 0;
        let deadline = Instant::now() + timeout;
        let mut buf = [0; 4096];
        loop {
            if cancelled() {
                return Err(Reason::Cancelled);
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(Reason::ConnectTimeout);
            }
            session
                .stream
                .set_read_timeout(Some(left.min(POLL)))
                .map_err(classify)?;
            let n = match session.stream.read(&mut buf) {
                Ok(0) => {
                    session
                        .decoder
                        .finish()
                        .map_err(|_| Reason::ProtocolError)?;
                    return Err(Reason::Eof);
                }
                Ok(n) => n,
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::WouldBlock
                            | io::ErrorKind::TimedOut
                            | io::ErrorKind::Interrupted
                    ) =>
                {
                    continue
                }
                Err(e) => return Err(classify(e)),
            };
            let mut identified = false;
            for frame in session
                .decoder
                .feed(&buf[..n])
                .map_err(|_| Reason::ProtocolError)?
            {
                if !identified && frame.command.eq_ignore_ascii_case(b"a599") {
                    if frame.command != *b"a599" || frame.payload != b"0301" {
                        return Err(Reason::ProtocolError);
                    }
                    identified = true;
                } else if frame.command.eq_ignore_ascii_case(b"a202")
                    || frame.command.eq_ignore_ascii_case(b"a103")
                {
                    // Hold unsolicited notifications until identity succeeds.
                    // Never silently drop an event on overflow.
                    pending_bytes += frame.payload.len() + 8;
                    if session.pending.len() >= 1024 || pending_bytes > 1024 * 1024 {
                        return Err(Reason::ProtocolError);
                    }
                    session.pending.push_back(frame);
                }
            }
            if identified {
                return Ok(session);
            }
        }
    }

    /// Check for buffered or immediately readable data without consuming it.
    /// A quiet sample does not establish causality for future notifications.
    pub(super) fn quiet(&self) -> Result<bool, Reason> {
        if !self.pending.is_empty() || self.decoder.buffered_bytes() != 0 {
            return Ok(false);
        }
        self.stream
            .set_read_timeout(Some(Duration::from_millis(2)))
            .map_err(classify)?;
        match self.stream.peek(&mut [0]) {
            Ok(0) => Err(Reason::PeerFin),
            Ok(_) => Ok(false),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
                ) =>
            {
                Ok(true)
            }
            Err(e) => Err(classify(e)),
        }
    }

    /// Read at most one notification. A quiet interval is not a disconnect.
    pub(super) fn receive(&mut self, timeout: Duration) -> Result<Option<Frame>, Reason> {
        let deadline = Instant::now() + timeout;
        let mut buf = [0; 4096];
        loop {
            if let Some(frame) = self.pending.pop_front() {
                return Ok(Some(frame));
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(None);
            }
            self.stream.set_read_timeout(Some(left)).map_err(classify)?;
            match self.stream.read(&mut buf) {
                Ok(0) => {
                    self.decoder.finish().map_err(|_| Reason::ProtocolError)?;
                    return Err(Reason::PeerFin);
                }
                Ok(n) => self.pending.extend(
                    self.decoder
                        .feed(&buf[..n])
                        .map_err(|_| Reason::ProtocolError)?
                        .into_iter()
                        .filter(|f| {
                            f.command.eq_ignore_ascii_case(b"a202")
                                || f.command.eq_ignore_ascii_case(b"a103")
                        }),
                ),
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
                    ) =>
                {
                    return Ok(None)
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(classify(e)),
            }
        }
    }

    pub(super) fn drain(&mut self, timeout: Duration) -> Drain {
        let deadline = Instant::now() + timeout;
        // macOS rejects SO_RCVTIMEO with EINVAL once both directions are
        // closed. Set the whole grace period before half-closing, so every
        // read stays bounded even when a later, shorter update is refused.
        if let Err(e) = self.stream.set_read_timeout(Some(timeout)) {
            return Drain::Failed(classify(e));
        }
        if let Err(e) = self.stream.shutdown(Shutdown::Write) {
            return Drain::Failed(classify(e));
        }
        let mut buf = [0; 4096];
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Drain::TimedOut;
            }
            match self.stream.set_read_timeout(Some(left)) {
                Ok(()) => {}
                // The peer has closed as well, so reads return at once and
                // the earlier bound still applies.
                Err(e) if e.kind() == io::ErrorKind::InvalidInput => {}
                Err(e) => return Drain::Failed(classify(e)),
            }
            match self.stream.read(&mut buf) {
                Ok(0) => {
                    return if self.decoder.finish().is_ok() {
                        Drain::RemoteEof
                    } else {
                        Drain::Failed(Reason::ProtocolError)
                    }
                }
                Ok(n) => {
                    if self.decoder.feed(&buf[..n]).is_err() {
                        return Drain::Failed(Reason::ProtocolError);
                    }
                }
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                    ) =>
                {
                    return Drain::TimedOut
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Drain::Failed(classify(e)),
            }
        }
    }
}
