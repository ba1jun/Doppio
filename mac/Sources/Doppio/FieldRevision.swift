import AppKit
import Carbon
import CryptoKit

/// One line previously inserted by Doppio. The model can request a replacement,
/// but cannot choose the range, move focus, or authorize its own request.
struct FieldRevision {
  let id: String
  let before: String
  let after: String

  init(_ action: Message) throws {
    guard action.count == 4, action["op"] as? String == "revise",
      let id = action["id"] as? String, id.utf8.count == 16,
      id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
      let before = action["before"] as? String, !before.isEmpty,
      let after = action["after"] as? String, before != after,
      [before, after].allSatisfy({
        $0.unicodeScalars.count <= 1000 && $0.rangeOfCharacter(from: .controlCharacters) == nil
          && $0.rangeOfCharacter(from: .newlines) == nil
      })
    else { throw Failure("Invalid text revision") }
    self.id = id
    self.before = before
    self.after = after
  }

  /// Keep only an ephemeral digest of the owned literal. Swift string equality
  /// treats canonically equivalent scalars as equal, which is too broad here.
  struct Span {
    let range: NSRange
    private let digest: SHA256.Digest

    init?(start: Int, text: String) {
      let units = text.utf16.count
      guard start >= 0, units > 0, text.unicodeScalars.count <= 1000,
        start < Int.max - units
      else { return nil }
      range = NSRange(location: start, length: units)
      digest = SHA256.hash(data: Data(text.utf8))
    }

    func matches(_ literal: String) -> Bool {
      literal.utf16.count == range.length && SHA256.hash(data: Data(literal.utf8)) == digest
    }

    func confirmed(caret: Int?, observed: String?) -> Bool {
      guard caret == NSMaxRange(range), let observed else { return false }
      return matches(observed)
    }
  }

  struct Proof {
    let span: Span
    let field: Control
    let surface: Surface
    let page: AXUIElement
    let location: SHA256.Digest
    let expires: TimeInterval

    func accepts(_ request: FieldRevision, target: Surface, now: TimeInterval) -> Bool {
      now < expires && target.app == Chrome.bundle && target == surface
        && field.role == "AXInsertField" && request.id == field.id && span.matches(request.before)
    }
  }

  /// Retain a verified edit across a new utterance only. A proposal consumes
  /// ownership even if a review never opens or the operator declines.
  struct Ownership {
    private var proof: Proof?
    private var checkedAt: TimeInterval = -.infinity

    mutating func remember(_ inserted: Proof?) {
      proof = inserted
      checkedAt = -.infinity
    }

    mutating func consume() -> Proof? {
      defer { remember(nil) }
      return proof
    }

    mutating func observe(
      _ frame: Snapshot, now: TimeInterval, focusMatches: (Proof) -> Bool
    ) {
      guard let proof else { return }
      guard frame.foreground, frame.surface == proof.surface, now < proof.expires else {
        remember(nil)
        return
      }
      guard now - checkedAt >= 0.3 else { return }
      checkedAt = now
      if !focusMatches(proof) { remember(nil) }
    }
  }

  /// This read is scoped to the span just written, never a whole-value query.
  static func read(_ range: NSRange, from node: AXUIElement) -> String? {
    guard range.location >= 0, (1...2000).contains(range.length),
      range.location < Int.max - range.length
    else { return nil }
    var r = CFRange(location: range.location, length: range.length)
    var result: CFTypeRef?
    guard let parameter = AXValueCreate(.cfRange, &r),
      AXUIElementCopyParameterizedAttributeValue(
        node, kAXStringForRangeParameterizedAttribute as CFString, parameter, &result
      ) == .success, let text = result as? String, text.utf16.count == range.length
    else { return nil }
    return text
  }

