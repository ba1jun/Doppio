import CoreGraphics
import Foundation
import ImageIO

/// Locate Premiere's focused panel on the exact frame already shared with the
/// controller. No screen reads, fixed panel position or project-specific pixels.
/// A targeted track header inside the border distinguishes the Timeline from
/// panels like Project which have their own, quite different Delete command.
enum PremierePanel {
  static func timeline(_ data: Data) -> Bool {
    guard data.count <= 2_000_000,
      let source = CGImageSourceCreateWithData(data as CFData, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
      image.width <= 1536, image.height <= 1536
    else { return false }
    let w = image.width
    let h = image.height
    var bytes = [UInt8](repeating: 0, count: w * h * 4)
    return bytes.withUnsafeMutableBytes { raw in
      guard
        let context = CGContext(
          data: raw.baseAddress, width: w, height: h,
          bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            | CGBitmapInfo.byteOrder32Big.rawValue)
      else { return false }
      context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
      return timeline(UnsafeBufferPointer(raw.bindMemory(to: UInt8.self)), width: w, height: h)
    }
  }

  static func timeline(_ bytes: UnsafeBufferPointer<UInt8>, width w: Int, height h: Int) -> Bool {
    guard (240...1536).contains(w), (140...1536).contains(h), bytes.count == w * h * 4
    else { return false }
    // JPEG chroma subsampling spreads the thin focus line over several pixels.
    // Look for two long edges with the same endpoints and connected sides.
    func blue(_ x: Int, _ y: Int) -> Bool {
      let offset = (y * w + x) * 4
      let r = Int(bytes[offset])
      let g = Int(bytes[offset + 1])
      let b = Int(bytes[offset + 2])
      return b > 52 && b - r >= 20 && g > r + 3 && b > g + 7
    }
    func side(_ x: Int, _ top: Int, _ end: Int) -> Bool {
      let columns = max(0, x - 6)...min(w - 1, x + 6)
      var count = 0
      for y in stride(from: top, to: end, by: 3) {
        if columns.contains(where: { blue($0, y) }) { count += 1 }
      }
      return count * 4 >= end - top
    }
    func trackHeader(_ x0: Int, _ x1: Int, _ top: Int, _ bottom: Int) -> Bool {
      // Require a filled blue target control, away from the outer line.
      for x in stride(from: x0 + 8, to: (x0 + x1) / 2, by: 3) {
        var length = 0
        for y in (top + 5)..<(bottom - 5) {
          let offset = (y * w + x) * 4
          let r = Int(bytes[offset])
          let g = Int(bytes[offset + 1])
          let b = Int(bytes[offset + 2])
          if b > 120 && b - r > 80 && b - g > 42 && g > r && blue(x + 3, y) {
            length += 1
            if length >= 8 { return true }
          } else {
            length = 0
          }
        }
      }
      return false
    }
    var lines = [(left: Int, right: Int, top: Int)]()
    for y in 0..<h {
      var start = 0
      var last = -10
      for x in 0..<w where blue(x, y) {
        if x - last > 5 { start = x }
        last = x
        guard x - start >= max(120, w / 7), x == w - 1 || !blue(x + 1, y),
          y == 0 || y == h - 1 || !blue((start + x) / 2, max(0, y - 4))
            || !blue((start + x) / 2, min(h - 1, y + 4))
        else { continue }
        for line in lines.reversed()
        where y - line.top >= 65 && abs(line.left - start) <= 8 && abs(line.right - x) <= 8 {
          if side(start, line.top, y), side(x, line.top, y), trackHeader(start, x, line.top, y) {
            return true
          }
        }
        if lines.count < 192 { lines.append((start, x, y)) }
      }
    }
    return false
  }
}
