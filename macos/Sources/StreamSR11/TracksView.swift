import SwiftUI
import StreamSR11Core

struct TracksView: View {
    @EnvironmentObject private var model: AppModel
    @State private var selection: TrackSummary.ID?

    var body: some View {
        VStack(spacing: 0) {
            if model.tracks.isEmpty {
                if model.isLoading {
                    LoadingView(message: "Loading tracks…")
                } else {
                    EmptyStateView(
                        title: "No tracks",
                        systemImage: "music.note.list",
                        message: "The catalogue does not contain any tracks.",
                    )
                }
            } else {
                GeometryReader { proxy in
                    trackTable(width: proxy.size.width)
                }
            }
            footer
        }
        .navigationTitle("Tracks")
        .toolbar {
            ToolbarItem(placement: .secondaryAction) {
                Picker(
                    "Sort",
                    selection: Binding(
                        get: { model.trackSort },
                        set: { model.setTrackSort($0) },
                    ),
                ) {
                    Text("Title").tag("title")
                    Text("Catalogue").tag("catalogue")
                }
                .pickerStyle(.menu)
                .rebuiltForLightOrDark()
            }
        }
    }

    private func trackTable(width: CGFloat) -> some View {
        // Separate layouts also work on macOS 14.0–14.3, before optional columns.
        Group {
            if width < 860 {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: true)
                    durationColumn
                }
            } else if width < 1040 {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: false)
                    artistColumns
                    durationColumn
                }
            } else {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: false)
                    artistColumns
                    durationColumn
                    TableColumn("Quality") { track in
                        Text(StreamSR11Format.quality(track) ?? "—")
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    .width(120)
                    TableColumn("Bitrate") { track in
                        Text(StreamSR11Format.bitrate(track.bitRateKbps) ?? "—")
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    .width(90)
                }
            }
        }
        .tableStyle(.inset(alternatesRowBackgrounds: false))
        .scrollContentBackground(.hidden)
        .contextMenu(
            forSelectionType: TrackSummary.ID.self,
        ) { selection in
            Button("Play") {
                playSelection(selection)
            }
            .disabled(selection.isEmpty || !model.canPlay)
            Button("Play Next") {
                if let track = selectedTrack(selection) {
                    Task { await model.playNext(track) }
                }
            }
            .disabled(selection.isEmpty)
            Button("Add to Queue") {
                if let track = selectedTrack(selection) {
                    Task { await model.addTrackToQueue(track) }
                }
            }
            .disabled(selection.isEmpty)
            AddToPlaylistMenu(addition: PlaylistAddition(
                trackIDs: orderedIDs(selection),
                label: selection.count == 1
                    ? selectedTrack(selection)?.title
                    : "\(selection.count) songs",
            ))
        } primaryAction: { selection in
            playSelection(selection)
        }
    }

    @TableColumnBuilder<TrackSummary, Never>
    private func titleColumns(compact: Bool) -> some TableColumnContent<TrackSummary, Never> {
        TableColumn("#") { track in
            Text(number(track))
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
        }
        .width(36)
        TableColumn("Play") { track in
            PlayTrackButton(track: track)
        }
        .width(34)
        TableColumn("♥") { track in
            FavouriteButton(kind: .track, id: track.id)
        }
        .width(28)
        TableColumn("Title") { track in
            HStack(spacing: 8) {
                TrackArtwork(track: track, side: compact ? 32 : 24)
                VStack(alignment: .leading, spacing: 2) {
                    Text(track.title)
                    if compact {
                        Text([track.artist, track.album].compactMap { $0 }.joined(separator: " · "))
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                }
                .lineLimit(1)
                .padding(.vertical, compact ? 4 : 0)
            }
            .help([track.title, track.artist, track.album].compactMap { $0 }.joined(separator: " · "))
        }
        .width(min: 200, ideal: 300)
    }

    @TableColumnBuilder<TrackSummary, Never>
    private var artistColumns: some TableColumnContent<TrackSummary, Never> {
        TableColumn("Artist", value: \.artist)
        TableColumn("Album") { track in
            Text(track.album ?? "—")
                .foregroundStyle(.themeSecondary)
        }
    }

    @TableColumnBuilder<TrackSummary, Never>
    private var durationColumn: some TableColumnContent<TrackSummary, Never> {
        TableColumn("Duration") { track in
            Text(StreamSR11Format.duration(track.durationMs))
                .monospacedDigit()
        }
        .width(66)
    }

    private var footer: some View {
        HStack {
            Text(
                "\(StreamSR11Format.count(model.tracks.count)) of \(StreamSR11Format.count(model.tracksTotal)) tracks"
            )
            .font(.caption)
            .foregroundStyle(.themeSecondary)
            Spacer()
            if model.tracks.count < model.tracksTotal {
                Button(model.isLoadingMore ? "Loading…" : "Load More") {
                    Task { await model.loadMoreTracks() }
                }
                .disabled(model.isLoadingMore)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(.themePanel)
    }

    private func selectedTrack(_ selection: Set<TrackSummary.ID>) -> TrackSummary? {
        guard let id = selection.first else { return nil }
        return model.tracks.first(where: { $0.id == id })
    }

    /// The chosen songs in the order the table shows them.
    private func orderedIDs(_ selection: Set<TrackSummary.ID>) -> [Int] {
        model.tracks.filter { selection.contains($0.id) }.map(\.id)
    }

    private func playSelection(_ selection: Set<TrackSummary.ID>) {
        guard model.canPlay, let track = selectedTrack(selection) else { return }
        Task { await model.selectTrack(track) }
    }

    private func number(_ track: TrackSummary) -> String {
        guard let number = track.trackNumber else { return "·" }
        if let disc = track.discNumber, disc > 1 {
            return "\(disc)-\(number)"
        }
        return "\(number)"
    }
}