  @MainActor static func verifyInsertion(
    _ span: Span, field: Control, target: Surface, valid: () -> Bool
  ) -> Proof? {
    let node = field.element
    guard target.app == Chrome.bundle, field.role == "AXInsertField",
      valid(), !Task.isCancelled, !IsSecureEventInputEnabled(),
      FieldWriter.focused(node, target: target),
      let page = Accessibility.document(target),
      let ancestor = Accessibility.webAncestor(node, pid: target.pid), CFEqual(ancestor, page),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url),
      span.confirmed(
        caret: RoutineInput.insertionPoint(node), observed: read(span.range, from: node)),
      FieldWriter.focused(node, target: target),
      RoutineInput.insertionPoint(node) == NSMaxRange(span.range),
      valid()
    else { return nil }
    return Proof(
      span: span, field: field, surface: target, page: page,
      location: SHA256.hash(data: Data(url.absoluteString.utf8)),
      expires: ProcessInfo.processInfo.systemUptime + 60)
  }

  @MainActor func resolve(
    _ proof: Proof?, target: Surface
  ) async throws -> ChromeRevisionEditor {
    guard let proof, proof.accepts(self, target: target, now: ProcessInfo.processInfo.systemUptime)
    else { throw Failure("No matching recent insertion") }
    let control = try await Accessibility.resolve(id, on: target)
    guard control.role == proof.field.role, control.title == proof.field.title,
      CFEqual(control.element, proof.field.element), control.point == proof.field.point
    else { throw Failure("Revision field changed") }
    let editor = ChromeRevisionEditor(proof: proof)
    guard editor.supported else { throw Failure("This editor cannot revise a scoped selection") }
    return editor
  }

  @MainActor func check(_ editor: RevisionEditor, span: Span, valid: () -> Bool) throws -> Int {
    let range = span.range
    guard !Task.isCancelled, valid(), span.matches(before), editor.current(),
      let length = editor.length, length >= NSMaxRange(range),
      length < Int.max - after.utf16.count,
      editor.selection == NSRange(location: NSMaxRange(range), length: 0),
      editor.matches(range, before), valid()
    else { throw Failure("Revision field changed") }
    return length
  }

  /// A failed write or indeterminate reply is terminal. The only polling is
  /// for AX selection and readback, never for a second mutation.
  @MainActor func apply(
    to editor: RevisionEditor, span: Span, valid: () -> Bool
  ) async throws {
    let length = try check(editor, span: span, valid: valid)
    let range = span.range
    let caret = NSRange(location: NSMaxRange(range), length: 0)
    let updated = NSRange(location: range.location, length: after.utf16.count)
    guard editor.select(range) else { throw Failure("Revision selection unavailable") }
    for _ in 0..<12 {
      try Task.checkCancellation()
      guard valid(), editor.current(), let selected = editor.selection else {
        throw Failure("Revision focus changed")
      }
      if selected == range { break }
      guard selected == caret else { throw Failure("Revision selection changed") }
      try await Task.sleep(for: .milliseconds(12))
    }
    guard !Task.isCancelled, valid(), editor.current(), editor.length == length,
      editor.selection == range, editor.matches(range, before), editor.selection == range,
      valid(), !Task.isCancelled
    else { throw Failure("Revision selection changed") }
    let unconfirmed = Failure("Revision unconfirmed. Inspect before continuing.")
    guard editor.replaceSelection(after) else { throw unconfirmed }
    for _ in 0..<20 {
      try await Task.sleep(for: .milliseconds(20))
      guard valid(), editor.current() else { throw unconfirmed }
      if editor.length == length - range.length + updated.length,
        editor.selection == NSRange(location: NSMaxRange(updated), length: 0),
        after.isEmpty || editor.matches(updated, after), valid()
      {
        return
      }
    }
    throw unconfirmed
  }
}

@MainActor protocol RevisionEditor {
  var selection: NSRange? { get }
  var length: Int? { get }
  func current() -> Bool
  func matches(_ range: NSRange, _ literal: String) -> Bool
  func select(_ range: NSRange) -> Bool
  func replaceSelection(_ literal: String) -> Bool
}

@MainActor struct ChromeRevisionEditor: RevisionEditor {
  let proof: FieldRevision.Proof
  private var node: AXUIElement { proof.field.element }

  var supported: Bool {
    [kAXSelectedTextRangeAttribute, kAXSelectedTextAttribute].allSatisfy { attribute in
      var enabled = DarwinBoolean(false)
      return AXUIElementIsAttributeSettable(node, attribute as CFString, &enabled) == .success
        && enabled.boolValue
    }
  }

  func current() -> Bool {
    let surface = proof.surface
    guard !IsSecureEventInputEnabled(), ProcessInfo.processInfo.systemUptime < proof.expires,
      FieldWriter.ownsFocus(node, target: surface),
      let item = RoutineInput.inspect(surface, at: nil, expecting: node),
      item.editable, item.role == "AXTextArea", item.label == proof.field.title,
      let page = Accessibility.document(surface), CFEqual(page, proof.page),
      let ancestor = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, ancestor),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url),
      SHA256.hash(data: Data(url.absoluteString.utf8)) == proof.location,
      Accessibility.ownsPoint(proof.field, on: surface)
    else { return false }
    return true
  }

  var selection: NSRange? {
    guard let r = RoutineInput.selectedRange(node) else { return nil }
    return NSRange(location: r.location, length: r.length)
  }

  var length: Int? { Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int }

  func matches(_ range: NSRange, _ literal: String) -> Bool {
    guard let actual = FieldRevision.read(range, from: node) else { return false }
    return actual.utf8.elementsEqual(literal.utf8)
  }

  func select(_ range: NSRange) -> Bool {
    var r = CFRange(location: range.location, length: range.length)
    guard let value = AXValueCreate(.cfRange, &r) else { return false }
    return AXUIElementSetAttributeValue(node, kAXSelectedTextRangeAttribute as CFString, value)
      == .success
  }

  func replaceSelection(_ literal: String) -> Bool {
    AXUIElementSetAttributeValue(node, kAXSelectedTextAttribute as CFString, literal as CFString)
      == .success
  }
}
