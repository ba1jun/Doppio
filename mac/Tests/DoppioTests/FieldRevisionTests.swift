import AppKit
import CryptoKit
import XCTest

@testable import Doppio

@MainActor private final class IsolatedRevisionEditor: RevisionEditor {
  var value: String
  var selection: NSRange?
  var length: Int? { value.utf16.count }
  var currentOwner = true
  var selections = [NSRange]()
  var checks = [NSRange]()
  var writes = 0
  var onSelect: (() -> Void)?
  var acknowledge = true
  var committedText: String?

  init(_ text: String) {
    value = text
    selection = NSRange(location: text.utf16.count, length: 0)
  }

  func current() -> Bool { currentOwner }

  func matches(_ range: NSRange, _ literal: String) -> Bool {
    checks.append(range)
    return NSMaxRange(range) <= value.utf16.count
      && (value as NSString).substring(with: range).utf8.elementsEqual(literal.utf8)
  }

  func select(_ range: NSRange) -> Bool {
    selection = range
    selections.append(range)
    onSelect?()
    return true
  }

  func replaceSelection(_ literal: String) -> Bool {
    writes += 1
    guard let range = selection, range.length > 0 else { return false }
    let replacement = committedText ?? literal
    value = (value as NSString).replacingCharacters(in: range, with: replacement)
    selection = NSRange(location: range.location + replacement.utf16.count, length: 0)
    return acknowledge
  }
}

final class FieldRevisionTests: XCTestCase {
  private let input: Message = [
    "op": "revise", "id": "0123456789abcdef", "before": "River 🌳", "after": "山谷",
  ]

  func testStrictSingleLineAndExplicitReview() throws {
    let action = try FieldRevision(input)
    XCTAssertEqual(action.after, "山谷")
    let field = RoutineInput.Target(
      role: "AXTextArea", label: "Notes", editable: true, emptySelection: true)
    XCTAssertFalse(RoutineInput.allows(input, app: Chrome.bundle, target: field))
    XCTAssertNoThrow(try FieldRevision(input.merging(["after": ""]) { _, v in v }))
    for extra: Message in [
      ["id": "a"], ["id": "0123456789ABCDEF"], ["id": "0123456789abcdef\n"],
      ["op": "insert"], ["before": ""], ["after": 0], ["before": "x\ty"], ["after": "x\ny"],
      ["after": "River 🌳"], ["after": String(repeating: "a", count: 1001)],
      ["before": String(repeating: "a", count: 1001)], ["click": true], ["selection": true],
      ["send": true], ["routine": true],
    ] {
      XCTAssertThrowsError(try FieldRevision(input.merging(extra) { _, v in v }))
    }
  }

  func testCapabilityOnlyWithControl() {
    for control in [true, false] {
      let data = ClientMessage.start(
        epoch: 1, mic: false, voice: false, control: control, proactive: false,
        assisted: false, pace: "normal", effort: "default", instructions: "", apps: ["chrome"])
      XCTAssertEqual(data["revision"] as? Bool, control ? true : nil)
    }
  }

  func testBoundedExactReadbackEvenWhenPlaceholderBrokeLengthDelta() throws {
    let span = try XCTUnwrap(FieldRevision.Span(start: 4, text: "River 🌳"))
    XCTAssertEqual(span.range, NSRange(location: 4, length: 8))
    XCTAssertFalse(
      FieldWriter.confirmed(length: 12, caret: 12, priorLength: 5, priorCaret: 4, units: 8))
    XCTAssertTrue(span.confirmed(caret: 12, observed: "River 🌳"))
    XCTAssertFalse(span.confirmed(caret: 11, observed: "River 🌳"))
    XCTAssertFalse(span.confirmed(caret: 12, observed: "river 🌳"))
    XCTAssertFalse(span.confirmed(caret: 12, observed: nil))
    XCTAssertNil(FieldRevision.Span(start: -1, text: "x"))
    XCTAssertNil(FieldRevision.Span(start: Int.max, text: "x"))
    XCTAssertNil(FieldRevision.Span(start: 0, text: ""))
    let ordered = try XCTUnwrap(FieldRevision.Span(start: 0, text: "q\u{307}\u{323}"))
    XCTAssertFalse(ordered.matches("q\u{323}\u{307}"))
  }

  func testProofBindsWholePriorInsertionSurfaceFieldAndExpiry() throws {
    let owner = AXUIElementCreateApplication(0)
    let control = Control(
      id: "0123456789abcdef", role: "AXInsertField", title: "Notes", point: .zero, element: owner)
    let surface = Surface(app: Chrome.bundle, pid: 0, id: 6, bounds: .zero)
    let proof = FieldRevision.Proof(
      span: try XCTUnwrap(FieldRevision.Span(start: 4, text: "River 🌳")),
      field: control, surface: surface, page: owner, location: SHA256.hash(data: Data()),
      expires: 42)
    let request = try FieldRevision(input)
    XCTAssertTrue(proof.accepts(request, target: surface, now: 41))
    XCTAssertFalse(proof.accepts(request, target: surface, now: 42))
    let another = Surface(app: Chrome.bundle, pid: 0, id: 8, bounds: .zero)
    XCTAssertFalse(proof.accepts(request, target: another, now: 41))
    for bad in [["id": "fedcba9876543210"], ["before": "🌳"], ["before": "river 🌳"]] {
      let different = try FieldRevision(input.merging(bad) { _, v in v })
      XCTAssertFalse(proof.accepts(different, target: surface, now: 41))
    }
  }

