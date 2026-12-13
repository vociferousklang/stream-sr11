//! Incremental FiiO Link framing. No transport or command semantics.
#![forbid(unsafe_code)]

const HEADER: usize = 8;

#[derive(Debug, PartialEq, Eq)]
pub struct Frame {
    /// Four ASCII hex digits, preserving wire case.
    pub command: [u8; 4],
    pub payload: Vec<u8>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum DecodeError {
    InvalidHeader,
    ShortLength,
    Truncated,
    Failed,
}

impl std::fmt::Display for DecodeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::InvalidHeader => "invalid ASCII hexadecimal header",
            Self::ShortLength => "total length is shorter than the header",
            Self::Truncated => "stream ended inside a frame",
            Self::Failed => "discard the failed decoder",
        })
    }
}

impl std::error::Error for DecodeError {}

/// One decoder per stream. Only the current incomplete frame is retained.
#[derive(Default)]
pub struct FrameDecoder {
    pending: Vec<u8>,
    length: Option<usize>,
    failed: bool,
}

impl FrameDecoder {
    pub fn buffered_bytes(&self) -> usize {
        self.pending.len()
    }

    /// Scan a caller-owned pending prefix plus a read, without copying payloads.
    /// Emit only complete frame lengths. Return the expected total length for
    /// an incomplete payload, or None at a boundary or inside a short header.
    /// As with feed(), the caller must discard every emitted length on error.
    pub fn scan(mut data: &[u8], mut emit: impl FnMut(u16)) -> Result<Option<u16>, DecodeError> {
        while data.len() >= HEADER {
            let length = parse_length(&data[..HEADER])?;
            if length > data.len() {
                return Ok(Some(length as u16));
            }
            emit(length as u16);
            data = &data[length..];
        }
        Ok(None)
    }

    /// A malformed header invalidates this entire call, including earlier
    /// completed frames in the same chunk. Subsequent feeds always fail.
    pub fn feed(&mut self, mut data: &[u8]) -> Result<Vec<Frame>, DecodeError> {
        if self.failed {
            return Err(DecodeError::Failed);
        }
        let mut frames = Vec::new();
        while !data.is_empty() {
            let target = self.length.unwrap_or(HEADER);
            let take = (target - self.pending.len()).min(data.len());
            self.pending.extend_from_slice(&data[..take]);
            data = &data[take..];
            if self.pending.len() < target {
                break;
            }
            if self.length.is_none() {
                match parse_length(&self.pending) {
                    Ok(length) => self.length = Some(length),
                    Err(error) => {
                        self.failed = true;
                        self.pending.clear();
                        return Err(error);
                    }
                }
            }
            if self.length == Some(self.pending.len()) {
                let mut command = [0; 4];
                command.copy_from_slice(&self.pending[..4]);
                frames.push(Frame {
                    command,
                    payload: self.pending[HEADER..].to_vec(),
                });
                self.pending.clear();
                self.length = None;
            }
        }
        Ok(frames)
    }

    /// Check EOF without consuming buffered data, matching Python finish().
    pub fn finish(&self) -> Result<(), DecodeError> {
        if self.failed {
            Err(DecodeError::Failed)
        } else if self.pending.is_empty() {
            Ok(())
        } else {
            Err(DecodeError::Truncated)
        }
    }
}

fn parse_length(header: &[u8]) -> Result<usize, DecodeError> {
    if !header.iter().all(u8::is_ascii_hexdigit) {
        return Err(DecodeError::InvalidHeader);
    }
    let field = std::str::from_utf8(&header[4..]).map_err(|_| DecodeError::InvalidHeader)?;
    let length = u16::from_str_radix(field, 16).map_err(|_| DecodeError::InvalidHeader)? as usize;
    if length < HEADER {
        return Err(DecodeError::ShortLength);
    }
    Ok(length)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn borrowed_scan_matches_feed_at_every_prefix() {
        let wire = b"05010008AbCD000A\0\xffa103001000000001";
        for size in 0..=wire.len() {
            let mut d = FrameDecoder::default();
            let frames = d.feed(&wire[..size]).unwrap();
            let mut lengths = Vec::new();
            let pending = FrameDecoder::scan(&wire[..size], |len| lengths.push(len)).unwrap();
            assert_eq!(pending.map(usize::from), d.length);
            assert_eq!(
                lengths,
                frames
                    .iter()
                    .map(|f| (HEADER + f.payload.len()) as u16)
                    .collect::<Vec<_>>()
            );
        }
    }

    #[test]
    fn every_split() {
        let wire = b"05010008AbCD000A\0\xff";
        for i in 0..=wire.len() {
            let mut d = FrameDecoder::default();
            let mut frames = d.feed(&wire[..i]).unwrap();
            frames.extend(d.feed(&wire[i..]).unwrap());
            assert_eq!(
                frames,
                vec![
                    Frame {
                        command: *b"0501",
                        payload: vec![]
                    },
                    Frame {
                        command: *b"AbCD",
                        payload: vec![0, 255]
                    }
                ]
            );
            assert_eq!(d.finish(), Ok(()));
        }
    }

    #[test]
    fn max_length_bytewise() {
        let mut d = FrameDecoder::default();
        d.feed(b"0000FFFF").unwrap();
        for _ in HEADER..65534 {
            assert!(d.feed(&[1]).unwrap().is_empty());
        }
        assert_eq!(d.buffered_bytes(), 65534);
        assert_eq!(d.finish(), Err(DecodeError::Truncated));
        assert_eq!(d.feed(&[1]).unwrap()[0].payload, vec![1; 65527]);
        assert_eq!(d.finish(), Ok(()));
    }

    #[test]
    fn malformed_is_terminal() {
        for (wire, error) in [
            (b"05010008abcd0007", DecodeError::ShortLength),
            (b"05010008abcd+008", DecodeError::InvalidHeader),
        ] {
            let mut d = FrameDecoder::default();
            assert_eq!(d.feed(wire), Err(error));
            assert_eq!(d.buffered_bytes(), 0);
            assert_eq!(d.feed(&[]), Err(DecodeError::Failed));
            assert_eq!(d.finish(), Err(DecodeError::Failed));
        }
    }
}
