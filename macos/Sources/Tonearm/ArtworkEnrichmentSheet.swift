import SwiftUI
import UniformTypeIdentifiers
import TonearmCore

struct ArtworkEnrichmentSheet: View {
    let album: AlbumSummary

    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss

    @State private var showConsent = false
    @State private var pendingSearch = false
    @State private var isImporting = false
    @State private var importError: String?
    @State private var searchTitle = ""
    @State private var searchArtist = ""
    @State private var defaultsLoaded = false
    @State private var confirmReject = false
    @AppStorage("artworkSearchConsentGiven") private var consentGiven = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            header
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    currentCoverSection
                    searchPrompt
                    if let match = model.enrichmentMatch {
                        matchView(match)
                    }
                    if let message = model.enrichmentMessage {
                        Text(message)
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let result = model.enrichmentResult {
                        resultView(result)
                    }
                    if let importError {
                        Text(importError)
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider()
            footer
        }
        .padding(20)
        .frame(minWidth: 680, minHeight: 520)
        .alert("Send album metadata to public providers?", isPresented: $showConsent) {
            Button("Cancel", role: .cancel) { pendingSearch = false }
            Button("Search Online") {
                pendingSearch = false
                consentGiven = true
                runSearch()
            }
        } message: {
            Text("Tonearm will send the album title, artist and a few track titles to MusicBrainz and, when MusicBrainz is busy or unsure, to Apple's iTunes catalogue, then download the cover you choose. It never sends file paths, device addresses, journals, credentials or your full catalogue, and never contacts the SR11.")
        }
        .fileImporter(
            isPresented: $isImporting,
            allowedContentTypes: [.image],
        ) { result in
            switch result {
            case .success(let url):
                importImage(at: url)
            case .failure(let error):
                importError = error.localizedDescription
            }
        }
        .alert("Remove this cover and reject the release?", isPresented: $confirmReject) {
            Button("Cancel", role: .cancel) {}
            Button("Remove and Reject", role: .destructive) {
                Task { await model.removeArtwork(for: album, reject: true) }
            }
        } message: {
            Text("The cover is removed from this Mac, and Tonearm won't use that release for this album again. Nothing on the SR11 changes.")
        }
        .task {
            model.albumLookup = nil
            await model.loadAlbumLookup(album)
            loadSearchDefaults()
        }
        .onDisappear {
            model.enrichmentMatch = nil
            model.enrichmentResult = nil
            model.albumLookup = nil
            model.rejectedCandidateIDs = []
        }
    }

    // --- search terms -------------------------------------------------

    private var defaultSearchTitle: String {
        model.albumLookup?.searchTitle ?? album.name
    }

    private var defaultSearchArtist: String {
        model.albumLookup?.searchArtist ?? album.artist ?? ""
    }

    private func loadSearchDefaults() {
        guard !defaultsLoaded else { return }
        searchTitle = defaultSearchTitle
        searchArtist = defaultSearchArtist
        defaultsLoaded = true
    }

    /// Only send terms the owner changed, so the backend keeps its own
    /// handling (for example the track-title search for an album named
    /// after its artist) when the defaults are left alone.
    private func runSearch() {
        let title = searchTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        let artist = searchArtist.trimmingCharacters(in: .whitespacesAndNewlines)
        let customTitle = title.isEmpty || title == defaultSearchTitle ? nil : title
        let customArtist = artist.isEmpty || artist == defaultSearchArtist ? nil : artist
        Task {
            await model.findArtworkForAlbum(
                album, title: customTitle, artist: customArtist,
            )
        }
    }

    private func startSearch() {
        if consentGiven {
            runSearch()
        } else {
            pendingSearch = true
            showConsent = true
        }
    }

    // --- current cover --------------------------------------------------

