import AppKit
import SwiftUI
import StreamSR11Core

struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @State private var configuration = BackendConfiguration.load()
    @State private var statusMessage: String?
    @State private var showDiagnostics = false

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
