import SwiftUI
import StreamSR11Core

/// Settings › Appearance: colour scheme, mode and glass.
struct AppearanceSettingsView: View {
    @EnvironmentObject private var model: AppModel
    @AppStorage(AppearanceKeys.scheme) private var schemeName = AppearanceScheme.default.rawValue
    @AppStorage(AppearanceKeys.glass) private var glassLevel = SchemePalette.defaultGlassLevel
    @AppStorage(AppearanceKeys.mode) private var modeName = AppearanceMode.default.rawValue
    @AppStorage(MiniPlayerKeys.showMenuBar) private var showMenuBar = true
    @AppStorage(MiniPlayerKeys.keepOnTop) private var keepOnTop = true
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    private var selected: AppearanceScheme {
        AppearanceScheme(rawValue: schemeName) ?? .default
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Colour scheme")
                    .font(.headline)
                HStack(alignment: .top, spacing: 14) {
                    ForEach(AppearanceScheme.allCases) { scheme in
                        SchemeTile(
                            palette: palette(for: scheme),
                            isSelected: scheme == selected,
                        ) {
                            schemeName = scheme.rawValue
                        }
                    }
                }
                Text("Album Art takes its colours from what’s playing. The others use fixed colours.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Divider()

            Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 16, verticalSpacing: 14) {
                GridRow {
                    Text("Mode:")
                        .gridColumnAlignment(.trailing)
                    Picker("Mode", selection: $modeName) {
                        ForEach(AppearanceMode.allCases) { mode in
                            Text(mode.displayName).tag(mode.rawValue)
                        }
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .fixedSize()
                    .help("Light or dark for the library, sheets and Settings. Automatic follows System Settings.")
                }
                GridRow {
                    Text("Glass:")
                    HStack(spacing: 10) {
                        Text("Clear").font(.caption).foregroundStyle(.secondary)
                        Slider(value: $glassLevel, in: 0...1)
                            .frame(width: 200)
                            .disabled(reduceTransparency)
                            .accessibilityLabel("Glass")
                            .accessibilityValue(glassLevel < 0.5 ? "Clear" : "Frosted")
                        Text("Frosted").font(.caption).foregroundStyle(.secondary)
                        Button("Default") {
                            glassLevel = SchemePalette.defaultGlassLevel
                        }
                        .buttonStyle(.link)
                        .font(.caption)
                        .disabled(glassLevel == SchemePalette.defaultGlassLevel)
                    }
                }
                GridRow {
                    Text("Menu bar:")
                    Toggle("Show Stream SR11 in the menu bar", isOn: $showMenuBar)
                }
                GridRow {
                    Text("Mini player:")
                    VStack(alignment: .leading, spacing: 4) {
                        Toggle("Keep on top of other windows", isOn: $keepOnTop)
                        Text("Open it from Window › Mini Player (⇧⌘M) or the menu bar.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                statusNote
                if reduceTransparency {
                    Label("Reduce transparency is on in System Settings, so glass is shown as solid colour in every scheme.",
                          systemImage: "circle.lefthalf.filled")
                } else {
                    Text("When Reduce transparency is on in System Settings › Accessibility › Display, glass becomes solid in every scheme.")
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .padding(24)
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private var statusNote: some View {
        let status = palette(for: selected).status
        return (Text("Status colours stay the same in every scheme: ")
            + Text("yellow").foregroundColor(Color(status.unconfirmed)).bold()
            + Text(" for an unconfirmed command, ")
            + Text("orange").foregroundColor(Color(status.detached)).bold()
            + Text(" for Detached, ")
            + Text("grey").foregroundColor(Color(status.offline)).bold()
            + Text(" for Offline. Each also shows an icon and a word."))
    }

    private func palette(for scheme: AppearanceScheme) -> SchemePalette {
        SchemePalette.make(
            scheme,
            artwork: model.nowPlayingArtworkColour,
            glassLevel: glassLevel,
            reduceTransparency: reduceTransparency,
        )
    }
}

/// A small preview of a scheme: background, glows, cover, two text lines
/// and a glass transport capsule.
private struct SchemeTile: View {
    let palette: SchemePalette
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 8) {
                preview
                    .frame(width: 112, height: 78)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .strokeBorder(isSelected ? Color.accentColor : Color.primary.opacity(0.15),
                                          lineWidth: isSelected ? 3 : 1)
                    )
                Text(palette.scheme.displayName)
                    .font(.caption)
                    .fontWeight(isSelected ? .semibold : .regular)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(palette.scheme.displayName)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }

    private var preview: some View {
        ZStack(alignment: .topLeading) {
            Color(palette.background)
            Circle()
                .fill(Color(palette.glow1))
                .frame(width: 80, height: 80)
                .blur(radius: 18)
                .opacity(palette.glow1Opacity)
                .offset(x: -10, y: -14)
            Circle()
                .fill(Color(palette.glow2))
                .frame(width: 70, height: 70)
                .blur(radius: 18)
                .opacity(palette.glow2Opacity)
                .offset(x: 58, y: 26)
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(Color(palette.glow1.mixed(with: palette.background, amount: 0.2)))
                .frame(width: 30, height: 30)
                .offset(x: 10, y: 12)
            Capsule()
                .fill(Color(palette.text))
                .frame(width: 46, height: 5)
                .offset(x: 48, y: 16)
            Capsule()
                .fill(Color(palette.text).opacity(0.55))
                .frame(width: 30, height: 4)
                .offset(x: 48, y: 27)
            Capsule()
                .fill(Color(palette.glass))
                .overlay(Capsule().strokeBorder(Color(palette.edge), lineWidth: 1))
                .frame(width: 88, height: 16)
                .offset(x: 12, y: 52)
        }
        .frame(width: 112, height: 78, alignment: .topLeading)
    }
}
