import SwiftUI
import StreamSR11Core

enum AlbumInfoKeys {
    /// The owner agreed to online lookups. Off until then.
    static let lookups = "albumInfoLookupsEnabled"
    static let showsPanel = "albumInfoPanelShown"
}

/// Loads the playing album's info: the saved copy first, then online when
/// the owner turned that on.
@MainActor
final class AlbumInfoLoader: ObservableObject {
    enum Phase: Equatable {
        case loading, off, searching
        case answer(AlbumInfoAnswer)
        case failed
    }

    @Published private(set) var phase: Phase = .loading
    /// Still reading or looking something up for the playing album.
    @Published private(set) var isWorking = false
    /// Counts requests, so a late answer never replaces a newer one.
    private var request = 0

    func load(albumID: Int, lookups: Bool, model: AppModel) async {
        let current = begin()
        phase = .loading
        do {
            let saved = try await model.albumInfo(albumID: albumID)
            guard current == request else { return }
            if saved.status != .none { phase = .answer(saved) }
            guard saved.needsLookup, lookups else {
                finish(current, saved.status == .none ? .off : .answer(saved))
                return
            }
            if saved.status == .none { phase = .searching }
            // Skipping through songs should not start a search for each album.
            try await Task.sleep(for: .seconds(1.5))
            let found = try await model.lookUpAlbumInfo(albumID: albumID)
            try await addCredits(to: found, current, albumID: albumID, model: model)
        } catch {
            fail(current)
        }
    }

    /// Saves the next album's info before it plays. Nothing is shown, and a
    /// failure is simply tried again once the album plays.
    func prepare(albumID: Int, model: AppModel) async {
        do {
            guard try await model.albumInfo(albumID: albumID).needsLookup else { return }
            // The queue may still be changing.
            try await Task.sleep(for: .seconds(1.5))
            let found = try await model.lookUpAlbumInfo(albumID: albumID)
            guard found.creditsPending else { return }
            try Task.checkCancellation()
            _ = try await model.lookUpAlbumInfo(albumID: albumID)
        } catch {}
    }

    func choose(_ choice: AlbumInfoChoice, albumID: Int, model: AppModel) async {
        await replace(albumID, model) {
            try await model.lookUpAlbumInfo(albumID: albumID, choice: choice)
        }
    }

    func lookUpAgain(albumID: Int, model: AppModel) async {
        await replace(albumID, model) {
            try await model.lookUpAlbumInfo(albumID: albumID, refresh: true)
        }
    }

    func reject(albumID: Int, model: AppModel) async {
        await replace(albumID, model) { try await model.rejectAlbumInfo(albumID: albumID) }
    }

    private func replace(_ albumID: Int, _ model: AppModel,
                         _ action: () async throws -> AlbumInfoAnswer) async {
        let current = begin()
        phase = .searching
        do {
            try await addCredits(to: try await action(), current, albumID: albumID, model: model)
        } catch {
            fail(current)
        }
    }

    /// Shows the first facts at once, then the same with the credits.
    private func addCredits(to found: AlbumInfoAnswer, _ current: Int,
                            albumID: Int, model: AppModel) async throws {
        guard found.creditsPending else { return finish(current, .answer(found)) }
        guard current == request, !Task.isCancelled else { return }
        phase = .answer(found)
        finish(current, .answer(try await model.lookUpAlbumInfo(albumID: albumID)))
    }

    private func begin() -> Int {
        request += 1
        isWorking = true
        return request
    }

    private func finish(_ finished: Int, _ phase: Phase) {
        guard finished == request, !Task.isCancelled else { return }
        self.phase = phase
        isWorking = false
    }

    /// What is already on screen stays when only the rest failed.
    private func fail(_ failed: Int) {
        if case .answer = phase {
            finish(failed, phase)
        } else {
            finish(failed, .failed)
        }
    }
}

