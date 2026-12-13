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
                        Label(queue.statusText, systemImage: queueStatusIcon(queue))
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
        VStack(alignment: .leading, spacing: 6) {
        HStack(spacing: 10) {
            Button {
                Task { await model.queuePlay() }
            } label: {
                Label("Play Queue", systemImage: "play.fill")
            }
            .disabled(
                model.isQueueCommandInFlight || queue.uncertain
                || !model.connectionState.isConnected
            )

            Button {
                Task { await model.queuePrevious() }
            } label: {
                Image(systemName: "backward.fill")
            }
            .help("Previous queue entry")
            .disabled(
                model.isQueueCommandInFlight || queue.uncertain
                || !model.connectionState.isConnected
            )

            Button {
                Task { await model.queueNext() }
            } label: {
                Image(systemName: "forward.fill")
            }
            .help("Next queue entry")
            .disabled(
                model.isQueueCommandInFlight || queue.uncertain
                || !model.connectionState.isConnected
            )

            Toggle(
                isOn: Binding(
                    get: { queue.shuffle },
                    set: { enabled in Task { await model.queueSetShuffle(enabled) } },
                ),
            ) {
                Label(queue.shuffleLabel, systemImage: "shuffle")
            }
            .toggleStyle(.button)
            .help("Shuffle changes queue order; automatic playback order is not enforced.")
            .accessibilityValue(queue.shuffle ? "On" : "Off")
            .disabled(model.isQueueCommandInFlight)

            Picker(
                "Repeat (manual)",
                selection: Binding(
                    get: { queue.repeatMode },
                    set: { mode in Task { await model.queueSetRepeat(mode) } },
                ),
            ) {
                Text("Repeat Off").tag("off")
                Text("Repeat One").tag("one")
                Text("Repeat All").tag("all")
            }
            .pickerStyle(.menu)
            .rebuiltForLightOrDark()
            .frame(maxWidth: 170)
            .disabled(model.isQueueCommandInFlight)
            .help("Automatic repeat is unavailable; repeat affects manual Next/Previous wrapping only.")

            Spacer()

            Button("Pause Queue") {
                Task { await model.queueDetachForExternalSelection() }
            }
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
        .buttonStyle(.bordered)
        .controlSize(.small)
        Text("Automatic repeat is unavailable. Shuffle changes queue order but cannot enforce automatic playback order. Device playback may continue after the queue finishes.")
            .font(.caption2)
            .foregroundStyle(.themeSecondary)
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func queueStatusIcon(_ queue: QueueSnapshot) -> String {
        if queue.uncertain { return "exclamationmark.triangle.fill" }
        if queue.completed { return "checkmark.circle" }
        if queue.detached { return "arrow.triangle.branch" }
        if !queue.active { return "pause.circle" }
        return "play.circle.fill"
    }

    private func queueStatusColor(_ queue: QueueSnapshot) -> Color {
        if queue.uncertain { return .orange }
        if queue.completed { return .secondary }
        if queue.detached { return .orange }
        if !queue.active { return .secondary }
        return .green
    }

    private func queueList(_ queue: QueueSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionHeader(
                title: "Tracks",
                subtitle: "Drag to reorder · double-click to play",
            )
            VStack(spacing: 0) {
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
        let role = queue.role(of: entry.entryId)
        let isCurrent = role == .playing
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
                        Label("Stale", systemImage: "exclamationmark.triangle.fill")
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
            .disabled(
                model.isQueueCommandInFlight || queue.uncertain
                || !model.connectionState.isConnected
            )
            Button {
                Task { await model.queueRemove(entry) }
            } label: {
                Image(systemName: "minus.circle")
                    .font(.system(size: 11))
            }
            .buttonStyle(.borderless)
            .help("Remove from queue")
            .disabled(model.isQueueCommandInFlight)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(isCurrent ? AnyShapeStyle(.themeHighlight) : AnyShapeStyle(.clear))
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            Task { await model.queuePlayEntry(entry) }
        }
        .draggable(entry.entryId)
        .dropDestination(for: String.self) { items, _ in
            guard let dragged = items.first,
                  let source = queue.entries.firstIndex(where: {
                      $0.entryId == dragged
                  }) else { return false }
            var destination = index
            if source < destination { destination -= 1 }
            guard destination != source else { return true }
            Task { await model.queueMove(entryID: dragged, to: destination) }
            return true
        }
        .contextMenu {
            Button("Play") {
                Task { await model.queuePlayEntry(entry) }
            }
            Button("Remove from Queue") {
                Task { await model.queueRemove(entry) }
            }
        }
    }
}
