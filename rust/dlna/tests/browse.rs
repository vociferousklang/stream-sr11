use sr11_dlna::{browse::parse_page, Device, Discovery, Error, MAX_XML};
use std::net::Ipv4Addr;
use url::Url;

fn server() -> Device {
    Device {
        id: "speaker".into(),
        name: "Music".into(),
        model: None,
        address: Ipv4Addr::LOCALHOST,
        service_type: "urn:schemas-upnp-org:service:ContentDirectory:1".into(),
        control_url: Url::parse("http://127.0.0.1:8081/library/control").unwrap(),
    }
}
fn response(rows: &str, fields: &str) -> Vec<u8> {
    format!(r#"<BrowseResponse><Result><![CDATA[<DIDL-Lite xmlns:d="urn:dc" xmlns:u="urn:upnp">{rows}</DIDL-Lite>]]></Result>{fields}</BrowseResponse>"#).into_bytes()
}
fn parse(rows: &str) -> sr11_dlna::browse::Page {
    parse_page(&server(), &response(rows, ""), 0, 200).unwrap()
}

#[test]
fn formats_and_private_resources() {
    let p = parse(
        r#"<item id="音"><d:title> A &amp; B </d:title><u:album>Live</u:album><d:creator>Creator</d:creator>
        <u:albumArtURI>../covers/音.jpg</u:albumArtURI><u:originalTrackNumber>03</u:originalTrackNumber>
        <res protocolInfo="http-get:*:image/jpeg:*">photo.jpg</res>
        <res protocolInfo="http-get:*:audio/FLAC:*" duration="1:02:03.4569" bitsPerSample="24" sampleFrequency="192000">http://other.invalid:9100/my song.flac?a=1&amp;b=2</res></item>"#,
    );
    let s = &p.songs[0];
    assert_eq!(s.title, "A & B");
    assert_eq!(s.artist.as_deref(), Some("Creator"));
    assert_eq!(s.album.as_deref(), Some("Live"));
    assert_eq!(s.track_number, Some(3));
    assert_eq!(s.duration_ms, Some(3723456));
    assert_eq!(s.bit_depth, Some(24));
    assert_eq!(s.sample_rate_hz, Some(192000));
    assert_eq!(s.format, "audio/flac");
    let (url, protocol) = s.resource();
    assert_eq!(url.as_str(), "http://127.0.0.1:9100/my%20song.flac?a=1&b=2");
    assert_eq!(protocol, "http-get:*:audio/FLAC:*");
    let key = s.art.as_ref().unwrap();
    assert_eq!(key.len(), 32);
    assert_eq!(
        p.cover(key).unwrap().as_str(),
        "http://127.0.0.1:8081/covers/%E9%9F%B3.jpg"
    );
    assert!(p.cover("unknown").is_none());
    let json = serde_json::to_string(&p).unwrap();
    assert!(!json.contains("http") && !json.contains("127.0.0.1"));
}

#[test]
fn album_artist_genre_playlist_and_folder() {
    use std::fmt::Write;
    let mut rows = String::new();
    for (i, kind) in [
        "album.musicAlbum",
        "person.musicArtist",
        "genre",
        "playlistContainer",
        "storageFolder",
    ]
    .iter()
    .enumerate()
    {
        write!(rows,r#"<container id="{i}" childCount="7"><u:class>object.container.{kind}</u:class><u:albumArtist>Ella</u:albumArtist></container>"#).unwrap();
    }
    let p = parse(&rows);
    assert_eq!(
        p.folders.iter().map(|f| f.kind).collect::<Vec<_>>(),
        ["album", "artist", "genre", "playlist", "folder"]
    );
    assert_eq!(p.folders[0].child_count, Some(7));
    assert_eq!(p.folders[0].artist.as_deref(), Some("Ella"));
    assert_eq!(p.folders[0].title, "Untitled");
}

#[test]
fn mixed_page_keeps_source_positions() {
    let rows = r#"<item/><item id="p"><res protocolInfo="http-get:*:image/png:*">image</res></item>
        <container id="dir"/><unknown/><item id="t"><res protocolInfo="http-get:*:application/ogg:*" duration="0:1:1.5">song</res></item>"#;
    let p = parse_page(
        &server(),
        &response(
            rows,
            "<NumberReturned>4</NumberReturned><TotalMatches>0</TotalMatches>",
        ),
        40,
        4,
    )
    .unwrap();
    assert_eq!(p.folders[0].position, 42);
    assert_eq!(p.songs[0].position, 43);
    assert_eq!(p.songs[0].duration_ms, Some(61500));
    assert_eq!(p.other_count, 2);
    assert_eq!(p.next_offset, Some(44));
    assert_eq!(p.total, None);
    assert_eq!(parse("").next_offset, None);
}

#[test]
fn malformed_optional_metadata_is_ignored() {
    let p=parse("<item id='s'><d:title>Test\u{b} Song</d:title><u:originalTrackNumber>-1</u:originalTrackNumber><res protocolInfo='http-get:*:audio/mpeg:*' duration='unknown' bitsPerSample='24bit' sampleFrequency='9999999999999999999'>x</res></item>");
    let s = &p.songs[0];
    assert_eq!(s.title, "Test Song");
    assert_eq!(
        (s.duration_ms, s.bit_depth, s.track_number, s.sample_rate_hz),
        (None, None, None, None)
    );
}
#[test]
fn invalid_resources_never_become_songs() {
    for target in [
        "file:///private",
        "https://host/file",
        "http://user@host/file",
        "http://x:99999/song",
        "",
        "/",
    ] {
        let p = parse(&format!(
            "<item id='s'><res protocolInfo='http-get:*:audio/flac:*'>{target}</res></item>"
        ));
        assert!(p.songs.is_empty());
        assert_eq!(p.other_count, 1);
    }
}
#[test]
fn broken_or_oversized_response_rejected() {
    for bad in [
        "<soap/>",
        "<BrowseResponse/>",
        "<BrowseResponse><Result>&lt;bad</Result></BrowseResponse>",
        "<BrowseResponse><Result>&lt;!DOCTYPE x&gt;&lt;DIDL-Lite/&gt;</Result></BrowseResponse>",
        "<!DOCTYPE root><BrowseResponse><Result/></BrowseResponse>",
    ] {
        assert!(matches!(
            parse_page(&server(), bad.as_bytes(), 0, 1),
            Err(Error::InvalidXml)
        ));
    }
    assert!(matches!(
        parse_page(&server(), &vec![0; MAX_XML + 1], 0, 1),
        Err(Error::TooLarge)
    ));
}
#[test]
fn inconsistent_counts_and_excess_rows_rejected() {
    for (rows, fields) in [
        ("<item/>", "<NumberReturned>2</NumberReturned>"),
        ("<item/><item/>", ""),
        ("", "<TotalMatches>3</TotalMatches>"),
    ] {
        assert!(matches!(
            parse_page(&server(), &response(rows, fields), 0, 1),
            Err(Error::InvalidPage)
        ));
    }
}
#[test]
fn input_bounds_role_and_cancellation() {
    let d = Discovery::default();
    for (obj, offset, count) in [
        ("0", 0, 0),
        ("0", 0, 201),
        ("0", u64::MAX, 1),
        ("", 0, 1),
        ("x\r", 0, 1),
    ] {
        assert!(matches!(
            d.browse(&server(), obj, offset, count),
            Err(Error::InvalidConfig)
        ));
    }
    let mut renderer = server();
    renderer.service_type = "urn:schemas-upnp-org:service:AVTransport:1".into();
    assert!(matches!(
        d.browse(&renderer, "0", 0, 1),
        Err(Error::InvalidConfig)
    ));
    assert!(matches!(
        d.songs(&server(), "0", 0, 10001),
        Err(Error::InvalidConfig)
    ));
    d.close();
    assert!(matches!(
        d.browse(&server(), "0", 0, 1),
        Err(Error::Cancelled)
    ));
}
