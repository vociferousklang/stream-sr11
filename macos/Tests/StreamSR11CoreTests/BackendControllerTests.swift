import XCTest
@testable import StreamSR11Core

@MainActor
final class BackendControllerTests: XCTestCase {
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

    func testDelayedExitIsObservedAsStopped() async {
        let controller = BackendController()
        let script = "trap 'sleep 0.4; exit 0' TERM; echo ready; "
            + "while :; do sleep 0.05; done"
        let started = await controller.start(
            configuration: configuration(script)
        )
        XCTAssertTrue(started)
        let ready = await waitUntil { controller.diagnostics.contains("ready") }
        XCTAssertTrue(ready)

        let stopTask = Task { await controller.stop(timeout: .seconds(3)) }
        let stopping = await waitUntil { controller.state == .stopping }
        XCTAssertTrue(stopping)
        XCTAssertTrue(controller.isStoppingProcess)
        let stopped = await stopTask.value

        XCTAssertTrue(stopped)
        XCTAssertEqual(controller.state, .stopped)
        XCTAssertFalse(controller.isProcessRunning)
        XCTAssertNil(controller.shutdownError)
        XCTAssertEqual(controller.lastTerminationStatus, 0)
    }

    func testNonZeroExitRetainsStderrAndStatus() async {
        let controller = BackendController()
        let script = "trap 'echo synthetic queue shutdown incomplete >&2; "
            + "exit 7' TERM; echo ready; while :; do sleep 0.05; done"
        let started = await controller.start(
            configuration: configuration(script)
        )
        XCTAssertTrue(started)
        let ready = await waitUntil { controller.diagnostics.contains("ready") }
        XCTAssertTrue(ready)

        let stopped = await controller.stop(timeout: .seconds(3))

        XCTAssertFalse(stopped)
        XCTAssertFalse(controller.isProcessRunning)
        XCTAssertEqual(controller.lastTerminationStatus, 7)
        XCTAssertTrue(
            controller.diagnostics.contains("synthetic queue shutdown incomplete"),
            controller.diagnostics
        )
        guard case .failed(let message) = controller.state else {
            return XCTFail("expected failed state, got \(controller.state)")
        }
        XCTAssertTrue(message.contains("status 7"), message)
        XCTAssertTrue(message.contains("synthetic"), message)
        XCTAssertEqual(controller.shutdownError, message)
    }

    func testRestartIsRefusedWhilePreviousProcessIsAlive() async {
        let controller = BackendController()
        let delayed = "trap 'sleep 0.5; exit 0' TERM; echo ready; "
            + "while :; do sleep 0.05; done"
        let started = await controller.start(
            configuration: configuration(delayed)
        )
        XCTAssertTrue(started)
        let ready = await waitUntil { controller.diagnostics.contains("ready") }
        XCTAssertTrue(ready)

        let stopTask = Task { await controller.stop(timeout: .seconds(3)) }
        let stopping = await waitUntil { controller.state == .stopping }
        XCTAssertTrue(stopping)

        let replacement = "trap 'exit 0' TERM; echo ready; "
            + "while :; do sleep 0.05; done"
        let refused = await controller.start(
            configuration: configuration(replacement)
        )
        XCTAssertFalse(refused)
        XCTAssertNotNil(controller.startError)
        XCTAssertEqual(controller.state, .stopping)
        XCTAssertTrue(controller.isProcessRunning)

        let stopped = await stopTask.value
        XCTAssertTrue(stopped)
        XCTAssertEqual(controller.state, .stopped)

        let replaced = await controller.start(
            configuration: configuration(replacement)
        )
        XCTAssertTrue(replaced)
        let replacementReady = await waitUntil {
            controller.diagnostics.contains("ready")
        }
        XCTAssertTrue(replacementReady)
        let replacementStopped = await controller.stop(timeout: .seconds(3))
        XCTAssertTrue(replacementStopped)
        XCTAssertEqual(controller.state, .stopped)
    }

    func testStderrReadBeforeTerminationIsFinalisedAfterTokenChange() async {
        let controller = BackendController()
        controller.diagnosticDeliveryDelay = .milliseconds(300)
        let script = "echo stderr-before-exit >&2; sleep 0.2; exit 0"
        let started = await controller.start(
            configuration: configuration(script)
        )
        XCTAssertTrue(started)

        let terminated = await waitUntil {
            controller.lastTerminationStatus != nil
        }
        XCTAssertTrue(terminated)
        // Let any delayed UI delivery run after termination has changed the
        // process token; the bytes must still have been finalised.
        try? await Task.sleep(for: .milliseconds(450))

        XCTAssertTrue(
            controller.diagnostics.contains("stderr-before-exit"),
            controller.diagnostics
        )
        XCTAssertFalse(controller.isProcessRunning)
    }

    func testTimeoutReportsIncompleteShutdown() async {
        let controller = BackendController()
        let stubborn = "trap '' TERM; trap 'exit 0' INT; echo ready; "
            + "while :; do sleep 0.05; done"
        let started = await controller.start(
            configuration: configuration(stubborn)
        )
        XCTAssertTrue(started)
        let ready = await waitUntil { controller.diagnostics.contains("ready") }
        XCTAssertTrue(ready)

        let stopped = await controller.stop(timeout: .milliseconds(300))

        XCTAssertFalse(stopped)
        XCTAssertTrue(controller.isProcessRunning)
        guard case .failed(let message) = controller.state else {
            return XCTFail("expected failed state, got \(controller.state)")
        }
        XCTAssertTrue(message.contains("incomplete"), message)
        XCTAssertNotNil(controller.shutdownError)

        // Force termination so the dummy process does not outlive the test.
        controller.interruptForTesting()
        let exited = await waitUntil { !controller.isProcessRunning }
        XCTAssertTrue(exited)
        let observedStopped = await waitUntil { controller.state == .stopped }
        XCTAssertTrue(observedStopped)
        XCTAssertNotNil(controller.shutdownError)
    }
}
