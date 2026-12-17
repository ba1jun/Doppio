import SwiftUI

/// The local subtitle has a display coordinate space, unlike window-relative annotations.
struct CaptionDisplay {
  static let id = "doppio-caption"

  static func owns(_ item: [String: Any]) -> Bool { item["id"] as? String == id }

  static func frame(for target: CGRect?, displays: [CGRect], fallback: CGRect) -> CGRect {
    guard let target else { return fallback }
    let intersections = displays.map { display in
      let rect = display.intersection(target)
      return (display, rect.isNull ? 0 : rect.width * rect.height)
    }
    guard let best = intersections.max(by: { $0.1 < $1.1 }), best.1 > 0 else { return fallback }
    return best.0
  }

  static func fraction(_ item: [String: Any], _ key: String, fallback: Double) -> Double {
    guard let number = item[key] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
      number.doubleValue.isFinite, (0...1).contains(number.doubleValue)
    else { return fallback }
    return number.doubleValue
  }

  static func alpha(_ item: [String: Any], solid: Bool) -> (whole: Double, background: Double) {
    if solid { return (1, 1) }
    return (
      fraction(item, "opacity", fallback: 1),
      fraction(item, "background_opacity", fallback: 0.91)
    )
  }
}

/// Give Text a wrapping width, then position its measured size. A short
/// subtitle keeps a compact background even on a very wide display.
private struct CaptionPlacement: Layout {
  let viewport: CGSize
  let anchor: UnitPoint
  let pointSize: CGFloat
  let avoiding: CGRect?
  var insetX: CGFloat { min(56, viewport.width * 0.055) }
  var insetY: CGFloat { min(28, viewport.height * 0.045) }
  var available: CGSize {
    CGSize(
      width: min(viewport.width - 2 * insetX, pointSize * 25),
      height: viewport.height - 2 * insetY)
  }

  func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
    viewport
  }

  func placeSubviews(
    in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()
  ) {
    guard let subtitle = subviews.first else { return }
    let limit = ProposedViewSize(available)
    let size = subtitle.sizeThatFits(limit)
    var x = min(
      max(anchor.x * bounds.width - size.width / 2, insetX),
      bounds.width - insetX - size.width)
    var y = min(
      max(anchor.y * bounds.height - size.height / 2, insetY),
      bounds.height - insetY - size.height)
    if let region = avoiding, region.intersects(CGRect(origin: CGPoint(x: x, y: y), size: size)) {
      if region.maxY + 10 + size.height <= bounds.height - insetY {
        y = region.maxY + 10
      } else if region.minY - 10 - size.height >= insetY {
        y = region.minY - 10 - size.height
      } else if region.maxX + 10 + size.width <= bounds.width - insetX {
        x = region.maxX + 10
      } else if region.minX - 10 - size.width >= insetX {
        x = region.minX - 10 - size.width
      }
    }
    subtitle.place(
      at: CGPoint(x: bounds.minX + x, y: bounds.minY + y), anchor: .topLeading,
      proposal: limit)
  }
}

private struct OverlayItem: View {
  let item: [String: Any]
  let viewport: CGSize
  let avoiding: CGRect?
  @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
  @Environment(\.colorSchemeContrast) private var contrast

  var body: some View {
    let caption = CaptionDisplay.owns(item)
    let shapeName = item["shape"] as? String ?? "label"
    let text = (item["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let glyph = caption ? nil : AnnotationGlyph(item, viewport: viewport)
    let solid = reduceTransparency || contrast == .increased
    let alpha = CaptionDisplay.alpha(item, solid: solid)
    let ink = MarkInk.rgb(item["color"] as? String) ?? (caption ? 0xFFFFFF : 0xFFF9EF)
    if let glyph {
      Canvas { context, _ in glyph.draw(in: &context, ink: MarkInk.paint(ink)) }
        .frame(width: viewport.width, height: viewport.height)
        .opacity(alpha.whole)
        .accessibilityLabel(Text(verbatim: shapeName))
    }
    if !text.isEmpty && (caption || shapeName == "label" || glyph != nil)
      && viewport.width >= 48 && viewport.height >= 32
    {
      let requested = CGFloat(max(12, min(120, item["size"] as? Int ?? (caption ? 32 : 27))))
      let size = min(
        glyph == nil ? requested : min(24, requested), viewport.width / 5, viewport.height / 2.8)
      let position =
        glyph?.anchor
        ?? UnitPoint(
          x: CaptionDisplay.fraction(item, "x", fallback: 0.5),
          y: CaptionDisplay.fraction(item, "y", fallback: caption ? 0.8 : 0.5))
      let placement = CaptionPlacement(
        viewport: viewport, anchor: position, pointSize: size,
        avoiding: glyph?.clearance ?? avoiding)
      let vertical = min(18, size * 0.31)
      let lines = max(1, min(4, Int((placement.available.height - 2 * vertical) / (size * 1.52))))
      let backdrop = item["background"] as? String
      let automatic: UInt32 = MarkInk.dark(ink) ? 0xFFF9EF : (caption ? 0x0B0D1A : 0x362221)
      let fill = MarkInk.rgb(backdrop) ?? automatic
      let background = (backdrop == "transparent" && !solid) ? 0 : alpha.background
      let shape = RoundedRectangle(cornerRadius: min(18, size * 0.4), style: .continuous)
      placement {
        Text(verbatim: text)
          .font(
            .system(
              size: size, weight: caption ? .semibold : .bold, design: caption ? .default : .rounded
            )
          )
          .foregroundStyle(MarkInk.paint(ink))
          .lineSpacing(size * 0.1)
          .multilineTextAlignment(.center)
          .lineLimit(lines)
          .truncationMode(.tail)
          .padding(.horizontal, min(28, size * 0.6))
          .padding(.vertical, vertical)
          .background(MarkInk.paint(fill).opacity(background), in: shape)
          .overlay(
            shape.strokeBorder(
              (MarkInk.dark(fill) ? Color.white : .black).opacity(0.14 * background), lineWidth: 1)
          )
          .shadow(color: .black.opacity(0.18), radius: 3, y: 1)
          .compositingGroup()
          .opacity(alpha.whole)
          .accessibilityLabel(Text(verbatim: text))
          .anchorPreference(key: LabelAnchors.self, value: .bounds) { bounds in
            guard !caption, shapeName == "label", let id = item["id"] as? String else { return [:] }
            return [id: bounds]
          }
      }
    }
  }
}

struct Marks: View {
  let items: [[String: Any]]
  var avoiding: CGRect? = nil

  var body: some View {
    GeometryReader { g in
      ForEach(items.indices, id: \.self) { index in
        if !(items[index]["target"] is String) {
          OverlayItem(item: items[index], viewport: g.size, avoiding: avoiding)
        }
      }
    }
    .backgroundPreferenceValue(LabelAnchors.self) { labels in
      GeometryReader { g in
        ForEach(items.indices, id: \.self) { index in
          if let id = items[index]["target"] as? String, let anchor = labels[id],
            let arrow = LabelAnchors.attach(items[index], to: g[anchor], viewport: g.size)
          {
            OverlayItem(item: arrow, viewport: g.size, avoiding: avoiding)
          }
        }
      }
    }
    .clipped()
    .allowsHitTesting(false)
  }
}
