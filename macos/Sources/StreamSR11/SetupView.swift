import SwiftUI
import StreamSR11Core

/// What a new user sees: switch things on, find the SR11, read its music.
struct SetupView: View {
    @EnvironmentObject private var model: AppModel
    @State private var started = false
    @State private var typing = false
    @State private var address = BackendConfiguration.load().sr11Host

    private var isRunning: Bool { model.scanStatus?.isRunning == true }
    /// A scan was tried in this session, so the welcome is behind them.
    private var hasTried: Bool {
        (model.scanStatus?.state ?? .idle) != .idle || model.scanMessage != nil
    }

    /// Scrolls, so that its height never counts towards the window's. Measured
    /// at the window's minimum width, the wrapping text made the window's
    /// content far too tall, which pushed the sidebar's list out of view.
    var body: some View {
        GeometryReader { space in
            ScrollView {
                page
                    .frame(maxWidth: .infinity, minHeight: space.size.height)
            }
        }
        .task { await model.refreshScanStatus() }
    }

    private var page: some View {
        VStack(spacing: 18) {
            Image(systemName: "hifispeaker")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.themeSecondary)
            if isRunning {
                heading("Reading your music")
                ScanProgressView(firstScan: true)
            } else if started || hasTried {
                choose
            } else {
                welcome
            }
        }
        .frame(maxWidth: 480)
        .padding(40)
    }

    private func heading(_ text: String) -> some View {
        Text(text).font(.system(size: 20, weight: .semibold))
    }

    private var welcome: some View {
        VStack(spacing: 18) {
            heading("Welcome to Stream SR11")
            VStack(alignment: .leading, spacing: 10) {
                Label("Switch on your SR11 with its music drive plugged in.",
                      systemImage: "1.circle")
                Label("Close FiiO Control and any other app that uses the SR11, on your phone too.",
                      systemImage: "2.circle")
                Label("Connect this Mac to the same home network as the SR11.",
                      systemImage: "3.circle")
            }
            .font(.callout)
            .fixedSize(horizontal: false, vertical: true)
            Button("Find My SR11") {
                started = true
                Task { await model.findSR11() }
            }
            .keyboardShortcut(.defaultAction)
            Button("Enter its address instead") {
                started = true
                typing = true
            }
            .buttonStyle(.link)
            Text("Your Mac may ask whether Stream SR11 can find devices on your local network. Choose Allow, or it cannot reach the SR11.")
                .font(.caption)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var choose: some View {
        VStack(spacing: 14) {
            heading("Read the music on your SR11")
            Text("Stream SR11 reads the list of music once, so you can browse it without waiting. It does not play or change anything. A few thousand songs take several minutes.")
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            ScanProblemView(task: .scan)
            SR11Finder(address: $address, typing: $typing)
            Button("Read My Music") {
                Task { await model.startScan(host: address) }
            }
            .keyboardShortcut(.defaultAction)
            .disabled(address.isEmpty || !model.canScan || model.finder == .looking)
        }
    }
}

/// Finds SR11s by listening, or takes a typed address.
struct SR11Finder: View {
    @EnvironmentObject private var model: AppModel
    @Binding var address: String
    @Binding var typing: Bool

    var body: some View {
        VStack(spacing: 12) {
            if typing {
                field
            } else {
                switch model.finder {
                case .looking:
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("Looking for your SR11…")
                    }
                    .font(.callout)
                    Text("This can take half a minute. If your Mac asks about your local network, choose Allow.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                case .found(let addresses) where addresses.count == 1:
                    Label("Found your SR11 at \(addresses[0])",
                          systemImage: "checkmark.circle")
                        .font(.callout)
                case .found(let addresses):
                    Picker("More than one SR11 was found:", selection: $address) {
                        ForEach(addresses, id: \.self) { Text($0).tag($0) }
                    }
                    .pickerStyle(.radioGroup)
                    .font(.callout)
                case .nothing:
                    nothingFound
                case .idle:
                    field
                }
            }
            HStack(spacing: 14) {
                Button(model.finder == .idle ? "Find It for Me" : "Look Again") {
                    typing = false
                    Task { await model.findSR11() }
                }
                .disabled(model.finder == .looking)
                if !typing, model.finder != .idle, model.finder != .nothing {
                    Button("Enter Address") { typing = true }
                }
            }
            .buttonStyle(.link)
        }
        .onAppear { choose(model.finder) }
        .onChange(of: model.finder) { _, finder in choose(finder) }
    }

    private var field: some View {
        LabeledContent("SR11 address") {
            TextField("for example 192.168.1.50", text: Binding(
                get: { address },
                set: { address = $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            ))
            .textFieldStyle(.roundedBorder)
            .frame(width: 190)
        }
        .fixedSize()
    }

    private var nothingFound: some View {
        VStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                Label("No SR11 was found.", systemImage: "exclamationmark.triangle")
                    .font(.callout)
                Text("• Check that it is switched on and on the same network as this Mac.\n• Close FiiO Control and any other app using it. It stays quiet while one is connected.\n• In System Settings > Privacy & Security > Local Network, check that Stream SR11 is on.\n\nYou can also type its address. Your router's list of connected devices shows it.")
                    .font(.caption)
                    .foregroundStyle(.themeSecondary)
            }
            .fixedSize(horizontal: false, vertical: true)
            field
        }
    }

    /// Select what was found; a typed address stays.
    private func choose(_ finder: AppModel.Finder) {
        guard !typing, case .found(let addresses) = finder,
              !addresses.contains(address), let first = addresses.first
        else { return }
        address = first
    }
}

