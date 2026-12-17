import Foundation
import SwiftUI

/// User artwork is a closed set of primitives on a 100 by 100 canvas.
/// No file references, scripts, fonts or state transitions cross this boundary.
enum AvatarState: String, CaseIterable, Decodable {
  case idle, listening, thinking, working, speaking, review, paused

  var title: String { self == .idle ? "Ready" : self == .review ? "Waiting" : rawValue.capitalized }
}

enum AvatarIssue: String, Error, LocalizedError {
  case file = "Choose a local JSON file no larger than 32 KiB."
  case format = "Expected a Doppio avatar, format version 1."
  case name = "Use a unique name with 1–28 letters, numbers, spaces or hyphens."
  case layers = "Include 3–48 layers and a visible shell, eye and mouth in every state."
  case geometry = "Use valid geometry inside the 100 × 100 canvas."
  case color = "Use opaque #RRGGBB colors and a stroke width between 0.25 and 6."
  case limit = "Remove an imported avatar before adding a ninth."
  var errorDescription: String? { rawValue }
}

private struct Field: CodingKey {
  var stringValue: String
  var intValue: Int? { nil }
  init?(stringValue: String) { self.stringValue = stringValue }
  init?(intValue: Int) { return nil }
}

extension Decoder {
  fileprivate func fields<K>(_ kind: K.Type) throws -> KeyedDecodingContainer<K>
  where K: CodingKey {
    let raw = try container(keyedBy: Field.self)
    guard raw.allKeys.allSatisfy({ K(stringValue: $0.stringValue) != nil }) else {
      throw AvatarIssue.format
    }
    return try container(keyedBy: kind)
  }
}

struct AvatarLayer: Decodable {
  enum Part: String, Decodable {
    case fixed, shell, ear, eye, mouth, hand, pointer, light
  }
  private enum Shape: String, Decodable { case ellipse, rect, polygon }
  private enum Keys: String, CodingKey {
    case part, shape, bounds, radius, points, fill, stroke, width, states
  }

  let part: Part
  let path: Path
  let center: CGPoint
  let fill: Color
  let stroke: Color?
  let width: CGFloat
  let states: Set<AvatarState>

  init(from decoder: Decoder) throws {
    let c = try decoder.fields(Keys.self)
    part = try c.decode(Part.self, forKey: .part)
    let shape = try c.decode(Shape.self, forKey: .shape)
    func color(_ key: Keys) throws -> Color {
      let value = try c.decode(String.self, forKey: key)
      guard value.first == "#", value.utf8.count == 7,
        value.dropFirst().allSatisfy(\.isHexDigit),
        let rgb = Int(value.dropFirst(), radix: 16)
      else { throw AvatarIssue.color }
      return Color(avatarRGB: rgb)
    }
    fill = try color(.fill)
    if c.contains(.stroke) {
      stroke = try color(.stroke)
      width = try c.decode(CGFloat.self, forKey: .width)
      guard (0.25...6).contains(width) else { throw AvatarIssue.color }
    } else {
      guard !c.contains(.width) else { throw AvatarIssue.color }
      stroke = nil
      width = 0
    }
    let accepted =
      c.contains(.states)
      ? try c.decode([AvatarState].self, forKey: .states) : AvatarState.allCases
    states = Set(accepted)
    guard !states.isEmpty && states.count == accepted.count else { throw AvatarIssue.layers }
    switch shape {
    case .ellipse, .rect:
      let box = try c.decode([CGFloat].self, forKey: .bounds)
      guard !c.contains(.points), box.count == 4, box.allSatisfy({ (0...100).contains($0) }),
        box[2] >= 0.25, box[3] >= 0.25, box[0] + box[2] <= 100, box[1] + box[3] <= 100
      else { throw AvatarIssue.geometry }
      let rect = CGRect(x: box[0], y: box[1], width: box[2], height: box[3])
      if shape == .rect {
        let r = try c.decodeIfPresent(CGFloat.self, forKey: .radius) ?? 0
        guard r >= 0, r <= min(rect.width, rect.height) / 2 else { throw AvatarIssue.geometry }
        path = Path(roundedRect: rect, cornerRadius: r)
      } else {
        guard !c.contains(.radius) else { throw AvatarIssue.geometry }
        path = Path(ellipseIn: rect)
      }
    case .polygon:
      let points = try c.decode([[CGFloat]].self, forKey: .points)
      guard !c.contains(.bounds), !c.contains(.radius), (3...32).contains(points.count),
        points.allSatisfy({ $0.count == 2 && $0.allSatisfy({ (0...100).contains($0) }) })
      else { throw AvatarIssue.geometry }
      var outline = Path()
      outline.addLines(points.map { CGPoint(x: $0[0], y: $0[1]) })
      outline.closeSubpath()
      path = outline
    }
    let rect = path.boundingRect
    guard rect.width > 0, rect.height > 0 else { throw AvatarIssue.geometry }
    center = CGPoint(x: rect.midX, y: rect.midY)
  }
}

