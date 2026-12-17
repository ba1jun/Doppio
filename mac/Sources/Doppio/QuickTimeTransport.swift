import AppKit
import Carbon
import CryptoKit

/// The reviewed interval and document never leave the Mac. A transport command
/// cannot broaden either the search or the number of exposures the user approved.
struct MovieBinding: Equatable {
  let identity: Data
  let duration: Double

  func interval(_ action: Message) throws -> ClosedRange<Double> {
    let start = action["start"] as? Double ?? 0
    let end = action["end"] as? Double ?? duration
    guard duration.isFinite, duration > 0, start.isFinite, end.isFinite, start >= 0,
      start < min(end, duration, 86400), end <= 86400 || action["end"] as? Double == nil
    else { throw Failure("Invalid movie interval") }
    return start...min(end, duration, 86400)
  }

  static func time(_ display: String) -> Double? {
    let fields = display.split(separator: ":", omittingEmptySubsequences: false)
    guard (2...3).contains(fields.count),
      fields.allSatisfy({
        !$0.isEmpty && $0.count <= 3 && $0.allSatisfy({ $0.isASCII && $0.isNumber })
      }),
      fields.dropFirst().allSatisfy({ $0.count == 2 && (Int($0) ?? 60) < 60 })
    else { return nil }
    return fields.reduce(0.0) { 60 * $0 + (Double($1) ?? 0) }
  }
}

/// Use the actual player window. There is no file access, shell command,
/// synthetic click, or alternate writer if the reviewed controls disappear.
struct QuickTimeTransport {
  private let app: AXUIElement
  private let window: AXUIElement
  private let timeline: AXUIElement
  private let playback: AXUIElement
  private let target: Surface
  let movie: MovieBinding

  private static func document(_ window: AXUIElement) throws -> Data {
    guard
      let name = (Accessibility.attribute(window, kAXDocumentAttribute) as? String)
        ?? (Accessibility.attribute(window, kAXTitleAttribute) as? String), !name.isEmpty
    else { throw Failure("No QuickTime document") }
    return Data(SHA256.hash(data: Data(name.utf8)))
  }

  private static func bounds(_ window: AXUIElement) -> CGRect? {
    guard let origin = Accessibility.attribute(window, kAXPositionAttribute),
      let dimensions = Accessibility.attribute(window, kAXSizeAttribute),
      CFGetTypeID(origin) == AXValueGetTypeID(), CFGetTypeID(dimensions) == AXValueGetTypeID()
    else { return nil }
    var rect = CGRect.zero
    guard AXValueGetValue(origin as! AXValue, .cgPoint, &rect.origin),
      AXValueGetValue(dimensions as! AXValue, .cgSize, &rect.size)
    else { return nil }
    return rect
  }

