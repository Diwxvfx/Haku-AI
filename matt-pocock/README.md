# TypeScript, React, and review notes — Haku (Aqua)

This folder records the engineering craft used to build Haku AI, also called
**Aqua** in earlier notes. It borrows the teaching style of **Matt Pocock** and
the review rhythm of **Gstack**.

The boundary is simple and non-negotiable:

> AI helped with design only. Every line of application code in this repository
> was written by the project author.

These notes explain the patterns that were chosen, not a claim that a tool wrote
the implementation.

---

## Why these notes exist

Haku has a small surface but several sharp edges:

- Firebase tokens arrive as untyped claims.
- Firestore returns snake_case fields and timestamps.
- A streamed answer arrives as many small SSE events.
- An admin page consumes four different API shapes at once.
- A normal user and an admin use the same app shell but different permissions.

TypeScript is most useful at those edges. Inside a component, inference is
usually enough. At the boundary, be explicit.

---

## The Matt Pocock rules used here

Matt Pocock's teaching keeps returning to a few ideas: make invalid states hard
to represent, parse data at the boundary, prefer precise unions over loose
objects, and let the compiler prove the boring parts.

### 1. Parse at the boundary, trust inside

The API speaks snake_case. The UI speaks camelCase. Instead of spreading that
translation through components, `frontend/src/api.ts` has one raw shape per
endpoint and one mapper:

```ts
interface RawProfile {
  uid: string
  first_name: string
  last_name: string
  full_name: string
  email: string
  chat_count: number
  message_count: number
  is_admin: boolean
}

function toProfile(raw: RawProfile): Profile {
  return {
    uid: raw.uid,
    firstName: raw.first_name,
    lastName: raw.last_name,
    fullName: raw.full_name,
    email: raw.email,
    chatCount: raw.chat_count,
    messageCount: raw.message_count,
    isAdmin: raw.is_admin,
  }
}
```

Components never see `first_name`. If the backend changes, the mapper is the one
place that fails, and it fails at build time or in one obvious test.

### 2. A discriminated union for the stream

SSE frames are the easiest place to end up with `any`. Haku uses a closed union:

```ts
export interface StreamEvent {
  type: 'start' | 'delta' | 'meta' | 'done' | 'error'
  text?: string
  note?: string | null
  message?: string
  chat_id?: string
}
```

The consumer switches on `type`. A `delta` carries text, an `error` carries a
message, and a `done` carries the chat id. It is not the strictest possible
union, but it is honest about the frames the server actually sends and it keeps
the handler readable.

If the protocol grows, split it into one interface per frame and use a
discriminated union with a shared `type` field. That is the next refactor, not a
reason to ship `any` today.

### 3. Errors are values, not strings

`ApiError` keeps the HTTP status and the backend's machine code:

```ts
export class ApiError extends Error {
  status: number
  code?: string

  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}
```

That lets the workspace distinguish a lost backend (`NETWORK`) from an expired
chat (`CHAT_NOT_FOUND`) from a Tavily fallback (`TAVILY_UNAVAILABLE`) without
matching on English text.

### 4. Make the auth contract explicit

The auth context is either present or absent. It is never a half-filled object:

```ts
interface AuthContextValue {
  user: User | null
  profile: Profile | null
  loading: boolean
  profileError: string | null
  signIn: (email: string, password: string) => Promise<void>
  signUp: (input: SignUpInput) => Promise<void>
  signOutUser: () => Promise<void>
  resetPassword: (email: string) => Promise<void>
  refreshProfile: () => Promise<Profile | null>
}
```

`useAuth` throws if a component is mounted outside the provider. That is a
programmer error, so failing loudly is correct. Runtime states that a person can
actually reach (signed out, loading, profile fetch failed) are represented as
values.

### 5. Narrow types beat wide props

The sidebar does not receive a whole `User` from Firebase. It receives the app's
own `Profile`, which has the fields the UI needs and nothing else. The composer
receives a `Mode`, not a string. The admin page receives `AdminStatus`, not four
loosely related payloads.

This keeps refactors local: adding a field to the Firestore document does not
automatically leak it into every component.

### 6. Let the compiler enforce the dependency graph

The FastAPI side uses a similar idea:

```python
CurrentUser = Annotated[AuthUser, Depends(require_user)]
AdminUser = Annotated[AuthUser, Depends(require_admin)]
```

A route that forgets authentication does not type-check. A route that needs an
admin cannot accidentally accept a normal user. The contract is in the signature,
not in a comment.

### 7. Keep assertions rare and obvious

