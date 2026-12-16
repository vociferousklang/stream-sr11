import SwiftUI
import StreamSR11Core

struct AlbumDetailView: View {
    let album: AlbumSummary

    @EnvironmentObject private var model: AppModel
    @State private var detail: AlbumDetail?
    @State private var errorMessage: String?
    @State private var isLoading = true
    @State private var showArtworkSheet = false
    @State private var openTracks: Set<Int> = []

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 28) {
                header
                Divider()
                if let detail {
                    TechnicalSummaryCard(
                        summary: AlbumTechnicalSummary(tracks: detail.tracks),
                    )
                    trackList(detail.tracks)
                } else if isLoading {
                    LoadingView(message: "Loading album…")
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
        .navigationTitle(album.name)
        .task(id: "\(album.id)-\(model.backendSession.uuidString)-\(model.catalogueSession.uuidString)") {
            await load()
        }
        .onChange(of: model.nowPlayingTrack) { _, track in
            // A song from this album was just described by the SR11.
            guard let track, track.hasTechnicalDetails,
                  let known = detail?.tracks.first(where: { $0.id == track.id }),
                  known != track else { return }
            Task { await refreshQuietly() }
        }
        .sheet(isPresented: $showArtworkSheet) {
            ArtworkEnrichmentSheet(album: album)
                .environmentObject(model)
                .themedPresentation()
        }
    }

    private var header: some View {
        HStack(alignment: .bottom, spacing: 28) {
            ArtworkImage(albumID: album.id, name: album.name, artist: album.artist, cornerRadius: 12)
                .frame(width: 260, height: 260)
            VStack(alignment: .leading, spacing: 10) {
                Text(album.name)
                    .font(.system(size: 32, weight: .semibold))
                    .lineLimit(3)
                if let artist = album.artist {
                    Text(artist)
                        .font(.title3)
                        .foregroundStyle(.themeSecondary)
                }
                HStack(spacing: 14) {
                    Label(
                        "\(album.trackCount) tracks",
                        systemImage: "music.note",
                    )
                    if let total = detail?.totalDurationMs {
                        Label(
                            StreamSR11Format.longDuration(total),
                            systemImage: "clock",
                        )
                    }
                    if album.ambiguous {
                        Label("Ambiguous name", systemImage: "questionmark.circle")
                            .foregroundStyle(.orange)
                    }
                }
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                HStack(spacing: 8) {
                    FavouriteButton(kind: .album, id: album.id, size: 18)
                    Button {
                        Task { await model.playAlbum(album) }
                    } label: {
                        Label("Play Album", systemImage: "play.fill")
                    }
                    .disabled(!model.connectionState.isConnected)
                    Button {
                        Task { await model.addAlbumToQueue(album) }
                    } label: {
                        Label("Add to Queue", systemImage: "text.badge.plus")
                    }
                    AddToPlaylistMenu(
                        addition: PlaylistAddition(albumID: album.id, label: album.name),
                        asButton: true,
                    )
                    .fixedSize()
                    Button {
                        showArtworkSheet = true
                    } label: {
                        Label("Find Artwork", systemImage: "photo.badge.magnifyingglass")
                    }
                }
                .controlSize(.small)
            }
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private func trackList(_ tracks: [TrackSummary]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            SectionHeader(
                title: "Tracks",
                subtitle: "\(tracks.count) tracks",
            )
            LazyVStack(spacing: 0) {
                ForEach(Array(tracks.enumerated()), id: \.element.id) { index, track in
                    trackRow(track, index: index)
                    if openTracks.contains(track.id) {
                        trackDetails(track)
                    }
                    if index < tracks.count - 1 {
                        Divider().padding(.leading, 46)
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

    private func trackRow(_ track: TrackSummary, index: Int) -> some View {
        HStack(spacing: 12) {
            Text(trackNumber(track, fallback: index + 1))
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .frame(width: 28, alignment: .trailing)
            PlayTrackButton(track: track, album: album)
            VStack(alignment: .leading, spacing: 2) {
                Text(track.title)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                Text(track.artist)
                    .font(.system(size: 11))
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
            Spacer()
            if let quality = StreamSR11Format.quality(track) {
                FormatBadge(text: quality)
            }
            detailsButton(track)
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
            // Continue the album from this track, as most players do. A
            // single-track selection would let the SR11 carry on through its
            // own alphabetical All Songs order instead.
            Task { await model.playAlbum(album, startingAt: track) }
        }
        .contextMenu {
            Button("Play Album from Here") {
                Task { await model.playAlbum(album, startingAt: track) }
            }
            .disabled(!model.connectionState.isConnected)
            Button("Play This Track Only") {
                Task { await model.selectTrack(track) }
            }
            Button("Play Next") {
                Task { await model.playNext(track) }
            }
            Button("Add to Queue") {
                Task { await model.addTrackToQueue(track) }
            }
            AddToPlaylistMenu(addition: PlaylistAddition(trackIDs: [track.id], label: track.title))
            Divider()
            FavouriteMenuButton(kind: .track, id: track.id)
        }
    }

    private func detailsButton(_ track: TrackSummary) -> some View {
        let isOpen = openTracks.contains(track.id)
        return Button {
            if isOpen {
                openTracks.remove(track.id)
            } else {
                openTracks.insert(track.id)
            }
        } label: {
            Image(systemName: isOpen ? "info.circle.fill" : "info.circle")
                .font(.system(size: 12))
                .foregroundStyle(.themeSecondary)
        }
        .buttonStyle(.plain)
        .help(isOpen ? "Hide technical details" : "Show technical details")
        .accessibilityLabel("Technical details for \(track.title)")
    }

    @ViewBuilder
    private func trackDetails(_ track: TrackSummary) -> some View {
        let facts = track.technicalFacts
        Group {
            if facts.isEmpty {
                Text("Not known yet. Play this song once and its details are saved.")
                    .font(.system(size: 11))
                    .foregroundStyle(.themeSecondary)
            } else {
                FactGrid(facts: facts)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.leading, 54)
        .padding(.trailing, 14)
        .padding(.bottom, 12)
    }

    private func trackNumber(_ track: TrackSummary, fallback: Int) -> String {
        guard let number = track.trackNumber else { return "\(fallback)" }
        if let disc = track.discNumber, disc > 1 {
            return "\(disc)-\(number)"
        }
        return "\(number)"
    }

    private func refreshQuietly() async {
        if let fresh = try? await model.fetchAlbum(id: album.id) {
            detail = fresh
        }
    }

    private func load() async {
        isLoading = true
        errorMessage = nil
        detail = nil
        do {
            detail = try await model.fetchAlbum(id: album.id)
        } catch AppModel.ModelError.staleSession {
            return
        } catch {
            errorMessage = error.localizedDescription
        }
        isLoading = false
    }
}
