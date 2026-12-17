import AppKit
import Carbon
import CryptoKit

struct InputReceipt {
  let id: String
  let result: String
  let info: String
  let postedAtNS: UInt64?
  var focusVerified = false

  func message(epoch: Int) -> Message {
    var value: Message = [
      "event": "receipt", "epoch": epoch, "id": id, "result": result, "info": info,
    ]
    if result == "ok", let postedAtNS {
      value["posted_at_ns"] = postedAtNS
      if focusVerified { value["focus_verified"] = true }
    }
    return value
  }
}

struct Review: Identifiable {
  let id: String
  let action: Message
  let frame: Snapshot
  let expires: TimeInterval
  let preview: String
  let binding: String
  var movie: MovieBinding? = nil
  var timeline: PremiereWorkspace? = nil
  var routine = false
  var revision: FieldRevision.Proof? = nil
  var link: BrowserLink? = nil
  var canvas: BrowserCanvas? = nil
  var choice: BrowserChoice? = nil
  var doubleClick: DoubleClick? = nil
  var textGesture: BrowserText? = nil
  var op: String { action["op"] as? String ?? "" }
}

struct Lease {
  let kind: String
  let window: Surface
  let until: TimeInterval
  var shutter: CGPoint? = nil
  var winner: String? = nil
  var remaining: Int = 512
  var movie: MovieBinding? = nil
  var interval: ClosedRange<Double>? = nil
  var page: String? = nil
  func permitsSample(_ data: Message, frame: Snapshot, at now: TimeInterval) -> Bool {
    guard allows("sample", frame, at: now), movie != nil,
      data.count == 2, data["op"] as? String == "sample",
      let at = data["seconds"] as? Double, at.isFinite, interval?.contains(at) == true
    else { return false }
    return true
  }
  func allows(_ op: String, _ frame: Snapshot, at now: TimeInterval) -> Bool {
    guard frame.surface == window, until > now, remaining > 0 else { return false }
    if kind == "round" { return op == "photo" && now - frame.time < 1.5 }
    if kind == "scan" { return op == "sample" && now - frame.time < 1.5 }
    guard now - frame.time < 0.65 else { return false }
    return (kind == "play" && op == "move") || (kind == "track" && op == "hit")
  }
}

/// Local writer. All state transitions and CGEvent dispatch happen on the main thread.
@MainActor final class Gate {
  let capture: Capture
  private var pending: Review?
  private var lease: Lease?
  private var executing: Task<Void, Never>?
  private var timer: Timer?
  private var generation = 0
  private var clockBusy = false
  private var submittedViews = Set<Data>()
  private var insertionOwnership = FieldRevision.Ownership()
  private let adapters = Adapters()
  var onReview: (Review?) -> Void = { _ in }
  var onReceipt: (InputReceipt) -> Void = { _ in }
  var fail: (String) -> Void = { _ in }
  var permitted: () -> Bool = { false }
  var assisted: () -> Bool = { false }
  var automaticScroll: () -> Bool = { false }
  var takeover: Bool { lease != nil || executing != nil || timer != nil }
  private var now: TimeInterval { ProcessInfo.processInfo.systemUptime }
  init(_ capture: Capture) { self.capture = capture }

  private func receipt(_ id: String, _ result: String, _ info: String, _ postedAtNS: UInt64? = nil)
  {
    onReceipt(InputReceipt(id: id, result: result, info: info, postedAtNS: postedAtNS))
  }

  func revoke(keepLease: Bool = false) {
    generation += 1
    executing?.cancel()
    executing = nil
    pending = nil
    onReview(nil)
    timer?.invalidate()
    timer = nil
    if !keepLease || lease?.kind != "play" { lease = nil }
    if !keepLease { forgetInsertion() }
  }

  func forgetInsertion() {
    insertionOwnership.remember(nil)
  }

