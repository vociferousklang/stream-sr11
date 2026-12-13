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
    @ViewBuilder let row: (Item) -> Row

    var body: some View {
        LazyVStack(spacing: 0) {
            ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                row(item)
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
