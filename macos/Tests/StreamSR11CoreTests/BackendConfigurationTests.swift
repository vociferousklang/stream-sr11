import XCTest
@testable import StreamSR11Core

final class BackendConfigurationTests: XCTestCase {
    private func temporaryStore() throws -> UserDefaults {
        let name = "streamsr11-tests-\(UUID().uuidString)"
        let store = try XCTUnwrap(UserDefaults(suiteName: name))
        addTeardownBlock { store.removePersistentDomain(forName: name) }
        return store
    }

    func testNewUserStartsWithoutAnAddressOrAnyFilePath() throws {
        let configuration = BackendConfiguration.load(
            from: try temporaryStore(), environment: [:]
        )
        XCTAssertEqual(configuration, .defaults)
        XCTAssertEqual(configuration.sr11Host, "")
    }

    func testSettingsSurviveSavingAndReset() throws {
        let store = try temporaryStore()
        let saved = BackendConfiguration(
            deviceID: "living-room", sr11Host: "192.168.1.50",
            sr11Port: 12100
        )
        saved.save(to: store)
        XCTAssertEqual(BackendConfiguration.load(from: store, environment: [:]), saved)
        let offline = BackendConfiguration.load(
            from: store, environment: ["STREAMSR11_OFFLINE_ONLY": "1"]
        )
        XCTAssertEqual(offline.sr11Host, "")
        BackendConfiguration.reset(in: store)
        XCTAssertEqual(BackendConfiguration.load(from: store, environment: [:]), .defaults)
    }

    func testHelperComesFromInsideTheApp() throws {
        let resources = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString)
        addTeardownBlock { try? FileManager.default.removeItem(at: resources) }
        let backend = try XCTUnwrap(BackendConfiguration.backendDirectory(
            resources: resources, environment: [:]
        ))
        let python = try XCTUnwrap(BackendConfiguration.pythonExecutable(
            resources: resources, environment: ["PATH": "/usr/bin"]
        ))
        XCTAssertEqual(backend.deletingLastPathComponent().path, resources.path)
        XCTAssertTrue(python.path.hasPrefix(resources.path + "/"))

        let tools = backend.appendingPathComponent("tools")
        try FileManager.default.createDirectory(
            at: tools, withIntermediateDirectories: true
        )
        try Data().write(to: tools.appendingPathComponent("macos_backend.py"))
        // The Mac's own Python must not stand in for a missing included one.
        XCTAssertNotNil(BackendConfiguration.startProblem(backend: backend, python: python))

        try FileManager.default.createDirectory(
            at: python.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        XCTAssertTrue(FileManager.default.createFile(
            atPath: python.path, contents: Data(),
            attributes: [.posixPermissions: 0o755]
        ))
        XCTAssertNil(BackendConfiguration.startProblem(backend: backend, python: python))

        let launch = BackendConfiguration.defaults.launchConfiguration(
            backend: backend, python: python, environment: [:]
        )
        XCTAssertEqual(launch.executableURL, python)
        XCTAssertEqual(launch.arguments, [
            "-I", "-B", tools.appendingPathComponent("macos_backend.py").path,
            "--device-id", "sr11", "--host", "", "--sr11-port", "12100",
        ])
    }
}
