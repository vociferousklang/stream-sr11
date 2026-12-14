import SwiftUI
import StreamSR11Core

struct SidebarView: View {
    @Environment(\.schemePalette) private var palette
    var searchFocused: FocusState<Bool>.Binding

    @EnvironmentObject private var model: AppModel

    var body: some View {
        GeometryReader { size in
            VStack(spacing: 0) {
                LibrarySearchField(text: $model.searchText, focused: searchFocused)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                navigation
                    .frame(maxHeight: .infinity)
                    .clipped()
                footer(compact: size.size.height < 720)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .background {
            if palette.usesFrost {
                SidebarMaterial()
                    .overlay(Color(palette.background).opacity(0.74))
                    .overlay(PageBackdrop().opacity(0.48))
                    .overlay(Color(palette.glass).opacity(0.4))
                    .ignoresSafeArea()
                    .allowsHitTesting(false)
            } else {
                Color(palette.background)
            }
        }
    }

    private var navigation: some View {
        List(selection: $model.section) {
            row(.listeningRoom)
            row(.search)
            Section("Library") {
                ForEach(AppModel.Section.librarySections) { section in
                    row(section)
                }
            }
            Section("Playlists") {
                row(.playlists)
                ForEach(model.playlists ?? []) { playlist in
                    Button {
                        model.openPlaylist(playlist)
                    } label: {
                        Label {
                            Text(playlist.name)
                        } icon: {
                            Image(systemName: "music.note").foregroundStyle(.themeSecondary)
                        }
                            .lineLimit(1)
                            .foregroundStyle(.themeText)
                    }
                    .buttonStyle(.plain)
                    .padding(.leading, 12)
                    .help("\(playlist.name) · \(playlist.countText)")
                    .accessibilityLabel(playlist.name)
                    .accessibilityValue(playlist.countText)
                    .contextMenu { PlaylistEditMenu(playlist: playlist) }
                }
            }
            Section("Home Network") {
                row(.dlna)
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
    }

    private func row(_ section: AppModel.Section) -> some View {
        // Use an explicit pair on light glass so that the label stays
        // readable even when focus moves to search or the detail column.
        let lightSelection = !palette.isDark && model.section == section
        return Label {
            Text(section == .playlists ? "All Playlists" : section.title)
        } icon: {
            Image(systemName: section.icon)
                .foregroundStyle(lightSelection ? AnyShapeStyle(.white) : AnyShapeStyle(.themeSecondary))
        }
        .foregroundStyle(lightSelection ? AnyShapeStyle(.white) : AnyShapeStyle(.themeText))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            if lightSelection {
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .fill(Color(palette.accent.mixed(with: palette.text, amount: 0.32)))
                    .padding(.horizontal, -6)
                    .padding(.vertical, -4)
            }
        }
        .tag(section)
    }

    private func footer(compact: Bool) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Divider()
            if let stats = model.stats {
                Text("\(StreamSR11Format.count(stats.trackCount)) tracks")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                Text("\(StreamSR11Format.count(stats.albumCount)) albums · \(StreamSR11Format.count(stats.artistCount)) artists")
                    .font(.caption2)
                    .foregroundStyle(.themeTertiary)
                if !compact, let generation = stats.generation {
                    Text("Generation \(generation) · \(stats.storageLabel ?? "storage")")
                        .font(.caption2)
                        .foregroundStyle(.themeTertiary)
                }
            } else {
                Text("Offline library")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.bottom, 10)
        .padding(.top, 8)
    }
}

/// Use the system sidebar blur without changing the window's opacity.
private struct SidebarMaterial: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = .sidebar
        view.blendingMode = .behindWindow
        return view
    }

    func updateNSView(_ view: NSVisualEffectView, context: Context) {}
}
