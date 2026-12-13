import CoreGraphics
import CoreImage
import Foundation

// Colour schemes for the Listening Room redesign. The palettes
// follow the approved design canvas, with the subtle glow and glass levels
// of its latest revision. Status colours are deliberately not themed.

/// A colour as plain sRGB components, so palettes stay testable without UI
/// frameworks.
public struct RGBA: Equatable, Sendable {
    public var red: Double
    public var green: Double
    public var blue: Double
    public var alpha: Double

    public init(_ red: Double, _ green: Double, _ blue: Double, _ alpha: Double = 1) {
        self.red = red
        self.green = green
        self.blue = blue
        self.alpha = alpha
    }

    /// `0xRRGGBB` with an optional alpha.
    public init(hex: UInt32, alpha: Double = 1) {
        self.init(
            Double((hex >> 16) & 0xff) / 255,
            Double((hex >> 8) & 0xff) / 255,
            Double(hex & 0xff) / 255,
            alpha
        )
    }

    public func withAlpha(_ alpha: Double) -> RGBA {
        RGBA(red, green, blue, alpha)
    }

    /// Linear mix towards `other` by `amount` (0 keeps self, 1 gives other).
    public func mixed(with other: RGBA, amount: Double) -> RGBA {
        let t = min(max(amount, 0), 1)
        return RGBA(
            red + (other.red - red) * t,
            green + (other.green - green) * t,
            blue + (other.blue - blue) * t,
            alpha + (other.alpha - alpha) * t
        )
    }

    /// WCAG relative luminance of the opaque colour.
    public var relativeLuminance: Double {
        func channel(_ c: Double) -> Double {
            c <= 0.03928 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)
    }

    /// This colour laid over an opaque one, using its alpha.
    public func composited(over bottom: RGBA) -> RGBA {
        RGBA(red * alpha + bottom.red * (1 - alpha),
             green * alpha + bottom.green * (1 - alpha),
             blue * alpha + bottom.blue * (1 - alpha))
    }

    /// WCAG contrast ratio between two opaque colours.
    public func contrastRatio(with other: RGBA) -> Double {
        let a = relativeLuminance
        let b = other.relativeLuminance
        return (max(a, b) + 0.05) / (min(a, b) + 0.05)
    }
}

public enum AppearanceScheme: String, CaseIterable, Identifiable, Sendable {
    case albumArt
    case neonFrost
    case graphite
    case valve
    case daylight

    public static let `default`: AppearanceScheme = .albumArt

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .albumArt: return "Album Art"
        case .neonFrost: return "Neon Frost"
        case .graphite: return "Graphite"
        case .valve: return "Valve"
        case .daylight: return "Daylight"
        }
    }

    public var isDark: Bool { self != .daylight }
}

/// Status colours: never themed, always paired with an icon and a word.
/// Daylight uses darker shades so they keep their contrast on light glass.
public struct StatusPalette: Equatable, Sendable {
    public let confirmed: RGBA
    public let unconfirmed: RGBA
    public let detached: RGBA
    public let offline: RGBA

    public static let dark = StatusPalette(
        confirmed: RGBA(hex: 0x30d158),
        unconfirmed: RGBA(hex: 0xffd60a),
        detached: RGBA(hex: 0xff9f0a),
        offline: RGBA(hex: 0xd1d1d6)
    )

    public static let light = StatusPalette(
        confirmed: RGBA(hex: 0x1f7a35),
        unconfirmed: RGBA(hex: 0x7a5a00),
        detached: RGBA(hex: 0xa34700),
        offline: RGBA(hex: 0x48484a)
    )
}

