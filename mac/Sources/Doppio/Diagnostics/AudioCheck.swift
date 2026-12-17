import AVFoundation
import AppKit

/// Aggregates only, measured before any generated stimulus is mixed in.
/// A value of zero distinguishes digital silence from a low ambient level.
struct MicrophoneSignal {
  private(set) var samples = 0
  private(set) var nonzero = 0
  private(set) var peak = 0

  mutating func observe(_ input: Data) {
    input.withUnsafeBytes { bytes in
      for i in 0..<(bytes.count / 2) {
        let value = Int(bytes.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))
        samples += 1
        if value != 0 { nonzero += 1 }
        peak = max(peak, abs(value))
      }
    }
  }

  func fields(_ phase: String) -> [String: Int] {
    [
      "input_samples_" + phase: samples, "nonzero_samples_" + phase: nonzero,
      "peak_pcm16_" + phase: peak,
    ]
  }

  var status: String {
    if samples == 0 { return "no_input_samples" }
    return nonzero == 0 ? "silent_input" : "passed"
  }
}

struct MicrophoneMeasurements {
  private(set) var before = MicrophoneSignal()
  private(set) var during = MicrophoneSignal()
  private(set) var afterCue = MicrophoneSignal()
  private var began = false

  mutating func observe(_ block: Data, playing: Bool, cued: Bool = false) {
    if playing {
      began = true
      during.observe(block)
    } else if !began {
      before.observe(block)
    }
    if cued { afterCue.observe(block) }
  }

  func add(to packet: inout Message, audio: Audio) {
    for (name, signal) in [
      ("before_playback", before), ("during_playback", during),
      ("after_cue", afterCue),
    ] {
      for (key, value) in signal.fields(name) { packet[key] = value }
    }
    packet["input_mode"] = audio.inputMode
    packet["output_mode"] = audio.outputMode
    packet["startup_repairs"] = audio.startupRepairs
    if let code = audio.startupErrorCode { packet["audio_start_error_code"] = code }
    packet.merge(audio.renderReport) { current, _ in current }
  }
}

/// Read permission and route state without requesting access or creating an audio graph.
enum MicrophoneStatus {
  static var permission: String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
  }

  static var inputAvailable: Bool { AudioRoute.current().input != nil }

  static var readiness: String {
    let access = permission
    guard access == "authorized" else { return "microphone_" + access }
    return inputAvailable ? "passed" : "microphone_missing"
  }
}

/// Hardware path check. The service and network stay disconnected. Output is supplied PCM,
/// input is counted and discarded locally. This deliberately never stores microphone samples.
@MainActor final class AudioCheck {
  private static var running: AudioCheck?
  private let audio = Audio()
  private var started = 0.0
  private var microphone = 0
  private var simultaneous = 0
  private var submitted = 0
  private var releasedAt = 0.0
  private var rate = 0.0
  private var playbackCallbacks = 0
  private var stopped = false
  private var largestGap = 0.0
  private var lastCallback = 0.0
  private var speakingAt = 0.0
  private let meter = CommandLine.arguments.contains("--meter")
  private let monitor = CommandLine.arguments.contains("--monitor")
  private var drained = false
  private var measurements = MicrophoneMeasurements()
  private var now: Double { ProcessInfo.processInfo.systemUptime }

  static func start() {
    let check = AudioCheck()
    running = check
    Task { await check.run() }
  }

  private func report(_ status: String) -> Never {
    var values: [String: Any] = [
      "status": status, "input_samples": microphone, "output_samples_enqueued": submitted,
      "mic_samples_during_output": simultaneous, "max_input_gap_ms": Int(largestGap * 1000),
      "local_stop_call_ms": rate, "playback_callbacks": playbackCallbacks,
      "player_cleared": stopped, "mic_recorded_or_uploaded": false,
      "status_only": CommandLine.arguments.contains("--status"),
      "microphone_permission": MicrophoneStatus.permission,
      "input_available": MicrophoneStatus.inputAvailable,
      "output_available": AudioRoute.current().output != nil,
      "paired_bluetooth_defaults": AudioRoute.current().pairedBluetooth,
    ]
    if !meter {
      values["screen_permission"] = CGPreflightScreenCaptureAccess()
      values["accessibility_permission"] = AXIsProcessTrusted()
    }
    values["meter_only"] = meter
    values["monitor"] = monitor
    values["playback_drained"] = drained
    if CommandLine.arguments.contains("--status") {
      values["monitor_supported"] = true
    }
    measurements.add(to: &values, audio: audio)
    if let data = try? JSONSerialization.data(withJSONObject: values, options: [.sortedKeys]) {
      FileHandle.standardOutput.write(data + Data([10]))
    }
    exit(status == "passed" ? 0 : 1)
  }