struct AvatarDefinition: Decodable {
  private enum Keys: String, CodingKey { case version, name, layers }
  let name: String
  let layers: [AvatarLayer]
  static let byteLimit = 32 * 1024

  init(from decoder: Decoder) throws {
    let c = try decoder.fields(Keys.self)
    guard try c.decode(Int.self, forKey: .version) == 1 else { throw AvatarIssue.format }
    name = try c.decode(String.self, forKey: .name)
    guard (1...28).contains(name.count), name.first != " ", name.last != " ",
      name.unicodeScalars.allSatisfy({
        CharacterSet.alphanumerics.contains($0) || $0 == " " || $0 == "-"
      })
    else { throw AvatarIssue.name }
    layers = try c.decode([AvatarLayer].self, forKey: .layers)
    guard (3...48).contains(layers.count) else { throw AvatarIssue.layers }
    for state in AvatarState.allCases {
      let visible = Set(layers.filter { $0.states.contains(state) }.map(\.part))
      guard visible.isSuperset(of: [.shell, .eye, .mouth]) else { throw AvatarIssue.layers }
    }
  }

  static func parse(_ data: Data) throws -> AvatarDefinition {
    guard data.count <= byteLimit else { throw AvatarIssue.file }
    do { return try JSONDecoder().decode(Self.self, from: data) } catch let issue as AvatarIssue {
      throw issue
    } catch { throw AvatarIssue.format }
  }

  static func read(_ url: URL) throws -> Data {
    guard url.isFileURL, url.pathExtension.lowercased() == "json" else { throw AvatarIssue.file }
    let properties = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
    guard properties.isRegularFile == true, properties.isSymbolicLink != true else {
      throw AvatarIssue.file
    }
    let file = try FileHandle(forReadingFrom: url)
    defer { try? file.close() }
    guard let data = try file.read(upToCount: byteLimit + 1), data.count <= byteLimit else {
      throw AvatarIssue.file
    }
    return data
  }
}

enum Avatar: Identifiable {
  case standard, roast
  case custom(AvatarDefinition)
  var id: String {
    switch self {
    case .standard: return "Doppio"
    case .roast: return "Night Roast"
    case .custom(let definition): return definition.name
    }
  }
}

/// Keep a bounded, validated copy of each imported design. No path or security bookmark is retained.
struct AvatarLibrary {
  private let defaults: UserDefaults
  private static let dataKey = "doppio.avatars.v1"
  private static let selectionKey = "doppio.avatar.selection"
  private var data = [Data]()
  private(set) var choices: [Avatar] = [.standard, .roast]
  private(set) var selected: Avatar = .standard

  init(defaults: UserDefaults = .standard) {
    self.defaults = defaults
    for entry in (defaults.array(forKey: Self.dataKey) as? [Data] ?? []).prefix(8) {
      try? append(entry)
    }
    if let id = defaults.string(forKey: Self.selectionKey),
      let saved = choices.first(where: { $0.id == id })
    {
      selected = saved
    }
  }

  private mutating func append(_ entry: Data) throws {
    guard data.count < 8 else { throw AvatarIssue.limit }
    let definition = try AvatarDefinition.parse(entry)
    guard !choices.contains(where: { $0.id.lowercased() == definition.name.lowercased() })
    else { throw AvatarIssue.name }
    data.append(entry)
    choices.append(.custom(definition))
  }

  mutating func install(_ entry: Data) throws {
    try append(entry)
    defaults.set(data, forKey: Self.dataKey)
    select(choices[choices.count - 1].id)
  }

  mutating func select(_ id: String) {
    guard let avatar = choices.first(where: { $0.id == id }) else { return }
    selected = avatar
    defaults.set(avatar.id, forKey: Self.selectionKey)
  }

  mutating func removeSelected() {
    guard case .custom = selected, let i = choices.firstIndex(where: { $0.id == selected.id })
    else { return }
    data.remove(at: i - (choices.count - data.count))
    choices.remove(at: i)
    defaults.set(data, forKey: Self.dataKey)
    select(Avatar.standard.id)
  }
}

extension Color {
  init(avatarRGB value: Int) {
    self.init(
      .sRGB, red: Double((value >> 16) & 255) / 255,
      green: Double((value >> 8) & 255) / 255, blue: Double(value & 255) / 255)
  }
}
