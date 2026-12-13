import AppKit
import SwiftUI
import StreamSR11Core

/// The progress bar. While a song plays and seeking is available it can be
/// dragged or clicked; one seek is sent on release, none during the drag.
struct SeekBar: View {
    @EnvironmentObject private var model: AppModel
    @ObservedObject var progress: PlaybackProgress
    /// The position under the pointer, so the caller can show it as a time.
    @Binding var dragMs: Int?
    let track: Color
    let fill: Color

    /// The song the drag began on. Cleared when the song changes, which
    /// abandons the drag.
    @State private var dragTrackID: Int?
    @State private var isHovering = false

    private static let knob: CGFloat = 11

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .leading) {
                Capsule().fill(track).frame(height: 4)
                Capsule().fill(fill)
                    .frame(width: proxy.size.width * fraction, height: 4)
                if model.canSeekNow && (isHovering || dragTrackID != nil) {
                    Circle().fill(fill)
                        .frame(width: Self.knob, height: Self.knob)
                        .offset(x: (proxy.size.width - Self.knob) * fraction)
                }
            }
            .frame(maxHeight: .infinity)
            .overlay {
                if model.canSeekNow || dragTrackID != nil {
                    SeekPointerArea(
                        onBegin: begin, onMove: move, onEnd: end,
                        onHover: { isHovering = $0 },
                    )
                }
            }
        }
        .frame(height: 16)
        .help(help)
        .onChange(of: model.nowPlaying?.trackId) { _, _ in
            dragTrackID = nil
            dragMs = nil
        }
    }

    private var help: String {
        guard model.canSeek else { return "" }
        return model.canSeekNow
            ? "Drag or click to move within the song"
            : "Moving within a song works while it is playing"
    }

    private func begin(_ fraction: Double) {
        guard model.canSeekNow, let id = model.nowPlaying?.trackId else { return }
        dragTrackID = id
        move(fraction)
    }

    private func move(_ fraction: Double) {
        guard dragTrackID != nil, let duration = model.nowPlayingDurationMs else { return }
        dragMs = SeekRules.position(fraction: fraction, durationMs: duration)
    }

    private func end(_ fraction: Double) {
        move(fraction)
        guard let id = dragTrackID, let target = dragMs else { return }
        // `seek` already holds the bar at the target when it returns, so
        // ending the drag does not flick it back.
        model.seek(to: target, trackID: id)
        dragTrackID = nil
        dragMs = nil
    }

    private var fraction: Double {
        guard let value = dragMs ?? progress.displayMs,
              let duration = model.nowPlayingDurationMs, duration > 0 else { return 0 }
        return min(max(Double(value) / Double(duration), 0), 1)
    }
}

/// Pointer tracking in AppKit: the mini player's window moves when its
/// background is dragged, and only an NSView can refuse that for its area.
/// Also used by the DLNA seek bar.
struct SeekPointerArea: NSViewRepresentable {
    let onBegin: (Double) -> Void
    let onMove: (Double) -> Void
    let onEnd: (Double) -> Void
    let onHover: (Bool) -> Void

    func makeNSView(context: Context) -> PointerView { PointerView() }

    func updateNSView(_ view: PointerView, context: Context) {
        view.handlers = self
    }

    final class PointerView: NSView {
        var handlers: SeekPointerArea?

        override var mouseDownCanMoveWindow: Bool { false }
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { false }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            trackingAreas.forEach(removeTrackingArea)
            addTrackingArea(NSTrackingArea(
                rect: .zero,
                options: [.mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect],
                owner: self,
            ))
        }

        override func mouseEntered(with event: NSEvent) { handlers?.onHover(true) }
        override func mouseExited(with event: NSEvent) { handlers?.onHover(false) }
        override func mouseDown(with event: NSEvent) { handlers?.onBegin(fraction(event)) }
        override func mouseDragged(with event: NSEvent) { handlers?.onMove(fraction(event)) }
        override func mouseUp(with event: NSEvent) { handlers?.onEnd(fraction(event)) }

        private func fraction(_ event: NSEvent) -> Double {
            guard bounds.width > 0 else { return 0 }
            return Double(convert(event.locationInWindow, from: nil).x / bounds.width)
        }
    }
}
