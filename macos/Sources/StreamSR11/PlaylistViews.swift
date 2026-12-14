import SwiftUI
import StreamSR11Core

/// Every saved playlist, with New Playlist.
struct PlaylistsView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        Group {
            if let playlists = model.playlists {
                content(playlists)
            } else if let message = model.playlistMessage {
                InlineErrorView(message: message) {
                    Task { await model.loadPlaylists() }
                }
            } else {
                LoadingView(message: "Loading playlists…")
            }
        }
        .background(.pageFill)
    }

    private func content(_ playlists: [PlaylistSummary]) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .top) {
                    SectionHeader(
                        title: "Playlists",
                        subtitle: "Saved on this Mac. Add albums and songs from their right-click menus.",
                    )
                    Spacer(minLength: 20)
                    Button {
                        model.playlistDraft = PlaylistAddition()
                    } label: {
                        Label("New Playlist", systemImage: "plus")
                    }
                }
                PlaylistNotice()
                if playlists.isEmpty {
                    EmptyStateView(
                        title: "No playlists yet",
                        systemImage: "music.note.list",
                        message: "Choose New Playlist, or right-click an album or song and choose Add to Playlist.",
                    )
                    .frame(minHeight: 300)
                } else {
                    RowList(items: playlists) { row($0) }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(TATheme.pagePadding)
        }
    }

    private func row(_ playlist: PlaylistSummary) -> some View {
        NavigationLink(value: playlist) {
            HStack(spacing: 12) {
                PlaylistCover(name: playlist.name)
                    .frame(width: 40, height: 40)
                VStack(alignment: .leading, spacing: 2) {
                    Text(playlist.name)
                        .font(.system(size: 13, weight: .medium))
                        .lineLimit(1)
                    Text(playlist.countText)
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(.themeTertiary)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .contextMenu { PlaylistEditMenu(playlist: playlist) }
        .accessibilityElement(children: .combine)
    }
}

/// One playlist: play it, rename or delete it, reorder or remove songs.
struct PlaylistDetailView: View {
    let summary: PlaylistSummary

    @EnvironmentObject private var model: AppModel
    @State private var detail: PlaylistDetail?
    @State private var loadError: String?
    @State private var isChanging = false
    @State private var loadID = UUID()

    var body: some View {
        Group {
            if let detail {
                content(detail)
            } else if let loadError {
                InlineErrorView(message: loadError) { Task { await load() } }
            } else {
                LoadingView(message: "Loading \(summary.name)…")
            }
        }
        .background(.pageFill)
        .navigationTitle(detail?.name ?? summary.name)
        .task(id: model.catalogueSession) { await load() }
        // Renamed, or songs added from elsewhere.
        .onChange(of: model.playlists) { _, new in
            guard let new, let current = new.first(where: { $0.id == summary.id }),
                  current != detail?.summary, !isChanging else { return }
            Task { await load() }
        }
    }

    private func load() async {
        let request = UUID()
        loadID = request
        do {
            let value = try await model.playlist(summary.id)
            guard request == loadID, !Task.isCancelled else { return }
            detail = value
            loadError = nil
        } catch {
            guard request == loadID, !Task.isCancelled else { return }
            loadError = error.localizedDescription
        }
    }

    /// One change; the page shows its answer.
    private func change(_ step: @escaping (StreamSR11APIClient) async throws -> PlaylistDetail) {
        guard !isChanging else { return }
        isChanging = true
        let request = UUID()
        loadID = request
        Task {
            let value = await model.changePlaylist(step)
            isChanging = false
            guard loadID == request, let value else { return }
            detail = value
            if let current = model.playlists?.first(where: { $0.id == summary.id }),
               current != value.summary { await load() }
        }
    }

    private func content(_ detail: PlaylistDetail) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                header(detail)
                PlaylistNotice()
                if detail.songs.isEmpty {
                    EmptyStateView(
                        title: "This playlist is empty",
                        systemImage: "music.note.list",
                        message: "Right-click an album or song and choose Add to Playlist.",
                    )
                    .frame(minHeight: 260)
                } else {
                    songs(detail)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(TATheme.pagePadding)
        }
    }

    private func header(_ detail: PlaylistDetail) -> some View {
        HStack(alignment: .bottom, spacing: 24) {
            PlaylistCover(name: detail.name, track: detail.playable.first)
                .frame(width: 180, height: 180)
            VStack(alignment: .leading, spacing: 8) {
                Text("Playlist")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.themeSecondary)
                Text(detail.name)
                    .font(.system(size: 28, weight: .semibold))
                    .lineLimit(3)
                Text(facts(detail))
                    .font(.callout)
                    .foregroundStyle(.themeSecondary)
                HStack(spacing: 8) {
                    Button {
                        Task { await model.playPlaylist(detail) }
                    } label: {
                        Label("Play", systemImage: "play.fill")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(detail.playable.isEmpty || !model.connectionState.isConnected
                              || model.isQueueCommandInFlight)
                    .help(model.connectionState.isConnected
                          ? "Replace the play queue with this playlist and play it"
                          : "Connect to the SR11 to play")
                    PlaylistEditMenu(playlist: detail.summary, style: .buttons)
                }
                .controlSize(.small)
                .padding(.top, 4)
            }
            Spacer(minLength: 0)
        }
    }

    private func facts(_ detail: PlaylistDetail) -> String {
        var parts = [detail.summary.countText]
        if detail.durationMs > 0 {
            parts.append(StreamSR11Format.duration(detail.durationMs))
        }
        if detail.missingCount > 0 {
            parts.append("\(detail.missingCount) unavailable")
        }
        return parts.joined(separator: " · ")
    }

    private func songs(_ detail: PlaylistDetail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionHeader(
                title: "Songs",
                subtitle: "Drag to reorder · double-click to play from a song",
            )
            RowList(items: detail.songs) { index, song in
                row(song, index: index, detail: detail)
            }
        }
    }

    private func row(_ song: PlaylistSong, index: Int, detail: PlaylistDetail) -> some View {
        let canPlay = song.track != nil && model.connectionState.isConnected
        return HStack(spacing: 12) {
            Text("\(index + 1)")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .frame(width: 24, alignment: .trailing)
            if let track = song.track {
                TrackArtwork(track: track, side: 36)
            } else {
                ArtworkPlaceholder(name: song.album ?? song.title, artist: song.artist)
                    .frame(width: 36, height: 36)
                    .clipShape(RoundedRectangle(cornerRadius: 4, style: .continuous))
                    .opacity(0.5)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(song.title)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                Text([song.artist, song.album].compactMap { $0 }.joined(separator: " · "))
                    .font(.system(size: 11))
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
            .opacity(song.track == nil ? 0.55 : 1)
            Spacer()
            if song.track == nil {
                Text("Unavailable")
                    .font(.caption2)
                    .foregroundStyle(.themeSecondary)
                    .help("No unique match in the library. If several recordings share this name, remove this entry and add the intended recording again.")
            }
            Text(StreamSR11Format.duration(song.track?.durationMs))
                .font(.system(size: 12))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .frame(width: 52, alignment: .trailing)
            Button {
                change { try await $0.removeFromPlaylist(detail.id, entry: song.entry) }
            } label: {
                Image(systemName: "minus.circle").font(.system(size: 11))
            }
            .buttonStyle(.borderless)
            .help("Remove from this playlist")
            .accessibilityLabel("Remove from this playlist")
            .disabled(isChanging)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 7)
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            if canPlay { Task { await model.playPlaylist(detail, from: song.entry) } }
        }
        .draggable(String(song.entry))
        .dropDestination(for: String.self) { items, _ in
            guard let dragged = items.first.flatMap(Int.init),
                  dragged != song.entry,
                  detail.songs.contains(where: { $0.entry == dragged }) else { return false }
            // The dragged song takes the place of the one it is dropped on.
            change { try await $0.movePlaylistSong(detail.id, entry: dragged, to: index) }
            return true
        }
        .contextMenu {
            Button("Play from Here") {
                Task { await model.playPlaylist(detail, from: song.entry) }
            }
            .disabled(!canPlay)
            Button("Add to Queue") {
                if let track = song.track { Task { await model.addTrackToQueue(track) } }
            }
            .disabled(song.track == nil)
            Divider()
            Button("Move Up") {
                change { try await $0.movePlaylistSong(detail.id, entry: song.entry, to: index - 1) }
            }
            .disabled(index == 0)
            Button("Move Down") {
                change { try await $0.movePlaylistSong(detail.id, entry: song.entry, to: index + 1) }
            }
            .disabled(index == detail.songs.count - 1)
            Button("Remove from Playlist") {
                change { try await $0.removeFromPlaylist(detail.id, entry: song.entry) }
            }
        }
    }
}

