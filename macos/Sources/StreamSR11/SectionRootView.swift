import SwiftUI

struct SectionRootView: View {
    let section: AppModel.Section

    var body: some View {
        Group {
            switch section {
            case .listeningRoom:
                ListeningRoomView()
            case .search:
                SearchResultsView()
            case .overview:
                LibraryOverviewView()
            case .favourites:
                FavouritesView()
            case .recentlyPlayed:
                RecentlyPlayedView()
            case .albums:
                AlbumsGridView()
            case .artists:
                ArtistsView()
            case .tracks:
                TracksView()
            case .genres:
                GenresView()
            case .queue:
                QueueView()
            case .playlists:
                PlaylistsView()
            case .dlna:
                DlnaServersView()
            }
        }
        .navigationTitle(section.title)
    }
}
