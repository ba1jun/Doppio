# Realtime-Bench 1.5 on Linux

Use the [official release](https://github.com/RealtimeAgents/Realtime-Bench/releases/tag/env-1.5) on a dedicated Linux x86-64 worker with unprivileged user namespaces. The [upstream guide](https://github.com/RealtimeAgents/Realtime-Bench) describes the public Work, Life and Play tasks. The commands below run local experiments only. Never publish an episode directory or upload private diagnostics.

## Provision and verify

Run from the checkout root. Use Python 3.13 for Doppio and the separate Python environment installed by the release for Tide. The setup script requires Bash, curl, unzip, uv, sha256sum and either Apptainer 1.4.x or dpkg-deb for the local 1.4.5 extraction. Omit `--local-apptainer` to use the host installation. No privileged installation is needed on a provisioned host.

```sh
make setup
./scripts/realtime-bench-setup.sh --local-apptainer
.venv/bin/python -m unittest tests.test_realtime_bench
.venv/bin/python -m benchmark.realtime_bench.runner --task all --rounds 3 --name check --check
```

The script verifies the archive, local runtime package if used, and six image checksums. Reuse a trusted extraction under ignored `var/realtime-bench/`. The runner checks the public manifest, Tide suite and harness hashes. A changed release requires a separate review. No lookup of task definitions, grading code or expected answers is needed.

## Run

The default observer checks MCP, the first image, timing, natural completion and scoring. It sends no GUI input. In turn-based mode an empty decision advances the protocol. Give each experiment a new name.

```sh
.venv/bin/python -m benchmark.realtime_bench.runner --task rt_cuewright_street_wash_at_the_door_a --mode streaming --name observer-stream
.venv/bin/python -m benchmark.realtime_bench.runner --task rt_cuewright_street_wash_at_the_door_a --mode turn_based --name observer-turn
.venv/bin/python -m benchmark.realtime_bench.report results/realtime-bench/observer-stream
.venv/bin/python -m benchmark.realtime_bench.runner --task all --jobs 3 --name observer-all
```

Use the [configured providers](../../docs/models.md). `--live --check` validates the local configuration without contacting a model. A run with `--live` and no `--check` sends public guest images and instructions to the configured providers and can incur charges. Obtain authorization before each agreed scope. Inspect protocol errors, model availability, input receipts and grading after each stage before expanding.

```sh
.venv/bin/python -m benchmark.realtime_bench.runner --live --check --task all --rounds 3 --name preflight
.venv/bin/python -m benchmark.realtime_bench.runner --live --task rt_cuewright_street_wash_at_the_door_a --name a-smoke
.venv/bin/python -m benchmark.realtime_bench.runner --live --task sample --name b-sample
.venv/bin/python -m benchmark.realtime_bench.runner --live --task all --name c-full
.venv/bin/python -m benchmark.realtime_bench.runner --live --task all --rounds 3 --name d-repeats
```

The default mode is `streaming`. The balanced view fits within 1280 × 1280 using JPEG. Select `--profile native` for original pixels subject to the frame size cap. Freeze the mode and profile across comparisons. The sample takes the first public ID per category in manifest order. The three rounds run in the same order with a new guest, gateway and session each time. Record the upstream seed as provided. Keep development and formal runs separate.

The default is one worker. Set `--jobs 2` through `--jobs 8` to run independent Tide lanes on a provisioned machine. Each worker has a separate process and usage meter. The parent records results in completion order and waits for every task in a round before starting the next round. A halt prevents new attempts while active workers finish. Keep concurrency fixed across comparisons and check CPU, memory and provider limits before increasing it.

## Execution boundary

1. The runner starts `tide serve` with a minimal environment and reads the loopback credential from a pipe. It initializes MCP, lists tools and calls `task`. For typed receipts it uses the same episode's HTTP `sheet`, `look`, `act` and streaming `cancel` operations with protocol 0.3.0. Only default wall-clock screenshot episodes are supported.
2. The adapter supplies public goals, declared keys, screenshots and subsequent user messages to the existing OSWorld `GuestSession` and `GuestModels`. Doppio's product `Session` owns decisions, review, revocation and visual verification. The adapter submits the public goal as the initial request. The policy has no file, DOM, shell, evaluator or native input tool. There is no operator to approve a disputed effect.
3. Each new frame is bound to its ID, geometry and sequence. Streaming reads continue during inference and while the action reply is pending. If a new instruction revokes a pending action, the runner requests cancellation immediately. Turn-based decisions bind to one decision ID and acknowledge settlement before the next view. Only a current routine click, drag, scroll, key or literal text proposal may cross the boundary. At most one effect is outstanding. A pending submission is never replayed. Only a matching applied receipt reaches the product. A streaming look that overlaps the action or carries its receipt can contain older pixels. The controller receives those pixels before the receipt and needs a later change to verify a reaction. The referee determines the final outcome.
4. An idle session can receive a later public message. A revoked or failed session stops issuing input. Cancellation can only prevent actions that have not started. The referee owns task end. Local watchdogs bound transport, startup and shutdown and leave failures visible. A broken episode, changed source or provider failure without dispatch stops the batch. Inspect remaining planned attempts before any new experiment.

The adapter intersects the task sheet with the product action set. A drag uses one Tide action with both endpoints mapped from the same frame. Coincident endpoints are rejected. The OSWorld writer keeps its existing input restrictions. Single, double and right clicks, vertical scroll, key chords and text use their corresponding Tide inputs. Wait and completion stay local. The report lists unsupported inputs in `unmapped_inputs`. These include triple clicks, pointer motion, held keys and separate button or key press and release operations. The adapter cannot infer a hold from a tap or split one approved gesture into multiple effects.

This measures screenshot-based interaction on an isolated Linux guest. It does not validate microphone input, ASR, TTS, macOS Accessibility, physical input, durable cross-session memory or the full conversational intent path.

## Records and interpretation

Each private `results/realtime-bench/<name>/` contains a declared `plan.json`, public `card.yaml`, one numeric `runs.jsonl` record per attempt and `summary.json`. Rebuild the summary with the report command above after interruption. Scored records must match the agent identity in the plan. Keep upstream files under `var/realtime-bench/env/temp/` private. They may include screenshots, recordings and action contents. Never commit them.

- Only a matching, complete Tide report supplies success. A timeout scored as a failure remains in the denominator. Invalid and missing attempts are separate. A partial schedule has no overall Pass@1 or Pass³. On a complete balanced schedule Pass@1 is the fraction of successes. Pass³ counts tasks with all three attempts successful. An observer produces no agent rates.
- The local monotonic clock measures first view to dispatch and receipt, image preprocessing, controller events and intervals between submissions within each episode. Receipt latency excludes time spent waiting to publish the receipt to the controller. Long-poll time includes waiting for a frame. Transport and controller timings can overlap. Repeated input means adjacent identical payloads. This alone gives no evidence of an error.
- The [public Time per Step definition](https://realtimeagents.org/skydive-index/) measures the mean interval between actions. After the guest closes, the runner reads only timing and status information from the Tide trace for this attempt. Local `time_per_step_s` pools adjacent applied action completion intervals in world seconds within each episode. Streaming uses `ActionResolved.finished_at` and checks the applied count against the report. Turn-based runs use `ActionApplied.action_clock_position`. An episode with fewer than two applied actions contributes no interval. Missing or inconsistent traces, incomplete schedules and empty samples yield a null rate. Check `timed_episodes`, `episodes_with_steps` and `step_intervals` for coverage. The leaderboard does not specify the exact timestamp or weighting convention. `official_time_per_step_s` remains unset.
- Results include per-round, per-category and per-task breakdowns. Missing model costs and token counts are flagged. The first semantically effective action is unavailable from these receipts. Keep the local mean and P50, P90 and P95 dispatch intervals separate from execution timing. The first diagnostic signal suggests an inspection point. Root cause remains unknown until independent evidence supports attribution.
- A terminal rejection can distinguish a policy denial, an invalid plan or a changed view before dispatch. Diagnostics retain the first relevant event in `signal` and the original stop in `raw_stop`. An invalid follow-up plan can occur after a target was lost or an effect could not be verified.
- Compare paired task IDs and rounds at fixed model revisions, settings, seed, profiles and release hashes. Report every failure and missing trial. Local ratings and diagnostics do not constitute a [leaderboard submission](https://github.com/RealtimeAgents/Realtime-Bench/blob/main/docs/submit.md).
