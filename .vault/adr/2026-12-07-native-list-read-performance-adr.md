---
tags:
  - '#adr'
  - '#native-list-read-performance'
date: '2026-12-07'
modified: '2026-12-07'
body_schema: 'body-v2'
body_hash: 'sha256:8f900c70444eef5a91e2c957ff5a71eeb5c2e09346742012ee462d1bae8cd478'
related:
  - "[[2026-08-22-secure-storage-performance-hardening-reference]]"
  - "[[2026-10-23-desktop-ledger-editor-adr]]"
---

<!-- FRONTMATTER RULES:
     tags: one directory tag (hardcoded #adr) and one feature tag.
     Replace native-list-read-performance with a kebab-case feature tag, e.g. #foo-bar.
     Exactly these two tags are allowed; do not append additional tags.

     Related: use wiki-links as '[[yyyy-mm-dd-foo-bar]]'.

     modified: CLI-maintained last-modified stamp; set at scaffold time,
     refreshed by mutating CLI verbs and vault check fix; never hand-edit.

     Status convention: the H1 status value is one of proposed, accepted,
     rejected, superseded, or deprecated. A new ADR starts as proposed; it
     moves to accepted or rejected when the decision is made; it becomes
     superseded when a later ADR replaces it (set by vault adr supersede,
     which also records superseded_by); and deprecated when it is retired
     without a direct successor.

     Reuse, amendment, and supersession follow the vaultspec system section.
     Preserve accepted content while a revision is pending; apply only an
     authorized amendment. Accept a reversal's successor before superseding
     its predecessor. Unchanged coverage needs no new record.

     DO NOT add fields beyond those scaffolded; metadata lives
     only in the frontmatter. -->

<!-- LINK RULES:
     - [[wiki-links]] are ONLY for .vault/ documents in the related: field above.
     - NEVER use [[wiki-links]] or markdown links in the document body.
     - Cite code as inline backtick locators: `src/module.py:42`; never as a
       markdown link. -->

# `native-list-read-performance` adr: `Bounded encrypted reads for native lists` | (**status:** `{proposed|accepted|rejected|superseded|deprecated}`)

<!-- DOCUMENT BOUNDARY:
     Keep the ruling understandable on its own: scope, commitment, rationale,
     consequences. Cite detailed research/reference/audit evidence by stem.
     Each section may be a sentence; do not pad it to resemble a specification.
     Inconclusive experiments remain evidence, not an accepted decision. -->

## Problem Statement

<!-- The problem and why a decision is needed now, in this record's own
     terms. Do not re-narrate the research's evidence; cite it. -->

## Considerations

<!-- Only the forces that bear on the choice, each a terse line citing its
     grounding by stem or locator. Nothing the research already
     establishes is re-argued here. -->

## Considered options

<!-- Name each alternative evaluated, compared at the same level of abstraction, with its
key pros and cons and why it was kept or rejected. Naming the rejected options - not only
the chosen one - is what lets a future reader reconstruct the decision. Keep each option
to a terse claim-first line or two; the chosen option's full reasoning belongs under
Rationale. -->

## Constraints

<!-- Binding commitments and scope, including exceptions and affected prior rulings.
     Make obligations distinguishable from implementation hypotheses. -->

## Implementation

<!-- Lead with the chosen decision: "We will ..." and its scope. Follow with only the
     implementation outline needed to understand it. Mark hypotheses that may change
     within the constraints; keep task sequencing and code elsewhere. -->

## Rationale

<!-- Why this option wins against the drivers: a knockout criterion or a
     clear edge over the alternatives. Cite `{research}` findings and
     grounding `{reference}` by stem; do not restate them. A new fact
     surfacing here first belongs in the grounding document. -->

## Consequences

<!-- Benefits, accepted costs, and conditions that would require reconsideration.
     Acceptance does not assert that implementation is already complete. -->
