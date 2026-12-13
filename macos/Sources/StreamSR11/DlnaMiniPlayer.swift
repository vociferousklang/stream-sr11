import SwiftUI
import StreamSR11Core

// The mini player and the menu bar while the SR11 plays from a DLNA server.
// They send the same commands as the DLNA bar below the main window's pages.

extension DlnaPlayerModel {
    /// Whether the mini player and the menu bar show DLNA playback rather
    /// than the SR11's own drive: a DLNA song is playing or paused, or the
    /// DLNA queue has songs while the SR11's own connection is off.
    func isShown(connectedToSR11: Bool) -> Bool {
        isInUse || (isActive && !connectedToSR11)
    }
}

/// The mini player window's content for DLNA.
struct DlnaMiniPlayerContent: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var player: DlnaPlayerModel
    @Environment(\.schemePalette) private var palette

    private var song: DlnaSong? { player.status?.current?.song }

    var body: some View {
        VStack(spacing: 12) {
            DlnaArtwork(key: song?.art, name: song?.album ?? song?.title ?? "",
                        artist: song?.artist, radius: 10)
                .frame(width: 150, height: 150)
                .opacity(player.status?.state == .lost ? 0.5 : 1)
                .shadow(color: .black.opacity(palette.isDark ? 0.45 : 0.2), radius: 16, y: 10)
                .accessibilityHidden(true)
                .padding(.top, 6)
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(song?.title ?? "DLNA")
                            .font(.system(size: 14, weight: .semibold))
                            .lineLimit(1)
                        Text(DlnaNowPlaying.subtitle(song))
                            .font(.system(size: 11))
                            .foregroundStyle(Color(palette.secondaryText))
                            .lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    DlnaHeart()
                    DlnaStatusChip()
                }
                DlnaProgressView()
                DlnaTransport()
                    .frame(maxWidth: .infinity)
                DlnaProblemCard()
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 16)
        }
    }
}

/// The menu bar panel's track row and transport for DLNA.
struct DlnaMenuBarTrack: View {
    @EnvironmentObject private var player: DlnaPlayerModel

    private var song: DlnaSong? { player.status?.current?.song }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                DlnaArtwork(key: song?.art, name: song?.album ?? song?.title ?? "",
                            artist: song?.artist, radius: 6)
                    .frame(width: 56, height: 56)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(song?.title ?? "DLNA")
                            .font(.system(size: 13, weight: .semibold))
                            .lineLimit(1)
                        Spacer(minLength: 0)
                        DlnaHeart(size: 12)
                        DlnaStatusChip()
                    }
                    Text(DlnaNowPlaying.subtitle(song))
                        .font(.system(size: 11))
                        .foregroundStyle(.themeSecondary)
                        .lineLimit(1)
                    DlnaProgressView()
                }
            }
            DlnaTransport(glass: false)
                .frame(maxWidth: .infinity)
            DlnaProblemCard()
        }
    }
}

enum DlnaNowPlaying {
    static func subtitle(_ song: DlnaSong?) -> String {
        guard let song else { return "From a DLNA server" }
        let text = [song.artist, song.album].compactMap { $0 }.joined(separator: " — ")
        return text.isEmpty ? "From a DLNA server" : text
    }
}

/// Heart for the song playing.
private struct DlnaHeart: View {
    var size: CGFloat = 13

    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var player: DlnaPlayerModel

    var body: some View {
        if let song = player.status?.current?.song,
           let favourite = model.dlnaFavourite(for: song) {
            DlnaFavouriteButton(item: favourite, size: size)
        }
    }
}

/// "DLNA", and whether it plays, in the fixed status colours.
private struct DlnaStatusChip: View {
    @EnvironmentObject private var player: DlnaPlayerModel
    @Environment(\.schemePalette) private var palette

    var body: some View {
        let state = player.status?.state ?? .stopped
        let colour = Color(colour(state))
        Label(label(state), systemImage: "network")
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(colour)
            .padding(.horizontal, 9)
            .padding(.vertical, 3)
            .background(colour.opacity(0.18), in: Capsule())
            .help(player.status?.label ?? "DLNA")
            .fixedSize()
    }

    private func label(_ state: DlnaPlayerStatus.State) -> String {
        switch state {
        case .starting, .playing: return "DLNA"
        case .paused: return "Paused"
        case .stopped: return "Stopped"
        case .lost: return "Not answering"
        }
    }

    private func colour(_ state: DlnaPlayerStatus.State) -> RGBA {
        switch state {
        case .starting, .playing: return palette.status.confirmed
        case .lost: return palette.status.unconfirmed
        case .paused, .stopped: return palette.status.offline
        }
    }
}

