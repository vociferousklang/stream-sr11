import XCTest
@testable import StreamSR11Core

final class AlbumInfoTests: XCTestCase {
    private let british = Locale(identifier: "en_GB")

    private func decode(_ json: String) throws -> AlbumInfoAnswer {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(AlbumInfoAnswer.self, from: Data(json.utf8))
    }

    func testReadsAFullAnswer() throws {
        let answer = try decode("""
        {"album_id": 4, "status": "found", "needs_lookup": false, "credits_pending": false, "choices": [],
         "info": {"release_group_id": "g", "title": "Alpha", "artist": "Band",
                  "released": "1988-05-24", "labels": ["One", "Two"],
                  "places": ["Studio"], "musicbrainz_url": "https://musicbrainz.org/release-group/g",
                  "crew": [{"role": "Producer", "names": ["Pat", "Kim"], "more": 3}],
                  "musicians": [],
                  "introduction": {"text": "Words.", "title": "Alpha (album)",
                                   "url": "https://en.wikipedia.org/wiki/Alpha_(album)"}}}
        """)
        XCTAssertEqual(answer.status, .found)
        let info = try XCTUnwrap(answer.info)
        XCTAssertEqual(info.crew[0].namesText, "Pat, Kim and 3 more")
        XCTAssertEqual(info.introduction?.title, "Alpha (album)")
        XCTAssertEqual(info.facts(locale: british), [
            TechnicalFact(label: "Released", value: "24 May 1988"),
            TechnicalFact(label: "Label", value: "One, Two"),
            TechnicalFact(label: "Recorded at", value: "Studio"),
        ])
    }

    func testUnknownFactsAreLeftOut() throws {
        let answer = try decode("""
        {"album_id": 4, "status": "found", "needs_lookup": true, "credits_pending": true, "choices": [],
         "info": {"release_group_id": "g", "title": "Alpha", "artist": "Band",
                  "released": null, "labels": [], "places": [], "crew": [],
                  "musicians": [], "musicbrainz_url": "https://musicbrainz.org/", "introduction": null}}
        """)
        XCTAssertEqual(answer.info?.facts(), [])
        XCTAssertTrue(answer.needsLookup)
        XCTAssertTrue(answer.creditsPending)
    }

    func testReadsChoicesAndEmptyAnswers() throws {
        let answer = try decode("""
        {"album_id": 4, "status": "choose", "info": null, "needs_lookup": false, "credits_pending": false,
         "choices": [{"release_group_id": "g", "title": "Alpha", "artist": "Band", "year": 1988},
                     {"release_group_id": "h", "title": "Alpha", "artist": "", "year": null}]}
        """)
        XCTAssertEqual(answer.status, .choose)
        XCTAssertEqual(answer.choices.map(\.detail), ["Band · 1988", ""])
        for (raw, status) in [("none", AlbumInfoAnswer.Status.none), ("not_found", .notFound)] {
            let answer = try decode("""
            {"album_id": 4, "status": "\(raw)", "info": null, "choices": [], "needs_lookup": true, "credits_pending": false}
            """)
            XCTAssertEqual(answer.status, status)
        }
    }

    func testDatesAreAsPreciseAsTheSource() {
        XCTAssertEqual(AlbumInfo.dateText("1988", locale: british), "1988")
        XCTAssertEqual(AlbumInfo.dateText("1988-05", locale: british), "May 1988")
        XCTAssertEqual(AlbumInfo.dateText("1988-05-01", locale: british), "1 May 1988")
        XCTAssertEqual(AlbumInfo.dateText("1988-02-31", locale: british), "1988")
        XCTAssertNil(AlbumInfo.dateText("", locale: british))
        XCTAssertNil(AlbumInfo.dateText("????-05", locale: british))
    }

    func testNarrowWindowsTakeTurns() {
        XCTAssertFalse(ListeningRoomLayout.showsSideBySide(width: 699))
        XCTAssertTrue(ListeningRoomLayout.showsSideBySide(width: 700))
    }
}