There are places where a library boundary genuinely needs a cast, such as reading
a JSON body or narrowing an external SDK result. Those casts should be isolated in
the mapper or adapter, with a comment when the shape is not obvious. They should
not appear in component props or business logic.

The rule of thumb: if you need `as` in a component, the boundary above it is
probably too vague.

### 8. Do not over-model the trivial

Not every object needs a branded type. `Mode` is a two-value union because it
changes behaviour. A chat title is a string because it is just text. The project
uses types where they prevent a real bug, not to decorate the file.

---

## React patterns used here

### The auth gate is a route, not a modal

`App` has three top-level states:

1. Firebase is still restoring the session → loading screen.
2. No user → `AuthPage`.
3. A user → workspace or admin room.

The dashboard is not rendered behind a translucent overlay. It is not mounted at
all until the session exists. That makes the gate easy to reason about and keeps
unauthorised API calls from firing during boot.

### The sidebar owns its menu, the app owns the session

The profile menu's open/closed state is local to `Sidebar`. The profile and the
sign-out action come from `AuthProvider`. This is the smallest useful split:
ephemeral UI state stays near the UI, while session state stays in one provider.

### Streaming updates are keyed by message id

The assistant bubble is created with a temporary id. Each delta maps over the
message list and updates only that id. This avoids index-based updates and keeps
the stream correct if the list changes around it.

### Initial data loading is cancellable

The workspace boot effect uses a `cancelled` flag. React Strict Mode mounts
effects twice in development; the flag prevents the second run from writing stale
data over the first. The same idea appears in `AuthProvider` for the Firebase
listener and the profile request.

### Derived values are computed during render

The active chat summary is `chats.find(...)` in render, not a second state value
that can drift. Expiry countdowns are an effect because they depend on a clock;
the chat title is not.

### Copy is part of the state

Empty, loading, and error states are written as real sentences. "Something went
wrong" is a last resort, not a design pattern. The user should know whether to
retry, sign in again, start the backend, or wait for a monthly reset.

---

## Gstack checkpoints

Gstack is a workflow skill for planning, review, QA, shipping, docs, security,
and design routing. It was used as a review rhythm, not as a code generator.

The useful sequence:

1. **Spec** — write the user-visible outcome before touching files.
2. **Shape** — identify the smallest set of modules that can own the change.
3. **Build** — implement one vertical slice at a time.
4. **Review** — read the diff for correctness, security, and unnecessary code.
5. **QA** — run the real checks: types, lint, backend rules, live endpoints.
6. **Ship** — update the docs and leave the environment runnable.

### What the checkpoints caught in Haku

- The original browser-generated `X-Client-ID` was not an identity. It had to be
  replaced by the Firebase `uid` before any profile or chat work was safe.
- The admin password could not live in frontend code. The gate had to use Firebase
  Authentication plus a server-side admin check.
- Firestore rules that allow browser writes would make the backend checks
  meaningless. Deny-all rules plus the Admin SDK are the correct shape.
- A usage dashboard that polls Tavily every minute would hit its rate limit. The
  backend needed a cache, and the rotation needed to read Tavily's live usage.
- A "remember me" feature that scans every message would be slow and creepy. Four
  recent chats and a small message window are enough.
- The old SQLite schema could not create an index on a column that did not exist
  yet. The migration had to add columns before creating the index.

### Review questions used on every slice

- Can a second user reach this data by changing an id?
- What happens when Firebase is configured but the backend is offline?
- What happens when the backend is running but Firestore credentials are missing?
- Is the error visible, specific, and recoverable?
- Does this add a dependency the project does not need?
- Is the state derivable instead of stored?
- Does the new path work on a phone and with a keyboard?
- Can the check suite prove the important rule without a live network?

---

## A small TypeScript checklist for your own rebuild

- [ ] Every API response has a raw type and a mapper.
- [ ] Every union that changes behaviour is a literal union, not a string.
- [ ] Errors carry a code and a status, not only a message.
- [ ] Contexts throw when used outside their provider.
- [ ] Effects that fetch have a cancellation path.
- [ ] Streaming state is keyed by a stable id.
- [ ] No `any` in application code without a comment explaining the boundary.
- [ ] Type assertions are isolated in adapters.
- [ ] `npm run build` and `npm run lint` are part of the definition of done.
- [ ] The happy path, the empty path, and the failure path all have copy.

---

## Ownership

- TypeScript and React patterns: written and reviewed by the project author.
- Design exploration: AI-assisted, documented in `ui-ux-pro-max/`.
- Scope and review rhythm: Gstack-style checkpoints, applied by the author.
- Every line of application code: written by the project author.

The goal is not to write clever TypeScript. The goal is to make the next change
safe.
