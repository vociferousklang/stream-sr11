import SwiftUI
import StreamSR11Core

/// The Listening Room: big artwork over a backdrop taken
/// from the scheme (the blurred cover for Album Art), transport, a status
/// chip and a frosted Up Next card. Every action goes through the same
/// guarded model methods as the rest of the app.
struct ListeningRoomView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette
    @State private var showResolveSheet = false

    var body: some View {
        // The GeometryReader takes exactly the space it is offered, so the
        // room can never ask for more height than the window has (a taller
        // child would push the whole window, sidebar included, upwards).
        // The cover shrinks to fit short windows.
        GeometryReader { proxy in
            let side = Self.coverSide(for: proxy.size)
            HStack(alignment: .top, spacing: 40) {
                nowPlaying(coverSide: side)
                    .frame(width: side)
                UpNextCard(showResolveSheet: $showResolveSheet)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            }
            .padding(.horizontal, 40)
            .padding(.top, 28)
            .padding(.bottom, 20)
            .frame(width: proxy.size.width, height: proxy.size.height, alignment: .top)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            footer
        }
        // A background never changes the layout, so the content stays inside
        // the window's safe area while the backdrop fills the whole window.
        .background {
            ListeningBackdrop(albumID: model.nowPlayingAlbumID, name: model.nowPlayingAlbum)
        }
        .foregroundStyle(Color(palette.text))
        .environment(\.colorScheme, palette.isDark ? .dark : .light)
        .sheet(isPresented: $showResolveSheet) {
            UncertaintyResolutionSheet()
                .environmentObject(model)
                .themedPresentation()
        }
    }

    private var status: ListeningStatus? { model.listeningStatus }

    /// The cover is at most 360 points and leaves room for the title,
    /// progress and transport below it (about 190 points) and the padding.
    static func coverSide(for size: CGSize) -> CGFloat {
        let byHeight = size.height - 28 - 20 - 190
        let byWidth = (size.width - 80 - 40) * 0.45
        return max(160, min(360, byHeight, byWidth))
    }

    private func nowPlaying(coverSide: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            cover(side: coverSide)
            HStack(alignment: .lastTextBaseline, spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(model.nowPlayingTitle)
                        .font(.system(size: 26, weight: .bold))
                        .lineLimit(2)
                    if model.nowPlaying?.trackId != nil {
                        Text("\(model.nowPlayingArtist) — \(model.nowPlayingAlbum)")
                            .font(.system(size: 14))
                            .foregroundStyle(Color(palette.secondaryText))
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
                if let status {
                    StatusChip(status: status)
                }
            }
            .padding(.top, 20)

            ListeningProgressView(progress: model.playbackProgress)
                .padding(.top, 14)

            transport
                .padding(.top, 12)

            if let quality = model.nowPlayingQuality {
                Text("Source: \(quality)")
                    .font(.caption2)
                    .foregroundStyle(Color(palette.secondaryText))
                    .frame(maxWidth: .infinity)
                    .padding(.top, 10)
            }
        }
    }

    private func cover(side: CGFloat) -> some View {
        Group {
            if let albumID = model.nowPlayingAlbumID {
                ArtworkImage(albumID: albumID, name: model.nowPlayingAlbum, cornerRadius: 10)
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color(palette.glass))
                    Image(systemName: "music.note")
                        .font(.system(size: 54, weight: .ultraLight))
                        .foregroundStyle(Color(palette.secondaryText))
                }
            }
        }
        .frame(width: side, height: side)
        .shadow(color: .black.opacity(palette.isDark ? 0.45 : 0.2), radius: 30, y: 18)
        .accessibilityHidden(true)
    }

    private var transport: some View {
        HStack(spacing: 34) {
            Button {
                Task { await model.previous() }
            } label: {
                Image(systemName: "backward.fill")
                    .font(.system(size: 22))
            }
            .accessibilityLabel("Previous")

            Button {
                Task { await model.togglePlayback() }
            } label: {
                ZStack {
                    Circle()
                        .fill(Color(palette.text))
                        .frame(width: 56, height: 56)
                    if model.isPlaybackCommandInFlight {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: model.nowPlaying?.state == 0 ? "pause.fill" : "play.fill")
                            .font(.system(size: 22))
                            .foregroundStyle(Color(palette.background))
                    }
                }
            }
            .accessibilityLabel(model.nowPlaying?.state == 0 ? "Pause" : "Play")

            Button {
                Task { await model.next() }
            } label: {
                Image(systemName: "forward.fill")
                    .font(.system(size: 22))
            }
            .accessibilityLabel("Next")
        }
        .buttonStyle(.plain)
        .disabled(!model.canPlay)
        .opacity(model.canPlay ? 1 : 0.4)
        .frame(maxWidth: .infinity)
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Text(model.canSeek
                 ? "Repeat is manual"
                 : "Repeat is manual · seeking not available yet")
            Spacer()
            if !model.serviceMayBeActive {
                Button("Connect") {
                    if model.isBackendReady {
                        Task { await model.connect() }
                    } else {
                        model.restartBackend()
                    }
                }
                .disabled(!model.canConnect)
            }
        }
        .font(.caption)
        .foregroundStyle(Color(palette.secondaryText))
        .padding(.horizontal, 40)
        .padding(.bottom, 14)
    }
}