  private func run() async {
    if CommandLine.arguments.contains("--status") { report(MicrophoneStatus.readiness) }
    if monitor && meter { report("invalid_mode") }
    let bytes = meter ? Data() : FileHandle.standardInput.readDataToEndOfFile()
    guard meter || (bytes.count >= 48000 && bytes.count <= 480000 && bytes.count.isMultiple(of: 2))
    else {
      report("need_24khz_pcm16_mono")
    }
    if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
      _ = await AVCaptureDevice.requestAccess(for: .audio)
    }
    let readiness = MicrophoneStatus.readiness
    guard readiness == "passed" else { report(readiness) }
    audio.interrupted = { [weak self] in self?.report("audio_route_lost") }
    audio.playbackLevel = { [weak self] level in
      guard let self else { return }
      if level == nil { self.stopped = true } else { self.playbackCallbacks += 1 }
    }
    do {
      try audio.start(mic: true, voice: !meter) { [weak self] block in
        guard let self else { return }
        let t = self.now
        if self.lastCallback > 0 { self.largestGap = max(self.largestGap, t - self.lastCallback) }
        self.lastCallback = t
        self.microphone += block.count / 2
        self.measurements.observe(block, playing: self.speakingAt > 0 && self.releasedAt == 0)
        if self.speakingAt > 0 && self.releasedAt == 0 {
          self.simultaneous += block.count / 2
        }
      }
      if meter {
        try await Task.sleep(for: .seconds(5))
        audio.stop()
        let signal = measurements.before
        report(signal.samples < 16000 && signal.samples > 0 ? "device_gap" : signal.status)
      }
      try await Task.sleep(for: .milliseconds(550))
      let readyBy = now + 4
      while !audio.outputReady && now < readyBy {
        try await Task.sleep(for: .milliseconds(20))
      }
      guard audio.outputReady else { report("output_not_ready") }
      started = now
      // Keep the bounded production lead. Monitor mode plays this exact
      // sample once to completion instead of testing a mid-phrase clear.
      while monitor ? submitted * 2 < bytes.count : now - started < 1.8 {
        let offset = (submitted * 2) % bytes.count
        let count = min(3840, bytes.count - offset)
        guard audio.play(bytes.subdata(in: offset..<(offset + count))) else {
          report("output_interrupted")
        }
        submitted += count / 2
        if speakingAt == 0 { speakingAt = now }
        let lead = Double(submitted) / 24000 - (now - started)
        if lead > 0.35 { try await Task.sleep(for: .seconds(lead - 0.35)) }
      }
      if monitor {
        let drainBy = started + Double(submitted) / 24000 + 3
        while audio.playbackPending && now < drainBy {
          try await Task.sleep(for: .milliseconds(20))
        }
        drained = !audio.playbackPending
        guard drained else {
          audio.stop()
          report("playback_timeout")
        }
      }
      releasedAt = now
      if !monitor {
        audio.silence()
        rate = (now - releasedAt) * 1000
      }
      let atStop = microphone
      try await Task.sleep(for: .milliseconds(450))
      audio.stop()
      let render = audio.renderReport
      guard (render["render_nonzero_rms_windows"] as? Int ?? 0) > 0,
        render["render_invalid_samples"] as? Int == 0
      else {
        report("no_rendered_audio")
      }
      if monitor {
        report(
          drained && submitted * 2 == bytes.count && simultaneous > 0 && microphone > atStop
            ? "passed" : "device_gap")
      }
      report(
        playbackCallbacks >= 2 && stopped && simultaneous >= 16000 && microphone > atStop
          && submitted > 43200 ? "passed" : "device_gap")
    } catch {
      audio.stop()
      report("engine_error")
    }
  }
}
