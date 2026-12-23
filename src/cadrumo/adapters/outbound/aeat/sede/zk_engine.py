"""Have a ZK page press its own controls, so its client engine composes and sends each event.

A pointer needs the list opened, the control in view and nothing covering it,
and each of those is waited for. Pressed from inside the page, a control hands
the same event to the page's engine at once, and the engine sends the request
it would have sent for a person. Nothing here builds a request.

Controls are found by what a person reads next to them, never by an address the
server generated: the options of a labelled list, the button with a given
caption outside any message, and the buttons of a message window. A caller
presses only what it found that way and announced by name.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic
from typing import Final

from ..playwright import Page
from .zk_exchange import ZkExchanges

_POLL_SECONDS: Final = 0.005

# Every control a caller may name, with the value each list shows and whether the page has an engine to ask.
_CONTROLS: Final = """([labels, caption]) => {
  const words = (element) => element.textContent.replace(/\\s+/g, " ").trim();
  const shown = (element) => element.getClientRects().length > 0;
  const after = (label, path) => document.evaluate(
    `//*[normalize-space(text())="${label}"]/following::${path}`,
    document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
  const found = {
    engine: typeof zAu !== "undefined" && typeof zAu.processing === "function",
    values: {}, options: {}, search: [], message: [],
  };
  for (const label of labels) {
    const list = after(label, '*[contains(concat(" ", normalize-space(@class), " "), " z-combobox ")][1]');
    const field = after(label, 'input[contains(@class, "z-combobox-input")][1]');
    found.values[label] = field ? field.value : null;
    const popup = list && list.id ? document.getElementById(list.id + "-pp") : null;
    found.options[label] = popup
      ? [...popup.querySelectorAll(".z-comboitem")].filter((item) => item.id).map((item) => [item.id, words(item)])
      : [];
  }
  const buttons = [...document.querySelectorAll("button.z-button")].filter((button) => button.id && shown(button));
  const inMessage = (button) => button.closest(".z-messagebox-window") !== null;
  found.search = buttons.filter((b) => !inMessage(b) && words(b) === caption).map((b) => b.id);
  found.message = buttons.filter(inMessage).map((b) => b.id);
  return found;
}"""

_PRESS: Final = """(ids) => {
  const controls = ids.map((id) => document.getElementById(id));
  if (controls.some((control) => control === null)) return false;
  controls.forEach((control) => control.click());
  return true;
}"""

# Resolves once the engine has nothing in hand: true, or false after the limit, or null on a page with no engine.
_IDLE: Final = """(limit) => new Promise((resolve) => {
  const began = Date.now();
  const look = () => {
    if (typeof zAu === "undefined" || typeof zAu.processing !== "function") return resolve(null);
    if (!zAu.processing()) return resolve(true);
    if (Date.now() - began > limit) return resolve(false);
    setTimeout(look, 5);
  };
  look();
})"""


class EngineOutcome(StrEnum):
    """What became of one press."""

    APPLIED = "applied"
    """The server answered and the engine finished applying the answer."""
    NOTHING_SENT = "nothing_sent"
    """The page sent no request for it."""
    UNANSWERED = "unanswered"
    """A request went out and no answer was applied in time."""
    NO_ENGINE = "no_engine"
    """The page has no engine to ask."""
    CONTROL_GONE = "control_gone"
    """A control left the page before it was pressed."""


@dataclass(frozen=True, slots=True)
class EngineSteps:
    """Which steps the engine is asked to take in one request.

    Each is switched on once the live page has shown it right; switched off,
    the steps go one by one.
    """

    year_with_search: bool = True
    """A change of year and the search, pressed in one turn, travel as one request."""
    modelo_with_search: bool = False
    """A change of modelo joins that request, for a modelo whose years are already known."""
    years_read_unopened: bool = False
    """A changed modelo's years are read from the list as the page holds it, without opening it."""


@dataclass(frozen=True, slots=True)
class ZkControls:
    """The nameable controls of a form as the page holds them at one moment."""

    engine: bool
    values: Mapping[str, str | None]
    options: Mapping[str, tuple[tuple[str, str], ...]]
    search: tuple[str, ...]
    message: tuple[str, ...]


async def engine_idle(page: Page, *, within_ms: int) -> bool | None:
    """Wait until the page's engine has nothing in hand; ``None`` when the page has no engine."""
    idle = await page.evaluate(_IDLE, within_ms)
    return idle if isinstance(idle, bool) else None


class ZkEngine:
    """Press named controls of one page from inside it and wait for the engine to finish with the answer."""

    def __init__(self, page: Page, exchanges: ZkExchanges) -> None:
        """Bind the page and the observer of its exchanges."""
        self._page = page
        self._exchanges = exchanges

    @property
    def sent(self) -> int:
        """Return how many requests the page has sent since it was first observed."""
        return self._exchanges.started

    async def controls(self, labels: Sequence[str], *, search_caption: str) -> ZkControls:
        """Read the lists after ``labels``, the search button and the buttons of a message."""
        found = await self._page.evaluate(_CONTROLS, [list(labels), search_caption])
        return ZkControls(
            engine=bool(found["engine"]),
            values={str(label): None if value is None else str(value) for label, value in found["values"].items()},
            options={
                str(label): tuple((str(identity), str(text)) for identity, text in options)
                for label, options in found["options"].items()
            },
            search=tuple(str(identity) for identity in found["search"]),
            message=tuple(str(identity) for identity in found["message"]),
        )

    async def press(self, *identities: str, start_within_ms: int, finish_within_ms: int) -> EngineOutcome:
        """Press the controls in order, in one turn of the page, and wait for the engine to apply the answer.

        Controls pressed together reach the server in one request, as the engine
        gathers the events of one turn.
        """
        exchanges = self._exchanges
        started_before, answered_before = exchanges.started, exchanges.answered
        if not await self._page.evaluate(_PRESS, list(identities)):
            return EngineOutcome.CONTROL_GONE
        answered = await exchanges.exchanged(
            started_before=started_before,
            answered_before=answered_before,
            start_within_ms=start_within_ms,
            finish_within_ms=finish_within_ms,
        )
        if answered is None:
            return EngineOutcome.NOTHING_SENT
        if not answered:
            return EngineOutcome.UNANSWERED
        deadline = monotonic() + finish_within_ms / 1000
        while True:
            # Applying an answer can make the page post again, so the engine is asked once nothing is on its way.
            while exchanges.in_flight():
                if monotonic() > deadline:
                    return EngineOutcome.UNANSWERED
                await asyncio.sleep(_POLL_SECONDS)
            idle = await engine_idle(self._page, within_ms=finish_within_ms)
            if idle is None:
                return EngineOutcome.NO_ENGINE
            if not idle:
                return EngineOutcome.UNANSWERED
            if not exchanges.in_flight():
                return EngineOutcome.APPLIED


__all__ = ["EngineOutcome", "EngineSteps", "ZkControls", "ZkEngine", "engine_idle"]
