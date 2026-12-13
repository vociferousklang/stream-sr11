import AppKit
import SwiftUI
import StreamSR11Core

// The mini player window and the menu bar item. Both use
// the same guarded model methods as the main window and show the same four
// states: confirmed, Detached (Play Queue), unconfirmed (Resolve…) and
// Offline (Connect).

enum MiniPlayerKeys {
    static let keepOnTop = "miniPlayer.keepOnTop"
    static let showMenuBar = "menuBar.show"
}

enum StreamSR11WindowID {
    static let main = "main"
    static let miniPlayer = "mini-player"
}

extension Notification.Name {
    /// Asks the main window to show the uncertainty resolution sheet.
    static let streamSR11ShowResolve = Notification.Name("StreamSR11ShowResolve")
}

extension AppModel {
    var listeningStatus: ListeningStatus? {
        ListeningStatus.resolve(
            connected: connectionState.isConnected,
            uncertain: playbackUncertain,
            queueDetached: queue?.deviceMovedOutsideQueue ?? false,
            hasTrack: nowPlaying?.trackId != nil,
        )
    }

    var canResolveUncertainty: Bool {
        !resolvableUncertainty.isEmpty || pendingCommitIntent != nil
    }

    /// Whether the prompt's action can run now. Resolve only opens the
    /// sheet; Play Queue and Connect use the usual guards.
    func isPromptActionEnabled(_ action: ListeningPromptAction) -> Bool {
        switch action {
        case .resolve:
            return !isResolvingUncertainty && !isPlaybackCommandInFlight
        case .playQueue:
            return !isQueueCommandInFlight && connectionState.isConnected
        case .connect:
            return canConnect
        }
    }

    /// Connect, or restart the backend first if it is not running.
    func connectOrRestart() {
        if isBackendReady {
            Task { await connect() }
        } else {
            restartBackend()
        }
    }
}

/// Brings the main window forward, opening one if none is open.
@MainActor
func showMainWindow(openWindow: OpenWindowAction) {
    NSApp.activate(ignoringOtherApps: true)
    if let window = NSApp.windows.first(where: {
        $0.identifier?.rawValue.hasPrefix(StreamSR11WindowID.main) == true && $0.canBecomeMain
    }) {
        window.makeKeyAndOrderFront(nil)
    } else {
        openWindow(id: StreamSR11WindowID.main)
    }
}

/// The compact player window: cover, status chip, progress, transport and
/// the prompt for the current state.
struct MiniPlayerView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var player: DlnaPlayerModel
    @Environment(\.schemePalette) private var palette
    @AppStorage(MiniPlayerKeys.keepOnTop) private var keepOnTop = true
    @State private var showResolveSheet = false

    static let width: CGFloat = 300

    /// A fixed height per layout (a window sized from content whose
    /// backdrop ignores the safe area can keep resizing itself).
    static func height(hasPrompt: Bool) -> CGFloat { hasPrompt ? 356 : 306 }
    static let titleBarHeight: CGFloat = 28

    private var showsDlna: Bool {
        player.isShown(connectedToSR11: model.connectionState.isConnected)
    }

    private var height: CGFloat {
        if showsDlna { return Self.height(hasPrompt: player.problem != nil) }
        return Self.height(hasPrompt: model.listeningStatus?.promptMessage != nil)
    }

    var body: some View {
        Group {
            if showsDlna {
                DlnaMiniPlayerContent()
            } else {
                sr11Content
            }
        }
        .frame(width: Self.width, height: height, alignment: .top)
        // The backdrop also fills the transparent title bar above.
        .background(alignment: .bottom) {
            ListeningBackdrop(albumID: showsDlna ? nil : model.nowPlayingAlbumID,
                              name: model.nowPlayingAlbum)
                .frame(width: Self.width, height: height + Self.titleBarHeight)
        }
        .foregroundStyle(Color(palette.text))
        .environment(\.colorScheme, palette.isDark ? .dark : .light)
        .background(WindowLevelSetter(floating: keepOnTop))
        .sheet(isPresented: $showResolveSheet) {
            UncertaintyResolutionSheet()
                .environmentObject(model)
                .themedPresentation()
        }
    }

    private var sr11Content: some View {
        VStack(spacing: 12) {
            cover
                .padding(.top, 6)
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(model.nowPlayingTitle)
                            .font(.system(size: 14, weight: .semibold))
                            .lineLimit(1)
                        Text(subtitle)
                            .font(.system(size: 11))
                            .foregroundStyle(Color(palette.secondaryText))
                            .lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    if let status = model.listeningStatus {
                        StatusChip(status: status)
                    }
                }
                ListeningProgressView(progress: model.playbackProgress)
                MiniTransport()
                    .frame(maxWidth: .infinity)
                if let status = model.listeningStatus, let message = status.promptMessage {
                    StatusPromptCard(status: status, message: message) { action in
                        perform(action)
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 16)
        }
    }

    private var subtitle: String {
        if model.nowPlaying?.trackId != nil {
            return "\(model.nowPlayingArtist) — \(model.nowPlayingAlbum)"
        }
        return model.connectionState.isConnected ? "FiiO SR11" : "FiiO SR11 not connected"
    }

    private var cover: some View {
        Group {
            if model.nowPlayingAlbumID != nil || model.nowPlaying?.trackId != nil || model.nowPlaying?.title != nil {
                PlayingArtwork(cornerRadius: 10)
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color(palette.glass))
                    Image(systemName: "music.note")
                        .font(.system(size: 34, weight: .ultraLight))
                        .foregroundStyle(Color(palette.secondaryText))
                }
            }
        }
        .frame(width: 150, height: 150)
        .opacity(model.listeningStatus == .unconfirmed ? 0.5 : 1)
        .shadow(color: .black.opacity(palette.isDark ? 0.45 : 0.2), radius: 16, y: 10)
        .accessibilityHidden(true)
    }

    private func perform(_ action: ListeningPromptAction) {
        switch action {
        case .resolve: showResolveSheet = true
        case .playQueue: Task { await model.queuePlay() }
        case .connect: model.connectOrRestart()
        }
    }
}

