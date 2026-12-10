import Foundation

/// What the app needs to start its helper: which SR11 to use and how to
/// reach it. Everything kept about an SR11 lives in one folder that the
/// helper derives from `deviceID`, so there are no file paths to set up.
public struct BackendConfiguration: Equatable, Sendable {
    public var deviceID: String
    public var sr11Host: String
    public var sr11Port: Int

    public static let defaults = BackendConfiguration(
        deviceID: "sr11", sr11Host: "", sr11Port: 12100
    )

    public init(deviceID: String, sr11Host: String, sr11Port: Int) {
        self.deviceID = deviceID
        self.sr11Host = sr11Host
        self.sr11Port = sr11Port
    }

    enum Keys {
        static let deviceID = "streamsr11.deviceID"
        static let sr11Host = "streamsr11.sr11Host"
        static let sr11Port = "streamsr11.sr11Port"
        static let all = [deviceID, sr11Host, sr11Port]
    }

    // --- saved settings -------------------------------------------------

    public static func load(
        from store: UserDefaults = .standard,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> BackendConfiguration {
        let offlineOnly = environment["STREAMSR11_OFFLINE_ONLY"] == "1"
        return BackendConfiguration(
            deviceID: store.string(forKey: Keys.deviceID) ?? defaults.deviceID,
            sr11Host: offlineOnly
                ? ""
                : (store.string(forKey: Keys.sr11Host) ?? defaults.sr11Host),
            sr11Port: store.object(forKey: Keys.sr11Port) as? Int ?? defaults.sr11Port
        )
    }

    public func save(to store: UserDefaults = .standard) {
        store.set(deviceID, forKey: Keys.deviceID)
        store.set(sr11Host, forKey: Keys.sr11Host)
        store.set(sr11Port, forKey: Keys.sr11Port)
    }

    public static func reset(in store: UserDefaults = .standard) {
        Keys.all.forEach { store.removeObject(forKey: $0) }
    }

    // --- starting the helper --------------------------------------------

    /// The helper's code inside the app, or a source folder when a developer
    /// sets `STREAMSR11_BACKEND_DIR`.
    public static func backendDirectory(
        resources: URL? = Bundle.main.resourceURL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL? {
        if let folder = environment["STREAMSR11_BACKEND_DIR"], !folder.isEmpty {
            return URL(fileURLWithPath: folder, isDirectory: true)
        }
        return resources?.appendingPathComponent("backend", isDirectory: true)
    }

    /// The Python included in the app. The Mac's own Python is never used; a
    /// developer running from source names one with `STREAMSR11_PYTHON`.
    public static func pythonExecutable(
        resources: URL? = Bundle.main.resourceURL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL? {
        if let path = environment["STREAMSR11_PYTHON"], !path.isEmpty {
            return URL(fileURLWithPath: path)
        }
        return resources?.appendingPathComponent("python/bin/python3")
    }

    private static func script(in directory: URL) -> URL {
        directory.appendingPathComponent("tools/macos_backend.py")
    }

    /// A problem that stops the helper from starting, if there is one. A
    /// missing library is not one: a new user starts without a library.
    public static func startProblem(backend: URL?, python: URL?) -> String? {
        guard let backend, let python,
              FileManager.default.fileExists(atPath: script(in: backend).path),
              FileManager.default.isExecutableFile(atPath: python.path)
        else {
            return "Part of Stream SR11 is missing. Please install the app again."
        }
        return nil
    }

    public func launchConfiguration(
        backend: URL,
        python: URL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> BackendLaunchConfiguration {
        BackendLaunchConfiguration(
            executableURL: python,
            arguments: [
                // Ignore Python settings and packages belonging to the Mac or
                // the user, and never write files into the signed app.
                "-I", "-B",
                Self.script(in: backend).path,
                "--device-id", deviceID,
                "--host", sr11Host,
                "--sr11-port", String(sr11Port),
            ],
            currentDirectoryURL: backend,
            environment: environment
        )
    }
}
