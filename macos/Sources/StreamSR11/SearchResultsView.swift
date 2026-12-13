import SwiftUI
import StreamSR11Core

/// Best matches from every group, with "Show all" for longer ones.
struct SearchResultsView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        Group {
            if let results = model.searchResults {
                if SearchGroup.allCases.allSatisfy({ results.count($0) == 0 }) {
                    EmptyStateView(
                        title: "No results",
                        systemImage: "magnifyingglass",
                        message: "No albums, artists, genres or tracks match “\(results.query)”.",
                    )
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 30) {
                            ForEach(SearchGroup.allCases, id: \.self) { group in
                                if results.count(group) > 0 {
                                    section(group, results)
                                }
                            }
                        }
                        .padding(TATheme.pagePadding)
                    }
                }
            } else if model.isSearching {
                LoadingView(message: "Searching…")
            } else {
                EmptyStateView(
                    title: "Search your library",
                    systemImage: "magnifyingglass",
                    message: "Type an artist, album, track or genre in the search box at the top of the sidebar.",
                )
            }
        }
        .background(.pageFill)
    }

    private func section(_ group: SearchGroup, _ results: SearchResponse)
        -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                SectionHeader(title: group.title)
                Spacer()
                if results.total(group) > results.count(group) {
                    NavigationLink(
                        value: SearchGroupRoute(query: results.query, group: group),
                    ) {
                        Text("Show all \(StreamSR11Format.count(results.total(group)))")
                    }
                    .buttonStyle(.link)
                }
            }
            SearchGroupContent(group: group, results: results)
        }
    }
}

/// Every match in one group ("Show all").
struct SearchGroupRoute: Hashable {
    let query: String
    let group: SearchGroup
}

struct SearchGroupView: View {
    let route: SearchGroupRoute

    @EnvironmentObject private var model: AppModel
    @State private var pages: [SearchResponse] = []
    @State private var isLoading = false
    @State private var errorMessage: String?

    private var loaded: Int { pages.reduce(0) { $0 + $1.count(route.group) } }
    private var total: Int { pages.last?.total(route.group) ?? 0 }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                if !pages.isEmpty {
                    SectionHeader(
                        title: "\(route.group.title) matching “\(route.query)”",
                        subtitle: loaded < total
                            ? "Showing \(StreamSR11Format.count(loaded)) of \(StreamSR11Format.count(total))"
                            : "\(StreamSR11Format.count(total)) found",
                    )
                }
                ForEach(Array(pages.enumerated()), id: \.offset) { _, page in
                    SearchGroupContent(group: route.group, results: page)
                }
                if let errorMessage {
                    InlineErrorView(message: errorMessage) {
                        Task { await loadMore() }
                    }
                } else if isLoading {
                    LoadingView(message: "Loading…")
                } else if loaded < total {
                    Button("Show More") { Task { await loadMore() } }
                        .frame(maxWidth: .infinity)
                }
            }
            .padding(TATheme.pagePadding)
        }
        .background(.pageFill)
        .navigationTitle(route.group.title)
        .task(id: model.catalogueSession) {
            pages = []
            await loadMore()
        }
    }

    private func loadMore() async {
        guard !isLoading else { return }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            let page = try await model.searchPage(
                route.query, group: route.group, offset: loaded,
            )
            guard !Task.isCancelled else { return }
            pages.append(page)
        } catch {
            guard !Task.isCancelled else { return }
            errorMessage = error.localizedDescription
        }
    }
}

/// The cards or rows of one result group.
private struct SearchGroupContent: View {
    let group: SearchGroup
    let results: SearchResponse

    @EnvironmentObject private var model: AppModel

    private let albumColumns = [
        GridItem(.adaptive(minimum: 150, maximum: 210), spacing: 18, alignment: .top),
    ]

