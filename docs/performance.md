# Measuring responsiveness

A voice request can spend time in speech detection, transcription, model calls, native validation and the target application. Pick an observable start and finish before comparing runs. Use a monotonic clock within each process. Never subtract a Python timestamp from a Mac timestamp.

## What to measure

| Interval | Start | Finish |
|---|---|---|
| Voice response | End of speech | First audible reply or visible requested effect |
| Recognition | End of speech | Committed transcript |
| Decision | Start of the decision request | Validated choice, including any separate reasoning escalation when reported |
| Dispatch | Proposal sent to the host | Matching receipt, including any time awaiting confirmation |
| Visible reaction | Final native input event | First distinct post-input frame on the same surface |
| Interruption | New speech onset | Local playback cleared, followed separately by recognition of the replacement |
| Task completion | Initial instruction | Independently verified result in the target application |

A frame change can be unrelated to the request. Check the actual controls, pixels or saved document. A cleared playback queue cannot establish what a listener heard. Include failures, corrections, and first-use warmup when presenting end-to-end times. Report sample counts, p50 and p95 with the chosen hardware, provider settings and measurement window.

## Diagnostics

- For one development launch, run `make measure-next-start`, then reopen the development app. Use `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` to summarize numeric events. [Deployment](deployment.md#operations) covers standalone logging.
- `make reaction RUNS=5` measures repeated visual targeting through the packaged service. This spends API credits. Reanalyze the timestamped file with `.venv/bin/python -m benchmark.latency path/to/runs.jsonl`. Preserve failed attempts.
- The [moving target](../benchmark/README.md#moving-target) measures actual browser input. Its clock includes browser rendering and event delivery. Keep it separate from the controller measurement.
- [OSWorld](osworld.md) measures guest task outcomes. Host boot time, model time, simulated-user steps and evaluator time have different boundaries.

## Finding delays

If recognition is slow, compare detected silence, local turn scoring and ASR completion. If a choice is slow, separate Jev from a new Terra request. Check model effort, network latency and observation freshness before changing policy. For delayed desktop input, examine confirmation time, frame changes and native focus checks. For speech, separate first audio from final playback. Batch TTS must finish one phrase before the player can start.

The target is low interaction latency while retaining cancellation and ownership checks. Report results for the exact release and task set. No reference system’s performance or benchmark score is implied.
