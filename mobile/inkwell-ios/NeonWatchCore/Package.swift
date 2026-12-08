// swift-tools-version:5.9
import PackageDescription

// Neon Watch's pure logic (2026-12-07): config, status model + parsing,
// ritual labels, nudge timing, prayer count, swipe overlay, Funnel client,
// App Group store. Foundation only, so the watch app, its complication
// extension and `swift test` on a Mac (Ix's CommandLineTools included) all
// build the same code. Port of ../../neg1n-watch/wear's pure halves.
let package = Package(
    name: "NeonWatchCore",
    platforms: [.watchOS(.v10), .macOS(.v13), .iOS(.v17)],
    products: [.library(name: "NeonWatchCore", targets: ["NeonWatchCore"])],
    targets: [
        .target(name: "NeonWatchCore"),
        .testTarget(name: "NeonWatchCoreTests", dependencies: ["NeonWatchCore"]),
    ]
)
