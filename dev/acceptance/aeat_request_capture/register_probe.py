"""Measure how fast the declarations register can be asked when its page does the asking.

The register is a ZK page: each action posts events to the page's own
application and applies the answer. Driving it by pointer waits for lists to
open, for the page to settle and for anything covering the form. The probe
presses the same controls from inside the page instead, so the page's own engine
composes and sends every request, and reads the answers from those exchanges.

The page also holds a control that withdraws a filing. So the probe presses
nothing it cannot name: an option of the Modelo or Ejercicio list, the Buscar
button, a receipt's Ver button, and the single button of a message. Each is
found by its label and announced to the declarations read guard first.

The report holds durations, outcomes, counts and shapes. Text the server sent is
masked, because its rows name the taxpayer and their filings.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from time import monotonic
from typing import Final
from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.async_api import BrowserContext, Page, Request

from cadrumo.adapters.outbound.aeat.browser.api_request_guard import GuardedApiRequests
from cadrumo.adapters.outbound.aeat.sede.declarations import (
    EJERCICIO_OPTION_RE,
    LISTING_URL,
    MODELO_OPTION_RE,
    read_register_availability,
    select_combobox_value,
)
from cadrumo.adapters.outbound.aeat.sede.declarations_fetch import (
    READ_GUARD_POLICY,
    assert_cotejo_read_landing,
    assert_declarations_read_browser_action,
    cotejo_document_url,
)
from cadrumo.adapters.outbound.aeat.sede.declarations_listbox import NO_RESULTS_TEXT
from cadrumo.adapters.outbound.aeat.sede.declarations_remote import extract_csv_from_url

_MODELO: Final = "Modelo (*)"
_EJERCICIO: Final = "Ejercicio (*)"
_LISTS: Final = {_MODELO: MODELO_OPTION_RE, _EJERCICIO: EJERCICIO_OPTION_RE}
_ANSWER_LIMIT: Final = 6000
_EXPEDIENTE_CELL: Final = 3
_RECEIPT_CELL: Final = 7
_FULL_ROW_CELLS: Final = 8
_START_SECONDS: Final = 5.0
_FINISH_SECONDS: Final = 20.0
_QUIET_SECONDS: Final = 0.1
_OPTION_SECONDS: Final = 10.0
_RECEIPTS: Final = 5
_LITERAL: Final = re.compile(r"""('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")(\s*:)?""")
_WIDGET_CLASS: Final = re.compile(r"(?:zul|zk|zkmax|zkex|zhtml)\.[A-Za-z.]+")
_RECEIPT_ADDRESS: Final = re.compile(r"(?:https?:/)?/[^'\"\\\s]*[?&]CSV=[A-Za-z0-9]+")
_YEAR_LABEL: Final = re.compile(r"""label['"]?\s*:\s*['"](20\d\d)['"]""")
_BARE_WORD: Final = re.compile(r"([^\W]+)(\s*:)?")
_COMMAND: Final = re.compile(r"""\[\s*["'](\w+)["']\s*,\s*\[""")
_ENGINE_COMMANDS: Final = frozenset(
    [
        "outer",
        "addAft",
        "addBef",
        "addChd",
        "rm",
        "setAttr",
        "setAttrs",
        "script",
        "echo",
        "echo2",
        "alert",
        "focus",
        "invoke",
        "scrollIntoView",
    ]
)
_KEY: Final = re.compile(r"[a-z$_][A-Za-z$_]{0,30}")

# Every control the probe may name, found by what a person reads: options per list, Buscar, and a message's buttons.
CONTROLS: Final = """() => {
  const words = (element) => element.textContent.replace(/\\s+/g, " ").trim();
  const shown = (element) => element.getClientRects().length > 0;
  const found = {lists: {}, chosen: {}, options: {}, search: [], message: []};
  for (const label of ["Modelo (*)", "Ejercicio (*)"]) {
    const list = document.evaluate(
      `//*[normalize-space(text())="${label}"]/following::*[contains(concat(" ", @class, " "), " z-combobox ")][1]`,
      document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
    if (!list) continue;
    found.lists[label] = list.id;
    found.chosen[label] = list.querySelector("input")?.value ?? "";
    const popup = document.getElementById(list.id + "-pp");
    found.options[label] = popup
      ? [...popup.querySelectorAll(".z-comboitem")].map((item) => [item.id, words(item)]) : [];
  }
  const buttons = [...document.querySelectorAll("button.z-button")].filter(shown);
  const inMessage = (button) => button.closest(".z-messagebox-window") !== null;
  found.search = buttons.filter((b) => !inMessage(b) && words(b) === "Buscar").map((b) => b.id);
  found.message = buttons.filter(inMessage).map((b) => b.id);
  return found;
}"""

_PRESS: Final = """(ids) => {
  const controls = ids.map((id) => document.getElementById(id));
  if (controls.some((control) => control === null)) return false;
  controls.forEach((control) => control.click());
  return true;
}"""

_ROWS: Final = """() => [...document.querySelectorAll(".z-listitem")]
  .map((row) => [...row.querySelectorAll(".z-listcell")].map((cell) => [
    cell.textContent.trim(), [...cell.querySelectorAll("button.z-button")].map((button) => button.id)]))"""


class ProbeRefusedError(RuntimeError):
    """The probe would have had to press something it cannot name as a read."""


@dataclass(frozen=True)
class Question:
    """One search: a modelo and a year."""

    modelo: str
    ejercicio: int


@dataclass(frozen=True)
class _Exchange:
    """One request the page sent and what the server answered."""

    shape: dict[str, object]
    answer: str
    server_seconds: float | None
    years_named: int


@dataclass(frozen=True)
class _Answer:
    """What one search came back with; filing identifiers stay in memory."""

    seconds: float
    exchanges: tuple[_Exchange, ...]
    expedientes: tuple[str, ...]
    receipt_buttons: tuple[str, ...]
    message: bool
    presses: tuple[tuple[str, float], ...]

    def report(self, expected: _Answer | None = None, *, bodies: bool = False) -> dict[str, object]:
        """Describe the answer without a value from it."""
        joined = "".join(exchange.answer for exchange in self.exchanges)
        described: dict[str, object] = {
            "seconds": self.seconds,
            "seconds_from_each_press_to_its_answer": [list(press) for press in self.presses],
            "server_seconds": [exchange.server_seconds for exchange in self.exchanges],
            "exchanges": len(self.exchanges),
            "years_named_in_each_answer": [exchange.years_named for exchange in self.exchanges],
            "answer_characters": [len(exchange.answer) for exchange in self.exchanges],
            "rows": len(self.expedientes),
            "message_shown": self.message,
            "answer_says_no_results": _holds(joined, NO_RESULTS_TEXT),
            "every_row_is_in_the_answer": all(_holds(joined, expediente) for expediente in self.expedientes),
        }
        if expected is not None:
            described["same_rows_as_before"] = self.expedientes == expected.expedientes
        if bodies:
            described["requests"] = [exchange.shape for exchange in self.exchanges]
            described["answers"] = [masked_answer(exchange.answer) for exchange in self.exchanges]
        return described


def _holds(answer: str, text: str) -> bool:
    return text in answer or json.dumps(text)[1:-1] in answer


def masked_answer(text: str) -> object:
    """Return the shape of one server answer with every value removed."""
    try:
        document = json.loads(text)
    except ValueError:
        return {
            # Rows come as script, not as strict JSON, so names are matched against the engine's own list.
            "script_commands": [name for name in _COMMAND.findall(text) if name in _ENGINE_COMMANDS],
            "script": _masked_script(text),
        }
    if not isinstance(document, dict):
        return {"not_an_object": True}
    commands = document.get("rs")
    if not isinstance(commands, list):
        return {"keys": sorted(key for key in document if _KEY.fullmatch(key))}
    return {"commands": [_masked_command(command) for command in commands]}


def _masked_command(command: object) -> object:
    """Keep a command's own name, which the ZK engine defines, and mask what it carries."""
    if isinstance(command, list) and command and isinstance(command[0], str) and _KEY.fullmatch(command[0]):
        return [command[0], *(_masked(item) for item in command[1:])]
    return _masked(command)


def _masked(value: object) -> object:
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, dict):
        return {key if _KEY.fullmatch(key) else "<key>": _masked(item) for key, item in value.items()}
    if isinstance(value, str):
        return _masked_text(value)
    return value if isinstance(value, bool) or value is None else 0


