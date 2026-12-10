import SwiftUI
import StreamSR11Core

// Bridges the colour-scheme model in StreamSR11Core into SwiftUI.

enum AppearanceKeys {
    static let scheme = "appearance.scheme"
    static let glass = "appearance.glass"
    static let mode = "appearance.mode"
}

extension Color {
    init(_ rgba: RGBA) {
        self.init(.sRGB, red: rgba.red, green: rgba.green, blue: rgba.blue, opacity: rgba.alpha)
    }
}

private struct SchemePaletteKey: EnvironmentKey {
    static let defaultValue = SchemePalette.make(.default)
}

extension EnvironmentValues {
    /// The resolved colour scheme for the current window.
    var schemePalette: SchemePalette {
        get { self[SchemePaletteKey.self] }
        set { self[SchemePaletteKey.self] = newValue }
    }
}

/// Resolves the chosen scheme, the Glass setting, the system Reduce
/// Transparency setting and the current cover colour into one palette.
struct AppearancePaletteModifier: ViewModifier {
    @EnvironmentObject private var model: AppModel
    @AppStorage(AppearanceKeys.scheme) private var schemeName = AppearanceScheme.default.rawValue
    @AppStorage(AppearanceKeys.glass) private var glassLevel = SchemePalette.defaultGlassLevel
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    func body(content: Content) -> some View {
        let scheme = AppearanceScheme(rawValue: schemeName) ?? .default
        content.environment(
            \.schemePalette,
            SchemePalette.make(
                scheme,
                artwork: model.nowPlayingArtworkColour,
                glassLevel: glassLevel,
                reduceTransparency: reduceTransparency
            )
        )
    }
}

/// Applies the Mode setting (Automatic, Dark, Light) to a window.
struct AppearanceModeModifier: ViewModifier {
    @AppStorage(AppearanceKeys.mode) private var modeName = AppearanceMode.default.rawValue

    func body(content: Content) -> some View {
        let mode = AppearanceMode(rawValue: modeName) ?? .default
        content.preferredColorScheme(mode.prefersDark.map { $0 ? .dark : .light })
    }
}

extension View {
    func appearancePalette() -> some View {
        modifier(AppearancePaletteModifier())
            .modifier(AppearanceModeModifier())
    }
}
