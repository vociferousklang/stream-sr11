import Combine
import Darwin
import Foundation

/// Launch parameters for the local Python backend process.
public struct BackendLaunchConfiguration: Sendable {
    public let executableURL: URL
    public let arguments: [String]
    public let currentDirectoryURL: URL?
    public let environment: [String: String]

    public init(executableURL: URL, arguments: [String],
                currentDirectoryURL: URL?,
                environment: [String: String]) {
        self.executableURL = executableURL
        self.arguments = arguments
        self.currentDirectoryURL = currentDirectoryURL
        self.environment = environment
    }
}

/// Owns one local backend process and its observable lifecycle.
///
/// Stopping is explicit and bounded. The process reference, pipes and
/// diagnostic handlers are retained until termination is observed, so final
/// stderr and a non-zero exit status are not lost. A replacement backend cannot
/// start while the previous process is still alive.
@MainActor
public final class BackendController: ObservableObject {
    public enum State: Equatable {
        case stopped
        case starting
        case ready(baseURL: URL, token: String)
        case stopping
        case failed(String)

        public var isReady: Bool {
            if case .ready = self { return true }
            return false
        }
    }

    @Published public private(set) var state: State = .stopped
    @Published public private(set) var diagnostics: String = ""
    @Published public private(set) var shutdownError: String?
    @Published public private(set) var startError: String?
    @Published public private(set) var lastTerminationStatus: Int32?

    private var process: Process?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var stdinPipe: Pipe?
    private var timeoutTask: Task<Void, Never>?
    private var processToken = UUID()
    private var diagnosticBuffer: DiagnosticBuffer?
    private var finalizationTask: Task<Void, Never>?
    private var isStopping = false

    /// Test hook: delays the main-actor delivery of already-read stderr so a
    /// termination can change the process token first.
    var diagnosticDeliveryDelay: Duration = .zero

    public init() {}

    public var isProcessRunning: Bool {
        process?.isRunning == true
    }

    public var isStoppingProcess: Bool {
        isStopping
    }

