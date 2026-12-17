import XCTest

@testable import Doppio

final class BrowserChoiceTests: XCTestCase {
  func testWebNavigationRequiresKnownRoleSafePageAndBenignLabels() throws {
    let page = try XCTUnwrap(URL(string: "https://example.org/lesson"))
    func allowed(_ labels: [String], role: String = "AXButton", on url: URL? = nil) -> Bool {
      BrowserChoice.navigation(role: role, labels: labels, page: url ?? page)
    }
    XCTAssertTrue(allowed(["Next page"]))
    XCTAssertTrue(allowed(["上一页"]))
    XCTAssertTrue(allowed(["New round"]))
    XCTAssertTrue(allowed(["Compose"], on: Chrome.mail))
    XCTAssertFalse(allowed(["Next"], role: "AXCheckBox"))
    XCTAssertFalse(allowed(["Next", "Confirm purchase"]))
    XCTAssertFalse(allowed(["Play", "发送"]))
    XCTAssertFalse(allowed(["New game"], on: Chrome.mail))
    XCTAssertFalse(allowed(["Next"], on: URL(string: "https://example.org/checkout")))
    XCTAssertFalse(allowed(["Next"], on: URL(string: "http://example.org/lesson")))
    XCTAssertEqual(
      BrowserChoice.reviewReason(role: "AXButton", labels: ["Next", "Send"], page: page), .sensitive
    )
    XCTAssertEqual(
      BrowserChoice.reviewReason(
        role: "AXButton", labels: ["Next"], page: URL(string: "http://example.org")!), .document)
    XCTAssertEqual(
      BrowserChoice.reviewReason(role: "AXButton", labels: ["  "], page: page), .control)
    for label in ["Send", "Submit changes", "Save", "Reset", "Overwrite", "Delete", "分享", ""] {
      XCTAssertFalse(allowed([label]))
    }
  }

  func testDrawingToolCannotBeAnArbitraryWebRadioButton() throws {
    for (site, expected) in [
      ("https://excalidraw.com/", true), ("https://excalidraw.com/#room=abc", false),
      ("https://excalidraw.com/?join=true", false), ("https://excalidraw.com/settings", false),
      ("https://example.org/", false),
    ] {
      let page = try XCTUnwrap(URL(string: site))
      XCTAssertEqual(
        BrowserChoice.navigation(
          role: "AXRadioButton", labels: ["Ellipse"], page: page), expected)
    }
    let click: Message = ["op": "click", "button": "left"]
    var target = RoutineInput.Target(role: "AXRadioButton", label: "Ellipse")
    XCTAssertFalse(RoutineInput.allows(click, app: Chrome.bundle, target: target))
    target.ordinaryWebControl = true
    XCTAssertTrue(RoutineInput.allows(click, app: Chrome.bundle, target: target))
    XCTAssertFalse(RoutineInput.allows(click, app: "example", target: target))
    XCTAssertFalse(
      RoutineInput.allows(
        ["op": "click", "button": "double"], app: Chrome.bundle, target: target))
    target.role = "AXRow"
    XCTAssertFalse(RoutineInput.allows(click, app: Chrome.bundle, target: target))
  }

  func testRoutineBrowserControlsDoNotNeedAPerSiteTitleList() throws {
    let page = try XCTUnwrap(URL(string: "https://example.org/workshop"))
    for title in ["N or R New Round", "Start practice", "Choose instrument", "显示提示", "Rotate view"]
    {
      XCTAssertTrue(BrowserChoice.navigation(role: "AXButton", labels: [title], page: page))
    }
    for title in [
      "Enable microphone", "Grant access", "Clear all", "Transfer funds", "Log out",
      "更新账户", "Continue", "Upload", "Archive", "Sign up", "开启摄像头", "确定",
    ] {
      XCTAssertFalse(BrowserChoice.navigation(role: "AXButton", labels: [title], page: page))
    }
    let web = Surface(app: Chrome.bundle, pid: 99, id: 42, bounds: .zero)
    for count in [-13, 0, 13] {
      XCTAssertFalse(
        BrowserChoice.viewport(
          ["op": "scroll", "lines": count, "x": 0.4, "y": 0.2], on: web))
    }
  }

  func testOnlyAnOptionInTheActiveExpandedFieldsOwnListIsEligible() {
    func permits(
      _ role: String = "AXRow", parent: String = "AXList",
      field: String = "AXComboBox", expanded: Bool = true, linked: Bool = true
    ) -> Bool {
      BrowserChoice.suggestion(
        role: role, parent: parent, fieldRole: field, expanded: expanded, linked: linked)
    }
    XCTAssertTrue(permits())
    XCTAssertTrue(permits("AXListBoxOption", parent: "AXListBox", field: "AXTextField"))
    XCTAssertFalse(permits(linked: false))
    XCTAssertFalse(permits(expanded: false))
    XCTAssertFalse(permits(field: "AXSecureTextField"))
    XCTAssertFalse(permits(parent: "AXTable"))
    XCTAssertFalse(permits("AXButton"))
  }
}
