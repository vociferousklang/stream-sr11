import XCTest
@testable import StreamSR11Core

@MainActor
final class AppLifecycleTests: XCTestCase {
    private final class Flag {
        var called = false
    }

    private func configuration(_ script: String) -> BackendLaunchConfiguration {
        BackendLaunchConfiguration(
            executableURL: URL(fileURLWithPath: "/bin/sh"),
            arguments: ["-c", script],
            currentDirectoryURL: nil,
            environment: ["PATH": "/usr/bin:/bin"]
        )
    }

    private func waitUntil(_ timeout: Duration = .seconds(3),
                           _ condition: @MainActor () -> Bool) async -> Bool {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        while clock.now < deadline {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return condition()
    }

    private func startReady(_ controller: BackendController,
                            script: String) async -> Bool {
        let started = await controller.start(
            configuration: configuration(script)
        )
        guard started else { return false }
        return await waitUntil { controller.diagnostics.contains("ready") }
    }

    func testQuitWaitsForDelayedBackendShutdown() async {
        let controller = BackendController()
        let gate = LifecycleGate()
        let coordinator = BackendTerminationCoordinator(
            gate: gate,
            stopBackend: { await controller.stop(timeout: .seconds(3)) },
            shutdownDetail: { controller.shutdownError }
        )
        let script = "trap 'sleep 0.4; exit 0' TERM; echo ready; "
            + "while :; do sleep 0.05; done"
        let ready = await startReady(controller, script: script)
        XCTAssertTrue(ready)

        let quitTask = Task { await coordinator.requestTermination() }
        let busy = await waitUntil { gate.isBusy }
        XCTAssertTrue(busy)
        let stopping = await waitUntil { controller.state == .stopping }
        XCTAssertTrue(stopping)

        let outcome = await quitTask.value
        XCTAssertEqual(outcome, .terminate)
        XCTAssertEqual(controller.state, .stopped)
        XCTAssertFalse(controller.isProcessRunning)
        XCTAssertFalse(gate.isBusy)
    }

    func testQuitStaysOpenWhenBackendShutdownTimesOut() async {
        let controller = BackendController()
        let gate = LifecycleGate()
        let coordinator = BackendTerminationCoordinator(
            gate: gate,
            stopBackend: {
                await controller.stop(timeout: .milliseconds(300))
            },
            shutdownDetail: { controller.shutdownError }
        )
        let script = "trap '' TERM; trap 'exit 0' INT; echo ready; "
            + "while :; do sleep 0.05; done"
        let ready = await startReady(controller, script: script)
        XCTAssertTrue(ready)

        let outcome = await coordinator.requestTermination()
        guard case .stayOpen(let message) = outcome else {
            return XCTFail("expected stayOpen, got \(outcome)")
        }
        XCTAssertTrue(message.contains("could not quit"), message)
        XCTAssertTrue(message.contains("incomplete"), message)
        XCTAssertTrue(controller.isProcessRunning)
        XCTAssertFalse(gate.isBusy)

        controller.interruptForTesting()
        let exited = await waitUntil { !controller.isProcessRunning }
        XCTAssertTrue(exited)
        let stopped = await waitUntil { controller.state == .stopped }
        XCTAssertTrue(stopped)
    }

    func testQuitDoesNotOverlapRestartOperation() async {
        let gate = LifecycleGate()
        let flag = Flag()
        let coordinator = BackendTerminationCoordinator(
            gate: gate,
            stopBackend: {
                flag.called = true
                return true
            }
        )
        XCTAssertTrue(gate.begin())

        let outcome = await coordinator.requestTermination()
        guard case .stayOpen(let message) = outcome else {
            return XCTFail("expected stayOpen, got \(outcome)")
        }
        XCTAssertTrue(message.contains("already in progress"), message)
        XCTAssertFalse(flag.called)
        XCTAssertTrue(gate.isBusy)

        gate.end()
        XCTAssertFalse(gate.isBusy)
    }

    func testSecondQuitIsRefusedWhileFirstIsPending() async {
        let controller = BackendController()
        let gate = LifecycleGate()
        let coordinator = BackendTerminationCoordinator(
            gate: gate,
            stopBackend: { await controller.stop(timeout: .seconds(3)) },
            shutdownDetail: { controller.shutdownError }
        )
        let script = "trap 'sleep 0.4; exit 0' TERM; echo ready; "
            + "while :; do sleep 0.05; done"
        let ready = await startReady(controller, script: script)
        XCTAssertTrue(ready)

        let first = Task { await coordinator.requestTermination() }
        let busy = await waitUntil { gate.isBusy }
        XCTAssertTrue(busy)

        let second = await coordinator.requestTermination()
        guard case .stayOpen(let message) = second else {
            return XCTFail("expected stayOpen, got \(second)")
        }
        XCTAssertTrue(message.contains("already in progress"), message)

        let firstOutcome = await first.value
        XCTAssertEqual(firstOutcome, .terminate)
        XCTAssertFalse(gate.isBusy)
    }
}
