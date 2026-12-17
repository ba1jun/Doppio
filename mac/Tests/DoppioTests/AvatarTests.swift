import AppKit
import SwiftUI
import XCTest

@testable import Doppio

final class AvatarTests: XCTestCase {
  private let example = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().appendingPathComponent("skills/create-avatar/assets/basil.json")

  func testLibraryPersistsValidatedCopyAndCanRestoreDefault() throws {
    let suite = UUID().uuidString
    let store = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { store.removePersistentDomain(forName: suite) }
    var library = AvatarLibrary(defaults: store)
    XCTAssertEqual(library.selected.id, "Doppio")
    let data = try AvatarDefinition.read(example)
    try library.install(data)
    XCTAssertEqual(library.selected.id, "Basil")
    XCTAssertThrowsError(try library.install(data))
    XCTAssertEqual(library.choices.count, 3)
    var restored = AvatarLibrary(defaults: store)
    XCTAssertEqual(restored.selected.id, "Basil")
    restored.removeSelected()
    let cleared = AvatarLibrary(defaults: store)
    XCTAssertEqual(cleared.selected.id, "Doppio")
    XCTAssertEqual(cleared.choices.count, 2)
  }

  func testMalformedAndActiveContentRejected() throws {
    let raw = try String(contentsOf: example, encoding: .utf8)
    for (key, invalid) in [
      ("Basil", "../payload"), ("Basil", "x\u{202E}y"),
      ("#E5FFCE", "#xx0044"), ("[26, 84, 48, 7]", "[26, 84, 48, 50]"),
      ("\"version\": 1", "\"version\": 2"),
      ("\"mouth\"", "\"shell\""),
      ("\"mouth\"", "\"mouth\", \"states\": [\"idle\"]"),
      ("\"shell\"", "\"shell\",\"url\":\"https://example.invalid\""),
      ("\"version\": 1", "\"version\": 1,\"script\":\"unsupported\""),
    ] {
      let invalidData = Data(raw.replacingOccurrences(of: key, with: invalid).utf8)
      XCTAssertThrowsError(try AvatarDefinition.parse(invalidData), invalid)
    }
    XCTAssertThrowsError(
      try AvatarDefinition.parse(Data(repeating: 32, count: AvatarDefinition.byteLimit + 1)))
    XCTAssertThrowsError(
      try AvatarDefinition.read(URL(string: "https://example.invalid/design.json")!))
  }

  func testMotionAccessibilityAndSignals() {
    let a = AvatarPose(.listening, energy: 0, time: 0)
    let b = AvatarPose(.listening, energy: 1, time: 0)
    XCTAssertGreaterThan(b.ear, a.ear)
    XCTAssertEqual(b.voice, 0)
    XCTAssertGreaterThan(AvatarPose(.speaking, energy: 1, time: 1).voice, 0)
    XCTAssertLessThan(AvatarPose(.thinking, energy: 1, time: 1).gazeY, 0)
    XCTAssertGreaterThan(AvatarPose(.working, energy: 0, time: 0.18).tap, 0.9)
    let reduced = AvatarPose(.speaking, energy: 1, time: 1, reduceMotion: true)
    XCTAssertEqual(
      reduced.voice, AvatarPose(.speaking, energy: 0, time: 3, reduceMotion: true).voice)
    XCTAssertEqual(AvatarPose(.paused, energy: 0, time: 9).phase, 0)
  }

  @MainActor func testSessionPosture() {
    let model = Companion()
    XCTAssertEqual(model.avatarState, .idle)
    model.active = true
    model.listening = true
    model.level = 0.8
    XCTAssertEqual(model.avatarState, .listening)
    XCTAssertEqual(model.avatarEnergy, 0.8)
    model.busy = true
    model.status = "Thinking…"
    XCTAssertEqual(model.avatarState, .thinking)
    model.status = "Listening…"
    XCTAssertEqual(model.avatarState, .listening)
  }

