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
from urllib.parse import parse_qs, urlsplit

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
_PAGES_AT_ONCE: Final = (2, 4)
_LITERAL: Final = re.compile(r"""('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")(\s*:)?""")
_WIDGET_CLASS: Final = re.compile(r"(?:zul|zk|zkmax|zkex|zhtml)\.[A-Za-z.]+")
_KEY: Final = re.compile(r"[a-z$_][A-Za-z$_]{0,30}")

# Every control the probe may name, found by what a person reads: options per list, Buscar, and a message's buttons.
CONTROLS: Final = """() => {
  const words = (element) => element.textContent.replace(/\\s+/g, " ").trim();
  const shown = (element) => element.getClientRects().length > 0;
  const found = {lists: {}, options: {}, search: [], message: []};
  for (const label of ["Modelo (*)", "Ejercicio (*)"]) {
    const list = document.evaluate(
      `//*[normalize-space(text())="${label}"]/following::*[contains(concat(" ", @class, " "), " z-combobox ")][1]`,
      document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
    if (!list) continue;
    found.lists[label] = list.id;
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
        return {"not_json": True, "characters": len(text)}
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


def _masked_text(text: str) -> str:
    if _WIDGET_CLASS.search(text) is None:
        return "<text>"

    def literal(match: re.Match[str]) -> str:
        inner, colon = match[1][1:-1], match[2] or ""
        is_key = bool(colon) and _KEY.fullmatch(inner) is not None
        kept = is_key or _WIDGET_CLASS.fullmatch(inner) is not None
        return f"'{inner}'{colon}" if kept else f"'_'{colon}"

    code = re.sub(r"\d+", "0", _LITERAL.sub(literal, text))
    return "<markup>" if "<" in code else code[:_ANSWER_LIMIT]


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
        options = (await self.page.evaluate(CONTROLS))["options"].get(label, [])
        found = [str(identity) for identity, text in options if self._option_code(label, str(text)) == wanted]
        if len(found) != 1:
            raise ProbeRefusedError(f"the {label} list holds {len(found)} options for the one asked for")
        return found[0]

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
        exchanges = [
            _Exchange(
                _request_shape(request, controls["lists"], controls["search"]),
                await _text_of(request),
                _server_seconds(request),
            )
            for request in requests
        ]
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

    async def open_receipt(self, button: str) -> tuple[str, dict[str, object]]:
        """Press one receipt's button; return the document address and what opening it took."""
        assert_declarations_read_browser_action("open-cotejo-pdf")
        before, began = self._exchanges.mark(), monotonic()
        async with self.page.expect_popup() as opened:
            await self._press(button)
        receipt = await opened.value
        await receipt.wait_for_load_state("domcontentloaded")
        seconds = round(monotonic() - began, 2)
        assert_cotejo_read_landing(receipt.url)
        parts = urlsplit(receipt.url)
        csv = extract_csv_from_url(receipt.url)
        await receipt.close()
        requests, ended = await self._exchanges.since(before)
        answers = [await _text_of(request) for request in requests]
        return cotejo_document_url(f"{parts.scheme}://{parts.netloc}", csv), {
            "seconds_until_the_pop_up": seconds,
            "seconds_until_the_answer": round(ended - began, 2),
            "answer_holds_the_csv": any(csv in answer for answer in answers),
            "answers": [masked_answer(answer) for answer in answers],
        }


def _server_seconds(request: Request) -> float | None:
    """Return the time from sending a request to the first byte of its answer, as the browser measured it."""
    timing = request.timing
    if timing["responseStart"] < 0 or timing["requestStart"] < 0:
        return None
    return round((timing["responseStart"] - timing["requestStart"]) / 1000, 3)


async def _text_of(request: Request) -> str:
    response = await request.response()
    return "" if response is None else await response.text()


