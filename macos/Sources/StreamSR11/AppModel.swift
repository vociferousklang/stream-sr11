import AppKit
import Combine
import Foundation
import SwiftUI
import StreamSR11Core

@MainActor
final class AppModel: ObservableObject {
    enum Section: String, CaseIterable, Identifiable {
        case listeningRoom, search, overview, favourites, recentlyPlayed, albums, artists, tracks, genres, queue, playlists, dlna

        var id: String { rawValue }

        var title: String {
            switch self {
            case .listeningRoom: return "Listening Room"
            case .search: return "Search"
            case .overview: return "Overview"
            case .favourites: return "Favourites"
            case .recentlyPlayed: return "Recently Played"
            case .albums: return "Albums"
            case .artists: return "Artists"
            case .tracks: return "Tracks"
            case .genres: return "Genres"
            case .queue: return "Play Queue"
            case .playlists: return "Playlists"
            case .dlna: return "DLNA Servers"
            }
        }

        /// Library sections listed under "Library" in the sidebar.
        static var librarySections: [Section] {
            allCases.filter {
                $0 != .listeningRoom && $0 != .search && $0 != .dlna && $0 != .playlists
            }
        }

        var icon: String {
            switch self {
            case .listeningRoom: return "waveform"
            case .search: return "magnifyingglass"
            case .overview: return "square.grid.2x2"
            case .favourites: return "heart"
            case .recentlyPlayed: return "clock"
            case .albums: return "rectangle.stack"
            case .artists: return "music.mic"
            case .tracks: return "music.note.list"
            case .genres: return "guitars"
            case .queue: return "list.bullet"
            case .playlists: return "music.note.list"
            case .dlna: return "network"
            }
        }
    }

    enum ConnectionState: Equatable {
        case disconnected
        case connecting
        case connected
        case disconnecting
        case error(String)

        var label: String {
            switch self {
            case .disconnected: return "Disconnected"
            case .connecting: return "Connecting…"
            case .connected: return "Connected"
            case .disconnecting: return "Disconnecting…"
            case .error: return "Connection error"
            }
        }

        var isConnected: Bool {
            if case .connected = self { return true }
            return false
        }
    }

    enum StorageState: Equatable {
        case unknown
        case initialising
        case ready
        case unavailable(String)

        var isReady: Bool {
            if case .ready = self { return true }
            return false
        }

        var isInitialising: Bool {
            if case .initialising = self { return true }
            return false
        }

        var label: String {
            switch self {
            case .unknown: return "USB storage not checked"
            case .initialising: return "Initialising USB storage…"
            case .ready: return "Ready for playback"
            case .unavailable: return "USB storage unavailable"
            }
        }
    }

    enum ModelError: LocalizedError {
        case backendUnavailable
        case staleSession
        case message(String)

        var errorDescription: String? {
            switch self {
            case .message(let text):
                return text
            case .backendUnavailable:
                return "The local library backend is not ready."
            case .staleSession:
                return "The local backend restarted. Refresh and try again."
            }
        }
    }

    @Published var section: Section = .listeningRoom {
        didSet {
            guard oldValue != section else { return }
            navigationPath = NavigationPath()
            Task { await loadSection(section) }
        }
    }
    /// Pages opened on top of the current section.
    @Published var navigationPath = NavigationPath()
    @Published var backendState: BackendController.State = .stopped
    @Published var health: HealthResponse?
    /// A new user's app: the helper runs, but nothing has been scanned yet.
    var hasNoLibrary: Bool { health?.libraryMissing == true }
    @Published var stats: LibraryStats?
    @Published private(set) var scanStatus: LibraryScanStatus?
    /// Why a scan could not be started; a scan's own outcome is in its status.
    @Published private(set) var scanMessage: String?
    @Published var deviceSheet: DeviceSheet?
    /// Address to offer when the scan sheet opens next.
    var scanAddress: String?
    @Published private(set) var finder: Finder = .idle

    @Published private(set) var dlnaSearch: DlnaSearch = .notStarted
    let dlnaCovers = DlnaCoverIndex()
    private var dlnaArtTasks: [String: Task<NSImage?, Never>] = [:]
    private let dlnaArtCache = NSCache<NSString, NSImage>()
    let dlnaPlayer = DlnaPlayerModel()

    enum DlnaSearch: Equatable {
        case notStarted, searching
        case finished(DlnaSearchResponse)
        case failed(String)
    }

    enum DeviceSheet: String, Identifiable {
        case scan, find
        var id: String { rawValue }
    }

    enum Finder: Equatable {
        case idle, looking, nothing
        case found([String])
    }
    private(set) var albumArtists: [Int: String] = [:]
    @Published var albums: [AlbumSummary] = [] {
        didSet {
            // Use the album artist on compilation covers even when a track
            // credits a different performer.
            albumArtists = albums.reduce(into: [:]) { $0[$1.id] = $1.artist }
        }
    }
    /// Genre group shown on the Albums page; nil shows every album.
    @Published var albumGenre: String?
    @Published var albumSort: AlbumSort = .name
    @Published var favourites: FavouritesResponse?
    /// Why a DLNA favourite could not be played.
    @Published var dlnaFavouriteMessage: String?
    /// Saved playlists, by name. Nil until read.
    @Published var playlists: [PlaylistSummary]?
    /// Why a playlist could not be read, saved or played.
    @Published var playlistMessage: String?
    /// Asks for the New Playlist sheet, with what it starts with.
    @Published var playlistDraft: PlaylistAddition?
    @Published var playHistory: PlayHistoryResponse?
    /// Why favourites or history could not be read or saved.
    @Published var userLibraryMessage: String?
    @Published var artists: [ArtistSummary] = []
    @Published var genres: [GenreSummary] = []
    @Published var tracks: [TrackSummary] = []
    @Published var tracksTotal = 0
    @Published var trackSort = "title"
    @Published var searchText = ""
    @Published var searchResults: SearchResponse?
    @Published var isSearching = false
    @Published var isLoading = false
    @Published var isLoadingMore = false
    @Published var errorMessage: String?
    @Published var terminationError: String?
    @Published var backendDiagnostics = ""
    @Published var hostHint: String?

    @Published var connectionState: ConnectionState = .disconnected
    @Published var storageState: StorageState = .unknown
    @Published var serviceStatus: ServiceStatusResponse?
    @Published var capabilities: CapabilitiesResponse?
    /// Now playing without the per-second progress fields:
    /// the position is published separately through `playbackProgress`,
    /// so a progress tick does not re-render the whole window.
    @Published var nowPlaying: NowPlayingResponse?
    @Published var nowPlayingTrack: TrackSummary? {
        didSet {
            if oldValue?.albumId != nowPlayingTrack?.albumId {
                refreshNowPlayingArtworkColour()
            }
        }
    }
    private var detailLooks = 0
    /// Observed only by the progress display.
    let playbackProgress = PlaybackProgress()
    /// Average colour of the current cover, for the Album Art scheme.
    @Published private(set) var nowPlayingArtworkColour: RGBA?
    private var artworkColourTask: Task<Void, Never>?
    @Published var uncertainty: UncertaintyResponse?
    @Published var playbackMessage: String?
    @Published var playbackUncertain = false
    @Published var isResolvingUncertainty = false
    @Published var enrichmentCoverage: ArtworkCoverage?
    @Published var enrichmentJob: EnrichmentJob?
    @Published var enrichmentMatch: EnrichmentMatch?
    @Published var enrichmentResult: EnrichmentResult?
    @Published var enrichmentMessage: String?
    @Published var albumLookup: AlbumLookupInfo?
    @Published var rejectedCandidateIDs: Set<String> = []
    /// Terms used for the search on screen, so "Use" applies the same match.
    private var enrichmentSearchTerms: (title: String?, artist: String?) = (nil, nil)
    @Published var queue: QueueSnapshot?
    @Published var queueMessage: String?
    @Published var isQueueCommandInFlight = false
    @Published var enrichmentAvailable = true
    @Published var isEnrichmentRunning = false
    @Published private(set) var artworkRevision = UUID()
    @Published var isPlaybackCommandInFlight = false
    @Published private(set) var backendSession = UUID()
    @Published private(set) var catalogueSession = UUID()
    @Published private(set) var lastPlaybackRequestID: String?

    let backend = BackendController()
    let lifecycleGate = LifecycleGate()
    private lazy var terminationCoordinator = BackendTerminationCoordinator(
        gate: lifecycleGate,
        stopBackend: { [weak self] in
            await self?.backend.stop() ?? true
        },
        shutdownDetail: { [weak self] in
            self?.backend.shutdownError
        }
    )
    private var api: StreamSR11APIClient?
    private var cancellables = Set<AnyCancellable>()
    private var searchTask: Task<Void, Never>?
    private var tracksTask: Task<Void, Never>?
    private var tracksRequestID = UUID()
    private var playbackPollTask: Task<Void, Never>?
    private var enrichmentPollTask: Task<Void, Never>?
    private var scanPollTask: Task<Void, Never>?
    private var connectionRequestID = UUID()
    private var didConnect = false
    private let artworkCache = NSCache<NSNumber, NSImage>()
    private var artworkInFlight: [Int: Task<NSImage?, Never>] = [:]

