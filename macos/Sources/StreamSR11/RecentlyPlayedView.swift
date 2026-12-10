import SwiftUI
import StreamSR11Core

/// Albums and songs Stream SR11 saw playing, newest first.
struct RecentlyPlayedView: View {
    @EnvironmentObject private var model: AppModel
    @State private var confirmClear = false

    var body: some View {
        Group {
            if let history = model.playHistory {
                if history.tracks.isEmpty {
                    EmptyStateView(
                        title: "Nothing played yet",
                        systemImage: "clock",
                        message: "Songs appear here after about 30 seconds of listening while Stream SR11 is connected.",
                    )
                } else {
                    content(history)
                }
            } else if let message = model.userLibraryMessage {
                InlineErrorView(message: message) {
                    Task { await model.loadPlayHistory() }
                }
            } else {
                LoadingView(message: "Loading history…")
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task {
            // Keep the open page up to date while music plays.
            while !Task.isCancelled {
                await model.loadPlayHistory()
                try? await Task.sleep(nanoseconds: 15_000_000_000)
            }
        }
        .confirmationDialog(
            "Clear the play history?", isPresented: $confirmClear,
        ) {
            Button("Clear History", role: .destructive) {
                Task { await model.clearPlayHistory() }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This removes the list of songs you have played from this Mac. It cannot be undone. Your music and favourites are not affected.")
        }
    }

    private func content(_ history: PlayHistoryResponse) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 30) {
                UserLibraryNotice()
                if !history.albums.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        SectionHeader(title: "Albums")
                        AlbumCardGrid(albums: history.albums.map(\.album))
                    }
                }
                VStack(alignment: .leading, spacing: 12) {
                    HStack(alignment: .firstTextBaseline) {
                        SectionHeader(title: "Songs")
                        Spacer()
                        Button("Clear History…") { confirmClear = true }
                            .buttonStyle(.link)
                    }
                    RowList(items: history.tracks) { played in
                        row(played)
                    }
                }
            }
            .padding(TATheme.pagePadding)
        }
    }

    @ViewBuilder
    private func row(_ played: PlayedTrack) -> some View {
        let time = PlayedTime.text(played.playedAt)
        if let track = played.track {
            SearchTrackRow(track: track, detail: time)
        } else {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(played.title)
                        .font(.system(size: 13, weight: .medium))
                    Text([played.artist, played.album].compactMap { $0 }
                        .joined(separator: " · "))
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
                .lineLimit(1)
                Spacer()
                Text(time)
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .help("This song is not in the current library")
        }
    }
}
