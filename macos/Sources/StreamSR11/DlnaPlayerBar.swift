import SwiftUI
import StreamSR11Core

/// The playback bar below a page: the SR11's own, or the DLNA one.
///
/// The SR11 plays either its own drive or DLNA, depending on its knob, so only
/// one of them is ever of use.
struct PlaybackBar: View {
    let onDlnaPage: Bool

    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var player: DlnaPlayerModel

    var body: some View {
        if onDlnaPage {
            if player.isActive || player.problem != nil || player.isBusy {
                DlnaPlayerBar()
            }
        } else if player.isInUse || (player.isActive && !model.connectionState.isConnected) {
            DlnaPlayerBar()
        } else {
            NowPlayingBar()
        }
    }
}

struct DlnaPlayerBar: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var player: DlnaPlayerModel
    @State private var showsQueue = false
    /// Where the pointer holds the slider.
    @State private var dragMs: Double?

    private var song: DlnaSong? { player.status?.current?.song }

    private var currentFavourite: DlnaFavourite? {
        song.flatMap { model.dlnaFavourite(for: $0) }
    }

    var body: some View {
        HStack(spacing: 14) {
            DlnaArtwork(key: song?.art, name: song?.album ?? song?.title ?? "", artist: song?.artist, radius: 6)
                .frame(width: 46, height: 46)
            details
            Spacer(minLength: 10)
            if let status = player.status, status.current != nil {
                if let favourite = currentFavourite {
                    DlnaFavouriteButton(item: favourite)
                }
                controls(status)
                position(status)
                queueButtons(status)
            } else if !player.isBusy {
                Button { player.message = nil } label: {
                    Image(systemName: "xmark").font(.system(size: 10, weight: .semibold))
                }
                .buttonStyle(.borderless)
                .help("Close this message")
                .accessibilityLabel("Close this message")
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 9)
        .background { FrostBar() }
        .overlay(alignment: .top) { Divider() }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(song?.title ?? "DLNA")
                .font(.system(size: 13, weight: .semibold))
                .lineLimit(1)
            if let song {
                Text([song.artist, song.album].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
            if let problem = player.problem {
                // Not fixedSize: see the message in NowPlayingBar.
                Text(problem)
                    .font(.caption)
                    .foregroundStyle(.orange)
                    .lineLimit(2)
                    .help(problem)
            } else {
                Text(line)
                    .font(.caption2)
                    .foregroundStyle(.themeSecondary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: player.status?.current == nil ? 620 : 320, alignment: .leading)
    }

    private var line: String {
        if player.isBusy, player.status?.isRunning != true { return "Asking the SR11…" }
        if let note = player.note { return note }
        return [player.status?.label, song?.quality].compactMap { $0 }.joined(separator: " · ")
    }

    private func controls(_ status: DlnaPlayerStatus) -> some View {
        HStack(spacing: 14) {
            button("backward.fill", "Previous", size: 12) { .previous }
            if player.isBusy {
                ProgressView().controlSize(.small).frame(width: 16)
            } else {
                button(status.isRunning ? "pause.fill" : "play.fill",
                       status.isRunning ? "Pause" : "Play", size: 14) {
                    status.isRunning ? .pause : .resume
                }
                .frame(width: 16)
            }
            button("forward.fill", "Next", size: 12) { .next }
                .disabled(!status.hasNext)
        }
        .disabled(player.isBusy)
    }

    private func button(_ icon: String, _ name: String, size: CGFloat,
                        _ command: @escaping () -> DlnaCommand) -> some View {
        Button {
            Task { await player.send(command()) }
        } label: {
            Image(systemName: icon).font(.system(size: size, weight: .medium))
        }
        .buttonStyle(.borderless)
        .help(name)
        .accessibilityLabel(name)
    }

    private func position(_ status: DlnaPlayerStatus) -> some View {
        let length = Double(max(status.durationMs ?? 0, 1))
        let shown = min(dragMs ?? Double(status.positionMs), length)
        return VStack(alignment: .trailing, spacing: 1) {
            Text("\(StreamSR11Format.duration(Int(shown))) / \(StreamSR11Format.duration(status.durationMs))")
                .font(.caption2)
                .monospacedDigit()
                .foregroundStyle(.themeSecondary)
            Slider(
                value: Binding(get: { shown }, set: { dragMs = $0 }),
                in: 0...length,
            ) { editing in
                guard !editing, let target = dragMs else { return }
                Task {
                    await player.send(.seek(Int(target)))
                    dragMs = nil
                }
            }
            .controlSize(.mini)
            .disabled(!status.canSeek || player.isBusy)
            .accessibilityLabel("Position")
        }
        .frame(width: 170)
        // A song that changes during the drag must not be moved in.
        .onChange(of: status.current?.entry) { dragMs = nil }
    }

    private func queueButtons(_ status: DlnaPlayerStatus) -> some View {
        HStack(spacing: 10) {
            Button { showsQueue.toggle() } label: {
                Label("\((status.index ?? 0) + 1) of \(status.count)",
                      systemImage: "list.bullet")
                    .font(.caption)
                    .monospacedDigit()
            }
            .help("Show the DLNA queue")
            .popover(isPresented: $showsQueue, arrowEdge: .top) { DlnaQueueView().themedPresentation() }
            Button {
                showsQueue = false
                Task { await player.send(.clear) }
            } label: {
                Image(systemName: "xmark").font(.system(size: 10, weight: .semibold))
            }
            .disabled(player.isBusy)
            .help("Stop and empty the DLNA queue")
            .accessibilityLabel("Stop and empty the DLNA queue")
        }
        .buttonStyle(.borderless)
    }
}

private struct DlnaQueueView: View {
    @EnvironmentObject private var player: DlnaPlayerModel

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("DLNA Queue").font(.headline).padding(14)
            Divider()
            ScrollViewReader { scroll in
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(player.queue) { entry in row(entry) }
                    }
                }
                .onAppear { scroll.scrollTo(player.status?.current?.entry, anchor: .center) }
            }
        }
        .frame(width: 400, height: 420)
    }

    private func row(_ entry: DlnaQueueEntry) -> some View {
        let isCurrent = entry.entry == player.status?.current?.entry
        return HStack(spacing: 10) {
            Image(systemName: "speaker.wave.2.fill")
                .font(.system(size: 10))
                .foregroundStyle(.themeAccent)
                .opacity(isCurrent ? 1 : 0)
            VStack(alignment: .leading, spacing: 1) {
                Text(entry.song.title)
                    .font(.system(size: 13, weight: isCurrent ? .semibold : .regular))
                    .lineLimit(1)
                if let artist = entry.song.artist {
                    Text(artist).font(.caption).foregroundStyle(.themeSecondary).lineLimit(1)
                }
            }
            Spacer(minLength: 8)
            Text(StreamSR11Format.duration(entry.song.durationMs))
                .font(.caption)
                .monospacedDigit()
                .foregroundStyle(.themeSecondary)
            Button {
                Task { await player.send(.remove(entry.entry)) }
            } label: {
                Image(systemName: "minus.circle")
            }
            .buttonStyle(.borderless)
            .disabled(player.isBusy || (isCurrent && player.status?.state != .stopped))
            .help("Remove from the queue")
            .accessibilityLabel("Remove from the queue")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 7)
        .background(isCurrent ? AnyShapeStyle(.themeHighlight) : AnyShapeStyle(.clear))
        .contentShape(Rectangle())
        .onTapGesture(count: 2) { Task { await player.send(.jump(entry.entry)) } }
        .help("Double-click to play")
    }
}
