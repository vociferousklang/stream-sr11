import SwiftUI
import StreamSR11Core

struct ArtworkImage: View {
    let albumID: Int?
    let name: String
    var artist: String? = nil
    var cornerRadius: CGFloat = TATheme.cardRadius

    @EnvironmentObject private var model: AppModel
    @State private var loadedCover: (id: Int, image: NSImage)?

    var body: some View {
        ZStack {
            if let loadedCover, loadedCover.id == albumID {
                Image(nsImage: loadedCover.image)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fill)
                    .clipped()
            } else {
                ArtworkPlaceholder(name: name, artist: albumID.flatMap { model.albumArtists[$0] } ?? artist)
            }
        }
        .clipShape(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        )
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .stroke(.themeEdge, lineWidth: 1)
        )
        .task(id: "\(albumID ?? -1)-\(model.backendSession.uuidString)-\(model.catalogueSession.uuidString)-\(model.artworkRevision.uuidString)") {
            guard let albumID else { loadedCover = nil; return }
            let loaded = await model.artworkImage(albumID: albumID)
            guard !Task.isCancelled else { return }
            loadedCover = loaded.map { (albumID, $0) }
        }
        .onChange(of: model.backendSession) { _, _ in
            loadedCover = nil
        }
        .onChange(of: model.catalogueSession) { _, _ in
            loadedCover = nil
        }
    }
}

struct TrackArtwork: View {
    let track: TrackSummary
    var side: CGFloat = 34

    var body: some View {
        ArtworkImage(albumID: track.albumId, name: track.album ?? track.title,
                     artist: track.albumArtist ?? track.artist, cornerRadius: 4)
            .frame(width: side, height: side)
            .accessibilityHidden(true)
    }
}

struct PlayingArtwork: View {
    let cornerRadius: CGFloat
    @EnvironmentObject private var model: AppModel

    var body: some View {
        let album = model.nowPlayingAlbum
        ArtworkImage(albumID: model.nowPlayingAlbumID,
                     name: album.isEmpty || album == "—" ? model.nowPlayingTitle : album,
                     artist: model.nowPlayingTrack?.albumArtist ?? model.nowPlayingArtist,
                     cornerRadius: cornerRadius)
    }
}

struct Monogram: View {
    let name: String
    var size: CGFloat = 36

    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let hue = stableHue(name)
        let brightness = colorScheme == .dark ? 0.30 : 0.74
        ZStack {
            Circle().fill(Color(hue: hue, saturation: 0.15, brightness: brightness))
            Text(StreamSR11Format.initials(name))
                .font(.system(size: size * 0.32, weight: .semibold, design: .rounded))
                .foregroundStyle(.white.opacity(0.85))
        }
        .frame(width: size, height: size)
    }

    private func stableHue(_ text: String) -> Double {
        var hash: UInt64 = 1469598103934665603
        for scalar in text.unicodeScalars {
            hash = (hash ^ UInt64(scalar.value)) &* 1099511628211
        }
        return Double(hash % 360) / 360.0
    }
}
