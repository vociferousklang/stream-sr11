import SwiftUI

extension Notification.Name {
    /// Posted by Library > Search Library (⌘K).
    static let streamSR11FocusSearch = Notification.Name("StreamSR11FocusSearch")
}

/// The library search box at the top of the sidebar.
///
/// A plain field instead of a toolbar `.searchable`: recent macOS versions
/// shrink the toolbar one to an icon, and the owner could not find it.
struct LibrarySearchField: View {
    @Binding var text: String
    var focused: FocusState<Bool>.Binding

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField("Search library", text: $text)
                .textFieldStyle(.plain)
                .focused(focused)
                .onExitCommand { text = "" }
                .accessibilityLabel("Search library")
            if !text.isEmpty {
                Button {
                    text = ""
                    focused.wrappedValue = true
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear search")
            }
        }
        .font(.system(size: 13))
        .padding(.horizontal, 9)
        .padding(.vertical, 7)
        .background(
            Color(nsColor: .textBackgroundColor),
            in: RoundedRectangle(cornerRadius: 8, style: .continuous),
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(
                    focused.wrappedValue
                        ? Color.accentColor : Color.secondary.opacity(0.45),
                    lineWidth: focused.wrappedValue ? 2 : 1,
                )
        )
        .contentShape(Rectangle())
        .onTapGesture { focused.wrappedValue = true }
        .help("Search artists, albums, tracks and genres (⌘K)")
    }
}
