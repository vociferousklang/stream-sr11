import XCTest
@testable import StreamSR11Core

final class DlnaTests: XCTestCase {
    private func page(_ json: String) throws -> DlnaPage {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(DlnaPage.self, from: Data(json.utf8))
    }

    private func folder(_ position: Int, kind: String, artist: String = "null",
                        count: String = "null") -> String {
        """
        {"position":\(position),"id":"f\(position)","title":"T","kind":"\(kind)",
         "artist":\(artist),"child_count":\(count),"art":null}
        """
    }

    private func listing(_ folders: [String], next: String = "null") throws -> DlnaPage {
        try page("""
        {"folders":[\(folders.joined(separator: ","))],"songs":[],
         "other_count":0,"total":null,"next_offset":\(next)}
        """)
    }

    func testSessionCoversAreScopedToServerAndReset() throws {
        let index = DlnaCoverIndex()
        let server = DlnaServer(id: "one", name: "One", model: nil)
        let root = DlnaPlace(server: server)
        let albums = try listing([folder(1, kind: "album")
            .replacingOccurrences(of: "\"art\":null", with: "\"art\":\"cover\"")])
        index.remember(albums, in: root)
        let album = DlnaPlace(server: server, folder: albums.folders[0])
        let item = try XCTUnwrap(DlnaFavourite(album: album))
        XCTAssertEqual(index.key(for: item), "cover")
        let other = DlnaPlace(server: DlnaServer(id: "two", name: "Two", model: nil),
                              folder: albums.folders[0])
        XCTAssertNil(index.key(for: try XCTUnwrap(DlnaFavourite(album: other))))
        let songs = try page("""
        {"folders":[],"songs":[{"position":1,"id":"song","title":"One"}],
         "other_count":0,"total":1,"next_offset":null}
        """)
        index.remember(songs, in: album)
        let song = DlnaFavourite(song: songs.songs[0], in: album)
        XCTAssertEqual(index.key(for: song), "cover")
        index.clear()
        XCTAssertNil(index.key(for: song))
        XCTAssertNil(index.key(for: item))
    }

    func testSong() throws {
        let song = try XCTUnwrap(page("""
        {"folders":[],"songs":[{"position":4,"id":"a/b","title":"Song","artist":"A",
         "album":null,"track_number":3,"duration_ms":182500,"sample_rate_hz":96000,
         "bit_depth":24,"format":"audio/x-flac","art":"key"}],
         "other_count":0,"total":1,"next_offset":null}
        """).songs.first)
        XCTAssertEqual(song.objectID, "a/b")
        XCTAssertEqual(song.trackNumber, 3)
        XCTAssertEqual(song.durationMs, 182_500)
        XCTAssertEqual(song.quality, "FLAC · 24-bit / 96 kHz")
    }

    func testFormatNames() {
        XCTAssertEqual(DlnaSong.formatName("audio/mpeg"), "MP3")
        XCTAssertEqual(DlnaSong.formatName("audio/l16;rate=44100;channels=2"), "PCM")
        XCTAssertNil(DlnaSong.formatName("audio/something"))
        XCTAssertNil(DlnaSong.formatName(nil))
    }

    func testFolderSubtitles() throws {
        let folders = try listing([
            folder(0, kind: "album", artist: "\"Nina\"", count: "9"),
            folder(1, kind: "album", count: "1"),
            folder(2, kind: "folder", count: "0"),
            folder(3, kind: "from the future", count: "2"),
        ]).folders
        XCTAssertEqual(folders.map(\.subtitle), ["Nina", "1 song", nil, "2 items"])
        XCTAssertEqual(folders[3].kind, .folder)
    }

    func testCoversOnlyForAlbums() throws {
        var albums = DlnaListing()
        albums.add(try listing([folder(0, kind: "album")]))
        XCTAssertTrue(albums.showsCovers)
        var mixed = DlnaListing()
        mixed.add(try listing([folder(0, kind: "album"), folder(1, kind: "artist")]))
        XCTAssertFalse(mixed.showsCovers)
        XCTAssertFalse(DlnaListing().showsCovers)
    }

    func testPagesAreAddedUntilTheEnd() throws {
        var listing = DlnaListing()
        XCTAssertFalse(listing.isStarted)
        listing.add(try self.listing([folder(0, kind: "album")], next: "1"))
        XCTAssertEqual(listing.nextOffset, 1)
        XCTAssertTrue(listing.isStarted)
        listing.add(try self.listing([folder(1, kind: "album")]))
        XCTAssertEqual(listing.folders.count, 2)
        XCTAssertNil(listing.nextOffset)
    }

    func testAServerThatNeverMovesOnIsStopped() throws {
        var listing = DlnaListing()
        listing.add(try self.listing([folder(0, kind: "album")], next: "1"))
        listing.add(try self.listing([folder(0, kind: "album")], next: "1"))
        XCTAssertNil(listing.nextOffset)
    }

    // --- playing ---

    private func status(_ state: String, position: Int = 0, duration: String = "180000",
                        index: String = "1", count: Int = 3) throws -> DlnaPlayerStatus {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(DlnaPlayerStatus.self, from: Data("""
        {"state":"\(state)","position_ms":\(position),"duration_ms":\(duration),
         "problem":null,"current":{"entry":7,"song":{"position":4,"id":"a","title":"S",
         "artist":null,"album":null,"track_number":null,"duration_ms":180000,
         "sample_rate_hz":null,"bit_depth":null,"format":"audio/flac","art":null}},
         "index":\(index),"count":\(count),"queue_revision":2}
        """.utf8))
    }

    func testPlayerStatus() throws {
        let playing = try status("playing", position: 5000)
        XCTAssertEqual(playing.current?.entry, 7)
        XCTAssertEqual(playing.queueRevision, 2)
        XCTAssertTrue(playing.isRunning && playing.canSeek && playing.hasNext)
        XCTAssertFalse(try status("playing", duration: "null").canSeek)
        XCTAssertFalse(try status("playing", index: "2").hasNext)
        XCTAssertFalse(try status("stopped").canSeek)
        XCTAssertFalse(try status("lost").isRunning)
        XCTAssertEqual(try status("from the future").state, .stopped)
    }

    func testCommands() throws {
        let place = DlnaPlace(server: DlnaServer(id: "s", name: "N", model: nil))
        func body(_ command: DlnaCommand) throws -> String {
            String(decoding: try JSONSerialization.data(
                withJSONObject: command.body, options: .sortedKeys), as: UTF8.self)
        }
        XCTAssertEqual(try body(.play(place, position: 3)),
                       #"{"id":"0","position":3,"server":"s"}"#)
        XCTAssertEqual(try body(.play(place, position: nil)), #"{"id":"0","server":"s"}"#)
        XCTAssertEqual(try body(.add(place, position: 0, upcoming: true)),
                       #"{"id":"0","position":0,"server":"s","upcoming":true}"#)
        XCTAssertEqual(try body(.seek(1500)), #"{"position_ms":1500}"#)
        XCTAssertEqual(try body(.jump(7)), #"{"entry":7}"#)
        XCTAssertEqual(try body(.pause), "{}")
        XCTAssertEqual(DlnaCommand.remove(7).name, "remove")
    }
}
