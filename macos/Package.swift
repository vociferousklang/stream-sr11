// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "StreamSR11",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "StreamSR11", targets: ["StreamSR11"]),
        .library(name: "StreamSR11Core", targets: ["StreamSR11Core"]),
    ],
    targets: [
        .target(
            name: "StreamSR11Core",
            path: "Sources/StreamSR11Core"
        ),
        .executableTarget(
            name: "StreamSR11",
            dependencies: ["StreamSR11Core"],
            path: "Sources/StreamSR11"
        ),
        .testTarget(
            name: "StreamSR11CoreTests",
            dependencies: ["StreamSR11Core"],
            path: "Tests/StreamSR11CoreTests"
        ),
    ]
)
