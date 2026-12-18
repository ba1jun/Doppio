# Working on Doppio

Doppio is a full-duplex desktop agent. Implement capabilities that generalize across documents, languages and applications. Keep presentation projects, recording tools, prompt playlists, benchmark adapters and test doubles out of the product. Never choose a response or effect from a test phrase or task ID.

## Start here

1. Read [architecture](docs/architecture.md), [the interaction contract](docs/protocol.md) and [authority and privacy](docs/safety.md). Check `git status --short`. Preserve operator changes and private configuration.
2. Run `make setup` to sync the locked Python 3.13 environment. This creates missing `.env` and `config/credentials.yaml` files without overwriting them. `make doctor` checks configuration offline.
3. Use `make mac` for a development app and `make run` to open the existing build. Use `make candidate` to verify a standalone app and ZIP without replacing the active copy. A packaged app always uses its embedded service.
4. Check for an existing pin before replacing a granted app. `make pin-mac` protects the app and archives for the current boot. `make check-pin` verifies them. Respect active pins and use the [release procedure](docs/deployment.md#permission-identity-during-development). An ad-hoc rebuild can invalidate macOS permissions.

## Change the right layer

- **Python** · Read [the backend guide](docs/backend.md). Keep data and invariants in `doppio/domain`, workflows and ports in `doppio/core`, lifecycle and cancellation in `services`, host boundaries in `adapters` and API encoding in `providers`. Preserve public imports. Use monotonic deadlines, bounded media and explicit cancellation.
- **Models** · All four primary roles use configured APIs. A confident choice can handle a scoped single step. Unresolved choices go to the configured reasoner. Never use a canned fallback, lower a confidence threshold to force a result or approve a disputed action. Interruptions cancel work and queued audio. Preserve the new utterance and recheck the screen before continuing.
- **Speech** · `turn/` runs the isolated local voice activity and turn boundary worker for batch ASR. Retain its lockfile, asset revisions, hashes and [usage terms](docs/turns.md). Use `make turns` and `make check-turns` on a provisioned machine. Keep weights, voice references, provider addresses and secrets out of the application.
- **Mac** · `mac/Sources/Doppio/` owns permissions, session UI, capture, playback and desktop input. [Window selection](docs/windows.md) starts automatically after setup. Keep the microphone opt-in. Require the exact foreground surface for global input and guidance. Only a verified routine Accessibility button can act while covered. Keep local stop independent of provider availability.
- **Effects** · Add a typed action, capability scope, model instructions, Mac validation, revocation, receipt and negative tests. Recheck protected input, ownership, consent and stale observations at dispatch. Fixed integrations live in `mac/Resources/`. Model output is data only. Never run generated code. Never auto-approve send, capture, overwrite, purchase or account changes. Bind a confirmation to the current effect. Never retry an uncertain external effect.
- **Applications** · Use the visible browser and native controls by default. Excalidraw runs on its public HTTPS site in Chrome. Keep application-specific scripting behind the assisted option. See [integrations](docs/adapters/README.md). Avatar imports carry declarative data only. Preview all poses with the [avatar skill](skills/create-avatar/SKILL.md).
- **Evaluation** · `benchmark/` separates model and host measurements from [OSWorld](docs/osworld.md). Only a disposable guest may run guest actions. Pin code, tasks and assets under ignored `var/osworld/`. Keep evaluator details and task answers inaccessible to the policy.

## Verify changes

| Change | Checks |
|---|---|
| Python or application adapters | `make test-core` runs Ruff, unittest, Node tests and script syntax checks. Use Node 22+. |
| Swift or macOS input | `make test-mac` uses isolated capture and activity monitors. Exercise cancellation, wrong target and stale evidence. |
| Wire contract | Update [the schema and fixtures](protocol/README.md), run `make protocol-schema`, then `make test-protocol`. |
| Release | Run `make test`, `make test-protocol` and `make candidate`. Review the [release checklist](docs/acceptance.md). Keep the dependency locks, template, notices, signature verification and ZIP audit. |
| Explicit live checks | `make probe`, `make live`, `make live-mac`, `make live-edit` and `make speech` contact real services and can incur charges. See [evaluation](benchmark/README.md). |

Format only files you changed with `.venv/bin/ruff format` or `xcrun swift-format format --in-place`. Update affected guides. Only [PR authors with Maintain or Admin access](CONTRIBUTING.md#open-a-pull-request) may change the top-level [English](README.md) and [Simplified Chinese](README.zh-CN.md) READMEs. Keep them aligned. All other docs and READMEs are open to contributions. For host tests use disposable documents and consented accounts. Any live microphone transmission needs explicit consent and a private room. Keep device and live tests out of default CI.

## Release hygiene

Never commit or log credentials, raw recordings, screen contents, user prompts, operator-specific configuration or evaluator artifacts. Keep these out of exceptions, process arguments and documentation. Use ignored `var/` and `results/` for private work. Report the exact checks, attempted counts, skips and blockers. A synthetic view, key receipt or model answer alone cannot prove application success. Keep local diagnostics separate from official benchmark scores.
