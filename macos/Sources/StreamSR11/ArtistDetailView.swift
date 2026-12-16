import SwiftUI
import StreamSR11Core

struct ArtistDetailView: View {
    let artist: ArtistSummary

    @EnvironmentObject private var model: AppModel
    @State private var detail: ArtistDetail?
    @State private var errorMessage: String?
    @State private var isLoading = true

    private let columns = [
        GridItem(.adaptive(minimum: 150, maximum: 210), spacing: 18, alignment: .top),
    ]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 28) {
                header
                if let detail {
                    if !detail.albums.isEmpty {
                        albumSection(detail.albums)
                    }
                    trackSection(detail.tracks, total: detail.tracksTotal)
                } else if isLoading {
                    LoadingView(message: "Loading artist…")
                        .frame(minHeight: 240)
                } else if let errorMessage {
                    InlineErrorView(message: errorMessage) {
                        Task { await load() }
                    }
                    .frame(minHeight: 240)
                }
            }
            .padding(TATheme.pagePadding + 4)
        }
        .navigationTitle(artist.name)
        .task(id: "\(artist.id)-\(model.backendSession.uuidString)-\(model.catalogueSession.uuidString)") {
            await load()
        }
    }

    private var header: some View {
        HStack(spacing: 20) {
            Monogram(name: artist.name, size: 92)
            VStack(alignment: .leading, spacing: 6) {
                Text(artist.name)
                    .font(.system(size: 30, weight: .semibold))
                Text("\(artist.albumCount) albums · \(artist.trackCount) tracks")
                    .font(.callout)
                    .foregroundStyle(.themeSecondary)
            }
            FavouriteButton(kind: .artist, id: artist.id, size: 20)
            Spacer()
        }
    }

    private func albumSection(_ albums: [AlbumSummary]) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            SectionHeader(title: "Albums")
            LazyVGrid(columns: columns, alignment: .leading, spacing: 22) {
                ForEach(albums) { album in
                    NavigationLink(value: album) {
                        AlbumCard(album: album)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private func trackSection(_ tracks: [TrackSummary], total: Int) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            SectionHeader(
                title: "Tracks",
                subtitle: tracks.count < total
                    ? "Showing \(tracks.count) of \(total)"
                    : "\(tracks.count) tracks",
            )
            LazyVStack(spacing: 0) {
                ForEach(Array(tracks.enumerated()), id: \.element.id) { index, track in
                    HStack(spacing: 12) {
                        PlayTrackButton(track: track)
                        TrackArtwork(track: track)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(track.title)
                                .font(.system(size: 13, weight: .medium))
                                .lineLimit(1)
                            Text(track.album ?? "—")
                                .font(.system(size: 11))
                                .foregroundStyle(.themeSecondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        if let quality = StreamSR11Format.quality(track) {
                            FormatBadge(text: quality)
                        }
                        FavouriteButton(kind: .track, id: track.id)
                        Text(StreamSR11Format.duration(track.durationMs))
                            .font(.system(size: 12))
                            .foregroundStyle(.themeSecondary)
                            .monospacedDigit()
                            .frame(width: 52, alignment: .trailing)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .contentShape(Rectangle())
                    .onTapGesture(count: 2) {
                        Task { await model.selectTrack(track) }
                    }
                    if index < tracks.count - 1 {
                        Divider().padding(.leading, 14)
                    }
                }
            }
            .background(.themePanel)
            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(.themeEdge, lineWidth: 1)
            )
        }
    }

    private func load() async {
        isLoading = true
        errorMessage = nil
        detail = nil
        do {
            detail = try await model.fetchArtist(id: artist.id)
        } catch AppModel.ModelError.staleSession {
            return
        } catch {
            errorMessage = error.localizedDescription
        }
        isLoading = false
    }
}
