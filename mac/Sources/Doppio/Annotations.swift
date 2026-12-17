import SwiftUI

/// Resolve portable sRGB values without interpreting a model-supplied string as markup.
enum MarkInk {
  private static let palette: [String: UInt32] = [
    "cream": 0xFFF9EF, "white": 0xFFFFFF, "black": 0x000000, "navy": 0x162446,
    "red": 0xFF534F, "blue": 0x2352AC, "green": 0x55DE9C, "yellow": 0xFFDF50,
    "orange": 0xFF913D, "purple": 0x6237B8, "pink": 0xFF83C4, "teal": 0x11ADA5,
    "cyan": 0x4DE4FF, "gray": 0x919398, "brown": 0x83462A,
  ]

  static func rgb(_ name: String?) -> UInt32? {
    guard let name else { return nil }
    if let value = palette[name] { return value }
    guard name.utf8.count == 7, name.first == "#",
      name.dropFirst().allSatisfy({ $0.isASCII && $0.isHexDigit })
    else { return nil }
    return UInt32(name.dropFirst(), radix: 16)
  }

  static func paint(_ value: UInt32) -> Color {
    Color(
      .sRGB, red: Double(value >> 16) / 255, green: Double((value >> 8) & 255) / 255,
      blue: Double(value & 255) / 255)
  }

  static func dark(_ value: UInt32) -> Bool {
    func linear(_ byte: UInt32) -> Double {
      let v = Double(byte & 255) / 255
      return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
    }
    return 0.2126 * linear(value >> 16) + 0.7152 * linear(value >> 8) + 0.0722 * linear(value)
      < 0.18
  }
}

/// Build hollow shapes in the shared window's top-left coordinate system.
/// A callout gets its own layout pass, so the words never displace the target.
struct AnnotationGlyph {
  let path: Path
  let anchor: UnitPoint
  let clearance: CGRect
  let width: CGFloat

  init?(_ item: [String: Any], viewport: CGSize) {
    guard viewport.width > 0, viewport.height > 0 else { return nil }
    func point(_ data: [String: Any]) -> CGPoint? {
      let x = CaptionDisplay.fraction(data, "x", fallback: -1)
      let y = CaptionDisplay.fraction(data, "y", fallback: -1)
      guard x >= 0, y >= 0 else { return nil }
      return CGPoint(x: viewport.width * x, y: viewport.height * y)
    }
    guard let start = point(item), let kind = item["shape"] as? String else { return nil }
    let radius = CGFloat(max(12, min(120, item["size"] as? Int ?? 27)))
    let requested = (item["stroke"] as? NSNumber)?.doubleValue ?? 3
    let stroke = CGFloat(requested.isFinite ? min(14, max(1, requested)) : 3)
    var target = start
    var inset = radius
    var drawing = Path()
    switch kind {
    case "ring":
      let edge = min(start.x, viewport.width - start.x, start.y, viewport.height - start.y)
      let radius = min(radius, max(9, edge - 1))
      drawing.addEllipse(
        in: CGRect(
          x: start.x - radius, y: start.y - radius,
          width: radius * 2, height: radius * 2))
    case "check":
      drawing.move(to: CGPoint(x: start.x - radius * 0.7, y: start.y))
      drawing.addLine(to: CGPoint(x: start.x - radius * 0.15, y: start.y + radius * 0.54))
      drawing.addLine(to: CGPoint(x: start.x + radius * 0.78, y: start.y - radius * 0.64))
    case "arrow", "box", "line":
      var origin = start
      if let end = item["end"] as? [String: Any] {
        guard let p = point(end), p != start else { return nil }
        target = p
      } else if kind == "arrow", item["end"] == nil || item["end"] is NSNull {
        // An implicit tail always points inward from the nearest pair of edges.
        let dx = start.x < viewport.width / 2 ? 1.0 : -1.0
        let dy = start.y < viewport.height / 2 ? 1.0 : -1.0
        origin = CGPoint(
          x: start.x + dx * min(radius * 2, viewport.width / 2),
          y: start.y + dy * min(radius * 2, viewport.height / 2))
      } else {
        return nil
      }
      if kind == "box" {
        let rect = CGRect(
          x: min(origin.x, target.x), y: min(origin.y, target.y),
          width: abs(origin.x - target.x), height: abs(origin.y - target.y))
        guard !rect.isEmpty else { return nil }
        drawing.addRoundedRect(in: rect, cornerSize: CGSize(width: 6, height: 6))
        target = CGPoint(x: rect.midX, y: rect.midY)
        inset = rect.height / 2
      } else {
        drawing.move(to: origin)
        drawing.addLine(to: target)
        if kind == "arrow" {
          let angle = atan2(target.y - origin.y, target.x - origin.x)
          let length = min(
            max(13, 4 * stroke), hypot(target.y - origin.y, target.x - origin.x) * 0.45)
          for offset in [-0.55, 0.55] {
            drawing.move(to: target)
            drawing.addLine(
              to: CGPoint(
                x: target.x - length * cos(angle + offset),
                y: target.y - length * sin(angle + offset)))
          }
        }
      }
    case "path":
      guard let vertices = item["points"] as? [[String: Any]], (1...64).contains(vertices.count)
      else { return nil }
      drawing.move(to: start)
      for data in vertices {
        guard let p = point(data) else { return nil }
        drawing.addLine(to: p)
      }
    default: return nil
    }
    path = drawing
    width = stroke
    anchor = UnitPoint(x: target.x / viewport.width, y: target.y / viewport.height)
    let margin = inset + stroke
    clearance = CGRect(
      x: target.x - margin, y: target.y - margin, width: margin * 2, height: margin * 2)
  }

