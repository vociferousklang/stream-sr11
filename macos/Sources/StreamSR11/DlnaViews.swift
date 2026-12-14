import SwiftUI
import StreamSR11Core

/// The DLNA servers on the home network.
struct DlnaServersView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        Group {
            switch model.dlnaSearch {
            case .notStarted, .searching:
                LoadingView(message: "Looking for DLNA servers on your network…")
            case .failed(let message):
                InlineErrorView(message: message) { search() }
            case .finished(let found) where found.servers.isEmpty:
                nothing(found.problem)
            case .finished(let found):
                servers(found.servers)
            }
        }
        .background(.pageFill)
        .task(id: model.backendSession) {
            // The first visit, or the helper has restarted and forgotten them.
            if model.dlnaSearch == .notStarted { search() }
        }
    }

    private func search() {
        Task { await model.searchDlna() }
    }

    private func nothing(_ problem: String?) -> some View {
        VStack(spacing: 14) {
            Image(systemName: "network")
                .font(.system(size: 30, weight: .light))
                .foregroundStyle(.themeSecondary)
            Text("No DLNA servers found")
                .font(.system(size: 17, weight: .semibold))
            Text("Check that your server is switched on, shares music and is on the same network as this Mac. If your Mac asked about devices on your local network, allow it, then search again.")
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
            if let problem {
                Text(problem)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                    .textSelection(.enabled)
            }
            Button("Search Again", action: search)
        }
        .frame(maxWidth: 440)
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func servers(_ servers: [DlnaServer]) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .top) {
                    SectionHeader(
                        title: "DLNA Servers",
                        subtitle: "Music shared by other devices on your home network. Turn the SR11's knob to DLNA to play it.",
                    )
                    Spacer(minLength: 20)
                    Button("Search Again", action: search)
                }
                DlnaRows(items: servers) { server in
                    NavigationLink(value: DlnaPlace(server: server)) {
                        DlnaRow(icon: "server.rack", title: server.name,
                                subtitle: server.model)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(TATheme.pagePadding)
        }
    }
}

/// One list on a server: albums as covers, anything else as rows.
struct DlnaListView: View {
    let place: DlnaPlace

    @EnvironmentObject private var model: AppModel
    // Not observed, as that would draw the whole list again every second.
    private var player: DlnaPlayerModel { model.dlnaPlayer }
    @State private var listing = DlnaListing()
    @State private var errorMessage: String?
    @State private var isLoading = false

