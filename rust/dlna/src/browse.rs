//! ContentDirectory BrowseDirectChildren. Resource URLs stay out of serialized pages.
use super::{http_url, matches_urn, text, Device, Discovery, Error, MAX_XML};
use roxmltree::{Document, Node, ParsingOptions};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    net::Ipv4Addr,
    time::{Duration, Instant},
};
use url::Url;

pub const PAGE_SIZE: u64 = 200;

#[derive(Serialize)]
pub struct Folder {
    pub position: u64,
    pub id: String,
    pub title: String,
    pub kind: &'static str,
    pub artist: Option<String>,
    pub child_count: Option<u64>,
    pub art: Option<String>,
}

#[derive(Serialize)]
pub struct Song {
    pub position: u64,
    pub id: String,
    pub title: String,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub track_number: Option<u64>,
    pub duration_ms: Option<u64>,
    pub sample_rate_hz: Option<u64>,
    pub bit_depth: Option<u64>,
    pub format: String,
    pub art: Option<String>,
    #[serde(skip)]
    uri: Url,
    #[serde(skip)]
    protocol_info: String,
}
impl Song {
    pub fn resource(&self) -> (&Url, &str) {
        (&self.uri, &self.protocol_info)
    }
}

#[derive(Serialize, Default)]
pub struct Page {
    pub folders: Vec<Folder>,
    pub songs: Vec<Song>,
    pub other_count: u64,
    pub total: Option<u64>,
    pub next_offset: Option<u64>,
    #[serde(skip)]
    covers: std::collections::HashMap<String, Url>,
    #[serde(skip)]
    update_id: Option<String>,
    #[serde(skip)]
    response_bytes: usize,
    #[serde(skip)]
    fingerprint: [u8; 32],
}
impl Page {
    /// Backend-only lookup. No image data is downloaded during browsing.
    pub fn cover(&self, key: &str) -> Option<&Url> {
        self.covers.get(key)
    }
}

fn number(s: &str) -> Option<u64> {
    if s.len() > 15 || !s.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    s.parse().ok()
}
fn duration(s: &str) -> Option<u64> {
    clock_ms(s).filter(|ms| *ms > 0)
}
pub(super) fn clock_ms(s: &str) -> Option<u64> {
    let (time, fraction) = match s.split_once('.') {
        Some((t, f)) if !f.is_empty() && f.bytes().all(|b| b.is_ascii_digit()) => (t, f),
        Some(_) => return None,
        None => (s, ""),
    };
    let mut fields = time.split(':');
    let (h, m, s) = (fields.next()?, fields.next()?, fields.next()?);
    if fields.next().is_some() || h.len() > 4 || m.len() > 2 || s.len() > 2 {
        return None;
    }
    let ms = fraction
        .bytes()
        .chain(std::iter::repeat(b'0'))
        .take(3)
        .fold(0u64, |a, b| 10 * a + u64::from(b - b'0'));
    let total = ((number(h)? * 60 + number(m)?) * 60 + number(s)?) * 1000 + ms;
    Some(total)
}
fn kind(class: &str) -> &'static str {
    for (prefix, label) in [
        ("album", "album"),
        ("person", "artist"),
        ("genre", "genre"),
        ("playlistContainer", "playlist"),
    ] {
        if class
            .strip_prefix("object.container.")
            .is_some_and(|s| s.starts_with(prefix))
        {
            return label;
        }
    }
    "folder"
}
fn link(server: &Device, value: &str) -> Option<Url> {
    let value = value.trim();
    if value.is_empty() {
        return None;
    }
    let mut url = server.control_url.join(value).ok()?;
    url.set_fragment(None);
    let mut url = http_url(url).ok()?;
    if url.path().trim_matches('/').is_empty() {
        return None;
    }
    url.set_ip_host(server.address.into()).ok()?;
    Some(url)
}
fn audio<'a, 'b>(row: Node<'a, 'b>) -> Option<(Node<'a, 'b>, String)> {
    row.children()
        .filter(|n| n.is_element() && n.tag_name().name() == "res")
        .find_map(|n| {
            let mut parts = n.attribute("protocolInfo")?.split(':');
            if parts.next()? != "http-get" {
                return None;
            }
            parts.next()?;
            let mime = parts.next()?.to_ascii_lowercase();
            parts.next()?;
            (parts.next().is_none() && (mime.starts_with("audio/") || mime == "application/ogg"))
                .then_some((n, mime))
        })
}
pub(super) fn document(s: &str) -> Result<Document<'_>, Error> {
    if s.contains("<!DOCTYPE") {
        return Err(Error::InvalidXml);
    }
    Document::parse_with_options(
        s,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 100_000,
        },
    )
    .map_err(|_| Error::InvalidXml)
}

