import SwiftUI
import StreamSR11Core

struct AlbumCard: View {
    let album: AlbumSummary
    var width: CGFloat? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            ArtworkImage(albumID: album.id, name: album.name, artist: album.artist)
                .aspectRatio(1, contentMode: .fit)
                .frame(maxWidth: .infinity)
            VStack(alignment: .leading, spacing: 2) {
                Text(album.name)
                    .font(.system(size: 13, weight: .semibold))
                    .lineLimit(1)
                Text(album.artist ?? "Unknown artist")
                    .font(.system(size: 11))
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
        }
        .frame(width: width, alignment: .leading)
        .contentShape(Rectangle())
    }
}

/// Genre and sort choices above the album covers.
private struct AlbumFilterBar: View {
    let shownCount: Int

    @EnvironmentObject private var model: AppModel

    var body: some View {
        HStack(spacing: 14) {
            Picker("Genre", selection: $model.albumGenre) {
                Text("All Genres").tag(String?.none)
                Divider()
                ForEach(AlbumBrowsing.genres(in: model.albums)) { choice in
                    Text("\(choice.name) (\(choice.albumCount))")
                        .tag(String?.some(choice.name))
                }
            }
            .fixedSize()
            Picker("Sort by", selection: $model.albumSort) {
                ForEach(AlbumSort.allCases) { Text($0.title).tag($0) }
            }
            .fixedSize()
            if model.albumGenre != nil {
                Button("Show All") { model.albumGenre = nil }
                    .buttonStyle(.link)
            }
            Spacer()
            Text(shownCount == 1 ? "1 album" : "\(StreamSR11Format.count(shownCount)) albums")
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .lineLimit(1)
        }
        .pickerStyle(.menu)
        .rebuiltForLightOrDark()
    }
}

struct AlbumsGridView: View {
    @EnvironmentObject private var model: AppModel
    @State private var artworkAlbum: AlbumSummary?

    private let columns = [
        GridItem(
            .adaptive(minimum: TATheme.minCard, maximum: TATheme.maxCard),
            spacing: TATheme.gridSpacing,
            alignment: .top
        ),
    ]

    var body: some View {
        ScrollView {
            if model.albums.isEmpty {
                if model.isLoading {
                    LoadingView(message: "Loading albums…")
                } else {
                    EmptyStateView(
                        title: "No albums",
                        systemImage: "rectangle.stack",
                        message: "The catalogue does not contain any albums.",
                    )
                }
            } else {
                let shown = AlbumBrowsing.arrange(
                    model.albums, genre: model.albumGenre, sort: model.albumSort,
                )
                AlbumFilterBar(shownCount: shown.count)
                    .padding(.horizontal, TATheme.pagePadding)
                    .padding(.top, TATheme.pagePadding - 8)
                LazyVGrid(columns: columns, alignment: .leading, spacing: 26) {
                    ForEach(shown) { album in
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
                            Button("Find Artwork…") {
                                artworkAlbum = album
                            }
                        }
                    }
                }
                .padding(TATheme.pagePadding)
            }
        }
        .background(.pageFill)
        .navigationTitle("Albums")
        .sheet(item: $artworkAlbum) { album in
            ArtworkEnrichmentSheet(album: album)
                .environmentObject(model)
                .themedPresentation()
        }
    }
}