    private let covers = [
        GridItem(.adaptive(minimum: TATheme.minCard, maximum: TATheme.maxCard),
                 spacing: TATheme.gridSpacing, alignment: .top),
    ]

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 22) {
                header
                if !listing.folders.isEmpty { folders }
                if !listing.songs.isEmpty { songs }
                footer
            }
            .padding(TATheme.pagePadding)
        }
        .background(.pageFill)
        .navigationTitle(place.title)
        .task { if !listing.isStarted { await loadMore() } }
    }

    @ViewBuilder
    private var header: some View {
        if place.isAlbum {
            HStack(alignment: .bottom, spacing: 24) {
                DlnaArtwork(key: place.art ?? listing.songs.lazy.compactMap(\.art).first,
                            name: place.title, artist: place.subtitle)
                    .frame(width: 200, height: 200)
                VStack(alignment: .leading, spacing: 8) {
                    Text(place.title)
                        .font(.system(size: 28, weight: .semibold))
                        .lineLimit(3)
                    if let artist = place.subtitle {
                        Text(artist).font(.title3).foregroundStyle(.themeSecondary)
                    }
                    Text(place.server.name).font(.callout).foregroundStyle(.themeTertiary)
                    HStack(spacing: 10) {
                        playButtons
                        if let album = DlnaFavourite(album: place) {
                            DlnaFavouriteButton(item: album, size: 16)
                        }
                    }
                    .padding(.top, 4)
                }
                Spacer(minLength: 0)
            }
        } else {
            HStack(alignment: .top) {
                SectionHeader(
                    title: place.title,
                    subtitle: place.objectID == "0" ? place.server.model : place.server.name,
                )
                Spacer(minLength: 20)
                playButtons
            }
        }
    }

    @ViewBuilder
    private var playButtons: some View {
        if !listing.songs.isEmpty {
            HStack(spacing: 10) {
                Button { send(.play(place, position: nil)) } label: {
                    Label("Play", systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                Button("Add to Queue") {
                    send(.add(place, position: nil, upcoming: false))
                }
            }
        }
    }

    private func send(_ command: DlnaCommand) {
        Task { await player.send(command) }
    }

    @ViewBuilder
    private var folders: some View {
        if listing.showsCovers {
            LazyVGrid(columns: covers, alignment: .leading,
                      spacing: TATheme.gridSpacing) {
                ForEach(listing.folders) { folder in
                    link(folder) { cover(folder) }
                }
            }
        } else {
            DlnaRows(items: listing.folders) { folder in
                link(folder) {
                    DlnaRow(icon: icon(folder.kind), title: folder.title,
                            subtitle: folder.subtitle)
                }
            }
        }
    }

    private func link(_ folder: DlnaFolder,
                      @ViewBuilder label: () -> some View) -> some View {
        let inside = DlnaPlace(server: place.server, folder: folder)
        return NavigationLink(value: inside, label: label)
            .buttonStyle(.plain)
            .contextMenu {
                // Other folders usually hold more folders, not songs.
                if folder.kind == .album || folder.kind == .playlist {
                    Button("Play") { send(.play(inside, position: nil)) }
                    Button("Play Next") {
                        send(.add(inside, position: nil, upcoming: true))
                    }
                    Button("Add to Queue") {
                        send(.add(inside, position: nil, upcoming: false))
                    }
                }
                if let album = DlnaFavourite(album: inside) {
                    Divider()
                    DlnaFavouriteMenuButton(item: album)
                }
            }
    }

    private func cover(_ folder: DlnaFolder) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            DlnaArtwork(key: folder.art, name: folder.title, artist: folder.subtitle)
                .aspectRatio(1, contentMode: .fit)
            Text(folder.title)
                .font(.system(size: 13, weight: .semibold))
                .lineLimit(1)
            if let subtitle = folder.subtitle {
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private func icon(_ kind: DlnaFolder.Kind) -> String {
        switch kind {
        case .album: return "rectangle.stack"
        case .artist: return "music.mic"
        case .genre: return "guitars"
        case .playlist: return "music.note.list"
        case .folder: return "folder"
        }
    }

    private var songs: some View {
        DlnaRows(items: listing.songs) { song in
            HStack(spacing: 12) {
                Text(number(song))
                    .font(.system(size: 11, weight: .medium))
                    .monospacedDigit()
                    .foregroundStyle(.themeSecondary)
                    .frame(width: 30, alignment: .trailing)
                VStack(alignment: .leading, spacing: 2) {
                    Text(song.title).font(.system(size: 13)).lineLimit(1)
                    if let details = details(song) {
                        Text(details)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 12)
                if let quality = song.quality {
                    Text(quality).font(.caption).foregroundStyle(.themeSecondary)
                }
                Text(StreamSR11Format.duration(song.durationMs))
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(.themeSecondary)
                    .frame(width: 52, alignment: .trailing)
                DlnaFavouriteButton(item: DlnaFavourite(song: song, in: place), size: 12)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .contentShape(Rectangle())
            .onTapGesture(count: 2) { send(.play(place, position: song.position)) }
            .help("Double-click to play from here")
            .contextMenu {
                Button("Play from Here") { send(.play(place, position: song.position)) }
                Button("Play Next") {
                    send(.add(place, position: song.position, upcoming: true))
                }
                Button("Add to Queue") {
                    send(.add(place, position: song.position, upcoming: false))
                }
                Divider()
                DlnaFavouriteMenuButton(item: DlnaFavourite(song: song, in: place))
            }
            .accessibilityElement(children: .combine)
            .accessibilityAction { send(.play(place, position: song.position)) }
        }
    }

    private func number(_ song: DlnaSong) -> String {
        // Track numbers only mean something within an album.
        place.isAlbum ? String(song.trackNumber ?? song.position + 1)
            : String(song.position + 1)
    }

    private func details(_ song: DlnaSong) -> String? {
        let parts = place.isAlbum
            ? [song.artist == place.subtitle ? nil : song.artist]
            : [song.artist, song.album]
        let text = parts.compactMap { $0 }.joined(separator: " · ")
        return text.isEmpty ? nil : text
    }

    @ViewBuilder
    private var footer: some View {
        if let errorMessage {
            InlineErrorView(message: errorMessage) { Task { await loadMore() } }
        } else if listing.nextOffset != nil {
            // Lazy: appears, and so reads the next page, when scrolled to.
            HStack { Spacer(); ProgressView().controlSize(.small); Spacer() }
                .padding(.vertical, 12)
                .id(listing.nextOffset)
                .onAppear { Task { await loadMore() } }
        } else if listing.isEmpty {
            EmptyStateView(
                title: "No music here", systemImage: "music.note",
                message: listing.otherCount > 0
                    ? "This list only has photos, videos or other files."
                    : "The server says this list is empty.",
            )
            .frame(minHeight: 260)
        }
    }

    private func loadMore() async {
        guard !isLoading, let offset = listing.nextOffset else { return }
        isLoading = true
        defer { isLoading = false }
        do {
            let page = try await model.dlnaPage(place, offset: offset)
            errorMessage = nil
            listing.add(page)
        } catch {
            if !Task.isCancelled { errorMessage = error.localizedDescription }
        }
    }
}

/// Rows in one rounded box with lines between them.
private struct DlnaRows<Item: Identifiable, Row: View>: View {
    let items: [Item]
    @ViewBuilder let row: (Item) -> Row

    var body: some View {
        LazyVStack(spacing: 0) {
            ForEach(items) { item in
                row(item)
                if item.id != items.last?.id {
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

private struct DlnaRow: View {
    let icon: String
    let title: String
    let subtitle: String?

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 14))
                .foregroundStyle(.themeSecondary)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13)).lineLimit(1)
                if let subtitle {
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                        .lineLimit(1)
                }
            }
            Spacer()
            Image(systemName: "chevron.right")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.themeTertiary)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}

struct DlnaArtwork: View {
    let key: String?
    let name: String
    var artist: String? = nil
    var radius = TATheme.cardRadius
    var cachedOnly = false

    @EnvironmentObject private var model: AppModel
    @State private var image: NSImage?

    var body: some View {
        // The placeholder sets the size, so a cover that is not square
        // cannot push the page apart.
        ArtworkPlaceholder(name: name, artist: artist)
            .overlay {
                if let image {
                    Image(nsImage: image)
                        .resizable()
                        .interpolation(.high)
                        .scaledToFill()
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .stroke(.themeEdge, lineWidth: 1)
            )
            .task(id: key) {
                image = nil
                guard let key else { return }
                let loaded = await model.dlnaArt(key, cachedOnly: cachedOnly)
                guard !Task.isCancelled else { return }
                image = loaded
            }
    }
}
