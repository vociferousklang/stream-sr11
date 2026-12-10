import SwiftUI
import StreamSR11Core

struct ArtworkPlaceholder: View {
    let name: String
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let hue = stableHue(name)
        let brightness = colorScheme == .dark ? 0.30 : 0.74
        ZStack {
            Color(hue: hue, saturation: 0.15, brightness: brightness)
            VStack(spacing: 6) {
                Text(StreamSR11Format.initials(name))
                    .font(.system(size: 22, weight: .semibold, design: .rounded))
                    .foregroundStyle(.white.opacity(0.82))
                Image(systemName: "music.note")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.42))
            }
        }
    }

    private func stableHue(_ text: String) -> Double {
        var hash: UInt64 = 1469598103934665603
        for scalar in text.unicodeScalars {
            hash = (hash ^ UInt64(scalar.value)) &* 1099511628211
        }
        return Double(hash % 360) / 360.0
    }
}

struct ArtworkImage: View {
    let albumID: Int
    let name: String
    var cornerRadius: CGFloat = TATheme.cardRadius

    @EnvironmentObject private var model: AppModel
    @State private var image: NSImage?

    var body: some View {
        ZStack {
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fill)
                    .clipped()
            } else {
                ArtworkPlaceholder(name: name)
            }
        }
        .clipShape(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        )
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        )
        .task(id: "\(albumID)-\(model.backendSession.uuidString)-\(model.catalogueSession.uuidString)-\(model.artworkRevision.uuidString)") {
            image = await model.artworkImage(albumID: albumID)
        }
        .onChange(of: model.backendSession) { _, _ in
            image = nil
        }
        .onChange(of: model.catalogueSession) { _, _ in
            image = nil
        }
    }
}

struct Monogram: View {
    let name: String
    var size: CGFloat = 36

    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let hue = stableHue(name)
        let brightness = colorScheme == .dark ? 0.30 : 0.74
        ZStack {
            Circle().fill(Color(hue: hue, saturation: 0.15, brightness: brightness))
            Text(StreamSR11Format.initials(name))
                .font(.system(size: size * 0.32, weight: .semibold, design: .rounded))
                .foregroundStyle(.white.opacity(0.85))
        }
        .frame(width: size, height: size)
    }

    private func stableHue(_ text: String) -> Double {
        var hash: UInt64 = 1469598103934665603
        for scalar in text.unicodeScalars {
            hash = (hash ^ UInt64(scalar.value)) &* 1099511628211
        }
        return Double(hash % 360) / 360.0
    }
}
