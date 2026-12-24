import SwiftUI

/// Only explicit notes and counts cross sessions. Live titles stay in memory.
@MainActor final class TaskNotes: ObservableObject {
  struct Note: Codable, Identifiable {
    let id: UUID
    let text: String
    let steps: Int
    let proposals: Int
  }

  private let key = "taskNotes.v1"
  private let defaults: UserDefaults
  @Published private(set) var items: [Note] = []
  private(set) var readable = true

  init(defaults: UserDefaults) {
    self.defaults = defaults
    guard defaults.object(forKey: key) != nil else { return }
    guard let data = defaults.data(forKey: key), data.count <= 32768,
      let notes = try? PropertyListDecoder().decode([Note].self, from: data),
      notes.count <= 16, Set(notes.map(\.id)).count == notes.count,
      notes.allSatisfy({
        (1...240).contains($0.text.unicodeScalars.count) && $0.steps >= 0 && $0.proposals >= 0
      })
    else {
      readable = false
      return
    }
    items = notes
  }

  func save(_ text: String, for task: TaskRow) -> Bool {
    let note = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard readable, items.count < 16, (1...240).contains(note.unicodeScalars.count) else {
      return false
    }
    let entry = Note(id: UUID(), text: note, steps: task.steps, proposals: task.proposals)
    return store([entry] + items)
  }

  func forget(_ id: UUID) {
    guard readable, items.contains(where: { $0.id == id }) else { return }
    _ = store(items.filter { $0.id != id })
  }

  private func store(_ notes: [Note]) -> Bool {
    guard let data = try? PropertyListEncoder().encode(notes), data.count <= 32768 else {
      return false
    }
    if notes.isEmpty {
      defaults.removeObject(forKey: key)
    } else {
      defaults.set(data, forKey: key)
    }
    items = notes
    return true
  }
}

struct TaskPanel: View {
  @ObservedObject var model: Companion
  @ObservedObject var notes: TaskNotes
  @State private var editing: Int?
  @State private var text = ""

  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 12) {
        Text("This session").font(.headline)
        if model.taskRows.isEmpty {
          Text("No current tasks").foregroundStyle(.secondary)
        }
        ForEach(model.taskRows) { row in
          task(row)
          Divider()
        }
        Text("Saved on this Mac").font(.headline)
        Text("Notes stay here after Stop. Check any previous changes before giving a new instruction.")
          .font(.caption).foregroundStyle(.secondary)
        if !notes.readable {
          Text("Saved notes could not be read. Saving is disabled.")
        } else if notes.items.count == 16 {
          Text("Delete a note to save another.")
        }
        ForEach(notes.items) { note in
          VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: note.text).textSelection(.enabled)
            HStack {
              progress(note.steps, note.proposals)
              Spacer()
              Button("Delete", role: .destructive) { notes.forget(note.id) }
            }
          }
        }
      }.frame(maxWidth: .infinity, alignment: .leading).padding()
    }.frame(width: 340, height: 380).controlSize(.small).foregroundStyle(.primary)
  }

  private func progress(_ steps: Int, _ proposals: Int) -> some View {
    Text("Planning steps \(steps) · Proposals \(proposals)").font(.caption)
      .foregroundStyle(.secondary)
  }

  private func task(_ row: TaskRow) -> some View {
    VStack(alignment: .leading, spacing: 5) {
      HStack {
        Text("#\(row.id)").monospacedDigit()
        Text(row.status.rawValue.capitalized).fontWeight(.medium)
      }
      Text(verbatim: row.title).lineLimit(3)
      progress(row.steps, row.proposals)
      if row.receipt != .none {
        Text("Last receipt · \(row.receipt.rawValue)").font(.caption)
      }
      if row.status == .review {
        Text("Inspect the result before giving a new instruction.").foregroundStyle(.orange)
      }
      HStack {
        Group {
          if row.status == .paused && row.proposals == 0 {
            Button("Resume") { model.manage(row, .resume) }
          }
          if row.status == .running || row.status == .waiting {
            Button("Pause") { model.manage(row, .pause) }
          }
          if ![.finished, .failed, .cancelled].contains(row.status) {
            Button("Cancel") { model.manage(row, .cancel) }
          }
        }.disabled(!model.canManage(row))
        Spacer()
        Button("Add note") {
          editing = row.id
          text = ""
        }.disabled(!notes.readable || notes.items.count >= 16 || editing != nil)
      }
      if editing == row.id {
        TextField("Local note · no secrets", text: $text, axis: .vertical)
          .lineLimit(1...4).textFieldStyle(.roundedBorder)
        HStack {
          Text("\(text.unicodeScalars.count)/240").font(.caption)
          Spacer()
          Button("Discard") {
            editing = nil
            text = ""
          }
          Button("Save") {
            if notes.save(text, for: row) {
              editing = nil
              text = ""
            }
          }.disabled(
            text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
              || text.unicodeScalars.count > 240)
        }
      }
    }
  }
}
