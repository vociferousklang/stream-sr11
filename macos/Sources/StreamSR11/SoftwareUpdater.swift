import AppKit
import Foundation
import StreamSR11Core

/// Tells the person when a newer Stream SR11 is on GitHub and opens the
/// release page for them. It never downloads or installs anything itself, so
/// the library, favourites, history, covers and settings are never touched.
@MainActor
final class SoftwareUpdater: ObservableObject {
    @Published private(set) var canCheckForUpdates = true
    @Published private(set) var lastCheck: Date?

    private let store: UserDefaults
    private var didLaunchCheck = false

    /// Off for verification runs that must not go online.
    static var isAvailable: Bool {
        let environment = ProcessInfo.processInfo.environment
        return environment["STREAMSR11_OFFLINE_ONLY"] != "1"
            && environment["STREAMSR11_LAYOUT_SNAPSHOT"] == nil
    }

    init(store: UserDefaults = .standard) {
        self.store = store
    }

    var isEnabled: Bool { Self.isAvailable }

    /// "Check for updates when Stream SR11 opens". On by default.
    var checksAtLaunch: Bool {
        get { store.object(forKey: UpdateCheck.checkAtLaunchKey) as? Bool ?? true }
        set {
            objectWillChange.send()
            store.set(newValue, forKey: UpdateCheck.checkAtLaunchKey)
        }
    }

    var shortVersion: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
    }

    var currentVersion: String {
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?"
        return "\(shortVersion) (Build \(build))"
    }

    /// Asked from the menu or Settings: always answers, also when there is
    /// nothing new or GitHub cannot be reached.
    func checkForUpdates() {
        Task { await check(quietly: false) }
    }

    /// Once when the app opens: says something only when there is a newer
    /// version.
    func checkOnLaunch() async {
        guard !didLaunchCheck else { return }  // a second window is not a launch
        didLaunchCheck = true
        guard isEnabled, checksAtLaunch else { return }
        // Let the window and the helper start first.
        try? await Task.sleep(for: .seconds(5))
        await check(quietly: true)
    }

    private func check(quietly: Bool) async {
        guard isEnabled, canCheckForUpdates else { return }
        canCheckForUpdates = false
        defer { canCheckForUpdates = true }
        do {
            let outcome = try await UpdateCheck.fetch(current: shortVersion)
            lastCheck = Date()
            switch outcome {
            case .newer(let release):
                offer(release)
            case .upToDate(let latest):
                if !quietly {
                    tell("Stream SR11 is up to date",
                         "You have version \(shortVersion). The newest version on GitHub is \(latest).")
                }
            }
        } catch {
            if !quietly {
                tell("Couldn't check for updates",
                     "GitHub could not be reached. Check your internet connection and try again.")
            }
        }
    }

    private func offer(_ release: UpdateCheck.Release) {
        let alert = NSAlert()
        alert.messageText = "Stream SR11 \(release.version) is available"
        alert.informativeText = "You have version \(shortVersion). Open the download page, then "
            + "download the new version and drag it into Applications, replacing this one. "
            + "Your library, favourites, history and settings stay as they are."
        alert.addButton(withTitle: "Open Download Page")
        alert.addButton(withTitle: "Later")
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn {
            NSWorkspace.shared.open(release.page)
        }
    }

    private func tell(_ title: String, _ text: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.addButton(withTitle: "OK")
        NSApp.activate()
        alert.runModal()
    }
}
