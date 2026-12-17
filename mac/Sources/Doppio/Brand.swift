import AppKit
import SwiftUI

struct DoppioAppIcon: View {
  var body: some View {
    ZStack {
      RoundedRectangle(cornerRadius: 210, style: .continuous).fill(DoppioMouse.paper)
      Mascot(state: .idle, energy: 0, time: 0).frame(width: 830, height: 830)
    }.frame(width: 920, height: 920).padding(52)
  }
}

/// At menu-bar scale, the two eyes are cut out of the silhouette.
@MainActor
func doppioMenuImage() -> NSImage? {
  let glyph = Canvas { g, _ in
    g.translateBy(x: 0, y: -1)
    g.scaleBy(x: 0.2, y: 0.2)
    g.fill(DoppioMouse.silhouette(), with: .color(.black))
    g.blendMode = .destinationOut
    for x: CGFloat in [30, 57.5] {
      g.fill(
        Path(roundedRect: CGRect(x: x, y: 42.5, width: 12.5, height: 20), cornerRadius: 6.25),
        with: .color(.black))
    }
  }.frame(width: 20, height: 18)
  let renderer = ImageRenderer(content: glyph)
  renderer.scale = 2
  guard let output = renderer.nsImage else { return nil }
  output.isTemplate = true
  output.accessibilityDescription = "Doppio"
  return output
}
