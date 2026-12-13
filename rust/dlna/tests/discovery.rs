use sr11_dlna::{describe, location, Discovery, Error, Role, MAX_XML};
use std::{
    io::{Read, Write},
    net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream, UdpSocket},
    thread,
    time::{Duration, Instant},
};
use url::Url;
const LOCAL: Ipv4Addr = Ipv4Addr::LOCALHOST;
const SECOND: Duration = Duration::from_secs(1);
const GROUP: Ipv4Addr = Ipv4Addr::new(239, 255, 255, 250);
fn reply(url: &str) -> String {
    format!("HTTP/1.1 200 OK\r\nst: urn:schemas-upnp-org:device:MediaServer:2\r\nLocation: {url}\r\n\r\n")
}
fn xml(id: &str, name: &str, control: &str) -> String {
    format!("<root xmlns='urn:demo'><device><UDN>{id}</UDN><friendlyName>{name}</friendlyName><serviceList><service><serviceType>urn:schemas-upnp-org:service:ContentDirectory:2</serviceType><controlURL>{control}</controlURL></service></serviceList></device></root>")
}
fn listen() -> (UdpSocket, u16) {
    let s = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0)).unwrap();
    s.join_multicast_v4(&GROUP, &LOCAL).unwrap();
    s.set_read_timeout(Some(SECOND * 4)).unwrap();
    let port = s.local_addr().unwrap().port();
    (s, port)
}
fn request(s: &UdpSocket) -> SocketAddr {
    let mut buf = [0; 1024];
    let (n, peer) = s.recv_from(&mut buf).unwrap();
    assert_eq!(peer.ip(), LOCAL);
    assert_eq!(&buf[..n], Role::Server.request().as_bytes());
    peer
}
fn accept(l: &TcpListener) -> (TcpStream, String) {
    l.set_nonblocking(true).unwrap();
    let deadline = Instant::now() + SECOND * 3;
    let mut stream = loop {
        match l.accept() {
            Ok((stream, _)) => break stream,
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock && Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(1))
            }
            Err(e) => panic!("accept: {e}"),
        }
    };
    stream.set_nonblocking(false).unwrap();
    stream.set_read_timeout(Some(SECOND)).unwrap();
    let mut data = Vec::new();
    while !data.ends_with(b"\r\n\r\n") {
        let mut b = [0];
        stream.read_exact(&mut b).unwrap();
        data.push(b[0]);
        assert!(data.len() < 1024)
    }
    let req = String::from_utf8(data).unwrap();
    assert!(req.starts_with("GET /"));
    assert!(req.contains("Host: 127.0.0.1:"));
    (stream, req)
}