public struct SchemePalette: Equatable, Sendable {
    public var scheme: AppearanceScheme
    public var background: RGBA
    public var glow1: RGBA
    public var glow2: RGBA
    public var glow1Opacity: Double
    public var glow2Opacity: Double
    public var text: RGBA
    public var secondaryText: RGBA
    /// Frosted panel fill; its alpha scales with the Glass setting.
    public var glass: RGBA
    public var edge: RGBA
    public var progressTrack: RGBA
    public var progressFill: RGBA
    public var accent: RGBA
    public var onAccent: RGBA
    /// Opaque fill used instead of glass when transparency is reduced.
    public var solid: RGBA
    public var solidEdge: RGBA
    /// Soft coloured edge glow (Neon Frost and Valve only); nil for none.
    public var edgeGlow: RGBA?
    /// Whether the window shows a blurred artwork backdrop.
    public var usesArtworkBackdrop: Bool
    public var status: StatusPalette
    public var reducesTransparency: Bool

    public var isDark: Bool { scheme.isDark }

    /// WCAG AA for normal text.
    public static let minimumTextContrast = 4.5

    /// Composite the fill over the viewport. Accessibility mode uses the
    /// opaque palette instead, including for the currently playing row.
    public var usesFrost: Bool { !reducesTransparency }

    public var surfaceFill: RGBA {
        guard usesFrost else { return panelColour }
        let opacity = 0.12 + 2 * glass.alpha
        switch scheme {
        case .albumArt: return RGBA(hex: 0x393840, alpha: opacity)
        case .neonFrost: return RGBA(hex: 0x363750, alpha: opacity)
        case .graphite: return RGBA(hex: 0x404148, alpha: opacity)
        case .valve: return RGBA(hex: 0x533324, alpha: opacity)
        case .daylight: return glass
        }
    }

    public var playingFill: RGBA {
        guard usesFrost else { return highlight }
        let tint = scheme == .neonFrost ? progressFill : accent
        return tint.withAlpha(scheme == .neonFrost ? 0.11 : 0.08)
    }

    public var frostStops: [RGBA] {
        guard usesFrost else { return [background, background] }
        switch scheme {
        case .albumArt:
            let base = RGBA(hex: 0x101015)
            return [background.mixed(with: base, amount: 0.22), base,
                    background.mixed(with: RGBA(hex: 0x282333), amount: 0.65)]
        case .neonFrost: return [0x392156, 0x111329, 0x10394a].map { RGBA(hex: $0) }
        case .graphite: return [0x32343a, 0x131416, 0x242830].map { RGBA(hex: $0) }
        case .valve: return [0x532b16, 0x1f140c, 0x401b13].map { RGBA(hex: $0) }
        case .daylight: return [0xefeafa, 0xf9f8fc, 0xffecdf].map { RGBA(hex: $0) }
        }
    }

    /// The glass colour laid over the window ground.
    public var panelColour: RGBA { glass.composited(over: background) }

    /// Opaque highlight for flat surfaces and reduced transparency.
    public var highlight: RGBA { panelColour.mixed(with: accent, amount: 0.12) }

    /// The lowest contrast of the secondary text and the status colours on
    /// the glass panel.
    public var minimumPanelContrast: Double {
        let panel = panelColour
        return [secondaryText, status.confirmed, status.unconfirmed, status.detached, status.offline]
            .map { $0.composited(over: panel).contrastRatio(with: panel) }
            .min() ?? 0
    }

    /// The default Glass setting: subtle, as in the latest canvas revision.
    public static let defaultGlassLevel: Double = 0.35

    /// The palette for `scheme`.
    ///
    /// - Parameters:
    ///   - artwork: the average colour of the current cover; Album Art takes
    ///     its tint from it and falls back to the canvas purple without one.
    ///   - glassLevel: 0 (clearest) to 1 (most frosted).
    ///   - reduceTransparency: the system accessibility setting. Glass
    ///     becomes the opaque solid fill and glows are removed.
    public static func make(
        _ scheme: AppearanceScheme,
        artwork: RGBA? = nil,
        glassLevel: Double = defaultGlassLevel,
        reduceTransparency: Bool = false
    ) -> SchemePalette {
        var palette = base(scheme, artwork: artwork)
        let level = min(max(glassLevel, 0), 1)
        // Glass alpha runs from the canvas's subtle value up to a frosted one.
        let subtle = palette.glass.alpha
        let frosted = scheme == .daylight ? 0.85 : 0.24
        palette.glass = palette.glass.withAlpha(subtle + (frosted - subtle) * level)
        // Frosting lightens dark glass; stop before the secondary text or a
        // status colour drops below 4.5:1 on it.
        while palette.glass.alpha > 0.02,
              palette.minimumPanelContrast < Self.minimumTextContrast {
            palette.glass = palette.glass.withAlpha(palette.glass.alpha - 0.005)
        }
        if reduceTransparency {
            palette.reducesTransparency = true
            palette.glass = palette.solid
            palette.edge = palette.solidEdge
            palette.glow1Opacity = 0
            palette.glow2Opacity = 0
            palette.edgeGlow = nil
            palette.usesArtworkBackdrop = false
        }
        return palette
    }