    init() {
        artworkCache.countLimit = 800
        dlnaArtCache.countLimit = 800
        dlnaArtCache.totalCostLimit = 64 * 1024 * 1024
        backend.$state
            .receive(on: RunLoop.main)
            .sink { [weak self] state in
                guard let self else { return }
                self.backendState = state
                self.handleBackendState(state)
            }
            .store(in: &cancellables)
        backend.$diagnostics
            .receive(on: RunLoop.main)
            .sink { [weak self] text in
                self?.backendDiagnostics = text
            }
            .store(in: &cancellables)
    }

    // --- lifecycle -----------------------------------------------------

    func start() async {
        guard !didConnect else { return }
        if case .ready = backendState { return }
        guard lifecycleGate.begin() else { return }
        defer { lifecycleGate.end() }
        await launchBackend()
    }

    func restartBackend() {
        guard lifecycleGate.begin() else { return }
        Task { @MainActor in
            defer { lifecycleGate.end() }
            didConnect = false
            api = nil
            endBackendSession()
            let stopped = await backend.stop()
            guard stopped else { return }
            await launchBackend()
        }
    }

    /// Called by the application delegate while macOS termination is deferred.
    /// Returns `false` when the app must stay open, after publishing a
    /// caller-visible failure message.
    func requestTermination() async -> Bool {
        switch await terminationCoordinator.requestTermination() {
        case .terminate:
            terminationError = nil
            return true
        case .stayOpen(let message):
            terminationError = message
            return false
        }
    }

    private func launchBackend() async {
        let folder = BackendConfiguration.backendDirectory()
        let python = BackendConfiguration.pythonExecutable()
        _ = await backend.start(
            configuration: BackendConfiguration.load().launchConfiguration(
                backend: folder ?? Bundle.main.bundleURL,
                python: python ?? Bundle.main.bundleURL
            ),
            validationMessage: BackendConfiguration.startProblem(backend: folder, python: python)
        )
    }

    func applySettings(_ configuration: BackendConfiguration) {
        configuration.save()
        restartBackend()
    }

    private func handleBackendState(_ state: BackendController.State) {
        switch state {
        case .ready(let baseURL, let token):
            guard !didConnect else { return }
            didConnect = true
            beginBackendSession()
            let client = StreamSR11APIClient(baseURL: baseURL, token: token)
            api = client
            dlnaPlayer.reset(api: client)
            Task { await loadInitial(client) }
        case .failed(let message):
            didConnect = false
            api = nil
            endBackendSession()
            connectionState = .error(message)
            errorMessage = message
        case .starting:
            errorMessage = nil
        case .stopping:
            didConnect = false
            api = nil
            endBackendSession()
            errorMessage = nil
        case .stopped:
            didConnect = false
            api = nil
            endBackendSession()
        }
    }

    private func beginBackendSession() {
        backendSession = UUID()
        catalogueSession = UUID()
        lastPlaybackRequestID = nil
        artworkCache.removeAllObjects()
        artworkInFlight.removeAll()
        albums = []
        artists = []
        genres = []
        tracks = []
        tracksTotal = 0
        searchResults = nil
        favourites = nil
        playlists = nil
        playHistory = nil
        userLibraryMessage = nil
        health = nil
        stats = nil
        hostHint = nil
        errorMessage = nil
        connectionState = .disconnected
        serviceStatus = nil
        capabilities = nil
        nowPlaying = nil
        nowPlayingTrack = nil
        playbackProgress.update(nil)
        uncertainty = nil
        playbackMessage = nil
        isPlaybackCommandInFlight = false
        enrichmentCoverage = nil
        enrichmentJob = nil
        enrichmentMatch = nil
        enrichmentResult = nil
        enrichmentMessage = nil
        albumLookup = nil
        queue = nil
        queueMessage = nil
        isQueueCommandInFlight = false
        isEnrichmentRunning = false
        enrichmentPollTask?.cancel()
        scanPollTask?.cancel()
        scanPollTask = nil
        scanStatus = nil
        scanMessage = nil
        finder = .idle
        dlnaSearch = .notStarted
        dlnaArtTasks.values.forEach { $0.cancel() }
        dlnaArtTasks.removeAll()
        dlnaCovers.clear()
        dlnaArtCache.removeAllObjects()
        connectionRequestID = UUID()
        stopPlaybackPolling()
        searchTask?.cancel()
        tracksTask?.cancel()
        tracksRequestID = UUID()
    }

    private func endBackendSession() {
        dlnaPlayer.reset(api: nil)
        stopPlaybackPolling()
        searchTask?.cancel()
        tracksTask?.cancel()
        artworkInFlight.removeAll()
        artworkCache.removeAllObjects()
        connectionState = .disconnected
        serviceStatus = nil
        capabilities = nil
        nowPlaying = nil
        nowPlayingTrack = nil
        playbackProgress.update(nil)
        uncertainty = nil
        isPlaybackCommandInFlight = false
        enrichmentJob = nil
        enrichmentMatch = nil
        enrichmentResult = nil
        enrichmentMessage = nil
        albumLookup = nil
        queue = nil
        queueMessage = nil
        isQueueCommandInFlight = false
        isEnrichmentRunning = false
        enrichmentPollTask?.cancel()
        connectionRequestID = UUID()
    }

