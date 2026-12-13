//! DLNA discovery, browsing and simulated renderer control on loopback only.
#![forbid(unsafe_code)]
pub mod browse;
pub mod renderer;
mod transport;
use roxmltree::{Document, Node, ParsingOptions};
use std::net::Ipv4Addr;
pub use transport::{Discovery, Report};
use url::Url;

pub const MAX_XML: usize = 8 * 1024 * 1024;
pub const MAX_SERVERS: usize = 32;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Server,
    Renderer,
}
impl Role {
    fn device(self) -> &'static str {
        match self {
            Self::Server => "MediaServer",
            Self::Renderer => "MediaRenderer",
        }
    }
    fn service(self) -> &'static str {
        match self {
            Self::Server => "ContentDirectory",
            Self::Renderer => "AVTransport",
        }
    }
    pub fn request(self) -> String {
        format!("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\nST: urn:schemas-upnp-org:device:{}:1\r\n\r\n",self.device())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Device {
    pub id: String,
    pub name: String,
    pub model: Option<String>,
    pub address: Ipv4Addr,
    pub service_type: String,
    pub control_url: Url,
}
impl Device {
    /// A reported model or name is a discovery hint, never authentication.
    pub fn sr11_candidate(&self) -> bool {
        self.service_type
            .starts_with("urn:schemas-upnp-org:service:AVTransport:")
            && (self.name.contains("SR11")
                || self.model.as_deref().is_some_and(|m| m.contains("SR11")))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    InvalidUrl,
    InvalidXml,
    InvalidHttp,
    PreloadRefused,
    TooLarge,
    Transport,
    Timeout,
    Cancelled,
    Busy,
    InvalidConfig,
    InvalidPage,
    CatalogueChanged,
    UnknownState,
    Unconfirmed,
    Uncertain,
    TakenOver,
    NotPlaying,
    Paused,
}

fn matches_urn(value: &str, kind: &str, name: &str) -> bool {
    let Some((prefix, version)) = value.rsplit_once(':') else {
        return false;
    };
    prefix == format!("urn:schemas-upnp-org:{kind}:{name}")
        && (1..=2).contains(&version.len())
        && version.bytes().all(|b| b.is_ascii_digit())
        && version.parse::<u8>().is_ok_and(|v| v > 0)
}

fn http_url(url: Url) -> Result<Url, Error> {
    if url.scheme() != "http"
        || !url.has_host()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || url.port() == Some(0)
    {
        return Err(Error::InvalidUrl);
    }
    Ok(url)
}

/// Require one unambiguous search target and description URL.
pub fn location(packet: &[u8], role: Role) -> Option<Url> {
    if packet.len() > 8192 {
        return None;
    }
    let mut headers = [httparse::EMPTY_HEADER; 64];
    let mut response = httparse::Response::new(&mut headers);
    if !response.parse(packet).ok()?.is_complete() || response.code != Some(200) {
        return None;
    }
    let value = |key: &str| {
        let mut values = response
            .headers
            .iter()
            .filter(|h| h.name.eq_ignore_ascii_case(key));
        let text = std::str::from_utf8(values.next()?.value).ok()?.trim();
        values.next().is_none().then_some(text)
    };
    if !matches_urn(value("st")?, "device", role.device()) {
        return None;
    }
    http_url(Url::parse(value("location")?).ok()?).ok()
}

fn text(node: Node<'_, '_>, key: &str) -> Option<String> {
    node.children()
        .filter(|n| n.is_element() && n.tag_name().name() == key)
        .filter_map(|n| n.text())
        .map(|s| s.split_whitespace().collect::<Vec<_>>().join(" "))
        .find(|s| !s.is_empty())
}

/// Resolve URL paths relative to URLBase or LOCATION, retaining the peer IP.
/// No hostname is resolved and no network request is made by this parser.
pub fn describe(
    address: Ipv4Addr,
    location: &Url,
    xml: &[u8],
    role: Role,
) -> Result<Option<Device>, Error> {
    if xml.len() > MAX_XML {
        return Err(Error::TooLarge);
    }
    let raw = std::str::from_utf8(xml).map_err(|_| Error::InvalidXml)?;
    if raw.contains("<!DOCTYPE") {
        return Err(Error::InvalidXml);
    }
    let doc = Document::parse_with_options(
        raw,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 100_000,
        },
    )
    .map_err(|_| Error::InvalidXml)?;
    let root = doc.root_element();
    let base = if let Some(base) = text(root, "URLBase") {
        http_url(location.join(&base).map_err(|_| Error::InvalidUrl)?)?
    } else {
        http_url(location.clone())?
    };
    for device in root
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "device")
    {
        if text(device, "deviceType").is_some_and(|t| !matches_urn(&t, "device", role.device())) {
            continue;
        }
        let services = device
            .children()
            .filter(|n| n.is_element() && n.tag_name().name() == "serviceList")
            .flat_map(|n| n.children())
            .filter(|n| n.is_element() && n.tag_name().name() == "service");
        for service in services {
            let Some(kind) = text(service, "serviceType") else {
                continue;
            };
            if !matches_urn(&kind, "service", role.service()) {
                continue;
            }
            let Some(control) = text(service, "controlURL") else {
                continue;
            };
            let mut control_url = http_url(base.join(&control).map_err(|_| Error::InvalidUrl)?)?;
            control_url
                .set_ip_host(address.into())
                .map_err(|_| Error::InvalidUrl)?;
            let model = text(device, "modelName").map(|s| s.chars().take(200).collect::<String>());
            let name = text(device, "friendlyName")
                .or_else(|| model.clone())
                .unwrap_or_else(|| address.to_string());
            return Ok(Some(Device {
                id: text(device, "UDN").unwrap_or_else(|| location.to_string()),
                name: name.chars().take(200).collect(),
                model,
                address,
                service_type: kind,
                control_url,
            }));
        }
    }
    Ok(None)
}