    @ViewBuilder
    private var currentCoverSection: some View {
        if let lookup = model.albumLookup, lookup.artworkAvailable {
            VStack(alignment: .leading, spacing: 8) {
                Text("Current cover")
                    .font(.subheadline.weight(.semibold))
                Text(coverSourceText(lookup))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                HStack(spacing: 10) {
                    if lookup.coverFoundOnline {
                        Button(role: .destructive) {
                            confirmReject = true
                        } label: {
                            Label("Wrong Cover…", systemImage: "hand.thumbsdown")
                        }
                        .help("Remove this cover and never use that release for this album again")
                    }
                    Button {
                        Task { await model.removeArtwork(for: album, reject: false) }
                    } label: {
                        Label("Remove Cover", systemImage: "trash")
                    }
                    .help("Remove the cover from this Mac only")
                }
                .disabled(model.isEnrichmentRunning)
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(nsColor: .controlBackgroundColor))
            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
    }

    private func coverSourceText(_ lookup: AlbumLookupInfo) -> String {
        switch lookup.artworkSource {
        case "coverartarchive": return "From MusicBrainz / Cover Art Archive."
        case "itunes": return "From Apple Music."
        case "manual", "user": return "An image you imported."
        case let source?: return "From your music files (\(source))."
        case nil: return "Saved on this Mac."
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 16) {
            ArtworkImage(albumID: album.id, name: album.name, cornerRadius: 10)
                .frame(width: 96, height: 96)
            VStack(alignment: .leading, spacing: 5) {
                Text("Artwork for \(album.name)")
                    .font(.title2.weight(.semibold))
                if let artist = album.artist {
                    Text(artist)
                        .foregroundStyle(.secondary)
                }
                Text("Nothing is applied until you choose a cover here. (Find Missing Artwork applies only strong MusicBrainz matches.)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
            if model.isEnrichmentRunning {
                ProgressView().controlSize(.small)
            }
        }
    }

    private var searchPrompt: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Search MusicBrainz (and Apple, if MusicBrainz is busy or unsure) for this album. Change the title or artist if the tags are wrong; your music files and the SR11 are not changed.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 8) {
                GridRow {
                    Text("Album")
                        .foregroundStyle(.secondary)
                    TextField("Album title", text: $searchTitle)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit { startSearch() }
                }
                GridRow {
                    Text("Artist")
                        .foregroundStyle(.secondary)
                    TextField("Artist", text: $searchArtist)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit { startSearch() }
                }
            }
            HStack {
                Button {
                    startSearch()
                } label: {
                    Label("Search Online", systemImage: "magnifyingglass")
                }
                .disabled(model.isEnrichmentRunning || !model.enrichmentAvailable)
                if searchTitle != defaultSearchTitle || searchArtist != defaultSearchArtist {
                    Button("Reset") {
                        searchTitle = defaultSearchTitle
                        searchArtist = defaultSearchArtist
                    }
                    .buttonStyle(.borderless)
                }
            }
            if !model.enrichmentAvailable {
                Text("Online enrichment is unavailable in this verification mode.")
                    .font(.caption)
                    .foregroundStyle(.orange)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    @ViewBuilder
    private func matchView(_ match: EnrichmentMatch) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(decisionTitle(match.decision))
                    .font(.headline)
                Spacer()
                Text(TonearmFormat.percent(match.confidence * 100))
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            if let best = match.best,
               !model.rejectedCandidateIDs.contains(best.id) {
                candidateRow(best, isBest: true)
            }
            let alternatives = match.alternatives.filter {
                !model.rejectedCandidateIDs.contains($0.id)
            }
            if !alternatives.isEmpty {
                Text("Alternatives")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.secondary)
                ForEach(alternatives) { candidate in
                    candidateRow(candidate, isBest: false)
                }
            }
            if !match.reasons.isEmpty {
                Text(match.reasons.joined(separator: " · "))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if !match.warnings.isEmpty {
                Text(match.warnings.joined(separator: " · "))
                    .font(.caption)
                    .foregroundStyle(.orange)
            }
        }
    }

    private func candidateRow(_ candidate: EnrichmentCandidate,
                              isBest: Bool) -> some View {
        HStack(alignment: .top, spacing: 12) {
            coverPreview(candidate)
            candidateDetails(candidate, isBest: isBest)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            isBest
                ? Color.accentColor.opacity(0.08)
                : Color(nsColor: .controlBackgroundColor)
        )
        .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        )
    }

    private func coverPreview(_ candidate: EnrichmentCandidate) -> some View {
        AsyncImage(url: candidate.coverPreviewURL) { phase in
            switch phase {
            case .success(let image):
                image.resizable().aspectRatio(contentMode: .fill)
            case .failure:
                ZStack {
                    Color(nsColor: .windowBackgroundColor)
                    Image(systemName: "photo")
                        .foregroundStyle(.tertiary)
                }
                .help("No cover is available for this release")
            default:
                ZStack {
                    Color(nsColor: .windowBackgroundColor)
                    ProgressView().controlSize(.small)
                }
            }
        }
        .frame(width: 84, height: 84)
        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        .accessibilityLabel("Cover preview for \(candidate.title)")
    }