def _masked_literal(match: re.Match[str]) -> str:
    inner, colon = match[1][1:-1], match[2] or ""
    is_key = bool(colon) and _KEY.fullmatch(inner) is not None
    kept = is_key or _WIDGET_CLASS.fullmatch(inner) is not None
    return f"'{inner}'{colon}" if kept else f"'_'{colon}"


def _masked_text(text: str) -> str:
    if _WIDGET_CLASS.search(text) is None:
        return "<text>"

    code = re.sub(r"\d+", "0", _LITERAL.sub(_masked_literal, text))
    return "<markup>" if "<" in code else code[:_ANSWER_LIMIT]


def _masked_script(text: str) -> str:
    """Mask every literal, number and bare word of an answer, keeping keys and widget classes."""
    kept: list[str] = []
    position = 0
    for match in _LITERAL.finditer(text):
        kept += [_BARE_WORD.sub(_masked_word, text[position : match.start()]), _masked_literal(match)]
        position = match.end()
    kept.append(_BARE_WORD.sub(_masked_word, text[position:]))
    return "".join(kept)[:_ANSWER_LIMIT]


def _masked_word(match: re.Match[str]) -> str:
    word, colon = str(match[1]), str(match[2] or "")
    if word in {"true", "false", "null"} or (colon and _KEY.fullmatch(word)):
        return word + colon
    return ("0" if word.isdigit() else "_") + colon


