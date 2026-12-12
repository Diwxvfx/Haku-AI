# Ponytail notes — the lazy-senior decisions behind Aqua

**Aqua** is the working name for Haku AI. This folder records how the **Ponytail**
skill was used while building it.

Ponytail is lazy-senior-dev mode: make the smallest change that fully solves the
task, and leave a reply a busy human can understand in one read. Lazy here means
economical, not careless. The smallest correct change is usually the one with the
fewest moving parts, the fewest dependencies, and the clearest failure mode.

> AI helped with design only. Every line of application code in this repository
> was written by the project author.

---

## The three levels

| Level | What it changes | When it is useful |
| --- | --- | --- |
| **Lite** | Remove obvious repetition and ceremony | A small fix in a familiar file |
| **Full** (default) | Solve the task with the fewest files and dependencies, then stop | Most product work |
| **Ultra** | Challenge the requirement itself before writing code | A feature that feels heavier than its value |

Aqua was built mostly at **Full**, with a few **Ultra** questions asked before
large features.

---

## The Ultra questions that shaped Aqua

### "Do we need a custom auth system?"

No.

Building password hashing, reset flows, email verification, rate limiting, and
session rotation is a specialist job. Firebase Authentication already does it,
including the part that matters most: never storing a plaintext password.

The smallest correct shape:

- Firebase Auth owns credentials.
- The backend verifies the Firebase ID token.
- Firestore stores profiles and messages.
- The browser never writes to Firestore directly.

That is fewer lines than a home-grown auth table and far fewer ways to get it
wrong.

### "Do we need a router?"

No.

Aqua has two top-level views: the workspace and the hidden admin room. A full
router would add a dependency, a history model, and a bundle of route components
for two screens.

The implementation uses:

- a small `view` state in `App`,
- a `hashchange` listener for `#admin`.

The room opens only at `/#admin`, which shows the admin sign-in box. It is not
linked from the workspace or the login page. That is enough navigation for this
product.

### "Do we need a vector database for memory?"

No.

The promise is "Haku remembers the person across chats," not "Haku has a
semantic index of every sentence ever written." A vector database would add an
embedding model, a store, a sync path, and a new class of privacy questions.

The smallest useful memory:

1. Read the profile's name and email.
2. Read the last few messages from up to four other recent chats.
3. Put them in the system prompt with a clear label.
4. Keep the current thread's last 24 messages as normal context.

It handles the real user need ("remember that I like short answers") without
pretending to be a knowledge graph.

### "Do we need WebSockets?"

No.

Chat answers are one-way server-to-browser streams. Server-Sent Events do that
with plain HTTP, no upgrade handshake, no separate server, and no client library.
FastAPI's `StreamingResponse` plus `fetch` and a `ReadableStream` reader is enough.

### "Do we need Redis or a job queue?"

No.

There is no required scheduled work. Chats stay until the user deletes them. An
optional five-minute asyncio sweep exists for anyone who sets a positive
`CHAT_TTL_HOURS`; it runs in the same process and is off by default. If the app
grows to multiple backend replicas, move that optional sweep to a scheduled job
and add a lock. Until then, a queue would be infrastructure cosplay.

### "Do we need a state-management library?"

No.

The state is small and local:

- session state in `AuthProvider`,
- chats and messages in the workspace,
- ephemeral menu state in the component that owns it.

React's built-in state, context, and effects are enough. Adding a store would
make the data flow look more sophisticated while making it harder to follow.

### "Do we need to store attachments?"

No.

Haku reads text files in the browser and sends the content with the message. That
is a deliberate limit: no file storage bucket, no virus scanning, no signed URLs,
no orphan cleanup. The UI says "For now Haku can read text files only," and that
is true.

---

## The smallest choices that survived

### SQLite is a fallback, not a second architecture

Firestore is the production path. SQLite exists so the project still runs before
the service account is configured and so the rule tests can run without a
network.

Both stores implement the same small `Store` interface. The rest of the backend
does not know which one is active. That is cheaper than mocking Firestore in
every test, and it gives a new builder a working app on day one.

### One CSS file, one design system

The jade tokens, type scale, shell, auth page, and admin room live in
`frontend/src/index.css`. There is no component-library dependency and no theme
provider. CSS custom properties do the token work; the cascade does the rest.

This is not a recommendation for a 50-screen product. For a two-view workspace
with a strong visual identity, one file is easier to audit than a stack of
styled-components or a utility-class archaeology dig.

### A sticky key rotation, not a random one

The requirement was explicit: key 1 until it is exhausted, then key 2, then key
3, then key 4. Random or round-robin rotation would spread usage but violate the
owner's mental model.

The smallest correct state machine:

- one persisted JSON file,
- one active index,
- one used counter per key,
- a monthly period string,
- a strict "lowest usable key" rule.

No database table, no cron job, no distributed lock. The state file is enough for
one backend process. If you run multiple replicas, move the state to Firestore or
Redis and add a compare-and-swap.

### Read Tavily's real usage, cache it