class RegisterProbe:
    """Run the measurements in one signed-in browser context."""

    def __init__(
        self,
        context: BrowserContext,
        *,
        questions: Sequence[Question],
        refused_modelo: str,
        fetch: Callable[[str], Awaitable[tuple[int, bytes]]] | None = None,
    ) -> None:
        """Bind the context and what to ask.

        ``questions`` are different pairs of one modelo; the first must have a
        filed return with a receipt. ``refused_modelo`` is one the register
        answers with a message for this kind of sign-in.
        """
        if len(set(questions)) < max(_PAGES_AT_ONCE) or len({question.modelo for question in questions}) != 1:
            raise ValueError("the probe needs four different years of one modelo")
        self._context = context
        self._questions = tuple(questions)
        self._refused = Question(refused_modelo, questions[0].ejercicio)
        self._fetch = fetch or self._guarded_get
        self._answers: dict[Question, _Answer] = {}
        self.report: dict[str, object] = {}

    async def run(self) -> dict[str, object]:
        """Return the report; a step that fails is named and the next one still runs.

        :attr:`report` holds the finished steps meanwhile, for a caller that stops waiting.
        """
        form = _Form(await self._context.new_page())
        steps: Sequence[tuple[str, Callable[[], Awaitable[object]]]] = (
            ("a_by_pointer", lambda: self._by_pointer(form)),
            ("f_receipts", lambda: self._receipts(form)),
            ("b_through_the_engine", lambda: self._through_the_engine(form)),
            ("c_back_to_back", lambda: self._back_to_back(form)),
            ("e_pages_at_once", lambda: self._pages_at_once(form)),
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
        first = self._questions[0]
        answer = await form.by_pointer(first)
        if not answer.expedientes:
            raise ProbeRefusedError("the first pair shows no rows, so nothing can be compared with it")
        self._answers[first] = answer
        return {"form_ready_seconds": loaded, "search": answer.report(bodies=True)}

    async def _receipts(self, form: _Form) -> object:
        buttons = self._answers[self._questions[0]].receipt_buttons[:2]
        opened = [await form.open_receipt(button) for button in buttons]
        began = monotonic()
        documents = await asyncio.gather(*(self._timed_fetch(address) for address, _ in opened))
        return {
            "opened": [description for _, description in opened],
            "plain_gets_side_by_side": documents,
            "all_gets_seconds": round(monotonic() - began, 2),
        }

    async def _timed_fetch(self, address: str) -> dict[str, object]:
        began = monotonic()
        status, body = await self._fetch(address)
        return {"seconds": round(monotonic() - began, 2), "status": status, "is_a_pdf": body.startswith(b"%PDF")}

    async def _guarded_get(self, url: str) -> tuple[int, bytes]:
        response = await GuardedApiRequests(self._context, (READ_GUARD_POLICY,)).get(url)
        return response.status, await response.body()

    async def _through_the_engine(self, form: _Form) -> object:
        first = await form.step_by_step(self._questions[0])
        reports = [first.report(self._answers.get(self._questions[0]), bodies=True)]
        for question in self._questions[1:]:
            self._answers[question] = await form.step_by_step(question)
            reports.append(self._answers[question].report())
        return reports

    async def _back_to_back(self, form: _Form) -> object:
        question = self._questions[1]
        return (await form.back_to_back(question)).report(self._answers.get(question), bodies=True)

    async def _pages_at_once(self, form: _Form) -> object:
        forms, loads, results = [form], [], []
        for count in _PAGES_AT_ONCE:
            began = monotonic()
            added = [_Form(await self._context.new_page()) for _ in range(count - len(forms))]
            loads.append(
                {"pages": len(added), "each": await asyncio.gather(*(new.load() for new in added)), "seconds": 0.0}
            )
            loads[-1]["seconds"] = round(monotonic() - began, 2)
            forms += added
            began = monotonic()
            asked = self._questions[:count]
            answers = await asyncio.gather(
                *(page.step_by_step(question) for page, question in zip(forms, asked, strict=True))
            )
            results.append(
                {
                    "pages": count,
                    "seconds": round(monotonic() - began, 2),
                    "each": [
                        answer.report(self._answers.get(question))
                        for answer, question in zip(answers, asked, strict=True)
                    ],
                }
            )
        return {"loads": loads, "searches": results}

    async def _refused_modelo(self, form: _Form) -> object:
        answer = await form.step_by_step(self._refused)
        closed = await form.close_message() if answer.message else None
        first = self._questions[0]
        after = await form.step_by_step(first)
        return {
            "refused": answer.report(bodies=True),
            "message_closed": closed,
            "next_search_on_the_same_form": after.report(self._answers.get(first)),
        }


__all__ = ["CONTROLS", "ProbeRefusedError", "Question", "RegisterProbe", "masked_answer"]
