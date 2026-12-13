import CoreGraphics
import XCTest
@testable import StreamSR11Core

final class AppearanceTests: XCTestCase {
    func testDefaultSchemeIsAlbumArtWithSubtleGlass() {
        XCTAssertEqual(AppearanceScheme.default, .albumArt)
        let palette = SchemePalette.make(.default)
        XCTAssertTrue(palette.usesArtworkBackdrop)
        // Subtle: the canvas's glass alpha at the default level stays low.
        XCTAssertLessThan(palette.glass.alpha, 0.2)
    }

    func testAllFiveSchemesExist() {
        XCTAssertEqual(AppearanceScheme.allCases.map(\.displayName),
                       ["Album Art", "Neon Frost", "Graphite", "Valve", "Daylight"])
    }

    func testStatusColoursAreNotThemed() {
        for scheme in AppearanceScheme.allCases where scheme.isDark {
            XCTAssertEqual(SchemePalette.make(scheme).status, .dark, scheme.rawValue)
        }
        XCTAssertEqual(SchemePalette.make(.daylight).status, .light)
        // Album Art keeps the same status colours whatever the cover.
        XCTAssertEqual(SchemePalette.make(.albumArt, artwork: RGBA(1, 0.6, 0)).status, .dark)
    }

    func testDaylightStatusColoursKeepContrastOnLightGround() {
        let ground = RGBA(hex: 0xf2f0f5)
        let status = StatusPalette.light
        for colour in [status.confirmed, status.unconfirmed, status.detached, status.offline] {
            XCTAssertGreaterThanOrEqual(colour.contrastRatio(with: ground), 4.5)
        }
    }

    func testReduceTransparencyMakesGlassSolidAndRemovesGlows() {
        for scheme in AppearanceScheme.allCases {
            let palette = SchemePalette.make(scheme, glassLevel: 1, reduceTransparency: true)
            XCTAssertTrue(palette.reducesTransparency)
            XCTAssertEqual(palette.glass, palette.solid, scheme.rawValue)
            XCTAssertEqual(palette.glass.alpha, 1, scheme.rawValue)
            XCTAssertEqual(palette.glow1Opacity, 0)
            XCTAssertEqual(palette.glow2Opacity, 0)
            XCTAssertNil(palette.edgeGlow)
            XCTAssertFalse(palette.usesArtworkBackdrop)
        }
    }

    func testGlassLevelRaisesOpacityWithinBounds() {
        let clear = SchemePalette.make(.graphite, glassLevel: 0).glass.alpha
        let frosted = SchemePalette.make(.graphite, glassLevel: 1).glass.alpha
        XCTAssertLessThan(clear, frosted)
        XCTAssertEqual(SchemePalette.make(.graphite, glassLevel: 7).glass.alpha, frosted)
        XCTAssertEqual(SchemePalette.make(.graphite, glassLevel: -1).glass.alpha, clear)
    }

    func testAlbumArtTintKeepsWhiteTextReadableForAnyCover() {
        let covers = [RGBA(1, 1, 1), RGBA(1, 1, 0), RGBA(0.9, 0.9, 0.85), RGBA(0, 0, 0),
                      RGBA(0.2, 0.6, 1), RGBA(1, 0.2, 0.4)]
        for cover in covers {
            let palette = SchemePalette.make(.albumArt, artwork: cover)
            XCTAssertGreaterThanOrEqual(palette.background.contrastRatio(with: palette.text), 7)
        }
    }

    func testAlbumArtFollowsTheCover() {
        let red = SchemePalette.make(.albumArt, artwork: RGBA(0.8, 0.1, 0.1))
        let blue = SchemePalette.make(.albumArt, artwork: RGBA(0.1, 0.1, 0.8))
        XCTAssertNotEqual(red.background, blue.background)
        XCTAssertGreaterThan(red.background.red, red.background.blue)
        XCTAssertGreaterThan(blue.background.blue, blue.background.red)
    }

