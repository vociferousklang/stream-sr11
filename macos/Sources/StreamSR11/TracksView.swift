import SwiftUI
import StreamSR11Core

struct TracksView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette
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
                // Resolve the shared model here, where the environment is
                // known to be present, and hand it to every table cell.
                let cells = TableCellEnvironment(model: model, palette: palette)
                GeometryReader { proxy in
                    trackTable(width: proxy.size.width, cells: cells)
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

    private func trackTable(width: CGFloat, cells: TableCellEnvironment) -> some View {
        let model = cells.model
        // Separate layouts also work on macOS 14.0–14.3, before optional columns.
        return Group {
            if width < 860 {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: true, cells: cells)
                    durationColumn(cells: cells)
                }
            } else if width < 1040 {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: false, cells: cells)
                    artistColumns(cells: cells)
                    durationColumn(cells: cells)
                }
            } else {
                Table(model.tracks, selection: $selection) {
                    titleColumns(compact: false, cells: cells)
                    artistColumns(cells: cells)
                    durationColumn(cells: cells)
                    TableColumn("Quality") { track in
                        Text(StreamSR11Format.quality(track) ?? "—")
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                            .modifier(cells)
                    }
                    .width(120)
                    TableColumn("Bitrate") { track in
                        Text(StreamSR11Format.bitrate(track.bitRateKbps) ?? "—")
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                            .modifier(cells)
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
            // The menu belongs to the table, so it gets the same protection.
            Group {
                Button("Play") {
                    Self.playSelection(selection, model: model)
                }
                .disabled(selection.isEmpty || !model.canPlay)
                Button("Play Next") {
                    if let track = Self.selectedTrack(selection, model: model) {
                        Task { await model.playNext(track) }
                    }
                }
                .disabled(selection.isEmpty)
                Button("Add to Queue") {
                    if let track = Self.selectedTrack(selection, model: model) {
                        Task { await model.addTrackToQueue(track) }
                    }
                }
                .disabled(selection.isEmpty)
                AddToPlaylistMenu(addition: PlaylistAddition(
                    trackIDs: Self.orderedIDs(selection, model: model),
                    label: selection.count == 1
                        ? Self.selectedTrack(selection, model: model)?.title
                        : "\(selection.count) songs",
                ))
            }
            .modifier(cells)
        } primaryAction: { selection in
            Self.playSelection(selection, model: model)
        }
    }

    @TableColumnBuilder<TrackSummary, Never>
    private func titleColumns(compact: Bool, cells: TableCellEnvironment) -> some TableColumnContent<TrackSummary, Never> {
        TableColumn("#") { track in
            Text(Self.number(track))
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .modifier(cells)
        }
        .width(36)
        TableColumn("Play") { track in
            PlayTrackButton(track: track)
                .modifier(cells)
        }
        .width(34)
        TableColumn("♥") { track in
            FavouriteButton(kind: .track, id: track.id)
                .modifier(cells)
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
            .modifier(cells)
        }
        .width(min: 200, ideal: 300)
    }

    @TableColumnBuilder<TrackSummary, Never>
    private func artistColumns(cells: TableCellEnvironment) -> some TableColumnContent<TrackSummary, Never> {
        TableColumn("Artist", value: \.artist)
        TableColumn("Album") { track in
            Text(track.album ?? "—")
                .foregroundStyle(.themeSecondary)
                .modifier(cells)
        }
    }

    @TableColumnBuilder<TrackSummary, Never>
    private func durationColumn(cells: TableCellEnvironment) -> some TableColumnContent<TrackSummary, Never> {
        TableColumn("Duration") { track in
            Text(StreamSR11Format.duration(track.durationMs))
                .monospacedDigit()
                .modifier(cells)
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

    private static func selectedTrack(_ selection: Set<TrackSummary.ID>, model: AppModel) -> TrackSummary? {
        guard let id = selection.first else { return nil }
        return model.tracks.first(where: { $0.id == id })
    }

    /// The chosen songs in the order the table shows them.
    private static func orderedIDs(_ selection: Set<TrackSummary.ID>, model: AppModel) -> [Int] {
        model.tracks.filter { selection.contains($0.id) }.map(\.id)
    }

    @MainActor
    private static func playSelection(_ selection: Set<TrackSummary.ID>, model: AppModel) {
        guard model.canPlay, let track = selectedTrack(selection, model: model) else { return }
        Task { await model.selectTrack(track) }
    }

    private static func number(_ track: TrackSummary) -> String {
        guard let number = track.trackNumber else { return "·" }
        if let disc = track.discNumber, disc > 1 {
            return "\(disc)-\(number)"
        }
        return "\(number)"
    }
}

/// Gives a table cell or table menu the window's shared model and theme.
///
/// On macOS 27.3, scrolling a `Table` can update a cell while the objects
/// injected above the table are missing from it. A cell that then reads
/// `@EnvironmentObject` traps (the Build 18 crash, in `ArtworkImage`).
/// Injecting the same instance inside each cell keeps it available. This
/// never creates a second model. `macos/ui-checks` reproduces the fault.
struct TableCellEnvironment: ViewModifier {
    let model: AppModel
    let palette: SchemePalette

    func body(content: Content) -> some View {
        content
            .environmentObject(model)
            .environment(\.schemePalette, palette)
    }
}
