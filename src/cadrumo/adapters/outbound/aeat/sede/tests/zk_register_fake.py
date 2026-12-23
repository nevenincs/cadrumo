"""A page that behaves like the ZK form of the register, and the browser that opens it.

The page posts events to its own application and changes only when, and as, the
server answers. Its message window is taken away by its own button, as ZK's is.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import cast

from playwright.async_api import Page, Route, async_playwright

from ......core.config import override_settings
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope

YEAR = filing_year_envelope().horizon
#: The register names the way of signing in with a word of its own before the part that never changes.
SIGN_IN_REFUSAL = (
    "Error de acceso modelo y ejercicio. Error al validar la autentificación: "
    "Medio de autenticación no válido para esta consulta."
)
EMPTY = "No se han encontrado resultados para la consulta realizada."

FORM = """<!doctype html><html><body>
<div id="complaint" class="z-messagebox-window" style="display:none;position:fixed;inset:0"><span id="said">El modelo no corresponde a PERSON NAME 00000000T</span><button class="z-messagebox-button z-button" id="accept">Aceptar</button></div>
<div><span>Modelo (*)</span><span class="z-combobox" id="cbm"><input class="z-combobox-input" id="modelo"><a class="z-combobox-button" href="#">v</a></span></div>
<div id="cbm-pp" class="z-combobox-popup" style="display:none">%(modelos)s</div>
<div><span>Ejercicio (*)</span><span class="z-combobox" id="cby"><input class="z-combobox-input" id="ejercicio"><a class="z-combobox-button" href="#">v</a></span></div>
<div id="cby-pp" class="z-combobox-popup" style="display:none"></div>
<button class="z-button" id="search">Buscar</button>
<div class="z-listbox" id="grid"></div>
<script>
  const el = (id) => document.getElementById(id);
  // As the ZK engine does, the events of one turn are gathered and posted together a moment later,
  // and the engine is busy from the post until its answer is applied.
  let gathered = [], busy = 0;
  %(engine)s
  function fire(event) {
    if (gathered.push(event) === 1) setTimeout(post, 30);
  }
  async function post() {
    const events = gathered;
    gathered = [];
    busy += 1;
    try {
      const reply = await fetch("../events", {method: "POST", body: JSON.stringify({events})});
      if (reply.ok) apply(await reply.json());
    } finally {
      busy -= 1;
    }
  }
  function apply(answer) {
    if (answer.close) document.querySelectorAll(".z-combobox-button").forEach((b) => b.remove());
    if (answer.years) el("cby-pp").innerHTML = answer.years
      .map((y) => `<div class="z-comboitem" id="y${y}"><span class="z-comboitem-text">${y}</span></div>`).join("");
    if (answer.rows !== undefined) el("grid").innerHTML = answer.rows;
    if (answer.complaint) {
      if (answer.complaint !== true) el("said").textContent = answer.complaint;
      el("complaint").style.display = "block";
      el("complaint").dataset.stays = answer.stays ? "yes" : "";
    }
  }
  // The button opens a closed list and closes an open one; only one list is open at a time.
  function toggle(list) {
    for (const popup of document.querySelectorAll(".z-combobox-popup")) {
      popup.style.display = popup === list && popup.style.display === "none" ? "block" : "none";
    }
  }
  document.addEventListener("click", (click) => {
    if (click.target.closest("#accept")) {
      // Accepting the message tells the server, as a ZK window does, and takes it away.
      fire({accept: true});
      if (!el("complaint").dataset.stays) el("complaint").style.display = "none";
      return;
    }
    const button = click.target.closest(".z-combobox-button");
    if (button) toggle(el(button.closest(".z-combobox").id + "-pp"));
    const option = click.target.closest(".z-comboitem");
    if (option) {
      toggle(null);
      const isYear = option.parentElement.id === "cby-pp";
      const field = el(isYear ? "ejercicio" : "modelo");
      const text = option.textContent;
      // The page sends nothing for a value the list already holds.
      if (field.value !== text) {
        field.value = text;
        fire(isYear ? {year: Number(text)} : {modelo: text.split(" ")[0]});
      }
    }
    if (click.target.closest("#search")) {
      fire({search: [el("modelo").value.split(" ")[0], Number(el("ejercicio").value)]});
    }
  });