def _data_shape(value: object) -> object:
    if isinstance(value, dict):
        return {key if _KEY.fullmatch(key) else "<key>": _data_shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_data_shape(item) for item in value]
    return type(value).__name__


class _PageExchanges:
    """Keep what one page exchanges with its own application between two moments."""

    def __init__(self, page: Page) -> None:
        self._page = page
        self._sent: list[Request] = []
        self._ended: set[Request] = set()
        self._changed_at = monotonic()
        page.on("request", self._began)
        page.on("requestfinished", self._finished)
        page.on("requestfailed", self._finished)

    def _began(self, request: Request) -> None:
        ours, theirs = urlsplit(self._page.url), urlsplit(request.url)
        same = (ours.netloc, ours.path.split("/")[1:3]) == (theirs.netloc, theirs.path.split("/")[1:3])
        if request.method == "POST" and same:
            self._sent.append(request)
            self._changed_at = monotonic()

    def _finished(self, request: Request) -> None:
        if request in self._sent:
            self._ended.add(request)
            self._changed_at = monotonic()

    def mark(self) -> int:
        """Return a position to read exchanges from."""
        return len(self._sent)

    async def since(self, mark: int) -> tuple[list[Request], float]:
        """Wait for the exchanges started after ``mark``; return them and when the last one ended."""
        began = monotonic()
        while True:
            sent = self._sent[mark:]
            waited = monotonic() - began
            if sent and self._ended.issuperset(sent) and monotonic() - self._changed_at >= _QUIET_SECONDS:
                return sent, self._changed_at
            if waited > (_FINISH_SECONDS if sent else _START_SECONDS):
                return sent, monotonic()
            await asyncio.sleep(0.01)


def _request_shape(request: Request, lists: Mapping[str, str], search: Sequence[str]) -> dict[str, object]:
    """Describe one request the page composed: its path, field names, and each event with the control it names."""
    fields = {name: values[0] for name, values in parse_qs(request.post_data or "", keep_blank_values=True).items()}
    named = {identity: label for label, identity in lists.items()} | dict.fromkeys(search, "Buscar")
    events: list[dict[str, object]] = []
    while f"cmd_{len(events)}" in fields:
        index = len(events)
        name = fields[f"cmd_{index}"]
        events.append(
            {
                "name": name if _KEY.fullmatch(name) else "<name>",
                "on": named.get(fields.get(f"uuid_{index}", ""), "another element"),
                "data": _data_shape(json.loads(fields.get(f"data_{index}") or "null")),
            }
        )
    return {
        "path": urlsplit(request.url).path.partition(";")[0],
        "fields": sorted({re.sub(r"\d+$", "N", name) for name in fields}),
        "sequence_header": "zk-sid" in request.headers,
        "events": events,
    }


