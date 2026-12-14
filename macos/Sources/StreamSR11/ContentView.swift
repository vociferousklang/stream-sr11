import SwiftUI
import StreamSR11Core

struct ContentView: View {
    @EnvironmentObject private var model: AppModel
    @State private var showResolveSheet = false
    @State private var columns = NavigationSplitViewVisibility.automatic
    @FocusState private var searchFocused: Bool

    var body: some View {
        NavigationSplitView(columnVisibility: $columns) {
            SidebarView(searchFocused: $searchFocused)
                .navigationSplitViewColumnWidth(min: 210, ideal: 238, max: 300)
        } detail: {
            detail
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(.themeGround)
        }
        .background(.themeGround)
        .themedTitleBar()
        .frame(minWidth: 980, minHeight: 640)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button {
                    Task { await model.refresh() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .help("Refresh the library")
                .disabled(!model.isBackendReady)
            }
            ToolbarItem(placement: .primaryAction) {
                if model.connectionState.isConnected || model.section == .dlna || !model.isBackendReady {
                    ConnectionControl()
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .streamSR11ShowResolve)) { _ in
            if model.canResolveUncertainty { showResolveSheet = true }
        }
        .onReceive(NotificationCenter.default.publisher(for: .streamSR11FocusSearch)) { _ in
            focusSearch()
        }
        .onChange(of: model.searchText) { _, newValue in
            model.searchTextEdited(newValue)
        }
        .onChange(of: model.section) { _, newValue in
            if newValue == .search, !searchFocused { focusSearch() }
        }
        .sheet(isPresented: $showResolveSheet) {
            UncertaintyResolutionSheet()
                .environmentObject(model)
                .themedPresentation()
        }
        .sheet(item: $model.playlistDraft) { addition in
            NewPlaylistSheet(addition: addition)
                .environmentObject(model)
                .themedPresentation()
        }
        .sheet(item: $model.deviceSheet) { sheet in
            Group {
                switch sheet {
                case .scan: LibraryScanView { model.deviceSheet = nil }
                case .find: FindSR11View { model.deviceSheet = nil }
                }
            }
            .environmentObject(model)
            .themedPresentation()
            .frame(width: 540, height: 480)
        }
        .alert(
            "Could not quit",
            isPresented: Binding(
                get: { model.terminationError != nil },
                set: { if !$0 { model.terminationError = nil } }
            )
        ) {
            Button("OK", role: .cancel) {
                model.terminationError = nil
            }
        } message: {
            Text(model.terminationError ?? "")
        }
    }

    /// Puts the cursor in the sidebar's search box, opening a hidden sidebar.
    private func focusSearch() {
        let hidden = columns == .detailOnly
        if hidden { columns = .all }
        Task { @MainActor in
            // Let the sidebar appear, or its list finish taking the click.
            try? await Task.sleep(nanoseconds: hidden ? 400_000_000 : 60_000_000)
            searchFocused = true
        }
    }

    @ViewBuilder
    private var detail: some View {
        if model.isBackendReady, model.hasNoLibrary, model.section != .dlna {
            SetupView()
        } else if model.isBackendReady {
            NavigationStack(path: $model.navigationPath) {
                SectionRootView(section: model.section)
                    // The Listening Room has its own transport and progress.
                    .libraryPageChrome(dlna: model.section == .dlna,
                                       playbackBar: model.section != .listeningRoom)
                    .navigationDestination(for: AlbumSummary.self) { album in
                        AlbumDetailView(album: album).libraryPageChrome()
                    }
                    .navigationDestination(for: ArtistSummary.self) { artist in
                        ArtistDetailView(artist: artist).libraryPageChrome()
                    }
                    .navigationDestination(for: GenreSummary.self) { genre in
                        GenreDetailView(genre: genre).libraryPageChrome()
                    }
                    .navigationDestination(for: PlaylistSummary.self) { playlist in
                        PlaylistDetailView(summary: playlist).id(playlist.id).libraryPageChrome()
                    }
                    .navigationDestination(for: DlnaPlace.self) { place in
                        DlnaListView(place: place).id(place).libraryPageChrome(dlna: true)
                    }
                    .navigationDestination(for: SearchGroupRoute.self) { route in
                        SearchGroupView(route: route).id(route).libraryPageChrome()
                    }
            }
            .id(model.section)
        } else if case .failed(let message) = model.backendState {
            BackendErrorView(message: message)
        } else {
            LoadingView(message: "Starting the local library…")
        }
    }
}

private extension View {
    /// Connection banner above and playback bar below a page.
    ///
    /// Every page carries its own: in a split view's detail column, a page
    /// opened in the NavigationStack covers the whole column, including any
    /// views placed around the stack. The banner is about the SR11's own
    /// library, so DLNA pages leave it out.
    func libraryPageChrome(dlna: Bool = false, playbackBar: Bool = true) -> some View {
        VStack(spacing: 0) {
            if !dlna { ConnectionBanner() }
            self
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if playbackBar {
                PlaybackBar(onDlnaPage: dlna)
            }
        }
        .background { PageBackdrop() }
    }
}
