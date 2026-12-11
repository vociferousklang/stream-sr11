import SwiftUI
import StreamSR11Core

struct LibraryOverviewView: View {
    @EnvironmentObject private var model: AppModel
    @State private var showEnrichmentConsent = false
    @State private var enrichmentLimit = 10
    @State private var includeRecentlyChecked = false
    @State private var reviewAlbum: AlbumSummary?

    private let statColumns = [
        GridItem(.adaptive(minimum: 150, maximum: 240), spacing: 14, alignment: .top),
    ]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                header
                if let stats = model.stats {
                    statGrid(stats)
                    metadata(stats)
                    artworkCard(model.enrichmentCoverage ?? stats.artwork)
                    backendCard
                } else if model.isLoading {
                    LoadingView(message: "Loading library statistics…")
                        .frame(minHeight: 260)
                } else if let errorMessage = model.errorMessage {
                    InlineErrorView(message: errorMessage) {
                        Task { await model.refresh() }
                    }
                    .frame(minHeight: 260)
                }
            }
            .padding(TATheme.pagePadding + 4)
        }
        .background(.themeGround)
        .navigationTitle("Library")
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Text("Stream SR11")
                    .font(.system(size: 30, weight: .semibold))
                Text("OFFLINE LIBRARY")
                    .font(.system(size: 10, weight: .semibold))
                    .tracking(1.2)
                    .foregroundStyle(.themeSecondary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(.themePanel)
                    .clipShape(Capsule())
                    .overlay(Capsule().stroke(.themeEdge, lineWidth: 1))
            }
            Text("A local view of the SR11 catalogue. Browsing never contacts the device.")
                .font(.callout)
                .foregroundStyle(.themeSecondary)
        }
    }

    private func statGrid(_ stats: LibraryStats) -> some View {
        LazyVGrid(columns: statColumns, alignment: .leading, spacing: 14) {
            StatCard(
                title: "Tracks",
                value: StreamSR11Format.count(stats.trackCount),
                systemImage: "music.note.list",
            )
            StatCard(
                title: "Albums",
                value: StreamSR11Format.count(stats.albumCount),
                systemImage: "rectangle.stack",
            )
            StatCard(
                title: "Artists",
                value: StreamSR11Format.count(stats.artistCount),
                systemImage: "music.mic",
            )
            StatCard(
                title: "Genres",
                value: StreamSR11Format.count(stats.genreCount),
                systemImage: "guitars",
            )
        }
    }

    private func metadata(_ stats: LibraryStats) -> some View {
        DetailCard {
            SectionHeader(title: "Catalogue")
            Grid(alignment: .leading, horizontalSpacing: 28, verticalSpacing: 8) {
                GridRow {
                    metadataLabel("Generation")
                    Text(stats.generation.map(String.init) ?? "—")
                }
                GridRow {
                    metadataLabel("Storage")
                    Text(
                        [stats.storageLabel, stats.storageOrdinal.map { "ordinal \($0)" }]
                            .compactMap { $0 }
                            .joined(separator: " · ")
                    )
                }
                GridRow {
                    metadataLabel("Published")
                    Text(StreamSR11Format.date(stats.publishedAt) ?? "—")
                }
                GridRow {
                    metadataLabel("Profile")
                    Text(stats.profileKey)
                }
                GridRow {
                    metadataLabel("Contexts")
                    Text(StreamSR11Format.count(stats.contexts.count))
                }
                GridRow {
                    metadataLabel("Status")
                    Text(stats.complete ? "Complete" : (stats.status ?? "Unknown"))
                        .foregroundStyle(stats.complete ? AnyShapeStyle(.themeSecondary) : AnyShapeStyle(Color.orange))
                }
            }
            .font(.callout)
        }
    }

    private func artworkCard(_ coverage: ArtworkCoverage) -> some View {
        DetailCard {
            HStack {
                SectionHeader(
                    title: "Artwork",
                    subtitle: coverage.available
                        ? "Cached thumbnails for matching albums"
                        : (coverage.error == nil
                           ? "No covers saved yet" : "Artwork cache unavailable"),
                )
                Spacer()
                Text(StreamSR11Format.percent(coverage.coveragePercent))
                    .font(.system(size: 22, weight: .semibold, design: .rounded))
                    .monospacedDigit()
            }
            ProgressView(value: coverage.coveragePercent, total: 100)
                .tint(ThemeStyle.themeSecondary)
            Text(
                "\(StreamSR11Format.count(coverage.withArtwork)) of \(StreamSR11Format.count(coverage.totalAlbums)) albums have cached artwork. Unmatched or stale associations show a placeholder."
            )
            .font(.caption)
            .foregroundStyle(.themeSecondary)
            if let error = coverage.error {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(.orange)
            }
            Divider()
            HStack(spacing: 10) {
                Button {
                    showEnrichmentConsent = true
                } label: {
                    Label("Find Missing Artwork", systemImage: "sparkle.magnifyingglass")
                }
                .disabled(model.isEnrichmentRunning || !model.enrichmentAvailable)
                Picker("Batch", selection: $enrichmentLimit) {
                    Text("10 albums").tag(10)
                    Text("25 albums").tag(25)
                    Text("All missing").tag(0)
                }
                .labelsHidden()
                .rebuiltForLightOrDark()
                .frame(maxWidth: 150)
                .disabled(model.isEnrichmentRunning)
                if model.isEnrichmentRunning {
                    ProgressView().controlSize(.small)
                    Button("Cancel") {
                        Task { await model.cancelEnrichment() }
                    }
                    .controlSize(.small)
                } else {
                    Button {
                        Task { await model.refreshEnrichmentCoverage() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .buttonStyle(.borderless)
                    .help("Refresh artwork coverage")
                }
            }
            if let job = model.enrichmentJob, model.isEnrichmentRunning {
                ProgressView(
                    value: Double(job.progress.processed),
                    total: Double(max(job.progress.total, 1)),
                )
                if job.progress.paused == true {
                    Label(
                        "Waiting for \(job.progress.provider ?? "provider") \(job.progress.providerStatus ?? "limit")…",
                        systemImage: "pause.circle",
                    )
                    .font(.caption)
                    .foregroundStyle(.orange)
                }
            }
            Toggle("Include albums checked in the last 30 days", isOn: $includeRecentlyChecked)
                .toggleStyle(.checkbox)
                .font(.caption)
                .disabled(model.isEnrichmentRunning)
                .help("By default, albums with no match last time, or marked \"Don't look up online\", are skipped. This retries the first kind.")
            if let message = model.enrichmentMessage {
                Text(message)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            reviewList
            Text(model.enrichmentAvailable
                 ? "Online enrichment sends only album and artist metadata to MusicBrainz and Cover Art Archive. It is never automatic and never contacts the SR11."
                 : "Online enrichment is unavailable in this verification mode (STREAMSR11_OFFLINE_ONLY).")
                .font(.caption2)
                .foregroundStyle(.themeTertiary)
        }
        .alert("Send album metadata to public providers?", isPresented: $showEnrichmentConsent) {
            Button("Cancel", role: .cancel) {}
            Button("Find Missing Artwork") {
                Task {
                    await model.findMissingArtwork(
                        limit: enrichmentLimit == 0 ? nil : enrichmentLimit,
                        force: includeRecentlyChecked,
                    )
                }
            }
        } message: {
            Text("Stream SR11 will send album titles, artists and track metadata to MusicBrainz and request available covers from the Cover Art Archive. It never sends file paths, device addresses, journals, credentials or your full catalogue. Existing artwork is preserved.")
        }
    }

    /// Albums from the last Find Missing Artwork run that need the owner's
    /// confirmation (possible matches, including track-title matches).
    @ViewBuilder
    private var reviewList: some View {
        let pending = (model.enrichmentJob?.results ?? [])
            .filter { $0.status == "review" }
        if !pending.isEmpty, !model.isEnrichmentRunning {
            VStack(alignment: .leading, spacing: 6) {
                Text("Check before using (\(pending.count))")
                    .font(.subheadline.weight(.semibold))
                ForEach(pending, id: \.albumId) { item in
                    HStack {
                        Text(item.albumName)
                            .lineLimit(1)
                        Spacer()
                        Button("Review…") {
                            Task {
                                if let detail = try? await model.fetchAlbum(id: item.albumId) {
                                    reviewAlbum = detail.album
                                }
                            }
                        }
                        .controlSize(.small)
                    }
                    .font(.callout)
                }
            }
            .sheet(item: $reviewAlbum) { album in
                ArtworkEnrichmentSheet(album: album)
                    .environmentObject(model)
                    .themedPresentation()
            }
        }
    }

    private var backendCard: some View {
        DetailCard {
            HStack {
                SectionHeader(title: "Backend", subtitle: "Local loopback service")
                Spacer()
                Text(backendStatus)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
            Text("The helper reads the published catalogue and artwork cache over a token-protected loopback API. No SR11 connection or playback session is opened.")
                .font(.caption)
                .foregroundStyle(.themeSecondary)
            HStack {
                Button("Refresh") {
                    Task { await model.refresh() }
                }
                Button("Scan SR11 Again…") {
                    model.deviceSheet = .scan
                }
                Button("Restart Backend") {
                    model.restartBackend()
                }
            }
        }
    }

    private var backendStatus: String {
        switch model.backendState {
        case .stopped: return "Stopped"
        case .starting: return "Starting"
        case .ready: return "Ready"
        case .stopping: return "Stopping"
        case .failed: return "Error"
        }
    }

    private func metadataLabel(_ text: String) -> some View {
        Text(text)
            .foregroundStyle(.themeSecondary)
            .frame(width: 90, alignment: .leading)
    }
}