#[test]
fn accepts_versioned_target_and_mixed_case_headers() {
    let url = "http://127.0.0.1:1234/library/desc?x=1";
    let data = reply(url);
    assert_eq!(
        location(data.as_bytes(), Role::Server).unwrap().as_str(),
        url
    );
    assert!(location(data.as_bytes(), Role::Renderer).is_none());
    for invalid in [
        data.replace("200", "404"),
        data.replace("Server:2", "Server:2junk"),
        data.replace("Server:2", "Server:0"),
        data.replace("Location:", "Location: http://localhost/\r\nLocation:"),
        data.replace("http://", "https://"),
        data.replace("127.", "user@127."),
    ] {
        assert!(location(invalid.as_bytes(), Role::Server).is_none())
    }
    assert!(location(&[0; 8193], Role::Server).is_none());
}
#[test]
fn nested_device_and_pinned_control() {
    let doc = xml("a", "A &amp;  B", "http://other.invalid:8010/ctl?q=1");
    let nested=format!("<root><device><friendlyName>outer</friendlyName><deviceList>{doc}</deviceList></device></root>");
    let url = Url::parse("http://demo.invalid/desc.xml").unwrap();
    let d = describe(LOCAL, &url, nested.as_bytes(), Role::Server)
        .unwrap()
        .unwrap();
    assert_eq!(d.name, "A & B");
    assert_eq!(d.control_url.as_str(), "http://127.0.0.1:8010/ctl?q=1");
    assert!(!d.sr11_candidate());
    assert!(describe(LOCAL, &url, doc.as_bytes(), Role::Renderer)
        .unwrap()
        .is_none());
}
#[test]
fn rejects_invalid_descriptions() {
    let url = Url::parse("http://localhost/desc").unwrap();
    for invalid in ["<!DOCTYPE root><root/>", "<root>", ""] {
        assert_eq!(
            describe(LOCAL, &url, invalid.as_bytes(), Role::Server),
            Err(Error::InvalidXml)
        )
    }
    assert_eq!(
        describe(LOCAL, &url, &vec![0; MAX_XML + 1], Role::Server),
        Err(Error::TooLarge)
    );
    assert_eq!(
        describe(
            LOCAL,
            &url,
            xml("x", "y", "file:///ctl").as_bytes(),
            Role::Server
        ),
        Err(Error::InvalidUrl)
    );
}
#[test]
fn duplicate_locations_and_ids_are_collapsed_and_names_sorted() {
    let (s, port) = listen();
    let http = TcpListener::bind((LOCAL, 0)).unwrap();
    let worker = thread::spawn(move || {
        let peer = request(&s);
        for path in ["z", "z", "duplicate", "a", "broken"] {
            let url = format!(
                "http://unresolvable.invalid:{}/{path}",
                http.local_addr().unwrap().port()
            );
            s.send_to(reply(&url).as_bytes(), peer).unwrap();
        }
        let mut paths = Vec::new();
        for _ in 0..4 {
            let (mut stream, req) = accept(&http);
            let path = req.split_whitespace().nth(1).unwrap();
            paths.push(path.to_owned());
            let body = match path {
                "/z" => xml("uuid:z", "Zulu", "/ctl"),
                "/duplicate" => xml("uuid:z", "Copy", "/ctl"),
                "/a" => xml("uuid:a", "alpha", "/ctl"),
                "/broken" => "<broken".to_string(),
                _ => panic!("unexpected GET"),
            };
            write!(
                stream,
                "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{}",
                body.len(),
                body
            )
            .unwrap();
        }
        paths.sort();
        assert_eq!(paths, ["/a", "/broken", "/duplicate", "/z"]);
    });
    let report = Discovery::default()
        .search(Role::Server, port, SECOND, Duration::from_millis(80))
        .unwrap();
    worker.join().unwrap();
    assert_eq!(report.unreadable, 1);
    assert_eq!(
        report
            .devices
            .iter()
            .map(|d| d.name.as_str())
            .collect::<Vec<_>>(),
        ["alpha", "Zulu"]
    );
}
#[test]
fn no_reply_and_retry() {
    let (s, port) = listen();
    let r = Discovery::default()
        .search(
            Role::Server,
            port,
            Duration::from_millis(2200),
            Duration::ZERO,
        )
        .unwrap();
    assert!(r.devices.is_empty());
    assert_eq!(r.requests, 2);
    assert_eq!(request(&s), request(&s));
}
#[test]
fn cancellation_and_exclusive_lease() {
    let (s, port) = listen();
    let d = Discovery::default();
    thread::scope(|scope| {
        let task = scope.spawn(|| d.search(Role::Server, port, SECOND * 10, SECOND));
        request(&s);
        assert_eq!(
            d.search(Role::Server, port, SECOND, SECOND).unwrap_err(),
            Error::Busy
        );
        d.close();
        assert_eq!(task.join().unwrap().unwrap_err(), Error::Cancelled);
        assert_eq!(
            d.search(Role::Server, port, SECOND, SECOND).unwrap_err(),
            Error::Cancelled
        );
    });
}
#[test]
fn close_interrupts_a_stalled_description() {
    let (s, port) = listen();
    let d = Discovery::default();
    let http = TcpListener::bind((LOCAL, 0)).unwrap();
    thread::scope(|scope| {
        let task = scope.spawn(|| d.search(Role::Server, port, SECOND, Duration::ZERO));
        let peer = request(&s);
        s.send_to(
            reply(&format!("http://{}/desc", http.local_addr().unwrap())).as_bytes(),
            peer,
        )
        .unwrap();
        let (_stream, _) = accept(&http);
        let start = Instant::now();
        d.close();
        assert_eq!(task.join().unwrap().unwrap_err(), Error::Cancelled);
        assert!(start.elapsed() < SECOND)
    });
}

#[test]
fn slow_description_does_not_block_other_requests() {
    let (s, port) = listen();
    let http = TcpListener::bind((LOCAL, 0)).unwrap();
    let worker = thread::spawn(move || {
        let peer = request(&s);
        for path in ["first", "second"] {
            let reply = reply(&format!("http://{}/{path}", http.local_addr().unwrap()));
            s.send_to(reply.as_bytes(), peer).unwrap();
        }
        // Require both GETs before replying, then return them in reverse order.
        let mut requests = [accept(&http), accept(&http)];
        requests.sort_by(|a, b| b.1.cmp(&a.1));
        for (mut stream, req) in requests {
            let name = if req.starts_with("GET /first ") {
                "Original"
            } else {
                "Other"
            };
            let body = xml("same", name, "/test");
            write!(stream, "HTTP/1.0 200 OK\r\n\r\n{body}").unwrap();
        }
    });
    let r = Discovery::default()
        .search(Role::Server, port, SECOND, Duration::from_millis(70))
        .unwrap();
    worker.join().unwrap();
    assert_eq!(r.devices.len(), 1);
    assert_eq!(r.devices[0].name, "Original");
}
