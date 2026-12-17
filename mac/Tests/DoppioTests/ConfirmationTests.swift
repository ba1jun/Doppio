import AppKit
import XCTest

@testable import Doppio

final class ConfirmationTests: XCTestCase {
  private let window = Surface(
    app: Chrome.bundle, pid: 1, id: 42, bounds: CGRect(x: 0, y: 0, width: 700, height: 500))

  func testRippleConfirmationRequiresTheNamedEffectAndCorrectEditor() {
    let action: Message = ["op": "key", "key": "delete", "modifiers": ["shift"]]
    for chinese in [true, false] {
      let question = Confirmation(action, chinese: chinese, app: "com.adobe.PremierePro.27")
      XCTAssertEqual(question.answer("Yes"), .clarify)
      XCTAssertEqual(question.answer("Use this key"), .redirect)
      XCTAssertEqual(question.answer("Remove the segment"), .proceed)
      XCTAssertEqual(question.answer("确认删除片段"), .proceed)
      XCTAssertEqual(question.answer("取消"), .cancel)
      XCTAssertEqual(
        Confirmation(action, chinese: chinese, app: Chrome.bundle)
          .answer("Remove the segment"), .redirect)
    }
  }

  func testConfirmationsNameTheCurrentEffect() {
    for op in [
      "send", "send_visible", "revise", "compose", "round", "click", "press", "type", "key",
    ] {
      for chinese in [true, false] {
        let q = Confirmation(["op": op], chinese: chinese)
        XCTAssertEqual(q.answer(q.question), .redirect)
        for yes in ["Yes", "好。", "Ok!", "确认"] { XCTAssertEqual(q.answer(yes), .clarify) }
        for no in ["No", "取消。", "Stop!", "不要"] { XCTAssertEqual(q.answer(no), .cancel) }
        for other in [
          "", "change it first", "Don't send this email", "Send it?", "Send it to someone else",
          "确认发送邮件但是先修改标题",
        ] {
          XCTAssertEqual(q.answer(other), .redirect)
        }
        let expect: Confirmation.Answer =
          ["send", "send_visible"].contains(op) ? .proceed : .redirect
        for phrase in ["Send this email.", "确认发送邮件！", "Send it"] {
          XCTAssertEqual(q.answer(phrase), expect)
        }
      }
    }
    let photo = Confirmation(["op": "round"], chinese: true)
    XCTAssertTrue(Confirmation.chinese(photo.question))
    XCTAssertEqual(photo.answer("我们同意拍照"), .proceed)
    let remove = Confirmation(["op": "revise", "after": ""], chinese: false)
    XCTAssertEqual(remove.answer("Remove that text"), .proceed)
    XCTAssertEqual(remove.answer("Replace that text"), .redirect)
    let play = Confirmation(["op": "play"], chinese: false)
    XCTAssertEqual(play.answer("yes"), .proceed)
  }

  func testSpokenQuestionExcludesUntrustedMailAndLocalDetailsExcludeHTML() {
    let details =
      #"{"sender":"example","recipients":["first","second"],"body":"local message","subject":"title","html":"secret markup","draft":"secret ID"}"#
    let op: Message = ["op": "send", "subject": "untrusted", "recipient": "private"]
    let preview = Confirmation.details(op, target: window, binding: details)
    for value in ["example", "first", "second", "local message", "title"] {
      XCTAssertTrue(preview.contains(value))
      XCTAssertFalse(Confirmation(op, chinese: false).question.contains(value))
    }
    XCTAssertFalse(preview.contains("secret"))
    XCTAssertFalse(Confirmation(op, chinese: true).question.contains("private"))
    let typed = Confirmation.details(
      ["op": "revise", "before": "old", "after": "new"], target: window, binding: "Field")
    XCTAssertTrue(typed.contains("old") && typed.contains("new"))
  }