class _Form:
    """One loaded register form, asked through the page's own engine."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self._exchanges = _PageExchanges(page)
        self._presses: list[tuple[str, float]] = []

    async def load(self) -> float:
        """Load the form and return how long it took to be ready to ask."""
        began = monotonic()
        await self.page.goto(LISTING_URL, wait_until="domcontentloaded")
        await self.page.get_by_text(_MODELO, exact=True).first.wait_for(state="visible")
        return round(monotonic() - began, 2)

    async def _option(self, label: str, wanted: str) -> str:
        """Announce and find one list option by its label."""
        assert_declarations_read_browser_action(f"select-{label.split()[0].lower()}")
        assert_declarations_read_browser_action(f"select-option-{wanted}")
        began = monotonic()
        while True:
            options = (await self.page.evaluate(CONTROLS))["options"].get(label, [])
            found = [str(identity) for identity, text in options if self._option_code(label, str(text)) == wanted]
            # A form that has just loaded shows its lists before it has filled them.
            if len(found) == 1:
                return found[0]
            if found or monotonic() - began > _OPTION_SECONDS:
                raise ProbeRefusedError(f"the {label} list holds {len(found)} options for the one asked for")
            await asyncio.sleep(0.05)

    async def _is_chosen(self, label: str, wanted: str) -> bool:
        chosen = (await self.page.evaluate(CONTROLS))["chosen"].get(label, "")
        return self._option_code(label, str(chosen)) == wanted

    @staticmethod
    def _option_code(label: str, text: str) -> str | None:
        match = _LISTS[label].match(text)
        return None if match is None else str(match.group(1))

    async def _search_button(self) -> str:
        assert_declarations_read_browser_action("buscar-declaraciones-presentadas")
        found = (await self.page.evaluate(CONTROLS))["search"]
        if len(found) != 1:
            raise ProbeRefusedError(f"the form shows {len(found)} search buttons")
        return str(found[0])

    async def _press(self, *identities: str) -> None:
        if not await self.page.evaluate(_PRESS, list(identities)):
            raise ProbeRefusedError("a control left the page before it was pressed")

    async def _timed(self, name: str, press: Callable[[], Awaitable[object]]) -> object:
        """Press once, wait for the answer, and keep how long that took."""
        before, began = self._exchanges.mark(), monotonic()
        result = await press()
        _, ended = await self._exchanges.since(before)
        self._presses.append((name, round(ended - began, 3)))
        return result

    async def by_pointer(self, question: Question) -> _Answer:
        """Search as the product does today, by clicking what is on the screen."""

        async def act() -> None:
            for label, wanted in ((_MODELO, question.modelo), (_EJERCICIO, str(question.ejercicio))):
                if not await self._timed(label, partial(self._pick_by_pointer, label, wanted)):
                    raise ProbeRefusedError(f"the {label} list does not offer the one asked for")
            assert_declarations_read_browser_action("buscar-declaraciones-presentadas")
            await self._timed("Buscar", self.page.get_by_role("button", name="Buscar", exact=True).click)

        return await self._answered(act)

    async def _pick_by_pointer(self, label: str, wanted: str) -> bool:
        return await select_combobox_value(
            self.page, label_text=label, option_pattern=_LISTS[label], option_match=wanted
        )

    async def step_by_step(self, question: Question) -> _Answer:
        """Search through the engine, waiting for each answer before the next step."""

        async def act() -> None:
            for label, wanted in ((_MODELO, question.modelo), (_EJERCICIO, str(question.ejercicio))):
                # The engine sends nothing for the option already chosen, so there would be no answer to wait for.
                if not await self._is_chosen(label, wanted):
                    await self._timed(label, partial(self._press, await self._option(label, wanted)))
            await self._timed("Buscar", partial(self._press, await self._search_button()))

        return await self._answered(act)

    async def back_to_back(self, question: Question) -> _Answer:
        """Press the three controls in one go, with the years the list shows now."""

        async def act() -> None:
            controls = (
                await self._option(_MODELO, question.modelo),
                await self._option(_EJERCICIO, str(question.ejercicio)),
                await self._search_button(),
            )
            await self._timed("all three", partial(self._press, *controls))

        return await self._answered(act)

    async def _answered(self, act: Callable[[], Awaitable[None]]) -> _Answer:
        controls = await self.page.evaluate(CONTROLS)
        before, began = self._exchanges.mark(), monotonic()
        self._presses.clear()
        await act()
        requests, ended = await self._exchanges.since(before)
        exchanges = [await _exchange_of(request, controls["lists"], controls["search"]) for request in requests]
        # The engine applies an answer in its own turn, after the response is complete.
        await self.page.wait_for_timeout(100)
        rows = [row for row in await self.page.evaluate(_ROWS) if len(row) >= _FULL_ROW_CELLS]
        return _Answer(
            seconds=round(ended - began, 2),
            exchanges=tuple(exchanges),
            expedientes=tuple(str(row[_EXPEDIENTE_CELL][0]) for row in rows),
            receipt_buttons=tuple(str(row[_RECEIPT_CELL][1][0]) for row in rows if row[_RECEIPT_CELL][1]),
            presses=tuple(self._presses),
            message=bool((await self.page.evaluate(CONTROLS))["message"]),
        )

    async def close_message(self) -> bool:
        """Press a message's only button; return whether the message is gone."""
        assert_declarations_read_browser_action("alert-modal-continuar")
        buttons = (await self.page.evaluate(CONTROLS))["message"]
        if len(buttons) != 1:
            raise ProbeRefusedError(f"the message holds {len(buttons)} buttons")
        before = self._exchanges.mark()
        await self._press(str(buttons[0]))
        await self._exchanges.since(before)
        return not (await self.page.evaluate(CONTROLS))["message"]

    async def receipt_address(self, button: str) -> tuple[str, dict[str, object]]:
        """Press one receipt's button without its pop-up; return the document address its answer names."""
        assert_declarations_read_browser_action("open-cotejo-pdf")
        await self.page.evaluate("() => { window.open = () => null; }")
        before, began = self._exchanges.mark(), monotonic()
        await self._press(button)
        requests, ended = await self._exchanges.since(before)
        answers = [await _text_of(request) for request in requests]
        named = next((match[0] for answer in answers if (match := _RECEIPT_ADDRESS.search(answer))), None)
        if named is None:
            raise ProbeRefusedError("the answer to a receipt's button names no receipt")
        address = urljoin(self.page.url, named)
        assert_cotejo_read_landing(address)
        parts = urlsplit(address)
        return cotejo_document_url(f"{parts.scheme}://{parts.netloc}", extract_csv_from_url(address)), {
            "seconds_until_the_answer": round(ended - began, 2),
            "address_is_absolute": named.startswith("https:"),
            "pages_open": len(self.page.context.pages),
        }


