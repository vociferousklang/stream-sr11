//! One private stdin/stdout stream per catalogue generation. No files or network.
#![forbid(unsafe_code)]
use sr11_search::{Entry, Query, Text};
use std::collections::BTreeSet;
use std::io::{self, BufReader, BufWriter, Read, Write};

const GROUPS: usize = 4;
const MAX_ROWS: usize = 500_000;
const MAX_INDEX: u64 = 64 << 20;
const MAX_QUERY: u64 = 1 << 20;

fn invalid() -> io::Error {
    io::ErrorKind::InvalidData.into()
}

fn number(r: &mut impl Read) -> io::Result<usize> {
    let mut raw = [0; 4];
    r.read_exact(&mut raw)?;
    Ok(u32::from_be_bytes(raw) as usize)
}

fn write_num(w: &mut impl Write, value: usize) -> io::Result<()> {
    w.write_all(&(value as u32).to_be_bytes())
}

fn string(r: &mut impl Read) -> io::Result<String> {
    let n = number(r)?;
    if n > 1 << 20 {
        return Err(invalid());
    }
    let mut bytes = vec![0; n];
    r.read_exact(&mut bytes)?;
    String::from_utf8(bytes).map_err(|_| invalid())
}

fn list<R: Read, T>(r: &mut R, mut f: impl FnMut(&mut R) -> io::Result<T>) -> io::Result<Vec<T>> {
    let count = number(r)?;
    if count > MAX_ROWS {
        return Err(invalid());
    }
    (0..count).map(|_| f(r)).collect()
}

const VERSION: usize = 2;

fn read_text(r: &mut impl Read) -> io::Result<Text> {
    match number(r)? {
        0 => {
            let literal = string(r)?;
            if !literal.is_ascii() {
                return Err(invalid());
            }
            Ok(Text::ascii(literal))
        }
        1 => Ok(Text {
            literal: string(r)?,
            phrase: string(r)?,
            compact: string(r)?,
            joined: list(r, string)?,
        }),
        _ => Err(invalid()),
    }
}

fn build_groups(r: &mut impl Read, names: usize) -> io::Result<[Vec<Entry>; GROUPS]> {
    let field = |r: &mut _| {
        let i = number(r)?;
        (i < names).then_some(i).ok_or_else(invalid)
    };
    let album_fields = list(r, |r| Ok((field(r)?, field(r)?)))?;
    let single = |r: &mut _| {
        Ok(Entry {
            name: field(r)?,
            fields: [0; 3],
            others: Box::default(),
        })
    };
    let artists = list(r, single)?;
    let genres = list(r, single)?;
    let mut credits = vec![BTreeSet::new(); album_fields.len()];
    let tracks = list(r, |r| {
        let name = field(r)?;
        let artist = field(r)?;
        let album_artist = field(r)?;
        let album = field(r)?;
        let link = number(r)?;
        let mut fields = [0; 3];
        let mut used = 0;
        for id in [artist, album_artist] {
            if id != 0 && !fields[..used].contains(&id) {
                fields[used] = id;
                used += 1;
            }
        }
        if link != 0 {
            credits
                .get_mut(link - 1)
                .ok_or_else(invalid)?
                .extend(fields[..used].iter().copied());
        }
        fields[used] = album;
        Ok(Entry {
            name,
            fields,
            others: Box::default(),
        })
    })?;
    let albums = album_fields
        .into_iter()
        .zip(credits)
        .map(|((name, main), mut artists)| {
            // The display label "Various Artists" is only searchable if present as a real tag.
            let credit = if artists.remove(&main) { main } else { 0 };
            Entry {
                name,
                fields: [credit, 0, 0],
                others: artists.into_iter().collect(),
            }
        })
        .collect();
    Ok([albums, artists, genres, tracks])
}

fn run(input: impl Read, mut out: impl Write) -> io::Result<()> {
    let mut reader = BufReader::new(input);
    let mut index = reader.by_ref().take(MAX_INDEX);
    let r = &mut index;
    if number(r)? != VERSION {
        return Err(invalid());
    }
    let texts = list(r, read_text)?;
    let groups = build_groups(r, texts.len())?;
    write_num(&mut out, VERSION)?;
    out.flush()?;
    loop {
        let mut tag = [0; 1];
        if reader.read(&mut tag)? == 0 {
            return Ok(());
        }
        if tag[0] as usize > GROUPS {
            return Err(invalid());
        }
        let mut request = reader.by_ref().take(MAX_QUERY);
        let r = &mut request;
        let offset = number(r)?;
        let limit = number(r)?;
        let query = Query::new(string(r)?, list(r, string)?);
        for (i, entries) in groups.iter().enumerate() {
            if tag[0] != 0 && tag[0] as usize != i + 1 {
                continue;
            }
            let (total, ranked) = query.page(&texts, entries, offset, limit);
            write_num(&mut out, total)?;
            for position in ranked {
                write_num(&mut out, position)?;
            }
        }
        out.flush()?;
    }
}

fn main() -> io::Result<()> {
    run(io::stdin().lock(), BufWriter::new(io::stdout().lock()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_bad_version_and_truncated_index() {
        for data in [vec![0, 0, 0, 1], vec![0, 0, 0, 2, 0]] {
            assert!(run(data.as_slice(), io::sink()).is_err());
        }
    }

    #[test]
    fn rejects_unknown_name_index() {
        let data: Vec<_> = [2u32, 0, 1, 0]
            .into_iter()
            .flat_map(u32::to_be_bytes)
            .collect();
        assert_eq!(
            run(data.as_slice(), io::sink()).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    fn record(fields: &[u32]) -> Vec<u8> {
        fields.iter().flat_map(|n| n.to_be_bytes()).collect()
    }

    #[test]
    fn credits_use_exact_fields_and_exclude_synthetic_display_labels() {
        // Two albums with names 1 and 2, both displaying 3. Only one credits 3.
        let data = record(&[
            2, 1, 3, 2, 3, 0, 0, 3, 4, 5, 5, 1, 1, 6, 7, 0, 1, 1, 8, 9, 3, 2, 2,
        ]);
        let [albums, _, _, tracks] = build_groups(&mut data.as_slice(), 10).unwrap();
        assert_eq!(tracks[0].related(), [5, 1]);
        assert!(albums[0].related().is_empty());
        assert_eq!(albums[0].others.as_ref(), [5, 7]);
        assert_eq!(albums[1].related(), [3]);
        assert_eq!(albums[1].others.as_ref(), [9]);
    }

    #[test]
    fn rejects_unknown_album_and_bad_ascii() {
        let bad_link = record(&[0, 0, 0, 1, 1, 0, 0, 0, 1]);
        assert!(build_groups(&mut bad_link.as_slice(), 2).is_err());
        let mut bad_text = record(&[0, 2]);
        bad_text.extend_from_slice("é".as_bytes());
        assert!(read_text(&mut bad_text.as_slice()).is_err());
    }
}
