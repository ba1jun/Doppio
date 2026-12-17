import XCTest

@testable import Doppio

final class BarAnchorTests: XCTestCase {
  func testExpandingAndFoldingKeepTheChosenDisplayAnchor() {
    let display = CGRect(x: -1850, y: 40, width: 1775, height: 1000)
    for anchor in BarAnchor.allCases {
      for width: CGFloat in [262, 77, 368, 170, 260, 370, 77] {
        let x = anchor.left(in: display, width: width)
        let frame = CGRect(x: x, y: 800, width: width, height: 100)
        XCTAssertTrue(display.contains(frame))
        XCTAssertEqual(BarAnchor.nearest(to: frame.offsetBy(dx: 12, dy: 0), in: display), anchor)
        switch anchor {
        case .left: XCTAssertEqual(frame.minX, display.minX)
        case .center: XCTAssertEqual(frame.midX, display.midX)
        case .right: XCTAssertEqual(frame.maxX, display.maxX)
        }
      }
    }
  }
}
