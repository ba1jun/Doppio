# Contributing to Doppio

Thanks for helping improve Doppio. A good first contribution could be a clearer setup step, a regression test for an interrupted reply, or a fix for window selection when two documents have similar names.

[Roadmap](README.md#roadmap) · [Documentation](docs/README.md) · [Open issues](https://github.com/bigai-nlco/Doppio/issues) · [WeChat group](README.md#contribute)

## Where to start

Search [issues](https://github.com/bigai-nlco/Doppio/issues) and [pull requests](https://github.com/bigai-nlco/Doppio/pulls) for related work. Small fixes can go straight to a pull request. For a new feature or an architectural change, discuss the problem in an issue first so others can help narrow the scope.

| What you want to do | Where to go | What helps |
|---|---|---|
| Report a bug | [Open an issue](https://github.com/bigai-nlco/Doppio/issues/new) | Include the Doppio version or commit, OS version, steps to reproduce, expected result and actual behavior. Mention the target app and whether you used voice or keyboard. |
| Fix a documentation gap | Send a pull request or [suggest a change to the main READMEs](#open-a-pull-request). | Link the section and describe where you got stuck and what would help. |
| Propose a feature or integration | Start or join an issue | Describe the task, what happens today and the smallest change that would help. Flag any new permissions or data sent to a provider. |
| Get setup help or find a testing partner | [Join the WeChat group](README.md#contribute) | Mention your platform and the step you want to test. Remove private details from any error message. |

Keep credentials, private configuration, screen contents, recordings, user prompts and conversation logs out of reports, commits and test output. Use invented examples to reproduce a problem.

## Set up a checkout

Fork [Doppio](https://github.com/bigai-nlco/Doppio), clone your fork and create a branch from `main`. With [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22 or newer installed, you can run the core tests from the repository root on Linux or macOS.

```sh
make setup
make test-core
```

`make setup` syncs the locked Python 3.13 environment and creates `.env` and `config/credentials.yaml` only if missing. The core tests run without API keys, a microphone or desktop permissions.

### Working on the Mac app

Use macOS 14+ and Xcode 16+. You can run `make test-mac` and `make test-interaction` without launching Doppio. Rebuilding can invalidate existing macOS permissions. If you have an authorized build, [protect it with `make pin-mac`](docs/deployment.md#permission-identity-during-development) before rebuilding. Verify an existing pin with `make check-pin`.

For an interactive session, [configure the APIs](README.md#configure-the-apis) and run `make doctor` to check your configuration offline. `make mac` builds the development app. `make run` opens the existing build or builds it on first use. A packaged app uses its embedded Python service.

> [!IMPORTANT]
> Window sharing starts automatically after permission setup. Screen content and instructions may reach your configured providers. Use disposable documents and authorized test accounts. Check the window badge before submitting a request. Press **Escape twice** to end the session. Leave the microphone off unless everyone present has consented and you are in a private room.

## Make the change

Start with the [development guide](AGENTS.md), [architecture](docs/architecture.md), [interaction contract](docs/protocol.md) and [authority and privacy rules](docs/safety.md).

- In the [Python controller](docs/backend.md), send unresolved choices to the configured reasoner. On interruption, cancel pending work and queued audio, preserve the new utterance and recheck the window before continuing.
- For a [new desktop action](docs/adapters/README.md#adding-a-capability), define a typed operation, its scope, cancellation behavior and receipt. The Mac must recheck consent, the exact target and current evidence immediately before input. Test focus changes, stale observations and loss of permission. Never retry an action whose external effect is uncertain.
- Keep [benchmarks](benchmark/README.md) and test doubles outside the product. A fix should work across documents, languages and apps. Never select a response or action from a test phrase or task ID.

## Choose the right checks

| Changed area | What to run |
|---|---|
| Documentation | `.venv/bin/python -m unittest tests.test_documentation -v` checks local links, headings and documented commands. |
| Python or application adapters | `make test-core` runs Ruff, Python and Node tests, and script syntax checks. |
| Swift or macOS input | `make test-mac` runs the Swift suite. Use `make test-interaction` for focused controller and native input regressions without replacing the signed app. |
| Messages between Swift and Python | Update both peers and the [shared fixtures](protocol/README.md#changing-the-protocol). Run `make protocol-schema`, review the generated diff, then run `make test-protocol` on macOS. |
| Release packaging | Run `make test`, `make test-protocol` and `make candidate`. Follow the [release checklist](docs/acceptance.md). The candidate build leaves the active app in place. |

Keep [live checks](benchmark/README.md#controller-and-host-checks) separate from offline tests. Commands such as `make probe`, `make live` and `make speech` contact real services and may incur charges.

## Open a pull request

Keep each pull request focused on one problem and target `main`. Link the related issue if there is one. Use the [pull request template](.github/pull_request_template.md) to explain the problem, its impact, why you chose this approach and how you verified the change.

**Only maintainers can change the two main READMEs.** The PR author must have **Maintain** or **Admin** access to update [README.md](README.md) or [README.zh-CN.md](README.zh-CN.md) at the repository root. Anyone can [suggest a correction](https://github.com/bigai-nlco/Doppio/issues/new) or open a PR for any other documentation, including READMEs in subdirectories.

- [ ] Add regression coverage for the behavior you changed. For desktop input, include a case where Doppio must stop.
- [ ] Format only the files you changed with `.venv/bin/ruff format` for Python or `xcrun swift-format format --in-place` for Swift.
- [ ] Report the commands you ran, attempts, passes, failures, skips and blockers. Distinguish simulated results from behavior you verified in the target app.

**AI-assisted contributions are welcome.** Review the whole diff and be ready to explain and test it. Check the [CI results](https://github.com/bigai-nlco/Doppio/actions), respond to review comments and keep the pull request description up to date as you revise the change.

### Example of validation evidence

A successful shortcut receipt confirms that the Mac posted the key. To report a successful edit, check the resulting text in the target document. If you ran only offline tests, describe what they established and what remains unverified.

> I ran `.venv/bin/python -m unittest tests.test_continuous -k test_type_ -v`. All three cases passed with simulated frames. The controller proposed typing once when the original view returned after a caret blink. It withheld input when the user took over or the original view never returned. I haven’t tested this in a live editor.