/// Rename… and Delete…, as menu items or as buttons.
struct PlaylistEditMenu: View {
    enum Style { case menu, buttons }

    let playlist: PlaylistSummary
    var style: Style = .menu

    @EnvironmentObject private var model: AppModel
    @State private var isRenaming = false
    @State private var newName = ""
    @State private var isDeleting = false

    var body: some View {
        Group {
            if style == .buttons {
                Button { startRename() } label: { Label("Rename…", systemImage: "pencil") }
                Button(role: .destructive) { isDeleting = true } label: {
                    Label("Delete…", systemImage: "trash")
                }
            } else {
                Button("Rename…") { startRename() }
                Button("Delete…", role: .destructive) { isDeleting = true }
            }
        }
        .alert("Rename Playlist", isPresented: $isRenaming) {
            TextField("Name", text: $newName)
            Button("Rename") {
                let name = newName
                Task {
                    await model.changePlaylist { try await $0.renamePlaylist(playlist.id, name: name) }
                }
            }
            .disabled(newName.trimmingCharacters(in: .whitespaces).isEmpty)
            Button("Cancel", role: .cancel) {}
        }
        .confirmationDialog(
            "Delete “\(playlist.name)”?", isPresented: $isDeleting,
        ) {
            Button("Delete Playlist", role: .destructive) {
                Task {
                    let deleted: PlaylistsResponse? = await model.changePlaylist {
                        try await $0.deletePlaylist(playlist.id)
                    }
                    // Leave the page of a playlist that is gone.
                    if deleted != nil, model.section == .playlists, !model.navigationPath.isEmpty {
                        model.navigationPath = NavigationPath()
                    }
                }
            }
        } message: {
            Text("The songs stay in your library. This cannot be undone.")
        }
    }

