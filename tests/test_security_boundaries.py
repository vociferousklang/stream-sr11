"""Offline regression checks for HTTP, XML and discovery boundaries."""
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from streamsr11 import discovery, dlna
from streamsr11.http_api import APIError, HTTPAPIConfig, _Handler
from tests.fake_dlna import FakeDlnaServer, FakePlayer, _SoapHandler, seconds


class OriginTests(unittest.TestCase):
    origin = "http://localhost:8080"

    def handler(self, *origins):
        handler = object.__new__(_Handler)
        api = SimpleNamespace(allowed_hosts={"localhost"}, allowed_origins={self.origin})
        handler.server = SimpleNamespace(api=api)
        handler.headers = Message()
        handler.headers["Host"] = "localhost"
        for origin in origins:
            handler.headers["Origin"] = origin
        return handler

    def test_config_rejects_bad_origins(self):
        for suffix in ("\r", "\n", "\t", "\0", " ", "/path", "?q", "#x", "@host"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                HTTPAPIConfig(allowed_origins=(self.origin + suffix,))
        HTTPAPIConfig(allowed_origins=(self.origin, "https://[::1]:443"))

    def test_only_emit_a_configured_origin(self):
        header = self.origin.encode().decode()
        handler = self.handler(header)
        self.assertIs(handler._origin_allowed(), self.origin)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._send_cors_preflight()
        handler.send_header.assert_any_call("Access-Control-Allow-Origin", self.origin)
        self.assertIsNone(self.handler()._origin_allowed())

    def test_ambiguous_or_invalid_origin_denied_even_on_error_responses(self):
        for headers in ((self.origin, self.origin), ("null",), (self.origin + "\r\n ",)):
            handler = self.handler(*headers)
            with self.assertRaises(APIError) as error:
                handler._check_host_and_origin(require_auth=False)
            self.assertEqual(error.exception.status, 403)
            self.assertIsNone(handler._origin_allowed())


class SoapTests(unittest.TestCase):
    def test_reject_doctypes_before_reading_fields(self):
        for encoding in ("utf-8", "utf-16"):
            data = "<!DOCTYPE root><root/>".encode(encoding)
            for parse in (FakeDlnaServer().browse, FakePlayer().answer, seconds, dlna._xml):
                with self.subTest(encoding=encoding, parse=parse), self.assertRaises(dlna.DlnaError):
                    parse(data)

    def test_repair_does_not_relax_xml_policy(self):
        self.assertEqual(dlna._xml(b"<a>hi\x01!</a>").text, "hi!")
        with self.assertRaises(dlna.DlnaError):
            dlna._xml(b"<!DOC\x01TYPE a><a/>")
        with self.assertRaises(dlna.DlnaError):
            dlna.parse_dlna_xml(b"<a>\x01</a>")

    def test_entity_declarations_are_rejected_without_retry(self):
        document = '<!DOCTYPE r [<!ENTITY label "music">]><r>&label;</r>'
        for encoding in ("utf-8", "utf-16", "utf-16be", "utf-16le"):
            with self.subTest(encoding=encoding), patch.object(
                    dlna, "_parse_document", wraps=dlna._parse_document) as parse:
                with self.assertRaises(dlna.DlnaError):
                    dlna._xml(document.encode(encoding))
                parse.assert_called_once()

    def test_repaired_input_still_rejects_entity_declarations(self):
        with self.assertRaises(dlna.DlnaError):
            dlna._xml(b'<!DOC\x01TYPE r [<!ENTITY label "music">]><r>&label;</r>')

    def test_valid_namespaces_unicode_and_builtin_escapes(self):
        data = '<d:r xmlns:d="urn:music">Björk &amp; Co.</d:r>'
        for xml in (data, data.encode(), data.encode("utf-16")):
            root = dlna.parse_dlna_xml(xml)
            self.assertEqual((root.tag, root.text), ("{urn:music}r", "Björk & Co."))

    def test_valid_metadata_and_soap(self):
        self.assertEqual(seconds('<res duration="00:03:10.5"/>'), 190.5)
        self.assertEqual(FakePlayer().answer(b"<e><b><GetTransportInfo/></b></e>")[0], 200)
        request = (b"<Browse><ObjectID>0</ObjectID><StartingIndex>0</StartingIndex>"
                   b"<RequestedCount>1</RequestedCount></Browse>")
        self.assertEqual(FakeDlnaServer().browse(request)[0], 200)

    def test_invalid_request_returns_bad_request(self):
        for length in ("-1", "1048577", "4", "5"):
            handler = object.__new__(_SoapHandler)
            handler.headers = Message()
            handler.headers["Content-Length"] = length
            handler.rfile = BytesIO(b"<bad")
            handler.send_error = Mock()
            handler._post = dlna.parse_dlna_xml
            handler.do_POST()
            self.assertEqual(handler.send_error.call_args.args[0], 400)


class DiscoveryTests(unittest.TestCase):
    def test_listen_only_on_announcement_group(self):
        with patch.object(discovery.socket, "socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.recvfrom.return_value = (b"SR11", ("127.0.0.1", 1000))
            self.assertEqual(discovery.discover(
                1, interface="127.0.0.1", extra_seconds=0), ["127.0.0.1"])
            sock.bind.assert_called_once_with((discovery.GROUP, discovery.PORT))

    def test_receive_replies_on_search_socket(self):
        with patch.object(dlna.socket, "socket") as factory, patch.object(
                dlna.socket, "if_nameindex", return_value=[(1, "lo0")]):
            sock = factory.return_value.__enter__.return_value
            location = "http://127.0.0.1/device.xml"
            reply = f"HTTP/1.1 200 OK\r\nST: {dlna.SERVER_TYPE}\r\nLOCATION: {location}\r\n"
            sock.recvfrom.return_value = (reply.encode(), ("127.0.0.1", 1900))
            self.assertEqual(dlna.search(1, extra_seconds=0), [("127.0.0.1", location)])
            sock.bind.assert_not_called()
            sock.sendto.assert_called_once()

    def test_fake_device_replies_from_loopback_on_a_separate_socket(self):
        fake = FakeDlnaServer()
        fake._stop = Mock()
        fake._stop.is_set.side_effect = [False, True]
        fake._device_type = dlna.SERVER_TYPE
        fake.address = "http://127.0.0.1:8080"
        fake._searches = Mock()
        sender = ("127.0.0.1", 54321)
        fake._searches.recvfrom.return_value = (b"M-SEARCH " + dlna.SERVER_TYPE.encode(), sender)
        with patch("tests.fake_dlna.socket.socket") as factory:
            fake._answer_searches()
            reply = factory.return_value.__enter__.return_value
            reply.bind.assert_called_once_with(("127.0.0.1", 0))
            reply.sendto.assert_called_once()
            self.assertEqual(reply.sendto.call_args.args[1], sender)
            fake._searches.sendto.assert_not_called()
