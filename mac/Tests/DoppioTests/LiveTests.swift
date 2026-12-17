import AppKit
import SwiftUI
import XCTest

@testable import Doppio

final class LiveTests: XCTestCase {
  @MainActor func testCaptionControls() async throws {
    try XCTSkipUnless(
      ProcessInfo.processInfo.environment["DOPPIO_LIVE_TEST"] == "1",
      "Live test requires opt-in and provider credentials")
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity())
    let previousVoice = model.voice
    model.voice = false
    model.routineActions = false
    defer {
      model.quit()
      model.voice = previousVoice
    }
    var visible: [Message] = []
    model.draw = { marks, _ in visible = marks }
    XCTAssertTrue(model.checkDesktopAccess())
    model.prepareDesktopLaunch()
    model.connect()
    func wait(_ condition: () -> Bool) async throws {
      let deadline = ProcessInfo.processInfo.systemUptime + 35
      while !condition() && ProcessInfo.processInfo.systemUptime < deadline {
        try await Task.sleep(for: .milliseconds(10))
      }
      guard condition() else { throw Failure(model.status) }
    }
    try await wait { model.ready }
    XCTAssertTrue(model.active && model.share && !model.mic && !model.control)
    func submit(_ instruction: String, shown: Bool) async throws {
      model.draft = instruction
      model.submit()
      try await wait { !model.busy }
      guard model.active, !model.control, model.share, !model.mic, model.review == nil else {
        throw Failure("Expected an active, local-only session")
      }
      if !shown {
        XCTAssertTrue(visible.isEmpty)
        return
      }
      let caption = try XCTUnwrap(visible.first)
      XCTAssertEqual(visible.count, 1)
      XCTAssertTrue(CaptionDisplay.owns(caption))
      XCTAssertFalse(model.reply.isEmpty)
      XCTAssertEqual(caption["text"] as? String, model.reply)
      let renderer = ImageRenderer(content: Marks(items: visible).frame(width: 1024, height: 600))
      XCTAssertEqual(try XCTUnwrap(renderer.cgImage).width, 1024)
    }
    try await submit("Show live subtitles of your replies.", shown: true)
    try await submit(
      "Move them to the lower right and make just their background fully transparent.", shown: true)
    let original = try XCTUnwrap(visible.first)
    XCTAssertGreaterThan(try XCTUnwrap(original["x"] as? Double), 0.7)
    XCTAssertGreaterThan(try XCTUnwrap(original["y"] as? Double), 0.7)
    XCTAssertTrue(
      original["background_opacity"] as? Double == 0
        || original["background"] as? String == "transparent")
    XCTAssertEqual(original["opacity"] as? Double, 1)
    try await submit("Switch off Doppio's subtitles.", shown: false)
    try await submit("What is the capital of France?", shown: false)
    XCTAssertFalse(model.reply.isEmpty)
    try await submit("Bring your captions back.", shown: true)
    XCTAssertEqual(visible.first?["background"] as? String, original["background"] as? String)
    for key in ["x", "y", "background_opacity", "opacity"] {
      XCTAssertEqual(visible.first?[key] as? Double, original[key] as? Double)
    }
    model.cancelTask()
    XCTAssertTrue(visible.isEmpty)
  }

  /// Standalone integration path. It never connects to the real desktop writer or microphone.
  @MainActor func testDesktopLabels() async throws {
    try XCTSkipUnless(
      ProcessInfo.processInfo.environment["DOPPIO_LIVE_TEST"] == "1",
      "Live test requires opt-in and provider credentials")
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity())
    let previousVoice = model.voice
    model.voice = false
    model.routineActions = false
    defer {
      model.quit()
      model.voice = previousVoice
    }
    var frames = [[Message]]()
    model.draw = { marks, _ in frames.append(marks) }
    XCTAssertTrue(model.checkDesktopAccess())
    model.prepareDesktopLaunch()
    model.connect()
    func wait(_ condition: () -> Bool) async throws {
      let deadline = ProcessInfo.processInfo.systemUptime + 40
      while !condition() && ProcessInfo.processInfo.systemUptime < deadline {
        try await Task.sleep(for: .milliseconds(10))
      }
      if !condition() { throw Failure(model.status) }
    }
    try await wait { model.ready }
    XCTAssertTrue(model.active && model.share && !model.mic)
    let requests = [
      "Show the word Espresso on my desktop as a cream label at size 26.",
      "Make that red.", "Make it much bigger.", "Remove it.",
    ]
    for request in requests {
      let n = frames.count
      let t = ProcessInfo.processInfo.systemUptime
      model.draft = request
      model.submit()
      try await wait { frames.count > n || (!model.busy && model.status.contains("·")) }
      guard frames.count > n else {
        XCTFail("No marks. \(model.status)")
        return
      }
      let marks = Marks(items: frames[n]).frame(width: 800, height: 500)
      let renderer = ImageRenderer(content: marks)
      let image = try XCTUnwrap(renderer.cgImage)
      XCTAssertEqual(image.width, 800)
      print(
        "Live label \(n+1) through render \(Int((ProcessInfo.processInfo.systemUptime-t)*1000)) ms")
    }
    let items = try frames.prefix(3).map { try XCTUnwrap($0.first) }
    XCTAssertEqual(Set(items.compactMap { $0["id"] as? String }).count, 1)
    XCTAssertEqual(items[1]["color"] as? String, "red")
    XCTAssertGreaterThan(items[2]["size"] as? Int ?? 0, items[1]["size"] as? Int ?? 0)
    XCTAssertTrue(frames[3].isEmpty)
  }
}
