import SwiftUI
import StreamSR11Core

/// Hearted albums, artists and songs, newest first.
struct FavouritesView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        Group {
            if let favourites = model.favourites {
                if favourites.isEmpty && favourites.missing.isEmpty {
                    EmptyStateView(
                        title: "No favourites yet",
                        systemImage: "heart",
                        message: "Click the heart on an album, artist or song to keep it here.",
                    )
                } else {
                    content(favourites)
                }
            } else if let message = model.userLibraryMessage {
                InlineErrorView(message: message) {
                    Task { await model.loadFavourites() }
                }
            } else {
                LoadingView(message: "Loading favourites…")
            }
        }
        .background(.pageFill)
    }

    private func content(_ favourites: FavouritesResponse) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 30) {
                UserLibraryNotice()
                if !favourites.albums.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        SectionHeader(title: "Albums")
                        AlbumCardGrid(albums: favourites.albums)
                    }
                }
                if !favourites.artists.isEmpty {
                    VStack(alignment: .leading, spacing: 12) {
                        SectionHeader(title: "Artists")
                        RowList(items: favourites.artists) { artist in
                            artistRow(artist)
                        }
                    }
                }
                if !favourites.tracks.isEmpty {
                    VStack(alignment: .leading, spacing: 12) {
                        SectionHeader(title: "Songs")
                        RowList(items: favourites.tracks) { SearchTrackRow(track: $0) }
                    }
                }
                if !favourites.dlna.isEmpty {
                    DlnaFavouritesSection(favourites: favourites.dlna)
                }
                if !favourites.missing.isEmpty {
                    Text("Not in the current library, kept for when they return: "
                         + favourites.missing.map(\.name).joined(separator: ", "))
                        .font(.callout)
                        .foregroundStyle(.themeSecondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(TATheme.pagePadding)
        }
    }

    private func artistRow(_ artist: ArtistSummary) -> some View {
        HStack(spacing: 12) {
            NavigationLink(value: artist) {
                HStack(spacing: 12) {
                    Monogram(name: artist.name, size: 30)
                    Text(artist.name)
                        .font(.system(size: 13, weight: .medium))
                        .lineLimit(1)
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            FavouriteButton(kind: .artist, id: artist.id)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
    }
}

/// Songs and albums hearted on DLNA servers. They play when the SR11's knob
/// is on DLNA and the server is on the network.
private struct DlnaFavouritesSection: View {
    let favourites: DlnaFavourites
    @EnvironmentObject private var player: DlnaPlayerModel

    @EnvironmentObject private var model: AppModel

    private var servers: String {
        let names = (favourites.albums + favourites.tracks).map(\.serverName)
        var seen = Set<String>()
        return names.filter { seen.insert($0).inserted }.joined(separator: ", ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            SectionHeader(
                title: "From DLNA Servers",
                subtitle: "On \(servers). Turn the SR11's knob to DLNA to play them.",
            )
            if let message = model.dlnaFavouriteMessage {
                Label(message, systemImage: "exclamationmark.triangle")
                    .font(.callout)
                    .foregroundStyle(.orange)
            }
            if !favourites.albums.isEmpty {
                Text("Albums").font(.headline)
                RowList(items: favourites.albums) { row($0) }
            }
            if !favourites.tracks.isEmpty {
                Text("Tracks").font(.headline)
                RowList(items: favourites.tracks) { row($0) }
            }
        }
    }

    @ViewBuilder
    private func row(_ item: DlnaFavourite) -> some View {
        if item.kind == .album {
            HStack(spacing: 12) {
                NavigationLink(value: item.place) {
                    HStack(spacing: 12) {
                        DlnaArtwork(key: model.dlnaCovers.key(for: item), name: item.title,
                                    artist: item.artist, radius: 5, cachedOnly: true)
                            .frame(width: 38, height: 38)
                        details(item.title, [item.artist, item.serverName])
                        Spacer()
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                DlnaFavouriteButton(item: item)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .contextMenu { menu(item) }
        } else {
            HStack(spacing: 12) {
                Button { play(item) } label: {
                    Image(systemName: "play.circle.fill")
                        .font(.system(size: 22))
                        .symbolRenderingMode(.hierarchical)
                        .foregroundStyle(.themeAccentSymbol)
                        .frame(width: 30, height: 30)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("Play from \(item.title)")
                .help("Play from here")
                .disabled(player.isBusy)
                DlnaArtwork(key: model.dlnaCovers.key(for: item), name: item.album ?? item.title,
                            artist: item.artist, radius: 5, cachedOnly: true)
                    .frame(width: 38, height: 38)
                details(item.title, [item.artist, item.album, item.serverName])
                Spacer(minLength: 12)
                Text(StreamSR11Format.duration(item.durationMs))
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(.themeSecondary)
                DlnaFavouriteButton(item: item)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .contentShape(Rectangle())
            .onTapGesture(count: 2) { play(item) }
            .help("Double-click to play from here")
            .contextMenu { menu(item) }
            .accessibilityElement(children: .contain)
        }
    }

    private func details(_ title: String, _ parts: [String?]) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.system(size: 13, weight: .medium)).lineLimit(1)
            Text(parts.compactMap { $0 }.joined(separator: " · "))
                .font(.caption)
                .foregroundStyle(.themeSecondary)
                .lineLimit(1)
        }
    }

    @ViewBuilder
    private func menu(_ item: DlnaFavourite) -> some View {
        Button(item.kind == .album ? "Play" : "Play from Here") { play(item) }
            .disabled(player.isBusy)
        Button("Add to Queue") {
            Task { await model.playDlnaFavourite(item, add: true) }
        }
        .disabled(player.isBusy)
        Divider()
        DlnaFavouriteMenuButton(item: item)
    }

    private func play(_ item: DlnaFavourite) {
        guard !player.isBusy else { return }
        Task { await model.playDlnaFavourite(item) }
    }
}

/// Says when a favourite or the history could not be saved or read.
struct UserLibraryNotice: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        if let message = model.userLibraryMessage {
            Label(message, systemImage: "exclamationmark.triangle")
                .font(.callout)
                .foregroundStyle(.orange)
        }
    }
}

/// Album covers that open their page.
struct AlbumCardGrid: View {
    let albums: [AlbumSummary]

    @EnvironmentObject private var model: AppModel

    private let columns = [
        GridItem(.adaptive(minimum: 150, maximum: 210), spacing: 18, alignment: .top),
    ]

    var body: some View {
        LazyVGrid(columns: columns, alignment: .leading, spacing: 20) {
            ForEach(albums) { album in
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
}

/// Rows in a rounded panel.
struct RowList<Item: Identifiable, Row: View>: View {
    let items: [Item]
    let row: (Int, Item) -> Row

    init(items: [Item], @ViewBuilder row: @escaping (Item) -> Row) {
        self.items = items
        self.row = { _, item in row(item) }
    }

    init(items: [Item], @ViewBuilder indexedRow: @escaping (Int, Item) -> Row) {
        self.items = items
        self.row = indexedRow
    }

    var body: some View {
        LazyVStack(spacing: 0) {
            ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                row(index, item)
                if index < items.count - 1 {
                    Divider().padding(.leading, 12)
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
