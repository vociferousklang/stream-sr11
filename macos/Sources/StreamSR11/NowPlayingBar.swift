import SwiftUI
import StreamSR11Core

struct NowPlayingBar: View {
    @EnvironmentObject private var model: AppModel
    @State private var showResolveSheet = false

    var body: some View {
        HStack(spacing: 14) {
            artwork
            metadata
            Spacer(minLength: 10)
            controls
            progress
            connection
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 9)
        .background { FrostBar() }
        .overlay(alignment: .top) {
            Divider()
        }
        .sheet(isPresented: $showResolveSheet) {
            UncertaintyResolutionSheet()
                .environmentObject(model)
                .themedPresentation()
        }
    }

    private var artwork: some View {
        Group {
            if let albumID = model.nowPlayingAlbumID {
                ArtworkImage(
                    albumID: albumID,
                    name: model.nowPlayingAlbum,
                    cornerRadius: 6,
                )
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(.themePanel)
                    Image(systemName: "music.note")
                        .font(.system(size: 16, weight: .light))
                        .foregroundStyle(.themeSecondary)
                }
            }
        }
        .frame(width: 46, height: 46)
        .overlay(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .stroke(.themeEdge, lineWidth: 1)
        )
    }

    private var metadata: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(model.nowPlayingTitle)
                .font(.system(size: 13, weight: .semibold))
                .lineLimit(1)
            Text("\(model.nowPlayingArtist) · \(model.nowPlayingAlbum)")
                .font(.caption)
                .foregroundStyle(.themeSecondary)
                .lineLimit(1)
            HStack(spacing: 6) {
                Text(model.nowPlayingStateLabel)
                if let quality = model.nowPlayingQuality {
                    Text("Source: \(quality)")
                }
                if let format = model.nowPlayingFormat, format != "—" {
                    Text(format)
                }
            }
            .font(.caption2)
            .foregroundStyle(.themeTertiary)
        }
        .frame(maxWidth: 270, alignment: .leading)
    }

    private var controls: some View {
        HStack(spacing: 14) {
            Button {
                Task { await model.previous() }
            } label: {
                Image(systemName: "backward.fill")
                    .font(.system(size: 12, weight: .medium))
            }
            .disabled(!model.canPlay)
            .help("Previous (offline-validated; use the supervised test)")

            Button {
                Task { await model.togglePlayback() }
            } label: {
                if model.isPlaybackCommandInFlight {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: model.nowPlaying?.state == 0
                          ? "pause.fill" : "play.fill")
                        .font(.system(size: 14, weight: .medium))
                }
            }
            .disabled(!model.canPlay)
            .help("Play or pause")

            Button {
                Task { await model.next() }
            } label: {
                Image(systemName: "forward.fill")
                    .font(.system(size: 12, weight: .medium))
            }
            .disabled(!model.canPlay)
            .help("Next (offline-validated; use the supervised test)")

            Button {
                model.skip(by: 15_000)
            } label: {
                Image(systemName: "goforward.15")
                    .font(.system(size: 11, weight: .medium))
            }
            .disabled(!model.canSeekNow)
            .help(model.canSeek
                  ? "Seek forward 15 seconds"
                  : "Seek is not live-validated for this build")
        }
        .buttonStyle(.borderless)
    }

    private var progress: some View {
        VStack(alignment: .trailing, spacing: 3) {
            // Observes the per-second position on its own, so a tick redraws
            // only this view and not the bar or the window.
            PlaybackPositionView(progress: model.playbackProgress)

            if model.playbackUncertain {
                Label(
                    "Outcome uncertain — inspect the device",
                    systemImage: "exclamationmark.triangle.fill",
                )
                .font(.caption2)
                .foregroundStyle(Color.orange)
                .lineLimit(1)
                .frame(maxWidth: 230, alignment: .trailing)
                if !model.resolvableUncertainty.isEmpty
                    || model.pendingCommitIntent != nil {
                    Button("Resolve…") { showResolveSheet = true }
                        .buttonStyle(.borderless)
                        .font(.caption2)
                        .disabled(model.isResolvingUncertainty
                                  || model.isPlaybackCommandInFlight)
                        .help("Record what you saw on the SR11 so playback can continue")
                }
            }
            if let message = model.playbackMessage, !message.isEmpty {
                Text(message)
                    .font(.caption2)
                    .foregroundStyle(model.playbackUncertain ? AnyShapeStyle(Color.orange) : AnyShapeStyle(.themeSecondary))
                    .multilineTextAlignment(.trailing)
                    // Not fixedSize: measured at the window's minimum width it
                    // wraps word by word, grows hundreds of points tall and
                    // pushes the whole window's content out of view.
                    .lineLimit(2)
                    .help(message)
                    .frame(maxWidth: 260, alignment: .trailing)
            }
        }
    }

    private var connection: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 5) {
                Circle()
                    .fill(connectionColor)
                    .frame(width: 6, height: 6)
                Text(model.statusLabel)
                    .font(.caption2)
                    .foregroundStyle(.themeSecondary)
            }
            // Disconnect lives in the toolbar only, behind a confirmation
            //: a small link here was easy to hit by accident.
            if !model.serviceMayBeActive {
                Button("Connect") {
                    if model.isBackendReady {
                        Task { await model.connect() }
                    } else {
                        model.restartBackend()
                    }
                }
                .buttonStyle(.borderless)
                .font(.caption)
                .disabled(!model.canConnect)
            }
        }
        .frame(width: 112, alignment: .trailing)
    }

    private var connectionColor: Color {
        switch model.connectionState {
        case .connected:
            switch model.storageState {
            case .ready: return .green
            case .initialising, .unknown: return .orange
            case .unavailable: return .red
            }
        case .connecting, .disconnecting: return .orange
        case .error: return .red
        case .disconnected: return .secondary
        }
    }
}

/// Elapsed time, duration and the progress bar, draggable when seeking is
/// available. The only part of the playback bar that observes
/// the per-second position.
struct PlaybackPositionView: View {
    @EnvironmentObject private var model: AppModel
    @ObservedObject var progress: PlaybackProgress
    @Environment(\.schemePalette) private var palette
    @State private var dragMs: Int?

    var body: some View {
        VStack(alignment: .trailing, spacing: 3) {
            HStack(spacing: 4) {
                Text(StreamSR11Format.duration(
                    dragMs ?? progress.displayMs
                ))
                .monospacedDigit()
                Text("/")
                Text(StreamSR11Format.duration(model.nowPlayingDurationMs))
                    .monospacedDigit()
            }
            .font(.caption2)
            .foregroundStyle(.themeSecondary)

            SeekBar(
                progress: progress, dragMs: $dragMs,
                track: Color(palette.progressTrack),
                fill: Color(palette.progressFill),
            )
            .frame(width: 160)

            if progress.progressMs == nil && model.nowPlaying?.state == 1 {
                Text("Elapsed not reported while paused")
                    .font(.caption2)
                    .foregroundStyle(.themeTertiary)
            }
        }
    }
}
