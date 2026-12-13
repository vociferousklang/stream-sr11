import SwiftUI

struct ConnectionBanner: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.openSettings) private var openSettings
    @State private var confirmingDisconnect = false

    @ViewBuilder
    var body: some View {
        if model.connectionState.isConnected && model.storageState.isReady {
            EmptyView()
        } else {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(iconColor)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.system(size: 12, weight: .semibold))
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                        // Not fixedSize: see the message in NowPlayingBar.
                        .lineLimit(3)
                        .help(subtitle)
                }
                Spacer(minLength: 12)
                actions
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 7)
            .background(background)
            .overlay(alignment: .bottom) {
                Divider()
            }
        }
    }

    @ViewBuilder
    private var actions: some View {
        switch model.connectionState {
        case .disconnected:
            Button("Connect") {
                if model.isBackendReady {
                    Task { await model.connect() }
                } else {
                    model.restartBackend()
                }
            }
            .controlSize(.small)
            Button("Settings") { openSettings() }
                .controlSize(.small)
        case .connecting, .disconnecting:
            ProgressView()
                .controlSize(.small)
        case .error:
            if model.serviceMayBeActive {
                Button("Retry Disconnect") {
                    Task { await model.disconnect() }
                }
                .controlSize(.small)
            }
            if model.isBackendReady {
                Button("Reconnect") {
                    Task { await model.connect() }
                }
                .controlSize(.small)
                Button("Find SR11…") { model.deviceSheet = .find }
                    .controlSize(.small)
            }
            Button("Restart Backend") { model.restartBackend() }
                .controlSize(.small)
            Button("Settings") { openSettings() }
                .controlSize(.small)
        case .connected:
            if model.storageState.isInitialising {
                ProgressView()
                    .controlSize(.small)
            } else {
                Button("Retry Readiness") {
                    Task { await model.retryStorageReadiness() }
                }
                .controlSize(.small)
                Button("Disconnect") {
                    confirmingDisconnect = true
                }
                .controlSize(.small)
                .disconnectConfirmation(isPresented: $confirmingDisconnect) {
                    Task { await model.disconnect() }
                }
            }
        }
    }

    private var title: String {
        switch model.connectionState {
        case .disconnected: return "Offline library"
        case .connecting: return "Connecting to SR11…"
        case .disconnecting: return "Disconnecting…"
        case .error: return "Playback connection error"
        case .connected:
            switch model.storageState {
            case .initialising: return "Initialising USB storage…"
            case .unavailable: return "USB storage unavailable"
            case .ready: return ""
            case .unknown: return "Connected to SR11"
            }
        }
    }

    private var subtitle: String {
        switch model.connectionState {
        case .disconnected:
            return "Browsing works offline. Connect to play."
        case .connecting:
            return "Starting the guarded playback service."
        case .disconnecting:
            return "Waiting for the live service to stop."
        case .error(let message):
            return message
        case .connected:
            switch model.storageState {
            case .initialising:
                return "Mounting Local Files. Playback becomes available when readiness completes."
            case .unavailable(let message):
                return message
            case .ready:
                return ""
            case .unknown:
                return "Preparing USB storage readiness."
            }
        }
    }

    private var icon: String {
        switch model.connectionState {
        case .disconnected: return "bolt.horizontal.circle"
        case .connecting, .disconnecting: return "arrow.triangle.2.circlepath"
        case .error: return "exclamationmark.triangle.fill"
        case .connected:
            switch model.storageState {
            case .initialising, .unknown: return "arrow.triangle.2.circlepath"
            case .ready: return "checkmark.circle"
            case .unavailable: return "externaldrive.badge.exclamationmark"
            }
        }
    }

    private var iconColor: Color {
        switch model.connectionState {
        case .error: return .orange
        case .connected:
            switch model.storageState {
            case .ready: return .green
            case .unavailable: return .orange
            case .initialising, .unknown: return .secondary
            }
        default: return .secondary
        }
    }

    private var background: AnyShapeStyle {
        switch model.connectionState {
        case .error:
            return AnyShapeStyle(Color.orange.opacity(0.10))
        case .connected:
            if case .unavailable = model.storageState {
                return AnyShapeStyle(Color.orange.opacity(0.10))
            }
            return AnyShapeStyle(.themePanel)
        default:
            return AnyShapeStyle(.themePanel)
        }
    }
}
