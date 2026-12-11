import AppKit
import SwiftUI
import StreamSR11Core

/// The menu bar item's panel: connection, the current
/// track, transport, the state prompt and window shortcuts. Uses system
/// materials so it matches other menu bar panels.
struct MenuBarContent: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.schemePalette) private var palette

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            connectionRow
            trackRow
            MiniTransport(glass: false)
                .frame(maxWidth: .infinity)
            if let status = model.listeningStatus, let message = status.promptMessage {
                StatusPromptCard(status: status, message: message) { action in
                    perform(action)
                }
            }
            Divider()
            VStack(alignment: .leading, spacing: 2) {
                MenuRowButton(title: "Open Stream SR11") {
                    showMainWindow(openWindow: openWindow)
                }
                MenuRowButton(title: "Show Mini Player") {
                    NSApp.activate(ignoringOtherApps: true)
                    openWindow(id: StreamSR11WindowID.miniPlayer)
                }
                if model.connectionState.isConnected {
                    MenuRowButton(title: "Disconnect from SR11…", secondary: true) {
                        confirmDisconnect()
                    }
                }
                Divider().padding(.vertical, 2)
                MenuRowButton(title: "Quit Stream SR11") {
                    NSApp.terminate(nil)
                }
            }
        }
        .padding(14)
        .frame(width: 320)
    }

    private var connectionRow: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(Color(dotColour))
                .frame(width: 8, height: 8)
            Text("FiiO SR11").bold()
            Spacer()
            Text(model.connectionState.label)
                .foregroundStyle(.themeSecondary)
        }
        .font(.system(size: 12))
        .accessibilityElement(children: .combine)
    }

    private var dotColour: RGBA {
        let status = palette.status
        switch model.connectionState {
        case .connected:
            return model.playbackUncertain ? status.unconfirmed : status.confirmed
        case .error:
            return status.unconfirmed
        default:
            return status.offline
        }
    }

    private var trackRow: some View {
        HStack(spacing: 12) {
            Group {
                if let albumID = model.nowPlayingAlbumID {
                    ArtworkImage(albumID: albumID, name: model.nowPlayingAlbum, cornerRadius: 6)
                } else {
                    ArtworkPlaceholder(name: model.nowPlayingTitle)
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
            }
            .frame(width: 56, height: 56)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(model.nowPlayingTitle)
                        .font(.system(size: 13, weight: .semibold))
                        .lineLimit(1)
                    Spacer(minLength: 0)
                    if let status = model.listeningStatus {
                        StatusChip(status: status)
                    }
                }
                if model.nowPlaying?.trackId != nil {
                    Text("\(model.nowPlayingArtist) — \(model.nowPlayingAlbum)")
                        .font(.system(size: 11))
                        .foregroundStyle(.themeSecondary)
                        .lineLimit(1)
                }
                ListeningProgressView(progress: model.playbackProgress)
            }
        }
    }

    private func perform(_ action: ListeningPromptAction) {
        switch action {
        case .resolve:
            showMainWindow(openWindow: openWindow)
            // Give a newly opened window a moment to start observing.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                NotificationCenter.default.post(name: .streamSR11ShowResolve, object: nil)
            }
        case .playQueue:
            Task { await model.queuePlay() }
        case .connect:
            model.connectOrRestart()
        }
    }

    /// Same question as the toolbar's Disconnect.
    private func confirmDisconnect() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Disconnect from the SR11?"
        alert.informativeText = "Stream SR11 stops following playback. Music already playing on the SR11 carries on."
        alert.addButton(withTitle: "Disconnect")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            Task { await model.disconnect() }
        }
    }
}

/// A full-width, menu-like row button.
private struct MenuRowButton: View {
    let title: String
    var secondary = false
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
                .background(
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(hovering ? AnyShapeStyle(.themeAccent) : AnyShapeStyle(.clear))
                )
                .foregroundStyle(hovering ? AnyShapeStyle(.themeOnAccent)
                    : secondary ? AnyShapeStyle(.themeSecondary) : AnyShapeStyle(.primary))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}
