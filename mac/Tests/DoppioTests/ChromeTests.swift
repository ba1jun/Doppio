import XCTest

@testable import Doppio

final class ChromeTests: XCTestCase {
  func testChromeResultsRequireExternalHTTPSLinksAndRealSearchPage() throws {
    let page = try Chrome.search(["op": "search", "query": "a public site"])
    let link = try XCTUnwrap(URL(string: "https://www.example.org/learn"))
    XCTAssertEqual(Chrome.resultHost(page: page, link: link), "www.example.org")
    XCTAssertNil(Chrome.resultHost(page: Chrome.home, link: link))
    for bad in [
      "https://x.google.com/redir", "javascript:alert(1)", "http://example.org",
      "https://user@example.org", "https://127.0.0.1/file", "https://example.org/a.pkg",
      "https://example.org/download", "https://example.org/signout?x=2",
      "https://x.doubleclick.net",
      "https://device.local/", "https://a.localhost/", "https://example.org/?action=%64elete",
      "https://example.org/#/checkout", "https://example.org/?cmd=unsubscribe",
    ] {
      XCTAssertNil(Chrome.resultHost(page: page, link: URL(string: bad)), bad)
    }
  }

  func testNativeRoutineScopeNeverGrantsSensitiveEffects() {
    XCTAssertFalse(RoutineInput.allows(["op": "scroll", "lines": 1], app: Chrome.bundle))
    XCTAssertEqual(Input.keys["backslash"], 42)
    XCTAssertFalse(
      RoutineInput.allows(["op": "key", "key": "backslash", "modifiers": []], app: Chrome.bundle))
    for op in ["send", "send_visible", "round", "compose", "photo", "delete", "track", "drag"] {
      XCTAssertFalse(RoutineInput.allows(["op": op], app: Chrome.bundle))
    }
    let click: Message = ["op": "click", "button": "left"]
    var field = RoutineInput.Target(role: "AXTextArea", label: "Draft", editable: true)
    let type: Message = ["op": "type", "text": "plain text"]
    XCTAssertFalse(RoutineInput.allows(type, app: Chrome.bundle, target: field))
    field.emptySelection = true
    XCTAssertTrue(RoutineInput.allows(type, app: Chrome.bundle, target: field))
    XCTAssertTrue(RoutineInput.allows(click, app: Chrome.bundle, target: field))
    XCTAssertFalse(RoutineInput.allows(click, app: Chrome.bundle))
    XCTAssertFalse(
      RoutineInput.allows(["op": "key", "key": "enter", "modifiers": ["cmd"]], app: Chrome.bundle))
    XCTAssertFalse(
      RoutineInput.allows(["op": "type", "text": "line\n"], app: Chrome.bundle, target: field))
    XCTAssertFalse(RoutineInput.allows(["op": "open", "target": "photobooth"], app: Chrome.bundle))
    for label in ["Send", "Submit", "删除", "购买", "Overwrite", "Change password", "下载"] {
      XCTAssertFalse(
        RoutineInput.allows(
          click, app: Chrome.bundle, target: .init(role: "AXLink", label: label, webLink: true)))
    }
  }

  func testMailboxOpensInboxAndEditorEvidenceStaysOriginBound() throws {
    let url = Chrome.mail
    XCTAssertTrue(Chrome.isMailbox(url))
    XCTAssertNil(url.query)
    XCTAssertFalse(Chrome.hasEditor(url))
    for route in ["#inbox?compose=new", "#drafts?x=1&compose=test", "?tf=cm", "?view=cm"] {
      XCTAssertTrue(Chrome.hasEditor(try XCTUnwrap(URL(string: url.absoluteString + route))))
    }
    for route in ["#inbox?notcompose=new", "#search/compose=new", "#inbox?compose="] {
      XCTAssertFalse(Chrome.hasEditor(try XCTUnwrap(URL(string: url.absoluteString + route))))
    }
    for page in [
      "http://mail.google.com/mail/", "https://mail.google.com.evil.test/mail/",
      "https://mail.google.com@evil.test/mail/", "https://mail.google.com/mailbox",
    ] {
      XCTAssertFalse(Chrome.isMailbox(try XCTUnwrap(URL(string: page))))
      XCTAssertFalse(Chrome.hasEditor(try XCTUnwrap(URL(string: page + "?tf=cm"))))
    }
    XCTAssertTrue(Chrome.isSend("Send (⌘Enter)"))
    XCTAssertTrue(Chrome.isSend("发送"))
    XCTAssertFalse(Chrome.isSend("Send later"))
    XCTAssertFalse(Chrome.isSend("Resend"))
  }

  func testSearchIsOneEncodedParameter() throws {
    let text = "c++ & 太阳#? %26 / ="
    let page = try Chrome.search(["op": "search", "query": text])
    XCTAssertEqual(page.scheme, "https")
    XCTAssertEqual(page.host, "www.google.com")
    XCTAssertEqual(page.path, "/search")
    XCTAssertNil(page.fragment)
    XCTAssertFalse(page.absoluteString.contains("+"))
    XCTAssertEqual(
      URLComponents(url: page, resolvingAgainstBaseURL: false)?.queryItems,
      [URLQueryItem(name: "q", value: text)])
  }

  func testRejectMalformedSearch() {
    for q in ["", " ", "bad\n", String(repeating: "a", count: 385)] {
      XCTAssertThrowsError(try Chrome.search(["op": "search", "query": q]))
    }
    XCTAssertThrowsError(try Chrome.search(["op": "search", "query": "cat", "url": "file:///"]))
    XCTAssertThrowsError(try Chrome.search(["op": "type", "query": "cats"]))
  }
}
