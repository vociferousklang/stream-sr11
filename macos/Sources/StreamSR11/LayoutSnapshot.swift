import AppKit

/// Developer aid: when `STREAMSR11_LAYOUT_SNAPSHOT` names a folder, the app
/// periodically draws its own windows into PNG files there and logs their
/// sizes. It draws only Stream SR11's own views (no screen capture), so it needs
/// no Screen Recording permission. Off unless the variable is set.
@MainActor
enum LayoutSnapshot {
    static func startIfRequested() {
        guard let folder = ProcessInfo.processInfo.environment["STREAMSR11_LAYOUT_SNAPSHOT"],
              !folder.isEmpty else { return }
        let url = URL(fileURLWithPath: folder, isDirectory: true)
        Timer.scheduledTimer(withTimeInterval: 4, repeats: true) { _ in
            Task { @MainActor in capture(into: url) }
        }
    }

    private static func capture(into folder: URL) {
        for (index, window) in NSApp.windows.enumerated() where window.isVisible {
            guard let view = window.contentView?.superview ?? window.contentView else { continue }
            let bounds = view.bounds
            guard let rep = view.bitmapImageRepForCachingDisplay(in: bounds) else { continue }
            view.cacheDisplay(in: bounds, to: rep)
            guard let data = rep.representation(using: .png, properties: [:]) else { continue }
            let name = "window-\(index).png"
            try? data.write(to: folder.appendingPathComponent(name))
            let content = window.contentView
            let line = "\(name) title=\(window.title) frame=\(window.frame.size) content=\(content?.frame.size ?? .zero) fitting=\(content?.fittingSize ?? .zero) layoutRect=\(window.contentLayoutRect)\n"
            if let handle = try? FileHandle(forWritingTo: folder.appendingPathComponent("sizes.log")) {
                handle.seekToEndOfFile()
                handle.write(Data(line.utf8))
                try? handle.close()
            } else {
                try? line.write(to: folder.appendingPathComponent("sizes.log"), atomically: true, encoding: .utf8)
            }
        }
    }
}