    func testArtworkAverageColour() throws {
        // Left half pure red, right half pure blue: average is half of each.
        let width = 8, height = 4
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        for y in 0..<height {
            for x in 0..<width {
                let i = (y * width + x) * 4
                if x < width / 2 { pixels[i] = 255 } else { pixels[i + 2] = 255 }
                pixels[i + 3] = 255
            }
        }
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        let context = try XCTUnwrap(CGContext(
            data: &pixels, width: width, height: height, bitsPerComponent: 8,
            bytesPerRow: width * 4, space: space,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        let image = try XCTUnwrap(context.makeImage())
        let average = try XCTUnwrap(ArtworkColour.average(of: image))
        XCTAssertEqual(average.red, 0.5, accuracy: 0.03)
        XCTAssertEqual(average.green, 0, accuracy: 0.03)
        XCTAssertEqual(average.blue, 0.5, accuracy: 0.03)
    }

    func testPanelsAreOpaqueAndReadableInEveryScheme() {
        for scheme in AppearanceScheme.allCases {
            for level in [0, SchemePalette.defaultGlassLevel, 1] {
                for reduce in [false, true] {
                    let palette = SchemePalette.make(scheme, glassLevel: level, reduceTransparency: reduce)
                    for ground in [palette.background, palette.panelColour, palette.highlight] {
                        XCTAssertEqual(ground.alpha, 1, scheme.rawValue)
                        XCTAssertGreaterThanOrEqual(
                            palette.text.contrastRatio(with: ground), 7, scheme.rawValue)
                    }
                }
            }
        }
    }

    /// The scheme once reached only the Listening Room, because every other
    /// page used the Mac's own window, card and accent colours.
    func testNoViewUsesFixedSystemColours() throws {
        let views = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Sources/StreamSR11")
        let files = try FileManager.default.contentsOfDirectory(at: views, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "swift" }
        XCTAssertFalse(files.isEmpty)
        for file in files {
            let source = try String(contentsOf: file, encoding: .utf8)
            for fixed in ["Color(nsColor:", "Color.accentColor", ".background(.bar)", "Color.secondary"] {
                XCTAssertFalse(source.contains(fixed), "\(file.lastPathComponent) uses \(fixed)")
            }
        }
    }

    func testFrostInAllSchemesRespectsAccessibility() {
        for scheme in AppearanceScheme.allCases {
            for reduce in [true, false] {
                let p = SchemePalette.make(scheme, reduceTransparency: reduce)
                if !reduce {
                    XCTAssertTrue(p.usesFrost)
                    XCTAssertLessThan(p.surfaceFill.alpha, 1)
                    XCTAssertLessThan(p.playingFill.alpha, 1)
                    if scheme == .neonFrost {
                        XCTAssertEqual(p.playingFill.blue, p.progressFill.blue)
                    }
                    XCTAssertGreaterThan(Set(p.frostStops.map(\.red)).count, 1)
                } else {
                    XCTAssertFalse(p.usesFrost)
                    XCTAssertEqual(p.surfaceFill, p.panelColour)
                    XCTAssertEqual(p.playingFill, p.highlight)
                }
            }
            XCTAssertLessThan(SchemePalette.make(scheme, glassLevel: 0).surfaceFill.alpha,
                              SchemePalette.make(scheme, glassLevel: 1).surfaceFill.alpha)
        }
    }

    func testFrostContrastAcrossGradientAndGlassLevels() {
        for scheme in AppearanceScheme.allCases {
            let covers: [RGBA?] = scheme == .albumArt
                ? [nil, RGBA(1, 1, 1), RGBA(0, 0, 0), RGBA(0, 1, 0), RGBA(1, 0, 0), RGBA(0, 0, 1)] : [nil]
            for cover in covers {
                for level in [0, SchemePalette.defaultGlassLevel, 1] {
                    let p = SchemePalette.make(scheme, artwork: cover, glassLevel: level)
                    for stop in p.frostStops {
                        let panel = p.surfaceFill.composited(over: stop)
                        let row = p.playingFill.composited(over: panel)
                        for surface in [stop, panel, row] {
                            XCTAssertGreaterThanOrEqual(p.text.contrastRatio(with: surface), 7, scheme.rawValue)
                            if scheme == .neonFrost {
                                XCTAssertGreaterThanOrEqual(p.accent.contrastRatio(with: surface), 4.5)
                            }
                            for ink in [p.secondaryText, p.status.confirmed, p.status.unconfirmed,
                                        p.status.detached, p.status.offline] {
                                let ratio = ink.composited(over: surface).contrastRatio(with: surface)
                                XCTAssertGreaterThanOrEqual(ratio, 4.5, "\(scheme) \(ink) on \(surface)")
                            }
                        }
                    }
                }
            }
        }
    }

    func testStoredSchemeNamesRoundTrip() {
        for scheme in AppearanceScheme.allCases {
            XCTAssertEqual(AppearanceScheme(rawValue: scheme.rawValue), scheme)
        }
        XCTAssertNil(AppearanceScheme(rawValue: "unknown"))
    }
}