  private static func resolve(_ target: Surface) throws -> Self {
    guard target.app == "com.apple.QuickTimePlayerX", AXIsProcessTrusted(),
      !IsSecureEventInputEnabled()
    else { throw Failure("Select QuickTime Player") }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.04)
    guard let root = Accessibility.attribute(app, kAXFocusedWindowAttribute),
      CFGetTypeID(root) == AXUIElementGetTypeID()
    else { throw Failure("Select the movie window") }
    let window = root as! AXUIElement
    guard bounds(window) == target.bounds else { throw Failure("Movie window moved") }
    var queue = [window]
    var sliders = [AXUIElement]()
    var toggles = [AXUIElement]()
    var displayed: Double?
    var index = 0
    let deadline = ProcessInfo.processInfo.systemUptime + 0.35
    while index < queue.count {
      guard index < 128, ProcessInfo.processInfo.systemUptime < deadline else {
        throw Failure("QuickTime controls busy")
      }
      let item = queue[index]
      index += 1
      let role = Accessibility.attribute(item, kAXRoleAttribute) as? String
      let label =
        (Accessibility.attribute(item, kAXDescriptionAttribute) as? String
        ?? Accessibility.attribute(item, kAXTitleAttribute) as? String ?? "").lowercased()
      if role == "AXSlider", ["timeline", "时间线", "时间轴"].contains(label) {
        sliders.append(item)
      } else if ["play/pause", "播放/暂停", "播放／暂停"].contains(label) {
        toggles.append(item)
      } else if ["duration", "持续时间", "时长"].contains(label),
        let text = Accessibility.attribute(item, kAXValueAttribute) as? String
      {
        displayed = MovieBinding.time(text)
      } else if role == "AXSheet" {
        throw Failure("Close the sheet before searching")
      } else if role == "AXWindow" || role == "AXGroup" || role == "AXToolbar" {
        if let children = Accessibility.attribute(item, kAXChildrenAttribute) as? [AXUIElement] {
          queue.append(contentsOf: children.prefix(129))
        }
      }
    }
    guard sliders.count == 1, toggles.count == 1 else {
      throw Failure("QuickTime timeline or play control unavailable")
    }
    let slider = sliders[0]
    let maximum = (Accessibility.attribute(slider, kAXMaxValueAttribute) as? NSNumber)?.doubleValue
    guard let duration = maximum ?? displayed, duration.isFinite, duration > 0,
      displayed.map({ abs($0 - duration) <= 1.01 }) ?? true
    else { throw Failure("Check QuickTime duration display") }
    let movie = MovieBinding(identity: try document(window), duration: duration)
    return Self(
      app: app, window: window, timeline: slider, playback: toggles[0],
      target: target, movie: movie)
  }

  @MainActor static func open(_ target: Surface) async throws -> Self {
    let result = try await Task.detached(priority: .userInitiated) { try resolve(target) }.value
    try result.check()
    return result
  }

  @MainActor private func check() throws {
    try Task.checkCancellation()
    guard Surface.front() == target, AXIsProcessTrusted(), CGPreflightScreenCaptureAccess(),
      !IsSecureEventInputEnabled(),
      let focused = Accessibility.attribute(app, kAXFocusedWindowAttribute),
      CFEqual(window, focused), try Self.document(window) == movie.identity
    else { throw Failure("QuickTime document changed") }
  }

  private func playing() throws -> Bool {
    guard let value = Accessibility.attribute(playback, kAXValueAttribute) as? NSNumber,
      value == 0 || value == 1
    else { throw Failure("Unknown playback state") }
    return value.boolValue
  }

  @MainActor private func setPlayback(_ requested: Bool) async throws {
    if try playing() == requested { return }
    try check()
    guard AXUIElementPerformAction(playback, kAXPressAction as CFString) == .success else {
      throw Failure("Playback command failed")
    }
    for _ in 0..<5 {
      try await Task.sleep(for: .milliseconds(32))
      try check()
      if try playing() == requested { return }
    }
    throw Failure("Check the playback state")
  }

  @MainActor func seek(_ seconds: Double, play: Bool) async throws -> String {
    guard seconds.isFinite, (0...min(movie.duration, 86400)).contains(seconds) else {
      throw Failure("Invalid seek time")
    }
    try await setPlayback(false)
    try check()
    guard
      AXUIElementSetAttributeValue(
        timeline, kAXValueAttribute as CFString,
        NSNumber(value: seconds)) == .success
    else { throw Failure("QuickTime seek unavailable") }
    // Slider readback can be quantized by timeline width. Never claim
    // frame accuracy from this value. The policy separately inspects pixels.
    for _ in 0..<6 {
      try await Task.sleep(for: .milliseconds(25))
      try check()
      if let value = Accessibility.attribute(timeline, kAXValueAttribute) as? NSNumber,
        abs(seconds - value.doubleValue) <= min(2.0, max(0.1, movie.duration / 250))
      {
        try await setPlayback(play)
        return "seconds \(value.doubleValue) of \(movie.duration) playing \(play)"
      }
    }
    throw Failure("Seek landing unconfirmed")
  }
}