  func draw(in context: inout GraphicsContext, ink: Color) {
    for (extra, color) in [
      (4.0, Color.black.opacity(0.68)), (1.5, Color.white.opacity(0.86)), (0, ink),
    ] {
      context.stroke(
        path, with: .color(color),
        style: StrokeStyle(lineWidth: width + extra, lineCap: .round, lineJoin: .round))
    }
  }
}

/// Collect final layout rectangles, including edge clamping and line wrapping.
struct LabelAnchors: PreferenceKey {
  static var defaultValue: [String: Anchor<CGRect>] { [:] }

  static func reduce(
    value: inout [String: Anchor<CGRect>], nextValue: () -> [String: Anchor<CGRect>]
  ) {
    value.merge(nextValue(), uniquingKeysWith: { _, newer in newer })
  }

  static func attach(_ item: [String: Any], to label: CGRect, viewport: CGSize) -> [String: Any]? {
    guard !label.isEmpty, viewport.width > 0, viewport.height > 0,
      item["shape"] as? String == "arrow"
    else { return nil }
    let x = CaptionDisplay.fraction(item, "x", fallback: -1)
    let y = CaptionDisplay.fraction(item, "y", fallback: -1)
    guard x >= 0, y >= 0 else { return nil }
    let dx = x * viewport.width - label.midX
    let dy = y * viewport.height - label.midY
    let ratio = max(abs(dx) / (label.width / 2 + 7), abs(dy) / (label.height / 2 + 7))
    guard ratio > 1 else { return nil }
    var result = item
    result.removeValue(forKey: "target")
    result["end"] = [
      "x": (label.midX + dx / ratio) / viewport.width,
      "y": (label.midY + dy / ratio) / viewport.height,
    ]
    return result
  }
}

/// Expose geometry and style to VoiceOver without duplicating any transcript.
enum OverlayReadout {
  static func describe(_ items: [[String: Any]]) -> String {
    items.prefix(25).map { item in
      let kind = CaptionDisplay.owns(item) ? "subtitle" : (item["shape"] as? String ?? "label")
      let x = CaptionDisplay.fraction(item, "x", fallback: 0.5)
      let y = CaptionDisplay.fraction(item, "y", fallback: 0.5)
      let location = String(format: "%.1f%% across, %.1f%% down", x * 100, y * 100)
      let ink = item["color"] as? String ?? "cream"
      let fill = item["background"] as? String ?? "auto"
      let size = min(120, max(12, item["size"] as? Int ?? 27))
      return "\(kind.capitalized) · \(location) · \(size) pt · \(ink) on \(fill)"
    }.joined(separator: "\n")
  }
}