impl Page {
    fn remember(&mut self, server: &Device, row: Node<'_, '_>) -> Option<String> {
        let url = link(server, &text(row, "albumArtURI")?)?;
        let digest = Sha256::digest(format!("{} {}", server.address, url).as_bytes());
        let key = format!("{digest:x}")[..32].to_string();
        self.covers.insert(key.clone(), url);
        Some(key)
    }
    fn add(&mut self, server: &Device, row: Node<'_, '_>, position: u64) {
        let Some(id) = row.attribute("id").filter(|s| !s.is_empty()) else {
            self.other_count += 1;
            return;
        };
        let title = text(row, "title").unwrap_or_else(|| "Untitled".into());
        let artist = text(row, "artist")
            .or_else(|| text(row, "creator"))
            .or_else(|| text(row, "albumArtist"));
        if row.tag_name().name() == "container" {
            let art = self.remember(server, row);
            self.folders.push(Folder {
                position,
                id: id.into(),
                title,
                artist,
                art,
                kind: kind(&text(row, "class").unwrap_or_default()),
                child_count: row.attribute("childCount").and_then(number),
            });
            return;
        }
        let Some((res, format)) = audio(row) else {
            self.other_count += 1;
            return;
        };
        let Some(uri) = res.text().and_then(|s| link(server, s)) else {
            self.other_count += 1;
            return;
        };
        let art = self.remember(server, row);
        self.songs.push(Song {
            position,
            id: id.into(),
            title,
            artist,
            album: text(row, "album"),
            art,
            track_number: text(row, "originalTrackNumber").as_deref().and_then(number),
            duration_ms: res.attribute("duration").and_then(duration),
            sample_rate_hz: res.attribute("sampleFrequency").and_then(number),
            bit_depth: res.attribute("bitsPerSample").and_then(number),
            format,
            uri,
            protocol_info: res.attribute("protocolInfo").unwrap_or_default().into(),
        });
    }
}

fn validate(offset: u64, limit: u64) -> Result<(), Error> {
    if !(1..=PAGE_SIZE).contains(&limit) || offset > u32::MAX as u64 {
        return Err(Error::InvalidConfig);
    }
    Ok(())
}

/// Parse an escaped DIDL-Lite result. Count every item/container, including
/// unsupported rows, so skipped photos do not shift subsequent song positions.
pub fn parse_page(server: &Device, data: &[u8], offset: u64, limit: u64) -> Result<Page, Error> {
    validate(offset, limit)?;
    if data.len() > MAX_XML {
        return Err(Error::TooLarge);
    }
    let raw = std::str::from_utf8(data).map_err(|_| Error::InvalidXml)?;
    let cleaned: String = raw
        .chars()
        .filter(|&c| c >= ' ' || matches!(c, '\t' | '\r' | '\n'))
        .collect();
    let soap = document(&cleaned)?;
    let response = soap
        .descendants()
        .find(|n| n.is_element() && n.tag_name().name() == "BrowseResponse")
        .ok_or(Error::InvalidXml)?;
    let result = response
        .children()
        .find(|n| n.is_element() && n.tag_name().name() == "Result")
        .ok_or(Error::InvalidXml)?;
    if result.children().any(|n| n.is_element()) {
        return Err(Error::InvalidXml);
    }
    let mut page = Page {
        total: text(response, "TotalMatches")
            .as_deref()
            .and_then(number)
            .filter(|n| *n > 0),
        update_id: text(response, "UpdateID"),
        response_bytes: data.len(),
        ..Page::default()
    };
    let xml = result.text().unwrap_or("").trim();
    let mut count = 0;
    if !xml.is_empty() {
        page.fingerprint = Sha256::digest(xml.as_bytes()).into();
        let didl = document(xml)?;
        let root = didl.root_element();
        if root.tag_name().name() != "DIDL-Lite" {
            return Err(Error::InvalidXml);
        }
        for row in root
            .children()
            .filter(|n| n.is_element() && matches!(n.tag_name().name(), "container" | "item"))
        {
            if count >= limit {
                return Err(Error::InvalidPage);
            }
            page.add(server, row, offset + count);
            count += 1;
        }
    }
    if let Some(returned) = text(response, "NumberReturned") {
        if number(&returned) != Some(count) {
            return Err(Error::InvalidPage);
        }
    }
    let following = offset + count;
    if page
        .total
        .is_some_and(|total| (count > 0 && following > total) || (count == 0 && offset < total))
    {
        return Err(Error::InvalidPage);
    }
    if count > 0 && page.total.is_none_or(|total| following < total) {
        page.next_offset = Some(following)
    }
    Ok(page)
}

