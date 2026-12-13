import XCTest
@testable import StreamSR11Core

final class UpdateCheckTests: XCTestCase {
    private func payload(tag: String = "v0.3.5",
                         url: String = "https://github.com/vociferousklang/stream-sr11/releases/tag/v0.3.5",
                         prerelease: Bool = false) -> Data {
        """
        {"tag_name":"\(tag)","html_url":"\(url)","draft":false,"prerelease":\(prerelease),"assets":[]}
        """.data(using: .utf8)!
    }

    func testComparesNumberByNumber() {
        XCTAssertTrue(UpdateCheck.isNewer("0.3.5", than: "0.3.4"))
        XCTAssertTrue(UpdateCheck.isNewer("v0.3.10", than: "0.3.9"))
        XCTAssertTrue(UpdateCheck.isNewer("1.0", than: "0.9.9"))
        XCTAssertFalse(UpdateCheck.isNewer("0.3.4", than: "0.3.4"))
        XCTAssertFalse(UpdateCheck.isNewer("0.3.4.0", than: "0.3.4"))
        XCTAssertFalse(UpdateCheck.isNewer("0.3.3", than: "0.3.4"))
        XCTAssertFalse(UpdateCheck.isNewer("0.4.0-beta", than: "0.3.4"))
        XCTAssertFalse(UpdateCheck.isNewer("", than: "0.3.4"))
    }

    func testReadsGitHubAnswer() throws {
        let release = try UpdateCheck.parse(payload())
        XCTAssertEqual(release.version, "0.3.5")
        XCTAssertEqual(UpdateCheck.outcome(latest: release, current: "0.3.4"), .newer(release))
        XCTAssertEqual(UpdateCheck.outcome(latest: release, current: "0.3.5"), .upToDate(latest: "0.3.5"))
    }

    func testRejectsLinksOutsideTheProjectAndOddAnswers() {
        for data in [
            payload(url: "https://example.com/vociferousklang/stream-sr11/releases/tag/v0.3.5"),
            payload(url: "http://github.com/vociferousklang/stream-sr11/releases/tag/v0.3.5"),
            payload(url: "https://github.com/someone-else/stream-sr11/releases/tag/v0.3.5"),
            payload(tag: "nightly"),
            payload(prerelease: true),
            Data("not json".utf8),
        ] {
            XCTAssertThrowsError(try UpdateCheck.parse(data))
        }
    }
}
