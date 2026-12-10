// Draws Stream SR11's app icon: a record with a tonearm resting on it.
// Run macos/icon/make_icon.sh to turn it into AppIcon.icns.
import AppKit

let size = 1024
let space = CGColorSpace(name: CGColorSpace.sRGB)!
let c = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
                  space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!

func colour(_ hex: UInt32, _ alpha: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255,
            blue: CGFloat(hex & 255) / 255, alpha: alpha)
}
func circle(_ x: CGFloat, _ y: CGFloat, _ r: CGFloat) -> CGRect {
    CGRect(x: x - r, y: y - r, width: 2 * r, height: 2 * r)
}

// Apple's icon grid: an 824-point rounded square, centred.
let plate = CGPath(roundedRect: CGRect(x: 100, y: 100, width: 824, height: 824),
                   cornerWidth: 186, cornerHeight: 186, transform: nil)
c.saveGState()
c.setShadow(offset: CGSize(width: 0, height: -12), blur: 24, color: colour(0x000000, 0.35))
c.addPath(plate); c.setFillColor(colour(0x3a2f63)); c.fillPath()
c.restoreGState()
c.saveGState()
c.addPath(plate); c.clip()
c.drawLinearGradient(
    CGGradient(colorsSpace: space, colors: [colour(0x7a64c8), colour(0x2c2350)] as CFArray, locations: nil)!,
    start: CGPoint(x: 300, y: 924), end: CGPoint(x: 724, y: 100), options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])

// The record.
let (x, y): (CGFloat, CGFloat) = (470, 480)
c.setShadow(offset: CGSize(width: 0, height: -10), blur: 30, color: colour(0x000000, 0.5))
c.setFillColor(colour(0x15131c)); c.fillEllipse(in: circle(x, y, 318))
c.setShadow(offset: .zero, blur: 0, color: nil)
c.setLineWidth(4)
for r in stride(from: CGFloat(150), through: 300, by: 25) {
    c.setStrokeColor(colour(0xffffff, 0.09)); c.strokeEllipse(in: circle(x, y, r))
}
// Light on the grooves.
for start in [CGFloat.pi * 0.62, CGFloat.pi * 1.62] {
    c.move(to: CGPoint(x: x, y: y))
    c.addArc(center: CGPoint(x: x, y: y), radius: 306, startAngle: start, endAngle: start + 0.42, clockwise: false)
    c.closePath(); c.setFillColor(colour(0xffffff, 0.08)); c.fillPath()
}
c.setFillColor(colour(0xf2a65a)); c.fillEllipse(in: circle(x, y, 112))
c.setFillColor(colour(0x15131c)); c.fillEllipse(in: circle(x, y, 17))

// The tonearm, from its pivot at the top right to the needle.
c.setShadow(offset: CGSize(width: -6, height: -14), blur: 16, color: colour(0x000000, 0.55))
c.setLineCap(.round); c.setLineJoin(.round)
c.setStrokeColor(colour(0xf4f1fb)); c.setLineWidth(30)
c.move(to: CGPoint(x: 800, y: 790)); c.addLine(to: CGPoint(x: 772, y: 430))
c.addLine(to: CGPoint(x: 668, y: 322)); c.strokePath()
c.setLineWidth(62); c.setStrokeColor(colour(0xf2a65a))
c.move(to: CGPoint(x: 682, y: 336)); c.addLine(to: CGPoint(x: 644, y: 297)); c.strokePath()
c.setFillColor(colour(0xf4f1fb)); c.fillEllipse(in: circle(800, 790, 66))
c.setShadow(offset: .zero, blur: 0, color: nil)
c.setFillColor(colour(0x4a3d7d)); c.fillEllipse(in: circle(800, 790, 28))
c.restoreGState()

let png = NSBitmapImageRep(cgImage: c.makeImage()!).representation(using: .png, properties: [:])!
try png.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