    private func candidateDetails(_ candidate: EnrichmentCandidate,
                                  isBest: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(candidate.title)
                    .font(.system(size: 13, weight: .semibold))
                if let artist = candidate.artist, !artist.isEmpty {
                    Text(artist)
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Text(TonearmFormat.percent(candidate.score.total * 100))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(isBest ? Color.accentColor : Color.secondary)
            }
            HStack(spacing: 10) {
                if let year = candidate.year {
                    badge(String(year))
                }
                if let type = candidate.releaseType {
                    badge(type)
                }
                if candidate.isFromApple {
                    badge("Apple")
                } else if candidate.matchType == "release_group" {
                    badge("release group")
                }
                if let count = candidate.trackCount {
                    badge("\(count) tracks")
                }
                if let label = candidate.label {
                    badge(label)
                }
            }
            if !candidate.score.reasons.isEmpty {
                Text(candidate.score.reasons.joined(separator: " · "))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if !candidate.score.warnings.isEmpty {
                Text(candidate.score.warnings.joined(separator: " · "))
                    .font(.caption2)
                    .foregroundStyle(.orange)
            }
            HStack {
                Button {
                    Task {
                        await model.applyArtworkCandidate(candidate, for: album)
                    }
                } label: {
                    Label("Use This Cover", systemImage: "photo.badge.arrow.down")
                }
                .disabled(model.isEnrichmentRunning)
                Button {
                    Task {
                        await model.rejectArtworkCandidate(candidate, for: album)
                    }
                } label: {
                    Label("Not This Album", systemImage: "xmark.circle")
                }
                .buttonStyle(.borderless)
                .help("Hide this release and never offer it for this album again")
                .disabled(model.isEnrichmentRunning)
                if let url = candidate.sourceUrl,
                   let link = URL(string: url) {
                    Link(candidate.isFromApple ? "Apple Music" : "MusicBrainz",
                         destination: link)
                        .font(.caption)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func resultView(_ result: EnrichmentResult) -> some View {
        HStack(spacing: 8) {
            Image(systemName: result.artworkImported
                  ? "checkmark.circle.fill"
                  : "info.circle")
                .foregroundStyle(result.artworkImported ? .green : .secondary)
            Text(result.message ?? result.status)
                .font(.callout)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Button {
                isImporting = true
            } label: {
                Label("Import Image…", systemImage: "square.and.arrow.down")
            }
            .disabled(model.isEnrichmentRunning)
            if let lookup = model.albumLookup {
                Toggle("Don't look up online", isOn: Binding(
                    get: { lookup.skipLookup },
                    set: { value in
                        Task { await model.setArtworkLookupSkipped(value, for: album) }
                    },
                ))
                .toggleStyle(.checkbox)
                .help("Find Missing Artwork will leave this album alone")
                if lookup.rejectedCount > 0 {
                    Button("Clear \(lookup.rejectedCount) Rejected") {
                        Task { await model.clearArtworkRejections(for: album) }
                    }
                    .buttonStyle(.borderless)
                    .help("Offer releases you rejected for this album again")
                }
            }
            Spacer()
            Button("Done") { dismiss() }
                .keyboardShortcut(.defaultAction)
        }
    }

    private func decisionTitle(_ decision: String) -> String {
        switch decision {
        case "accepted": return "Strong match"
        case "review": return "Check before using"
        default: return "No strong match"
        }
    }

    private func badge(_ text: String) -> some View {
        Text(text)
            .font(.caption2)
            .foregroundStyle(.secondary)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Color(nsColor: .windowBackgroundColor))
            .clipShape(Capsule())
    }

    private func importImage(at url: URL) {
        let accessing = url.startAccessingSecurityScopedResource()
        defer {
            if accessing { url.stopAccessingSecurityScopedResource() }
        }
        do {
            let data = try Data(contentsOf: url)
            let contentType: String
            switch url.pathExtension.lowercased() {
            case "jpg", "jpeg": contentType = "image/jpeg"
            case "png": contentType = "image/png"
            default: contentType = "application/octet-stream"
            }
            Task {
                await model.importArtwork(
                    for: album, data: data, contentType: contentType,
                )
            }
        } catch {
            importError = error.localizedDescription
        }
    }
}
