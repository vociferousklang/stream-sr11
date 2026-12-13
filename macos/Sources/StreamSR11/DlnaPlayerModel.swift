import Foundation
import StreamSR11Core

/// Playback in the SR11's DLNA mode.
///
/// Kept apart from AppModel because it changes every second while a song
/// plays, and only the views that show it should be drawn again.
@MainActor
final class DlnaPlayerModel: ObservableObject {
    @Published private(set) var status: DlnaPlayerStatus?
    @Published private(set) var queue: [DlnaQueueEntry] = []
    @Published private(set) var isBusy = false
    /// What went wrong with the latest command.
    @Published var message: String?
    /// Shown briefly after adding to the queue.
    @Published private(set) var note: String?

    private var api: StreamSR11APIClient?
    private var polling: Task<Void, Never>?
    private var noteTask: Task<Void, Never>?
    private var queueRevision: Int?
    /// Keeps the Mac from falling asleep: the queue is kept here, so the music
    /// would stop after the next song.
    private var activity: NSObjectProtocol?

    /// There is something to show or control.
    var isActive: Bool { (status?.count ?? 0) > 0 }
    /// A song is playing or paused, so the SR11's knob is on DLNA: this is
    /// what the mini player and the menu bar show.
    var isInUse: Bool {
        guard isActive, let state = status?.state else { return false }
        return state == .starting || state == .playing || state == .paused
    }
    var problem: String? {
        (message ?? status?.problem).map { $0.prefix(1).uppercased() + $0.dropFirst() }
    }

    /// A new helper knows nothing of the queue before.
    func reset(api: StreamSR11APIClient?) {
        polling?.cancel()
        polling = nil
        self.api = api
        queueRevision = nil
        message = nil
        note = nil
        isBusy = false
        if !queue.isEmpty { queue = [] }
        accept(nil)
    }

    func send(_ command: DlnaCommand) async {
        guard let api, !isBusy else { return }
        isBusy = true
        message = nil
        var failure: String?
        var answer: DlnaPlayerStatus?
        do {
            answer = try await api.dlnaPlayer(command)
        } catch {
            failure = error.localizedDescription
            answer = try? await api.dlnaPlayer()
        }
        guard api === self.api else { return }
        isBusy = false
        // The helper often reports the same problem in its status.
        if failure != answer?.problem { message = failure }
        if let answer { accept(answer) }
        await readQueue()
        if failure == nil, case .add(_, let position, _) = command {
            show(note: position == nil ? "Added to the DLNA queue" : "Song added to the DLNA queue")
        }
        startPolling()
    }

    private func show(note text: String) {
        noteTask?.cancel()
        note = text
        noteTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if !Task.isCancelled { self?.note = nil }
        }
    }

    private func startPolling() {
        guard polling == nil, isActive else { return }
        polling = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self, !Task.isCancelled else { return }
                guard self.isActive else { break }
                if self.isBusy { continue }
                await self.refresh()
            }
            self?.polling = nil
        }
    }

    private func refresh() async {
        guard let api, let answer = try? await api.dlnaPlayer(),
              api === self.api, !isBusy else { return }
        accept(answer)
        await readQueue()
    }

    private func readQueue() async {
        guard let api, let revision = status?.queueRevision,
              revision != queueRevision,
              let answer = try? await api.dlnaQueue(), api === self.api else { return }
        queueRevision = answer.revision
        queue = answer.entries
    }

    private func accept(_ new: DlnaPlayerStatus?) {
        if status != new { status = new }
        let running = new?.isRunning == true
        if running, activity == nil {
            activity = ProcessInfo.processInfo.beginActivity(
                options: [.userInitiated, .idleSystemSleepDisabled],
                reason: "Playing from a DLNA server",
            )
        } else if !running, let token = activity {
            ProcessInfo.processInfo.endActivity(token)
            activity = nil
        }
    }
}
