import SwiftUI
import StreamSR11Core

/// Row play button. Large enough to hit comfortably.
///
/// By default it plays only this track. Album pages pass `playsAlbum` so the
/// button matches double-click: the album continues from this track instead of
/// the SR11 carrying on through its own alphabetical All Songs order.
struct PlayTrackButton: View {
    let track: TrackSummary
    var album: AlbumSummary? = nil
    @EnvironmentObject private var model: AppModel

    var body: some View {
        Button {
            Task {
                if let album {
                    await model.playAlbum(album, startingAt: track)
                } else {
                    await model.selectTrack(track)
                }
            }
        } label: {
            Image(systemName: "play.circle.fill")
                .font(.system(size: 22, weight: .regular))
                .symbolRenderingMode(.hierarchical)
                .foregroundStyle(.themeAccentSymbol)
                .frame(width: 30, height: 30)
                .contentShape(Circle())
        }
        .buttonStyle(.borderless)
        .help(helpText)
        .accessibilityLabel(album == nil ? "Play track" : "Play album from this track")
        .disabled(!model.canPlay)
    }

    private var helpText: String {
        guard model.connectionState.isConnected else {
            return "Connect to the SR11 before playing"
        }
        return album == nil ? "Play this track" : "Play the album from this track"
    }
}
