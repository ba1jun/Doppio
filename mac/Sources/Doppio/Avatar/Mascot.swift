import SwiftUI

/// A single motion sample feeds both the native character and imported vector parts.
struct AvatarPose {
  let state: AvatarState
  let lift, tilt, gazeX, gazeY, eyeOpening, ear, voice, tap, pulse: CGFloat
  let phase: Double

  init(_ state: AvatarState, energy: Double, time: Double, reduceMotion: Bool = false) {
    self.state = state
    let still = reduceMotion || state == .paused
    let t = still || !time.isFinite ? 0 : time
    phase = t
    let level = still || !energy.isFinite ? 0 : min(max(energy, 0), 1)
    let breath = sin(t * 2.15)
    let active = state == .working
    let listens = state == .listening
    let speaks = state == .speaking
    let blink = abs(t.truncatingRemainder(dividingBy: 4.35) - 3.95)
    let lids = min(1, max(0.08, (blink - 0.035) * 13))
    eyeOpening = state == .paused ? 0.12 : lids * (listens ? 1.1 : active ? 0.8 : 1)
    voice = speaks ? 0.26 + 0.5 * level + 0.24 * abs(sin(t * 10)) : 0
    tap = active ? pow(max(0, sin(8 * t)), 3) : 0
    ear = listens ? 0.45 + 0.35 * level + 0.2 * cos(5 * t) : 0
    pulse = 0.5 + 0.5 * cos(t * (active ? 9 : 4))
    lift = state == .paused ? 2 : -1.65 * breath - 1.5 * ear - 1.2 * voice + tap
    switch state {
    case .thinking:
      tilt = -6 + 2 * breath
      gazeX = -2.1 + 1.4 * sin(t * 2.3)
      gazeY = -3
    case .working:
      tilt = 3 - 3 * tap
      gazeX = 1.4 + 2.5 * sin(t * 4)
      gazeY = 2
    case .listening:
      tilt = 3 * cos(t * 1.85) - 2.5 * level
      gazeX = 0.65 * sin(t * 2)
      gazeY = -0.5
    case .speaking:
      tilt = 3 * sin(t * 3.25)
      gazeX = 0
      gazeY = voice * 0.65
    case .review:
      tilt = 7 + breath
      gazeX = 0
      gazeY = 2.3
    case .idle, .paused:
      tilt = 1.8 * sin(t * 1.3)
      gazeX = 1.8 * pow(sin(t * 1.4), 5)
      gazeY = 0
    }
  }

  func moveHead(_ g: inout GraphicsContext) {
    g.translateBy(x: 50, y: 58 + lift)
    g.rotate(by: .degrees(tilt))
    g.translateBy(x: -50, y: -58)
  }

  func render(_ avatar: AvatarDefinition, in context: GraphicsContext) {
    for layer in avatar.layers where layer.states.contains(state) {
      var g = context
      let p = layer.center
      if layer.part != .fixed { moveHead(&g) }
      g.translateBy(x: p.x, y: p.y)
      switch layer.part {
      case .fixed, .shell: break
      case .ear: g.scaleBy(x: 1 + 0.09 * ear, y: 1 + 0.15 * ear)
      case .eye:
        g.translateBy(x: gazeX, y: gazeY)
        g.scaleBy(x: 1, y: eyeOpening)
      case .mouth: g.scaleBy(x: 1 + voice * 0.25, y: 1 + voice * 1.2)
      case .hand: g.translateBy(x: 0, y: 2.5 * tap)
      case .pointer:
        g.translateBy(x: state == .working ? gazeX * 1.3 : 0, y: tap * 3)
        g.rotate(by: .degrees(-8 * tap))
      case .light: g.opacity = 0.45 + 0.55 * pulse
      }
      g.translateBy(x: -p.x, y: -p.y)
      g.fill(layer.path, with: .color(layer.fill))
      if let ink = layer.stroke {
        g.stroke(
          layer.path, with: .color(ink),
          style: StrokeStyle(lineWidth: layer.width, lineJoin: .round))
      }
    }
  }
}

struct Mascot: View {
  let state: AvatarState
  let energy: Double
  var avatar: Avatar = .standard
  /// Overrides the timeline for static icon rendering, recording and tests.
  var time: TimeInterval? = nil
  @Environment(\.accessibilityReduceMotion) private var reduced

  private func frame(at seconds: TimeInterval) -> some View {
    let pose = AvatarPose(
      state, energy: energy, time: seconds, reduceMotion: time == nil && reduced)
    return Canvas { context, size in
      let side = min(size.width, size.height)
      context.translateBy(x: (size.width - side) / 2, y: (size.height - side) / 2)
      context.scaleBy(x: side / 100, y: side / 100)
      switch avatar {
      case .custom(let item): pose.render(item, in: context)
      case .standard: DoppioMouse(pose: pose, dark: false).draw(in: context)
      case .roast: DoppioMouse(pose: pose, dark: true).draw(in: context)
      }
    }
  }

  var body: some View {
    Group {
      if let time {
        frame(at: time)
      } else if reduced || state == .paused {
        frame(at: 0)
      } else {
        TimelineView(.animation(minimumInterval: 1 / (state == .idle ? 12.0 : 24.0))) { tick in
          frame(at: tick.date.timeIntervalSinceReferenceDate)
        }
      }
    }.accessibilityLabel("\(avatar.id), \(state.title)")
  }
}
