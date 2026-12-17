import AppKit
import XCTest

@testable import Doppio

final class BrowserFieldsTests: XCTestCase {
  @MainActor func testNamedFieldWaitsOnlyForTheIdenticalReviewedView() async throws {
    let surface = Surface(app: Chrome.bundle, pid: 25, id: 4, bounds: .zero)
    let original = Snapshot(surface: surface, digest: Data([1]), time: 0, seq: 5)
    let changed = Snapshot(surface: surface, digest: Data([2]), time: 1, seq: 6)
    let restored = Snapshot(surface: surface, digest: Data([1]), time: 2, seq: 7)
    var calls = 0
    try await FieldWriter.awaitReview(
      original,
      current: {
        calls += 1
        return calls == 1 ? changed : restored
      }, valid: { true })
    XCTAssertEqual(calls, 2)
    var hidden = restored
    hidden.foreground = false
    let other = Surface(app: Chrome.bundle, pid: 25, id: 5, bounds: .zero)
    for view in [hidden, changed, Snapshot(surface: other, digest: Data([1]), time: 3, seq: 8)] {
      do {
        try await FieldWriter.awaitReview(
          original, current: { view }, valid: { true }, timeout: .zero)
        XCTFail("Expected changed evidence to be rejected.")
      } catch is Failure {}
    }
    do {
      try await FieldWriter.awaitReview(original, current: { restored }, valid: { false })
      XCTFail("Revoked authority cannot recover.")
    } catch is Failure {}
  }

  @MainActor func testNamedFieldWaitIsInterruptible() async throws {
    let surface = Surface(app: Chrome.bundle, pid: 25, id: 4, bounds: .zero)
    let original = Snapshot(surface: surface, digest: Data([1]), time: 0, seq: 5)
    let changed = Snapshot(surface: surface, digest: Data([2]), time: 1, seq: 6)
    let task = Task { @MainActor in
      try await FieldWriter.awaitReview(original, current: { changed }, valid: { true })
    }
    task.cancel()
    do {
      try await task.value
      XCTFail("Cancellation must abort the wait.")
    } catch is CancellationError {}
  }

  func testAdjacentRowsStayOnTheSameWindowAndOnlySeedDiscovery() {
    let window = CGRect(x: -1200, y: 44, width: 900, height: 620)
    let control = CGRect(x: -1020, y: 96, width: 300, height: 32)
    let points = BrowserFields.neighbors(of: control, in: window)
    XCTAssertFalse(points.isEmpty)
    XCTAssertLessThanOrEqual(points.count, 6)
    XCTAssertTrue(points.allSatisfy { window.contains($0) && !control.contains($0) })
    XCTAssertTrue(BrowserFields.neighbors(of: .zero, in: window).isEmpty)
  }

  func testEditableAutocompleteRequiresZeroLengthAndARealCaret() {
    func combo(_ caret: Int?, empty: Bool = true, safe: Bool = true, web: Bool = true) -> String? {
      FieldWriter.role(
        native: "AXComboBox", empty: empty, focused: false,
        browser: web, safePage: safe, comboCaret: caret)
    }
    XCTAssertEqual(combo(0), "AXEmptyField")
    XCTAssertNil(combo(nil))
    XCTAssertNil(combo(4))
    XCTAssertNil(combo(0, empty: false))
    XCTAssertNil(combo(0, safe: false))
    XCTAssertNil(combo(0, web: false))
  }

  func testPaddedFieldsBesideAnEditorAreDiscoverable() {
    let window = CGRect(x: 20, y: 60, width: 1200, height: 850)
    let editor = CGRect(x: 612, y: 400, width: 520, height: 325)
    let probes = BrowserFields.neighbors(of: editor, in: window)
    for top in [361, 325] {
      let input = CGRect(x: 612, y: top, width: 520, height: 19)
      XCTAssertTrue(probes.contains(where: input.contains))
    }
  }

