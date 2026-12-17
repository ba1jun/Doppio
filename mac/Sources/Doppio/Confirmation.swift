import Foundation

/// All authorization stays with the native writer. A model, a screen label or a
/// previous response can never supply an answer for the next request.
struct Confirmation {
  enum Answer { case proceed, cancel, clarify, redirect }

  let question: String
  let hint: String
  private let phrases: Set<String>
  private let allowYes: Bool

  static func chinese(_ text: String) -> Bool {
    text.range(of: #"\p{Han}"#, options: .regularExpression) != nil
  }

  init(_ action: Message, chinese: Bool, app: String = "") {
    let op = action["op"] as? String ?? ""
    // Only fixed, content-free questions may go to the speech service.
    let prompt: (String, String, String, String)
    var extra: [String] = []
    switch op {
    case "send", "send_visible":
      prompt = (
        "Should I send the email shown in the draft?", "要发出当前这封邮件吗？", "Send this email", "确认发送邮件"
      )
      extra = [
        "send the email", "send it", "yes send it", "send this message", "发送这封邮件", "确认发送", "发出去吧",
      ]
    case "compose":
      prompt = (
        "Should I replace the subject and body of this draft?", "要替换这封草稿的主题和正文吗？",
        "Replace the draft", "确认替换草稿"
      )
    case "revise" where action["after"] as? String == "":
      prompt = (
        "Should I remove the text I just entered?", "要删除我刚输入的文字吗？", "Remove that text", "确认删除文字"
      )
    case "revise":
      prompt = (
        "Should I replace the text I just entered?", "要替换我刚输入的文字吗？", "Replace that text", "确认替换文字"
      )
    case "round":
      prompt = (
        "Does everyone consent to one photo if the specified player wins?", "所有人都同意在指定玩家获胜时拍一张照片吗？",
        "We agree to the photo", "我们同意拍照"
      )
    case "play":
      prompt = (
        "Should I use arrow keys here for up to 65 seconds?", "可以在这里用方向键操作最多六十五秒吗？",
        "Start playing", "开始操作"
      )
    case "track":
      prompt = (
        "Should I click the matching targets for the specified time?", "要在指定时间内连续点击匹配的目标吗？",
        "Start clicking", "开始点击"
      )
    case "scan", "video":
      prompt = (
        "May I move the playhead in this movie?", "可以移动这段视频的播放位置吗？", "Move the playhead", "移动播放位置"
      )
    case "clock":
      prompt = (
        "Should I update the artwork in this document?", "要修改当前文档的图形吗？", "Update the artwork",
        "更新图形"
      )
    case "open" where action["target"] as? String == "photobooth":
      prompt = ("Should I open the camera preview?", "要打开相机预览吗？", "Open the camera", "确认打开相机")
    case "open":
      prompt = ("Should I open this app?", "要打开这个应用吗？", "Open it", "打开它")
    case "search":
      prompt = ("Should I submit these search terms?", "要用这些关键词搜索吗？", "Run the search", "确认搜索")
    case "scroll":
      prompt = ("Should I scroll here?", "要在这里滚动吗？", "Scroll here", "在这里滚动")
    case "type", "insert", "fill":
      prompt = (
        "Should I enter this text in the indicated field?", "要在指定位置输入这些文字吗？", "Enter the text",
        "确认输入"
      )
    case "key" where EditorShortcut.ripple(action, in: app):
      prompt = (
        "Remove the selected picture and audio and close the gap?", "要删除选中的视频和音频，并合拢空隙吗？",
        "Remove the segment", "确认删除片段"
      )
    case "key":
      prompt = (
        "Should I use this shortcut in the current window?", "要在当前窗口使用这个按键吗？", "Use this key",
        "确认按键"
      )
    case "drag":
      prompt = ("Should I drag between these two points?", "要在这两点之间拖动吗？", "Drag there", "确认拖动")
    case "click" where action["button"] as? String == "double":
      prompt = (
        "Should I double-click this item?", "要双击这个项目吗？", "Double-click it", "确认双击"
      )
      extra = ["double click it", "双击它"]
    default:
      prompt = (
        "Should I click this control in the current window?", "要点击当前窗口里的这个控件吗？", "Click it", "确认点击"
      )
    }
    question = chinese ? prompt.1 : prompt.0
    phrases = Set(([prompt.2, prompt.3] + extra).map(Self.normalized))
    allowYes = ["scroll", "play", "scan", "video"].contains(op)
    hint =
      chinese
      ? "回复“\(prompt.3)”或“取消”，也可以直接修改要求。"
      : "Reply “\(prompt.2)” or “Cancel”, or tell me what to change."
  }

  private static func normalized(_ text: String) -> String {
    text.lowercased().trimmingCharacters(
      in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: ".!。！"))
    )
    .split(whereSeparator: \.isWhitespace).joined(separator: " ")
  }

  func answer(_ text: String) -> Answer {
    let value = Self.normalized(text)
    if phrases.contains(value) { return .proceed }
    switch value {
    case "no", "no thanks", "stop", "cancel", "never mind", "don't", "不要", "不", "取消", "算了", "停止",
      "停一下":
      return .cancel
    case "yes", "ok", "okay", "sure", "go ahead", "好的", "可以", "好", "确认", "是", "是的":
      return allowYes ? .proceed : .clarify
    default: return .redirect
    }
  }

  /// Material terms stay on this Mac. Labels and values are displayed literally,
  /// never interpreted as Markdown, spoken instructions, or accepted answers.
  static func details(_ data: Message, target: Surface, binding: String) -> String {
    func value(_ name: String) -> String { data[name] as? String ?? "" }
    func point(_ data: Message) -> String {
      guard let p = target.point(data) else { return "" }
      return "(\(Int(p.x)), \(Int(p.y)))"
    }
    let op = value("op")
    var lines = [target.app]
    if op == "send" || op == "compose" {
      if let mail = try? JSONSerialization.jsonObject(with: Data(binding.utf8)) as? Message {
        let recipients = mail["recipients"] as? [String] ?? []
        lines += [
          mail["sender"] as? String ?? "", "→ " + recipients.joined(separator: ", "),
          mail["subject"] as? String ?? "", mail["body"] as? String ?? "",
        ]
      }
    } else if !["send_visible", "play", "track"].contains(op) {
      lines.append(binding)
    }
    switch op {
    case "send_visible":
      lines += [
        "→ " + value("recipient"), value("subject"),
        "Check sender, recipients, message and attachments in the open draft.",
      ]
    case "compose":
      lines.append("→ " + value("subject"))
      for p in data["paragraphs"] as? [Message] ?? [] {
        lines.append(
          (p["text"] as? String ?? "") + " · " + (p["font"] as? String ?? "")
            + " \(p["size"] as? Int ?? 0) pt")
      }
      if !value("underline").isEmpty { lines.append("Underline “\(value("underline"))”") }
    case "revise": lines.append("“\(value("before"))” → “\(value("after"))”")
    case "fill": lines += (data["fields"] as? [Message] ?? []).compactMap { $0["text"] as? String }
    case "type", "insert": lines.append(value("text"))
    case "key":
      lines.append(
        ((data["modifiers"] as? [String] ?? []) + [value("key")]).joined(separator: " + "))
    case "click": lines.append(value("button") + " · " + point(data))
    case "drag": lines.append(point(data) + " → " + point(data["end"] as? Message ?? [:]))
    case "scroll": lines.append("\(data["lines"] as? Int ?? 0) lines · " + point(data))
    case "open": lines.append(value("target"))
    case "search": lines.append(value("query"))
    case "play": lines.append((data["directions"] as? [String] ?? []).joined(separator: " → "))
    case "track": lines.append(value("instruction") + " · \(data["seconds"] as? Int ?? 0) s")
    case "round":
      lines.append(
        value(value("capture_if")) + " · 6 s · " + point(data["shutter"] as? Message ?? [:]))
    case "video":
      lines.append(
        "\(data["seconds"] as? Double ?? 0) s"
          + (data["play"] as? Bool == true ? " · Play" : " · Pause"))
    case "scan":
      lines.append(value("subject") + " · \(data["samples"] as? Int ?? 0) seeks in up to 65 s")
    case "clock":
      lines += [
        value("style"), data["create"] as? Bool == true ? "New document" : "Current document",
        data["ticking"] as? Bool == true ? "Live hands" : "Static hands",
      ]
    default: break
    }
    return lines.filter { !$0.isEmpty }.joined(separator: "\n")
  }
}
