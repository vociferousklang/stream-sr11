import XCTest
@testable import StreamSR11Core

final class ModelsTests: XCTestCase {
    private func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }

    func testSearchTotalsAndGroupCounts() throws {
        let empty = #""albums": [], "artists": [], "tracks": []"#
        let genre = #"{"id": 1, "name": "Jazz", "track_count": 3, "album_count": 1, "ambiguous": false}"#
        let json = """
        {"query": "jazz", \(empty), "genres": [\(genre)],
         "totals": {"albums": 0, "artists": 0, "genres": 25, "tracks": 0}}
        """
        let result = try decoder().decode(
            SearchResponse.self, from: Data(json.utf8)
        )
        XCTAssertEqual(result.count(.genres), 1)
        XCTAssertEqual(result.total(.genres), 25)
        XCTAssertEqual(result.total(.tracks), 0)

        // A backend without totals still works; nothing more is offered.
        let older = try decoder().decode(SearchResponse.self, from: Data(
            "{\"query\": \"jazz\", \(empty), \"genres\": [\(genre)]}".utf8
        ))
        XCTAssertNil(older.totals)
        XCTAssertEqual(older.total(.genres), 1)
    }

    func testAlbumPageDecoding() throws {
        let json = """
        {
          "items": [{
            "id": 1,
            "name": "Album",
            "artist": "Artist",
            "track_count": 10,
            "duration_ms": 3600000,
            "ambiguous": false,
            "artwork": {
              "available": true,
              "thumbnail_url": "/v1/local/artwork/1",
              "sha256": "abc",
              "width": 512,
              "height": 512
            }
          }],
          "total": 1,
          "limit": 100,
          "offset": 0
        }
        """
        let page = try decoder().decode(
            PageResponse<AlbumSummary>.self, from: Data(json.utf8)
        )
        XCTAssertEqual(page.total, 1)
        XCTAssertEqual(page.items.first?.trackCount, 10)
        XCTAssertEqual(page.items.first?.artwork.thumbnailUrl, "/v1/local/artwork/1")
        XCTAssertEqual(page.items.first?.artwork.width, 512)
    }

    func testTrackDecoding() throws {
        let json = """
        {
          "id": 7,
          "generation_id": 2,
          "device_profile_key": "sr11",
          "device_track_id": 700000007,
          "album_id": 42,
          "title": "Jóga",
          "artist": "Fjörd",
          "album": "Evergreen",
          "genre": "Electronic",
          "album_artist": "Fjörd",
          "duration_ms": 225000,
          "track_number": 3,
          "disc_number": 1,
          "sample_rate_hz": 96000,
          "bit_depth": 24,
          "bit_rate_kbps": 2304,
          "channel_count": 2,
          "is_sacd": false,
          "is_cue": false,
          "is_dsd": false,
          "file_format": "FLAC"
        }
        """
        let track = try decoder().decode(
            TrackSummary.self, from: Data(json.utf8)
        )
        XCTAssertEqual(track.title, "Jóga")
        XCTAssertEqual(track.deviceTrackId, 700000007)
        XCTAssertEqual(track.generationId, 2)
        XCTAssertEqual(track.deviceProfileKey, "sr11")
        XCTAssertEqual(track.albumId, 42)
        XCTAssertEqual(track.albumArtist, "Fjörd")
        XCTAssertEqual(track.sampleRateHz, 96000)
        XCTAssertEqual(track.bitDepth, 24)
        XCTAssertEqual(StreamSR11Format.quality(track), "24-bit / 96 kHz")
        XCTAssertEqual(StreamSR11Format.fileFormat(track), "FLAC")
        XCTAssertEqual(StreamSR11Format.duration(track.durationMs), "3:45")
    }

    func testHandshakeDecoding() throws {
        let json = """
        {"status":"ok","host":"127.0.0.1","port":52364,
         "token":"token","pid":42,"version":"0.8.0.dev0"}
        """
        let handshake = try decoder().decode(
            BackendHandshake.self, from: Data(json.utf8)
        )
        XCTAssertEqual(handshake.host, "127.0.0.1")
        XCTAssertEqual(handshake.port, 52364)
        XCTAssertEqual(handshake.token, "token")
    }

    func testFormatting() {
        XCTAssertEqual(StreamSR11Format.duration(0), "0:00")
        XCTAssertEqual(StreamSR11Format.duration(225000), "3:45")
        XCTAssertEqual(StreamSR11Format.duration(3_725_000), "1:02:05")
        XCTAssertEqual(StreamSR11Format.duration(nil), "—")
        XCTAssertEqual(StreamSR11Format.sampleRate(44100), "44.1 kHz")
        XCTAssertEqual(StreamSR11Format.sampleRate(96000), "96 kHz")
        XCTAssertEqual(StreamSR11Format.sampleRate(2_822_400), "2.8 MHz")
        XCTAssertEqual(StreamSR11Format.bitDepth(24), "24-bit")
        XCTAssertEqual(StreamSR11Format.percent(21.2), "21.2%")
        XCTAssertEqual(StreamSR11Format.initials("The Beatles"), "TB")
        XCTAssertEqual(StreamSR11Format.initials("Fjörd"), "F")
    }

    func testSelectionPreviewAndCommandResultDecoding() throws {
        let previewJSON = """
        {"device_profile_key":"sr11","generation_id":2,
         "title":"Track","device_track_id":700000007,
         "all_songs_position":42,"all_songs_total":6750,"verified":true}
        """
        let preview = try decoder().decode(
            SelectionPreviewResponse.self, from: Data(previewJSON.utf8)
        )
        XCTAssertEqual(preview.generationId, 2)
        XCTAssertEqual(preview.deviceTrackId, 700000007)
        XCTAssertTrue(preview.verified)

        let resultJSON = """
        {"request_id":"req","intent_id":"intent","operation":"play",
         "state":"confirmed","generation":1,"transmission_possible":true,
         "device_confirmed":true,"durable":true,"effect":"playing",
         "reason":null,"started_at":1.0,"finished_at":1.1,
         "observation_restored":true,"restore_error":null,
         "now_playing":{"track_id":700000007,"pos_id":1,"title":"Track",
         "artist":"Artist","album":"Album","state":0,"progress_ms":1000,
         "work_mode":"LOCAL","track_freshness":"fresh",
         "state_freshness":"fresh","progress_freshness":"fresh",
         "progress_provisional":false,"connected":true,"generation":1,
         "disconnected_at":null,"conflict_reason":null,
         "estimated_progress_ms":1000,"stale_frame_count":0,
         "duration_ms":240000}}
        """
        let result = try decoder().decode(
            CommandResultResponse.self, from: Data(resultJSON.utf8)
        )
        XCTAssertEqual(result.state, "confirmed")
        XCTAssertTrue(result.deviceConfirmed)
        XCTAssertEqual(result.nowPlaying.state, 0)
        XCTAssertEqual(result.nowPlaying.durationMs, 240000)
    }

    func testSelectionIdentityValidation() {
        let track = TrackSummary(
            id: 1, generationId: 1,
            deviceProfileKey: "sr11",
            deviceTrackId: 1, albumId: 10, title: "Original",
            artist: "Artist", album: "Album", genre: "Rock",
            albumArtist: nil, durationMs: 1000, trackNumber: 1,
            discNumber: 1, sampleRateHz: 44100, bitDepth: 16,
            bitRateKbps: 1000, channelCount: 2, isSacd: false,
            isCue: false, isDsd: false, fileFormat: "FLAC",
        )
        let current = SelectionPreviewResponse(
            deviceProfileKey: "sr11", generationId: 1,
            title: "Original", deviceTrackId: 1, allSongsPosition: 0,
            allSongsTotal: 1, verified: true,
        )
        XCTAssertTrue(SelectionValidation.matches(track: track, preview: current))
        let reused = SelectionPreviewResponse(
            deviceProfileKey: "sr11", generationId: 2,
            title: "Replacement", deviceTrackId: 1, allSongsPosition: 0,
            allSongsTotal: 1, verified: true,
        )
        XCTAssertFalse(SelectionValidation.matches(track: track, preview: reused))
    }

    func testLongDuration() {
        XCTAssertEqual(StreamSR11Format.longDuration(2_700_000), "45 min")
        XCTAssertEqual(StreamSR11Format.longDuration(5_400_000), "1 hr 30 min")
    }

    // The app polls these every second and publishes only changes,
    // which relies on value equality of identical poll responses.
    func testIdenticalPollResponsesAreEqual() throws {
        let nowPlaying = """
        {"track_id": 1490, "pos_id": 20, "title": "Jump In Line", "artist": "Artist",
         "album": "Album", "state": 2, "progress_ms": 0, "work_mode": "LOCAL",
         "track_freshness": "stale", "state_freshness": "stale",
         "progress_freshness": "stale", "progress_provisional": true,
         "connected": true, "generation": 1, "disconnected_at": null,
         "conflict_reason": null, "estimated_progress_ms": 0,
         "stale_frame_count": 0, "duration_ms": null}
        """
        let status = """
        {"state": "running", "device": {"host": "device.local", "port": 12100,
         "profile": "owner"}, "connected": true, "generation": 1,
         "observation_active": true, "observation_suspended": false,
         "busy": false, "blocking_uncertainty": false, "pending_commit": false,
         "journal_revision": 367, "last_error": null, "journal_available": true}
        """
        let uncertainty = """
        {"available": true, "revision": 367, "pending_commit": false,
         "blocking": [{"intent_id": "a", "request_id": null, "state": "uncertain",
         "description": "select", "attempt_count": 1, "durable": true,
         "generation": 1, "failure_reason": null}], "error": null, "pending": null}
        """
        let d = decoder()
        XCTAssertEqual(
            try d.decode(NowPlayingResponse.self, from: Data(nowPlaying.utf8)),
            try d.decode(NowPlayingResponse.self, from: Data(nowPlaying.utf8))
        )
        XCTAssertEqual(
            try d.decode(ServiceStatusResponse.self, from: Data(status.utf8)),
            try d.decode(ServiceStatusResponse.self, from: Data(status.utf8))
        )
        XCTAssertEqual(
            try d.decode(UncertaintyResponse.self, from: Data(uncertainty.utf8)),
            try d.decode(UncertaintyResponse.self, from: Data(uncertainty.utf8))
        )
        let playing = nowPlaying.replacingOccurrences(of: "\"state\": 2", with: "\"state\": 0")
        XCTAssertNotEqual(
            try d.decode(NowPlayingResponse.self, from: Data(nowPlaying.utf8)),
            try d.decode(NowPlayingResponse.self, from: Data(playing.utf8))
        )
        let lapsed = status.replacingOccurrences(of: "\"observation_active\": true",
                                                 with: "\"observation_active\": false")
        XCTAssertNotEqual(
            try d.decode(ServiceStatusResponse.self, from: Data(status.utf8)),
            try d.decode(ServiceStatusResponse.self, from: Data(lapsed.utf8))
        )
    }
}