  func testOnlyAnEligibleTextAreaOffersInsertionWhenLengthIsUnknown() {
    func classify(
      _ role: String = "AXTextArea", empty: Bool = false, focused: Bool = false,
      browser: Bool = true, safe: Bool = true
    ) -> String? {
      FieldWriter.role(
        native: role, empty: empty, focused: focused, browser: browser, safePage: safe)
    }
    XCTAssertEqual(classify(), "AXInsertField")
    XCTAssertEqual(classify(empty: true), "AXEmptyField")
    XCTAssertEqual(classify("AXTextField", empty: true), "AXEmptyField")
    XCTAssertEqual(classify("AXTextField", focused: true), "AXFocusedField")
    XCTAssertNil(classify("AXComboBox", empty: true))
    XCTAssertNil(classify("AXButton"))
    XCTAssertNil(classify(safe: false))
    XCTAssertNil(classify(browser: false))
  }

  func testSingleInsertionNeverOverwritesOrSubmits() throws {
    let input: Message = ["op": "insert", "id": "a000000000000002", "text": "Plain text"]
    let entries = try FieldWriter.parse(input)
    XCTAssertEqual(entries.count, 1)
    XCTAssertEqual(entries.first?.requiredRole, "AXInsertField")
    for extra: Message in [
      ["id": "bad"], ["text": "\r"], ["text": "one\ntwo"], ["text": "x\ty"],
      ["overwrite": true], ["send": true], ["fields": []],
      ["text": String(repeating: "a", count: 1001)],
    ] {
      XCTAssertThrowsError(try FieldWriter.parse(input.merging(extra) { _, v in v }))
    }
    XCTAssertNil(RoutineInput.caret(CFRange(location: 0, length: 1)))
    XCTAssertNil(RoutineInput.caret(CFRange(location: -1, length: 0)))
    XCTAssertEqual(RoutineInput.caret(CFRange(location: 3, length: 0)), 3)
  }

  func testReadbackChecksTheDeltaInUTF16AndTheInsertionPoint() {
    let n = "Hi 小猫🐈".utf16.count
    XCTAssertTrue(
      FieldWriter.confirmed(length: n, caret: n, priorLength: 0, priorCaret: 0, units: n))
    XCTAssertTrue(
      FieldWriter.confirmed(length: 9 + n, caret: 5 + n, priorLength: 9, priorCaret: 5, units: n))
    XCTAssertTrue(
      FieldWriter.confirmed(length: nil, caret: n, priorLength: nil, priorCaret: 0, units: n))
    XCTAssertFalse(
      FieldWriter.confirmed(length: n - 1, caret: n, priorLength: 0, priorCaret: 0, units: n))
    XCTAssertFalse(
      FieldWriter.confirmed(length: n, caret: nil, priorLength: 0, priorCaret: 0, units: n))
    XCTAssertFalse(
      FieldWriter.confirmed(length: n, caret: 0, priorLength: 0, priorCaret: 0, units: n))
  }

  func testSamplesRespectOffsetWindowsAndReceiptsDoNotClaimUnconfirmedFocus() {
    let frame = CGRect(x: -1700, y: 130, width: 1000, height: 540)
    let points = BrowserFields.probes(frame)
    XCTAssertEqual(points.count, 20)
    XCTAssertTrue(points.allSatisfy { frame.contains($0) })
    var receipt = InputReceipt(id: "a", result: "ok", info: "", postedAtNS: 11)
    XCTAssertNil(receipt.message(epoch: 1)["focus_verified"])
    receipt.focusVerified = true
    XCTAssertEqual(receipt.message(epoch: 1)["focus_verified"] as? Bool, true)
    let refused = InputReceipt(
      id: "a", result: "denied", info: "", postedAtNS: 11, focusVerified: true)
    XCTAssertNil(refused.message(epoch: 1)["focus_verified"])
  }
}
