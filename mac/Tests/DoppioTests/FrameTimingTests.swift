import AppKit
import CoreAudio
import XCTest

@testable import Doppio

final class FrameTimingTests: XCTestCase {
  private let screen = Surface(
    app: "test", pid: 1, id: 3, bounds: CGRect(x: 0, y: 0, width: 200, height: 100))

  private func wire(_ message: Message) throws -> Message {
    let bytes = try JSONSerialization.data(withJSONObject: message)
    return try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? Message)
  }

  func testDisplayTimeAndPostUseOneTimebase() throws {
    let first = HostClock.nowNS
    let sample = mach_absolute_time()
    let captured = try XCTUnwrap(HostClock.captureNS(sample))
    XCTAssertGreaterThanOrEqual(captured, first)
    XCTAssertLessThanOrEqual(captured, HostClock.nowNS)
    // Delayed encoding or publication cannot move this observation into the future.
    XCTAssertEqual(HostClock.captureNS(sample, now: sample + 100_000), captured)
    XCTAssertNil(HostClock.captureNS(nil))
    XCTAssertNil(HostClock.captureNS(0))
    XCTAssertNil(HostClock.captureNS(sample + 1, now: sample))
  }

  func testEarlyJPEGWaitsOnceAndPublishesItsOriginalClockAfterDuplicates() throws {
    let samples = DisplaySampleBuffer()
    let now = mach_absolute_time()
    let ticks = now + AudioConvertNanosToHostTime(7_000_000)
    let image = Data([1, 2, 3])
    let digest = Data([10])
    var callbacks: [() -> Void] = []
    var wakes = 0
    func check(_ time: UInt64) -> Bool {
      samples.deferIfEarly(
        now: time,
        schedule: { delay, work in
          XCTAssertEqual(delay, Int(AudioConvertHostTimeToNanos(ticks - time)))
          callbacks.append(work)
        }, wake: { wakes += 1 })
    }
    samples.receive(image, digest: digest, ticks: ticks, now: now)
    XCTAssertTrue(check(now))
    XCTAssertNil(HostClock.captureNS(samples.latest?.displayTicks, now: now))
    samples.receive(image, digest: digest, ticks: ticks + 100, now: now + 1)
    XCTAssertTrue(check(now + 1))
    XCTAssertEqual(callbacks.count, 1)
    XCTAssertEqual(wakes, 0)
    callbacks[0]()
    XCTAssertEqual(wakes, 1)
    // Even an early timer must wait for the actual display time.
    XCTAssertTrue(check(ticks - 1))
    XCTAssertEqual(callbacks.count, 2)
    callbacks[1]()
    XCTAssertEqual(wakes, 2)
    XCTAssertFalse(check(ticks))
    samples.receive(image, digest: digest, ticks: ticks + 800, now: ticks + 1000)
    XCTAssertFalse(check(ticks + 1000))
    let sample = try XCTUnwrap(samples.latest)
    let snap = Snapshot(
      surface: screen, digest: sample.digest, time: 0, seq: 1,
      capturedAtNS: HostClock.captureNS(sample.displayTicks, now: ticks + 1000))
    let message = try wire(snap.message(epoch: 2, image: sample.image))
    XCTAssertEqual(message["captured_at_ns"] as? UInt64, AudioConvertHostTimeToNanos(ticks))
    XCTAssertEqual(message["image"] as? String, image.base64EncodedString())
    XCTAssertNil(snap.message(epoch: 2, image: Data())["captured_at_ns"])
  }

  func testReplacementResetAndIndependentPublicationInvalidateQueuedCallbacks() throws {
    let samples = DisplaySampleBuffer()
    let now = mach_absolute_time()
    let ticks = now + AudioConvertNanosToHostTime(4_000_000)
    var callbacks: [() -> Void] = []
    var wakes = 0
    func queue(_ byte: UInt8, _ stamp: UInt64) {
      samples.receive(Data([byte]), digest: Data([byte]), ticks: stamp, now: now)
      XCTAssertTrue(
        samples.deferIfEarly(
          now: now, schedule: { _, work in callbacks.append(work) }, wake: { wakes += 1 }))
    }
    queue(1, ticks)
    queue(2, ticks + 1)
    callbacks[0]()
    XCTAssertEqual(wakes, 0)
    callbacks[1]()
    XCTAssertEqual(wakes, 1)
    queue(3, ticks + 2)
    samples.reset()
    XCTAssertNil(samples.latest)
    // The first image in a replacement stream can have identical pixels.
    queue(3, ticks + 3)
    callbacks[2]()
    XCTAssertEqual(wakes, 1)
    XCTAssertEqual(samples.latest?.displayTicks, ticks + 3)
    XCTAssertFalse(samples.deferIfEarly(now: ticks + 3, wake: { XCTFail("Already displayed") }))
    callbacks[3]()
    XCTAssertEqual(wakes, 1)
  }

  func testOnlyBoundedFutureClockValuesCanWaitAndInvalidSamplesStayUnstamped() {
    let now = mach_absolute_time()
    let bound = AudioConvertNanosToHostTime(32_000_000)
    for stamp: UInt64? in [nil, 0, now + bound + 1, UInt64.max] {
      let samples = DisplaySampleBuffer()
      samples.receive(Data([1]), digest: Data([9]), ticks: stamp, now: now)
      XCTAssertFalse(
        samples.deferIfEarly(
          now: now, schedule: { _, _ in XCTFail("Unbounded wait") },
          wake: { XCTFail("Unexpected callback") }))
      samples.receive(Data([1]), digest: Data([9]), ticks: now + bound, now: now + bound)
      XCTAssertNil(samples.latest?.displayTicks)
    }
    let samples = DisplaySampleBuffer()
    samples.receive(Data([1]), digest: Data([9]), ticks: now + bound, now: now)
    XCTAssertTrue(
      samples.deferIfEarly(
        now: now, schedule: { ns, _ in XCTAssertLessThanOrEqual(ns, 32_000_000) },
        wake: { XCTFail("Unexpected callback") }))
    samples.receive(Data([2]), digest: Data([8]), ticks: now, now: now)
    XCTAssertFalse(samples.deferIfEarly(now: now, wake: { XCTFail("Unexpected callback") }))
    XCTAssertEqual(samples.latest?.displayTicks, now)
  }

  func testOnlyImageBytesIntroduceCaptureTime() throws {
    let instant: UInt64 = 9_007_199_254_740_993
    let frame = Snapshot(
      surface: screen, digest: Data(), time: 99, seq: 12, capturedAtNS: instant)
    let message = try wire(frame.message(epoch: 4, image: Data([1, 2])))
    XCTAssertEqual(message["captured_at_ns"] as? UInt64, instant)
    XCTAssertEqual(message["seq"] as? Int, 12)
    XCTAssertEqual(message["epoch"] as? Int, 4)
    XCTAssertEqual(message["window"] as? String, screen.identity)
    let heartbeat = try wire(frame.message(epoch: 4, image: Data()))
    XCTAssertEqual(heartbeat["image"] as? String, "")
    XCTAssertNil(heartbeat["captured_at_ns"])
    let unstamped = Snapshot(surface: screen, digest: Data(), time: 99, seq: 13)
    XCTAssertNil(unstamped.message(epoch: 4, image: Data([1]))["captured_at_ns"])
  }

  func testReceiptCarriesOnlyTheSuccessfulInputTime() throws {
    let instant: UInt64 = 9_007_199_254_740_993
    let input = InputReceipt(id: "abc", result: "ok", info: "dispatched", postedAtNS: instant)
    let message = try wire(input.message(epoch: 4))
    XCTAssertEqual(message["posted_at_ns"] as? UInt64, instant)
    XCTAssertEqual(message["id"] as? String, "abc")
    XCTAssertEqual(message["epoch"] as? Int, 4)
    let denied = InputReceipt(id: "xyz", result: "denied", info: "", postedAtNS: instant)
    XCTAssertNil(denied.message(epoch: 4)["posted_at_ns"])
    let lease = InputReceipt(id: "def", result: "ok", info: "permission", postedAtNS: nil)
    XCTAssertNil(lease.message(epoch: 4)["posted_at_ns"])
  }

  @MainActor func testExpiredFrameNeverProducesAnInputTime() throws {
    let gate = Gate(Capture())
    var result: InputReceipt?
    gate.onReceipt = { result = $0 }
    gate.propose(["id": "stale", "seq": 1, "window": screen.identity, "action": ["op": "click"]])
    let denied = try XCTUnwrap(result)
    XCTAssertNotEqual(denied.result, "ok")
    XCTAssertNil(denied.postedAtNS)
  }
}