    private static func base(_ scheme: AppearanceScheme, artwork: RGBA?) -> SchemePalette {
        let white = RGBA(1, 1, 1)
        switch scheme {
        case .albumArt:
            let art = (artwork ?? RGBA(hex: 0x5b4a8a)).withAlpha(1)
            // Keep the window dark enough that white text always passes.
            let background = darkTint(from: art)
            return SchemePalette(
                scheme: scheme,
                background: background,
                glow1: art,
                glow2: art.mixed(with: RGBA(hex: 0x8a3d6b), amount: 0.5),
                glow1Opacity: 0.59, glow2Opacity: 0.39,
                text: white, secondaryText: white.withAlpha(0.72),
                glass: white.withAlpha(0.11), edge: white.withAlpha(0.14),
                progressTrack: white.withAlpha(0.2), progressFill: white.withAlpha(0.85),
                accent: RGBA(hex: 0x0a84ff), onAccent: white,
                solid: background, solidEdge: background.mixed(with: white, amount: 0.18),
                edgeGlow: nil, usesArtworkBackdrop: true,
                status: .dark, reducesTransparency: false
            )
        case .neonFrost:
            return SchemePalette(
                scheme: scheme,
                background: RGBA(hex: 0x07070f),
                glow1: RGBA(hex: 0xff2bd6), glow2: RGBA(hex: 0x21e6ff),
                glow1Opacity: 0.39, glow2Opacity: 0.35,
                text: RGBA(hex: 0xf4f0ff), secondaryText: RGBA(hex: 0xe6e1ff, alpha: 0.72),
                glass: white.withAlpha(0.10), edge: RGBA(hex: 0x21e6ff, alpha: 0.25),
                progressTrack: white.withAlpha(0.14), progressFill: RGBA(hex: 0x21e6ff),
                accent: RGBA(hex: 0xc6aaff), onAccent: RGBA(hex: 0x111329),
                solid: RGBA(hex: 0x14121f), solidEdge: RGBA(hex: 0x21e6ff),
                edgeGlow: RGBA(hex: 0xff2bd6, alpha: 0.14), usesArtworkBackdrop: false,
                status: .dark, reducesTransparency: false
            )
        case .graphite:
            return SchemePalette(
                scheme: scheme,
                background: RGBA(hex: 0x1c1c1e),
                glow1: RGBA(hex: 0x3a3a3c), glow2: RGBA(hex: 0x2c2c2e),
                glow1Opacity: 0.49, glow2Opacity: 0.35,
                text: RGBA(hex: 0xf5f5f7), secondaryText: RGBA(hex: 0xaeaeb2),
                glass: white.withAlpha(0.11), edge: white.withAlpha(0.12),
                progressTrack: RGBA(hex: 0x3a3a3c), progressFill: RGBA(hex: 0xaeaeb2),
                accent: RGBA(hex: 0x0a84ff), onAccent: white,
                solid: RGBA(hex: 0x2c2c2e), solidEdge: RGBA(hex: 0x3a3a3c),
                edgeGlow: nil, usesArtworkBackdrop: false,
                status: .dark, reducesTransparency: false
            )
        case .valve:
            return SchemePalette(
                scheme: scheme,
                background: RGBA(hex: 0x1f140c),
                glow1: RGBA(hex: 0xd9822b), glow2: RGBA(hex: 0x7a2e12),
                glow1Opacity: 0.42, glow2Opacity: 0.49,
                text: RGBA(hex: 0xffe9cc), secondaryText: RGBA(hex: 0xffe1be, alpha: 0.72),
                glass: RGBA(hex: 0xffc88c, alpha: 0.10), edge: RGBA(hex: 0xffaa5a, alpha: 0.3),
                progressTrack: RGBA(hex: 0xffdcb4, alpha: 0.18), progressFill: RGBA(hex: 0xffb35c),
                accent: RGBA(hex: 0xe8892f), onAccent: RGBA(hex: 0x1f140c),
                solid: RGBA(hex: 0x2a1c11), solidEdge: RGBA(hex: 0x5a3a1e),
                edgeGlow: RGBA(hex: 0xffb35c, alpha: 0.3), usesArtworkBackdrop: false,
                status: .dark, reducesTransparency: false
            )
        case .daylight:
            return SchemePalette(
                scheme: scheme,
                background: RGBA(hex: 0xf2f0f5),
                glow1: RGBA(hex: 0xc8b8ff), glow2: RGBA(hex: 0xffd1b8),
                glow1Opacity: 0.56, glow2Opacity: 0.56,
                text: RGBA(hex: 0x1d1d1f), secondaryText: RGBA(hex: 0x55555a),
                glass: white.withAlpha(0.7), edge: RGBA(0, 0, 0, 0.08),
                progressTrack: RGBA(0, 0, 0, 0.12), progressFill: RGBA(hex: 0x3a3a3c),
                accent: RGBA(hex: 0x007aff), onAccent: white,
                solid: white, solidEdge: RGBA(hex: 0xd6d6d9),
                edgeGlow: nil, usesArtworkBackdrop: false,
                status: .light, reducesTransparency: false
            )
        }
    }