    /// Applies fresh catalogue statistics and invalidates generation-scoped
    /// views/caches when the published generation changed.
    private func applyStats(_ newStats: LibraryStats) {
        let changed = stats?.generationId != newStats.generationId
        stats = newStats
        guard changed else { return }
        catalogueSession = UUID()
        albums = []
        artists = []
        genres = []
        tracks = []
        tracksTotal = 0
        searchResults = nil
        albumGenre = nil
        favourites = nil
        playlists = nil
        playHistory = nil
        artworkCache.removeAllObjects()
        artworkInFlight.removeAll()
        nowPlayingTrack = nil
        tracksTask?.cancel()
        tracksRequestID = UUID()
        if !searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            searchTextChanged(searchText)
        }
    }

    // --- library loading ----------------------------------------------

    private func loadInitial(_ client: StreamSR11APIClient) async {
        let session = backendSession
        isLoading = true
        errorMessage = nil
        do {
            async let healthTask = client.health()
            async let statsTask = client.stats()
            let health = try await healthTask
            guard session == backendSession else { return }
            self.health = health
            guard health.libraryMissing != true else {
                // A new user has no library yet: an empty state, not an error.
                _ = try? await statsTask
                // DLNA favourites need no library.
                await loadFavourites()
                if session == backendSession { isLoading = false }
                return
            }
            let stats = try await statsTask
            guard session == backendSession else { return }
            self.applyStats(stats)
            self.hostHint = health.hostHint
            await loadSection(section, force: true)
            if section != .favourites { await loadFavourites() }
            if section != .playlists { await loadPlaylists() }
            await refreshEnrichmentCoverage()
        } catch {
            guard session == backendSession else { return }
            errorMessage = error.localizedDescription
        }
        if session == backendSession { isLoading = false }
    }

    // --- scanning the SR11 ---------------------------------------------

    /// The SR11 takes one connection at a time, so playback goes first.
    var canScan: Bool {
        guard isBackendReady, scanStatus?.isRunning != true else { return false }
        switch connectionState {
        case .disconnected, .error: return !serviceMayBeActive
        case .connecting, .connected, .disconnecting: return false
        }
    }

    /// Why `canScan` is false, for the person waiting.
    var deviceBusyReason: String {
        if scanStatus?.isRunning == true {
            return "Stream SR11 is already reading from the SR11."
        }
        return "Disconnect from the SR11 first. It takes one connection at a time."
    }

    /// Listens for SR11s on the network. Nothing is sent to them.
    func findSR11() async {
        guard let api, finder != .looking else { return }
        let session = backendSession
        finder = .looking
        let search = try? await api.findSR11()
        guard session == backendSession else { return }
        let addresses = search?.addresses ?? []
        finder = addresses.isEmpty ? .nothing : .found(addresses)
    }

    // --- DLNA servers --------------------------------------------------

    func searchDlna() async {
        guard let api, dlnaSearch != .searching else { return }
        let session = backendSession
        dlnaSearch = .searching
        let outcome: DlnaSearch
        do {
            outcome = .finished(try await api.searchDlna())
        } catch {
            outcome = .failed(error.localizedDescription)
        }
        guard session == backendSession else { return }
        dlnaSearch = outcome
    }

    /// Whether the helper knows this server, as after a search that found it.
    func knowsDlnaServer(_ id: String) -> Bool {
        guard case .finished(let found) = dlnaSearch else { return false }
        return found.servers.contains { $0.id == id }
    }

    /// Searches once if the server is not known, as for a favourite opened
    /// before the DLNA page was. Nil when found, else what to tell.
    func findDlnaServer(_ id: String, name: String) async -> String? {
        if knowsDlnaServer(id) { return nil }
        while dlnaSearch == .searching {
            try? await Task.sleep(nanoseconds: 200_000_000)
        }
        if !knowsDlnaServer(id) { await searchDlna() }
        if knowsDlnaServer(id) { return nil }
        return "\(name) was not found on your network. Check that it is switched on, then try again."
    }

    func dlnaPage(_ place: DlnaPlace, offset: Int) async throws -> DlnaPage {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        if let problem = await findDlnaServer(place.server.id, name: place.server.name) {
            throw ModelError.message(problem)
        }
        let page = try await api.browseDlna(
            server: place.server.id, objectID: place.objectID, offset: offset,
        )
        guard session == backendSession else { throw CancellationError() }
        dlnaCovers.remember(page, in: place)
        return page
    }

    func dlnaArt(_ key: String, cachedOnly: Bool = false) async -> NSImage? {
        if let cached = dlnaArtCache.object(forKey: key as NSString) { return cached }
        let session = backendSession
        if let pending = dlnaArtTasks[key] {
            let image = await pending.value
            return session == backendSession ? image : nil
        }
        guard !cachedOnly, let api else { return nil }
        let task = Task { () -> NSImage? in
            guard let data = try? await api.dlnaArt(key), !Task.isCancelled else { return nil }
            return await Self.thumbnail(data)
        }
        dlnaArtTasks[key] = task
        let picture = await task.value
        guard session == backendSession else { return nil }
        dlnaArtTasks[key] = nil
        if let picture {
            let rep = picture.representations.first
            let cost = (rep?.pixelsWide ?? 520) * (rep?.pixelsHigh ?? 520) * 4
            dlnaArtCache.setObject(picture, forKey: key as NSString, cost: cost)
        }
        return picture
    }

    private static func thumbnail(_ data: Data) async -> NSImage? {
        // Servers often send the full-size cover; keep only what is shown.
        let image = await Task.detached { () -> CGImage? in
            guard let source = CGImageSourceCreateWithData(data as CFData, nil)
            else { return nil }
            return CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 520,
            ] as CFDictionary)
        }.value
        guard let image else { return nil }
        return NSImage(cgImage: image, size: .zero)
    }

    func forgetScanOutcome() {
        scanMessage = nil
        if scanStatus?.isRunning != true { scanStatus = nil }
    }

    func refreshScanStatus() async {
        guard let api else { return }
        let session = backendSession
        guard let status = try? await api.scanStatus(),
              session == backendSession else { return }
        scanStatus = status
        if status.isRunning { followScan(api) }
    }

    func startScan(host: String) async {
        await startDeviceWork { try await $0.startScan(host: host) }
    }

    func checkAddress(_ host: String) async {
        await startDeviceWork { try await $0.checkAddress(host: host) }
    }

    private func startDeviceWork(
        _ start: (StreamSR11APIClient) async throws -> LibraryScanStatus
    ) async {
        guard let api, canScan else { return }
        let session = backendSession
        scanMessage = nil
        do {
            let status = try await start(api)
            guard session == backendSession else { return }
            scanStatus = status
            followScan(api)
        } catch {
            guard session == backendSession else { return }
            scanStatus = nil
            let reason = error.localizedDescription
            scanMessage = reason.prefix(1).uppercased() + reason.dropFirst()
        }
    }

    func cancelScan() async {
        guard let api else { return }
        let session = backendSession
        if let status = try? await api.cancelScan(), session == backendSession,
           status.isRunning {
            scanStatus = status
        }
    }

    private func followScan(_ api: StreamSR11APIClient) {
        guard scanPollTask == nil else { return }
        let session = backendSession
        scanPollTask = Task { [weak self] in
            defer { if self?.backendSession == session { self?.scanPollTask = nil } }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 500_000_000)
                guard let self, session == self.backendSession, !Task.isCancelled
                else { return }
                guard let status = try? await api.scanStatus(),
                      session == self.backendSession else { continue }
                self.scanStatus = status
                guard !status.isRunning else { continue }
                if status.state == .finished { await self.scanFinished(status, api) }
                return
            }
        }
    }

    private func scanFinished(_ status: LibraryScanStatus,
                              _ api: StreamSR11APIClient) async {
        // The helper already uses this address; remember it for next time.
        if let host = status.host {
            var configuration = BackendConfiguration.load()
            configuration.sr11Host = host
            configuration.save()
        }
        if status.task == .address {
            hostHint = status.host
            // An earlier failure was about the old address.
            if case .error = connectionState { connectionState = .disconnected }
        } else if hasNoLibrary {
            await loadInitial(api)
            // The scan screen has just gone; keep its one explanation visible.
            if status.repeatedNamesNote != nil { deviceSheet = .scan }
        } else {
            await refresh()
        }
    }

    func loadSection(_ section: Section, force: Bool = false) async {
        guard let api else { return }
        let session = backendSession
        do {
            switch section {
            case .overview:
                if stats == nil || force {
                    let value = try await api.stats()
                    guard session == backendSession else { return }
                    applyStats(value)
                }
            case .albums:
                if albums.isEmpty || force {
                    let value = try await fetchAllAlbums(api)
                    guard session == backendSession else { return }
                    albums = value
                }
            case .favourites:
                await loadFavourites()
            case .playlists:
                await loadPlaylists()
            case .recentlyPlayed:
                await loadPlayHistory()
            case .artists:
                if artists.isEmpty || force {
                    let value = try await fetchAllArtists(api)
                    guard session == backendSession else { return }
                    artists = value
                }
            case .genres:
                if genres.isEmpty || force {
                    let value = try await fetchAllGenres(api)
                    guard session == backendSession else { return }
                    genres = value
                }
            case .tracks:
                if tracks.isEmpty || force {
                    await loadTracks(reset: true)
                }
            case .queue, .listeningRoom:
                await refreshQueue()
            case .search:
                if force { searchTextChanged(searchText) }
            case .dlna:
                if force { await searchDlna() }
            }
        } catch {
            guard session == backendSession else { return }
            errorMessage = error.localizedDescription
        }
    }

    // --- favourites and play history --------------------------

    func isFavourite(_ kind: FavouriteKind, id: Int) -> Bool {
        favourites?.contains(kind, id: id) ?? false
    }

    func loadFavourites() async {
        guard let api else { return }
        let session = backendSession
        do {
            let value = try await api.favourites()
            guard session == backendSession else { return }
            favourites = value
            userLibraryMessage = nil
        } catch {
            guard session == backendSession else { return }
            userLibraryMessage = error.localizedDescription
        }
    }

    func toggleFavourite(_ kind: FavouriteKind, id: Int) async {
        guard let api else { return }
        let session = backendSession
        do {
            let value = try await api.setFavourite(
                kind, id: id, favourite: !isFavourite(kind, id: id),
            )
            guard session == backendSession else { return }
            favourites = value
            userLibraryMessage = nil
        } catch {
            guard session == backendSession else { return }
            userLibraryMessage = error.localizedDescription
        }
    }

    /// Saved entries for this DLNA song or album, wherever it was hearted.
    func dlnaFavouriteMatches(_ item: DlnaFavourite) -> [DlnaFavourite] {
        favourites?.dlna.matches(item) ?? []
    }

    /// The song in the DLNA queue as a favourite, named by its server.
    func dlnaFavourite(for song: DlnaSong) -> DlnaFavourite? {
        guard let server = song.server else { return nil }
        var name = server
        if case .finished(let found) = dlnaSearch,
           let known = found.servers.first(where: { $0.id == server }) {
            name = known.name
        } else if let saved = favourites?.dlna.tracks.first(where: { $0.server == server }) {
            name = saved.serverName
        }
        return DlnaFavourite(song: song, serverName: name)
    }

    func isDlnaFavourite(_ item: DlnaFavourite) -> Bool {
        !dlnaFavouriteMatches(item).isEmpty
    }

    /// Hearts it, or removes every saved copy of it.
    func toggleDlnaFavourite(_ item: DlnaFavourite) async {
        guard let api else { return }
        let session = backendSession
        let saved = dlnaFavouriteMatches(item)
        do {
            var value: FavouritesResponse?
            if saved.isEmpty {
                value = try await api.setDlnaFavourite(item, saved: true)
            } else {
                for entry in saved {
                    value = try await api.setDlnaFavourite(entry, saved: false)
                }
            }
            guard session == backendSession else { return }
            if let value { favourites = value }
            userLibraryMessage = nil
        } catch {
            guard session == backendSession else { return }
            userLibraryMessage = error.localizedDescription
        }
    }

    /// Plays a hearted DLNA song from its list, or a hearted album.
    func playDlnaFavourite(_ item: DlnaFavourite, add: Bool = false) async {
        dlnaFavouriteMessage = nil
        if let problem = await findDlnaServer(item.server, name: item.serverName) {
            dlnaFavouriteMessage = problem
            return
        }
        switch (item.kind, add) {
        case (.track, false): await dlnaPlayer.send(.playSong(item))
        case (.track, true): await dlnaPlayer.send(.addSong(item, upcoming: false))
        case (.album, false): await dlnaPlayer.send(.play(item.place, position: nil))
        case (.album, true):
            await dlnaPlayer.send(.add(item.place, position: nil, upcoming: false))
        }
        // The DLNA bar may not be showing on this page.
        dlnaFavouriteMessage = dlnaPlayer.problem
    }

    // --- saved playlists -------------------------------------------

    private var playlistListRequest = UUID()

    func loadPlaylists() async {
        guard let api else { return }
        let session = backendSession
        let request = UUID()
        playlistListRequest = request
        do {
            let value = try await api.playlists()
            guard session == backendSession, request == playlistListRequest else { return }
            playlists = value.playlists
            playlistMessage = nil
        } catch {
            guard session == backendSession, request == playlistListRequest else { return }
            playlistMessage = error.localizedDescription
        }
    }

    /// Runs one playlist change; nil when it failed, with the reason shown.
    @discardableResult
    func changePlaylist<T>(_ change: (StreamSR11APIClient) async throws -> T) async -> T? {
        guard let api else { return nil }
        let session = backendSession
        do {
            let value = try await change(api)
            guard session == backendSession else { return nil }
            playlistMessage = nil
            await loadPlaylists()
            guard session == backendSession else { return nil }
            return value
        } catch {
            guard session == backendSession else { return nil }
            playlistMessage = error.localizedDescription
            return nil
        }
    }

    func playlist(_ id: Int) async throws -> PlaylistDetail {
        guard let api else { throw ModelError.backendUnavailable }
        return try await api.playlist(id)
    }

    @discardableResult
    func createPlaylist(named name: String, with addition: PlaylistAddition) async
        -> PlaylistDetail? {
        await changePlaylist { try await $0.createPlaylist(name: name, with: addition) }
    }

    func addToPlaylist(_ playlist: PlaylistSummary, _ addition: PlaylistAddition) async {
        await changePlaylist { try await $0.addToPlaylist(playlist.id, addition) }
    }

    /// Opens a playlist's page from anywhere.
    func openPlaylist(_ playlist: PlaylistSummary) {
        section = .playlists
        navigationPath = NavigationPath([playlist])
    }

    /// Replaces the play queue by the playlist's songs and plays from one.
    /// Skip missing or ambiguous recordings.
    func playPlaylist(_ playlist: PlaylistDetail, from entry: Int? = nil) async {
        let tracks = playlist.playable
        guard !tracks.isEmpty else {
            playlistMessage = "None of these recordings could be matched to the current library."
            return
        }
        let start: Int
        if let entry {
            guard let index = playlist.playableIndex(of: entry) else {
                playlistMessage = "This recording is unavailable."
                return
            }
            start = index
        } else {
            start = 0
        }
        await queueCommand { api in
            let snapshot = try await api.queueReplace(
                deviceTrackIDs: tracks.map(\.deviceTrackId),
                expectedGenerationID: tracks.first?.generationId,
                expectedProfileKey: tracks.first?.deviceProfileKey,
            )
            if start > 0, start < snapshot.entries.count {
                return try await api.queuePlayEntry(entryID: snapshot.entries[start].entryId)
            }
            return try await api.queuePlay()
        }
    }

    func loadPlayHistory() async {
        guard let api else { return }
        let session = backendSession
        do {
            let value = try await api.playHistory()
            guard session == backendSession else { return }
            // Re-read while the page is open; publish only real changes.
            if playHistory != value { playHistory = value }
            if userLibraryMessage != nil { userLibraryMessage = nil }
        } catch {
            guard session == backendSession, !Task.isCancelled else { return }
            userLibraryMessage = error.localizedDescription
        }
    }

    func clearPlayHistory() async {
        guard let api else { return }
        let session = backendSession
        do {
            let value = try await api.clearPlayHistory()
            guard session == backendSession else { return }
            playHistory = value
            userLibraryMessage = nil
        } catch {
            guard session == backendSession else { return }
            userLibraryMessage = error.localizedDescription
        }
    }

    private func fetchAllAlbums(_ api: StreamSR11APIClient) async throws
        -> [AlbumSummary] {
        var result: [AlbumSummary] = []
        var offset = 0
        while true {
            let page = try await api.albums(limit: 500, offset: offset)
            result.append(contentsOf: page.items)
            offset += page.items.count
            if page.items.isEmpty || offset >= page.total { break }
        }
        return result
    }

    private func fetchAllArtists(_ api: StreamSR11APIClient) async throws
        -> [ArtistSummary] {
        var result: [ArtistSummary] = []
        var offset = 0
        while true {
            let page = try await api.artists(limit: 500, offset: offset)
            result.append(contentsOf: page.items)
            offset += page.items.count
            if page.items.isEmpty || offset >= page.total { break }
        }
        return result
    }

    private func fetchAllGenres(_ api: StreamSR11APIClient) async throws
        -> [GenreSummary] {
        var result: [GenreSummary] = []
        var offset = 0
        while true {
            let page = try await api.genres(limit: 500, offset: offset)
            result.append(contentsOf: page.items)
            offset += page.items.count
            if page.items.isEmpty || offset >= page.total { break }
        }
        return result
    }

    func loadTracks(reset: Bool = false) async {
        guard let api else { return }
        if reset {
            tracksRequestID = UUID()
            tracks = []
            tracksTotal = 0
        }
        let requestID = tracksRequestID
        let session = backendSession
        let offset = tracks.count
        do {
            let page = try await api.tracks(
                limit: 500, offset: offset, sort: trackSort,
            )
            guard session == backendSession,
                  requestID == tracksRequestID,
                  !Task.isCancelled else { return }
            guard offset == tracks.count else { return }
            tracks.append(contentsOf: page.items)
            tracksTotal = page.total
        } catch {
            guard session == backendSession, requestID == tracksRequestID else {
                return
            }
            errorMessage = error.localizedDescription
        }
    }

    func loadMoreTracks() async {
        guard !isLoadingMore, tracks.count < tracksTotal else { return }
        isLoadingMore = true
        await loadTracks()
        isLoadingMore = false
    }

    func setTrackSort(_ sort: String) {
        guard sort != trackSort else { return }
        trackSort = sort
        tracksTask?.cancel()
        tracksRequestID = UUID()
        tracksTask = Task { await loadTracks(reset: true) }
    }

    func refresh() async {
        // The helper looks for a library when it starts.
        guard let api, !hasNoLibrary else {
            restartBackend()
            return
        }
        tracksTask?.cancel()
        tracksRequestID = UUID()
        searchTask?.cancel()
        let session = backendSession
        isLoading = true
        errorMessage = nil
        do {
            let health = try await api.health()
            let stats = try await api.stats()
            guard session == backendSession else { return }
            self.health = health
            self.applyStats(stats)
            self.hostHint = health.hostHint
            await loadSection(section, force: true)
            if section != .favourites { await loadFavourites() }
            if section != .playlists { await loadPlaylists() }
            await refreshEnrichmentCoverage()
            if case .connected = connectionState {
                await refreshNowPlaying()
            }
        } catch {
            guard session == backendSession else { return }
            errorMessage = error.localizedDescription
        }
        if session == backendSession { isLoading = false }
    }

    /// The owner typed in the search box: show the results page, also when an
    /// album or artist page is open on top of it.
    func searchTextEdited(_ text: String) {
        if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            section = .search
        }
        if section == .search, !navigationPath.isEmpty {
            navigationPath = NavigationPath()
        }
        searchTextChanged(text)
    }

    func searchTextChanged(_ text: String) {
        searchTask?.cancel()
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            searchResults = nil
            isSearching = false
            return
        }
        isSearching = true
        let session = backendSession
        searchTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 220_000_000)
            guard !Task.isCancelled, let self, let api = self.api,
                  session == self.backendSession else {
                return
            }
            do {
                let result = try await api.search(trimmed, limit: 20)
                guard !Task.isCancelled, session == self.backendSession else {
                    return
                }
                self.searchResults = result
                self.isSearching = false
            } catch {
                guard !Task.isCancelled, session == self.backendSession else {
                    return
                }
                self.errorMessage = error.localizedDescription
                self.isSearching = false
            }
        }
    }

    /// One page of a single result group, for "Show all".
    func searchPage(_ text: String, group: SearchGroup, offset: Int)
        async throws -> SearchResponse {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        let value = try await api.search(
            text, limit: 200, offset: offset, group: group,
        )
        guard session == backendSession else { throw ModelError.staleSession }
        return value
    }

    func openAlbum(id: Int) async {
        let origin = section
        do {
            let album = try await fetchAlbum(id: id).album
            if section == origin { navigationPath.append(album) }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func openArtist(id: Int) async {
        let origin = section
        do {
            let artist = try await fetchArtist(id: id).artist
            if section == origin { navigationPath.append(artist) }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func fetchAlbum(id: Int) async throws -> AlbumDetail {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        let value = try await api.album(id: id)
        guard session == backendSession else { throw ModelError.staleSession }
        return value
    }

    func fetchArtist(id: Int) async throws -> ArtistDetail {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        let value = try await api.artist(id: id)
        guard session == backendSession else { throw ModelError.staleSession }
        return value
    }

    func fetchGenre(id: Int) async throws -> GenreDetail {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        let value = try await api.genre(id: id)
        guard session == backendSession else { throw ModelError.staleSession }
        return value
    }

    // --- album info ----------------------------------------------------

    func albumInfo(albumID: Int) async throws -> AlbumInfoAnswer {
        try await albumInfo { try await $0.albumInfo(albumID: albumID) }
    }

    func lookUpAlbumInfo(albumID: Int, choice: AlbumInfoChoice? = nil,
                         refresh: Bool = false) async throws -> AlbumInfoAnswer {
        try await albumInfo {
            try await $0.lookUpAlbumInfo(
                albumID: albumID, releaseGroupID: choice?.releaseGroupId,
                refresh: refresh,
            )
        }
    }

    func rejectAlbumInfo(albumID: Int) async throws -> AlbumInfoAnswer {
        try await albumInfo { try await $0.rejectAlbumInfo(albumID: albumID) }
    }

    private func albumInfo(
        _ request: (StreamSR11APIClient) async throws -> AlbumInfoAnswer,
    ) async throws -> AlbumInfoAnswer {
        guard let api else { throw ModelError.backendUnavailable }
        let session = backendSession
        let value = try await request(api)
        guard session == backendSession else { throw ModelError.staleSession }
        return value
    }

    // --- artwork -------------------------------------------------------

    func artworkImage(albumID: Int) async -> NSImage? {
        let session = backendSession
        let catalogue = catalogueSession
        let key = NSNumber(value: albumID)
        if let cached = artworkCache.object(forKey: key) {
            return cached
        }
        if let existing = artworkInFlight[albumID] {
            return await existing.value
        }
        guard let api else { return nil }
        let task = Task { () -> NSImage? in
            do {
                let data = try await api.artworkData(albumID: albumID)
                return NSImage(data: data)
            } catch {
                return nil
            }
        }
        artworkInFlight[albumID] = task
        let image = await task.value
        artworkInFlight[albumID] = nil
        guard session == backendSession, catalogue == catalogueSession else {
            return nil
        }
        if let image {
            artworkCache.setObject(image, forKey: key)
        }
        return image
    }

    // --- online artwork enrichment ------------------------------------

    func refreshEnrichmentCoverage() async {
        guard let api else { return }
        let session = backendSession
        do {
            let coverage = try await api.enrichmentCoverage()
            guard session == backendSession else { return }
            enrichmentCoverage = coverage
            enrichmentAvailable = true
        } catch {
            guard session == backendSession else { return }
            if let apiError = error as? StreamSR11APIError,
               case .server(_, let code, _) = apiError,
               code == "enrichment_unavailable" {
                enrichmentCoverage = nil
                enrichmentAvailable = false
                return
            }
            enrichmentMessage = error.localizedDescription
        }
    }

    func findMissingArtwork(limit: Int? = nil, autoAccept: Bool = true,
                            force: Bool = false) async {
        guard let api else { return }
        guard !isEnrichmentRunning else { return }
        let session = backendSession
        isEnrichmentRunning = true
        enrichmentMessage = "Starting online artwork lookup…"
        do {
            let job = try await api.startEnrichment(
                limit: limit, autoAccept: autoAccept, force: force,
            )
            guard session == backendSession else { return }
            enrichmentJob = job
            await pollEnrichmentJob(job.jobId, session: session)
        } catch {
            guard session == backendSession else { return }
            isEnrichmentRunning = false
            enrichmentMessage = error.localizedDescription
        }
    }

    func findArtworkForAlbum(_ album: AlbumSummary, title: String? = nil,
                             artist: String? = nil) async {
        guard let api else { return }
        guard !isEnrichmentRunning else { return }
        let session = backendSession
        isEnrichmentRunning = true
        defer { isEnrichmentRunning = false }
        enrichmentMatch = nil
        enrichmentResult = nil
        rejectedCandidateIDs = []
        enrichmentSearchTerms = (title, artist)
        enrichmentMessage = "Searching for a cover for \(album.name)… If MusicBrainz is busy this can take up to half a minute."
        do {
            let match = try await api.findArtwork(
                albumID: album.id, title: title, artist: artist,
            )
            guard session == backendSession else { return }
            enrichmentMatch = match
            let byTracks = (match.best?.score.warnings ?? []).contains {
                $0.contains("found by track titles")
            }
            switch match.decision {
            case "accepted":
                enrichmentMessage = "Strong match found. Review it before importing."
            case "review" where byTracks:
                enrichmentMessage = "Found by searching for this album's track titles. Check the cover before using it."
            case "review":
                enrichmentMessage = "Possible match. Check the cover before using it."
            default:
                enrichmentMessage = match.best == nil
                    ? "Nothing was found. Try different search terms."
                    : "No strong match was found. Check the covers below or try different search terms."
            }
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
    }

    func loadAlbumLookup(_ album: AlbumSummary) async {
        guard let api else { return }
        let session = backendSession
        do {
            let info = try await api.albumLookup(albumID: album.id)
            guard session == backendSession else { return }
            albumLookup = info
        } catch {
            guard session == backendSession else { return }
            albumLookup = nil
        }
    }

    func removeArtwork(for album: AlbumSummary, reject: Bool) async {
        guard let api else { return }
        guard !isEnrichmentRunning else { return }
        let session = backendSession
        isEnrichmentRunning = true
        defer { isEnrichmentRunning = false }
        do {
            let response = try await api.removeArtwork(
                albumID: album.id, reject: reject,
            )
            guard session == backendSession else { return }
            albumLookup = response.lookup
            enrichmentResult = nil
            enrichmentMessage = reject
                ? "Cover removed. That release won't be used for this album again."
                : "Cover removed from this Mac."
            didImportArtwork(albumID: album.id)
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
    }

    func rejectArtworkCandidate(_ candidate: EnrichmentCandidate,
                                for album: AlbumSummary) async {
        guard let api else { return }
        let session = backendSession
        do {
            let info = try await api.rejectArtworkCandidate(
                albumID: album.id, candidateID: candidate.id,
                releaseGroupID: candidate.releaseGroupId,
            )
            guard session == backendSession else { return }
            albumLookup = info
            rejectedCandidateIDs.insert(candidate.id)
            enrichmentMessage = "\(candidate.title) won't be offered for this album again."
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
    }

    func setArtworkLookupSkipped(_ skip: Bool, for album: AlbumSummary) async {
        guard let api else { return }
        let session = backendSession
        do {
            let info = try await api.setArtworkLookupSkipped(
                albumID: album.id, skip: skip,
            )
            guard session == backendSession else { return }
            albumLookup = info
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
    }

    func clearArtworkRejections(for album: AlbumSummary) async {
        guard let api else { return }
        let session = backendSession
        do {
            let info = try await api.clearArtworkRejections(albumID: album.id)
            guard session == backendSession else { return }
            albumLookup = info
            rejectedCandidateIDs = []
            enrichmentMessage = "Rejected releases cleared for this album."
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
    }

    func applyArtworkCandidate(_ candidate: EnrichmentCandidate,
                               for album: AlbumSummary) async {
        guard let api else { return }
        guard !isEnrichmentRunning else { return }
        let session = backendSession
        isEnrichmentRunning = true
        enrichmentMessage = "Downloading artwork for \(album.name)…"
        do {
            let result = try await api.applyArtwork(
                albumID: album.id, candidateID: candidate.id,
                title: enrichmentSearchTerms.title,
                artist: enrichmentSearchTerms.artist,
            )
            guard session == backendSession else { return }
            enrichmentResult = result
            enrichmentMessage = result.message
            if result.artworkImported {
                didImportArtwork(albumID: album.id)
                await loadAlbumLookup(album)
            }
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
        isEnrichmentRunning = false
    }

    func importArtwork(for album: AlbumSummary, data: Data,
                       contentType: String = "image/png") async {
        guard let api else { return }
        guard !isEnrichmentRunning else { return }
        let session = backendSession
        isEnrichmentRunning = true
        enrichmentMessage = "Importing artwork for \(album.name)…"
        do {
            let result = try await api.uploadArtwork(
                albumID: album.id, data: data, contentType: contentType,
            )
            guard session == backendSession else { return }
            enrichmentResult = result
            enrichmentMessage = result.message
            if result.artworkImported {
                didImportArtwork(albumID: album.id)
            }
        } catch {
            guard session == backendSession else { return }
            enrichmentMessage = error.localizedDescription
        }
        isEnrichmentRunning = false
    }

    func cancelEnrichment() async {
        guard let api, let job = enrichmentJob else { return }
        do {
            let updated = try await api.cancelEnrichmentJob(id: job.jobId)
            enrichmentJob = updated
            enrichmentMessage = "Cancelling after the current album…"
        } catch {
            enrichmentMessage = error.localizedDescription
        }
    }

    private func pollEnrichmentJob(_ jobID: String, session: UUID) async {
        guard let api else { return }
        enrichmentPollTask?.cancel()
        let task = Task { [weak self] in
            var lastFound = 0
            while !Task.isCancelled {
                guard let self, session == self.backendSession else { return }
                do {
                    let job = try await api.enrichmentJob(id: jobID)
                    guard session == self.backendSession else { return }
                    self.enrichmentJob = job
                    if job.progress.found > lastFound {
                        lastFound = job.progress.found
                        self.artworkRevision = UUID()
                    }
                    self.enrichmentMessage = Self.enrichmentSummary(job.progress)
                    if job.status != "running" && job.status != "cancelling" {
                        self.isEnrichmentRunning = false
                        if let error = job.error {
                            self.enrichmentMessage = error
                        }
                        await self.finishEnrichmentRefresh()
                        return
                    }
                } catch {
                    guard session == self.backendSession else { return }
                    self.isEnrichmentRunning = false
                    self.enrichmentMessage = error.localizedDescription
                    return
                }
                try? await Task.sleep(nanoseconds: 700_000_000)
            }
        }
        enrichmentPollTask = task
        await task.value
    }

    private func finishEnrichmentRefresh() async {
        guard let api else { return }
        let session = backendSession
        if let stats = try? await api.stats() {
            guard session == backendSession else { return }
            applyStats(stats)
        }
        await refreshEnrichmentCoverage()
        artworkRevision = UUID()
    }

    private func didImportArtwork(albumID: Int) {
        artworkCache.removeObject(forKey: NSNumber(value: albumID))
        artworkInFlight[albumID] = nil
        artworkRevision = UUID()
        Task { await refreshEnrichmentCoverage() }
    }

    private static func enrichmentSummary(_ progress: EnrichmentProgress) -> String {
        var parts = ["\(progress.processed)/\(progress.total) albums"]
        if progress.found > 0 { parts.append("\(progress.found) found") }
        if progress.ambiguous > 0 { parts.append("\(progress.ambiguous) to review") }
        if progress.unavailable > 0 { parts.append("\(progress.unavailable) unavailable") }
        if progress.failed > 0 { parts.append("\(progress.failed) failed") }
        if progress.paused == true {
            let provider = progress.provider ?? "Provider"
            let status = progress.providerStatus ?? "temporary limit"
            let seconds = Int((progress.resumeInSeconds ?? 0).rounded(.up))
            parts.append("\(provider) \(status); resuming in \(seconds)s")
        }
        if let name = progress.currentAlbumName {
            parts.append(name)
        }
        return parts.joined(separator: " · ")
    }

    // --- playback queue -----------------------------------------------

    func refreshQueue() async {
        guard let api else { return }
        let session = backendSession
        let requestID = connectionRequestID
        do {
            let snapshot = try await api.queueSnapshot(unless: queue)
            guard session == backendSession, requestID == connectionRequestID else { return }
            // Polled every second while the queue is visible or active.
            if queue != snapshot { queue = snapshot }
            if queueMessage != snapshot.message { queueMessage = snapshot.message }
        } catch {
            guard session == backendSession, requestID == connectionRequestID else { return }
            queueMessage = error.localizedDescription
        }
    }

    private func queueCommand(
        _ operation: @escaping (StreamSR11APIClient) async throws -> QueueSnapshot,
    ) async {
        guard let api else { return }
        guard !isQueueCommandInFlight else { return }
        let session = backendSession
        isQueueCommandInFlight = true
        defer { isQueueCommandInFlight = false }
        do {
            let snapshot = try await operation(api)
            guard session == backendSession else { return }
            queue = snapshot
            queueMessage = snapshot.message
        } catch {
            guard session == backendSession else { return }
            queueMessage = error.localizedDescription
        }
    }

    func playAlbum(_ album: AlbumSummary,
                   startingAt track: TrackSummary? = nil) async {
        await queueCommand {
            try await $0.queuePlayAlbum(
                albumID: album.id,
                startDeviceTrackID: track?.deviceTrackId,
                expectedGenerationID: self.stats?.generationId,
                expectedProfileKey: self.stats?.profileKey,
                expectedStartTitle: track?.title,
            )
        }
    }

    func addAlbumToQueue(_ album: AlbumSummary) async {
        await queueCommand {
            try await $0.queueAddAlbum(
                albumID: album.id,
                expectedGenerationID: self.stats?.generationId,
                expectedProfileKey: self.stats?.profileKey,
            )
        }
    }

    func addTrackToQueue(_ track: TrackSummary) async {
        await queueCommand {
            try await $0.queueAddTrack(
                deviceTrackID: track.deviceTrackId,
                expectedGenerationID: track.generationId,
                expectedProfileKey: track.deviceProfileKey,
                expectedTitle: track.title,
            )
        }
    }

    func playNext(_ track: TrackSummary) async {
        let position: Int = {
            guard let queue,
                  let anchor = queue.currentEntryId ?? queue.requestedEntryId,
                  let index = queue.order.firstIndex(of: anchor) else {
                return 0
            }
            return index + 1
        }()
        await queueCommand {
            try await $0.queueAddTrack(
                deviceTrackID: track.deviceTrackId, position: position,
                expectedGenerationID: track.generationId,
                expectedProfileKey: track.deviceProfileKey,
                expectedTitle: track.title,
            )
        }
    }

    func queueDetachForExternalSelection() async {
        guard let api, queue?.active == true else { return }
        let session = backendSession
        do {
            let snapshot = try await api.queueDetach(
                message: "Queue detached. Audio can continue on the SR11.",
            )
            guard session == backendSession else { return }
            queue = snapshot
            queueMessage = snapshot.message
        } catch {
            guard session == backendSession else { return }
            queueMessage = error.localizedDescription
        }
    }

    func queuePlay() async {
        await queueCommand { try await $0.queuePlay() }
    }

    var canPlayQueue: Bool {
        canPlay && !isQueueCommandInFlight && queue?.uncertain == false
    }

    func canPlayQueueEntry(_ entry: QueueEntry) -> Bool {
        canPlayQueue && !entry.stale
    }

    func queuePlayEntry(_ entry: QueueEntry) async {
        guard canPlayQueueEntry(entry) else { return }
        await queueCommand { try await $0.queuePlayEntry(entryID: entry.entryId) }
    }

    func queueNext() async {
        await queueCommand { try await $0.queueNext() }
    }

    func queuePrevious() async {
        await queueCommand { try await $0.queuePrevious() }
    }

    func queueRemove(_ entry: QueueEntry) async {
        await queueCommand { try await $0.queueRemove(entryID: entry.entryId) }
    }

    func queueMove(entryID: String, to index: Int) async {
        await queueCommand {
            try await $0.queueReorder(entryID: entryID, newIndex: index)
        }
    }

    func queueClearUpcoming() async {
        await queueCommand { try await $0.queueClearUpcoming() }
    }

    func queueClear() async {
        await queueCommand { try await $0.queueClear() }
    }

    func queueSetShuffle(_ enabled: Bool) async {
        await queueCommand { try await $0.queueShuffle(enabled: enabled) }
    }

    func queueSetRepeat(_ mode: String) async {
        await queueCommand { try await $0.queueRepeat(mode: mode) }
    }

    // --- connection and playback --------------------------------------

    func connect() async {
        guard let api else { return }
        if case .connected = connectionState { return }
        if case .connecting = connectionState { return }
        let session = backendSession
        let requestID = UUID()
        connectionRequestID = requestID
        stopPlaybackPolling()
        connectionState = .connecting
        playbackMessage = nil
        do {
            let status = try await api.startService()
            guard session == backendSession,
                  requestID == connectionRequestID else { return }
            serviceStatus = status
            let latestCapabilities = try? await api.capabilities()
            guard session == backendSession,
                  requestID == connectionRequestID else { return }
            capabilities = latestCapabilities
            if status.state == "running" {
                connectionState = status.connected ? .connected : .connecting
                playbackMessage = status.connected
                    ? "Connected to the SR11. Preparing USB storage readiness…"
                    : "Starting the SR11 observation…"
                startPlaybackPolling()
                if status.connected {
                    await warmStorage()
                }
            } else {
                connectionState = .error(
                    status.lastError ?? "The live service did not start."
                )
            }
        } catch {
            guard session == backendSession,
                  requestID == connectionRequestID else { return }
            connectionState = .error(error.localizedDescription)
            playbackMessage = error.localizedDescription
        }
    }

    func warmStorage() async {
        guard let api, connectionState.isConnected else { return }
        if storageState.isInitialising || storageState.isReady { return }
        let session = backendSession
        let requestID = connectionRequestID
        storageState = .initialising
        playbackMessage = "Initialising USB storage…"
        do {
            let readiness = try await api.warmStorage()
            guard session == backendSession, requestID == connectionRequestID,
                  connectionState.isConnected else { return }
            if readiness.ready {
                storageState = .ready
                playbackMessage = "USB storage ready. Playback commands are explicit."
            } else {
                storageState = .unavailable(
                    "USB storage did not become available. Retry readiness or check the SR11 Local Files."
                )
                playbackMessage = storageState.label
            }
        } catch {
            guard session == backendSession, requestID == connectionRequestID,
                  connectionState.isConnected else { return }
            storageState = .unavailable(error.localizedDescription)
            playbackMessage = error.localizedDescription
        }
    }

    func retryStorageReadiness() async {
        guard connectionState.isConnected else { return }
        storageState = .unknown
        await warmStorage()
    }

    func disconnect() async {
        guard let api else {
            connectionState = .disconnected
            return
        }
        let session = backendSession
        let requestID = UUID()
        connectionRequestID = requestID
        stopPlaybackPolling()
        connectionState = .disconnecting
        storageState = .unknown
        do {
            let status = try await api.shutdownService()
            guard session == backendSession,
                  requestID == connectionRequestID else { return }
            serviceStatus = status
            connectionState = .disconnected
            storageState = .unknown
            nowPlaying = nil
            nowPlayingTrack = nil
            playbackProgress.update(nil)
            isPlaybackCommandInFlight = false
            playbackMessage = playbackUncertain
                ? "Disconnected. One command is not confirmed. Connect, then choose Resolve…"
                : "Disconnected."
            // Uncertainty is not cleared by disconnect.
        } catch {
            guard session == backendSession,
                  requestID == connectionRequestID else { return }
            connectionState = .error(
                "Disconnect failed: \(error.localizedDescription)"
            )
            playbackMessage = "Disconnect failed. The live service may still be active; retry shutdown."
            isPlaybackCommandInFlight = false
            // Keep the service status, uncertainty report and uncertainty flag.
        }
    }

    var statusLabel: String {
        guard connectionState.isConnected else {
            return connectionState.label
        }
        switch storageState {
        case .initialising, .ready, .unavailable:
            return storageState.label
        case .unknown:
            return connectionState.label
        }
    }

    var canPlay: Bool {
        connectionState.isConnected
            && !storageState.isInitialising
            && !isPlaybackCommandInFlight
            && !playbackUncertain
    }

    var canConnect: Bool {
        switch connectionState {
        case .disconnected, .error: return true
        default: return false
        }
    }

    var canDisconnect: Bool {
        switch connectionState {
        case .connected, .error: return true
        default: return false
        }
    }

    var serviceMayBeActive: Bool {
        if let state = serviceStatus?.state {
            return state != "stopped"
        }
        return connectionState.isConnected
    }

    var canSeek: Bool {
        guard let capabilities else { return false }
        return capabilities.operations.contains {
            $0.name == "seek" && $0.level == "physical"
        }
    }

    var nowPlayingTitle: String {
        nowPlayingTrack?.title ?? nowPlaying?.title ?? "Not playing"
    }

    var nowPlayingArtist: String {
        nowPlayingTrack?.artist ?? nowPlaying?.artist ?? "—"
    }

    var nowPlayingAlbum: String {
        nowPlayingTrack?.album ?? nowPlaying?.album ?? "—"
    }

    var nowPlayingAlbumID: Int? {
        nowPlayingTrack?.albumId
    }

    var nowPlayingDurationMs: Int? {
        // What the SR11 says now wins over what was saved earlier.
        nowPlaying?.durationMs ?? nowPlayingTrack?.durationMs
    }

    /// Reading this in a view body does not subscribe to progress ticks;
    /// views that show the position observe `playbackProgress` instead.
    var nowPlayingProgressMs: Int? {
        playbackProgress.progressMs
    }

    private func refreshNowPlayingArtworkColour() {
        artworkColourTask?.cancel()
        guard let albumID = nowPlayingTrack?.albumId else {
            if nowPlayingArtworkColour != nil { nowPlayingArtworkColour = nil }
            return
        }
        artworkColourTask = Task { [weak self] in
            guard let self else { return }
            let image = await self.artworkImage(albumID: albumID)
            guard !Task.isCancelled,
                  self.nowPlayingTrack?.albumId == albumID else { return }
            var colour: RGBA?
            if let image,
               let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) {
                colour = ArtworkColour.average(of: cgImage)
            }
            if self.nowPlayingArtworkColour != colour {
                self.nowPlayingArtworkColour = colour
            }
        }
    }

    var nowPlayingQuality: String? {
        guard let nowPlayingTrack else { return nil }
        return StreamSR11Format.quality(nowPlayingTrack)
    }

    var nowPlayingFormat: String? {
        guard let nowPlayingTrack else { return nil }
        return StreamSR11Format.fileFormat(nowPlayingTrack)
    }

    var nowPlayingStateLabel: String {
        switch nowPlaying?.state {
        case 0: return "Playing"
        case 1: return "Paused"
        default: return "—"
        }
    }

    func togglePlayback() async {
        guard canPlay else { return }
        if nowPlaying?.state == 0 {
            await playOperation(.pause)
        } else {
            await playOperation(.play)
        }
    }

    func play() async {
        await playOperation(.play)
    }

    func pause() async {
        await playOperation(.pause)
    }

    func next() async {
        if queue?.active == true {
            await queueNext()
        } else {
            await playOperation(.next)
        }
    }

    func previous() async {
        if queue?.active == true {
            await queuePrevious()
        } else {
            await playOperation(.previous)
        }
    }

    /// Seeking while paused is unverified on the SR11, so it needs playback.
    var canSeekNow: Bool {
        canSeek && canPlay && nowPlaying?.state == 0
            && nowPlaying?.trackId != nil
            && (nowPlayingDurationMs ?? 0) > 0
    }

    /// Sends one seek for the song the position was chosen for. A song that
    /// changed meanwhile is refused here and again by the backend.
    func seek(to milliseconds: Int, trackID: Int) {
        guard canSeekNow, let duration = nowPlayingDurationMs else { return }
        guard nowPlaying?.trackId == trackID else {
            playbackMessage = "The song changed, so nothing was sent."
            return
        }
        let target = SeekRules.clamp(milliseconds, durationMs: duration)
        guard SeekRules.isWorthSending(
            from: playbackProgress.progressMs, to: target,
        ) else { return }
        playbackProgress.hold(at: target)
        Task {
            await playOperation(.seek(positionMs: target, trackID: trackID))
            playbackProgress.release()
        }
    }

    func skip(by milliseconds: Int) {
        guard let trackID = nowPlaying?.trackId,
              let duration = nowPlayingDurationMs,
              let current = playbackProgress.progressMs,
              let target = SeekRules.skip(
                from: current, by: milliseconds, durationMs: duration,
              ) else { return }
        seek(to: target, trackID: trackID)
    }

    private func playOperation(_ operation: PlaybackOperation) async {
        guard let api, connectionState.isConnected,
              !isPlaybackCommandInFlight, !playbackUncertain else {
            return
        }
        let session = backendSession
        let requestID = UUID().uuidString
        lastPlaybackRequestID = requestID
        isPlaybackCommandInFlight = true
        playbackMessage = nil
        let coordinator = PlaybackCommandCoordinator(
            sender: api, maxAttempts: 6,
        )
        let outcome = await coordinator.submit(
            operation, requestID: requestID,
        )
        guard session == backendSession else { return }
        applyPlaybackOutcome(outcome)
        isPlaybackCommandInFlight = false
        await refreshNowPlaying()
    }

    /// Blocking uncertain writes the owner can resolve from the journal.
    var resolvableUncertainty: [CommandSummaryResponse] {
        guard connectionState.isConnected,
              let report = uncertainty, report.available,
              !report.pendingCommit else { return [] }
        return report.blocking
    }

    /// Records the owner's decision for one uncertain write after they have
    /// inspected the SR11. Local journal only: nothing is sent or replayed.
    /// If the current connection carried the uncertain write, Stream SR11 opens
    /// a new session (Disconnect, then Connect) because that connection never
    /// accepts another write. Returns an error message, or nil on success.
    func resolveUncertainty(intentID: String,
                            decision: UncertaintyDecision,
                            note: String) async -> String? {
        guard let api, connectionState.isConnected else {
            return "Connect to the SR11 before resolving."
        }
        guard !isPlaybackCommandInFlight, !isResolvingUncertainty else {
            return "Another playback operation is in progress."
        }
        guard let resolution = UncertaintyResolution(
            intentID: intentID, decision: decision, note: note,
        ) else {
            return "Describe what you saw on the SR11 (up to \(UncertaintyResolution.maxNoteLength) characters)."
        }
        let session = backendSession
        isResolvingUncertainty = true
        defer { isResolvingUncertainty = false }
        do {
            let response = try await api.reconcileUncertainty(resolution)
            guard session == backendSession else { return nil }
            await applyRecoveredJournal(
                uncertainty: response.uncertainty,
                status: response.status,
                reconnectRequired: response.reconciliation.reconnectRequired,
                session: session,
            )
            return nil
        } catch {
            guard session == backendSession else { return nil }
            // A failed request never clears uncertainty locally.
            await refreshNowPlaying()
            return error.localizedDescription
        }
    }

    /// A decided outcome whose journal commit was interrupted, if any.
    var pendingCommitIntent: CommandSummaryResponse? {
        guard connectionState.isConnected,
              let report = uncertainty, report.available,
              report.pendingCommit else { return nil }
        return report.pending
    }

    /// Finishes saving an already-decided outcome to the local journal.
    /// Nothing is sent to the SR11. Returns an error message, or nil.
    func recoverPendingCommit(intentID: String) async -> String? {
        guard let api, connectionState.isConnected else {
            return "Connect to the SR11 before resolving."
        }
        guard !isPlaybackCommandInFlight, !isResolvingUncertainty else {
            return "Another playback operation is in progress."
        }
        let session = backendSession
        isResolvingUncertainty = true
        defer { isResolvingUncertainty = false }
        do {
            let response = try await api.recoverPendingCommit(
                intentID: intentID,
            )
            guard session == backendSession else { return nil }
            await applyRecoveredJournal(
                uncertainty: response.uncertainty,
                status: response.status,
                reconnectRequired: response.recovery.reconnectRequired,
                session: session,
            )
            return nil
        } catch {
            guard session == backendSession else { return nil }
            await refreshNowPlaying()
            return error.localizedDescription
        }
    }

    private func applyRecoveredJournal(uncertainty report: UncertaintyResponse,
                                       status: ServiceStatusResponse,
                                       reconnectRequired: Bool,
                                       session: UUID) async {
        uncertainty = report
        serviceStatus = status
        let blocked = !report.blocking.isEmpty || report.pendingCommit
        playbackUncertain = blocked
        if blocked {
            playbackMessage = "Saved. Another uncertain outcome still blocks playback."
        } else if reconnectRequired {
            playbackMessage = "Saved. Opening a new SR11 session…"
            await disconnect()
            guard session == backendSession else { return }
            await connect()
        } else {
            playbackMessage = "Saved. Playback controls are available again."
        }
        await refreshNowPlaying()
    }

    func selectTrack(_ track: TrackSummary) async {
        guard let api else { return }
        guard connectionState.isConnected else {
            playbackMessage = "Connect to the SR11 before playing."
            return
        }
        guard !isPlaybackCommandInFlight, !playbackUncertain else {
            return
        }
        if queue?.active == true {
            await queueDetachForExternalSelection()
            if queue?.active == true {
                return
            }
        }
        let session = backendSession
        isPlaybackCommandInFlight = true
        playbackMessage = "Resolving local catalogue entry…"
        do {
            let preview = try await api.selectionPreview(
                deviceTrackID: track.deviceTrackId,
            )
            guard session == backendSession else { return }
            guard preview.verified else {
                playbackMessage = "This track has no verified All Songs mapping."
                isPlaybackCommandInFlight = false
                return
            }
            guard SelectionValidation.matches(
                track: track, preview: preview,
            ) else {
                playbackMessage = "The catalogue changed. Refresh the library and reselect the original track."
                isPlaybackCommandInFlight = false
                return
            }
            playbackMessage = "Checking USB storage and validating target track…"
            let requestID = UUID().uuidString
            lastPlaybackRequestID = requestID
            let coordinator = PlaybackCommandCoordinator(
                sender: api, maxAttempts: 6,
            )
            playbackMessage = "Sending playback command and confirming…"
            let outcome = await coordinator.submit(
                .select(track: track, preview: preview),
                requestID: requestID,
            )
            guard session == backendSession else { return }
            applyPlaybackOutcome(outcome)
            isPlaybackCommandInFlight = false
            await refreshNowPlaying()
        } catch {
            guard session == backendSession else { return }
            isPlaybackCommandInFlight = false
            handlePreviewError(error)
        }
    }

    private func applyPlaybackOutcome(_ outcome: PlaybackCommandOutcome) {
        switch outcome {
        case .confirmed:
            playbackUncertain = false
            playbackMessage = "Playback confirmed by the SR11."
        case .rejected(let reason):
            playbackUncertain = false
            playbackMessage = "Rejected before transmission: \(reason)"
        case .stale(let message):
            playbackMessage = message
            Task { await refresh() }
        case .uncertain(let message):
            playbackUncertain = true
            playbackMessage = message
        case .failed(let message):
            playbackMessage = message
        }
    }

    private func handlePreviewError(_ error: Error) {
        if let apiError = error as? StreamSR11APIError {
            switch apiError {
            case .server(_, let code, let message):
                if code == "stale_catalogue" || code == "stale_selection" {
                    playbackMessage = message
                    Task { await refresh() }
                    return
                }
                if code == "service_not_running" {
                    connectionState = .disconnected
                    storageState = .unknown
                    stopPlaybackPolling()
                }
                playbackMessage = message
            default:
                playbackMessage = error.localizedDescription
            }
        } else {
            playbackMessage = error.localizedDescription
        }
    }

    private func startPlaybackPolling() {
        stopPlaybackPolling()
        let session = backendSession
        playbackPollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self, session == self.backendSession else { return }
                await self.refreshNowPlaying()
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }

    private func stopPlaybackPolling() {
        playbackPollTask?.cancel()
        playbackPollTask = nil
    }

    func refreshNowPlaying() async {
        guard let api else { return }
        let session = backendSession
        let requestID = connectionRequestID
        do {
            let now = try await api.nowPlaying()
            guard session == backendSession, requestID == connectionRequestID else { return }
            // The poll runs every second. Every @Published write re-renders the
            // whole window even when the value is unchanged, so only changed
            // values are published.
            let stable = now.withoutProgress()
            if nowPlaying != stable { nowPlaying = stable }
            playbackProgress.update(now.displayProgressMs)
            if let status = try? await api.serviceStatus(),
               session == backendSession, requestID == connectionRequestID {
                if serviceStatus != status { serviceStatus = status }
                switch ConnectionHealth.assess(
                    status, isConnecting: connectionState == .connecting,
                ) {
                case .stopped:
                    if case .connected = connectionState {
                        connectionState = .disconnected
                    }
                    storageState = .unknown
                    stopPlaybackPolling()
                case .connected:
                    if connectionState != .connected { connectionState = .connected }
                    if case .unknown = storageState {
                        await warmStorage()
                    }
                case .lost:
                    let lost = ConnectionState.error(ConnectionHealth.lostMessage)
                    if connectionState != lost { connectionState = lost }
                    // The next connection must prepare the USB drive again.
                    if storageState != .unknown { storageState = .unknown }
                    if playbackMessage != ConnectionHealth.lostMessage {
                        playbackMessage = ConnectionHealth.lostMessage
                    }
                case .unchanged:
                    break
                }
            }
            if let report = try? await api.uncertainty(),
               session == backendSession, requestID == connectionRequestID {
                if uncertainty != report { uncertainty = report }
                if report.available {
                    let blocked = !report.blocking.isEmpty
                        || report.pendingCommit
                    if blocked {
                        if !playbackUncertain { playbackUncertain = true }
                    } else if !isPlaybackCommandInFlight {
                        if playbackUncertain { playbackUncertain = false }
                    }
                }
                // An unavailable report never clears uncertainty.
            }
            guard session == backendSession, requestID == connectionRequestID else { return }
            await refreshNowPlayingTrack(now, api: api, session: session)
            guard session == backendSession, requestID == connectionRequestID else { return }
            if section == .queue || section == .listeningRoom || queue != nil {
                await refreshQueue()
            }
        } catch {
            guard session == backendSession, requestID == connectionRequestID else { return }
            if case .connected = connectionState {
                playbackMessage = error.localizedDescription
            }
        }
    }

    private func refreshNowPlayingTrack(_ now: NowPlayingResponse,
                                        api: StreamSR11APIClient,
                                        session: UUID) async {
        let requestID = connectionRequestID
        guard let trackID = now.trackId else {
            if nowPlayingTrack != nil { nowPlayingTrack = nil }
            return
        }
        if let existing = nowPlayingTrack,
           existing.deviceTrackId == trackID,
           existing.generationId == stats?.generationId {
            // The song's details are saved a moment after it starts, so look
            // again a few times before accepting that there are none.
            if existing.hasTechnicalDetails || detailLooks >= 8 { return }
            detailLooks += 1
        } else {
            detailLooks = 0
        }
        do {
            let track = try await api.trackByDeviceID(trackID)
            guard session == backendSession, requestID == connectionRequestID else { return }
            if let current = stats?.generationId,
               track.generationId != current {
                nowPlayingTrack = nil
                return
            }
            if nowPlayingTrack != track { nowPlayingTrack = track }
            if track.hasTechnicalDetails,
               let index = tracks.firstIndex(where: { $0.id == track.id }),
               tracks[index] != track {
                tracks[index] = track
            }
        } catch {
            guard session == backendSession, requestID == connectionRequestID else { return }
            nowPlayingTrack = nil
        }
    }

    var libraryCounts: LibraryCounts? {
        health?.counts
    }

    var isBackendReady: Bool {
        if case .ready = backendState { return true }
        return false
    }
}
