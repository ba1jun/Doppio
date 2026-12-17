import AppKit

/// A bounded label, never a general permission to type on a web page.
/// The point comes from a live view. The palette is resolved from AX, not pixels.
struct CanvasText {
  static let colors = [
    "black": "#1e1e1e", "red": "#e03131", "green": "#2f9e44", "blue": "#1971c2",
    "orange": "#e8590c",
  ]
  let point: CGPoint
  let text: String
  let swatch: String

  init?(_ data: Message, on target: Surface) {
    guard target.app == Chrome.bundle, !target.bounds.isEmpty,
      data.count == 5, data["op"] as? String == "canvas_text",
      let color = data["color"] as? String, let hex = Self.colors[color],
      let content = data["text"] as? String, (1...120).contains(content.unicodeScalars.count),
      content.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil,
      !content.trimmingCharacters(in: .whitespaces).isEmpty,
      ["x", "y"].allSatisfy({ key in
        guard let number = data[key] as? NSNumber else { return false }
        return CFGetTypeID(number) != CFBooleanGetTypeID() && number.doubleValue.isFinite
      }), let location = target.point(data)
    else { return nil }
    point = location
    text = content
    swatch = hex
  }

  /// Read Excalidraw's named Stroke picker. Its shortcut strip is customizable,
  /// so neither an ordinal nor a previously observed point identifies a color.
  enum Part: Hashable { case tool, stroke, option, value }

  func matches(_ part: Part, role: String, labels: [String]) -> Bool {
    switch part {
    case .tool:
      return ["AXButton", "AXRadioButton", "AXCheckBox", "AXToggleButton"].contains(role)
        && labels.contains("Text")
        && (labels.contains { $0.contains("T or 8") } || labels.count == 1)
    case .stroke:
      return ["AXPopUpButton", "AXMenuButton", "AXButton"].contains(role)
        && labels.contains("Stroke")
        && (role == "AXPopUpButton" || labels.contains("Show stroke color picker"))
    case .option:
      guard role == "AXButton", let name = Self.colors.first(where: { $0.value == swatch })?.key
      else { return false }
      let key = name + " " + swatch + " "
      return labels.contains { $0.lowercased().hasPrefix(key) }
    case .value:
      return role == "AXTextField" && labels.contains("Stroke")
    }
  }

  private func scan(_ page: AXUIElement, parts: [Part]) -> [Part: AXUIElement]? {
    let deadline = ProcessInfo.processInfo.systemUptime + 0.45
    var pending = [page]
    var result = [Part: AXUIElement]()
    var remaining = 600
    while let node = pending.popLast() {
      remaining -= 1
      guard !Task.isCancelled, remaining >= 0, ProcessInfo.processInfo.systemUptime < deadline
      else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.03)
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String else { continue }
      if [
        "AXButton", "AXRadioButton", "AXCheckBox", "AXToggleButton", "AXMenuButton",
        "AXPopUpButton", "AXTextField",
      ].contains(role) {
        let names = Accessibility.labels(node)
        for part in parts where matches(part, role: role, labels: names) {
          guard result[part] == nil else { return nil }
          result[part] = node
        }
      } else if role != "AXWebArea" || CFEqual(page, node) {
        let children = Accessibility.attribute(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
        guard pending.count + children.count <= remaining else { return nil }
        pending.append(contentsOf: children.reversed())
      }
    }
    return result.count == parts.count ? result : nil
  }

  @MainActor private func find(_ parts: [Part], in page: AXUIElement, valid: () -> Bool)
    async throws -> [Part: AXUIElement]
  {
    for _ in 0..<4 {
      try await Task.sleep(for: .milliseconds(50))
      guard valid() else { throw Failure("Canvas text target unavailable") }
      let result = await Task.detached(priority: .userInitiated) { scan(page, parts: parts) }.value
      if let result, valid() { return result }
    }
    throw Failure(
      parts.contains(.tool) ? "Canvas text tool unavailable" : "Stroke palette unavailable")
  }

