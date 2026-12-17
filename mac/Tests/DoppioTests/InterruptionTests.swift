import AVFoundation
import CoreAudio
import XCTest

@testable import Doppio

final class InterruptionTests: XCTestCase {
  func testSystemOutputDoesNotRequireOrActivateMicrophone() {
    let speaker = AudioRoute.Endpoint(id: 5, transport: kAudioDeviceTransportTypeBuiltIn)
    let mic = AudioRoute.Endpoint(id: 7, transport: kAudioDeviceTransportTypeUSB)
    let noMic = AudioRoute(input: nil, output: speaker)
    let duplex = AudioRoute(input: mic, output: speaker)
    XCTAssertTrue(noMic.matchesSystem(duplex, microphone: false))
    XCTAssertFalse(duplex.matchesSystem(noMic, microphone: true))
    XCTAssertFalse(duplex.matchesSystem(AudioRoute(input: mic, output: nil), microphone: false))
    XCTAssertFalse(duplex.matchesSystem(AudioRoute(input: mic, output: mic), microphone: false))
  }

  func testOnlyMatchedBluetoothUsesHeadsetOnFirstAttempt() {
    typealias Endpoint = AudioRoute.Endpoint
    let bluetooth = kAudioDeviceTransportTypeBluetooth
    let builtIn = Endpoint(id: 5, transport: kAudioDeviceTransportTypeBuiltIn)
    let mic = Endpoint(id: 1, transport: bluetooth, uid: "00-11-22-33-44-55:input")
    let phones = Endpoint(id: 2, transport: bluetooth, uid: "00-11-22-33-44-55:output")
    let paired = AudioRoute(input: mic, output: phones)
    XCTAssertTrue(paired.pairedBluetooth)
    XCTAssertEqual(paired.graph(microphone: true, recovering: false), .headset)
    let mixed = AudioRoute(input: mic, output: builtIn)
    XCTAssertEqual(mixed.graph(microphone: true, recovering: false), .processed)
    XCTAssertEqual(mixed.graph(microphone: true, recovering: true), .independent)
    XCTAssertTrue(mixed.graph(microphone: true, recovering: true).split)
    XCTAssertEqual(mixed.graph(microphone: false, recovering: true), .outputOnly)
    XCTAssertEqual(
      AudioRoute(input: builtIn, output: builtIn).graph(microphone: true, recovering: true),
      .processed)
    XCTAssertTrue(paired.sameDevices(as: paired))
    XCTAssertFalse(AudioRoute(input: mic, output: builtIn).pairedBluetooth)
    XCTAssertFalse(AudioRoute(input: builtIn, output: builtIn).pairedBluetooth)
    XCTAssertFalse(AudioRoute(input: nil, output: phones).pairedBluetooth)
    XCTAssertFalse(AudioRoute(input: mic, output: nil).pairedBluetooth)
    let other = Endpoint(id: 2, transport: bluetooth, uid: "00-11-22-33-44-56:output")
    let changed = AudioRoute(input: mic, output: other)
    XCTAssertFalse(changed.pairedBluetooth)
    XCTAssertFalse(paired.sameDevices(as: changed))
    let single = Endpoint(id: 4, transport: kAudioDeviceTransportTypeBluetoothLE)
    XCTAssertTrue(AudioRoute(input: single, output: single).pairedBluetooth)
    let input = Endpoint(id: 1, transport: bluetooth, related: [2])
    XCTAssertFalse(AudioRoute(input: input, output: phones).pairedBluetooth)
    let related = Endpoint(id: 2, transport: bluetooth, related: [1])
    XCTAssertTrue(AudioRoute(input: input, output: related).pairedBluetooth)
  }

  func testConverterTracksBluetoothProfileFormatChanges() throws {
    let converter = MicrophoneConverter()
    for rate in [48000.0, 24000.0, 16000.0] {
      let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1))
      let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 960))
      buffer.frameLength = 960
      let samples = try XCTUnwrap(buffer.floatChannelData?[0])
      for i in 0..<960 { samples[i] = 0.3 * sin(Float(i) * 0.08) }
      let (data, level) = try XCTUnwrap(converter.samples(buffer))
      XCTAssertGreaterThan(level, 0.1)
      XCTAssertEqual(Double(data.count / 2), 960 * 16000 / rate, accuracy: 64)
    }
  }

  func testMeterSeparatesSilentInputFromPlaybackAndCue() {
    var meter = MicrophoneMeasurements()
    XCTAssertEqual(meter.before.status, "no_input_samples")
    meter.observe(Data(repeating: 0, count: 8), playing: false)
    XCTAssertEqual(meter.before.status, "silent_input")
    meter.observe(Data([0, 128, 1, 0, 0, 0]), playing: true)
    meter.observe(Data([0, 0]), playing: true, cued: true)
    meter.observe(Data([3, 0]), playing: false, cued: true)
    XCTAssertEqual(meter.before.samples, 4)
    XCTAssertEqual(meter.during.samples, 4)
    XCTAssertEqual(meter.during.nonzero, 2)
    XCTAssertEqual(meter.during.peak, 32768)
    XCTAssertEqual(meter.afterCue.peak, 3)
    XCTAssertEqual(meter.afterCue.nonzero, 1)
    XCTAssertEqual(meter.afterCue.status, "passed")
  }
}
