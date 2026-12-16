import AppKit
import SwiftUI
import StreamSR11Core

struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var updater: SoftwareUpdater
    @State private var configuration = BackendConfiguration.load()
    @State private var statusMessage: String?
    @State private var showDiagnostics = false
    @AppStorage(AlbumInfoKeys.showsPanel) private var showsAlbumInfo = true
    @AppStorage(AlbumInfoKeys.lookups) private var albumInfoLookups = false

    var body: some View {
        TabView {
            settingsForm {
                Section("Helper") {
                    Text("Stream SR11 runs a small helper on this Mac. Only this app can talk to it.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }

                Section {
                    HStack(spacing: 10) {
                        Button("Apply and Restart") {
                            apply()
                        }
                        .keyboardShortcut(.defaultAction)
                        Button("Reset to Defaults") {
                            reset()
                        }
                        Spacer()
                        Text(backendStatus)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    if let statusMessage {
                        Text(statusMessage)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                }

                Section("Album info") {
                    Toggle("Show About This Album in the Listening Room", isOn: $showsAlbumInfo)
                    Toggle("Look up the playing album and the next one online", isOn: $albumInfoLookups)
                        .disabled(!showsAlbumInfo)
                    Text("While the Listening Room is open, this sends the album title, artist and sometimes a few song titles to MusicBrainz, and the matching article’s name to Wikipedia. Both see your internet address. Results are kept on this Mac, so each album is normally looked up once.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }
            }
            .tabItem { Label("General", systemImage: "gearshape") }

            settingsForm {
                Section("Playback connection") {
                    LabeledContent("SR11 address") {
                        HStack(spacing: 8) {
                            TextField("e.g. 192.168.1.50", text: $configuration.sr11Host)
                                .textFieldStyle(.roundedBorder)
                            if let hint = model.hostHint, !hint.isEmpty {
                                Button("Use scanned address") {
                                    configuration.sr11Host = hint
                                }
                                .help("Use the address this library was scanned from")
                            }
                        }
                    }
                    LabeledContent("SR11 port") {
                        TextField("12100", value: $configuration.sr11Port, format: .number)
                            .textFieldStyle(.roundedBorder)
                    }
                    Text("If your SR11's address has changed, choose Library > Find My SR11 instead of typing it here. Browsing stays offline until you press Connect.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }

                Section {
                    HStack(spacing: 10) {
                        Button("Apply and Restart") {
                            apply()
                        }
                        .keyboardShortcut(.defaultAction)
                        Button("Reset to Defaults") {
                            reset()
                        }
                        Spacer()
                        Text(backendStatus)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    if let statusMessage {
                        Text(statusMessage)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                }
            }
            .tabItem { Label("Device", systemImage: "hifispeaker") }

            AppearanceSettingsView()
                .tabItem { Label("Appearance", systemImage: "paintpalette") }

            settingsForm {
                Section("Security") {
                    Text("Your library, favourites and history stay on this Mac. Browsing them does not contact the SR11.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }

                Section {
                    HStack(spacing: 10) {
                        Button("Apply and Restart") {
                            apply()
                        }
                        .keyboardShortcut(.defaultAction)
                        Button("Reset to Defaults") {
                            reset()
                        }
                        Spacer()
                        Text(backendStatus)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    if let statusMessage {
                        Text(statusMessage)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                }
                Section("Diagnostics") {
                    DisclosureGroup("Backend output", isExpanded: $showDiagnostics) {
                        ScrollView {
                            Text(model.backendDiagnostics.isEmpty ? "No backend diagnostics." : model.backendDiagnostics)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(height: 120)
                    }
                }
            }
            .tabItem { Label("Advanced", systemImage: "slider.horizontal.3") }

            settingsForm {
                Section("Software updates") {
                    LabeledContent("This version", value: updater.currentVersion)
                    Toggle("Check for updates when Stream SR11 opens", isOn: Binding(
                        get: { updater.checksAtLaunch },
                        set: { updater.checksAtLaunch = $0 }
                    ))
                    .disabled(!updater.isEnabled)
                    HStack(spacing: 10) {
                        Button("Check for Updates…") {
                            updater.checkForUpdates()
                        }
                        .disabled(!updater.isEnabled || !updater.canCheckForUpdates)
                        Spacer()
                        Text(lastCheckText)
                            .font(.caption)
                            .foregroundStyle(.themeSecondary)
                    }
                    Text("Stream SR11 asks GitHub for the newest version and, if there is one, opens its download page. Nothing is downloaded or installed by itself, and your library, favourites, history, covers and settings are never changed.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }
            }
            .tabItem { Label("Updates", systemImage: "arrow.down.circle") }
        }
        .frame(width: 700, height: 580)
        .background { PageBackdrop() }
        .themedTitleBar()
        .onAppear {
            configuration = BackendConfiguration.load()
        }
    }

    private func settingsForm<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        Form {
            content()
        }
        .formStyle(.grouped)
        .scrollContentBackground(.hidden)
        .padding(.horizontal, 8)
    }

    private var lastCheckText: String {
        guard updater.isEnabled else { return "Update checks are off in this copy." }
        guard let date = updater.lastCheck else { return "Not checked since the app opened" }
        return "Last checked " + date.formatted(date: .abbreviated, time: .shortened)
    }

    private var backendStatus: String {
        switch model.backendState {
        case .stopped: return "Backend stopped"
        case .starting: return "Backend starting…"
        case .ready: return "Backend ready"
        case .stopping: return "Backend stopping…"
        case .failed: return "Backend error"
        }
    }

    private func apply() {
        configuration.save()
        model.applySettings(configuration)
        statusMessage = "Saved. The helper is restarting."
    }

    private func reset() {
        BackendConfiguration.reset()
        configuration = .defaults
        statusMessage = "Defaults restored. Apply to restart the helper."
    }
}
