// swift-tools-version: 5.10
import PackageDescription
let package = Package(
    name: "Doppio", platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(name: "Doppio"),
        .testTarget(name: "DoppioTests", dependencies: ["Doppio"])
    ]
)
