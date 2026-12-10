import XCTest
@testable import TonearmCore

/// Decoding of the artwork correction payloads and search terms.
final class ArtworkCorrectionTests: XCTestCase {
    private func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }

    private let lookupJSON = """
    {
      "album_id": 673,
      "album_name": "Alan Pike",
      "artwork_available": true,
      "artwork_source": "coverartarchive",
      "artwork_from_musicbrainz": true,
      "musicbrainz_release_id": "release-1",
      "musicbrainz_release_group_id": "group-1",
      "skip_lookup": false,
      "last_outcome": "review",
      "last_attempt_at": "2026-01-08T00:00:00+00:00",
      "rejected_count": 2,
      "search_title": "Alan Pike",
      "search_artist": "Alan Pike"
    }
    """

    func testAlbumLookupInfoDecoding() throws {
        let info = try decoder().decode(
            AlbumLookupInfo.self, from: Data(lookupJSON.utf8)
        )
        XCTAssertEqual(info.albumId, 673)
        XCTAssertTrue(info.artworkFromMusicbrainz)
        XCTAssertEqual(info.musicbrainzReleaseGroupId, "group-1")
        XCTAssertEqual(info.rejectedCount, 2)
        XCTAssertFalse(info.skipLookup)
    }

    func testRemoveArtworkResponseDecoding() throws {
        let json = """
        {"album_id": 673, "removed": true, "rejected_ids": 2,
         "lookup": \(lookupJSON)}
        """
        let response = try decoder().decode(
            RemoveArtworkResponse.self, from: Data(json.utf8)
        )
        XCTAssertTrue(response.removed)
        XCTAssertEqual(response.rejectedIds, 2)
        XCTAssertEqual(response.lookup.searchTitle, "Alan Pike")
    }

    func testJobResultsFromBulkRunDecode() throws {
        let json = """
        {
          "job_id": "enrich-1", "status": "finished",
          "progress": {"total": 2, "processed": 2, "found": 1, "ambiguous": 1,
                       "unavailable": 0, "failed": 0, "skipped": 0,
                       "current_album_id": null, "current_album_name": null,
                       "cancelled": false, "finished": true, "message": "done"},
          "results": [
            {"album_id": 1, "album_name": "Moanin'", "status": "accepted",
             "confidence": 0.93, "artwork_imported": true, "message": "ok"},
            {"album_id": 2, "album_name": "Alan Pike", "status": "review",
             "confidence": 0.8, "artwork_imported": false, "message": "check"}
          ],
          "error": null, "started_at": 1.0, "finished_at": 2.0
        }
        """
        let job = try decoder().decode(EnrichmentJob.self, from: Data(json.utf8))
        XCTAssertEqual(job.results.filter { $0.status == "review" }.map(\.albumName),
                       ["Alan Pike"])
    }

    func testCandidateCoverPreviewURL() throws {
        let json = """
        {"provider": "musicbrainz", "match_type": "release_group",
         "mbid": "group-1", "release_group_id": "group-1", "title": "T",
         "artist": "A", "year": null, "release_type": null, "country": null,
         "label": null, "track_count": null, "source_url": null,
         "artwork_url": null,
         "score": {"total": 0.8, "title": 1, "artist": 1, "track_count": 0.5,
                   "track_titles": 0, "durations": 0, "year": null,
                   "reasons": [], "warnings": []}}
        """
        let candidate = try decoder().decode(
            EnrichmentCandidate.self, from: Data(json.utf8)
        )
        XCTAssertEqual(
            candidate.coverPreviewURL?.absoluteString,
            "https://coverartarchive.org/release-group/group-1/front-250"
        )
        XCTAssertEqual(candidate.id, "musicbrainz:release_group:group-1")
    }

    func testAppleCandidateUsesItsOwnSmallCover() throws {
        let json = """
        {"provider": "itunes", "match_type": "album", "mbid": "1459438950",
         "release_group_id": null, "title": "Moanin'", "artist": "Abe Colley",
         "year": 1959, "release_type": "Album", "country": null, "label": null,
         "track_count": 7, "source_url": "https://music.apple.com/album/1",
         "artwork_url": "https://is1-ssl.mzstatic.com/image/thumb/a/1200x1200bb.jpg",
         "score": {"total": 0.8, "title": 1, "artist": 1, "track_count": 0.5,
                   "track_titles": 0, "durations": 0, "year": null,
                   "reasons": [], "warnings": []}}
        """
        let candidate = try decoder().decode(
            EnrichmentCandidate.self, from: Data(json.utf8)
        )
        XCTAssertTrue(candidate.isFromApple)
        XCTAssertEqual(
            candidate.coverPreviewURL?.absoluteString,
            "https://is1-ssl.mzstatic.com/image/thumb/a/250x250bb.jpg"
        )
    }

    func testLookupWithoutOnlineFlagFallsBackToMusicBrainzFlag() throws {
        let info = try decoder().decode(
            AlbumLookupInfo.self, from: Data(lookupJSON.utf8)
        )
        XCTAssertTrue(info.coverFoundOnline)
    }

    func testSearchTermsBodyOmitsBlankValues() {
        XCTAssertTrue(TonearmAPIClient.searchTermsBody(title: nil, artist: "  ").isEmpty)
        let body = TonearmAPIClient.searchTermsBody(
            title: " The Masterpieces ", artist: "Abe Colley"
        )
        XCTAssertEqual(body["title"] as? String, "The Masterpieces")
        XCTAssertEqual(body["artist"] as? String, "Abe Colley")
    }
}
