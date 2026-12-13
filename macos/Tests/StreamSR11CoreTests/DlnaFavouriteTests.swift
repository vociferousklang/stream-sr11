import XCTest
@testable import StreamSR11Core

/// Favourites on DLNA servers, with made-up servers and songs.
final class DlnaFavouriteTests: XCTestCase {
    private let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    private let server = DlnaServer(id: "uuid:s1", name: "Shelf NAS", model: nil)

    private func song(_ id: String, title: String = "Mira", album: String? = "Mira",
                      extra: String = "") throws -> DlnaSong {
        let albumText = album.map { "\"\($0)\"" } ?? "null"
        return try decoder.decode(DlnaSong.self, from: Data("""
        {"position":2,"id":"\(id)","title":"\(title)","artist":"Bob",
         "album":\(albumText),"track_number":3,"duration_ms":185000,
         "sample_rate_hz":null,"bit_depth":null,"format":null,"art":null\(extra)}
        """.utf8))
    }

    private func favourites(_ dlna: String?) throws -> FavouritesResponse {
        let tail = dlna.map { #","dlna":\#($0)"# } ?? ""
        return try decoder.decode(FavouritesResponse.self, from: Data("""
        {"albums":[],"artists":[],"tracks":[],"album_ids":[],"artist_ids":[],
         "track_ids":[],"missing":[]\(tail)}
        """.utf8))
    }

    func testOlderHelperWithoutDlnaFavourites() throws {
        let value = try favourites(nil)
        XCTAssertEqual(value.dlna, .none)
        XCTAssertTrue(value.isEmpty)
    }

    func testDecodesSavedEntries() throws {
        let value = try favourites("""
        {"albums":[],"tracks":[{"kind":"track","server":"uuid:s1","id":"64$1$2",
         "list":"64$1","server_name":"Shelf NAS","title":"Mira","artist":"Bob",
         "album":"Mira","duration_ms":185000,"created_at":"2026-12-13T10:00:00+00:00"}]}
        """)
        XCTAssertFalse(value.isEmpty)
        let saved = try XCTUnwrap(value.dlna.tracks.first)
        XCTAssertEqual(saved.objectID, "64$1$2")
        XCTAssertEqual(saved.list, "64$1")
        XCTAssertEqual(saved.serverName, "Shelf NAS")
        XCTAssertEqual(saved.place.objectID, "64$1")
        XCTAssertFalse(saved.place.isAlbum)
    }

    func testSongFromAListAndFromTheQueue() throws {
        let album = DlnaPlace(server: server, objectID: "64$1", title: "Mira",
                              subtitle: "Bob", art: nil, isAlbum: true)
        let listed = DlnaFavourite(song: try song("64$1$2"), in: album)
        XCTAssertEqual(listed.list, "64$1")
        XCTAssertEqual(listed.kind, .track)
        // A song in the queue says where it was played from.
        let queued = try XCTUnwrap(DlnaFavourite(
            song: try song("64$1$2", extra: #","server":"uuid:s1","list":"64$1""#),
            serverName: "Shelf NAS"))
        XCTAssertEqual(queued, listed)
        XCTAssertNil(DlnaFavourite(song: try song("x"), serverName: "Shelf NAS"))
        XCTAssertEqual(DlnaFavourite(album: album)?.kind, .album)
        XCTAssertNil(DlnaFavourite(album: DlnaPlace(server: server)))
    }

    func testTheSameSongListedElsewhere() throws {
        let byAlbum = DlnaPlace(server: server, objectID: "64$1", title: "Mira",
                                subtitle: "Bob", art: nil, isAlbum: true)
        let byFolder = DlnaPlace(server: server, objectID: "1$4", title: "Music",
                                 subtitle: nil, art: nil, isAlbum: false)
        let saved = DlnaFavourite(song: try song("64$1$2"), in: byAlbum)
        let favourites = DlnaFavourites(albums: [], tracks: [saved])
        XCTAssertEqual(favourites.matches(
            DlnaFavourite(song: try song("1$4$9"), in: byFolder)), [saved])
        XCTAssertEqual(favourites.matches(
            DlnaFavourite(song: try song("1$4$10", title: "Other"), in: byFolder)), [])
        // Another server, or a song with another album, is another favourite.
        let other = DlnaPlace(server: DlnaServer(id: "uuid:s2", name: "Two", model: nil),
                              objectID: "64$1", title: "Mira", subtitle: "Bob",
                              art: nil, isAlbum: true)
        XCTAssertEqual(favourites.matches(DlnaFavourite(song: try song("64$1$2"), in: other)), [])
        XCTAssertEqual(favourites.matches(
            DlnaFavourite(song: try song("1$4$11", album: "Live"), in: byFolder)), [])
    }

    func testCommands() throws {
        func body(_ command: DlnaCommand) throws -> String {
            String(decoding: try JSONSerialization.data(
                withJSONObject: command.body, options: .sortedKeys), as: UTF8.self)
        }
        let album = DlnaPlace(server: server, objectID: "64$1", title: "Mira",
                              subtitle: "Bob", art: nil, isAlbum: true)
        let saved = DlnaFavourite(song: try song("64$1$2"), in: album)
        XCTAssertEqual(DlnaCommand.playSong(saved).name, "play")
        XCTAssertEqual(try body(.playSong(saved)),
                       #"{"id":"64$1","server":"uuid:s1","song":"64$1$2"}"#)
        XCTAssertEqual(DlnaCommand.addSong(saved, upcoming: false).name, "add")
        XCTAssertEqual(try body(.addSong(saved, upcoming: true)),
                       #"{"id":"64$1","server":"uuid:s1","song":"64$1$2","upcoming":true}"#)
        let saveBody = String(decoding: try JSONSerialization.data(
            withJSONObject: saved.body, options: .sortedKeys), as: UTF8.self)
        XCTAssertEqual(saveBody, #"{"album":"Mira","artist":"Bob","duration_ms":185000,"id":"64$1$2","kind":"track","list":"64$1","server":"uuid:s1","server_name":"Shelf NAS","title":"Mira"}"#)
    }
}
