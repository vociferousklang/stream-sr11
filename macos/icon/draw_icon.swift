// Draws Stream SR11's app icon: the seven-bar spectrum mark in docs/spectrum.svg.
// Run macos/icon/make_icon.sh to turn it into AppIcon.icns.
import AppKit

let size = 1024
let space = CGColorSpace(name: CGColorSpace.sRGB)!
let c = CGContext(data: nil, width: size, height: size,
                  bitsPerComponent: 8, bytesPerRow: 0,
                  space: space,
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!

func colour(_ hex: UInt32) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 255) / 255,
            green: CGFloat((hex >> 8) & 255) / 255,
            blue: CGFloat(hex & 255) / 255, alpha: 1)
}

// The original web mark is drawn in a 160-unit coordinate system.
// Adapt its 142-unit plate to the existing app's 824-unit plate,
// preserving all proportions and the transparent outer margin.
let scale: CGFloat = 824.0 / 142.0
c.translateBy(x: 512, y: 512)
c.scaleBy(x: scale, y: scale)
c.translateBy(x: -80, y: -80)

// The design is vertically symmetric, so Core Graphics' upward Y axis
// produces exactly the same geometry as the source SVG.
let plate = CGPath(roundedRect: CGRect(x: 9, y: 9, width: 142, height: 142),
                   cornerWidth: 33, cornerHeight: 33, transform: nil)
c.addPath(plate)
c.setFillColor(colour(0x151e2b))
c.setStrokeColor(colour(0x46566a))
c.setLineWidth(1)
c.drawPath(using: .fillStroke)

let heights: [CGFloat] = [22, 43, 65, 89, 65, 43, 22]
for (index, height) in heights.enumerated() {
    let rect = CGRect(x: 37 + CGFloat(index) * 13, y: 80 - height / 2,
                      width: 8, height: height)
    c.addPath(CGPath(roundedRect: rect, cornerWidth: 4, cornerHeight: 4,
                     transform: nil))
    c.setFillColor(colour(index == 3 ? 0xe3f0f5 : 0x80aebe))
    c.fillPath()
}

let png = NSBitmapImageRep(cgImage: c.makeImage()!).representation(using: .png,
                                                                 properties: [:])!
try png.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
