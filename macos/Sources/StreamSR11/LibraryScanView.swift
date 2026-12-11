import SwiftUI
import StreamSR11Core

/// Reads the music list again, after music was added or removed.
struct LibraryScanView: View {
    @EnvironmentObject private var model: AppModel
    @State private var address = BackendConfiguration.load().sr11Host
    let done: () -> Void

    private var status: LibraryScanStatus? {
        model.scanStatus?.task == .address ? nil : model.scanStatus
    }

    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: "hifispeaker")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.themeSecondary)
            Text(status?.state == .finished ? "Scan finished" : "Scan your library again")
                .font(.system(size: 20, weight: .semibold))
            if status?.isRunning == true {
                ScanProgressView(firstScan: false, done: done)
            } else {
                form
            }
        }
        .frame(maxWidth: 460)
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            if let suggested = model.scanAddress {
                address = suggested
                model.scanAddress = nil
            }
            await model.refreshScanStatus()
        }
    }

    private var form: some View {
        VStack(spacing: 14) {
            if status?.state != .finished {
                Text("Do this after adding or removing music. Your favourites and history are kept. Playback has to be disconnected while it runs.")
                    .font(.callout)
                    .foregroundStyle(.themeSecondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ScanProblemView(task: .scan)
            finished
            LabeledContent("SR11 address") {
                TextField("for example 192.168.1.50", text: $address)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 190)
                    .onSubmit(start)
            }
            .fixedSize()
            HStack(spacing: 10) {
                Button(status?.state == .finished ? "Done" : "Close", action: done)
                    .keyboardShortcut(.cancelAction)
                Button("Scan Again", action: start)
                    .keyboardShortcut(.defaultAction)
                    .disabled(trimmedAddress.isEmpty || !model.canScan)
            }
            if !model.canScan {
                Text(model.deviceBusyReason)
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
        }
    }

    @ViewBuilder
    private var finished: some View {
        if let summary = status?.summary {
            VStack(spacing: 6) {
                Label(summary, systemImage: "checkmark.circle")
                    .font(.callout)
                if let note = status?.repeatedNamesNote {
                    Text(note)
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var trimmedAddress: String {
        address.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func start() {
        guard !trimmedAddress.isEmpty, model.canScan else { return }
        Task { await model.startScan(host: trimmedAddress) }
    }
}

/// How far a running scan has come, with a way to stop it.
struct ScanProgressView: View {
    @EnvironmentObject private var model: AppModel
    let firstScan: Bool
    var done: (() -> Void)?

    private var status: LibraryScanStatus? { model.scanStatus }

    var body: some View {
        VStack(spacing: 12) {
            ProgressView(value: status?.fraction ?? 0)
                .accessibilityLabel("Scan progress")
            HStack {
                Text(status?.activity ?? "")
                Spacer()
                Text(status?.timeLeft ?? "")
                    .monospacedDigit()
            }
            .font(.callout)
            .foregroundStyle(.themeSecondary)
            HStack(spacing: 10) {
                Button("Cancel Scan") {
                    Task { await model.cancelScan() }
                }
                .disabled(status?.cancelling == true || status?.phase == "saving")
                if let done {
                    Button("Keep Browsing", action: done)
                        .keyboardShortcut(.defaultAction)
                }
            }
            Text(firstScan
                 ? "Keep this Mac awake and the SR11 switched on."
                 : "The scan carries on if you keep browsing. Your library stays as it is until it has finished. Choose Library > Scan SR11 Again to come back here.")
                .font(.caption)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// Why the last scan or address check did not work, if it did not.
struct ScanProblemView: View {
    @EnvironmentObject private var model: AppModel
    let task: LibraryScanStatus.Work

    private var failed: LibraryScanStatus? {
        guard let status = model.scanStatus, status.state == .failed,
              (status.task ?? .scan) == task else { return nil }
        return status
    }

    var body: some View {
        if let message = model.scanMessage ?? failed?.message {
            VStack(spacing: 6) {
                Label(message, systemImage: "exclamationmark.triangle")
                    .font(.callout)
                if let detail = failed?.detail, model.scanMessage == nil {
                    Text(detail)
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                        .textSelection(.enabled)
                        .lineLimit(3)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }
}