  /// Idle keyboard or pointer changes can invalidate the last edit without
  /// interrupting a running task. Never regain ownership after a focus loss.
  func observeFocus(_ frame: Snapshot) {
    insertionOwnership.observe(frame, now: now) { prior in
      !IsSecureEventInputEnabled()
        && FieldWriter.ownsFocus(prior.field.element, target: prior.surface)
        && RoutineInput.insertionPoint(prior.field.element) == NSMaxRange(prior.span.range)
    }
  }

  private func eligible(_ s: Surface) -> Bool {
    guard permitted(), !IsSecureEventInputEnabled(), capture.current?.surface == s,
      capture.current?.foreground == true
    else {
      return false
    }
    return AXIsProcessTrusted() && CGPreflightScreenCaptureAccess()
      && Surface.front(allowDesktop: s.isDesktop) == s
  }

  func propose(_ msg: Message) {
    guard let id = msg["id"] as? String else { return }
    let prior = insertionOwnership.consume()
    if let seq = msg["seq"] as? Int, let snap = capture.snapshots[seq] {
      if snap.surface.isDesktop {
        guard snap.foreground, let action = msg["action"] as? Message,
          Adapters.allowsDesktopLaunch(action)
        else {
          receipt(id, "Open an application first", "")
          return
        }
      } else if !snap.foreground {
        backgroundPress(msg, id: id, frame: snap)
        return
      }
    }
    guard pending == nil, executing == nil, let data = msg["action"] as? Message,
      let op = data["op"] as? String, let seq = msg["seq"] as? Int,
      let frame = capture.snapshots[seq], msg["window"] as? String == frame.surface.identity,
      eligible(frame.surface), now - frame.time <= 12
    else {
      receipt(id, "Stale target or permission lost", "")
      return
    }
    if op == "scroll", capture.current?.digest == frame.digest,
      let count = data["lines"] as? Int, (-12...12).contains(count), count != 0,
      automaticScroll()
        || (msg["routine"] as? Bool == true
          && BrowserChoice.viewport(data, on: frame.surface))
    {
      do {
        let posted = try Input.pointer(data, frame.surface)
        receipt(id, "ok", "scroll dispatched", posted)
      } catch { receipt(id, "Cannot scroll here", "") }
      return
    }
    if op == "photo" {
      defer { lease = nil }
      guard let consent = lease, consent.allows(op, frame, at: now),
        frame.surface.app == "com.apple.PhotoBooth",
        let point = frame.surface.point(data), point == consent.shutter,
        let winner = data["winner"] as? String, winner == consent.winner
      else {
        receipt(id, "Photo rule expired or changed", "")
        return
      }
      do {
        let posted = try Input.pointer(data, frame.surface)
        receipt(id, "ok", "Option-click dispatched; verify the new thumbnail", posted)
      } catch { receipt(id, "Shutter unavailable", "") }
      return
    }
    if op == "sample" {
      guard assisted(), let grant = lease, grant.permitsSample(data, frame: frame, at: now) else {
        receipt(id, "Seek permission expired", "")
        return
      }
      lease?.remaining -= 1
      let ticket = generation
      executing = Task {
        defer { if generation == ticket { executing = nil } }
        guard ticket == generation, eligible(frame.surface) else { return }
        do {
          let r = Review(
            id: id, action: data, frame: frame, expires: min(now + 1, grant.until),
            preview: "", binding: "", movie: grant.movie)
          let info = try await adapters.execute(r)
          if generation == ticket { receipt(id, "ok", info) }
        } catch {
          if generation == ticket {
            lease = nil
            receipt(id, (error as? Failure)?.message ?? "Seek failed", "")
          }
        }
      }
      return
    }
    if ["move", "hit"].contains(op) {
      guard lease?.allows(op, frame, at: now) == true, capture.current?.digest == frame.digest
      else {
        receipt(id, "Expired permission or changed board", "")
        return
      }
      if frame.surface.app == Chrome.bundle {
        guard let id = lease?.page, (try? Chrome.pageBinding(frame.surface)) == id,
          eligible(frame.surface), lease?.allows(op, frame, at: now) == true
        else {
          lease = nil
          receipt(id, "Chrome game changed or expired", "")
          return
        }
      }
      lease?.remaining -= 1
      do {
        let posted: UInt64
        if op == "move", let d = data["direction"] as? String,
          ["up", "down", "left", "right"].contains(d)
        {
          posted = try Input.key(d, [], frame.surface)
        } else if op == "hit" {
          posted = try Input.pointer(data, frame.surface)
        } else {
          throw Failure("Invalid control")
        }
        receipt(id, "ok", "input dispatched", posted)
      } catch { receipt(id, "Target unavailable", "") }
      return
    }
    lease = nil
    let ticket = generation
    executing = Task {
      defer { if ticket == generation { executing = nil } }
      do {
        let bound: String
        var movie: MovieBinding?
        var revision: FieldRevision.Proof?
        var link: BrowserLink?
        var controlPoint: CGPoint?
        var webControl: Control?
        var reviewReason: BrowserChoice.ReviewReason?
        if op == "canvas_text" {
          guard msg["routine"] as? Bool == true, ticket == generation, eligible(frame.surface),
            frame.foreground, frame.surface.app == Chrome.bundle,
            capture.current?.digest == frame.digest
          else { throw Failure("Canvas text target unavailable") }
          let request = Review(
            id: id, action: data, frame: frame, expires: min(now + 4, frame.time + 12),
            preview: "", binding: "", routine: true)
          try await performAndReport(request, ticket)
          return
        } else if op == "send_visible" {
          guard !self.assisted(), self.capture.current?.digest == frame.digest,
            !self.submittedViews.contains(frame.digest)
          else {
            throw Failure("Inspect Gmail before attempting to send")
          }
          bound = try Chrome.sendBinding(data, on: frame.surface)
        } else if ["play", "track"].contains(op), frame.surface.app == Chrome.bundle {
          bound = try Chrome.pageBinding(frame.surface)
        } else if op == "search" {
          _ = try Chrome.search(data)
          bound = "Google Search · Chrome"
        } else if ["video", "scan"].contains(op) {
          guard assisted() else { throw Failure("Assisted mode required") }
          movie = try await QuickTimeTransport.open(frame.surface).movie
          if op == "scan" { _ = try movie?.interval(data) }
          bound = ""
        } else if ["send", "compose"].contains(op) {
          guard assisted() else { throw Failure("Assisted mode required") }
          bound = try await adapters.preview(frame.surface)
        } else if op == "revise" {
          let request = try FieldRevision(data)
          let editor = try await request.resolve(prior, target: frame.surface)
          _ = try request.check(editor, span: editor.proof.span) {
            self.generation == ticket && self.eligible(frame.surface)
              && self.capture.current?.digest == frame.digest && self.now - frame.time <= 12
          }
          revision = editor.proof
          bound = editor.proof.field.title
        } else if op == "fill" || op == "insert" {
          let fields = try await FieldWriter.resolve(FieldWriter.parse(data), in: frame.surface)
          bound = fields.map(\.title).joined(separator: " · ")
        } else if op == "press", let key = data["id"] as? String {
          let control = try await Accessibility.resolve(key, on: frame.surface)
          bound = control.title
          if frame.surface.app == Chrome.bundle, BrowserLink.isLink(control.role) {
            let anchor = try await BrowserLink.resolve(data, control: control, on: frame.surface)
            link = anchor
            controlPoint = anchor.point
          } else {
            controlPoint = control.point
            if frame.surface.app == Chrome.bundle { webControl = control }
          }
        } else if op == "click", frame.surface.app == Chrome.bundle,
          data["button"] as? String == "left", let point = frame.surface.point(data),
          RoutineInput.inspect(frame.surface, at: point)?.role == "AXLink"
        {
          let anchor = try await BrowserLink.resolve(data, on: frame.surface)
          link = anchor
          bound = anchor.identity.label
        } else {
          bound = ""
        }
        guard ticket == generation, eligible(frame.surface) else { throw Failure("Window changed") }
        if op != "revise", msg["routine"] as? Bool == true {
          var item: RoutineInput.Target?
          var canvas: BrowserCanvas?
          var choice: BrowserChoice?
          var doubleClick: DoubleClick?
          var textGesture: BrowserText?
          if let control = webControl,
            control.role == "AXButton" || control.role == "AXRadioButton"
          {
            do { choice = try BrowserChoice.named(control, on: frame.surface) } catch let reason
              as BrowserChoice.ReviewReason
            { reviewReason = reason }
          } else if op == "press", let controlPoint {
            item = RoutineInput.inspect(frame.surface, at: controlPoint)
          } else if op == "click", data["button"] as? String == "double" {
            // Resolve once as a text selection. Do not fall through to a raw
            // pointer or ask the user to bless an unidentified coordinate.
            let hit = try DoubleClick.resolve(data, on: frame.surface)
            guard RoutineInput.allows(data, app: frame.surface.app, target: hit.target)
            else { throw Failure("No selectable text at the double-click point") }
            doubleClick = hit
          } else if op == "type" || op == "click" {
            item = RoutineInput.inspect(frame.surface, at: frame.surface.point(data))
          }
          if frame.surface.app == Chrome.bundle {
            if webControl != nil, item?.ordinaryWebControl == true {
              throw Failure("View changed before dispatch")
            }
            textGesture = BrowserText.resolve(data, on: frame.surface)
            if textGesture == nil
              && (op == "drag" || (op == "key" && !RoutineInput.allows(data, app: Chrome.bundle)))
            {
              canvas = await BrowserCanvas.resolve(data, on: frame.surface)
            } else if op == "click", data["button"] as? String == "left", link == nil,
              let point = frame.surface.point(data), item?.editable != true
            {
              choice = BrowserChoice.at(point, on: frame.surface)
              // Never turn an unverified coordinate into a generic pointer
              // event just because an ordinary control was nearby.
              if item?.ordinaryWebControl == true && choice == nil {
                throw Failure("View changed before dispatch")
              }
            }
          }
          if frame.surface.app == Chrome.bundle,
            link != nil || (op == "click" && data["button"] as? String == "left"),
            (item?.role == "AXLink") != (link != nil)
          {
            throw Failure("Link changed before dispatch")
          }
          if op == "fill" || op == "insert" || canvas != nil || choice != nil || textGesture != nil
            || doubleClick != nil
            || EditorShortcut.supports(data, in: frame.surface.app)
            || RoutineInput.allows(data, app: frame.surface.app, target: item)
          {
            if op == "fill" || op == "insert" || textGesture != nil || doubleClick != nil {
              try await awaitFieldReview(frame, ticket: ticket, expires: frame.time + 12)
            }
            let semanticPress = op == "press" && (choice != nil || link != nil)
            guard ticket == generation, eligible(frame.surface), now - frame.time < 12,
              ["open", "search", "video", "scan"].contains(op)
                || semanticPress || capture.current?.digest == frame.digest
            else { throw Failure("View changed before dispatch") }
            let request = Review(
              id: id, action: data, frame: frame, expires: frame.time + 12,
              preview: "", binding: bound, movie: movie, routine: true, link: link,
              canvas: canvas, choice: choice, doubleClick: doubleClick, textGesture: textGesture)
            try await performAndReport(request, ticket)
            return
          }
        }
        guard ticket == generation, eligible(frame.surface) else { throw Failure("Window changed") }
        var timeline: PremiereWorkspace?
        if EditorShortcut.ripple(data, in: frame.surface.app) {
          let context = try PremiereWorkspace.inspect(
            frame.surface, image: capture.foregroundImage(frame.surface))
          guard context.linkedSelection, ticket == generation, eligible(frame.surface),
            capture.current?.digest == frame.digest
          else { throw Failure("Select the linked timeline segment first.") }
          timeline = context
        }
        var detail = Confirmation.details(data, target: frame.surface, binding: bound)
        if let reviewReason { detail = reviewReason.rawValue + "\n" + detail }
        let review = Review(
          id: id, action: data, frame: frame, expires: now + 30,
          preview: detail, binding: bound, movie: movie, timeline: timeline,
          revision: revision, link: link)
        pending = review
        onReview(review)
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
          if self?.pending?.id == id { self?.resolve(id: id, approved: false) }
        }
      } catch {
        if ticket == generation {
          receipt(id, (error as? Failure)?.message ?? "Couldn’t verify the action.", "")
        }
      }
    }
  }

  /// Never pass a background proposal to global event posting or the review path.
  private func backgroundPress(_ msg: Message, id: String, frame: Snapshot) {
    guard pending == nil, executing == nil, !takeover, permitted(),
      msg["window"] as? String == frame.surface.identity,
      msg["routine"] as? Bool == true, let data = msg["action"] as? Message,
      data.count == 2, data["op"] as? String == "press", let key = data["id"] as? String
    else {
      receipt(id, "Background action unavailable", "")
      return
    }
    let ticket = generation
    executing = Task {
      defer { if generation == ticket { executing = nil } }
      do {
        let posted = try await BackgroundControls.press(id: key, on: frame.surface) {
          self.generation == ticket && self.permitted() && self.now - frame.time <= 12
            && self.capture.current?.surface == frame.surface
            && self.capture.current?.foreground == false
            && self.capture.current?.digest == frame.digest
        }
        if generation == ticket {
          receipt(id, "ok", "Background button invoked. Check the result.", posted)
        }
      } catch {
        if generation == ticket { receipt(id, "Control activation unconfirmed", "") }
      }
    }
  }

  func confirm(id: String, answer: String) {
    guard let r = pending, r.id == id,
      Confirmation(r.action, chinese: false, app: r.frame.surface.app).answer(answer) == .proceed
    else { return }
    resolve(id: id, approved: true)
  }

  private func resolve(id: String, approved: Bool) {
    guard let r = pending, r.id == id else { return }
    pending = nil
    onReview(nil)
    let sceneSensitive = ![
      "video", "scan", "round", "clock", "open", "search", "track", "play", "send", "compose",
    ].contains(r.op)
    let editor = ["revise", "fill", "insert"].contains(r.op)
    guard approved, now < r.expires, eligible(r.frame.surface),
      !sceneSensitive || editor || capture.current?.digest == r.frame.digest
    else {
      receipt(r.id, approved ? "Target changed or expired" : "Declined or expired", "")
      return
    }
    let ticket = generation
    executing = Task {
      defer { if generation == ticket { executing = nil } }
      guard generation == ticket else { return }
      do {
        if editor {
          try await awaitFieldReview(r.frame, ticket: ticket, expires: r.expires)
        }
        guard generation == ticket, eligible(r.frame.surface), now < r.expires,
          !sceneSensitive || capture.current?.digest == r.frame.digest
        else { throw Failure("View changed before dispatch") }
        try await performAndReport(r, ticket)
      } catch {
        if generation == ticket {
          receipt(r.id, (error as? Failure)?.message ?? "Operation interrupted", "")
        }
      }
    }
  }

  private func awaitFieldReview(_ frame: Snapshot, ticket: Int, expires: TimeInterval) async throws
  {
    try await FieldWriter.awaitReview(frame, current: { self.capture.current }) {
      self.generation == ticket && self.eligible(frame.surface) && self.now < expires
    }
  }

  private func performAndReport(_ r: Review, _ ticket: Int) async throws {
    let target = r.frame.surface
    if let hit = r.doubleClick {
      let posted = try BrowserButton.selectWord(hit, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && self.capture.current?.digest == r.frame.digest
      }
      let selected = await hit.selectionVisible(on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
      }
      if generation == ticket {
        let info =
          selected
          ? "Nonempty text selection observed. Check the selected words."
          : "Double-click posted. Verify selection before formatting."
        receipt(r.id, "ok", info, posted)
      }
      return
    }
    if let gesture = r.textGesture {
      let posted = try gesture.perform(r.action, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && self.capture.current?.digest == r.frame.digest
      }
      if generation == ticket {
        let info =
          gesture.formatsSelection
          ? "Style shortcut posted to a nonempty selection. Verify the result."
          : "Editor input posted. Check the result."
        receipt(r.id, "ok", info, posted)
      }
      return
    }
    if let canvas = r.canvas {
      let posted = try canvas.perform(r.action, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && self.capture.current?.digest == r.frame.digest
      }
      if generation == ticket {
        receipt(r.id, "ok", "Canvas input posted. Check the result.", posted)
      }
      return
    }
    if r.op == "drag", target.app == Chrome.bundle, !r.routine, !r.preview.isEmpty,
      let gesture = BrowserCanvas.Gesture(r.action, on: target),
      let point = target.point(r.action), let hit = Chrome.webTarget(point, on: target),
      gesture.permits(hit.page)
    {
      let posted = try BrowserCanvas.reviewedDrag(r) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && self.capture.current?.digest == r.frame.digest
      }
      if generation == ticket { receipt(r.id, "ok", "Drag posted. Verify the result.", posted) }
      return
    }
    if let choice = r.choice {
      let posted = try BrowserButton.click(choice.control, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (r.op == "press" || self.capture.current?.digest == r.frame.digest)
          && choice.matches(target)
      }
      if generation == ticket { receipt(r.id, "ok", "Control clicked. Check the result.", posted) }
      return
    }
    if let link = r.link {
      guard r.frame.foreground, link.identity.label == r.binding,
        link.identity.accepts(r.action, point: link.point, on: target)
      else { throw Failure("Link changed before dispatch") }
      let posted = try BrowserButton.click(link, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && ((r.routine && r.op == "press") || self.capture.current?.digest == r.frame.digest)
      }
      if generation == ticket {
        receipt(r.id, "ok", "Link clicked. Verify the resulting page.", posted)
      }
      return
    }
    if r.op == "click", r.action["button"] as? String == "left", target.app == Chrome.bundle,
      let point = target.point(r.action), let field = BrowserFields.at(point, on: target)
    {
      var sent = false
      let posted = try await FieldWriter.focus(field, target: target) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && (sent || self.capture.current?.digest == r.frame.digest)
      } didPost: {
        sent = true
      }
      guard generation == ticket, eligible(target), let posted else {
        throw Failure("Field focus interrupted")
      }
      onReceipt(
        InputReceipt(
          id: r.id, result: "ok", info: "Text field focused. No text entered.",
          postedAtNS: posted, focusVerified: true))
      return
    }
    let (info, posted) = try await perform(r, ticket)
    if generation == ticket { receipt(r.id, "ok", info, posted) }
  }

  private func perform(_ r: Review, _ ticket: Int) async throws -> (String, UInt64?) {
    let data = r.action
    let target = r.frame.surface
    if target.isDesktop {
      guard generation == ticket, now < r.expires, Adapters.allowsDesktopLaunch(data),
        eligible(target)
      else { throw Failure("Desktop changed") }
    }
    let posted: UInt64
    switch r.op {
    case "canvas_text":
      guard r.routine, r.frame.foreground, let request = CanvasText(data, on: target)
      else { throw Failure("Canvas text target unavailable") }
      let timestamp = try await BrowserCanvas.label(
        request, on: target, unchanged: { self.capture.current?.digest == r.frame.digest },
        valid: { self.generation == ticket && self.now < r.expires && self.eligible(target) })
      return ("New drawing text read back. Check its placement and color.", timestamp)
    case "search":
      try Chrome.launch(Chrome.search(data), capture: capture)
      return ("Chrome search requested. Verify results in the new tab.", HostClock.nowNS)
    case "open":
      guard let key = data["target"] as? String else { throw Failure("Unknown application") }
      try adapters.open(key, capture: capture)
      posted = HostClock.nowNS
    case "fill", "insert":
      let entries = try FieldWriter.parse(data)
      let fields = try await FieldWriter.resolve(entries, in: target)
      try await awaitFieldReview(r.frame, ticket: ticket, expires: r.expires)
      guard generation == ticket, eligible(target), now < r.expires,
        capture.current?.digest == r.frame.digest,
        fields.map(\.title).joined(separator: " · ") == r.binding
      else { throw Failure("View changed before dispatch") }
      let insertion = try await FieldWriter.insert(entries, fields: fields, target: target) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
      }
      guard generation == ticket, eligible(target), now < r.expires else {
        throw Failure("Typing interrupted")
      }
      insertionOwnership.remember(insertion.proof)
      return (insertion.info, nil)
    case "revise":
      guard !r.routine, !r.preview.isEmpty, let proof = r.revision,
        proof.field.title == r.binding
      else { throw Failure("Revision review required") }
      let change = try FieldRevision(data)
      let editor = try await change.resolve(proof, target: target)
      guard capture.current?.digest == r.frame.digest else {
        throw Failure("View changed before dispatch")
      }
      try await change.apply(to: editor, span: proof.span) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && self.now < proof.expires
      }
      return ("Verified revised range. Nothing submitted.", nil)
    case "press":
      guard let id = data["id"] as? String else { throw Failure("No control ID") }
      let item = try await Accessibility.resolve(id, on: target)
      guard generation == ticket, eligible(target), item.title == r.binding,
        capture.current?.digest == r.frame.digest
      else { throw Failure("View changed") }
      guard !["AXEmptyField", "AXFocusedField", "AXInsertField"].contains(item.role),
        target.app != Chrome.bundle || !Chrome.isSend(item.title)
      else {
        throw Failure("Ask me to send this draft separately.")
      }
      if target.app == Chrome.bundle {
        if item.role == "AXButton" || BrowserChoice.selectors.contains(item.role) {
          let start = try BrowserButton.click(item, on: target) {
            self.generation == ticket && self.now < r.expires && self.eligible(target)
              && self.capture.current?.digest == r.frame.digest
          }
          return ("Button clicked. Verify the resulting page.", start)
        }
        guard Accessibility.ownsPoint(item, on: target), eligible(target),
          capture.current?.digest == r.frame.digest,
          let page = Chrome.webTarget(item.point, on: target), !page.send
        else { throw Failure("View changed") }
        // The page can redraw synchronously inside AXPress. Fence at call entry
        // and issue one operation only, even if Chrome times out after handling it.
        let start = HostClock.nowNS
        guard AXUIElementPerformAction(item.element, kAXPressAction as CFString) == .success
        else { throw Failure("Control activation unconfirmed") }
        return ("Control activated. Check the resulting page.", start)
      }
      posted = try Input.pointer(
        [
          "x": Double((item.point.x - target.bounds.minX) / (target.bounds.width - 1)),
          "y": Double((item.point.y - target.bounds.minY) / (target.bounds.height - 1)),
        ], target)
    case "key":
      let ripple = EditorShortcut.ripple(data, in: target.app)
      let editorKey = EditorShortcut.supports(data, in: target.app)
      if PremiereWorkspace.accepts(target.app) && (editorKey || ripple) {
        let workspace: PremiereWorkspace
        do {
          let focusTimeline =
            data["key"] as? String == "3" && data["modifiers"] as? [String] == ["shift"]
          workspace = try PremiereWorkspace.inspect(
            target, image: capture.foregroundImage(target),
            focusingTimeline: focusTimeline)
        } catch {
          throw Failure("Editor focus changed before the shortcut")
        }
        if ripple && !workspace.canRipple(after: r.timeline, routine: r.routine) {
          throw Failure("The timeline or linked selection changed. Check the project.")
        }
        guard generation == ticket, now < r.expires, capture.current?.digest == r.frame.digest,
          eligible(target)
        else { throw Failure("View changed before dispatch") }
      } else if r.routine && editorKey {
        guard EditorShortcut.workspace(target), generation == ticket, now < r.expires,
          capture.current?.digest == r.frame.digest, eligible(target)
        else { throw Failure("Editor focus changed before the shortcut") }
      }
      if target.app == Chrome.bundle, data["key"] as? String == "enter",
        (data["modifiers"] as? [String] ?? []).contains(where: { ["cmd", "ctrl"].contains($0) })
      {
        throw Failure("Ask me to send this draft separately.")
      }
      posted = try Input.key(
        data["key"] as? String ?? "", data["modifiers"] as? [String] ?? [], target)
    case "type":
      // Keep a routine browser typing proposal bound to one focused element
      // for the full Unicode stream, including between chunks.
      let bindFocus = target.app == Chrome.bundle && r.routine
      let focus = bindFocus ? FieldWriter.currentFocus(target) : nil
      if bindFocus && focus == nil { throw Failure("Field focus interrupted") }
      posted = try await Input.text(data["text"] as? String ?? "", target) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && (focus.map { FieldWriter.focused($0, target: target) } ?? !bindFocus)
      }
    case "click", "drag", "scroll":
      if r.op != "scroll", target.app == Chrome.bundle, let point = target.point(data),
        let item = Chrome.webTarget(point, on: target), item.send, Chrome.isMailbox(item.page)
      {
        throw Failure("Ask me to send this draft separately.")
      }
      posted = try Input.pointer(data, target)
    case "send_visible":
      guard !assisted(), try Chrome.sendBinding(data, on: target) == r.binding,
        capture.current?.digest == r.frame.digest, eligible(target), now < r.expires,
        submittedViews.insert(r.frame.digest).inserted
      else {
        throw Failure("Draft changed or release unresolved. Inspect Sent.")
      }
      posted = try Input.pointer(data, target)
      return ("Send requested, delivery unknown. Inspect Sent.", posted)
    case "round":
      guard target.app == "com.apple.PhotoBooth",
        let side = data["capture_if"] as? String, ["left", "right"].contains(side),
        let winner = data[side] as? String, let raw = data["shutter"] as? Message,
        let shutter = target.point(raw), shutter.y > target.bounds.midY
      else {
        throw Failure("Invalid conditional capture")
      }
      lease = Lease(
        kind: "round", window: target, until: now + 6, shutter: shutter, winner: winner,
        remaining: 1)
      return ("One conditional photo armed for six seconds", nil)
    case "scan":
      guard assisted(), target.app == "com.apple.QuickTimePlayerX",
        let count = data["samples"] as? Int, (2...48).contains(count)
      else { throw Failure("Invalid search") }
      guard let movie = r.movie, try await QuickTimeTransport.open(target).movie == movie,
        ticket == generation, eligible(target), now < r.expires
      else { throw Failure("Movie changed before search") }
      lease = Lease(
        kind: "scan", window: target, until: now + 65, remaining: count,
        movie: movie, interval: try movie.interval(data))
      return (String(movie.duration), nil)
    case "play", "track":
      if target.app == Chrome.bundle {
        guard try Chrome.pageBinding(target) == r.binding, eligible(target), now < r.expires else {
          throw Failure("Chrome page changed before play")
        }
      }
      let duration = r.op == "track" ? (data["seconds"] as? Int ?? 1) : 65
      lease = Lease(
        kind: r.op, window: target, until: now + Double(min(duration, 65)),
        page: target.app == Chrome.bundle ? r.binding : nil)
      return ("Window permission granted for \(duration) seconds", nil)
    case "video", "compose", "clock", "send":
      guard assisted() else { throw Failure("Enable assisted mode") }
      let info = try await adapters.execute(r)
      if r.op == "clock", data["ticking"] as? Bool == true, generation == ticket {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
          Task { @MainActor in await self?.tick(target, ticket) }
        }
      }
      return (info, nil)
    default: throw Failure("Unsupported operation")
    }
    return ("dispatched", posted)
  }

  private func tick(_ target: Surface, _ ticket: Int) async {
    guard ticket == generation, !clockBusy else { return }
    guard eligible(target), assisted() else {
      fail("Clock stopped")
      return
    }
    clockBusy = true
    defer { clockBusy = false }
    do { try await adapters.tick(target) } catch {
      if generation == ticket { fail("Clock update failed") }
    }
  }
}