</script></body></html>"""

_ENGINE = "window.zAu = {processing: () => busy > 0};"


def rows_html(expedientes: tuple[str, ...]) -> str:
    if not expedientes:
        return f'<div class="z-listitem"><div class="z-listcell">{EMPTY}</div></div>'
    return "".join(
        '<div class="z-listitem">'
        + "".join(
            f'<div class="z-listcell">{text}</div>'
            for text in ("", "", "", expediente, "0A", "ALTA", f"01/02/{YEAR} 10:00:00", "Ver", "Ver")
        )
        + "</div>"
        for expediente in expedientes
    )


@dataclass
class FakeRegister:
    """A register that holds ``filed`` and answers the searches listed in ``trouble`` badly, once each."""

    filed: Mapping[tuple[str, int], tuple[str, ...]]
    modelos: tuple[str, ...] = ("100", "303")
    years: tuple[int, ...] = (YEAR, YEAR - 1, YEAR - 2)
    trouble: dict[tuple[str, int], str] = field(default_factory=dict)
    refuses: tuple[str, ...] = ()
    yearless: tuple[str, ...] = ()
    #: Modelos the register does not show to this way of signing in.
    sign_in_refused: tuple[str, ...] = ()
    #: Modelos the register refuses with that message as soon as they are chosen.
    refused_when_chosen: tuple[str, ...] = ()
    #: Whether a message stays on the form when it is accepted.
    messages_stay: bool = False
    #: Whether the page has a client engine that can be asked when it has finished.
    engine: bool = True
    form_loads: int = 0
    accepted: int = 0
    searches: list[tuple[str, int]] = field(default_factory=list)
    #: The event names of each request the page posted, in order.
    requests: list[tuple[str, ...]] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        """Answer one browser request."""
        request = route.request
        if request.is_navigation_request():
            self.form_loads += 1
            options = "".join(
                f'<div class="z-comboitem" id="m{code}"><span class="z-comboitem-text">{code} - FORM</span></div>'
                for code in self.modelos
            )
            body = FORM % {"modelos": options, "engine": _ENGINE if self.engine else ""}
            await route.fulfill(content_type="text/html", body=body)
            return
        if request.method != "POST":
            await route.fulfill(status=204, body="")
            return
        events = json.loads(request.post_data or "{}").get("events", [])
        self.requests.append(tuple(name for event in events for name in event))
        answer: dict[str, object] = {}
        for event in events:
            reply = self._answer(event)
            if reply is None:
                await route.fulfill(status=500, body="")
                return
            answer |= reply
        await route.fulfill(json=answer)

    def _answer(self, event: Mapping[str, object]) -> dict[str, object] | None:
        """Return what one event changes on the page, or ``None`` when the server refuses the request."""
        if event.get("accept"):
            self.accepted += 1
            return {}
        if "year" in event:
            return {}
        if "modelo" in event:
            if event["modelo"] in self.refused_when_chosen:
                return {"complaint": SIGN_IN_REFUSAL, "stays": self.messages_stay}
            return {"close": True} if event["modelo"] in self.yearless else {"years": self.years}
        modelo, year = cast("tuple[str, int]", event["search"])
        pair = (modelo, year)
        self.searches.append(pair)
        trouble = self.trouble.pop(pair, None)
        if pair[0] in self.sign_in_refused:
            return {"complaint": SIGN_IN_REFUSAL, "stays": self.messages_stay}
        if trouble == "refused":
            return None
        if trouble == "complaint" or pair[0] in self.refuses:
            return {"complaint": True, "stays": self.messages_stay}
        if trouble == "previous rows":
            return {"rows": rows_html(self.filed[self.searches[-2]])}
        return {"rows": rows_html(self.filed.get(pair, ()))}


@asynccontextmanager
async def browser_page(register: FakeRegister) -> AsyncGenerator[Page]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()
            await page.route("**/*", register.serve)
            with override_settings(
                cadrumo_browser_form_interaction_timeout_ms=3000, cadrumo_browser_buscar_settle_ms=300
            ):
                yield page
        finally:
            await browser.close()