/// For an SR11 whose address has changed: find it, check that it holds this
/// library, and use the new address. No new scan is needed.
struct FindSR11View: View {
    @EnvironmentObject private var model: AppModel
    @State private var address = ""
    @State private var typing = false
    let done: () -> Void

    private var status: LibraryScanStatus? {
        model.scanStatus?.task == .address ? model.scanStatus : nil
    }

    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: "hifispeaker")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.themeSecondary)
            Text("Find my SR11")
                .font(.system(size: 20, weight: .semibold))
            if status?.isRunning == true {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(status?.cancelling == true
                         ? "Stopping…" : "Checking that it holds your music…")
                }
                .font(.callout)
                Button("Cancel") { Task { await model.cancelScan() } }
                    .disabled(status?.cancelling == true)
            } else if status?.state == .finished {
                Label("Stream SR11 now uses \(status?.host ?? address).",
                      systemImage: "checkmark.circle")
                    .font(.callout)
                HStack(spacing: 10) {
                    Button("Done", action: done)
                        .keyboardShortcut(.cancelAction)
                    Button("Connect") {
                        done()
                        Task { await model.connect() }
                    }
                    .keyboardShortcut(.defaultAction)
                }
            } else {
                form
            }
        }
        .frame(maxWidth: 460)
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            model.forgetScanOutcome()
            if model.canScan { await model.findSR11() }
        }
    }

    private var form: some View {
        VStack(spacing: 14) {
            Text("Use this if your SR11's address has changed, for example after the router restarted. Stream SR11 compares some songs to be sure it is the same SR11. Your library, favourites and history are kept.")
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            if model.canScan {
                ScanProblemView(task: .address)
                SR11Finder(address: $address, typing: $typing)
                if unchanged, status?.state != .failed {
                    Text("This is the address Stream SR11 already uses. If connecting fails, restart the SR11 and try again.")
                        .font(.caption)
                        .foregroundStyle(.themeSecondary)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                Text(model.deviceBusyReason)
                    .font(.callout)
            }
            HStack(spacing: 10) {
                Button("Close", action: done)
                    .keyboardShortcut(.cancelAction)
                if status?.code == "different_library" {
                    Button("Scan This SR11…") {
                        model.scanAddress = address
                        model.deviceSheet = .scan
                    }
                }
                Button("Use This Address") {
                    Task { await model.checkAddress(address) }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(address.isEmpty || unchanged || !model.canScan
                          || model.finder == .looking)
            }
        }
    }

    private var unchanged: Bool {
        !address.isEmpty && address == model.hostHint
            && address == BackendConfiguration.load().sr11Host
    }
}
