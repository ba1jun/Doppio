import AppKit
import SwiftUI
import XCTest

@testable import Doppio

@MainActor final class AnnotationTests: XCTestCase {
  private let viewport = CGSize(width: 800, height: 628)

  private func render(_ items: [Message]) throws -> CGContext {
    let bitmap = try XCTUnwrap(
      CGContext(
        data: nil, width: 800, height: 628, bitsPerComponent: 8, bytesPerRow: 3200,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    bitmap.clear(CGRect(origin: .zero, size: viewport))
    let view = Marks(items: items).frame(width: viewport.width, height: viewport.height)
    ImageRenderer(content: view).render { _, draw in draw(bitmap) }
    return bitmap
  }

  private func pixel(_ bitmap: CGContext, _ x: Int, _ y: Int) -> [UInt8] {
    let start = bitmap.data!.assumingMemoryBound(to: UInt8.self) + y * bitmap.bytesPerRow + x * 4
    return Array(UnsafeBufferPointer(start: start, count: 4))
  }

  func testRingKeepsControlVisibleAndCalloutInsideWindow() throws {
    // Constrain the layout at each edge, including the measured corner of a small editor.
    for (x, y) in [(750, 613), (47, 16), (125, 311), (780, 26)] {
      let ring: Message = [
        "shape": "ring", "id": "point", "size": 14, "color": "#00ff00",
        "x": Double(x) / 800, "y": Double(y) / 628, "text": "Add a mask", "background": "#ff0000",
        "background_opacity": 1.0,
      ]
      let b = try render([ring])
      let center = pixel(b, x, y)
      XCTAssertEqual(center[3], 0)
      XCTAssertGreaterThan(pixel(b, x - 14, y)[1], 230)
      XCTAssertGreaterThan(pixel(b, x + 14, y)[1], 230)
      // Labels can be above, below or beside a corner. Find the actual red plate.
      var plate = CGRect.null
      let bytes = try XCTUnwrap(b.data?.assumingMemoryBound(to: UInt8.self))
      for row in 0..<b.height {
        for column in 0..<b.width {
          let i = b.bytesPerRow * row + column * 4
          if bytes[i] > 230 && bytes[i + 1] < 20 && bytes[i + 2] < 20 {
            plate = plate.union(CGRect(x: column, y: row, width: 1, height: 1))
          }
        }
      }
      XCTAssertGreaterThan(plate.width, 70)
      XCTAssertTrue(CGRect(origin: .zero, size: viewport).insetBy(dx: 12, dy: 12).contains(plate))
      XCTAssertFalse(plate.intersects(CGRect(x: x - 16, y: y - 16, width: 32, height: 32)))
    }
  }

  func testArrowFollowsTheMeasuredLabelEdge() throws {
    let arrow: Message = [
      "shape": "arrow", "id": "a", "target": "t", "x": 0.0, "y": 0.5, "color": "#00ffff",
    ]
    func tip(_ text: String) throws -> Int {
      let label: Message = [
        "shape": "label", "id": "t", "x": 0.5, "y": 0.5, "text": text, "background": "#ff0000",
      ]
      let b = try render([arrow, label])
      let last = try XCTUnwrap(
        (0..<400).last(where: { pixel(b, $0, 314)[2] > 235 && pixel(b, $0, 314)[0] < 15 }))
      let edge = try XCTUnwrap(
        (0..<400).first(where: { pixel(b, $0, 314)[0] > 210 && pixel(b, $0, 314)[1] < 25 }))
      XCTAssertEqual(Double(edge - last), 7, accuracy: 3)
      return last
    }
    let short = try tip("Tea")
    XCTAssertLessThan(try tip("Doppio Espresso"), short - 45)
    XCTAssertNil(LabelAnchors.attach(arrow, to: .zero, viewport: viewport))
    XCTAssertEqual(pixel(try render([arrow]), 8, 314)[3], 0)
  }

  func testReadoutPreservesGeometryWithoutPrivateText() {
    let item: Message = [
      "shape": "ring", "color": "red", "background": "navy", "x": 0.9375, "y": 0.976,
      "text": "private",
    ]
    let note = OverlayReadout.describe([item])
    XCTAssertTrue(note.contains("Ring"))
    XCTAssertTrue(note.contains("red on navy"))
    XCTAssertTrue(note.contains("97.6%"))
    XCTAssertFalse(note.contains("private"))
  }

  func testStrokeLocationsAndHollowBox() throws {
    let point: Message = ["id": "guide", "x": 0.25, "y": 0.25, "stroke": 4, "color": "#00ffff"]
    let end: Message = ["x": 0.75, "y": 0.75]
    for kind in ["arrow", "box", "line"] {
      let item = point.merging(["shape": kind, "end": end]) { _, n in n }
      let b = try render([item])
      if kind == "box" {
        XCTAssertEqual(pixel(b, 400, 314)[3], 0)
        XCTAssertGreaterThan(pixel(b, 200, 314)[2], 220)
      } else {
        XCTAssertGreaterThan(pixel(b, 400, 314)[2], 220)
        XCTAssertGreaterThan(pixel(b, 600, 471)[2], 220)
      }
    }
    let path = point.merging(["shape": "path", "points": [["x": 0.75, "y": 0.25], end]]) { _, n in n
    }
    let b = try render([path])
    XCTAssertGreaterThan(pixel(b, 400, 157)[2], 220)
    XCTAssertGreaterThan(pixel(b, 600, 314)[2], 220)
    XCTAssertEqual(pixel(b, 400, 314)[3], 0)
    XCTAssertNil(
      AnnotationGlyph(
        ["shape": "path", "x": 0.3, "y": 0.3, "points": [["x": 2, "y": 0]]], viewport: viewport))
    XCTAssertNil(AnnotationGlyph(["shape": "ring", "x": Double.nan, "y": 0.1], viewport: viewport))
  }

  func testTextAndBackgroundAreIndependentInBothPanels() throws {
    for id in ["doppio-caption", "label"] {
      for (ink, bg, inkChannel, bgChannel) in [
        ("#00ff00", "#0000ff", 1, 2), ("#ff0000", "#0000ff", 0, 2), ("#ff0000", "#00ff00", 0, 1),
      ] {
        let item: Message = [
          "id": id, "text": "DOPPIO", "x": 0.5, "y": 0.5, "size": 36,
          "color": ink, "background": bg, "background_opacity": 1.0,
        ]
        let b = try render([item])
        var counts = [0, 0, 0]
        for y in 274..<354 {
          for x in 290..<510 {
            let rgba = pixel(b, x, y)
            for index in 0...2
            where rgba[index] > 240 && rgba[(index + 1) % 3] < 15 && rgba[(index + 2) % 3] < 15 {
              counts[index] += 1
            }
          }
        }
        XCTAssertGreaterThan(counts[inkChannel], 350)
        XCTAssertGreaterThan(counts[bgChannel], 4000)
        XCTAssertEqual(counts[3 - inkChannel - bgChannel], 0)
      }
    }
    XCTAssertNil(MarkInk.rgb("#ABC"))
    XCTAssertNil(MarkInk.rgb("#-12345"))
    XCTAssertNil(MarkInk.rgb("00ff00"))
    XCTAssertEqual(MarkInk.rgb("#FfEE00"), 0xFFEE00)
  }
}