A local counter alone can over-spend a key that was used elsewhere. The admin
room calls Tavily's `/usage` endpoint, syncs the local counter, and caches the
result for two minutes. That respects the real limit and avoids the endpoint's
10-requests-per-10-minutes rate limit.

The cache is the lazy choice: one constant, one timestamp, no scheduler.

### Threads that stay until you delete them

The website keeps history. Deleting is explicit: one chat from the sidebar, or
the confirmation dialog for every chat. That is less machinery than pagination,
retention policy, and an automatic deletion job, and it matches how people expect
a chat workspace to behave.

`CHAT_TTL_HOURS` remains as an optional switch for anyone who actually wants
auto-expiry. The default is `0`, so nothing disappears on a timer. If a positive
TTL is set, the sweep is a single query and a delete, and `get_chat` also removes
an expired thread on access.

### The admin room is hidden, not a separate app

It reuses the same Firebase session, the same API client, and the same design
tokens. The backend protects `/api/admin/status` with an admin check. The frontend
does not ship the admin password. Typing `#admin` is a discovery mechanism, not a
security mechanism.

---

## What was deliberately not built

| Not built | Why | When to add it |
| --- | --- | --- |
| Teams, orgs, invites | One owner, one workspace | When more than one person shares data |
| Billing and plans | No customers yet | When usage costs need a business model |
| Two-factor auth | Firebase handles the hard part; the owner has not asked | Before public launch with sensitive data |
| Vector memory | The small memory window solves the stated need | When recall quality becomes the bottleneck |
| WebSockets | SSE is enough for one-way tokens | When the client needs bidirectional realtime |
| Redis / queues | One process, one sweep | When the backend runs multiple replicas |
| File storage | Text attachments are enough | When users need PDFs or images |
| Custom router | Two views | When there are five or more real routes |
| A component library | The design is specific and small | When the team grows and consistency needs tooling |
| A separate admin app | Reuse is cheaper and safer | When admins need a different deployment boundary |

The "when to add it" column is the important part. Laziness without a trigger is
just neglect. Each shortcut has a condition that would make it wrong.

---

## Trade-offs and their triggers

### Single-process Tavily state

**Now:** a JSON file next to the SQLite database.

**Trigger to change:** more than one backend instance, or a deploy platform with
an ephemeral filesystem. Move state to Firestore or Redis and make the rotation
atomic.

### Optional in-process expiry sweep

**Now:** disabled by default (`CHAT_TTL_HOURS=0`). If enabled, an asyncio task
runs every five minutes.

**Trigger to change:** multiple replicas, or a requirement that deletion is
guaranteed at an exact TTL mark. Move to a scheduled job with a lock.

### Profile stored twice (Auth + Firestore)

**Now:** Firebase Auth owns the credential; Firestore owns the display profile.

**Trigger to change:** display name editing, avatars, or preferences that need to
be read without a Firestore query. Keep Auth as the credential source and treat
Firestore as the product profile.

### Memory window, not semantic retrieval

**Now:** recent messages from recent chats.

**Trigger to change:** the user asks for long-term recall across dozens of
threads, or the prompt budget becomes the limiting factor. Add embeddings only
after measuring the failure, not before.

### One CSS file

**Now:** ~2,000 lines including the auth and admin surfaces.

**Trigger to change:** several contributors touching unrelated surfaces, or a
second product sharing the design system. Extract tokens first, then components.

---

## The Ponytail review loop

For each feature, the questions were:

1. What is the smallest user-visible outcome?
2. Which existing module can own it?
3. What can be deleted instead of added?
4. What is the failure mode if this is missing?
5. Can the checks prove the important rule?
6. Is there a trigger that would make this choice wrong later?

If the answer to (3) was "nothing," the feature got a second look. If the answer
to (5) was "no," the feature was not done.

### Examples from Aqua

- **Auth:** replaced a fake browser id with a verified Firebase `uid`; deleted
  the need for a custom user table and password code.
- **Chats:** kept the existing store interface; added `owner_id` and profile
  methods instead of a parallel data layer.
- **Admin:** one endpoint returns the whole dashboard; the page does not make
  five requests and reconcile them.
- **Search:** one rotation state machine shared by search and the admin view.
- **Docs:** one README per method folder, not a documentation site.

---

## A short debt ledger

Ponytail projects can keep a `shortcut:` comment near a deliberate compromise.
The convention is simple:

```ts
// shortcut: single-process rotation state; move to Firestore when replicas > 1
```

The point is not to feel guilty about every shortcut. The point is to make the
shortcut visible, record its trigger, and avoid discovering it during an outage.

Aqua's deliberate shortcuts are listed above with their triggers. If you extend
the project, add to that table before adding a new dependency.

---

## Ownership

- Product scope and lazy-senior decisions: the project author.
- Design exploration: AI-assisted, documented in `ui-ux-pro-max/`.
- Implementation: every line written by the project author.
- This document: a record of the decisions, not a claim that a tool wrote the
  code.

The best compliment for this codebase is not "impressive." It is "I understood
it, and I can change it."
