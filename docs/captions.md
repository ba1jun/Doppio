# Live captions

Ask Doppio to show the words it speaks. The same caption follows subsequent replies. You can move it, change its appearance, ask about its current settings or hide it without stopping the session. A typed request works with the microphone and voice output off. Turn on **Speak** for audio. The [task window](windows.md) is shared throughout each session. Captions work in both view and control modes.

| Goal | Example request | Result |
|---|---|---|
| Enable | “开启实时字幕。” | Show Doppio’s current reply and follow future replies. |
| Write replies | “Answer in text only, in white on navy.” | Show each reply without queuing audio. The microphone can stay on. |
| Recolor | “Make the letters gold. Leave the background alone.” | Update the foreground without changing position or fill. |
| Move and restyle | “Move it to the upper right and make the background half transparent.” | Move the caption and change the box without fading the text. |
| Fine positioning | “Center it horizontally, a quarter of the way down the screen.” | Set the requested center to 50% across and 25% down. |
| Change one attribute | “再往下一点，别改变别的设置。” | Use the previous location as the starting point. |
| Fade | “Set the whole caption to 70% opacity.” | Composite both text and background at the requested opacity. |
| Inspect | “What size are my captions?” | Answer from the current session settings. |
| Hide and restore | “关闭字幕。” Later, “把字幕打开。” | Continue speaking while hidden. Restore the position and style with a new reply. |
| Reset | “Restore the default caption style and position.” | Restore the original appearance without changing visibility. |

These are example requests. The application has no phrase matcher or sequence of required steps. Use an ordinary annotation to keep a specific piece of text pinned independently of the conversation.

## How changes work

The [operation](../doppio/domain/actions.py) is available to the same planner that edits documents and controls apps. The [caption state](../doppio/domain/captions.py) belongs to the current conversation. At every direct request the planner gets the requested settings, including when the caption is hidden. Jev reviews the proposed change against the request, prior settings and resulting state. Each change can combine fields. The [workflow](../doppio/core/workflows/captions.py) applies one patch atomically and records the settings for the next planning step. A compound task can continue with a new plan. Any external action still goes through its normal authority checks.

When the subtitle is the only referent, Jev can select a simple size, color or hide adjustment immediately. The agent can then generate and check an acknowledgement while the change is already visible. A new utterance cancels pending speech or reasoning, preserving an applied change. No model output can set the reserved caption text independently of the reviewed reply. Dictation, proactive observation and ordinary annotation tools have no authority to change the settings.

| Field | Interpretation | Initial value |
|---|---|---|
| `enabled` | Show or hide. Hiding clears the sentence and retains the other settings. | false |
| `x`, `y` | Center in the usable display, from top left (0,0) to bottom right (1,1). Either coordinate can be set alone. | 0.5, 0.8 |
| `size` | Requested integer font size, 12 to 120 points. | 32 |
| `silent` | Suppress synthesis while visible. Returning to speech still requires **Speak**. | false |
| `color` | Foreground, using a [named color or six-digit sRGB hex value](guidance.md). | white |
| `background` | Independent fill, the same color set, `auto` for contrast or `transparent` for no fill. | auto |
| `opacity` | Whole group, 0 to 1. Zero means hide and retain the last nonzero value. | 1 |
| `background_opacity` | Box only, 0 to 1. Zero removes the fill and border. | 0.91 |
| `reset` | Restore style and position before applying the other supplied fields. | false |

A 50% opaque box inside a 70% opaque group contributes about 35% opacity before shadows. A fully transparent box leaves the text and its shadow. Use an opaque background on busy screens. **Reduce Transparency** and **Increase Contrast** take precedence on the Mac. The planner can report the requested settings, while the native renderer can adjust their effective appearance.

## Mac presentation and limits

The [Mac companion](../mac/Sources/Doppio/main.swift) uses separate click-through panels for annotations and captions. Annotations track the captured window. Captions use the visible display area with the largest intersection with that window, falling back to the main display when no window geometry is available. The [Swift renderer](../mac/Sources/Doppio/Marks.swift) wraps, constrains the box inside the display and moves it below the companion bar if they intersect and there is room. Edge coordinates pin the box to an inset. Placement updates on presentation. There is no drag handle or cross-monitor targeting by name.

The caption is updated per reply, so it can appear before the speech API returns. Long replies may truncate after four lines. The local state receipt does not measure visible pixels or audible sound. Pause, cancel, screen lock and session end clear the surface and its settings. There is no saved subtitle history.

## Verification

Run `make test-mac` for offline checks. With working API credentials, `make live-mac` also exercises a typed conversation with the Swift renderer. It can incur charges. For a supervised check, move captions to a corner, change the foreground and background independently, then hide them. Check that a later reply stays hidden. Test [spoken interruptions](hardware.md) separately.