  func testOwnershipExpiresAndCannotBeRecoveredAfterConsumptionOrFocusLoss() throws {
    let owner = AXUIElementCreateApplication(0)
    let surface = Surface(app: Chrome.bundle, pid: 0, id: 2, bounds: .zero)
    let proof = FieldRevision.Proof(
      span: try XCTUnwrap(FieldRevision.Span(start: 0, text: "Blue")),
      field: Control(
        id: "0123456789abcdef", role: "AXInsertField", title: "Details", point: .zero,
        element: owner),
      surface: surface, page: owner, location: SHA256.hash(data: Data()), expires: 60)
    func frame(_ front: Bool) -> Snapshot {
      Snapshot(
        surface: surface, digest: Data(), time: 1, seq: 1, capturedAtNS: 1, foreground: front)
    }
    var slot = FieldRevision.Ownership()
    slot.remember(proof)
    slot.observe(frame(true), now: 59) { _ in true }
    XCTAssertNotNil(slot.consume())
    XCTAssertNil(slot.consume())
    for (front, now, focused) in [(true, 60.0, true), (false, 10.0, true), (true, 30.0, false)] {
      slot.remember(proof)
      slot.observe(frame(front), now: now) { _ in focused }
      slot.observe(frame(true), now: now + 1) { _ in true }
      XCTAssertNil(slot.consume())
    }
  }

  @MainActor func testOnlyOwnSuffixIsSelectedReplacedOrDeleted() async throws {
    for replacement in ["山谷", ""] {
      let change = try FieldRevision(input.merging(["after": replacement]) { _, v in v })
      let span = try XCTUnwrap(FieldRevision.Span(start: 4, text: change.before))
      let editor = IsolatedRevisionEditor("A B " + change.before)
      try await change.apply(to: editor, span: span, valid: { true })
      XCTAssertEqual(editor.selections, [span.range])
      XCTAssertEqual(editor.writes, 1)
      XCTAssertEqual(editor.value, "A B " + replacement)
      XCTAssertTrue(editor.checks.allSatisfy { $0.location == 4 && $0.length <= span.range.length })
      XCTAssertEqual(editor.selection, NSRange(location: 4 + replacement.utf16.count, length: 0))
    }
  }

  @MainActor func testSelectionFocusOwnershipAndContentRacesFailBeforeReplacement() async throws {
    let change = try FieldRevision(input)
    let span = try XCTUnwrap(FieldRevision.Span(start: 4, text: change.before))
    for failure in [
      "preselected", "nil", "moved", "stale", "permission", "focus", "other", "changed",
    ] {
      let editor = IsolatedRevisionEditor("A B " + change.before)
      switch failure {
      case "preselected": editor.selection = NSRange(location: 4, length: 2)
      case "nil": editor.selection = nil
      case "moved": editor.selection = NSRange(location: 2, length: 0)
      case "stale": editor.value = "A B river 🌳"
      case "focus": editor.onSelect = { [weak editor] in editor?.currentOwner = false }
      case "other":
        editor.onSelect = { [weak editor] in editor?.selection = NSRange(location: 0, length: 1) }
      case "changed": editor.onSelect = { [weak editor] in editor?.value = "A B river 🌳" }
      default: break
      }
      do {
        try await change.apply(to: editor, span: span, valid: { failure != "permission" })
        XCTFail("Should refuse \(failure)")
      } catch is Failure {}
      XCTAssertEqual(editor.writes, 0)
    }
  }

  @MainActor func testInterruptedSelectionCannotWrite() async throws {
    let change = try FieldRevision(input)
    let span = try XCTUnwrap(FieldRevision.Span(start: 0, text: change.before))
    let editor = IsolatedRevisionEditor(change.before)
    editor.onSelect = { withUnsafeCurrentTask { $0?.cancel() } }
    let task = Task { @MainActor in
      try await change.apply(to: editor, span: span, valid: { true })
    }
    do {
      try await task.value
      XCTFail("Cancellation must prevent replacement")
    } catch is CancellationError {}
    XCTAssertEqual(editor.writes, 0)
  }

  @MainActor func testUnknownOutcomeAndMalformedReadbackNeverRetry() async throws {
    let change = try FieldRevision(input)
    let span = try XCTUnwrap(FieldRevision.Span(start: 0, text: change.before))
    for acknowledged in [false, true] {
      let editor = IsolatedRevisionEditor(change.before)
      editor.acknowledge = acknowledged
      if acknowledged { editor.committedText = "山川" }
      do {
        try await change.apply(to: editor, span: span, valid: { true })
        XCTFail("Ambiguous readback")
      } catch let error as Failure {
        XCTAssertTrue(error.message.hasPrefix("Revision unconfirmed"))
      }
      XCTAssertEqual(editor.writes, 1)
    }
  }
}