/// The frosted About This Album card beside Up Next.
struct AlbumInfoPanel: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.schemePalette) private var palette
    @AppStorage(AlbumInfoKeys.lookups) private var lookups = false
    @AppStorage(AlbumInfoKeys.showsPanel) private var showsPanel = true
    @ObservedObject var loader: AlbumInfoLoader
    let albumID: Int
    /// Room for crew and musicians next to each other.
    let twoColumns: Bool
    let retry: () -> Void
    @State private var confirmWrong = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            ScrollView {
                content
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 6)
            }
        }
        .padding(.vertical, 14)
        .padding(.horizontal, 8)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .glassPanel()
        .alert("Is this the wrong album?", isPresented: $confirmWrong) {
            Button("Cancel", role: .cancel) {}
            Button("Wrong Album", role: .destructive) {
                Task { await loader.reject(albumID: albumID, model: model) }
            }
        } message: {
            Text("Stream SR11 forgets this info and looks for other matches. Cover searches for this album won't offer it again either. Nothing on the SR11 changes.")
        }
    }

    private var info: AlbumInfo? {
        if case .answer(let answer) = loader.phase { return answer.info }
        return nil
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            Text("About This Album")
                .font(.headline)
            Spacer()
            Menu {
                if lookups {
                    Button("Look Up Again") {
                        Task { await loader.lookUpAgain(albumID: albumID, model: model) }
                    }
                    .disabled(loader.isWorking)
                    if info != nil {
                        Button("Wrong Album…") { confirmWrong = true }
                    }
                    Divider()
                }
                Button("Hide Album Info") { showsPanel = false }
            } label: {
                Image(systemName: "ellipsis.circle")
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .tint(Color(palette.secondaryText))
            .rebuiltForLightOrDark()
            .accessibilityLabel("Album info options")
            .help("Album info options. You can show a hidden panel again in Settings.")
        }
        .padding(.horizontal, 10)
    }

    @ViewBuilder
    private var content: some View {
        switch loader.phase {
        case .loading:
            ProgressView().controlSize(.small)
        case .off:
            turnOn
        case .searching:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                note("Looking up this album… The first time can take up to half a minute.")
            }
        case .failed:
            VStack(alignment: .leading, spacing: 12) {
                note("The album info couldn’t be loaded. MusicBrainz may be busy, or this Mac may be offline.")
                Button("Try Again", action: retry)
            }
        case .answer(let answer):
            if let info = answer.info {
                VStack(alignment: .leading, spacing: 16) {
                    AlbumInfoDetails(info: info, twoColumns: twoColumns)
                        .id(info.releaseGroupId)
                    if answer.creditsPending, lookups { missingCredits }
                }
            } else if !answer.choices.isEmpty {
                choices(answer.choices)
            } else {
                note("MusicBrainz has no clear match for this album.")
            }
        }
    }

    @ViewBuilder
    private var missingCredits: some View {
        if loader.isWorking {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                note("Loading musicians and crew…")
            }
        } else {
            VStack(alignment: .leading, spacing: 12) {
                note("The musicians and crew couldn’t be loaded.")
                Button("Try Again", action: retry)
            }
        }
    }

    private func note(_ text: String) -> some View {
        Text(text)
            .font(.callout)
            .foregroundStyle(Color(palette.secondaryText))
            .fixedSize(horizontal: false, vertical: true)
    }

    private var turnOn: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("See who made each album, when it came out and the story behind it.")
                .fixedSize(horizontal: false, vertical: true)
            note("Once this is on, Stream SR11 looks up the album you are playing and the next one in the queue while the Listening Room is open. It sends the album title, artist and sometimes a few song titles to MusicBrainz, and the matching article’s name to Wikipedia. Both see your internet address. The results are kept on this Mac. You can turn this off in Settings.")
            Button("Turn On Album Info") { lookups = true }
                .buttonStyle(.borderedProminent)
        }
    }

    private func choices(_ items: [AlbumInfoChoice]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            note(items.count == 1 ? "Is this the album?" : "Which album is this?")
            ForEach(items) { item in
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.title).lineLimit(2)
                        Text(item.detail)
                            .font(.caption)
                            .foregroundStyle(Color(palette.secondaryText))
                    }
                    Spacer(minLength: 0)
                    Button("Use") {
                        Task { await loader.choose(item, albumID: albumID, model: model) }
                    }
                    .controlSize(.small)
                    .disabled(!lookups)
                    .accessibilityLabel("Use \(item.title), \(item.detail)")
                }
            }
        }
    }
}

/// The facts themselves: introduction, dates, crew, musicians and sources.
private struct AlbumInfoDetails: View {
    let info: AlbumInfo
    let twoColumns: Bool
    @Environment(\.schemePalette) private var palette
    @State private var showsAll = false

    private static let shortIntroduction = 420

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let introduction = info.introduction {
                VStack(alignment: .leading, spacing: 4) {
                    Text(introduction.text)
                        .lineSpacing(2)
                        .lineLimit(showsAll || introduction.text.count <= Self.shortIntroduction ? nil : 6)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    if introduction.text.count > Self.shortIntroduction {
                        Button(showsAll ? "Show Less" : "Show More") { showsAll.toggle() }
                            .buttonStyle(.plain)
                            .font(.callout.weight(.medium))
                            .foregroundStyle(Color(palette.accent))
                    }
                }
            }
            let facts = info.facts()
            if !facts.isEmpty { FactGrid(facts: facts) }
            if twoColumns, !info.crew.isEmpty, !info.musicians.isEmpty {
                HStack(alignment: .top, spacing: 24) {
                    credits("Musicians", info.musicians)
                    credits("Crew", info.crew)
                }
            } else {
                credits("Musicians", info.musicians)
                credits("Crew", info.crew)
            }
            Text(sources)
                .font(.caption)
                .foregroundStyle(Color(palette.secondaryText))
                .tint(Color(palette.accent))
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder
    private func credits(_ title: String, _ items: [AlbumCredit]) -> some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 7) {
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                ForEach(items, id: \.role) { item in
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(item.role)
                            .foregroundStyle(Color(palette.secondaryText))
                            .frame(width: 104, alignment: .leading)
                        Text(item.namesText)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .font(.system(size: 12))
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityElement(children: .combine)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// Wikipedia's licence asks for its name, a link and the licence.
    private var sources: AttributedString {
        var text = AttributedString()
        if let introduction = info.introduction {
            text += AttributedString("Introduction from ")
            text += link("“\(introduction.title)” on Wikipedia", introduction.url)
            text += AttributedString(", ")
            text += link("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/")
            text += AttributedString(". ")
        }
        text += AttributedString("Facts and credits from ")
        text += link("MusicBrainz", info.musicbrainzUrl)
        text += AttributedString(".")
        return text
    }

    private func link(_ title: String, _ address: String) -> AttributedString {
        var text = AttributedString(title)
        if let url = URL(string: address), url.scheme == "https" { text.link = url }
        return text
    }
}