  func testRoutineEditorScopeAndSameFieldChecks() throws {
    let selected = CFRange(location: 2, length: 3)
    let caret = CFRange(location: 0, length: 0)
    func gesture(_ name: String, _ mods: [String]) -> BrowserText.Gesture? {
      BrowserText.Gesture(["op": "key", "key": name, "modifiers": mods], on: window)
    }
    for key in ["b", "u", "i"] {
      let g = try XCTUnwrap(gesture(key, ["cmd"]))
      XCTAssertTrue(g.accepts(role: "AXTextArea", selection: selected))
      XCTAssertFalse(g.accepts(role: "AXTextField", selection: selected))
      XCTAssertFalse(g.accepts(role: "AXTextArea", selection: caret))
      XCTAssertFalse(g.accepts(role: "AXTextArea", selection: nil))
      XCTAssertNil(gesture(key, ["cmd", "shift"]))
    }
    for key in ["a", "x", "v", "enter", "delete", "t", "w"] { XCTAssertNil(gesture(key, ["cmd"])) }
    XCTAssertNotNil(gesture("left", ["shift", "alt"]))
    XCTAssertNil(gesture("up", ["ctrl", "cmd"]))
    let drag = try XCTUnwrap(
      BrowserText.Gesture(
        ["op": "drag", "x": 0.2, "y": 0.3, "end": ["x": 0.3, "y": 0.3]], on: window))
    XCTAssertFalse(drag.accepts(role: "AXTextArea", selection: selected))
    XCTAssertFalse(drag.accepts(role: "AXLink", selection: caret))
    XCTAssertTrue(drag.accepts(role: "AXTextArea", selection: caret))
    XCTAssertTrue(FieldWriter.insets(.null).isEmpty)
    XCTAssertEqual(
      FieldWriter.insets(CGRect(x: 0, y: 0, width: 100, height: 30)),
      [CGPoint(x: 20, y: 15), CGPoint(x: 80, y: 15)])
  }

  func testDoubleClickRunsOnlyOnTextInTheRoutineScope() throws {
    let word: Message = ["op": "click", "button": "double", "x": 0.3, "y": 0.3]
    XCTAssertEqual(DoubleClick.point(word, on: window), window.point(word))
    let confirmation = Confirmation(word, chinese: false)
    XCTAssertEqual(confirmation.answer("Click it"), .redirect)
    XCTAssertEqual(confirmation.answer("Double click it."), .proceed)
    XCTAssertEqual(confirmation.answer("确认双击"), .proceed)
    XCTAssertEqual(confirmation.answer("yes"), .clarify)
    for extra: Message in [
      ["x": NSNumber(value: true)], ["y": 1.01], ["x": Double.nan], ["button": "left"],
      ["op": "drag"], ["end": ["x": 0.4, "y": 0.4]], ["modifiers": ["cmd"]],
    ] {
      XCTAssertNil(DoubleClick.point(word.merging(extra) { _, new in new }, on: window))
    }
    for app in [Chrome.bundle, "com.apple.TextEdit"] {
      for role in ["AXTextField", "AXTextArea"] {
        var target = RoutineInput.Target(role: role, label: "Editor", editable: true)
        XCTAssertTrue(RoutineInput.allows(word, app: app, target: target))
        target.label = "Password"
        XCTAssertFalse(RoutineInput.allows(word, app: app, target: target))
      }
      for role in [
        "AXButton", "AXLink", "AXTab", "AXRow", "AXComboBox", "AXMenuItem", "AXCheckBox",
      ] {
        XCTAssertFalse(DoubleClick.passive(role))
        XCTAssertFalse(
          RoutineInput.allows(word, app: app, target: .init(role: role, label: "Edit")))
      }
      XCTAssertFalse(RoutineInput.allows(word, app: app))
    }
    var text = RoutineInput.Target(role: "AXStaticText", label: "")
    XCTAssertFalse(RoutineInput.allows(word, app: Chrome.bundle, target: text))
    text.passiveText = true
    XCTAssertTrue(RoutineInput.allows(word, app: Chrome.bundle, target: text))
    XCTAssertFalse(RoutineInput.allows(word, app: "com.apple.PhotoBooth", target: text))
  }