async def _exchange_of(request: Request, lists: Mapping[str, str], search: Sequence[str]) -> _Exchange:
    answer = await _text_of(request)
    return _Exchange(
        _request_shape(request, lists, search), answer, _server_seconds(request), len(set(_YEAR_LABEL.findall(answer)))
    )


def _server_seconds(request: Request) -> float | None:
    """Return the time from sending a request to the first byte of its answer, as the browser measured it."""
    timing = request.timing
    if timing["responseStart"] < 0 or timing["requestStart"] < 0:
        return None
    return round((timing["responseStart"] - timing["requestStart"]) / 1000, 3)


async def _together[T](*work: Awaitable[T]) -> list[T]:
    """Run ``work`` at once and let all of it end, so a failure leaves nothing running on a form."""
    results = await asyncio.gather(*work, return_exceptions=True)
    done: list[T] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        done.append(result)
    return done


async def _text_of(request: Request) -> str:
    response = await request.response()
    return "" if response is None else await response.text()


class RegisterProbe:
    """Run the measurements in one signed-in browser context."""

    def __init__(
        self,
        context: BrowserContext,
        *,
        filed: Question,
        other: Question,
        refused_modelo: str,
        fetch: Callable[[str], Awaitable[tuple[int, bytes]]] | None = None,
    ) -> None:
        """Bind the context and what to ask.

        ``filed`` is a pair with at least five receipts and ``other`` a filed
        pair of a second modelo. ``refused_modelo`` is one the register answers
        with a message for this kind of sign-in.
        """
        self._context = context
        self._filed = filed
        self._other = other
        self._refused = Question(refused_modelo, filed.ejercicio)
        self._fetch = fetch or self._guarded_get
        self._first: _Answer | None = None
        self.report: dict[str, object] = {}

    async def run(self) -> dict[str, object]:
        """Return the report; a step that fails is named and the next one still runs.

        :attr:`report` holds the finished steps meanwhile, for a caller that stops waiting.
        """
        form = _Form(await self._context.new_page())
        steps: Sequence[tuple[str, Callable[[], Awaitable[object]]]] = (
            ("a_by_pointer", lambda: self._by_pointer(form)),
            ("f_receipts", lambda: self._receipts(form)),
            ("c_change_of_modelo", lambda: self._change_of_modelo(form)),
            ("d_refused_modelo", lambda: self._refused_modelo(form)),
        )
        for name, step in steps:
            began = monotonic()
            try:
                outcome: dict[str, object] = {"outcome": "done", "detail": await step()}
            except ProbeRefusedError as refusal:
                outcome = {"outcome": "refused", "detail": str(refusal)}
            except Exception as error:  # the message may quote the page, so only its type is kept
                outcome = {"outcome": type(error).__name__}
            self.report[name] = outcome | {"seconds": round(monotonic() - began, 2)}
        return self.report

    async def _by_pointer(self, form: _Form) -> object:
        began = monotonic()
        # The product's own way in: it also dismisses the notice that can cover the form.
        await read_register_availability(form.page, search_timeout_ms=60_000, modelos=())
        loaded = round(monotonic() - began, 2)
        answer = await form.by_pointer(self._filed)
        if not answer.expedientes:
            raise ProbeRefusedError("the first pair shows no rows, so nothing can be compared with it")
        self._first = answer
        return {"form_ready_seconds": loaded, "search": answer.report(bodies=True)}

    async def _receipts(self, form: _Form) -> object:
        buttons = () if self._first is None else self._first.receipt_buttons[:_RECEIPTS]
        if len(buttons) < _RECEIPTS:
            raise ProbeRefusedError(f"the first pair shows {len(buttons)} receipts")
        named = [await form.receipt_address(button) for button in buttons]
        addresses = [address for address, _ in named]
        alone = await self._timed_fetch(addresses[0])
        in_turn = [await self._timed_fetch(address) for address in addresses[1:3]]
        began = monotonic()
        together = await _together(*(self._timed_fetch(address) for address in addresses[3:]))
        return {
            "buttons": [description for _, description in named],
            "one_alone": alone,
            "two_in_turn": in_turn,
            "two_together": together,
            "two_together_seconds": round(monotonic() - began, 2),
        }

    async def _timed_fetch(self, address: str) -> dict[str, object]:
        began = monotonic()
        status, body = await self._fetch(address)
        return {
            "seconds": round(monotonic() - began, 2),
            "status": status,
            "bytes": len(body),
            "is_a_pdf": body.startswith(b"%PDF"),
        }

    async def _guarded_get(self, url: str) -> tuple[int, bytes]:
        response = await GuardedApiRequests(self._context, (READ_GUARD_POLICY,)).get(url)
        return response.status, await response.body()

    async def _change_of_modelo(self, form: _Form) -> object:
        other = await form.step_by_step(self._other)
        back = await form.step_by_step(self._filed)
        at_once = await form.back_to_back(self._other)
        return {
            "to_the_other_modelo": other.report(bodies=True),
            "and_back": back.report(self._first),
            "to_the_other_modelo_in_one_go": at_once.report(other, bodies=True),
        }

    async def _refused_modelo(self, form: _Form) -> object:
        answer = await form.step_by_step(self._refused)
        closed = await form.close_message() if answer.message else None
        after = await form.step_by_step(self._filed)
        return {
            "refused": answer.report(bodies=True),
            "message_closed": closed,
            "next_search_on_the_same_form": after.report(self._first),
        }


__all__ = ["CONTROLS", "ProbeRefusedError", "Question", "RegisterProbe", "masked_answer"]
