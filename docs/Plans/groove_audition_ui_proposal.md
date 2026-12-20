# Groove audition: OFF, previous and new

Status: UI proposal, 2026-11-10. The owner requested auditioning no groove, the previous groove and a new groove,
with progress feedback and optional automatic comparison. **Owner direction: AUTO is a track setting**, independent
of these three choices. The layout and gesture suggestions below are proposals, not shipped behaviour or authority.
Existing engine behaviour: [engine guide](../Guides/FIXED_MEMORY_ENGINE.md); content contracts:
[groove design](groove_quantize_design.md). Authority: [index](../Authority/README.md).

![Two proposed layouts and build feedback](images/groove_audition_proposal.png)

## Preferred layout: the compare strip

Use **OFF / PREV / NEW** for the three audition choices. These names distinguish groove comparison from the loop's
existing ranges A and B. The same design can use OFF / A / B if preferred, with A previous and B new.

- **OFF** hears the content without groove.
- **PREV** captures the groove recipe in force when the window opens; it stays fixed while NEW is adjusted.
- **NEW** starts from that recipe and is always the editable candidate, even while OFF or PREV is heard.

The three choices compare groove treatments of the same musical content. PREV is not an undo to an earlier take.
With no previous groove, PREV has no distinct treatment; show it dim and omit it from automatic comparison.

The bright tab identifies what is actually heard. NEW has an editing underline and `EDIT NEW` stays visible, so
hearing PREV while turning the amount does not suggest PREV is being changed. A queued selection is labelled until
it is heard; selecting a tab manually stops automatic comparison and pins that choice.

The strip shows NEW's template, amount and scope; a compact dim summary retains PREV's template and amount.
The alternative side-by-side layout shows PREV's fixed values on the left and NEW's editable values on the right.
Both use the same audition, comparison and progress rules.

## Comparison includes OFF explicitly

One **COMPARE** field selects the repeating sequence:

- `MANUAL`: stay on the version selected by hand.
- `PREV > NEW`: the normal two-way comparison.
- `OFF > NEW`: compare the candidate with original timing.
- `OFF > PREV`: compare the previous treatment with original timing.
- `OFF > PREV > NEW`: hear all three in a repeating cycle.
- Optionally, `OFF > PREV > OFF > NEW`: return to the original timing between the two treatments.

Choosing a sequence starts it; choosing MANUAL or manually selecting OFF / PREV / NEW stops it. Thus including OFF
does not need a second AUTO flag or another comparison mode. A separate **EACH** value is 1 loop by default, with
2 and 4 loops available. A loop here is the active play window, including a selected range. Whole-loop durations
let each version be heard over the same phrase. Comparison arms at a loop boundary and preserves transport phase.

Before a candidate is ready the currently sounding treatment continues. Building NEW does not steal an audition
of OFF or PREV. Actual handoff continues to use prepared playback content and musical boundaries.

## Two progress indicators

- **Header:** a small build bar and `NEW 62%`, then `NEW FROM NEXT BEAT` while the prepared change waits to be heard.
  It disappears once ready/heard. It describes preparation of NEW, regardless of the audition choice.
- **Bottom:** a listening-interval bar, for example `PREV 2/4 BARS` and `NEXT NEW`. It describes the version being
  heard and the next automatic comparison switch. In manual mode it can show ordinary loop progress instead.

The bars have separate locations and labels, so build progress cannot be mistaken for the listening interval.

## AUTO belongs to the track

Show `AUTO ON` once in the title beside the track identity, with no AUTO row in PREV or NEW. It enables automatic
grooving after an overdub on that track; comparison never changes this setting. OFF in the audition strip is a
listening reference and does not disable track AUTO. Groove scope remains FULL / RANGE A / RANGE B independently.

Moving the shipped AUTO flag from the groove state to track settings needs an explicit implementation/persistence
contract; the visual proposal does not change the existing saved format.

## Suggested controls

- F1 amount, F2 template, F3 scope: always edit NEW.
- F4 comparison sequence, with MANUAL at one end.
- Encoder push moves through audition, template, amount, scope, comparison, interval and the track AUTO field;
  turning changes the selected value. This preserves access on the base module.
- A short PLAY/STOP press could cycle the three audition choices for fast one-handed comparison; the encoder remains
  the field navigator. Long PLAY/STOP still closes the window. This short-press mapping changes the shipped mapping
  and remains a proposal.

The preview demonstrates visual feedback and local interaction, not MIDI playback. Entry/exit and acceptance of a
candidate, history effects, concurrent overdubbing during comparison, resource admission for three treatments and
whether comparison candidates survive closing require a production contract before implementing this UI.