/// Previous, play or pause, next in a small frosted capsule.
struct MiniTransport: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette
    var glass = true

    var body: some View {
        HStack(spacing: 22) {
            Button {
                Task { await model.previous() }
            } label: {
                Image(systemName: "backward.fill").font(.system(size: 15))
            }
            .accessibilityLabel("Previous")

            Button {
                Task { await model.togglePlayback() }
            } label: {
                Group {
                    if model.isPlaybackCommandInFlight {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: model.nowPlaying?.state == 0 ? "pause.fill" : "play.fill")
                            .font(.system(size: 18))
                    }
                }
                .frame(width: 24, height: 22)
            }
            .accessibilityLabel(model.nowPlaying?.state == 0 ? "Pause" : "Play")

            Button {
                Task { await model.next() }
            } label: {
                Image(systemName: "forward.fill").font(.system(size: 15))
            }
            .accessibilityLabel("Next")
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 18)
        .padding(.vertical, 6)
        .modifier(OptionalGlassCapsule(enabled: glass))
        .disabled(!model.canPlay)
        .opacity(model.canPlay ? 1 : 0.4)
    }
}

private struct OptionalGlassCapsule: ViewModifier {
    let enabled: Bool

    func body(content: Content) -> some View {
        if enabled {
            content.glassPanel(cornerRadius: 18)
        } else {
            content
        }
    }
}

/// The state message with its one action, in the fixed status colour.
struct StatusPromptCard: View {
    @EnvironmentObject private var model: AppModel
    let status: ListeningStatus
    let message: String
    let perform: (ListeningPromptAction) -> Void
    @Environment(\.schemePalette) private var palette

    var body: some View {
        let colour = Color(status.colour(in: palette.status))
        HStack(alignment: .center, spacing: 8) {
            Image(systemName: status.systemImage)
                .foregroundStyle(colour)
            Text(message)
                .font(.system(size: 11))
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if let action = status.promptAction(canResolve: model.canResolveUncertainty) {
                Button(action.title) { perform(action) }
                    .controlSize(.small)
                    .disabled(!model.isPromptActionEnabled(action))
            }
        }
        .padding(9)
        .background(colour.opacity(0.14), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(colour.opacity(0.35)))
    }
}

/// Keeps the mini player above other apps' windows when asked (macOS 14
/// has no SwiftUI window-level modifier), with a transparent title bar.
struct WindowLevelSetter: NSViewRepresentable {
    let floating: Bool

    func makeNSView(context: Context) -> NSView {
        let view = LevelView()
        view.floating = floating
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        guard let view = nsView as? LevelView, view.floating != floating else { return }
        view.floating = floating
        view.apply()
    }

    final class LevelView: NSView {
        var floating = false

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            apply()
        }

        func apply() {
            // Change the window only when needed: every change notifies
            // SwiftUI, which would update this view again.
            guard let window else { return }
            let level: NSWindow.Level = floating ? .floating : .normal
            if window.level != level { window.level = level }
            if !window.collectionBehavior.contains(.fullScreenAuxiliary) {
                window.collectionBehavior.insert(.fullScreenAuxiliary)
            }
            // Let the backdrop show through the hidden title bar, and let
            // the whole window be dragged.
            if !window.titlebarAppearsTransparent {
                window.titlebarAppearsTransparent = true
            }
            if !window.isMovableByWindowBackground {
                window.isMovableByWindowBackground = true
            }
        }
    }
}