  /// Activate the named controls themselves. A palette animation or a stale
  /// Chrome hit map must never turn a swatch click into a canvas click.
  @MainActor func selectColor(in page: AXUIElement, on target: Surface, valid: () -> Bool)
    async throws
  {
    func owned(_ node: AXUIElement, _ part: Part) -> Bool {
      guard let owner = Accessibility.webAncestor(node, pid: target.pid), CFEqual(page, owner),
        let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        matches(part, role: role, labels: Accessibility.labels(node)),
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
        Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
        let rect = BrowserFields.bounds(of: node), !rect.isEmpty,
        target.bounds.contains(CGPoint(x: rect.midX, y: rect.midY))
      else { return false }
      return valid()
    }
    func activate(_ node: AXUIElement, _ part: Part) throws {
      guard part == .stroke || part == .option, owned(node, part)
      else { throw Failure("Stroke selection unavailable") }
      AXUIElementSetMessagingTimeout(node, 0.25)
      let result = AXUIElementPerformAction(node, kAXPressAction as CFString)
      // An AX timeout can happen after dispatch. Observe the specific new
      // state below without posting another activation.
      guard result == .success || result == .cannotComplete else {
        throw Failure("Stroke selection unavailable")
      }
    }
    func selected(_ tool: AXUIElement) -> Bool {
      let value = Accessibility.attribute(tool, kAXValueAttribute)
      return (value as? NSNumber)?.intValue == 1 || (value as? String) == "1"
    }
    let tools = try await find([.tool, .stroke], in: page, valid: valid)
    guard let tool = tools[.tool], selected(tool), let picker = tools[.stroke]
    else { throw Failure("Canvas text tool unavailable") }
    try activate(picker, .stroke)
    let colors = try await find([.option, .value], in: page, valid: valid)
    guard let choice = colors[.option], let field = colors[.value], owned(field, .value)
    else { throw Failure("Stroke palette unavailable") }
    try activate(choice, .option)
    for _ in 0..<12 {
      try await Task.sleep(for: .milliseconds(30))
      guard valid() else { throw Failure("Canvas text target unavailable") }
      // Choosing a color with shades can remount the field below them.
      let valueField = owned(field, .value) ? field : scan(page, parts: [.value])?[.value]
      guard let valueField, owned(valueField, .value),
        let value = Accessibility.attribute(valueField, kAXValueAttribute) as? String,
        value.lowercased() == String(swatch.dropFirst()),
        let focus = FieldWriter.currentFocus(target),
        let owner = Accessibility.webAncestor(focus, pid: target.pid), CFEqual(page, owner),
        valid()
      else { continue }
      _ = try Input.key("escape", [], target)
      let restored = try await find([.tool, .stroke], in: page, valid: valid)
      guard let active = restored[.tool], selected(active), valid()
      else { throw Failure("Canvas text tool unavailable") }
      return
    }
    throw Failure("Stroke color unverified")
  }

  static func acceptsEditor(
    role: String, secure: Bool, bounds: CGRect, at point: CGPoint,
    length: Int?, caret: Int?
  ) -> Bool {
    role == "AXTextArea" && !secure && length == 0 && caret == 0
      && bounds.height > 0 && bounds.insetBy(dx: -36, dy: -36).contains(point)
  }

  private func editor(in page: AXUIElement, on target: Surface) -> AXUIElement? {
    guard let node = FieldWriter.currentFocus(target),
      let owner = Accessibility.webAncestor(node, pid: target.pid), CFEqual(page, owner),
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String, role == "AXTextArea",
      Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
      let box = BrowserFields.bounds(of: node)
    else { return nil }
    let secure =
      Accessibility.attribute(node, kAXSubroleAttribute) as? String == "AXSecureTextField"
    guard !secure else { return nil }
    let length = Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int
    guard
      Self.acceptsEditor(
        role: role, secure: secure, bounds: box, at: point,
        length: length
          ?? ((Accessibility.attribute(node, kAXValueAttribute) as? String) == "" ? 0 : nil),
        caret: RoutineInput.insertionPoint(node))
    else { return nil }
    return node
  }

  @MainActor func write(in page: AXUIElement, on target: Surface, valid: () -> Bool) async throws
    -> UInt64
  {
    for _ in 0..<16 {
      try await Task.sleep(for: .milliseconds(30))
      guard valid() else { throw Failure("Canvas text target unavailable") }
      guard let node = editor(in: page, on: target) else { continue }
      func focused() -> Bool {
        guard valid(), FieldWriter.ownsFocus(node, target: target),
          let owner = Accessibility.webAncestor(node, pid: target.pid), CFEqual(page, owner),
          RoutineInput.insertionPoint(node) != nil
        else { return false }
        return true
      }
      let posted = try await Input.text(text, target, valid: focused)
      for _ in 0..<14 {
        try await Task.sleep(for: .milliseconds(25))
        guard focused() else { throw Failure("Canvas text readback uncertain") }
        let readback =
          (Accessibility.attribute(node, kAXValueAttribute) as? String)
          ?? FieldRevision.read(NSRange(location: 0, length: text.utf16.count), from: node)
        if readback == text,
          RoutineInput.insertionPoint(node) == text.utf16.count, focused()
        {
          _ = try Input.key("escape", [], target)
          return posted
        }
      }
      throw Failure("Canvas text readback uncertain")
    }
    throw Failure("Canvas text editor unavailable")
  }
}
