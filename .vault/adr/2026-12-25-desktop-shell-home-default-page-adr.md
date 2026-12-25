---
tags:
  - '#adr'
  - '#desktop-shell'
date: '2026-12-25'
modified: '2026-12-25'
body_schema: 'body-v2'
body_hash: 'sha256:66bc3a5688dbd3cddf89676842cbf6d5f3d5ff3d2ea00bf15c617a3b7eeef842'
related:
  - "[[2026-10-04-desktop-shell-adr]]"
---
# `desktop-shell` adr: `A fresh desktop window opens on Home` | (**status:** `proposed`)

Proposed amendment to `2026-10-04-desktop-shell-adr`, awaiting the operator's acceptance. The accepted text there is unchanged.

## Problem Statement

The 2026-10-21 amendment of `2026-10-04-desktop-shell-adr` says a fresh layout opens Profile, with the agent where available. Since commit `a7302fbd90` of 2026-12-15 the window opens Home instead. The commit states the change as intended, but no record amends the decision, so the product and the accepted text disagree.

## Considerations

- The default page is `home` on its `calendar` tab (`native/desktop/frontend/src/shell/layout.ts:171`).
- Home holds the calendar, past filings and AEAT sync as tabs, and its status pane holds the open actions, the declarations and the tab's notices (`native/desktop/frontend/src/components/home/HomePage.tsx`).
- The calendar and AEAT sync are no longer pages of their own. A saved layout that names one opens Home on that tab (`native/desktop/frontend/src/shell/layout.ts:98`).

## Considered options

- **Open Home.** Proposed: it matches the product and shows what is due and what needs doing.
- **Open Profile, as accepted on 2026-10-21.** Not proposed: it would reverse an intended change, and a completed profile seldom needs attention.

## Constraints

- Only the default page changes. The other parts of the 2026-10-21 amendment stand: the agent is shown where available, saved choices are restored, and private values are not persisted.
- A saved page is still restored. The default applies where no valid page is saved.

## Implementation

We will open a fresh window on Home, on its calendar tab. The product already does this. On acceptance, the two sentences of `2026-10-04-desktop-shell-adr` that name Profile as the fresh page are amended to name Home.

## Rationale

Home answers what a person opens the window to learn, while Profile is one rail button away. The basis is commit `a7302fbd90`; this record adds no new evidence and does not claim the operator has accepted it.

## Consequences

- The scenarios check that a fresh window, and one whose saved page is not valid, opens on Home.
- If the operator declines, the default in `layout.ts` and those scenarios go back to Profile.
