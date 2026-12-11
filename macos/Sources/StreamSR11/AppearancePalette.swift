import SwiftUI
import StreamSR11Core

// Bridges the colour-scheme model in StreamSR11Core into SwiftUI.

enum AppearanceKeys {
    static let scheme = "appearance.scheme"
    static let glass = "appearance.glass"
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

/// Dresses everything inside a window or sheet in the current palette: text,
/// accent and the light or dark look of standard controls. Custom colours use
/// the `ThemeStyle`s below, never a fixed system colour.
private struct SchemeLook: ViewModifier {
    @Environment(\.schemePalette) private var palette

    func body(content: Content) -> some View {
        content
            .foregroundStyle(.themeText)
            .tint(Color(palette.accent))
            .preferredColorScheme(palette.isDark ? .dark : .light)
    }
}

extension View {
    /// For each window's root view.
    func appearancePalette() -> some View {
        modifier(SchemeLook())
            .modifier(AppearancePaletteModifier())
    }

    /// For the root view of each sheet and popover: they keep the window's
    /// palette but start again with the system's text and background.
    func themedPresentation() -> some View {
        modifier(SchemeLook())
            .presentationBackground(.themeGround)
    }
}

/// Colours a window's title bar. It sits outside the view tree that carries
/// the palette, so it needs a plain colour and not a `ThemeStyle`.
private struct ThemedTitleBar: ViewModifier {
    @Environment(\.schemePalette) private var palette

    func body(content: Content) -> some View {
        content
            .toolbarBackground(Color(palette.background), for: .windowToolbar)
            .toolbarBackground(.visible, for: .windowToolbar)
    }
}

extension View {
    func themedTitleBar() -> some View { modifier(ThemedTitleBar()) }
}

/// macOS pop-up menus and spinners keep their old colour, such as white on
/// white, when the app goes from dark to light while they are on screen. This
/// makes a new one.
private struct RebuiltForLightOrDark: ViewModifier {
    @Environment(\.colorScheme) private var colorScheme

    func body(content: Content) -> some View {
        content.id(colorScheme)
    }
}

extension View {
    func rebuiltForLightOrDark() -> some View { modifier(RebuiltForLightOrDark()) }
}

/// A colour from the current scheme, usable wherever a shape style is. It is
/// looked up in the view it is used in, so it follows the scheme at once.
struct ThemeStyle: ShapeStyle {
    /// Text and symbols turn white on a selected row, as the Mac's own do.
    var isText = false
    let colour: @Sendable (SchemePalette) -> RGBA

    func resolve(in environment: EnvironmentValues) -> Color {
        if isText, environment.backgroundProminence == .increased { return .white }
        return Color(colour(environment.schemePalette))
    }
}

extension ShapeStyle where Self == ThemeStyle {
    /// The window behind everything.
    static var themeGround: ThemeStyle { ThemeStyle { $0.background } }
    /// Cards, lists and bars lying on the ground. Opaque.
    static var themePanel: ThemeStyle { ThemeStyle { $0.panelColour } }
    static var themeText: ThemeStyle { ThemeStyle(isText: true) { $0.text } }
    static var themeEdge: ThemeStyle { ThemeStyle { $0.edge } }
    static var themeAccent: ThemeStyle { ThemeStyle { $0.accent } }
    /// The accent for a symbol in a row that can be selected.
    static var themeAccentSymbol: ThemeStyle { ThemeStyle(isText: true) { $0.accent } }
    static var themeOnAccent: ThemeStyle { ThemeStyle { $0.onAccent } }
    static var themeSecondary: ThemeStyle { ThemeStyle(isText: true) { $0.secondaryText } }
    static var themeTertiary: ThemeStyle {
        ThemeStyle(isText: true) { $0.secondaryText.withAlpha($0.secondaryText.alpha * 0.85) }
    }
    /// The row that is playing, or the best match in a list.
    static var themeHighlight: ThemeStyle { ThemeStyle { $0.highlight } }
}
