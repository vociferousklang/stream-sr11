import Foundation

public enum StreamSR11Format {
    public static func duration(_ milliseconds: Int?) -> String {
        guard let milliseconds, milliseconds >= 0 else { return "—" }
        let totalSeconds = milliseconds / 1000
        let seconds = totalSeconds % 60
        let minutes = (totalSeconds / 60) % 60
        let hours = totalSeconds / 3600
        if hours > 0 {
            return String(format: "%d:%02d:%02d", hours, minutes, seconds)
        }
        return String(format: "%d:%02d", minutes, seconds)
    }

    public static func longDuration(_ milliseconds: Int?) -> String {
        guard let milliseconds, milliseconds >= 0 else { return "—" }
        let totalMinutes = milliseconds / 60_000
        if totalMinutes >= 60 {
            let hours = totalMinutes / 60
            let minutes = totalMinutes % 60
            return "\(hours) hr \(minutes) min"
        }
        return "\(totalMinutes) min"
    }

    public static func sampleRate(_ hertz: Int?) -> String? {
        guard let hertz, hertz > 0 else { return nil }
        if hertz >= 1_000_000 {
            return String(format: "%.1f MHz", Double(hertz) / 1_000_000)
        }
        if hertz % 1000 == 0 {
            return "\(hertz / 1000) kHz"
        }
        return String(format: "%.1f kHz", Double(hertz) / 1000)
    }

    public static func bitDepth(_ bits: Int?) -> String? {
        guard let bits, bits > 0 else { return nil }
        return "\(bits)-bit"
    }

    public static func quality(_ track: TrackSummary) -> String? {
        if track.isDsd == true {
            return dsdName(track.sampleRateHz)
        }
        let depth = bitDepth(track.bitDepth)
        let rate = sampleRate(track.sampleRateHz)
        switch (depth, rate) {
        case let (depth?, rate?):
            return "\(depth) / \(rate)"
        case let (depth?, nil):
            return depth
        case let (nil, rate?):
            return rate
        default:
            return nil
        }
    }

    /// "DSD64" when the reported rate is a standard DSD rate, else "DSD".
    static func dsdName(_ hertz: Int?) -> String {
        guard let hertz, hertz >= 2_822_400, hertz % 44_100 == 0 else {
            return "DSD"
        }
        let multiple = hertz / 44_100
        return [64, 128, 256, 512].contains(multiple) ? "DSD\(multiple)" : "DSD"
    }

    public static func audioType(_ track: TrackSummary) -> String? {
        track.isDsd.map { $0 ? "DSD" : "PCM" }
    }

    public static func channels(_ count: Int?) -> String? {
        guard let count, count > 0 else { return nil }
        switch count {
        case 1: return "Mono"
        case 2: return "Stereo"
        default: return "\(count) channels"
        }
    }

    public static func fileFormat(_ track: TrackSummary) -> String {
        if track.isDsd == true { return "DSD" }
        guard let format = track.fileFormat, !format.isEmpty else {
            return "—"
        }
        return format.trimmingCharacters(in: CharacterSet(charactersIn: "."))
            .uppercased()
    }

    public static func bitrate(_ kbps: Int?) -> String? {
        guard let kbps, kbps > 0 else { return nil }
        return "\(kbps) kbps"
    }

    public static func count(_ value: Int) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        return formatter.string(from: NSNumber(value: value)) ?? "\(value)"
    }

    public static func percent(_ value: Double) -> String {
        String(format: "%.1f%%", value)
    }

    public static func date(_ iso8601: String?) -> String? {
        guard let iso8601, !iso8601.isEmpty else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var date = formatter.date(from: iso8601)
        if date == nil {
            formatter.formatOptions = [.withInternetDateTime]
            date = formatter.date(from: iso8601)
        }
        guard let date else { return nil }
        let display = DateFormatter()
        display.dateStyle = .medium
        display.timeStyle = .short
        return display.string(from: date)
    }

    public static func initials(_ name: String) -> String {
        let words = name.split(whereSeparator: { $0.isWhitespace })
        let letters = words.prefix(2).compactMap { $0.first }
        if letters.isEmpty {
            return "♪"
        }
        return String(letters).uppercased()
    }
}
