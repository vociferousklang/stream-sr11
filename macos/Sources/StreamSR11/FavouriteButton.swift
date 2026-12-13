import SwiftUI
import StreamSR11Core

/// Heart that adds or removes a favourite. Saved on this Mac only.
struct FavouriteButton: View {
    let kind: FavouriteKind
    let id: Int
    var size: CGFloat = 13

    @EnvironmentObject private var model: AppModel

    var body: some View {
        let isFavourite = model.isFavourite(kind, id: id)
        Button {
            Task { await model.toggleFavourite(kind, id: id) }
        } label: {
            Image(systemName: isFavourite ? "heart.fill" : "heart")
                .font(.system(size: size))
                .foregroundStyle(isFavourite ? AnyShapeStyle(Color.pink) : AnyShapeStyle(.themeSecondary))
                .frame(width: size + 12, height: size + 12)
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .disabled(model.favourites == nil)
        .help(isFavourite ? "Remove from Favourites" : "Add to Favourites")
        .accessibilityLabel(isFavourite ? "Remove from Favourites" : "Add to Favourites")
    }
}

/// The same choice for a right-click menu.
struct FavouriteMenuButton: View {
    let kind: FavouriteKind
    let id: Int

    @EnvironmentObject private var model: AppModel

    var body: some View {
        Button(model.isFavourite(kind, id: id)
               ? "Remove from Favourites" : "Add to Favourites") {
            Task { await model.toggleFavourite(kind, id: id) }
        }
        .disabled(model.favourites == nil)
    }
}

/// Heart for a song or album on a DLNA server. Saved on this Mac only.
struct DlnaFavouriteButton: View {
    let item: DlnaFavourite
    var size: CGFloat = 13

    @EnvironmentObject private var model: AppModel

    var body: some View {
        let isFavourite = model.isDlnaFavourite(item)
        Button {
            Task { await model.toggleDlnaFavourite(item) }
        } label: {
            Image(systemName: isFavourite ? "heart.fill" : "heart")
                .font(.system(size: size))
                .foregroundStyle(isFavourite ? AnyShapeStyle(Color.pink) : AnyShapeStyle(.themeSecondary))
                .frame(width: size + 12, height: size + 12)
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .disabled(model.favourites == nil)
        .help(isFavourite ? "Remove from Favourites" : "Add to Favourites")
        .accessibilityLabel(isFavourite ? "Remove from Favourites" : "Add to Favourites")
    }
}

/// The same choice for a right-click menu.
struct DlnaFavouriteMenuButton: View {
    let item: DlnaFavourite

    @EnvironmentObject private var model: AppModel

    var body: some View {
        Button(model.isDlnaFavourite(item)
               ? "Remove from Favourites" : "Add to Favourites") {
            Task { await model.toggleDlnaFavourite(item) }
        }
        .disabled(model.favourites == nil)
    }
}
