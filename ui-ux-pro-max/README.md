# UI/UX Pro Max notes — designing Haku (Aqua)

This folder records how the **UI/UX Pro Max** design skill was used while shaping
Haku AI, also called **Aqua** in the design notes.

The short version:

> AI helped with **design exploration only**. Every line of application code in
> this repository was written by the project author.

That distinction matters. A design skill can suggest a palette, a hierarchy, a
meter pattern, or a better error state. It cannot make the product's decisions,
and it did not write the React, CSS, FastAPI, Firebase, or Tavily integrations.

---

## What UI/UX Pro Max is

UI/UX Pro Max is a searchable design reference used inside an AI coding session.
It bundles:

- 80 product styles (51 active directions), with prompt-ready descriptions
- 194 product palettes and reasoning profiles
- 74 font pairings
- 141 UX guidelines
- 105 icon references
- 20 motion presets
- 25 chart patterns
- Stack-specific implementation notes for 23 front-end stacks

The point is not to ask for "a dashboard" and accept the first purple gradient.
The point is to retrieve a direction, compare it with the product's existing
identity, and keep only what makes the product clearer.

## How it was used on this project

The work happened in small, focused searches rather than one giant prompt.

### 1. Product direction

The brief: a quiet, private research cockpit with a light jade workspace and a
deep jade sidebar. Not a generic AI SaaS dashboard.

Searches included:

- "calm productivity workspace, green, editorial typography"
- "AI research dashboard, light surface, dark green sidebar"
- "premium chat workspace with live web search"
- "admin control room, usage meters, status cards"

The returned direction leaned toward AI-native dashboards, glassy surfaces, and
large status numbers. Most of that was too loud for Haku. Two ideas survived:

- Use **one strong surface hierarchy** instead of many competing cards.
- Let **one large serif headline** carry the emotional weight; keep the rest in
  a calm sans-serif.

The purple/cyan AI palette and the Inter/Fira font pairing were rejected on
purpose. Haku already has a specific identity: light jade paper, deep jade ink,
DM Sans for working text, and Instrument Serif for the wordmark and large
headlines.

### 2. Login and signup

The first version of an auth screen is often a centred card floating on a
gradient. That is functional but forgettable. The design search suggested a
split screen with a brand panel and a focused form panel.

Haku uses that shape, with constraints:

- The brand panel is the dark jade sibling of the sidebar, not a stock photo.
- The headline is short enough to read in one glance: "Your ideas deserve room."
- The form is a single column, with first/last name paired only on wider screens.
- Every error is attached to its field and repeated in a focusable summary.
- Password reveal buttons are real labelled buttons, not eye icons with no name.
- The legal note explains where data lives without pretending to be a law firm.

### 3. Status colour and the Tavily meters

The admin room has the hardest visual problem in the app: four keys, three
states, live numbers, and a monthly reset. The design research was clear about
two things:

1. **Colour cannot be the only signal.** Red/green colour blindness is common.
2. **A usage meter needs a number and a label**, not just a progress bar.

The Tavily cards therefore combine:

- a dot (orange, red, or active numbers),
- a text label ("Waiting", "Used up", "Active"),
- a live `used/limit` figure on the active card,
- a progress bar,
- a masked key tail, and
- an accessible name on every status dot.

Tavily never uses green. Green is reserved for the model provider keys, where it
means "configured". That was a deliberate product rule from the owner, and it
also avoids implying that a search key is healthy just because it is present.

### 4. Tables and the admin user list

The UX guidance for data tables is consistent: do not crush columns until they
are unreadable. On narrow screens, either switch to a card layout or allow
horizontal scrolling with a visible affordance.

Haku uses a horizontally scrollable table with a minimum width. The table keeps
its column headers, aligns numbers to the right where practical, and never hides
the person's name. The surrounding panel is allowed to scroll rather than forcing
the whole page to break.

### 5. Motion and accessibility

The design reference suggested more animation than Haku needs. The final system
keeps motion small:

- a short rise on cards and toasts,
- a drawer slide on mobile,
- a spinner for loading,
- a blinking caret only while an answer streams.

`prefers-reduced-motion` turns all of it down to almost nothing. Focus rings are
visible on every interactive element. The composer, modal, and admin controls are
reachable by keyboard. Disabled states lower contrast and stop pointer cursors.

### 6. Copy as design material

UI/UX Pro Max's UX guidance treats microcopy as part of the interface, not an
afterthought. Some examples that survived review:

- "Haku cannot reach the server. Start the Python backend and try again."
- "This deletes every chat in this workspace right now. This cannot be undone."
- "All four keys are used up. Search waits for the reset."
- "That sign-in could not be verified. Sign in again."

Each one says what happened, what it means, and what the person can do next.

---

## What was kept, changed, and rejected

| Suggestion | Decision | Reason |
| --- | --- | --- |
| AI-native glassmorphism | Partly kept | Soft surfaces and shadows, but no frosted glass everywhere |
| Purple/cyan palette | Rejected | Conflicts with the established jade identity |
| Inter or Fira pairing | Rejected | DM Sans + Instrument Serif is the Haku voice |
| Big gradient hero | Rejected | Too marketing-like for a workspace |
| Split auth screen | Kept | Gives the brand room without stealing focus |
| Status dots with labels | Kept | Accessible and scannable |
| Usage number + progress bar | Kept | The number is the point; the bar is the glance |
| Horizontal table scroll | Kept | Honest on mobile; no squeezed columns |
| Heavy card animation | Reduced | Calm product, calm motion |

---

## A reusable prompt pattern

If you want to use UI/UX Pro Max on your own project, this structure works better
than a one-line request:

```text
Product: a private research workspace for one person.
Mood: quiet, editorial, confident. Not a generic AI SaaS dashboard.
Existing identity: light jade paper, deep jade sidebar,
DM Sans for UI, Instrument Serif for headlines.
Job to be done: sign in, chat, search the web, review sources.
Constraints: keyboard accessible, reduced motion respected,
status never communicated by colour alone.
Give me: layout hierarchy, spacing rhythm, one status-meter pattern,
and three copy examples for empty/error/loading states.
Do not: use purple, cyan, Inter, Fira, or a marketing hero.
```

The output is raw material. The author still chooses the tokens, writes the CSS,
builds the components, and tests the result.

---

## Design tokens that came out of the process

| Token | Value | Use |
| --- | --- | --- |
| Paper | `#e9f6ef` | Page background |
| Surface | `#f7fcf9` | Cards, composer, admin panels |
| Ink | `#12251c` | Primary text |
| Accent | `#0c7a4c` | Active, success, focus |
| Accent ink | `#0a5c3b` | Text on soft jade |
| Deep jade | `#043624` | Sidebar, auth brand panel |
| Danger | `#b4473c` | Errors and exhausted keys |
| Waiting | `#d9820b` | Queued Tavily keys |
| Sans | DM Sans | Interface and body |
| Serif | Instrument Serif | Wordmark, page titles, big numbers |

The tokens live in `frontend/src/index.css`. They are the source of truth; this
document is the reasoning behind them.

---

## Ownership

- Design research and critique: AI-assisted with UI/UX Pro Max.
- Visual direction and product rules: the project author.
- React components, CSS, API client, Firebase integration, backend, tests, and
  every other line of code: written by the project author.

If you reuse this design system, keep the jade palette and the two-font pairing,
but make the product decisions yourself. A design reference is a map, not the
territory.