    var body: some View {
        switch group {
        case .albums:
            albums
        case .artists:
            rows(results.artists, inset: 54) { artist in
                nameRow(
                    artist, name: artist.name, albums: artist.albumCount,
                    monogram: true,
                )
            }
        case .genres:
            rows(results.genres, inset: 12) { genre in
                nameRow(
                    genre, name: genre.name, albums: genre.albumCount,
                    monogram: false,
                )
            }
        case .tracks:
            rows(results.tracks, inset: 12) { SearchTrackRow(track: $0) }
        }
    }

    private var albums: some View {
        LazyVGrid(columns: albumColumns, alignment: .leading, spacing: 20) {
            ForEach(results.albums) { album in
                NavigationLink(value: album) {
                    AlbumCard(album: album)
                }
                .buttonStyle(.plain)
                .contextMenu {
                    Button("Play Album") {
                        Task { await model.playAlbum(album) }
                    }
                    .disabled(!model.connectionState.isConnected)
                    Button("Add Album to Queue") {
                        Task { await model.addAlbumToQueue(album) }
                    }
                    AddToPlaylistMenu(addition: PlaylistAddition(albumID: album.id, label: album.name))
                    Divider()
                    FavouriteMenuButton(kind: .album, id: album.id)
                }
            }
        }
    }

    private func nameRow<Value: Hashable>(
        _ value: Value, name: String, albums: Int, monogram: Bool,
    ) -> some View {
        NavigationLink(value: value) {
            HStack(spacing: 12) {
                if monogram {
                    Monogram(name: name, size: 30)
                }
                Text(name)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                Spacer()
                Text(albums == 1 ? "1 album" : "\(albums) albums")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func rows<Item: Identifiable, Row: View>(
        _ items: [Item], inset: CGFloat,
        @ViewBuilder row: @escaping (Item) -> Row,
    ) -> some View {
        LazyVStack(spacing: 0) {
            ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                row(item)
                if index < items.count - 1 {
                    Divider().padding(.leading, inset)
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

/// A song with links to its artist and album.
struct SearchTrackRow: View {
    let track: TrackSummary
    /// Shown instead of the length, such as when the song was played.
    var detail: String? = nil

    @EnvironmentObject private var model: AppModel

    var body: some View {
        HStack(spacing: 12) {
            PlayTrackButton(track: track)
            TrackArtwork(track: track)
            VStack(alignment: .leading, spacing: 2) {
                Text(track.title)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                HStack(spacing: 4) {
                    TrackLink(text: track.artist, hint: "Go to artist", action: openArtist)
                    Text("·")
                    TrackLink(text: track.album ?? "—", hint: "Go to album", action: openAlbum)
                }
                .font(.system(size: 11))
                .foregroundStyle(.themeSecondary)
            }
            Spacer()
            FavouriteButton(kind: .track, id: track.id)
            Text(detail ?? StreamSR11Format.duration(track.durationMs))
                .font(.system(size: 12))
                .lineLimit(1)
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            Task { await model.selectTrack(track) }
        }
        .contextMenu {
            Button("Play") {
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
            Button("Go to Artist") { openArtist?() }
                .disabled(openArtist == nil)
            Button("Go to Album") { openAlbum?() }
                .disabled(openAlbum == nil)
        }
    }

    private var openArtist: (() -> Void)? {
        guard let id = track.artistId else { return nil }
        return { Task { await model.openArtist(id: id) } }
    }

    private var openAlbum: (() -> Void)? {
        guard let id = track.albumId else { return nil }
        return { Task { await model.openAlbum(id: id) } }
    }
}

/// Artist or album name that opens its page; plain text when there is none.
private struct TrackLink: View {
    let text: String
    let hint: String
    let action: (() -> Void)?

    @State private var hovering = false

    var body: some View {
        if let action {
            Button(action: action) {
                Text(text)
                    .underline(hovering)
                    .foregroundStyle(hovering ? AnyShapeStyle(.themeAccent) : AnyShapeStyle(.themeSecondary))
                    .lineLimit(1)
            }
            .buttonStyle(.plain)
            .onHover { hovering = $0 }
            .help(hint)
            .accessibilityHint(hint)
        } else {
            Text(text).lineLimit(1)
        }
    }
}