/// Elapsed time and a bar that can be clicked or dragged to seek. One seek
/// is sent on release.
private struct DlnaProgressView: View {
    @EnvironmentObject private var player: DlnaPlayerModel
    @Environment(\.schemePalette) private var palette
    @State private var dragMs: Int?
    @State private var dragEntry: Int?
    @State private var isHovering = false

    private static let knob: CGFloat = 11

    private var duration: Int? { player.status?.durationMs }
    private var canSeek: Bool { (player.status?.canSeek ?? false) && !player.isBusy }
    private var shownMs: Int { dragMs ?? player.status?.positionMs ?? 0 }

    private var fraction: Double {
        guard let duration, duration > 0 else { return 0 }
        return min(max(Double(shownMs) / Double(duration), 0), 1)
    }

    var body: some View {
        HStack(spacing: 10) {
            Text(StreamSR11Format.duration(shownMs))
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(palette.progressTrack)).frame(height: 4)
                    Capsule().fill(Color(palette.progressFill))
                        .frame(width: proxy.size.width * fraction, height: 4)
                    if canSeek && (isHovering || dragEntry != nil) {
                        Circle().fill(Color(palette.progressFill))
                            .frame(width: Self.knob, height: Self.knob)
                            .offset(x: (proxy.size.width - Self.knob) * fraction)
                    }
                }
                .frame(maxHeight: .infinity)
                .overlay {
                    if canSeek || dragEntry != nil {
                        SeekPointerArea(onBegin: begin, onMove: move, onEnd: end,
                                        onHover: { isHovering = $0 })
                    }
                }
            }
            .frame(height: 16)
            .help(canSeek ? "Drag or click to move within the song" : "")
            Text(StreamSR11Format.duration(duration))
        }
        .font(.system(size: 11))
        .monospacedDigit()
        .foregroundStyle(Color(palette.secondaryText))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Elapsed")
        .accessibilityValue("\(StreamSR11Format.duration(shownMs)) of \(StreamSR11Format.duration(duration))")
        // A song that changes during the drag must not be moved in.
        .onChange(of: player.status?.current?.entry) { _, _ in
            dragEntry = nil
            dragMs = nil
        }
    }

    private func begin(_ value: Double) {
        guard canSeek, let entry = player.status?.current?.entry else { return }
        dragEntry = entry
        move(value)
    }

    private func move(_ value: Double) {
        guard dragEntry != nil, let duration else { return }
        dragMs = SeekRules.position(fraction: value, durationMs: duration)
    }

    private func end(_ value: Double) {
        move(value)
        guard let entry = dragEntry, let target = dragMs else { return }
        dragEntry = nil
        guard entry == player.status?.current?.entry else {
            dragMs = nil
            return
        }
        Task {
            await player.send(.seek(target))
            dragMs = nil
        }
    }
}

/// Previous, play or pause, next.
private struct DlnaTransport: View {
    @EnvironmentObject private var player: DlnaPlayerModel
    var glass = true

    var body: some View {
        let status = player.status
        let running = status?.isRunning ?? false
        HStack(spacing: 22) {
            Button {
                Task { await player.send(.previous) }
            } label: {
                Image(systemName: "backward.fill").font(.system(size: 15))
            }
            .accessibilityLabel("Previous")

            Button {
                Task { await player.send(running ? .pause : .resume) }
            } label: {
                Group {
                    if player.isBusy {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: running ? "pause.fill" : "play.fill")
                            .font(.system(size: 18))
                    }
                }
                .frame(width: 24, height: 22)
            }
            .accessibilityLabel(running ? "Pause" : "Play")

            Button {
                Task { await player.send(.next) }
            } label: {
                Image(systemName: "forward.fill").font(.system(size: 15))
            }
            .disabled(!(status?.hasNext ?? false))
            .accessibilityLabel("Next")
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 18)
        .padding(.vertical, 6)
        .modifier(DlnaGlassCapsule(enabled: glass))
        .disabled(player.isBusy || status?.current == nil)
        .opacity(player.isBusy || status?.current == nil ? 0.4 : 1)
    }
}

private struct DlnaGlassCapsule: ViewModifier {
    let enabled: Bool

    func body(content: Content) -> some View {
        if enabled {
            content.glassPanel(cornerRadius: 18)
        } else {
            content
        }
    }
}

/// What went wrong, in the fixed status colour.
private struct DlnaProblemCard: View {
    @EnvironmentObject private var player: DlnaPlayerModel
    @Environment(\.schemePalette) private var palette

    var body: some View {
        if let problem = player.problem {
            let colour = Color(palette.status.unconfirmed)
            HStack(alignment: .center, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(colour)
                Text(problem)
                    .font(.system(size: 11))
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .padding(9)
            .background(colour.opacity(0.14), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(colour.opacity(0.35)))
        }
    }
}
