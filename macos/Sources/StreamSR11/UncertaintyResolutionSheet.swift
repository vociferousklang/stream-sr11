import SwiftUI
import StreamSR11Core

/// Explicit owner recovery after an uncertain playback outcome.
///
/// Records a decision in the local journal only. It never sends, repeats or
/// replays a playback command.
struct UncertaintyResolutionSheet: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss

    @State private var decision: UncertaintyDecision = .noEffectObserved
    @State private var note = ""
    @State private var error: String?

    private var intent: CommandSummaryResponse? {
        model.resolvableUncertainty.first
    }

    private var canSubmit: Bool {
        guard let intent else { return false }
        return !model.isResolvingUncertainty
            && UncertaintyResolution(
                intentID: intent.intentId, decision: decision, note: note,
            ) != nil
    }

    var body: some View {
        if let pending = model.pendingCommitIntent {
            pendingCommitBody(pending)
        } else {
            uncertainBody
        }
    }

    /// An outcome that is already decided but was not fully saved.
    private func pendingCommitBody(_ pending: CommandSummaryResponse) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Finish saving a playback outcome",
                  systemImage: "exclamationmark.triangle.fill")
                .font(.headline)
                .foregroundStyle(Color.orange)

            Text("Stream SR11 was saving the result of a command when it stopped. The result is already known (\(pending.state)); this only finishes saving it to Stream SR11's local journal. Nothing is sent to the SR11 and the command is not repeated.")
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)

            GroupBox {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Command: \(pending.description)")
                    if let requestID = pending.requestId {
                        Text("Request: \(requestID)")
                            .font(.caption)
                            .foregroundStyle(.themeTertiary)
                            .textSelection(.enabled)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            if let error {
                Text(error)
                    .font(.callout)
                    .foregroundStyle(Color.red)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                if model.isResolvingUncertainty {
                    ProgressView().controlSize(.small)
                }
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Finish saving") {
                    Task {
                        error = await model.recoverPendingCommit(
                            intentID: pending.intentId,
                        )
                        if error == nil { dismiss() }
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(model.isResolvingUncertainty)
            }
        }
        .padding(20)
        .frame(width: 480)
    }

    private var uncertainBody: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Resolve an uncertain playback outcome",
                  systemImage: "exclamationmark.triangle.fill")
                .font(.headline)
                .foregroundStyle(Color.orange)

            Text("Stream SR11 sent a command but could not confirm what the SR11 did. Look at the SR11 (and listen) first, then record what you saw. This only updates Stream SR11's local journal. Nothing is sent to the SR11 and the command is not repeated.")
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)

            if let intent {
                GroupBox {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Command: \(intent.description)")
                        if let reason = intent.failureReason {
                            Text("Reason: \(reason)")
                                .foregroundStyle(.themeSecondary)
                        }
                        if let requestID = intent.requestId {
                            Text("Request: \(requestID)")
                                .font(.caption)
                                .foregroundStyle(.themeTertiary)
                                .textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }

                if intent.description.hasPrefix("select") {
                    Text("If the song never started, check that your DAC or amplifier is switched on and not in standby. The SR11 may choose a song but leave it paused until then.")
                        .font(.callout)
                        .foregroundStyle(.themeSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                Picker("What did the SR11 do?", selection: $decision) {
                    ForEach(UncertaintyDecision.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.radioGroup)

                VStack(alignment: .leading, spacing: 4) {
                    Text("What you saw (required)")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                    TextField("For example: still playing the same track",
                              text: $note, axis: .vertical)
                        .lineLimit(2...4)
                        .textFieldStyle(.roundedBorder)
                }

                if model.resolvableUncertainty.count > 1 {
                    Text("\(model.resolvableUncertainty.count - 1) more uncertain outcome(s) will need resolving afterwards.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                }
            } else {
                Text("There is no uncertain outcome to resolve right now.")
                    .foregroundStyle(.themeSecondary)
            }

            if let error {
                Text(error)
                    .font(.callout)
                    .foregroundStyle(Color.red)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                if model.isResolvingUncertainty {
                    ProgressView().controlSize(.small)
                }
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Record decision") {
                    guard let intent else { return }
                    Task {
                        error = await model.resolveUncertainty(
                            intentID: intent.intentId,
                            decision: decision,
                            note: note,
                        )
                        if error == nil { dismiss() }
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(!canSubmit)
            }
        }
        .padding(20)
        .frame(width: 480)
    }
}
