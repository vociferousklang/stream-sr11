import Foundation

/// Finds out whether a newer Stream SR11 has been published on GitHub.
///
/// This only reads the public "latest release" record. It never downloads or
/// installs anything: the person is sent to the release page and installs the
/// new version by hand, so nothing the app keeps (library, favourites,
/// history, covers, settings) is involved.
public enum UpdateCheck {
    public static let latestReleaseURL = URL(
        string: "https://api.github.com/repos/vociferousklang/stream-sr11/releases/latest"
    )!
    public static let releasesPageURL = URL(
        string: "https://github.com/vociferousklang/stream-sr11/releases"
    )!
    /// The one setting this feature keeps; on unless the person turns it off.
    public static let checkAtLaunchKey = "updates.checkAtLaunch"

    public struct Release: Equatable, Sendable {
        public let version: String
        public let page: URL
    }

    public enum Outcome: Equatable, Sendable {
        case newer(Release)
        case upToDate(latest: String)
    }

    public enum Failure: Error, Equatable {
        case unreadable
        case network(String)
    }

    /// Reads GitHub's answer. Only a release page on the project's own
    /// GitHub address is accepted as a link to open.
    public static func parse(_ data: Data) throws -> Release {
        struct Payload: Decodable {
            let tag_name: String
            let html_url: String
            let draft: Bool?
            let prerelease: Bool?
        }
        guard let payload = try? JSONDecoder().decode(Payload.self, from: data),
              payload.draft != true, payload.prerelease != true,
              let version = normalisedVersion(payload.tag_name),
              let page = URL(string: payload.html_url),
              page.scheme == "https", page.host == "github.com",
              page.path.hasPrefix("/vociferousklang/stream-sr11/releases/")
        else { throw Failure.unreadable }
        return Release(version: version, page: page)
    }

    /// "v0.3.10" -> "0.3.10". Nil unless it is plain numbers and dots.
    public static func normalisedVersion(_ text: String) -> String? {
        var value = text.trimmingCharacters(in: .whitespaces)
        if value.hasPrefix("v") || value.hasPrefix("V") { value.removeFirst() }
        let parts = value.split(separator: ".", omittingEmptySubsequences: false)
        guard !parts.isEmpty, parts.count <= 4,
              parts.allSatisfy({ !$0.isEmpty && $0.allSatisfy(\.isASCII) && Int($0) != nil })
        else { return nil }
        return value
    }

    /// Compares number by number, so 0.3.10 is newer than 0.3.9.
    public static func isNewer(_ candidate: String, than current: String) -> Bool {
        guard let a = normalisedVersion(candidate), let b = normalisedVersion(current) else {
            return false
        }
        let left = a.split(separator: ".").map { Int($0)! }
        let right = b.split(separator: ".").map { Int($0)! }
        for index in 0..<max(left.count, right.count) {
            let x = index < left.count ? left[index] : 0
            let y = index < right.count ? right[index] : 0
            if x != y { return x > y }
        }
        return false
    }

    public static func outcome(latest: Release, current: String) -> Outcome {
        isNewer(latest.version, than: current) ? .newer(latest) : .upToDate(latest: latest.version)
    }

    /// One request to GitHub. The request names the app and its version, as
    /// GitHub asks; nothing else about the Mac or the library is sent.
    public static func fetch(current: String,
                             session: URLSession = .shared) async throws -> Outcome {
        var request = URLRequest(url: latestReleaseURL, timeoutInterval: 15)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("StreamSR11/\(current)", forHTTPHeaderField: "User-Agent")
        request.httpShouldHandleCookies = false
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw Failure.network(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            throw Failure.network("GitHub answered with status \(code).")
        }
        return outcome(latest: try parse(data), current: current)
    }
}
