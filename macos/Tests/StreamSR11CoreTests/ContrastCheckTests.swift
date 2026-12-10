import XCTest
@testable import StreamSR11Core

/// Text and the fixed status colours stay readable on
/// every scheme's ground and glass, at any Glass level, with or without
/// Reduce Transparency, and for light and dark covers in Album Art.
final class ContrastCheckTests: XCTestCase {
    private let covers: [RGBA?] = [nil, RGBA(1, 1, 1), RGBA(0, 0, 0), RGBA(hex: 0xc9b8a0), RGBA(hex: 0x30d158), RGBA(hex: 0xffd60a)]

    private func palettes() -> [(String, SchemePalette)] {
        var result: [(String, SchemePalette)] = []
        for scheme in AppearanceScheme.allCases {
            for cover in scheme == .albumArt ? covers : [nil] {
                for glass in stride(from: 0.0, through: 1.0, by: 0.25) {
                    for reduce in [false, true] {
                        let palette = SchemePalette.make(scheme, artwork: cover, glassLevel: glass, reduceTransparency: reduce)
                        result.append(("\(scheme.rawValue) cover=\(String(describing: cover)) glass=\(glass) reduce=\(reduce)", palette))
                    }
                }
            }
        }
        return result
    }

    private func contrast(_ colour: RGBA, on surface: RGBA) -> Double {
        colour.composited(over: surface).contrastRatio(with: surface)
    }

    func testTextAndStatusColoursReadableOnGroundAndGlass() {
        for (name, p) in palettes() {
            for (surfaceName, surface) in [("ground", p.background), ("glass", p.panelColour)] {
                XCTAssertGreaterThanOrEqual(contrast(p.text, on: surface), 7, "\(name) text on \(surfaceName)")
                XCTAssertGreaterThanOrEqual(contrast(p.secondaryText, on: surface), 4.5, "\(name) secondary on \(surfaceName)")
                for status in [p.status.confirmed, p.status.unconfirmed, p.status.detached, p.status.offline] {
                    XCTAssertGreaterThanOrEqual(contrast(status, on: surface), 4.5, "\(name) status on \(surfaceName)")
                }
            }
        }
    }

    func testMoreGlassNeverMeansLessFrost() {
        for scheme in AppearanceScheme.allCases {
            let low = SchemePalette.make(scheme, glassLevel: 0).glass.alpha
            let high = SchemePalette.make(scheme, glassLevel: 1).glass.alpha
            XCTAssertGreaterThanOrEqual(high, low, scheme.rawValue)
        }
    }
}
