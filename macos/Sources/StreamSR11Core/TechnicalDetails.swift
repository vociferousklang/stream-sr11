import Foundation

/// One labelled fact, such as "Sample rate" and "96 kHz".
public struct TechnicalFact: Equatable, Sendable {
    public let label: String
    public let value: String
}

extension TrackSummary {
    /// The SR11 has described this song while it played.
    public var hasTechnicalDetails: Bool {
        sampleRateHz != nil || bitDepth != nil || isDsd != nil
    }

    /// What is known about the song; unknown values are left out.
    public var technicalFacts: [TechnicalFact] {
        let values: [(String, String?)] = [
            ("Length", durationMs.map { StreamSR11Format.duration($0) }),
            ("Type", StreamSR11Format.audioType(self)),
            ("Bit depth", StreamSR11Format.bitDepth(bitDepth)),
            ("Sample rate", StreamSR11Format.sampleRate(sampleRateHz)),
            // The SR11 reports sample rate x bits x channels here, also for
            // compressed files, so it must not pass for the file's bitrate.
            ("Uncompressed bitrate", StreamSR11Format.bitrate(bitRateKbps)),
            ("Channels", StreamSR11Format.channels(channelCount)),
        ]
        return values.compactMap { label, value in
            value.map { TechnicalFact(label: label, value: $0) }
        }
    }
}

/// A short technical summary of an album, from the songs known so far.
public struct AlbumTechnicalSummary: Equatable, Sendable {
    public let trackCount: Int
    public let knownCount: Int
    public let facts: [TechnicalFact]

    public var isComplete: Bool { trackCount > 0 && knownCount == trackCount }

    public init(tracks: [TrackSummary]) {
        let known = tracks.filter(\.hasTechnicalDetails)
        trackCount = tracks.count
        knownCount = known.count
        var facts: [TechnicalFact] = []
        func add(_ label: String, _ value: String?) {
            if let value { facts.append(TechnicalFact(label: label, value: value)) }
        }
        add("Quality", Self.mix(known.map { StreamSR11Format.quality($0) }))
        add("Type", Self.mix(known.map { StreamSR11Format.audioType($0) }))
        add("Channels", Self.mix(known.map { StreamSR11Format.channels($0.channelCount) }))
        add("Uncompressed bitrate", Self.averageBitrate(known))
        let lengths = tracks.compactMap(\.durationMs)
        if !lengths.isEmpty {
            // A partial sum is never shown as the album's length.
            add(
                lengths.count == tracks.count ? "Total length" : "Length so far",
                StreamSR11Format.longDuration(lengths.reduce(0, +)),
            )
        }
        self.facts = facts
    }

    /// "24-bit / 96 kHz", or "24-bit / 96 kHz (10), DSD64 (2)" when mixed.
    private static func mix(_ values: [String?]) -> String? {
        var order: [String] = []
        var counts: [String: Int] = [:]
        for value in values.compactMap({ $0 }) {
            if counts[value] == nil { order.append(value) }
            counts[value, default: 0] += 1
        }
        if order.count < 2 { return order.first }
        let sorted = order.enumerated().sorted {
            (counts[$0.element]!, -$0.offset) > (counts[$1.element]!, -$1.offset)
        }
        return sorted.map { "\($0.element) (\(counts[$0.element]!))" }
            .joined(separator: ", ")
    }

    /// Longer songs count for more.
    private static func averageBitrate(_ tracks: [TrackSummary]) -> String? {
        var total = 0.0
        var length = 0.0
        for track in tracks {
            guard let rate = track.bitRateKbps, rate > 0,
                  let duration = track.durationMs, duration > 0 else { continue }
            total += Double(rate) * Double(duration)
            length += Double(duration)
        }
        guard length > 0 else { return nil }
        return StreamSR11Format.bitrate(Int((total / length).rounded()))
    }
}