  func testSelectionUsesEditorAuthorityAndRejectsProtectedOrDisabledOwners() {
    XCTAssertTrue(DoubleClick.passive("AXStaticText"))
    XCTAssertTrue(DoubleClick.passive("AXInlineTextBox"))
    XCTAssertFalse(DoubleClick.passive("AXLink"))
    XCTAssertFalse(DoubleClick.passive("AXMenuButton"))
    XCTAssertTrue(DoubleClick.acceptsChild("AXUnknown", hasAction: false))
    XCTAssertFalse(DoubleClick.acceptsChild("AXUnknown", hasAction: true))
    XCTAssertFalse(DoubleClick.acceptsChild("AXButton", hasAction: false))
    for role in ["AXTextArea", "AXTextField"] {
      XCTAssertTrue(DoubleClick.permitsEditor(role: role, subrole: nil, enabled: true, labels: []))
      XCTAssertFalse(
        DoubleClick.permitsEditor(role: role, subrole: nil, enabled: false, labels: []))
      XCTAssertFalse(
        DoubleClick.permitsEditor(
          role: role, subrole: "AXSecureTextField", enabled: true, labels: []))
      for label in ["Send", "Password", "Sign in", "发送", "Verification code"] {
        XCTAssertFalse(
          DoubleClick.permitsEditor(role: role, subrole: nil, enabled: true, labels: [label]))
      }
    }
    XCTAssertFalse(
      DoubleClick.permitsEditor(role: "AXButton", subrole: nil, enabled: true, labels: []))
  }

  func testOnlyCompanionCanBorrowFocusFromTheSameChromeEditor() {
    XCTAssertTrue(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: true, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 32, panel: 31, sameField: true, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: false, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: true, front: false))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 0, panel: 0, sameField: true, front: true))
  }

  @MainActor func testWordSelectionNeverPostsAfterRevocation() throws {
    let events = try BrowserButton.makeEvents(at: CGPoint(x: 20, y: 20), selectWord: true)
    XCTAssertEqual(events.map { $0.getIntegerValueField(.mouseEventClickState) }, [0, 1, 1, 2, 2])
    XCTAssertThrowsError(
      try BrowserButton.deliver(events, permitted: { false }, post: { _ in XCTFail() }))
  }

  @MainActor func testSpeechNeedsMatchingOnsetAndCommittedAnswerInCurrentTurn() {
    let model = Companion(
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.active = true
    model.mic = true
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "listening", "epoch": 0, "turn": 2])
    let frame = Snapshot(surface: window, digest: Data(), time: 0, seq: 1)
    model.presentConfirmation(
      Review(
        id: "current", action: ["op": "send"], frame: frame,
        expires: ProcessInfo.processInfo.systemUptime + 20, preview: "test", binding: "local"))
    let onset: Message = ["event": "confirmation_onset", "epoch": 0, "turn": 2, "id": "current"]
    let final: Message = [
      "event": "confirmation_text", "epoch": 0, "turn": 2, "id": "current", "text": "yes",
    ]
    model.receive(final)
    XCTAssertEqual(model.status, "Listening")
    model.receive(onset)
    model.receive(["event": "partial", "epoch": 0, "turn": 2, "text": "yes"])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "yes"])
    for change: Message in [["id": "other"], ["epoch": 1], ["turn": 1]] {
      model.receive(final.merging(change) { _, new in new })
    }
    XCTAssertEqual(model.status, "Listening")
    model.receive(final)
    XCTAssertTrue(model.status.contains("name the action"))
    XCTAssertTrue(model.recentUtterances.isEmpty)
    XCTAssertTrue(model.review != nil)
    model.receive(onset)
    model.receive(final.merging(["text": "取消"]) { _, new in new })
    XCTAssertEqual(model.status, "Listening")
    model.presentConfirmation(nil)
  }

  @MainActor func testExpiredTypedAnswerCannotBecomeANewCommand() {
    let model = Companion(
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.active = true
    let frame = Snapshot(surface: window, digest: Data(), time: 0, seq: 1)
    model.presentConfirmation(
      Review(
        id: "one", action: ["op": "send"], frame: frame, expires: 100, preview: "test",
        binding: "local"))
    model.draft = "Send this email"
    model.presentConfirmation(nil)
    model.submit()
    XCTAssertTrue(model.status.contains("expired"))
    XCTAssertEqual(model.draft, "")
    XCTAssertFalse(model.busy)
  }
}