    private func startRename() {
        newName = playlist.name
        isRenaming = true
    }
}

/// "Add to Playlist" with every playlist and New Playlist…, for the
/// right-click menus of albums and songs.
struct AddToPlaylistMenu: View {
    let addition: PlaylistAddition
    /// With an icon, for a page's buttons.
    var asButton = false

    @EnvironmentObject private var model: AppModel

    var body: some View {
        Menu {
            items
        } label: {
            if asButton {
                Label("Add to Playlist", systemImage: "music.note.list")
            } else {
                Text("Add to Playlist")
            }
        }
        .disabled(addition.isEmpty)
    }

    @ViewBuilder
    private var items: some View {
        Group {
            Button("New Playlist…") { model.playlistDraft = addition }
            if let playlists = model.playlists, !playlists.isEmpty {
                Divider()
                ForEach(playlists) { playlist in
                    Button(playlist.name) {
                        Task { await model.addToPlaylist(playlist, addition) }
                    }
                }
            }
        }
    }
}

/// Asks for a name, then makes the playlist with what it starts with.
struct NewPlaylistSheet: View {
    let addition: PlaylistAddition

    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var isSaving = false
    @FocusState private var focused: Bool

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("New Playlist").font(.headline)
            if let label = addition.label {
                Text("Starts with \(label).")
                    .font(.callout)
                    .foregroundStyle(.themeSecondary)
            }
            TextField("Name", text: $name)
                .textFieldStyle(.roundedBorder)
                .focused($focused)
                .onSubmit(save)
            if let message = model.playlistMessage {
                Text(message).font(.caption).foregroundStyle(.orange)
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Create", action: save)
                    .keyboardShortcut(.defaultAction)
                    .disabled(trimmed.isEmpty || isSaving)
            }
        }
        .padding(20)
        .frame(width: 360)
        .onAppear {
            model.playlistMessage = nil
            focused = true
        }
    }

    private func save() {
        guard !trimmed.isEmpty, !isSaving else { return }
        isSaving = true
        Task {
            let made = await model.createPlaylist(named: trimmed, with: addition)
            isSaving = false
            if made != nil { dismiss() }
        }
    }
}

/// The first song's cover, or a pattern drawn from the name.
struct PlaylistCover: View {
    let name: String
    var track: TrackSummary? = nil

    var body: some View {
        Group {
            if let track {
                ArtworkImage(albumID: track.albumId, name: track.album ?? track.title,
                             artist: track.albumArtist ?? track.artist, cornerRadius: 6)
            } else {
                ArtworkPlaceholder(name: name, artist: nil)
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
            }
        }
        .overlay(alignment: .bottomTrailing) {
            Image(systemName: "music.note.list")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.white)
                .padding(4)
                .background(.black.opacity(0.45), in: RoundedRectangle(cornerRadius: 4))
                .padding(4)
        }
        .accessibilityHidden(true)
    }
}

/// Says when a playlist could not be read, saved or played.
struct PlaylistNotice: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        if let message = model.playlistMessage {
            Label(message, systemImage: "exclamationmark.triangle")
                .font(.callout)
                .foregroundStyle(.orange)
        }
    }
}
