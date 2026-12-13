import XCTest
@testable import StreamSR11Core

/// Saved playlists, with invented songs.
final class PlaylistTests: XCTestCase {
    private let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    private func track(_ id: Int, _ title: String) -> String {
        """
        {"id":\(id),"generation_id":4,"device_profile_key":"p","device_track_id":\(id + 100),
         "album_id":1,"title":"\(title)","artist":"Ann Marlow","album":"Harbour Lights",
         "genre":null,"album_artist":null,"duration_ms":60000,"track_number":null,
         "disc_number":null,"sample_rate_hz":null,"bit_depth":null,"bit_rate_kbps":null,
         "channel_count":null,"is_sacd":null,"is_cue":null,"is_dsd":null,"file_format":null}
        """
    }

    private func detail() throws -> PlaylistDetail {
        try decoder.decode(PlaylistDetail.self, from: Data("""
        {"id":3,"name":"Sea","created_at":"a","updated_at":"b","count":4,"missing_count":1,
         "songs":[
          {"entry":10,"title":"Low Tide","artist":"Ann Marlow","album":"Harbour Lights",
           "track":\(track(1, "Low Tide"))},
          {"entry":11,"title":"Gone","artist":"Nobody","album":null,"track":null},
          {"entry":12,"title":"Gulls","artist":"Ann Marlow","album":"Harbour Lights",
           "track":\(track(2, "Gulls"))},
          {"entry":13,"title":"Low Tide","artist":"Ann Marlow","album":"Harbour Lights",
           "track":\(track(1, "Low Tide"))}]}
        """.utf8))
    }

    func testPlayableSongsSkipMissingOnes() throws {
        let value = try detail()
        XCTAssertEqual(value.playable.map(\.deviceTrackId), [101, 102, 101])
        XCTAssertEqual(value.playableIndex(of: 10), 0)
        XCTAssertNil(value.playableIndex(of: 11))
        XCTAssertEqual(value.playableIndex(of: 12), 1)
        // The same song twice: each place is its own.
        XCTAssertEqual(value.playableIndex(of: 13), 2)
        XCTAssertNil(value.playableIndex(of: 99))
        XCTAssertEqual(value.durationMs, 180_000)
        XCTAssertEqual(value.summary.countText, "4 songs")
    }

    func testListAndAdditions() throws {
        let list = try decoder.decode(PlaylistsResponse.self, from: Data("""
        {"playlists":[{"id":1,"name":"Sea","count":1,"created_at":"a","updated_at":"b"}]}
        """.utf8))
        XCTAssertEqual(list.playlists.first?.countText, "1 song")
        func body(_ addition: PlaylistAddition) throws -> String {
            String(decoding: try JSONSerialization.data(
                withJSONObject: addition.body, options: .sortedKeys), as: UTF8.self)
        }
        XCTAssertTrue(PlaylistAddition().isEmpty)
        XCTAssertEqual(try body(PlaylistAddition(trackIDs: [4, 2])), #"{"track_ids":[4,2]}"#)
        XCTAssertEqual(try body(PlaylistAddition(albumID: 7)), #"{"album_id":7,"track_ids":[]}"#)
    }
}
