import SwiftUI
import StreamSR11Core

struct SidebarView: View {
    var searchFocused: FocusState<Bool>.Binding

    @EnvironmentObject private var model: AppModel

    var body: some View {
        List(selection: $model.section) {
            Label(AppModel.Section.listeningRoom.title,
                  systemImage: AppModel.Section.listeningRoom.icon)
                .tag(AppModel.Section.listeningRoom)
            Label(AppModel.Section.search.title,
                  systemImage: AppModel.Section.search.icon)
                .tag(AppModel.Section.search)
            Section("Library") {
                ForEach(AppModel.Section.librarySections) { section in
                    Label(section.title, systemImage: section.icon)
                        .tag(section)
                }
            }
            Section("Home Network") {
                Label(AppModel.Section.dlna.title,
                      systemImage: AppModel.Section.dlna.icon)
                    .tag(AppModel.Section.dlna)
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        .background(.themeGround)
        .safeAreaInset(edge: .top, spacing: 0) {
            LibrarySearchField(text: $model.searchText, focused: searchFocused)
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            footer
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 5) {
            Divider()
            if let stats = model.stats {
                Text("\(StreamSR11Format.count(stats.trackCount)) tracks")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
                Text("\(StreamSR11Format.count(stats.albumCount)) albums · \(StreamSR11Format.count(stats.artistCount)) artists")
                    .font(.caption2)
                    .foregroundStyle(.themeTertiary)
                if let generation = stats.generation {
                    Text("Generation \(generation) · \(stats.storageLabel ?? "storage")")
                        .font(.caption2)
                        .foregroundStyle(.themeTertiary)
                }
            } else {
                Text("Offline library")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.bottom, 10)
        .padding(.top, 8)
    }
}