/// The window backdrop: the scheme's ground and two soft glows, plus the
/// blurred cover for Album Art. With Reduce Transparency only the solid
/// ground is drawn.
struct ListeningBackdrop: View {
    let albumID: Int?
    let name: String
    @Environment(\.schemePalette) private var palette

    var body: some View {
        ZStack {
            PageBackdrop()
            if !palette.reducesTransparency && !palette.usesFrost {
                if palette.usesArtworkBackdrop, let albumID {
                    ArtworkImage(albumID: albumID, name: name, cornerRadius: 0)
                        .frame(width: 720, height: 720)
                        .blur(radius: 90)
                        .opacity(0.45)
                        .offset(x: -120, y: -140)
                }
                GeometryReader { proxy in
                    Circle()
                        .fill(Color(palette.glow1))
                        .frame(width: 620, height: 620)
                        .blur(radius: 120)
                        .opacity(palette.glow1Opacity * 0.6)
                        .position(x: proxy.size.width * 0.3, y: proxy.size.height * 0.15)
                    Circle()
                        .fill(Color(palette.glow2))
                        .frame(width: 560, height: 560)
                        .blur(radius: 120)
                        .opacity(palette.glow2Opacity * 0.6)
                        .position(x: proxy.size.width * 0.95, y: proxy.size.height * 0.95)
                }
            }
        }
        .ignoresSafeArea()
        .clipped()
        .allowsHitTesting(false)
        .accessibilityHidden(true)
        .animation(.easeInOut(duration: 0.6), value: palette.background)
    }
}

/// A status chip in the fixed status colour, always with an icon and word.
struct StatusChip: View {
    let status: ListeningStatus
    @Environment(\.schemePalette) private var palette

    var body: some View {
        let colour = Color(status.colour(in: palette.status))
        Label(status.label, systemImage: status.systemImage)
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(colour)
            .padding(.horizontal, 9)
            .padding(.vertical, 3)
            .background(colour.opacity(0.18), in: Capsule())
            .help(status.help)
    }
}

/// Frosted panel in the current scheme; solid with Reduce Transparency.
struct GlassPanel: ViewModifier {
    var cornerRadius: CGFloat = 14
    @Environment(\.schemePalette) private var palette

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        content
            .background {
                if palette.reducesTransparency {
                    shape.fill(Color(palette.solid))
                } else if palette.usesFrost {
                    shape.fill(Color(palette.surfaceFill))
                } else {
                    shape.fill(.ultraThinMaterial.opacity(0.35))
                    shape.fill(Color(palette.glass))
                }
            }
            .overlay(shape.strokeBorder(Color(palette.edge), lineWidth: 1))
            .shadow(color: palette.edgeGlow.map { Color($0) } ?? .clear, radius: 14)
    }
}

extension View {
    func glassPanel(cornerRadius: CGFloat = 14) -> some View {
        modifier(GlassPanel(cornerRadius: cornerRadius))
    }
}

