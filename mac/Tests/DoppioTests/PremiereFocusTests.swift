import AppKit
import Carbon
import XCTest

@testable import Doppio

/// Optional local integration check of Doppio's native focus query. No input,
/// screen capture, file access, network requests, title or content diagnostics.
final class PremiereFocusTests: XCTestCase {
  @MainActor func testForegroundPremiereFocus() throws {
    try XCTSkipUnless(ProcessInfo.processInfo.environment["DOPPIO_TEST_PREMIERE_FOCUS"] == "1")
    try XCTSkipUnless(AXIsProcessTrusted() && !IsSecureEventInputEnabled(), "Requires AX access")
    guard let surface = Surface.front(), PremiereWorkspace.accepts(surface.app) else {
      throw XCTSkip("Prepare a foreground Premiere workspace")
    }
    guard let node = FieldWriter.currentFocus(surface) else {
      print("No focused child")
      return
    }
    var pid: pid_t = 0
    guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else {
      XCTFail("Focus outside editor")
      return
    }
    let role = Accessibility.attribute(node, kAXRoleAttribute) as? String
    let roles = [
      "AXTextField", "AXTextArea", "AXComboBox", "AXUnknown", "AXMenuItem", "AXMenu",
      "AXSheet", "AXDialog", "AXGroup", "AXLayoutArea", "AXWindow", "AXButton",
    ]
    let type = roles.first { $0 == role } ?? "unlisted"
    let focused = Accessibility.attribute(node, kAXFocusedAttribute) as? Bool == true
    let readout = Accessibility.attribute(node, kAXDescriptionAttribute) as? String == "UI_HotText"
    let rect = BrowserFields.bounds(of: node) ?? .zero
    let visible = !rect.isEmpty && surface.bounds.intersects(rect)
    let selected = Accessibility.attribute(node, kAXSelectedTextRangeAttribute) != nil
    print(
      "Native focus \(type), active \(focused), timecode \(readout), visible \(visible), range \(selected)"
    )
    XCTAssertFalse(
      Accessibility.attribute(node, kAXSubroleAttribute) as? String == "AXSecureTextField")
  }
}
