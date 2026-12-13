import SwiftUI
import StreamSR11Core

struct ArtworkPlaceholder: View {
    let name: String
    var artist: String? = nil
    @Environment(\.colorScheme) private var scheme

    // Background and three waveform colour stops, in degrees.
    private static let hues: [(Double, Double, Double, Double)] = [
        (18, 19, 308, 201), (55, 58, 34, 17), (112, 112, 90, 83),
        (99, 101, 175, 244), (96, 100, 60, 40), (228, 225, 252, 274),
        (169, 165, 196, 218), (302, 296, 320, 337), (288, 281, 267, 231),
        (139, 145, 205, 270), (99, 101, 182, 239), (173, 174, 250, 340),
    ]

    var body: some View {
        let cover = WaveformCover(title: name, artist: artist)
        let (background, start, middle, end) = Self.hues[cover.palette]
        let dark = scheme == .dark
        let ink = dark ? Color.white : Color(red: 0.13, green: 0.13, blue: 0.22)
        GeometryReader { proxy in
            let side = min(proxy.size.width, proxy.size.height)
            let small = side < 100
            ZStack(alignment: .topLeading) {
                LinearGradient(colors: [
                    Color(hue: background / 360, saturation: dark ? 0.62 : 0.12,
                          brightness: dark ? 0.31 : 0.94),
                    Color(hue: 0.70, saturation: dark ? 0.52 : 0.055,
                          brightness: dark ? 0.19 : 0.97),
                ], startPoint: .top, endPoint: .bottom)

                if !small {
                    VStack(alignment: .leading, spacing: side * 0.017) {
                        Text(verbatim: name.uppercased())
                            .font(.system(size: side * 0.071, weight: .bold))
                            .tracking(side * 0.004)
                            .lineLimit(2)
                        if let artist, !artist.isEmpty, artist != "—" {
                            Text(verbatim: artist)
                                .font(.system(size: side * 0.053, weight: .medium))
                                .foregroundStyle(ink.opacity(0.72))
                                .lineLimit(1)
                        }
                    }
                    .foregroundStyle(ink)
                    .multilineTextAlignment(.leading)
                    .frame(width: side * 0.8, alignment: .leading)
                    .padding(side * 0.1)
                }

                Canvas { context, _ in
                    let count = small ? min(30, max(9, Int(side / 2.6))) : 30
                    let spacing = side * 0.78 / CGFloat(count - 1)
                    let width = spacing * 0.57
                    let mid = side * (small ? 0.5 : 0.60)
                    let marker = side * (0.11 + 0.78 * cover.playhead)
                    var bars = Path()
                    for index in 0..<count {
                        let sample = Int((Double(index) * 29 / Double(count - 1)).rounded())
                        let height = side * (small ? 0.52 : 0.335) * cover.levels[sample]
                        let x = side * 0.11 + CGFloat(index) * spacing
                        let rect = CGRect(x: x - width / 2, y: mid - height / 2,
                                          width: width, height: height)
                        bars.addRoundedRect(in: rect, cornerSize: CGSize(width: width / 2, height: width / 2))
                    }
                    let gradient = Gradient(colors: [start, middle, end].map {
                        Color(hue: $0 / 360, saturation: dark ? 0.49 : 0.74,
                              brightness: dark ? 0.98 : 0.82)
                    })
                    let paint = GraphicsContext.Shading.linearGradient(
                        gradient, startPoint: CGPoint(x: side * 0.1, y: mid),
                        endPoint: CGPoint(x: side * 0.9, y: mid))
                    context.opacity = dark ? 0.32 : 0.36
                    context.fill(bars, with: paint)
                    context.opacity = 1
                    var played = context
                    played.clip(to: Path(CGRect(x: 0, y: 0, width: marker, height: side)))
                    played.fill(bars, with: paint)
                    let radius = side * (small ? 0.32 : 0.22)
                    var line = Path()
                    line.move(to: CGPoint(x: marker, y: mid - radius))
                    line.addLine(to: CGPoint(x: marker, y: mid + radius))
                    context.stroke(line, with: .color(ink.opacity(0.65)),
                                   style: StrokeStyle(lineWidth: max(0.8, side * 0.008), lineCap: .round))
                }
            }
        }
        .accessibilityHidden(true)
    }
}
