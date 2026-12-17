import SwiftUI

/// Two soft lobes share one outline. The same contour works at Dock and menu-bar sizes.
struct DoppioMouse {
  let pose: AvatarPose
  let dark: Bool
  static let paper = Color(avatarRGB: 0xFFFCF2)
  static let ink = Color(avatarRGB: 0x4346EB)

  static func silhouette(left: CGFloat = 0, right: CGFloat = 0) -> Path {
    var path = Path()
    path.move(to: .init(x: 50, y: 26))
    path.addCurve(
      to: .init(x: 28, y: 14 - left),
      control1: .init(x: 44, y: 26), control2: .init(x: 40, y: 14 - left))
    path.addCurve(
      to: .init(x: 5, y: 58),
      control1: .init(x: 12, y: 14 - left), control2: .init(x: 5, y: 39))
    path.addCurve(
      to: .init(x: 50, y: 86),
      control1: .init(x: 5, y: 79), control2: .init(x: 22, y: 86))
    path.addCurve(
      to: .init(x: 95, y: 58),
      control1: .init(x: 78, y: 86), control2: .init(x: 95, y: 79))
    path.addCurve(
      to: .init(x: 72, y: 14 - right),
      control1: .init(x: 95, y: 39), control2: .init(x: 88, y: 14 - right))
    path.addCurve(
      to: .init(x: 50, y: 26),
      control1: .init(x: 60, y: 14 - right), control2: .init(x: 56, y: 26))
    path.closeSubpath()
    return path
  }

  func draw(in context: GraphicsContext) {
    var g = context
    pose.moveHead(&g)
    let tilt = pose.state == .review ? 7.0 : 0
    let work = pose.state == .working
    let hop = work ? 5 * sin(8 * pose.phase) : 0
    let outline = Self.silhouette(
      left: 9 * pose.ear + hop,
      right: 9 * pose.ear - hop + tilt)
    let body = dark ? Color(avatarRGB: 0x33242C) : Self.ink
    let face = dark ? Color(avatarRGB: 0xFFE0AD) : Self.paper
    g.fill(outline, with: .color(body))
    g.translateBy(x: 50 + pose.gazeX * 1.65, y: 53 + pose.gazeY * 1.4 + 2 * pose.tap)
    for x: CGFloat in [-13, 13] {
      let height = max(3, 15 * pose.eyeOpening)
      let eye = Path(
        roundedRect: CGRect(x: x - 5, y: -height / 2, width: 10, height: height),
        cornerRadius: min(5, height / 2))
      g.fill(eye, with: .color(face))
    }
    if pose.state == .speaking {
      let height = 4 + 10 * pose.voice
      g.fill(
        Path(ellipseIn: CGRect(x: -5, y: 8 - height / 4, width: 10, height: height)),
        with: .color(face))
    } else if pose.state == .idle || pose.state == .listening {
      var smile = Path()
      smile.move(to: .init(x: -4.5, y: 8))
      smile.addQuadCurve(to: .init(x: 4.5, y: 8), control: .init(x: 0, y: 14.5))
      g.stroke(smile, with: .color(face), style: StrokeStyle(lineWidth: 3.5, lineCap: .round))
    }
  }
}
