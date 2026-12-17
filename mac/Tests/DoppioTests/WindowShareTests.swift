import AppKit
import XCTest

@testable import Doppio

final class WindowShareTests: XCTestCase {
  func testBackgroundBindingSurvivesUnrelatedFocusButNeverBecomesForegroundInput() {
    let target = Surface(
      app: "example.editor", pid: 10, id: 4, bounds: CGRect(x: 20, y: 20, width: 700, height: 500))
    let other = Surface(app: "example.player", pid: 20, id: 6, bounds: target.bounds)
    XCTAssertEqual(WindowFollow.route(current: target, front: other, background: true), .keep)
    XCTAssertEqual(WindowFollow.route(current: target, front: target, background: true), .replace)
    XCTAssertEqual(
      WindowFollow.route(current: target, front: other, protected: true, background: true), .pause)
    XCTAssertEqual(
      WindowFollow.route(current: target, front: other, background: true, stillAvailable: false),
      .pause)
    XCTAssertEqual(WindowFollow.route(current: target, front: nil, background: true), .pause)
  }

  func testTaskBadgeAndWindowMetadataExposeNoTitleOrWindowCoordinates() throws {
    let target = Surface(
      app: "example.editor", pid: 10, id: 4, bounds: CGRect(x: 20, y: 20, width: 700, height: 500))
    let key = WindowDirectory.key(target)
    let windows = [
      WindowCandidate(key: "1111111111111111", name: "Editor", front: true),
      WindowCandidate(key: key, name: "Editor", front: false),
    ]
    let frame = Snapshot(
      surface: target, digest: Data(), time: 0, seq: 1, foreground: false, windows: windows)
    let message = frame.message(epoch: 1, image: Data())
    XCTAssertEqual(frame.badge, "Editor · 2 · Background")
    XCTAssertEqual(message["target"] as? String, key)
    XCTAssertEqual(message["foreground"] as? Bool, false)
    let items = try XCTUnwrap(message["windows"] as? [Message])
    XCTAssertTrue(items.allSatisfy { Set($0.keys) == ["key", "front", "name"] })
  }

  @MainActor func testSharingIsAutomaticAndEndsOnPauseOrStop() {
    let capture = IsolatedCapture()
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: capture, activity: IsolatedActivity())
    model.ready = true
    model.voice = false
    XCTAssertFalse(model.share || capture.started)
    model.start()
    XCTAssertTrue(model.share && capture.started)
    XCTAssertFalse(model.mic)
    XCTAssertTrue(model.control)
    model.pause()
    XCTAssertFalse(model.share || capture.started)
    model.start()
    XCTAssertTrue(model.share && capture.started)
    model.stop()
    XCTAssertFalse(model.share || capture.started)
  }

  @MainActor func testUserInputClearsGuidanceImmediatelyAndRetainsSubtitles() {
    let capture = IsolatedCapture()
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: capture, activity: IsolatedActivity())
    model.ready = true
    model.voice = false
    var visible = [String]()
    model.draw = { items, _ in visible = items.compactMap { $0["id"] as? String } }
    model.start()
    defer { model.stop() }
    let message: Message = [
      "epoch": 1, "turn": 0, "event": "overlay",
      "marks": [["id": "guide", "shape": "ring"], ["id": CaptionDisplay.id, "shape": "label"]],
    ]
    model.receive(message)
    XCTAssertEqual(visible, ["guide", CaptionDisplay.id])
    model.takeControl()
    XCTAssertEqual(visible, [CaptionDisplay.id])
    model.receive(message)
    XCTAssertEqual(visible, [CaptionDisplay.id])
  }

  func testSheetCaptureUsesGlobalWindowOriginOnEachDisplay() {
    let display = CGRect(x: -1440, y: 120, width: 1440, height: 900)
    let sheet = CGRect(x: -990, y: 300, width: 291, height: 382)
    let local = WindowCrop.source(sheet, on: display)
    XCTAssertEqual(local, CGRect(x: 450, y: 180, width: 291, height: 382))
    XCTAssertNil(WindowCrop.source(sheet.offsetBy(dx: 900, dy: 0), on: display))
    XCTAssertNil(WindowCrop.source(.zero, on: display))
  }

  func testRingAtBottomEdgeKeepsItsCenter() throws {
    let shape = try XCTUnwrap(
      AnnotationGlyph(
        ["shape": "ring", "x": 0.9375, "y": 613.0 / 628.0, "size": 30],
        viewport: CGSize(width: 800, height: 628)))
    XCTAssertEqual(shape.path.boundingRect.midX, 750, accuracy: 0.1)
    XCTAssertEqual(shape.path.boundingRect.midY, 613, accuracy: 0.1)
    XCTAssertLessThan(shape.path.boundingRect.maxY, 628)
  }
  func testAutomaticallyFollowsAWindowWithoutTransferringInputAuthority() {
    let initial = Surface(
      app: "example.editor", pid: 100, id: 8, bounds: CGRect(x: 10, y: 12, width: 800, height: 600))
    let sheet = Surface(app: initial.app, pid: 100, id: 9, bounds: initial.bounds)
    let other = Surface(app: "example.other", pid: 102, id: 10, bounds: initial.bounds)
    let resized = Surface(
      app: initial.app, pid: 100, id: 8, bounds: initial.bounds.insetBy(dx: 1, dy: 1))
    for changed in [sheet, other, resized] {
      XCTAssertEqual(WindowFollow.route(current: initial, front: changed), .replace)
    }
    XCTAssertEqual(WindowFollow.route(current: initial, front: initial), .keep)
    XCTAssertEqual(WindowFollow.route(current: initial, front: nil), .pause)
    XCTAssertEqual(WindowFollow.route(current: initial, front: other, protected: true), .pause)
    XCTAssertEqual(
      WindowFollow.route(current: nil, front: initial, expected: other.app, waiting: true), .wait)
    XCTAssertEqual(WindowFollow.route(current: nil, front: initial, expected: other.app), .pause)
    XCTAssertEqual(WindowFollow.route(current: nil, front: other, expected: other.app), .replace)
  }
}
