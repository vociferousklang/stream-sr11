import SwiftUI

@main
struct StreamSR11App: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = AppModel()
    @StateObject private var updater = SoftwareUpdater()
    @AppStorage(MiniPlayerKeys.showMenuBar) private var showMenuBar = true

    var body: some Scene {
        WindowGroup(id: StreamSR11WindowID.main) {
            ContentView()
                .appearancePalette()
                .environmentObject(model)
                .environmentObject(model.dlnaPlayer)
                .task {
                    appDelegate.model = model
                    await model.start()
                }
                .task {
                    await updater.checkOnLaunch()
                }
        }
        .defaultSize(width: 1180, height: 760)
        .windowStyle(.titleBar)
        .windowToolbarStyle(.unified(showsTitle: true))
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Check for Updates…") {
                    updater.checkForUpdates()
                }
                .disabled(!updater.isEnabled || !updater.canCheckForUpdates)
            }
            CommandMenu("Library") {
                Button("Search Library") {
                    NotificationCenter.default.post(name: .streamSR11FocusSearch, object: nil)
                }
                .keyboardShortcut("k")
                Button("Refresh") {
                    Task { await model.refresh() }
                }
                .keyboardShortcut("r")
                Button("Scan SR11 Again…") {
                    model.deviceSheet = .scan
                }
                .disabled(!model.isBackendReady || model.hasNoLibrary)
                Button("Find My SR11…") {
                    model.deviceSheet = .find
                }
                .disabled(!model.isBackendReady || model.hasNoLibrary)
                Button("Restart Backend") {
                    model.restartBackend()
                }
                .keyboardShortcut("r", modifiers: [.command, .shift])
            }
        }

        Window("Mini Player", id: StreamSR11WindowID.miniPlayer) {
            MiniPlayerView()
                .appearancePalette()
                .environmentObject(model)
                .environmentObject(model.dlnaPlayer)
        }
        .windowStyle(.hiddenTitleBar)
        .windowResizability(.contentSize)
        .defaultPosition(.bottomTrailing)
        // SwiftUI lists the window in the Window menu; this gives that item
        // its shortcut.
        .keyboardShortcut("m", modifiers: [.command, .shift])

        // Write the setting only when it really changes: the status item
        // writes back on every update, and each write re-evaluates the
        // scenes.
        MenuBarExtra(isInserted: Binding(
            get: { showMenuBar },
            set: { if $0 != showMenuBar { showMenuBar = $0 } },
        )) {
            MenuBarContent()
                .appearancePalette()
                .environmentObject(model)
                .environmentObject(model.dlnaPlayer)
        } label: {
            Image(systemName: "waveform")
                .accessibilityLabel("Stream SR11")
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView()
                .appearancePalette()
                .environmentObject(model)
                .environmentObject(model.dlnaPlayer)
                .environmentObject(updater)
        }
    }
}