impl Discovery {
    /// Read one page from a simulated ContentDirectory, never a renderer.
    pub fn browse(
        &self,
        server: &Device,
        object: &str,
        offset: u64,
        limit: u64,
    ) -> Result<Page, Error> {
        validate(offset, limit)?;
        let service = &server.service_type;
        if server.address != Ipv4Addr::LOCALHOST
            || server.control_url.host_str() != Some("127.0.0.1")
            || !matches_urn(service, "service", "ContentDirectory")
            || object.is_empty()
            || object.len() > 4096
            || object.chars().any(char::is_control)
        {
            return Err(Error::InvalidConfig);
        }
        http_url(server.control_url.clone())?;
        let id = object
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;");
        let body = format!(
            r#"<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:Browse xmlns:u="{service}"><ObjectID>{id}</ObjectID><BrowseFlag>BrowseDirectChildren</BrowseFlag><Filter>*</Filter><StartingIndex>{offset}</StartingIndex><RequestedCount>{limit}</RequestedCount><SortCriteria></SortCriteria></u:Browse></s:Body></s:Envelope>"#
        );
        let bytes = self.fetch(
            &server.control_url,
            Instant::now() + Duration::from_secs(20),
            Some((service, "Browse", &body)),
        )?;
        parse_page(server, &bytes, offset, limit)
    }

    /// Caller budget is in source rows, including non-audio items.
    pub fn songs(
        &self,
        server: &Device,
        object: &str,
        start: u64,
        limit: u64,
    ) -> Result<Vec<Song>, Error> {
        if limit > 10000 || start > u32::MAX as u64 {
            return Err(Error::InvalidConfig);
        }
        let mut offset = start;
        let mut songs = Vec::new();
        let mut expected = None;
        let mut previous = None;
        let mut bytes = 0;
        let deadline = Instant::now() + Duration::from_secs(60);
        let mut pages = 0;
        while offset < start + limit {
            if pages >= 128 {
                return Err(Error::TooLarge);
            }
            if Instant::now() >= deadline {
                return Err(Error::Timeout);
            }
            pages += 1;
            let page = self.browse(
                server,
                object,
                offset,
                (start + limit - offset).min(PAGE_SIZE),
            )?;
            bytes += page.response_bytes;
            if bytes > 32 * 1024 * 1024 {
                return Err(Error::TooLarge);
            }
            // A server ignoring StartingIndex must not fill an uncounted
            // list by returning the very same page repeatedly.
            if page.total.is_none()
                && page.next_offset.is_some()
                && previous == Some(page.fingerprint)
            {
                return Err(Error::InvalidPage);
            }
            previous = Some(page.fingerprint);
            let stamp = (page.total, page.update_id);
            if expected.as_ref().is_some_and(|old| *old != stamp) {
                return Err(Error::CatalogueChanged);
            }
            expected = Some(stamp);
            songs.extend(page.songs);
            let Some(next) = page.next_offset else { break };
            offset = next;
        }
        Ok(songs)
    }
}