  @MainActor func testRenderAvatar() throws {
    let env = ProcessInfo.processInfo.environment
    let url = env["DOPPIO_AVATAR"].map { URL(fileURLWithPath: $0) } ?? example
    let custom = Avatar.custom(try AvatarDefinition.parse(AvatarDefinition.read(url)))
    let variants: [Avatar] = [.standard, .roast, custom]
    func pixels(_ item: Avatar, _ state: AvatarState, _ time: Double) throws -> Data {
      let view = Mascot(state: state, energy: 0.7, avatar: item, time: time)
        .frame(width: 90, height: 90)
      let renderer = ImageRenderer(content: view)
      let image = try XCTUnwrap(renderer.cgImage)
      return try XCTUnwrap(image.dataProvider?.data) as Data
    }
    for item in variants {
      for state in AvatarState.allCases {
        let a = try pixels(item, state, 0)
        let b = try pixels(item, state, 0.2)
        XCTAssertTrue(a.contains { $0 != 0 })
        XCTAssertEqual(a == b, state == .paused, "\(item.id) \(state.title)")
      }
    }
    if let name = env["DOPPIO_AVATAR_PREVIEW"] {
      let strip = VStack(spacing: 14) {
        ForEach(variants) { item in
          HStack(spacing: 5) {
            ForEach(AvatarState.allCases, id: \.self) { state in
              VStack(spacing: 2) {
                Mascot(state: state, energy: 0.75, avatar: item, time: 0.2)
                  .frame(width: 120, height: 120)
                Text(state.title).font(.system(size: 12, weight: .semibold, design: .rounded))
                  .foregroundStyle(Color(avatarRGB: 0x253455))
              }
            }
          }
        }
      }.padding(18).background(Color(avatarRGB: 0xEEF4F8))
      let renderer = ImageRenderer(content: strip)
      renderer.scale = 1.5
      let image = try XCTUnwrap(renderer.cgImage)
      let bytes = try XCTUnwrap(
        NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]))
      try bytes.write(to: URL(fileURLWithPath: name))
    }
    if let name = env["DOPPIO_BRAND_PREVIEW"] {
      let strip = HStack(spacing: 16) {
        ForEach(AvatarState.allCases, id: \.self) { state in
          Mascot(state: state, energy: 0.75, time: 0.2)
            .frame(width: 82, height: 82)
        }
      }.padding(.horizontal, 24).padding(.vertical, 12).background(DoppioMouse.paper)
      let renderer = ImageRenderer(content: strip)
      renderer.scale = 2
      let image = try XCTUnwrap(renderer.cgImage)
      let bytes = try XCTUnwrap(
        NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]))
      try bytes.write(to: URL(fileURLWithPath: name))
    }
  }

  @MainActor func testOriginalAppAndMenuIcons() throws {
    let glyph = try XCTUnwrap(doppioMenuImage())
    XCTAssertTrue(glyph.isTemplate)
    XCTAssertEqual(glyph.size, CGSize(width: 20, height: 18))
    // At 1× and 22 pt the two eyes still have clear centers and a blue gap.
    let mark = Mascot(state: .idle, energy: 0, time: 0).frame(width: 22, height: 22)
    let tiny = try XCTUnwrap(ImageRenderer(content: mark).cgImage)
    let bitmap = NSBitmapImageRep(cgImage: tiny)
    func red(_ x: Int) throws -> CGFloat {
      try XCTUnwrap(bitmap.colorAt(x: x, y: 11)?.usingColorSpace(.sRGB)).redComponent
    }
    XCTAssertGreaterThan(try red(8), 0.7)
    XCTAssertGreaterThan(try red(13), 0.7)
    XCTAssertLessThan(try red(11), 0.5)
    let icon = ImageRenderer(content: DoppioAppIcon())
    icon.scale = 0.25
    let image = try XCTUnwrap(icon.cgImage)
    XCTAssertEqual(image.width, 256)
    XCTAssertEqual(image.height, 256)
    if let path = ProcessInfo.processInfo.environment["DOPPIO_ICON_PREVIEW"] {
      try NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])?.write(
        to: URL(fileURLWithPath: path))
    }
  }
}
