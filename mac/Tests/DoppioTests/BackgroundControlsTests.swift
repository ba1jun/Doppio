import AppKit
import XCTest

@testable import Doppio

final class BackgroundControlsTests: XCTestCase {
  private let window = Surface(
    app: "example.editor", pid: 55, id: 87, bounds: CGRect(x: 30, y: 40, width: 800, height: 600))
  private let rect = CGRect(x: 45, y: 54, width: 100, height: 35)

  private func button(
    role: String = "AXButton", subrole: String? = nil, enabled: Bool? = true,
    hidden: Bool = false, pressable: Bool = true, labels: [String] = ["Next"],
    bounds: CGRect? = nil
  ) -> BackgroundControls.Button {
    .init(
      role: role, subrole: subrole, enabled: enabled, hidden: hidden,
      pressable: pressable, labels: labels, bounds: bounds ?? rect)
  }

  func testOnlyDirectlyPressableRoutineButtonsInsideTheWindow() {
    XCTAssertEqual(button().label(in: window), "Next")
    for invalid in [
      button(role: "AXLink"), button(role: "AXTab"), button(role: "AXTextField"),
      button(subrole: "AXCloseButton"), button(subrole: "AXSecureTextField"),
      button(enabled: nil), button(enabled: false), button(hidden: true), button(pressable: false),
      button(bounds: .null), button(bounds: .zero), button(bounds: .infinite),
      button(bounds: rect.offsetBy(dx: -20, dy: 0)), button(bounds: rect.offsetBy(dx: 0, dy: 600)),
    ] { XCTAssertNil(invalid.label(in: window)) }
  }

  func testSensitiveSecondaryDescriptionCannotHideBehindASafeTitle() {
    for labels in [
      [], [""], ["Delete"], ["Run update"], ["Send"], ["Next", "Publish"],
      ["Next", "送信", "发送"], ["Next", "\u{200E}Send (⌘Enter)"], ["Play", "Capture"],
      ["Pause", "password"], ["Play", "Click\nhere"], ["Next", String(repeating: "x", count: 129)],
    ] { XCTAssertNil(button(labels: labels).label(in: window)) }
    let camera = Surface(app: "com.apple.PhotoBooth", pid: 21, id: 21, bounds: window.bounds)
    XCTAssertNil(button(labels: ["Play"]).label(in: camera))
  }

  func testWebPageMustBeEligibleAndCanvasStaysForegroundOnly() {
    XCTAssertTrue(BackgroundControls.permittedPage(URL(string: "https://example.org/watch")!))
    for url in [
      "https://excalidraw.com/", "https://example.org/checkout", "https://example.org/download",
      "chrome://settings", "file:///tmp/page", "http://example.org", "https://user@example.org/",
    ] { XCTAssertFalse(BackgroundControls.permittedPage(URL(string: url)!)) }
  }

  func testOpaqueButtonIdentityChangesWithWindowPageAndElement() {
    func key(
      window: String = "window-1", root: CFHashCode = 2, route: String = "first",
      element: CFHashCode = 3, label: String = "Play", bounds: CGRect? = nil
    ) -> String {
      BackgroundControls.identifier(
        window: window, root: root, page: URL(string: "https://example.org/#\(route)"),
        button: element, label: label, rect: bounds ?? rect)
    }
    let original = key()
    XCTAssertEqual(original, key())
    XCTAssertNotNil(original.range(of: "^[0-9a-f]{16}$", options: .regularExpression))
    for changed in [
      key(window: "window-2"), key(root: 4), key(route: "second"), key(element: 23),
      key(label: "Pause"), key(bounds: rect.offsetBy(dx: 1, dy: 0)),
    ] { XCTAssertNotEqual(original, changed) }
  }

  func testAmbiguousNamesOrIdentifiersAreExcluded() {
    XCTAssertEqual(
      BackgroundControls.uniqueIDs([
        ("a", "Next"), ("b", "next"), ("c", "Play"), ("c", "Pause"), ("d", "Previous"),
      ]), ["d"])
  }

  @MainActor func testSlowOrFutureLookupCannotPress() async {
    for offset in [-1.0, 1.0] {
      XCTAssertThrowsError(
        try BackgroundControls.pressOnce(
          checkedAt: ProcessInfo.processInfo.systemUptime + offset, valid: { true },
          perform: {
            XCTFail("A stale lookup cannot perform a press")
            return true
          }))
    }
  }

  @MainActor func testRevocationAndFailedAcknowledgementNeverReplay() async throws {
    var calls = 0
    XCTAssertThrowsError(
      try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime,
        valid: { false },
        perform: {
          calls += 1
          return true
        }))
    XCTAssertEqual(calls, 0)
    XCTAssertThrowsError(
      try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime,
        valid: { true },
        perform: {
          calls += 1
          return false
        }))
    XCTAssertEqual(calls, 1)
    let time = try BackgroundControls.pressOnce(
      checkedAt: ProcessInfo.processInfo.systemUptime, valid: { true }
    ) {
      calls += 1
      return true
    }
    XCTAssertGreaterThan(time, 0)
    XCTAssertEqual(calls, 2)
  }

  @MainActor func testCancellationBetweenLookupAndDispatch() async {
    let cancelled = Task { @MainActor in
      withUnsafeCurrentTask { $0?.cancel() }
      return try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime, valid: { true }
      ) {
        XCTFail("A cancelled lookup must not perform a press")
        return true
      }
    }
    do {
      _ = try await cancelled.value
      XCTFail("A cancelled lookup must not return a receipt")
    } catch {
      XCTAssertTrue(error is CancellationError)
    }
  }
}
