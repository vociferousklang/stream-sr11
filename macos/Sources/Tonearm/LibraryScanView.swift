import SwiftUI
import TonearmCore

/// Reads the list of music from the SR11: the address, the progress and what
/// happened. Used for the first scan and for later ones.
struct LibraryScanView: View {
    @EnvironmentObject private var model: AppModel
    @State private var address = BackendConfiguration.load().sr11Host
    let firstScan: Bool
    var done: (() -> Void)?

    private var status: LibraryScanStatus? { model.scanStatus }
    private var isRunning: Bool { status?.isRunning == true }

    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: "hifispeaker")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.secondary)
            Text(title)
                .font(.system(size: 20, weight: .semibold))
            if isRunning {
                progress
            } else {
                form
            }
        }
        .frame(maxWidth: 460)
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await model.refreshScanStatus() }
    }

    private var title: String {
        if firstScan { return "Read the music on your SR11" }
        return status?.state == .finished ? "Scan finished" : "Scan your library again"
    }

    private var form: some View {
        VStack(spacing: 14) {
            if status?.state != .finished {
                Text(firstScan
                     ? "Tonearm reads the list of music once, so you can browse it without waiting. It does not play or change anything. A few thousand songs take several minutes."
                     : "Do this after adding or removing music. Your favourites and history are kept. Playback has to be disconnected while it runs.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
            outcome
            LabeledContent("SR11 address") {
                TextField("e.g. 192.168.1.50", text: $address)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 190)
                    .onSubmit(start)
            }
            .fixedSize()
            HStack(spacing: 10) {
                if let done {
                    Button(status?.state == .finished ? "Done" : "Close", action: done)
                        .keyboardShortcut(.cancelAction)
                }
                Button(firstScan ? "Read My Music" : "Scan Again", action: start)
                    .keyboardShortcut(.defaultAction)
                    .disabled(trimmedAddress.isEmpty || !model.canScan)
            }
            if !model.canScan {
                Text("Disconnect from the SR11 first. It takes one connection at a time.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if firstScan {
                Text("Close FiiO Control and any other app using the SR11 first.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    private var outcome: some View {
        if let message = model.scanMessage ?? problem {
            VStack(spacing: 6) {
                Label(message, systemImage: "exclamationmark.triangle")
                    .font(.callout)
                if let detail = status?.detail, model.scanMessage == nil {
                    Text(detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .lineLimit(3)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        } else if let summary = status?.summary {
            VStack(spacing: 6) {
                Label(summary, systemImage: "checkmark.circle")
                    .font(.callout)
                if let note = status?.repeatedNamesNote {
                    Text(note)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var problem: String? {
        guard status?.state == .failed else { return nil }
        return status?.message
    }

    private var progress: some View {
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
            .foregroundStyle(.secondary)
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
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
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
