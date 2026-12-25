---
tags:
  - '#adr'
  - '#application-sign-in'
date: '2026-12-25'
modified: '2026-12-25'
body_schema: 'body-v2'
body_hash: 'sha256:f6d9f2be1465566ba98e225a704e0ea19f49697bad3b95b18a5c49f39b0f5fd7'
related:
  - "[[2026-10-10-mcp-parity-shared-sign-in-door-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
  - "[[2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr]]"
  - '[[2026-10-10-mcp-parity-sign-in-doors-reference]]'
---

# `application-sign-in` adr: `An agent run the person started holds their sign-in while it runs` | (**status:** `proposed`)

Proposed 2026-12-25 on the basis "operator ruling 2026-12-25". The operator ruled the reversal; the conditions under Constraints were chosen by the coordinating session and are the operator's to change. The accepted records named here are left as they are until this one is accepted.

## Problem Statement

A person who asks the assistant for a long piece of work and waits for it is signed out when the idle limit passes, because only their own input counts as activity. The sign-out ends the agent's session, so the answer they are waiting for is cut. `2026-10-10-mcp-parity-shared-sign-in-door-adr` records the owner's ruling of 2026-10-10 that such an answer "is still cut". The operator reversed that on 2026-12-25: agent work the person started keeps them signed in while it runs.

## Considerations

- The assistant's own calls, commands and scripts are not the person's activity (`2026-10-04-application-sign-in-adr`, Lifetime). That stays right: a call proves that software works, not that a person is present.
- A run that waits for a permission waits for the person. Nobody may be there to answer.
- The agent already publishes a run's start, its end and its waiting for the person in its event stream and run status.
- The runtime can prove that a connection belongs to the installed desktop application (`src/cadrumo_runtime/host/desktop_holder_identity.py`). It cannot prove that of a client that only names itself so.
- An agent that learns of a sign-out only by being cut cannot end its turn in order.

## Considered options

- **Keep the cut (the ruling of 2026-10-10).** Simple, and the shortest exposure. It destroys work the person asked for and is waiting for. Reversed by the operator.
- **Count the agent's calls as the person's activity.** No new state. A script or a looping agent would then hold a sign-in with nobody present. Rejected.
- **Let the agent service assert the hold.** The service knows the run's state first hand. A connection that is not the person's would then lengthen the person's session. Rejected.
- **A separate hold, asserted by the person's own desktop connection for each run (chosen).** The person's application says which run it started and what the agent reports of it. The runtime decides what that is worth.
- **A new setting for the idle time.** Ruled out by the operator: the defaults stay.

## Constraints

1. The limits stay at their defaults, 15 minutes idle and 4 hours absolute, and there is no new setting.
2. Only a run the person started in the signed-in application holds the sign-in. The report is accepted only from a connection the runtime proved to be the desktop application's, under the exact profile and human session. A service, agent, command line or MCP connection is refused.
3. A run that waits for a permission, or for any other answer of the person, holds nothing. The idle clock counts then. A run still queued for its turn, a run whose state is unknown, and a run nobody reports any more hold nothing either.
4. The absolute limit is a hard cap on what a run can hold. A run never moves it.
5. A report is not the person's activity. Polling, service calls and agent calls extend nothing.
6. When the run ends, the person has one whole idle period, counted from the later of their own last activity and the run's end.
7. Signing out, switching profile, losing the runtime and every other end of a session stop the run as before.
8. A sign-in at an AI provider that the person started in the signed-in application holds their sign-in in the same way, while the agent service serves the attempt as live. The person finishes it in their browser, where none of their input is seen, and an attempt may last as long as the idle limit. Conditions 2, 4, 5, 6 and 7 apply to it. Condition 3 does not: such an attempt always waits for the person, and the service ends it at its own limit. This condition was added by the coordinating session after the operator's ruling, which spoke of agent work only.
9. The person is warned before any sign-out by a limit, 120 seconds ahead, with the time left from the runtime's own deadline. The warning is a dialog, never a banner in a page.
10. The agent is told at the same moment, by a pushed event on the service's admitted connection: which limit, the UTC deadline, the seconds left, and an identifier a later withdrawal names. It carries no secret and no profile data. If the agent does nothing, the cut happens as today.

On acceptance this reverses the sentence "An answer that takes longer than the idle window after your last message is still cut" in `2026-10-10-mcp-parity-shared-sign-in-door-adr`, and amends the Lifetime section of `2026-10-04-application-sign-in-adr`, whose list of what extends the idle deadline names only the person's activity. The rest of both records stands, including that a real input may extend a sign-in past the absolute limit (amendment of 2026-10-15) and that observation extends nothing (amendment of 2026-10-16).

## Implementation

We will keep a set of held work, each a run or a provider sign-in, beside each human session in the runtime's session authority, separate from person activity. The desktop reports a run it has just sent as started, then running, waiting or ended as the agent's event stream and run status say. It reports a provider sign-in from the attempt snapshots it already relays to the window. Each running report moves the idle deadline one idle period ahead, clipped to the absolute limit, so a hold lapses by itself when reports stop.

The runtime announces a sign-out when the earliest limit is 120 seconds away and withdraws the announcement when the deadline moves. Where the configured idle limit is under four minutes, the lead is half of it. The window reads the announcement in the sign-in status it already re-reads on a cue. The agent service passes it to the agent's own gateway.

## Rationale

The chosen option is the only one that keeps the person's work without letting software count as a person. The hold is bounded three ways: by the run, by the absolute limit and by its own expiry. Keeping the proof of the desktop application as the condition leaves the existing rule intact that no service lengthens a person's session.

## Consequences

- An answer that takes longer than the idle period reaches the person who asked for it.
- A signed-in session with nobody present can now last up to the absolute limit while a run runs. That is the cost of the reversal, and the reason for conditions 3 and 4.
- A run that waits for a permission is still cut once the idle period passes, after the warning.
- A run started before the desktop was restarted is not followed again, and holds nothing.
- The agent must answer the announcement to end its turn in order. Until it does, a cut at the absolute limit stays abrupt.
- A person who starts a provider sign-in and leaves stays signed in for that attempt and one idle period after it.
- Reconsider if a run can be started without the person, or if the agent's report of waiting proves unreliable.
