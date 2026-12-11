import SwiftUI
import StreamSR11Core

struct ArtistsView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        List {
            ForEach(model.artists) { artist in
                NavigationLink(value: artist) {
                    HStack(spacing: 14) {
                        Monogram(name: artist.name, size: 38)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(artist.name)
                                .font(.system(size: 14, weight: .medium))
                            Text("\(artist.albumCount) albums · \(artist.trackCount) tracks")
                                .font(.caption)
                                .foregroundStyle(.themeSecondary)
                        }
                        Spacer()
                        if artist.ambiguous {
                            Text("Ambiguous")
                                .font(.caption2)
                                .foregroundStyle(.orange)
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
        }
        .listStyle(.inset)
        .scrollContentBackground(.hidden)
        .navigationTitle("Artists")
        .overlay {
            if model.artists.isEmpty {
                if model.isLoading {
                    LoadingView(message: "Loading artists…")
                } else {
                    EmptyStateView(
                        title: "No artists",
                        systemImage: "music.mic",
                        message: "The catalogue does not contain any artists.",
                    )
                }
            }
        }
    }
}
