import Foundation

/// Decorative artwork, independent of playback, file paths and database IDs.
public struct WaveformCover: Equatable, Sendable {
    public let palette: Int
    public let playhead: Double
    public let levels: [Double]

    public init(title: String, artist: String?) {
        // Swift's Hasher is randomised on each launch. Hash canonical metadata
        // instead so a rescan or a different window keeps the same cover.
        let key = [title, artist ?? ""].map {
            $0.trimmingCharacters(in: .whitespacesAndNewlines)
                .lowercased().precomposedStringWithCanonicalMapping
        }.joined(separator: "\u{0}")
        var seed = key.utf8.reduce(UInt64(14695981039346656037)) {
            ($0 ^ UInt64($1)) &* 1099511628211
        }
        func sample() -> Double {
            seed &+= 0x9e3779b97f4a7c15
            var n = seed
            n = (n ^ (n >> 30)) &* 0xbf58476d1ce4e5b9
            n = (n ^ (n >> 27)) &* 0x94d049bb133111eb
            return Double((n ^ (n >> 31)) >> 11) / 9007199254740992
        }
        palette = Int(((seed >> 18) ^ (seed >> 20)) % 12)
        playhead = (9.5 + floor(sample() * 12)) / 29
        let first = 0.20 + sample() * 0.24
        let second = 0.53 + sample() * 0.24
        let balance = sample()
        let phase = sample() * 2 * Double.pi
        let wave: [Double] = (0..<30).map { i in
            let x = Double(i) / 29
            func peak(_ center: Double) -> Double {
                let d = (x - center) / 0.16
                return exp(-d * d)
            }
            let envelope = 0.29 + (0.35 + balance * 0.36) * peak(first)
                + (0.71 - balance * 0.36) * peak(second)
            return envelope * (0.76 + 0.24 * sample()) + 0.045 * sin(21 * x + phase)
        }
        let maximum = wave.max() ?? 1
        levels = wave.map { $0 / maximum }
    }
}
