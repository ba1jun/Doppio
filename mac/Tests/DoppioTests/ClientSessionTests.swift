import XCTest

@testable import Doppio

/// Offline event delivery. Never connect a service, start a sensor or launch an application.
final class ClientSessionTests: XCTestCase {
  @MainActor private func listeningSession() -> Companion {
    let model = Companion()
    model.active = true
    model.mic = true
    model.receive(["event": "invalidate", "epoch": 0, "turn": 1])
    model.receive(["event": "listening", "epoch": 0, "turn": 1])
    return model
  }

  @MainActor func testSpeechReadoutTracksTwoCommittedTurnsOnly() {
    let model = listeningSession()
    model.receive(["event": "partial", "epoch": 0, "turn": 1, "text": "tentative"])
    XCTAssertTrue(model.recentUtterances.isEmpty)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "utterance", "epoch": 0, "turn": 2, "text": "  First command "])
    model.receive(["event": "status", "epoch": 0, "turn": 2, "message": "Thinking…"])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "A reply"])
    model.receive(["event": "utterance", "epoch": 0, "turn": 2, "text": "duplicate"])
    XCTAssertEqual(model.recentUtterances, ["First command"])
    XCTAssertTrue(model.compact)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3])
    XCTAssertTrue(model.reply.isEmpty)
    XCTAssertTrue(model.partial.isEmpty)
    model.receive(["event": "partial", "epoch": 0, "turn": 3, "text": "provisional correction"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 4])
    model.receive(["event": "utterance", "epoch": 0, "turn": 4, "text": "换成蓝色"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3])
    model.receive(["event": "utterance", "epoch": 0, "turn": 3, "text": "stale"])
    model.receive(["event": "reply", "epoch": 0, "turn": 3, "text": "obsolete"])
    model.receive(["event": "utterance", "epoch": 1, "turn": 4, "text": "wrong epoch"])
    XCTAssertTrue(model.reply.isEmpty)
    XCTAssertEqual(model.recentUtterances, ["换成蓝色", "First command"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 5])
    model.receive(["event": "utterance", "epoch": 0, "turn": 5, "text": "   "])
    XCTAssertEqual(model.recentUtterances.count, 2)
    let long = String(repeating: "あ", count: 500)
    model.receive(["event": "utterance", "epoch": 0, "turn": 5, "text": long])
    XCTAssertEqual(model.recentUtterances, [String(long.prefix(239)) + "…", "换成蓝色"])
    model.receive(["event": "idle", "epoch": 0, "turn": 5])
    XCTAssertEqual(model.recentUtterances.count, 2)
  }

  @MainActor func testPhysicalTakeoverWaitsForMatchingBarrier() {
    let model = listeningSession()
    model.takeControl()
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "obsolete"])
    XCTAssertTrue(model.reply.isEmpty)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3, "takeover": 1])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 4])
    model.receive(["event": "utterance", "epoch": 0, "turn": 4, "text": "a correction"])
    XCTAssertTrue(model.active && model.listening)
    XCTAssertEqual(model.recentUtterances, ["a correction"])
  }

  @MainActor func testPrivacyChangesAndCancellationEraseSpeech() {
    for operation in ["clear", "cancel", "pause", "stop", "micOff", "micError"] {
      let model = listeningSession()
      let message: Message = ["event": "utterance", "epoch": 0, "turn": 1, "text": "A command"]
      model.receive(message)
      XCTAssertEqual(model.recentUtterances.count, 1)
      model.receive(["event": "partial", "epoch": 0, "turn": 1, "text": "in progress"])
      switch operation {
      case "clear": model.clearSpeechReadout()
      case "cancel": model.cancelTask()
      case "pause": model.pause()
      case "stop": model.stop()
      case "micOff": model.mic = false
      default: model.receive(["event": "mic_error", "epoch": 0, "turn": 1])
      }
      model.receive(message)
      XCTAssertTrue(model.recentUtterances.isEmpty, operation)
      XCTAssertTrue(model.partial.isEmpty, operation)
    }
  }

  @MainActor func testNonVoiceAndUncommittedInputStayOutOfReadout() {
    let model = Companion(
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity())
    model.ready = true
    let speak = model.voice
    model.voice = false
    defer {
      model.stop()
      model.voice = speak
    }
    model.start()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "wrong mode"])
    model.mic = true
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "before listening"])
    model.receive(["event": "listening", "epoch": 1, "turn": 1])
    model.draft = "typed input"
    model.submit()
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "superseded"])
    model.receive(["event": "invalidate", "epoch": 1, "turn": 2])
    model.receive(["event": "status", "epoch": 1, "turn": 2, "message": "Thinking…"])
    XCTAssertTrue(model.recentUtterances.isEmpty)
  }

  @MainActor func testPremiereUsesVerifiedVersionThenLegacyIdentifier() {
    let version = "com.adobe.PremierePro.27"
    let legacy = "com.adobe.PremierePro"
    let url = URL(fileURLWithPath: "/Applications/Premiere.app")
    var lookedUp: [String] = []
    let preferred = Adapters.installed(
      "premiere",
      locate: {
        lookedUp.append($0)
        return url
      }, identify: { _ in version })
    XCTAssertEqual(lookedUp, [version])
    XCTAssertEqual(preferred?.id, version)
    XCTAssertEqual(preferred?.url, url)
    let fallback = Adapters.installed(
      "premiere", locate: { $0 == legacy ? url : nil }, identify: { _ in legacy })
    XCTAssertEqual(fallback?.id, legacy)
    XCTAssertNil(
      Adapters.installed("premiere", locate: { _ in url }, identify: { _ in version + ".beta" }))
    XCTAssertNil(Adapters.installed("premiere", locate: { _ in nil }))
    XCTAssertNil(
      Adapters.installed(
        version,
        locate: { _ in
          XCTFail("Not an app key")
          return url
        }))
  }
}
