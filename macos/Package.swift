// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "Tonearm",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Tonearm", targets: ["Tonearm"]),
        .library(name: "TonearmCore", targets: ["TonearmCore"]),
    ],
    targets: [
        .target(
            name: "TonearmCore",
            path: "Sources/TonearmCore"
        ),
        .executableTarget(
            name: "Tonearm",
            dependencies: ["TonearmCore"],
            path: "Sources/Tonearm"
        ),
        .testTarget(
            name: "TonearmCoreTests",
            dependencies: ["TonearmCore"],
            path: "Tests/TonearmCoreTests"
        ),
    ]
)
