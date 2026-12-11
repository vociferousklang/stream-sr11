import SwiftUI

struct ConnectionControl: View {
    @EnvironmentObject private var model: AppModel
    @State private var confirmingDisconnect = false

    var body: some View {
        switch model.connectionState {
        case .connected:
            Button {
                confirmingDisconnect = true
            } label: {
                Label("Disconnect", systemImage: "bolt.horizontal.circle.fill")
            }
            .help("Disconnect from the SR11 and stop the live service")
            .disconnectConfirmation(isPresented: $confirmingDisconnect) {
                Task { await model.disconnect() }
            }
        case .connecting, .disconnecting:
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text(model.connectionState.label)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
        case .error(let message):
            Menu {
                if model.serviceMayBeActive {
                    Button("Retry Disconnect") {
                        Task { await model.disconnect() }
                    }
                }
                if model.isBackendReady {
                    Button("Reconnect") {
                        Task { await model.connect() }
                    }
                    Button("Find My SR11…") { model.deviceSheet = .find }
                }
                Button("Restart Backend") {
                    model.restartBackend()
                }
            } label: {
                Label(
                    "Connection Error",
                    systemImage: "exclamationmark.triangle",
                )
            }
            .help(message)
        case .disconnected:
            Button {
                Task { await model.connect() }
            } label: {
                Label("Connect", systemImage: "bolt.horizontal.circle")
            }
            .disabled(model.hasNoLibrary)
            .help(model.hasNoLibrary
                  ? "Read the music on your SR11 first"
                  : "Connect to the SR11 using the address in Settings")
        }
    }
}

extension View {
    /// Ask before a deliberate disconnect. Retrying a failed
    /// disconnect from the error state does not ask.
    func disconnectConfirmation(isPresented: Binding<Bool>,
                                disconnect: @escaping () -> Void) -> some View {
        confirmationDialog(
            "Disconnect from the SR11?",
            isPresented: isPresented,
            titleVisibility: .visible,
        ) {
            Button("Disconnect", role: .destructive, action: disconnect)
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Stream SR11 stops following playback. Music already playing on the SR11 carries on.")
        }
    }
}
