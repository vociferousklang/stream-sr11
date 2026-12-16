import SwiftUI
import StreamSR11Core

struct QueueView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                header
                if let queue = model.queue, !queue.entries.isEmpty {
                    controls(queue)
                    queueList(queue)
                } else if model.isQueueCommandInFlight {
                    LoadingView(message: "Updating the play queue…")
                        .frame(minHeight: 220)
                } else {
                    EmptyStateView(
                        title: "Play queue is empty",
                        systemImage: "list.bullet",
                        message: "Use Play Album or Add to Queue from an album or track.",
                    )
                    .frame(minHeight: 260)
                }
                if let message = model.queueMessage, !message.isEmpty {
                    Text(message)
                        .font(.caption)
                        .foregroundStyle(model.queue?.uncertain == true ? AnyShapeStyle(Color.orange) : AnyShapeStyle(.themeSecondary))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(TATheme.pagePadding + 4)
        }
        .background(.pageFill)
        .navigationTitle("Play Queue")
        .task { await model.refreshQueue() }
    }

    private var header: some View {
        HStack(alignment: .bottom, spacing: 20) {
            if let current = model.queue?.current {
                ArtworkImage(
                    albumID: current.albumId,
                    name: current.album ?? current.title, artist: current.artist,
                    cornerRadius: 10,
                )
                .frame(width: 132, height: 132)
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(.themePanel)
                    Image(systemName: "music.note.list")
                        .font(.system(size: 28, weight: .light))
                        .foregroundStyle(.themeSecondary)
                }
                .frame(width: 132, height: 132)
            }
            VStack(alignment: .leading, spacing: 5) {
                Text("Play Queue")
                    .font(.system(size: 30, weight: .semibold))
                if let current = model.queue?.current {
                    if let caption = model.queue?.currentEntryCaption {
                        Text(caption)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    Text(current.title)
                        .font(.title3.weight(.medium))
                    Text(current.artist)
                        .foregroundStyle(.themeSecondary)
                    if let album = current.album {
                        Text(album)
                            .font(.callout)
                            .foregroundStyle(.themeTertiary)
                    }
                } else if let requested = model.queue?.requested {
                    Text("Starting \(requested.title)…")
                        .font(.title3.weight(.medium))
                        .foregroundStyle(.themeSecondary)
                } else {
                    Text("Nothing is playing from the queue")
                        .foregroundStyle(.themeSecondary)
                }
                if let queue = model.queue {
                    HStack(spacing: 8) {
                        Label(queue.statusText(connected: model.connectionState.isConnected),
                              systemImage: queueStatusIcon(queue))
                            .font(.caption)
                            .foregroundStyle(queueStatusColor(queue))
                        Text(
                            "\(queue.entries.count) entries · \(queue.mode == "album_native" ? "album order" : "custom queue")"
                        )
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                    }
                }
            }
            Spacer()
        }
    }

    private func controls(_ queue: QueueSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 16) {
                    transport(queue).fixedSize()
                    Spacer(minLength: 0)
                    queueActions(queue).fixedSize()
                }
                VStack(alignment: .leading, spacing: 8) {
                    transport(queue)
                    queueActions(queue)
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            Text("Repeat applies to manual skips. The SR11 may follow its own order or keep playing after the queue ends.")
                .font(.caption)
                .foregroundStyle(.themeSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func transport(_ queue: QueueSnapshot) -> some View {
        HStack(spacing: 8) {
            Group {
                Button {
                    Task { await model.queuePlay() }
                } label: {
                    Label("Play Queue", systemImage: "play.fill")
                }
                Button {
                    Task { await model.queuePrevious() }
                } label: {
                    Image(systemName: "backward.fill")
                }
                .accessibilityLabel("Previous queue track")
                .help("Previous queue track")
                Button {
                    Task { await model.queueNext() }
                } label: {
                    Image(systemName: "forward.fill")
                }
                .accessibilityLabel("Next queue track")
                .help("Next queue track")
            }
            .disabled(!model.canPlayQueue)
            Toggle(isOn: Binding(
                get: { queue.shuffle },
                set: { enabled in Task { await model.queueSetShuffle(enabled) } }
            )) {
                Label(queue.shuffleLabel, systemImage: "shuffle")
            }
            .toggleStyle(.button)
            .help("Shuffle the queue. The SR11 may still advance in its own order.")
            .accessibilityValue(queue.shuffle ? "On" : "Off")
            .disabled(model.isQueueCommandInFlight)

            Picker("Repeat", selection: Binding(
                get: { queue.repeatMode },
                set: { mode in Task { await model.queueSetRepeat(mode) } }
            )) {
                Text("Off").tag("off")
                Text("One").tag("one")
                Text("All").tag("all")
            }
            .pickerStyle(.menu)
            .rebuiltForLightOrDark()
            .frame(width: 132)
            .disabled(model.isQueueCommandInFlight)
            .help("Repeat affects manual Next and Previous only.")
        }
    }

    private func queueActions(_ queue: QueueSnapshot) -> some View {
        HStack(spacing: 8) {
            Button("Detach Queue") {
                Task { await model.queueDetachForExternalSelection() }
            }
            .help("Stop following the queue. The SR11 keeps playing.")
            .accessibilityHint("The SR11 keeps playing.")
            .disabled(!queue.active || model.isQueueCommandInFlight)

            Button("Clear Upcoming") {
                Task { await model.queueClearUpcoming() }
            }
            .disabled(model.isQueueCommandInFlight || queue.currentEntryId == nil)

            Button("Clear", role: .destructive) {
                Task { await model.queueClear() }
            }
            .disabled(model.isQueueCommandInFlight)
        }
    }

    private func queueStatusIcon(_ queue: QueueSnapshot) -> String {
        if queue.uncertain { return "exclamationmark.triangle.fill" }
        if queue.completed { return "checkmark.circle" }
        if queue.detached { return "arrow.triangle.branch" }
        if !queue.active { return "pause.circle" }
        if !model.connectionState.isConnected { return "bolt.horizontal.circle" }
        return "play.circle.fill"
    }

    private func queueStatusColor(_ queue: QueueSnapshot) -> Color {
        if queue.uncertain { return .orange }
        if queue.completed { return .secondary }
        if queue.detached { return .orange }
        if !queue.active || !model.connectionState.isConnected { return .secondary }
        return .green
    }

    private func queueList(_ queue: QueueSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionHeader(
                title: "Tracks",
                subtitle: "Drag to reorder · double-click to play",
            )
            LazyVStack(spacing: 0) {
                ForEach(Array(queue.entries.enumerated()), id: \.element.entryId) { index, entry in
                    row(entry, index: index, queue: queue)
                    if index < queue.entries.count - 1 {
                        Divider().padding(.leading, 74)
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

    private func row(_ entry: QueueEntry, index: Int,
                     queue: QueueSnapshot) -> some View {
        let role = queue.role(of: entry.entryId, connected: model.connectionState.isConnected)
        let isCurrent = role == .playing
        let canPlay = model.canPlayQueueEntry(entry)
        return HStack(spacing: 12) {
            Text("\(index + 1)")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .frame(width: 24, alignment: .trailing)
            ArtworkImage(
                albumID: entry.albumId,
                name: entry.album ?? entry.title, artist: entry.artist,
                cornerRadius: 4,
            )
            .frame(width: 40, height: 40)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(entry.title)
                        .font(.system(size: 13, weight: isCurrent ? .semibold : .medium))
                        .lineLimit(1)
                    if isCurrent {
                        Image(systemName: "speaker.wave.2.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(Color(palette.scheme == .neonFrost && palette.usesFrost ? palette.progressFill : palette.accent))
                    } else if role == .lastFromQueue {
                        Text("Last from queue")
                            .font(.caption2)
                            .foregroundStyle(.themeSecondary)
                    }
                    if entry.stale {
                        Label("Unavailable", systemImage: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                    }
                }
                Text(entry.artist)
                    .font(.system(size: 11))
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
            Spacer()
            if let album = entry.album {
                Text(album)
                    .font(.caption)
                    .foregroundStyle(.themeTertiary)
                    .lineLimit(1)
                    .frame(maxWidth: 160, alignment: .trailing)
            }
            Text(StreamSR11Format.duration(entry.durationMs))
                .font(.system(size: 12))
                .foregroundStyle(.themeSecondary)
                .monospacedDigit()
                .frame(width: 52, alignment: .trailing)
            Button {
                Task { await model.queuePlayEntry(entry) }
            } label: {
                Image(systemName: "play.fill")
                    .font(.system(size: 10, weight: .semibold))
            }
            .buttonStyle(.borderless)
            .help("Play this queue entry")
            .accessibilityLabel("Play \(entry.title)")
            .disabled(!canPlay)
            Button {
                Task { await model.queueRemove(entry) }
            } label: {
                Image(systemName: "minus.circle")
                    .font(.system(size: 11))
            }
            .buttonStyle(.borderless)
            .help("Remove from queue")
            .accessibilityLabel("Remove \(entry.title) from queue")
            .disabled(model.isQueueCommandInFlight)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(isCurrent ? AnyShapeStyle(.themeHighlight) : AnyShapeStyle(.clear))
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            if canPlay { Task { await model.queuePlayEntry(entry) } }
        }
        .modifier(ReorderTarget(id: entry.entryId, group: "queue",
                                enabled: !model.isQueueCommandInFlight) { dragged in
            guard queue.entries.contains(where: { $0.entryId == dragged }) else { return false }
            Task { await model.queueMove(entryID: dragged, to: index) }
            return true
        })
        .contextMenu {
            Button("Play") {
                Task { await model.queuePlayEntry(entry) }
            }
            .disabled(!canPlay)
            Button("Remove from Queue") {
                Task { await model.queueRemove(entry) }
            }
            .disabled(model.isQueueCommandInFlight)
        }
    }
}

/// Both lists move a song to the highlighted row, including downward moves.
struct ReorderTarget: ViewModifier {
    let id: String
    let group: String
    let enabled: Bool
    let move: (String) -> Bool
    @State private var targeted = false

    func body(content: Content) -> some View {
        content
            .overlay {
                if targeted && enabled {
                    RoundedRectangle(cornerRadius: 6)
                        .stroke(.themeAccentSymbol, lineWidth: 2)
                        .allowsHitTesting(false)
                }
            }
            .draggable(group + ":" + id)
            .dropDestination(for: String.self) { items, _ in
                let prefix = group + ":"
                guard enabled, items.count == 1, let value = items.first,
                      value.hasPrefix(prefix) else { return false }
                let source = String(value.dropFirst(prefix.count))
                return source != id && move(source)
            } isTargeted: { targeted = $0 }
    }
}
