import AppKit
import Carbon

/// Generic, bounded discovery of deep editable descendants in the current
/// browser document. Sampling is only for discovery, never for input.
enum BrowserFields {
  static func probes(_ bounds: CGRect) -> [CGPoint] {
    // Visit both halves early. Slow accessibility providers can exhaust
    // the discovery budget before a top-to-bottom scan reaches an editor.
    [2, 1, 3, 0].flatMap { row in
      [2, 4, 0, 3, 1].map { column in
        CGPoint(
          x: bounds.minX + bounds.width * (CGFloat(column) + 0.5) / 5,
          y: bounds.minY + bounds.height * (CGFloat(row) + 0.5) / 4)
      }
    }
  }

  /// A large editor often has thin title, tag or autocomplete rows that a
  /// coarse grid misses. Probe adjacent bands without assuming an app layout.
  static func neighbors(of field: CGRect, in bounds: CGRect) -> [CGPoint] {
    guard field.width > 0, field.height > 0, bounds.intersects(field) else { return [] }
    // A single-line field with padding may occupy only the 20–40 pt band.
    // Sample it first, before the scan spends its deadline on the toolbar.
    return [30.0, 14.0, 66.0].flatMap { offset in
      [field.minY - offset, field.maxY + offset].map { CGPoint(x: field.midX, y: $0) }
    }.filter { bounds.contains($0) }
  }

  static func bounds(of node: AXUIElement) -> CGRect? {
    guard let pos = Accessibility.attribute(node, kAXPositionAttribute),
      let size = Accessibility.attribute(node, kAXSizeAttribute),
      CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID()
    else { return nil }
    var origin = CGPoint.zero
    var dimensions = CGSize.zero
    guard AXValueGetValue(pos as! AXValue, .cgPoint, &origin),
      AXValueGetValue(size as! AXValue, .cgSize, &dimensions)
    else { return nil }
    return CGRect(origin: origin, size: dimensions)
  }

  static func field(
    _ hit: AXUIElement, pid: pid_t, deadline: TimeInterval = .infinity
  ) -> AXUIElement? {
    var node = hit
    for _ in 0..<8 {
      var owner: pid_t = 0
      guard ProcessInfo.processInfo.systemUptime < deadline,
        AXUIElementGetPid(node, &owner) == .success, owner == pid
      else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.035)
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        !["AXWebArea", "AXButton", "AXLink"].contains(role),
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField"
      else { return nil }
      if role == "AXTextField" || role == "AXTextArea" { return node }
      if role == "AXComboBox" {
        // Exclude selection-only dropdowns. Never infer editability from a label.
        return RoutineInput.insertionPoint(node) != nil ? node : nil
      }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  /// The active editor is usually already identified by the OS. Resolve
  /// through its web ancestor so a selected address bar or other tab cannot
  /// be mistaken for an input in this document.
  static func focused(
    on surface: Surface, application: AXUIElement, page: AXUIElement, deadline: TimeInterval
  ) -> AXUIElement? {
    guard let focus = Accessibility.attribute(application, kAXFocusedUIElementAttribute),
      CFGetTypeID(focus) == AXUIElementGetTypeID(),
      let node = field(focus as! AXUIElement, pid: surface.pid, deadline: deadline),
      let root = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, root)
    else { return nil }
    return node
  }

  static func visible(
    on surface: Surface, application: AXUIElement, page: AXUIElement, deadline: TimeInterval
  ) -> [AXUIElement] {
    var found: [AXUIElement] = []
    func consider(_ hit: AXUIElement) {
      guard let node = field(hit, pid: surface.pid, deadline: deadline),
        !found.contains(where: { CFEqual($0, node) }),
        let root = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, root)
      else { return }
      found.append(node)
    }
    if let node = focused(on: surface, application: application, page: page, deadline: deadline) {
      found.append(node)
    }
    var pending = probes(surface.bounds)
    var expanded = 0
    while !pending.isEmpty {
      guard ProcessInfo.processInfo.systemUptime < deadline, !Task.isCancelled else { break }
      if expanded < min(2, found.count) {
        let node = found[expanded]
        expanded += 1
        if let rect = bounds(of: node) {
          pending.insert(contentsOf: neighbors(of: rect, in: surface.bounds), at: 0)
        }
      }
      let p = pending.removeFirst()
      var hit: AXUIElement?
      if AXUIElementCopyElementAtPosition(application, Float(p.x), Float(p.y), &hit) == .success,
        let hit
      {
        consider(hit)
      }
    }
    return found
  }

  /// A model point may only request focus. It never authorizes text.
  static func at(_ point: CGPoint, on surface: Surface) -> Control? {
    guard surface.app == Chrome.bundle, surface.bounds.contains(point),
      !IsSecureEventInputEnabled()
    else { return nil }
    var hit: AXUIElement?
    guard
      AXUIElementCopyElementAtPosition(
        AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &hit) == .success,
      let hit, let node = field(hit, pid: surface.pid),
      let item = RoutineInput.inspect(surface, at: point), item.editable,
      let web = Chrome.webTarget(point, on: surface), !web.send, Chrome.safeLink(web.page)
    else { return nil }
    return Control(id: "", role: "AXFocusTarget", title: item.label, point: point, element: node)
  }
}