    @discardableResult
    public func start(configuration: BackendLaunchConfiguration,
                      validationMessage: String? = nil) async -> Bool {
        if let process {
            guard !process.isRunning else {
                startError = (
                    "The previous local backend is still running. Wait for "
                    + "shutdown to complete before starting another."
                )
                return false
            }
            // Termination happened but was not observed yet. Record its final
            // status and diagnostics before replacing the process.
            await finishTermination(process, status: process.terminationStatus)
        }
        startError = nil
        if let validationMessage {
            state = .failed(validationMessage)
            return false
        }

        state = .starting
        diagnostics = ""
        lastTerminationStatus = nil

        let token = UUID()
        processToken = token
        let process = Process()
        process.executableURL = configuration.executableURL
        process.arguments = configuration.arguments
        process.currentDirectoryURL = configuration.currentDirectoryURL
        process.environment = configuration.environment

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        let stdinPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe
        process.standardInput = stdinPipe
        self.process = process
        self.stdoutPipe = stdoutPipe
        self.stderrPipe = stderrPipe
        self.stdinPipe = stdinPipe

        let diagnosticBuffer = DiagnosticBuffer()
        self.diagnosticBuffer = diagnosticBuffer

        let lineBuffer = LineBuffer()
        stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            for line in lineBuffer.append(data) {
                let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    Task { @MainActor in
                        guard self.processToken == token else { return }
                        self.handleLine(trimmed)
                    }
                }
            }
        }
        stderrPipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            // Keep the bytes in the per-process buffer immediately. UI
            // delivery may be delayed or skipped, but the final diagnostics
            // can still take these bytes.
            diagnosticBuffer.append(data)
            Task { @MainActor in
                let delay = self.diagnosticDeliveryDelay
                if delay != .zero {
                    try? await Task.sleep(for: delay)
                }
                guard self.processToken == token else { return }
                self.publishPendingDiagnostics(from: diagnosticBuffer)
            }
        }
        process.terminationHandler = { finished in
            Task { @MainActor in
                guard self.processToken == token,
                      self.process === finished else { return }
                await self.finishTermination(
                    finished, status: finished.terminationStatus
                )
            }
        }

        do {
            try process.run()
        } catch {
            state = .failed(
                "Could not launch the local backend: \(error.localizedDescription)"
            )
            cleanupStaleProcess()
            return false
        }
        timeoutTask = Task { @MainActor in
            try? await Task.sleep(for: .seconds(20))
            guard self.processToken == token,
                  case .starting = self.state else { return }
            _ = await self.stop(timeout: .seconds(3))
            if case .stopped = self.state {
                self.state = .failed(
                    "The local backend did not start within 20 seconds.\n"
                    + self.diagnostics
                )
            }
        }
        return true
    }

    /// Stop the process and wait, without blocking the main actor, for
    /// termination. Returns ``false`` if the process is still alive after the
    /// timeout or exits non-zero. Incomplete shutdown is reported, not hidden.
    @discardableResult
    public func stop(timeout: Duration = .seconds(35)) async -> Bool {
        guard let process else {
            state = .stopped
            return true
        }
        timeoutTask?.cancel()
        timeoutTask = nil
        if !process.isRunning {
            await finishTermination(process, status: process.terminationStatus)
            return state == .stopped
        }
        isStopping = true
        state = .stopping
        shutdownError = nil
        try? stdinPipe?.fileHandleForWriting.close()
        process.terminate()
        let exited = await waitForExit(process, timeout: timeout)
        if !exited {
            let message = (
                "Backend shutdown incomplete: the process is still running "
                + "after \(timeout)."
            )
            shutdownError = message
            state = .failed(message)
            return false
        }
        if self.process === process {
            await finishTermination(process, status: process.terminationStatus)
        }
        return state == .stopped
    }

    func interruptForTesting() {
        process?.interrupt()
    }

    private func waitForExit(_ process: Process,
                             timeout: Duration) async -> Bool {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        while clock.now < deadline {
            if !process.isRunning { return true }
            try? await Task.sleep(for: .milliseconds(50))
        }
        return !process.isRunning
    }

    private func finishTermination(_ process: Process,
                                   status: Int32) async {
        guard self.process === process else { return }
        if let existing = finalizationTask {
            await existing.value
            return
        }
        let task = Task { @MainActor in
            await self.performTerminationFinalization(process, status: status)
        }
        finalizationTask = task
        await task.value
    }

    private func performTerminationFinalization(_ process: Process,
                                                status: Int32) async {
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stderrPipe?.fileHandleForReading.readabilityHandler = nil
        let stdoutHandle = stdoutPipe?.fileHandleForReading
        let stderrHandle = stderrPipe?.fileHandleForReading
        let buffer = diagnosticBuffer

        // Drain any remaining pipe bytes away from the main actor. Reads are
        // non-blocking and bounded by both byte count and elapsed time.
        let stderrTail = await Self.drain(
            stderrHandle, limit: 64 * 1024, timeout: .seconds(1)
        )
        if !stderrTail.isEmpty {
            buffer?.append(stderrTail)
        }
        _ = await Self.drain(
            stdoutHandle, limit: 64 * 1024, timeout: .seconds(1)
        )
        if let buffer {
            appendDiagnostics(buffer.takePending())
        }

        timeoutTask?.cancel()
        timeoutTask = nil
        let wasStopping = isStopping
        isStopping = false
        self.process = nil
        stdoutPipe = nil
        stderrPipe = nil
        stdinPipe = nil
        diagnosticBuffer = nil
        processToken = UUID()
        lastTerminationStatus = status
        finalizationTask = nil

        if wasStopping {
            if status == 0 {
                state = .stopped
            } else {
                let detail = diagnostics.isEmpty ? "" : "\n\(diagnostics)"
                let message = "Backend exited with status \(status).\(detail)"
                shutdownError = message
                state = .failed(message)
            }
        } else if case .ready = state {
            state = .failed(
                "The local backend stopped unexpectedly.\n\(diagnostics)"
            )
        } else if case .starting = state {
            state = .failed(
                diagnostics.isEmpty
                    ? "The local backend could not start."
                    : diagnostics
            )
        } else if case .stopping = state {
            state = .stopped
        }
    }

    private func cleanupStaleProcess() {
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stderrPipe?.fileHandleForReading.readabilityHandler = nil
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
        stdinPipe = nil
        diagnosticBuffer = nil
        finalizationTask = nil
        processToken = UUID()
        isStopping = false
    }

    private func publishPendingDiagnostics(from buffer: DiagnosticBuffer) {
        let pending = buffer.takePending()
        guard !pending.isEmpty else { return }
        appendDiagnostics(pending)
    }

    private func handleLine(_ line: String) {
        guard case .starting = state else { return }
        guard let data = line.data(using: .utf8),
              let handshake = try? JSONDecoder().decode(
                  BackendHandshake.self, from: data
              ) else {
            appendDiagnostics(line + "\n")
            return
        }
        guard let url = URL(
            string: "http://\(handshake.host):\(handshake.port)",
        ) else {
            state = .failed("The backend returned an invalid address.")
            return
        }
        timeoutTask?.cancel()
        timeoutTask = nil
        state = .ready(baseURL: url, token: handshake.token)
    }

    private func appendDiagnostics(_ text: String) {
        diagnostics += text
        if diagnostics.count > 8_000 {
            diagnostics = String(diagnostics.suffix(8_000))
        }
    }

    /// Read whatever is currently available without blocking. The descriptor
    /// is made non-blocking and the loop stops at EOF, the byte limit or the
    /// deadline. Runs off the main actor.
    nonisolated private static func drain(_ handle: FileHandle?,
                                          limit: Int,
                                          timeout: Duration) async -> Data {
        guard let handle else { return Data() }
        let descriptor = handle.fileDescriptor
        let flags = fcntl(descriptor, F_GETFL)
        if flags >= 0 {
            _ = fcntl(descriptor, F_SETFL, flags | O_NONBLOCK)
        }
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        var data = Data()
        while data.count < limit && clock.now < deadline {
            do {
                let remaining = limit - data.count
                guard let chunk = try handle.read(
                    upToCount: min(4_096, remaining)
                ), !chunk.isEmpty else {
                    break
                }
                data.append(chunk)
            } catch {
                // EAGAIN/EWOULDBLOCK: wait briefly and retry until the
                // deadline rather than blocking the executor.
                try? await Task.sleep(for: .milliseconds(5))
            }
        }
        return data
    }
}


private final class LineBuffer {
    private var data = Data()
    private let lock = NSLock()

    func append(_ chunk: Data) -> [String] {
        lock.lock()
        defer { lock.unlock() }
        data.append(chunk)
        var lines: [String] = []
        while let newline = data.firstIndex(of: 10) {
            let lineData = data[..<newline]
            data.removeSubrange(...newline)
            if let line = String(data: lineData, encoding: .utf8) {
                lines.append(line)
            }
        }
        return lines
    }
}


/// Thread-safe per-process stderr buffer. Bytes are recorded by the pipe
/// reader before any main-actor delivery is scheduled. `takePending` advances
/// a delivery cursor so finalisation can recover bytes whose UI delivery was
/// skipped when the process token changed.
private final class DiagnosticBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()
    private var delivered = 0

    func append(_ chunk: Data) {
        lock.lock()
        data.append(chunk)
        lock.unlock()
    }

    func takePending() -> String {
        lock.lock()
        guard delivered < data.count else {
            lock.unlock()
            return ""
        }
        let pending = data.subdata(in: delivered..<data.count)
        delivered = data.count
        lock.unlock()
        return String(decoding: pending, as: UTF8.self)
    }
}
