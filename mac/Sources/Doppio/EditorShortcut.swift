import AppKit

/// Narrow keyboard vocabulary for a visible, non-modal editing surface.
/// The controller must independently verify the requested tool or selection.
enum EditorShortcut {
  static func supports(_ action: Message, in app: String) -> Bool {
    guard action.count == 3, action["op"] as? String == "key",
      let key = action["key"] as? String, let names = action["modifiers"] as? [String],
      Set(names).count == names.count
    else { return false }
    let modifiers = Set(names)
    switch app {
    case "com.adobe.illustrator":
      // Selection tools, artboard preview and reversible fill/stroke exchange.
      return modifiers.isEmpty && ["v", "a"].contains(key)
        || modifiers == ["cmd"] && ["0", "y"].contains(key)
        || modifiers == ["shift"] && key == "x"
    case "com.adobe.PremierePro", "com.adobe.PremierePro.27":
      // Timeline focus, mark range, zoom and add edit. No save, ripple
      // delete, export, recording, overwrite, or project management commands.
      return modifiers.isEmpty && ["d", "x", "i", "o", "plus", "minus", "backslash"].contains(key)
        || modifiers == ["shift"] && key == "3"
        || (modifiers == ["cmd"] || modifiers == ["cmd", "shift"]) && key == "k"
    default: return false
    }
  }

  static func ripple(_ action: Message, in app: String) -> Bool {
    PremiereWorkspace.accepts(app) && action.count == 3 && action["op"] as? String == "key"
      && action["key"] as? String == "delete" && action["modifiers"] as? [String] == ["shift"]
  }

  static func canvas(role: String, subrole: String?, modal: Bool, focus: String?) -> Bool {
    guard !modal, role == "AXLayoutArea" || role == "AXWindow" && subrole == "AXStandardWindow"
    else { return false }
    // Premiere exposes the project as an AXLayoutArea and can omit a
    // focused child while its timeline handles keyboard shortcuts.
    guard let focus else { return role == "AXLayoutArea" }
    return [
      "AXWindow", "AXLayoutArea", "AXGroup", "AXScrollArea", "AXSplitGroup", "AXTabGroup",
      "AXPage", "AXTab",
    ].contains(focus)
  }

  // Premiere's UI toolkit exposes an AXLayoutArea instead of an AXWindow,
  // sometimes with coordinates relative to its own workspace. Bind this
  // exception only to an unambiguous local project in the foreground.
  static func nativeProject(_ name: String?, app: String) -> Bool {
    PremiereWorkspace.accepts(app) && PremiereWorkspace.projectURL(name) != nil
  }

  static func workspace(_ surface: Surface) -> Bool {
    guard surface.app == "com.adobe.illustrator" else { return false }
    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.08)
    guard surface.bounds.width >= 600, surface.bounds.height >= 400,
      Surface.front() == surface
    else { return false }
    let focus = FieldWriter.currentFocus(surface)
    var owner: pid_t = 0
    if let focus {
      guard AXUIElementGetPid(focus, &owner) == .success, owner == surface.pid else { return false }
      AXUIElementSetMessagingTimeout(focus, 0.06)
    }
    let focusedRole = focus.flatMap { Accessibility.attribute($0, kAXRoleAttribute) as? String }
    if focus != nil && focusedRole == nil { return false }
    var windows = [AXUIElement]()
    if let value = Accessibility.attribute(app, kAXFocusedWindowAttribute)
      ?? Accessibility.attribute(app, kAXMainWindowAttribute)
    {
      guard CFGetTypeID(value) == AXUIElementGetTypeID() else { return false }
      windows = [value as! AXUIElement]
    } else {
      let roots = (Accessibility.attribute(app, kAXWindowsAttribute) as? [AXUIElement]) ?? []
      windows =
        roots.isEmpty
        ? (Accessibility.attribute(app, kAXChildrenAttribute) as? [AXUIElement] ?? []) : roots
    }
    guard windows.count <= 16 else { return false }
    let candidates = windows.filter { node in
      AXUIElementSetMessagingTimeout(node, 0.06)
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String
      return ["AXWindow", "AXLayoutArea", "AXSheet", "AXDialog"].contains(role ?? "")
    }
    guard candidates.count == 1, let node = candidates.first,
      AXUIElementGetPid(node, &owner) == .success, owner == surface.pid,
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
      canvas(
        role: role, subrole: Accessibility.attribute(node, kAXSubroleAttribute) as? String,
        modal: Accessibility.attribute(node, kAXModalAttribute) as? Bool == true, focus: focusedRole
      )
    else { return false }
    let names = [kAXTitleAttribute, kAXDocumentAttribute, kAXDescriptionAttribute].compactMap {
      Accessibility.attribute(node, $0) as? String
    }.filter { !$0.isEmpty }
    guard !names.isEmpty else { return false }
    if let box = BrowserFields.bounds(of: node),
      surface.bounds.insetBy(dx: -2, dy: -2).contains(box),
      box.insetBy(dx: -2, dy: -2).contains(surface.bounds)
    {
      return true
    }
    return false
  }
}