/// Elapsed time and progress in the scheme's colours. Observes only the
/// per-second position.
struct ListeningProgressView: View {
    @EnvironmentObject private var model: AppModel
    @ObservedObject var progress: PlaybackProgress
    @Environment(\.schemePalette) private var palette
    @State private var dragMs: Int?

    private var shownMs: Int? { dragMs ?? progress.displayMs }

    var body: some View {
        HStack(spacing: 10) {
            Text(StreamSR11Format.duration(shownMs))
            SeekBar(
                progress: progress, dragMs: $dragMs,
                track: Color(palette.progressTrack),
                fill: Color(palette.progressFill),
            )
            Text(StreamSR11Format.duration(model.nowPlayingDurationMs))
        }
        .font(.system(size: 11))
        .monospacedDigit()
        .foregroundStyle(Color(palette.secondaryText))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Elapsed")
        .accessibilityValue("\(StreamSR11Format.duration(shownMs)) of \(StreamSR11Format.duration(model.nowPlayingDurationMs))")
        .accessibilityAdjustableAction { direction in
            model.skip(by: direction == .increment ? 15_000 : -15_000)
        }
    }
}

/// The frosted Up Next card: queue header, the Detached or uncertain
/// prompt, and the upcoming entries.
private struct UpNextCard: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette
    @Binding var showResolveSheet: Bool
    @State private var album: AlbumDetail?

    /// When the queue is not playing, the card shows the rest of the playing
    /// album instead of the saved queue, which would not play next.
    private var showsAlbum: Bool {
        !(model.queue?.active ?? false) && model.nowPlayingAlbumID != nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            prompt
            if showsAlbum {
                albumList
            } else if let queue = model.queue, !queue.upcoming.isEmpty {
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(Array(queue.upcoming.enumerated()), id: \.element.entryId) { index, entry in
                            row(entry, number: index + 1)
                        }
                    }
                }
            } else {
                Text(model.queue?.entries.isEmpty ?? true
                     ? "The queue is empty. Add albums or tracks from the library."
                     : "Nothing after this track in the queue.")
                    .font(.callout)
                    .foregroundStyle(Color(palette.secondaryText))
                    .padding(.horizontal, 10)
                    .padding(.top, 6)
                Spacer(minLength: 0)
            }
        }
        .padding(.vertical, 14)
        .padding(.horizontal, 8)
        .glassPanel()
        .task(id: showsAlbum ? model.nowPlayingAlbumID : nil) {
            await loadAlbum()
        }
    }

    private func loadAlbum() async {
        guard showsAlbum, let id = model.nowPlayingAlbumID else {
            album = nil
            return
        }
        if album?.album.id == id { return }
        album = nil
        album = try? await model.fetchAlbum(id: id)
    }

    @ViewBuilder
    private var albumList: some View {
        if let album, album.album.id == model.nowPlayingAlbumID {
            let items = AlbumContext.remaining(of: album.tracks, currentTrackID: model.nowPlayingTrack?.id)
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(items, id: \.track.id) { item in
                        albumRow(item, album: album.album)
                    }
                }
            }
        } else {
            ProgressView()
                .controlSize(.small)
                .frame(maxWidth: .infinity)
                .padding(.top, 10)
            Spacer(minLength: 0)
        }
    }

    private func albumRow(_ item: AlbumContext.Item, album: AlbumSummary) -> some View {
        HStack(spacing: 12) {
            Group {
                if item.isCurrent {
                    Image(systemName: "speaker.wave.2.fill")
                        .font(.system(size: 10))
                        .accessibilityLabel("Now playing")
                } else {
                    Text("\(item.position)")
                }
            }
            .font(.system(size: 11))
            .monospacedDigit()
            .foregroundStyle(Color(palette.secondaryText))
            .frame(width: 22, alignment: .trailing)
            VStack(alignment: .leading, spacing: 1) {
                Text(item.track.title)
                    .fontWeight(item.isCurrent ? .semibold : .regular)
                    .lineLimit(1)
                Text(item.track.artist)
                    .font(.caption)
                    .foregroundStyle(Color(palette.secondaryText))
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
            if item.track.durationMs != nil {
                Text(StreamSR11Format.duration(item.track.durationMs))
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(Color(palette.secondaryText))
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(item.isCurrent ? Color(palette.glass) : .clear)
        )
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            guard !item.isCurrent, model.connectionState.isConnected,
                  !model.isQueueCommandInFlight, !model.playbackUncertain else { return }
            Task { await model.playAlbum(album, startingAt: item.track) }
        }
        .help(item.isCurrent ? "Now playing" : "Double-click to play the album from here")
    }

    private var header: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(showsAlbum ? "On This Album" : "Up Next")
                    .font(.system(size: 17, weight: .bold))
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(Color(palette.secondaryText))
            }
            Spacer()
            if !showsAlbum, let queue = model.queue, !queue.entries.isEmpty {
                Toggle(
                    queue.shuffleLabel,
                    isOn: Binding(
                        get: { queue.shuffle },
                        set: { enabled in Task { await model.queueSetShuffle(enabled) } },
                    ),
                )
                .toggleStyle(.button)
                .controlSize(.small)
                .disabled(model.isQueueCommandInFlight || queue.uncertain)
            }
            Button("Open Queue") { model.section = .queue }
                .controlSize(.small)
        }
        .padding(.horizontal, 10)
    }

    private var subtitle: String {
        if showsAlbum {
            // Not a promise: after a single track the SR11 carries on in
            // its own All Songs order.
            return "Album order · the queue isn’t playing, so the SR11 picks what comes next"
        }
        guard let queue = model.queue, !queue.entries.isEmpty else { return "No queue" }
        let count = queue.entries.count
        return "\(count) track\(count == 1 ? "" : "s") · \(queue.active ? "queue owns playback" : "queue not playing")"
    }

    @ViewBuilder
    private var prompt: some View {
        if model.playbackUncertain {
            promptCard(
                status: .unconfirmed,
                text: "A command wasn’t confirmed. Controls are paused until you resolve it.",
            ) {
                if !model.resolvableUncertainty.isEmpty || model.pendingCommitIntent != nil {
                    Button("Resolve…") { showResolveSheet = true }
                        .disabled(model.isResolvingUncertainty || model.isPlaybackCommandInFlight)
                }
            }
        } else if let queue = model.queue, queue.deviceMovedOutsideQueue {
            promptCard(
                status: .detached,
                text: "Detached. The SR11 moved on in its own order. Press Play Queue to resume.",
            ) {
                Button("Play Queue") { Task { await model.queuePlay() } }
                    .disabled(model.isQueueCommandInFlight || !model.connectionState.isConnected)
            }
        }
    }

    private func promptCard<Actions: View>(
        status: ListeningStatus, text: String,
        @ViewBuilder actions: () -> Actions,
    ) -> some View {
        let colour = Color(status.colour(in: palette.status))
        return HStack(spacing: 10) {
            Image(systemName: status.systemImage)
                .foregroundStyle(colour)
            Text(text)
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            actions()
                .controlSize(.small)
        }
        .padding(10)
        .background(colour.opacity(0.14), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(colour.opacity(0.35)))
        .padding(.horizontal, 4)
    }

    private func row(_ entry: QueueEntry, number: Int) -> some View {
        HStack(spacing: 12) {
            Text("\(number)")
                .font(.system(size: 11))
                .monospacedDigit()
                .foregroundStyle(Color(palette.secondaryText))
                .frame(width: 22, alignment: .trailing)
            Group {
                if let albumID = entry.albumId {
                    ArtworkImage(albumID: albumID, name: entry.album ?? entry.title, cornerRadius: 5)
                } else {
                    ArtworkPlaceholder(name: entry.album ?? entry.title)
                        .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                }
            }
            .frame(width: 34, height: 34)
            VStack(alignment: .leading, spacing: 1) {
                Text(entry.title)
                    .lineLimit(1)
                Text(entry.artist)
                    .font(.caption)
                    .foregroundStyle(Color(palette.secondaryText))
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
            if entry.durationMs != nil {
                Text(StreamSR11Format.duration(entry.durationMs))
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(Color(palette.secondaryText))
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            guard model.connectionState.isConnected, !model.isQueueCommandInFlight,
                  !(model.queue?.uncertain ?? false) else { return }
            Task { await model.queuePlayEntry(entry) }
        }
        .help("Double-click to play from here")
    }
}
