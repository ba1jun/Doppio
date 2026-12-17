import SwiftUI
import XCTest

@testable import Doppio

@MainActor final class MarksTests: XCTestCase {
  private let caption = "doppio-caption"

  /// Measure the shipping view in an offscreen RGBA render. Ignore its soft shadow.
  private func render(
    _ item: [String: Any], width: Int = 1120, height: Int = 560,
    avoiding: CGRect? = nil
  ) throws -> (bounds: CGRect, light: Int, dark: Int, solid: Int, peak: UInt8) {
    let view = Marks(items: [item], avoiding: avoiding)
      .frame(width: CGFloat(width), height: CGFloat(height))
    let bitmap = try XCTUnwrap(
      CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8,
        bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    bitmap.clear(CGRect(x: 0, y: 0, width: width, height: height))
    ImageRenderer(content: view).render { _, draw in draw(bitmap) }
    let pixels = try XCTUnwrap(bitmap.data?.assumingMemoryBound(to: UInt8.self))
    var bounds = CGRect.null
    var light = 0
    var dark = 0
    var solid = 0
    var peak: UInt8 = 0
    for y in 0..<height {
      for x in 0..<width {
        let index = (y * width + x) * 4
        let alpha = pixels[index + 3]
        peak = max(peak, alpha)
        if alpha < 128 { continue }
        bounds = bounds.union(CGRect(x: x, y: y, width: 1, height: 1))
        if pixels[index] > 190 { light += 1 }
        if pixels[index] < 45 { dark += 1 }
        if alpha > 226 { solid += 1 }
      }
    }
    return (bounds, light, dark, solid, peak)
  }

  func testShortCaptionFitsTextAndUsesDefaultPosition() throws {
    let item: [String: Any] = ["id": caption, "text": "A moment later"]
    let frame = try render(item).bounds
    XCTAssertGreaterThan(frame.width, 170)
    XCTAssertLessThan(frame.width, 350)
    XCTAssertEqual(frame.midX, 560, accuracy: 1)
    XCTAssertEqual(frame.midY, 448, accuracy: 1)
    let large = try render(item.merging(["size": 48]) { _, new in new }).bounds
    XCTAssertGreaterThan(large.height, 1.3 * frame.height)
    XCTAssertGreaterThan(large.width, 1.3 * frame.width)
  }

  func testBilingualWrappingAndEdgeClamping() throws {
    for text in [
      "The train arrives in a few minutes. Please stay behind the yellow line.",
      "列车即将到站，请站在黄色安全线以内，注意脚下安全。",
    ] {
      for coordinate in [0.0, 1.0] {
        let frame = try render(
          [
            "id": caption, "text": text, "size": 48,
            "x": coordinate, "y": coordinate,
          ], width: 620, height: 320
        ).bounds
        XCTAssertGreaterThan(frame.height, 100)
        XCTAssertGreaterThanOrEqual(frame.minX, 32)
        XCTAssertGreaterThanOrEqual(frame.minY, 12)
        XCTAssertLessThanOrEqual(frame.maxX, 588)
        XCTAssertLessThanOrEqual(frame.maxY, 308)
        if coordinate == 0 {
          XCTAssertEqual(frame.minY, 14, accuracy: 1)
        } else {
          XCTAssertEqual(frame.maxY, 306, accuracy: 1)
        }
      }
    }
  }

  func testCaptionContrastAndTransparency() throws {
    let lightText = try render(["id": caption, "text": "Hello", "color": "white"])
    let darkText = try render(["id": caption, "text": "Hello", "color": "black"])
    XCTAssertGreaterThan(lightText.dark, 3 * lightText.light)
    XCTAssertGreaterThan(darkText.light, 3 * darkText.dark)
    XCTAssertGreaterThan(
      CGFloat(lightText.solid), lightText.bounds.width * lightText.bounds.height * 0.89)
  }

  func testEmptyAndOrdinaryMarks() throws {
    let empty = try render(["id": caption, "text": " \n "]).bounds
    XCTAssertTrue(empty.isNull, String(describing: empty))
    let ordinary = try render(["id": "city", "text": "London", "color": "red"])
    XCTAssertEqual(ordinary.bounds.midY, 280, accuracy: 1)
    XCTAssertGreaterThan(ordinary.light, 0)
  }

  func testIndependentOpacityAndBackground() throws {
    var item: [String: Any] = ["id": caption, "text": "透明背景", "background_opacity": 0.0]
    let words = try render(item)
    XCTAssertEqual(words.peak, 255)
    XCTAssertLessThan(words.dark, words.light / 4)
    item["opacity"] = 0.4
    let faded = try render(item)
    XCTAssertEqual(Double(faded.peak), 102, accuracy: 2)
    let accessible = CaptionDisplay.alpha(item, solid: true)
    XCTAssertEqual(accessible.whole, 1)
    XCTAssertEqual(accessible.background, 1)
    for invalid in [Double.nan, -0.1, 100.0, Double.infinity] {
      item["opacity"] = invalid
      XCTAssertEqual(CaptionDisplay.fraction(item, "opacity", fallback: 1), 1)
    }
  }

  func testDisplaySelectionAndPanelClearance() throws {
    let left = CGRect(x: -1440, y: 0, width: 1440, height: 900)
    let main = CGRect(x: 0, y: 0, width: 1920, height: 1080)
    let target = CGRect(x: -650, y: 10, width: 680, height: 420)
    XCTAssertEqual(CaptionDisplay.frame(for: target, displays: [left, main], fallback: main), left)
    XCTAssertEqual(CaptionDisplay.frame(for: nil, displays: [left, main], fallback: main), main)
    let bar = CGRect(x: 420, y: 0, width: 280, height: 70)
    var item: [String: Any] = ["id": caption, "text": "Near the top", "x": 0.5, "y": 0.0]
    XCTAssertGreaterThanOrEqual(try render(item, avoiding: bar).bounds.minY, bar.maxY + 9)
    item["x"] = 0.0
    let frame = try render(item, avoiding: bar).bounds
    XCTAssertLessThan(frame.maxX, bar.minX)
    XCTAssertLessThan(frame.minY, bar.maxY)
  }
}
