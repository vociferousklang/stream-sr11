import SwiftUI
import StreamSR11Core

struct GenreCard: View {
    let genre: GenreSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Image(systemName: "guitars")
                    .font(.system(size: 18, weight: .light))
                    .foregroundStyle(.secondary)
                Spacer()
                if genre.ambiguous {
                    Image(systemName: "questionmark.circle")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
            }
            Spacer(minLength: 6)
            Text(genre.name)
                .font(.system(size: 15, weight: .semibold))
                .lineLimit(1)
            Text("\(genre.albumCount) albums · \(genre.trackCount) tracks")
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, minHeight: 104, alignment: .leading)
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        )
    }
}

struct GenresView: View {
    @EnvironmentObject private var model: AppModel

    private let columns = [
        GridItem(.adaptive(minimum: 180, maximum: 260), spacing: 16, alignment: .top),
    ]

    var body: some View {
        ScrollView {
            if model.genres.isEmpty {
                if model.isLoading {
                    LoadingView(message: "Loading genres…")
                } else {
                    EmptyStateView(
                        title: "No genres",
                        systemImage: "guitars",
                        message: "The catalogue does not contain any genres.",
                    )
                }
            } else {
                LazyVGrid(columns: columns, alignment: .leading, spacing: 16) {
                    ForEach(model.genres) { genre in
                        NavigationLink(value: genre) {
                            GenreCard(genre: genre)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(TATheme.pagePadding)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .navigationTitle("Genres")
    }
}