    /// A dark window tint taken from the artwork colour. Darkens until white
    /// text reaches at least 7:1 and the secondary text and the fixed status
    /// colours at least 5:1, so any cover keeps everything readable.
    static func darkTint(from art: RGBA) -> RGBA {
        let black = RGBA(0.04, 0.03, 0.06)
        let white = RGBA(1, 1, 1)
        let others = [white.withAlpha(0.72), StatusPalette.dark.confirmed, StatusPalette.dark.unconfirmed,
                      StatusPalette.dark.detached, StatusPalette.dark.offline]
        func readable(_ ground: RGBA) -> Bool {
            ground.contrastRatio(with: white) >= 7
                // A margin over 4.5 leaves room for the glass on top.
                && others.allSatisfy { $0.composited(over: ground).contrastRatio(with: ground) >= 5 }
        }
        var amount = 0.55
        var tint = art.mixed(with: black, amount: amount)
        while !readable(tint), amount < 1 {
            amount = min(amount + 0.05, 1)
            tint = art.mixed(with: black, amount: amount)
        }
        return tint.withAlpha(1)
    }
}

/// The average colour of an image, using Core Image's built-in
/// `CIAreaAverage` filter (no dependency). Returns nil for an empty image.
public enum ArtworkColour {
    private static let context = CIContext(options: [.workingColorSpace: NSNull()])

    public static func average(of image: CGImage) -> RGBA? {
        guard image.width > 0, image.height > 0 else { return nil }
        let input = CIImage(cgImage: image)
        guard let filter = CIFilter(name: "CIAreaAverage") else { return nil }
        filter.setValue(input, forKey: kCIInputImageKey)
        filter.setValue(CIVector(cgRect: input.extent), forKey: kCIInputExtentKey)
        guard let output = filter.outputImage else { return nil }
        var pixel = [UInt8](repeating: 0, count: 4)
        context.render(
            output,
            toBitmap: &pixel,
            rowBytes: 4,
            bounds: CGRect(x: 0, y: 0, width: 1, height: 1),
            format: .RGBA8,
            colorSpace: nil
        )
        return RGBA(
            Double(pixel[0]) / 255,
            Double(pixel[1]) / 255,
            Double(pixel[2]) / 255
        )
    }
}
