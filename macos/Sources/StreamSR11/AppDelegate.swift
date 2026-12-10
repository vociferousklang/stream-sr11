import AppKit

/// Defers normal macOS termination until the local backend has stopped.
///
/// A timeout or non-zero backend exit replies `false`, so the app stays open
/// and the failure is reported through `AppModel.terminationError`.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var model: AppModel?
    private var terminationPending = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        LayoutSnapshot.startIfRequested()
    }

    func applicationShouldTerminate(
        _ sender: NSApplication
    ) -> NSApplication.TerminateReply {
        guard let model else { return .terminateNow }
        guard !terminationPending else { return .terminateCancel }
        terminationPending = true
        Task { @MainActor in
            let canTerminate = await model.requestTermination()
            terminationPending = false
            sender.reply(toApplicationShouldTerminate: canTerminate)
        }
        return .terminateLater
    }
}
