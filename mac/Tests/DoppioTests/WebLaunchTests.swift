import XCTest

@testable import Doppio

final class WebLaunchTests: XCTestCase {
  func testBrowserLaunchWaitsForRequestedDocument() throws {
    let inbox = Chrome.mail
    let redirected = URL(string: "https://mail.google.com/mail/u/0/?fs=1&tf=cm")!
    XCTAssertTrue(Chrome.hasEditor(redirected))
    XCTAssertFalse(Chrome.matches(inbox, actual: redirected))
    XCTAssertTrue(Chrome.matches(inbox, actual: inbox))
    XCTAssertFalse(Chrome.matches(inbox, actual: URL(string: "https://example.org/?tf=cm")!))
    XCTAssertNil(Chrome.service(URL(string: "https://mail.google.com.example.org/mail/")!))
    XCTAssertEqual(Chrome.service(redirected), "gmail")
    let search = try Chrome.search(["op": "search", "query": "abc def"])
    XCTAssertTrue(
      Chrome.matches(search, actual: URL(string: "https://www.google.com/search?q=abc+def")!))
    XCTAssertFalse(
      Chrome.matches(search, actual: URL(string: "https://www.google.com/search?q=old")!))
    XCTAssertTrue(Chrome.isSend("Send \u{202a}(⌘Enter)\u{202c}"))
    XCTAssertFalse(Chrome.isSend("Send options"))
  }

  func testBoundedFieldsNeverAcceptDuplicatesSubmissionOrKeySequences() throws {
    let id = String(repeating: "1", count: 16)
    let entry = ["id": id, "text": "A harmless sentence."]
    XCTAssertEqual(try FieldWriter.parse(["op": "fill", "fields": [entry]]).map(\.id), [id])
    for fields in [
      [], [entry, entry], [["id": id, "text": "one\nsubmit"]], [["id": "field", "text": "a"]],
      [["id": id, "text": ""]], [["id": id, "text": "a", "op": "send"]],
    ] {
      XCTAssertThrowsError(try FieldWriter.parse(["op": "fill", "fields": fields]))
    }
    XCTAssertThrowsError(try FieldWriter.parse(["op": "fill", "fields": [entry], "send": true]))
  }

  func testMeasurementRequiresExplicitFreshEmptyMarkerAndExpiresAfterOneStart() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let folder = root.appendingPathComponent(".build")
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    XCTAssertNil(Bridge.nextMeasurement(in: root))
    let marker = folder.appendingPathComponent("measure-next-start")
    try Data("ignored".utf8).write(to: marker)
    XCTAssertNil(Bridge.nextMeasurement(in: root))
    try Data().write(to: marker)
    XCTAssertNil(Bridge.nextMeasurement(in: root, now: Date().addingTimeInterval(901)))
    XCTAssertEqual(
      Bridge.nextMeasurement(in: root)?.path,
      root.appendingPathComponent("var/metrics/desktop.jsonl").path)
    XCTAssertNil(Bridge.nextMeasurement(in: root))
  }

  @MainActor func testExcalidrawUsesFixedChromeDestination() throws {
    let app = URL(fileURLWithPath: "/Applications/Google Chrome.app")
    let installed = Adapters.installed(
      "excalidraw", locate: { $0 == Chrome.bundle ? app : nil },
      identify: { $0 == app ? Chrome.bundle : nil })
    XCTAssertEqual(installed?.id, Chrome.bundle)
    XCTAssertEqual(try Adapters.launchPage("excalidraw")?.absoluteString, "https://excalidraw.com/")
    XCTAssertNil(Adapters.installed("excalidraw", locate: { _ in nil }))
    XCTAssertNil(Adapters.installed("excalidraw", locate: { _ in app }, identify: { _ in "other" }))
    XCTAssertNil(try Adapters.launchPage("https://excalidraw.com/?redirect=example.org"))
    XCTAssertNil(try Adapters.launchPage("excalidraw.example.org"))
    XCTAssertNil(try Adapters.launchPage("chrome"))
    XCTAssertEqual(try Adapters.launchPage("gmail"), Chrome.mail)
    XCTAssertNil(try Adapters.launchPage("gmail_compose"))
    XCTAssertNil(
      Adapters.installed("gmail_compose", locate: { _ in app }, identify: { _ in Chrome.bundle }))
  }
}
