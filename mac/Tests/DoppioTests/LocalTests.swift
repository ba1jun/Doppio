import AppKit
import SwiftUI
import XCTest

@testable import Doppio

final class LocalTests: XCTestCase {
  let screen = Surface(
    app: "test", pid: 1, id: 22, bounds: CGRect(x: -800, y: 80, width: 801, height: 601))

  func testCoordinates() {
    XCTAssertEqual(screen.point(["x": 0.5, "y": 0.25]), CGPoint(x: -400, y: 230))
    XCTAssertNil(screen.point(["x": 1.0001, "y": 0.0]))
    XCTAssertNil(screen.point(["x": Double.nan, "y": 0.0]))
  }

  func testPermissionBoundToOperationTimeAndSurface() {
    let frame = Snapshot(surface: screen, digest: Data(), time: 1, seq: 1)
    let moved = Surface(app: "test", pid: 1, id: 23, bounds: screen.bounds)
    let lease = Lease(kind: "play", window: screen, until: 1.5)
    XCTAssertTrue(lease.allows("move", frame, at: 1.2))
    XCTAssertFalse(lease.allows("hit", frame, at: 1.2))
    XCTAssertFalse(lease.allows("move", frame, at: 1.5))
    XCTAssertFalse(
      lease.allows("move", Snapshot(surface: moved, digest: Data(), time: 1, seq: 2), at: 1.1))
    XCTAssertFalse(Lease(kind: "track", window: screen, until: 60).allows("hit", frame, at: 2.1))
  }

  @MainActor func testPanel() throws {
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = Companion(
      defaults: defaults, capture: IsolatedCapture(), activity: IsolatedActivity(),
      audio: IsolatedAudio())
    let bar = Bar(model: model, resize: { _ in })
    let view = NSHostingView(rootView: bar)
    let size = view.fittingSize
    XCTAssertGreaterThan(size.height, 50)
    XCTAssertLessThan(size.height, 75)
    XCTAssertEqual(size.width, 261, accuracy: 2)
    if let path = ProcessInfo.processInfo.environment["DOPPIO_PREVIEW"] {
      func save(_ name: String) throws {
        let host = NSHostingView(rootView: bar)
        host.frame = NSRect(origin: .zero, size: host.fittingSize)
        let window = NSWindow(
          contentRect: host.frame, styleMask: .borderless, backing: .buffered, defer: false)
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: bitmap)
        try bitmap.representation(using: .png, properties: [:])?.write(
          to: URL(fileURLWithPath: path + "-" + name + ".png"))
      }
      try save("idle")
      model.active = true
      model.scope = "Preview"
      model.mic = true
      model.listening = true
      model.level = 0.65
      try save("voice")
      model.compact = true
      try save("compact")
      model.pause()
      try save("paused")
      model.draft = "New task"
      try save("draft")
    }
  }

  func testScopedLease() {
    let t = Snapshot(surface: screen, digest: Data(), time: 1, seq: 5)
    let p = Lease(kind: "round", window: screen, until: 7, remaining: 1)
    XCTAssertFalse(p.allows("move", t, at: 1.4))
    XCTAssertFalse(p.allows("photo", t, at: 4))
    XCTAssertTrue(p.allows("photo", t, at: 1.4))
    XCTAssertFalse(
      Lease(kind: "scan", window: screen, until: 7, remaining: 0).allows("sample", t, at: 1.5))
  }

  func testMovieRangeAndDisplayUnits() throws {
    let movie = MovieBinding(identity: Data([1]), duration: 18)
    XCTAssertEqual(MovieBinding.time("01:02:03"), 3723)
    XCTAssertEqual(MovieBinding.time("02:05"), 125)
    for value in ["NaN", "-0:30", "0:60", "1::20", "03:0", "01:02:03:04"] {
      XCTAssertNil(MovieBinding.time(value))
    }
    XCTAssertEqual(try movie.interval(["start": 3.5, "end": 22.0]), 3.5...18.0)
    XCTAssertThrowsError(try movie.interval(["start": 18.0]))
    XCTAssertThrowsError(try movie.interval(["start": 2.0, "end": 1.0]))
    XCTAssertThrowsError(try movie.interval(["start": Double.nan]))
    XCTAssertThrowsError(try movie.interval(["end": Double.infinity]))
    XCTAssertNotEqual(movie, MovieBinding(identity: Data([2]), duration: 18))
  }

  func testMovieGrantLimitsSeeksToReviewedRangeAndPausedState() {
    let frame = Snapshot(surface: screen, digest: Data(), time: 1, seq: 12)
    var grant = Lease(
      kind: "scan", window: screen, until: 6, remaining: 1,
      movie: MovieBinding(identity: Data([1]), duration: 22), interval: 8.0...10.0)
    let valid: Message = ["op": "sample", "seconds": 9.0]
    XCTAssertTrue(grant.permitsSample(valid, frame: frame, at: 1.5))
    XCTAssertFalse(grant.permitsSample(valid, frame: frame, at: 2.6))
    for data: Message in [
      ["op": "sample", "seconds": 7.9], ["op": "sample", "seconds": 10.1],
      ["op": "video", "seconds": 9.0], ["op": "sample", "seconds": Double.nan],
      ["op": "sample", "seconds": 9.0, "play": true],
    ] { XCTAssertFalse(grant.permitsSample(data, frame: frame, at: 1.5)) }
    grant.remaining -= 1
    XCTAssertFalse(grant.permitsSample(valid, frame: frame, at: 1.5))
  }
}
