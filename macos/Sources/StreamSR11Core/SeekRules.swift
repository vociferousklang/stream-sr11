import Foundation

/// Where a dropped progress bar may send the SR11. The SR11 accepts
/// an absolute position in milliseconds; these limits keep requests away from
/// cases that have not been observed on the device.
public enum SeekRules {
    /// A drop closer to the end than this lands here instead, so the song
    /// cannot change before the SR11 has confirmed the position.
    public static let endMarginMs = 5_000
    /// Shorter moves are treated as accidental clicks.
    public static let minimumMoveMs = 2_000

    public static func clamp(_ milliseconds: Int, durationMs: Int) -> Int {
        max(0, min(milliseconds, durationMs - endMarginMs))
    }

    public static func position(fraction: Double, durationMs: Int) -> Int {
        guard fraction.isFinite, durationMs > 0 else { return 0 }
        let bounded = min(max(fraction, 0), 1)
        return clamp(Int(bounded * Double(durationMs)), durationMs: durationMs)
    }

    public static func isWorthSending(from current: Int?, to target: Int) -> Bool {
        guard let current else { return true }
        return abs(target - current) >= minimumMoveMs
    }

    /// The position after a skip, or nil when the end margin leaves no room.
    public static func skip(from current: Int, by delta: Int,
                            durationMs: Int) -> Int? {
        let target = clamp(current + delta, durationMs: durationMs)
        if delta > 0 && target <= current { return nil }
        return target
    }
}
