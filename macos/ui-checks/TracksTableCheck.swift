import AppKit
import StreamSR11Core
import SwiftUI

// Regression check for the Build 18 crash (EnvironmentObject trap in
// ArtworkImage inside the Tracks table). It hosts the app's real ContentView
// or TracksView with the one shared AppModel, loads synthetic songs and
// artwork, then redraws the table repeatedly: window resizes across the
// layout widths, song list changes, model updates, scrolling and artwork
// cache changes. Exit 0 means no trap; the Build 18 code traps here.
//
// Offline only: no helper is started and the backend address is an
// unreachable loopback port. The window is placed far off screen and the
// process never activates, so nothing appears or takes focus.
@main
struct TracksTableCheck {
    @MainActor static func main() {
        let env = ProcessInfo.processInfo.environment
        let mode = CommandLine.arguments.dropFirst().first ?? "tracks"
        let rounds = Int(env["CHECK_ROUNDS"] ?? "6") ?? 6
        let songs = Int(env["CHECK_SONGS"] ?? "600") ?? 600

        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let suite = "org.local.StreamSR11.TracksTableCheck." + UUID().uuidString
        let prefs = UserDefaults(suiteName: suite)!
        let model = AppModel()
        let root = mode == "content" ? AnyView(ContentView()) : AnyView(TracksView())
        let host = NSHostingView(rootView: root
            .appearancePalette()
            .environmentObject(model)
            .environmentObject(model.dlnaPlayer)
            .defaultAppStorage(prefs))
        host.sizingOptions = []
        let window = OffscreenWindow(contentRect: NSRect(x: 0, y: 0, width: 1200, height: 700),
                                     styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        let origin = NSPoint(x: -30000, y: -30000)
        window.setFrame(NSRect(origin: origin, size: NSSize(width: 1200, height: 732)), display: false)
        window.orderFrontRegardless()

        Task { @MainActor in
            model.backendState = .ready(baseURL: URL(string: "http://127.0.0.1:1")!, token: "check")
            if mode == "content" { model.section = .tracks }
            let tracks = syntheticTracks(songs)
            let covers = (0..<20).map { syntheticCover($0) }
            let cache = Mirror(reflecting: model).descendant("artworkCache") as? NSCache<NSNumber, NSImage>
            guard cache != nil else { fail("AppModel.artworkCache not found; update this check") }
            model.tracks = tracks
            model.tracksTotal = tracks.count
            try? await Task.sleep(for: .milliseconds(500))

            let widths: [CGFloat] = [1200, 950, 800, 1100, 840, 1045, 1035, 855, 865, 700, 1300]
            for round in 0..<rounds {
                for (i, width) in widths.enumerated() {
                    if (round + i) % 3 == 0 {
                        cache?.removeAllObjects()
                    } else {
                        for (album, cover) in covers.enumerated() {
                            cache?.setObject(cover, forKey: NSNumber(value: album))
                        }
                    }
                    window.setFrame(NSRect(origin: origin, size: NSSize(width: width, height: 732)), display: true)
                    if i % 2 == 0 { model.tracks = tracks.shuffled() }
                    model.objectWillChange.send()
                    if let table = firstTable(in: host), table.numberOfRows > 0 {
                        table.scrollRowToVisible(Int.random(in: 0..<table.numberOfRows))
                    }
                    host.layoutSubtreeIfNeeded()
                    try? await Task.sleep(for: .milliseconds(round < 2 ? 80 : 15))
                }
                print("round \(round + 1)/\(rounds) ok")
                fflush(stdout)
            }
            prefs.removePersistentDomain(forName: suite)
            print("PASS: Tracks table redrew \(rounds * widths.count) times without a missing-model trap")
            exit(0)
        }
        app.run()
    }

    static func syntheticTracks(_ count: Int) -> [TrackSummary] {
        let rows: [[String: Any]] = (0..<count).map { i in
            [
                "id": 100_000 + i, "generationId": 1, "deviceProfileKey": "check",
                "deviceTrackId": i, "albumId": i % 20, "title": "Check song \(i)",
                "artist": "Check artist \(i % 7)", "album": "Check album \(i % 20)",
                "trackNumber": i % 12 + 1, "durationMs": 180_000 + i, "fileFormat": "FLAC",
                "bitDepth": 24, "sampleRateHz": 96_000,
            ]
        }
        let data = try! JSONSerialization.data(withJSONObject: rows)
        return try! JSONDecoder().decode([TrackSummary].self, from: data)
    }

    static func syntheticCover(_ n: Int) -> NSImage {
        NSImage(size: NSSize(width: 64, height: 64), flipped: false) { rect in
            NSColor(hue: CGFloat(n) / 20, saturation: 0.5, brightness: 0.7, alpha: 1).setFill()
            rect.fill()
            return true
        }
    }

    static func fail(_ message: String) -> Never {
        FileHandle.standardError.write(Data(("FAIL: " + message + "\n").utf8))
        exit(1)
    }
}

@MainActor func firstTable(in view: NSView) -> NSTableView? {
    if let table = view as? NSTableView { return table }
    for child in view.subviews {
        if let table = firstTable(in: child) { return table }
    }
    return nil
}

/// Lets the check window sit off screen without AppKit moving it back.
final class OffscreenWindow: NSWindow {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}
