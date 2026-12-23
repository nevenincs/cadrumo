"""The register probe, on real bundled Chromium, against a page that behaves like the ZK form.

The page queues its own events and sends them, and its server keeps each
desktop's selections and answers with widget definitions. A message covers the
form, so pressing by pointer would fail while it shows.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Page, Route, async_playwright

from cadrumo.adapters.outbound.aeat.sede.declarations_fetch import COTEJO_PATH_PREFIX
from cadrumo.adapters.outbound.aeat.sede.declarations_listbox import NO_RESULTS_TEXT
from cadrumo.core.config import override_settings
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.inventory import FIXTURES_DIR
from dev.acceptance.aeat_request_capture.register_probe import CONTROLS, Question, RegisterProbe, masked_answer

pytestmark = [pytest.mark.integration, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon
_PERSON = "PERSON NAME"
_CSV = "ABCDEFGH12345678"
_RECEIPT_VIEW = urlsplit(COTEJO_PATH_PREFIX).path
_SERVED_PAGE = FIXTURES_DIR / "aeat-sede" / "declaraciones-modelo-100-2022.html"
_FILED = {
    ("303", _YEAR): (f"{_YEAR}30300000001A", f"{_YEAR}30300000002B"),
    ("303", _YEAR - 2): (f"{_YEAR - 2}30300000003C",),
}
_QUESTIONS = tuple(Question("303", _YEAR - back) for back in range(4))

_COMBO = (
    '<div><span>%s</span><span class="z-combobox" id="%s"><input>'
    '<a class="z-combobox-button" href="#">v</a></span></div>'
    '<div class="popup" id="%s-pp" style="display:none">%s</div>'
)
_ITEM = '<div class="z-comboitem" id="%s"><span class="z-comboitem-text">%s</span></div>'

_SCRIPT = """
  const el = (id) => document.getElementById(id);
  const item = (id, text) => `<div class="z-comboitem" id="${id}"><span class="z-comboitem-text">${text}</span></div>`;
  const button = (id, text) => `<button class="z-button" id="${id}">${text}</button>`;
  let queue = [], timer = null, sequence = 0;
  function send(events) {
    queue.push(...events);
    timer ??= setTimeout(flush, 0);
  }
  async function flush() {
    const form = new URLSearchParams({dtid: "DESKTOP"});
    queue.forEach(([name, target, data], i) => {
      form.set("cmd_" + i, name); form.set("uuid_" + i, target);
      if (data) form.set("data_" + i, JSON.stringify(data));
    });
    queue = []; timer = null;
    const reply = await fetch("../zkau", {method: "POST", body: form, headers: {"ZK-SID": String(++sequence)}});
    for (const [name, args] of (await reply.json()).rs) {
      if (name === "script") { window.open(args[0]); continue; }
      const made = [...args[1].matchAll(/\\['(zul[^']*)','([^']*)',\\{label:'([^']*)'\\}/g)];
      if (args[0] === "years") el("DESKTOP2-pp").innerHTML = made.map((m) => item(m[2], m[3])).join("");
      if (args[0] === "message") el("message").style.display = "block";
      if (args[0] === "grid") el("grid").innerHTML = made.map((m) => `<div class="z-listitem">` +
        m[3].split("|").map((c, i) => `<div class="z-listcell">${c === "Ver" ? button(m[2] + "v" + i, c) : c}</div>`)
        .join("") + `</div>`).join("");
    }
  }
  document.addEventListener("click", (click) => {
    const toggle = click.target.closest(".z-combobox-button");
    if (toggle) {
      const popup = el(toggle.parentElement.id + "-pp");
      popup.style.display = popup.style.display === "none" ? "block" : "none";
    }
    const picked = click.target.closest(".z-comboitem");
    if (picked) {
      picked.parentElement.style.display = "none";
      const list = picked.parentElement.id.slice(0, -3);
      send([["onChange", list, {value: picked.textContent.trim(), start: 3}],
            ["onSelect", list, {items: [picked.id], reference: picked.id}]]);
    }
    const pressed = click.target.closest("button");
    if (pressed && pressed.closest("#message")) el("message").style.display = "none";
    else if (pressed) send([["onClick", pressed.id, {pageX: 5, which: 1}]]);
  });
"""


def _page(desktop: str) -> str:
    modelos = "".join(_ITEM % (f"{desktop}m{code}", f"{code} - FORM") for code in ("184", "303"))
    return (
        "<!doctype html><html><body>"
        '<div class="z-messagebox-window" id="message" style="display:none;position:fixed;inset:0;z-index:9">'
        '<button class="z-button" id="messageok">Aceptar</button></div>'
        + _COMBO % ("Modelo (*)", f"{desktop}1", f"{desktop}1", modelos)
        + _COMBO % ("Ejercicio (*)", f"{desktop}2", f"{desktop}2", "")
        + f'<button class="z-button" id="{desktop}3">Buscar</button>'
        f'<button class="z-button" id="{desktop}4">Limpiar</button>'
        f'<button class="z-button" id="{desktop}9">Dar de baja</button>'
        '<div class="z-listbox" id="grid"></div><script>'
        + _SCRIPT.replace("DESKTOP", desktop)
        + "</script></body></html>"
    )


@dataclass
class _Desk:
    modelo: str = ""
    year: int = 0
    generation: int = 0


@dataclass
class _Server:
    desks: dict[str, _Desk] = field(default_factory=dict)
    pressed: list[str] = field(default_factory=list)
    searches: list[tuple[str, int]] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        request = route.request
        if "zkau" in request.url:
            await route.fulfill(json=self._answer(parse_qs(request.post_data or "")))
        elif "CSV=" in request.url:
            await route.fulfill(content_type="text/html", body="receipt")
        elif urlsplit(request.url).path.endswith(".zul"):
            desktop = f"zd{len(self.desks)}x"
            self.desks[desktop] = _Desk()
            await route.fulfill(content_type="text/html", body=_page(desktop))
        else:
            await route.fulfill(status=204, body="")

    def _answer(self, form: dict[str, list[str]]) -> dict[str, Any]:
        desktop = form["dtid"][0]
        desk = self.desks[desktop]
        commands: list[Any] = []
        index = 0
        while f"cmd_{index}" in form:
            name, target = form[f"cmd_{index}"][0], form[f"uuid_{index}"][0]
            data = json.loads(form.get(f"data_{index}", ["{}"])[0])
            index += 1
            if name == "onSelect" and target == f"{desktop}1":
                desk.modelo = data["items"][0].removeprefix(f"{desktop}m")
                desk.generation += 1
                years = [(f"{desktop}y{desk.generation}y{_YEAR - back}", str(_YEAR - back)) for back in range(4)]
                commands.append(["outer", ["years", _made("zul.inp.Comboitem", years)]])
            elif name == "onSelect":
                desk.year = int(data["items"][0].rpartition("y")[2])
            elif name == "onClick" and target == f"{desktop}3":
                self.searches.append((desk.modelo, desk.year))
                commands.append(["outer", self._found(desk)])
            elif name == "onClick":
                self.pressed.append(target.removeprefix(desktop))
                commands.append(["script", [f"{_RECEIPT_VIEW}?CSV={_CSV}"]])
        return {"rs": commands, "rid": 1}

    @staticmethod
    def _found(desk: _Desk) -> list[str]:
        if desk.modelo == "184":
            return ["message", _made("zul.wgt.Label", [("m", "tipo no valido")])]
        rows = [
            f"||{_PERSON}|{expediente}|0A|ALTA|01/02/{_YEAR} 10:00:00|Ver|Ver"
            for expediente in _FILED.get((desk.modelo, desk.year), ())
        ] or [NO_RESULTS_TEXT]
        return ["grid", _made("zul.sel.Listitem", [(f"r{number}", row) for number, row in enumerate(rows)])]


def _made(widget: str, items: list[tuple[str, str]]) -> str:
    return "[" + ",".join(f"['{widget}','{identity}',{{label:'{label}'}}]" for identity, label in items) + "]"


@pytest.fixture(scope="module")
def probed() -> tuple[_Server, dict[str, Any], list[str]]:
    server = _Server()
    fetched: list[str] = []

    async def fetch(url: str) -> tuple[int, bytes]:
        fetched.append(url)
        return 200, b"%PDF-1.7"

    async def run() -> dict[str, Any]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                await context.route("**/*", server.serve)
                with override_settings(cadrumo_browser_form_interaction_timeout_ms=3000):
                    return await RegisterProbe(context, questions=_QUESTIONS, refused_modelo="184", fetch=fetch).run()
            finally:
                await browser.close()

    return server, asyncio.run(run()), fetched


def test_the_engine_answers_what_the_pointer_showed(probed: tuple[_Server, dict[str, Any], list[str]]) -> None:
    _, report, _ = probed

    assert {name: step["outcome"] for name, step in report.items()} == dict.fromkeys(report, "done")
    engine = report["b_through_the_engine"]["detail"]
    assert [step["rows"] for step in engine] == [2, 0, 1, 0]
    assert engine[0]["same_rows_as_before"] is True
    assert engine[1]["answer_says_no_results"] is True
    presses = [name for name, _ in engine[0]["seconds_from_each_press_to_its_answer"]]
    assert presses == ["Modelo (*)", "Ejercicio (*)", "Buscar"]
    joined = report["c_back_to_back"]["detail"]
    assert joined["exchanges"] == 1
    assert joined["same_rows_as_before"] is True


def test_pages_asked_at_once_each_answer_their_own_question(
    probed: tuple[_Server, dict[str, Any], list[str]],
) -> None:
    server, report, _ = probed

    searches = report["e_pages_at_once"]["detail"]["searches"]
    assert [search["pages"] for search in searches] == [2, 4]
    assert all(each["same_rows_as_before"] for search in searches for each in search["each"])
    assert len(server.desks) == 4


def test_a_message_is_reported_closed_and_leaves_the_form_usable(
    probed: tuple[_Server, dict[str, Any], list[str]],
) -> None:
    detail = probed[1]["d_refused_modelo"]["detail"]

    assert detail["refused"]["message_shown"] is True
    assert detail["message_closed"] is True
    assert detail["next_search_on_the_same_form"]["same_rows_as_before"] is True


def test_the_probe_presses_receipts_only_and_never_a_withdrawal(
    probed: tuple[_Server, dict[str, Any], list[str]],
) -> None:
    server, report, fetched = probed

    assert server.pressed == ["r0v7", "r1v7"]
    assert len(fetched) == 2
    assert all(opened["answer_holds_the_csv"] for opened in report["f_receipts"]["detail"]["opened"])


def test_the_report_names_no_person_filing_receipt_or_element(
    probed: tuple[_Server, dict[str, Any], list[str]],
) -> None:
    text = json.dumps(probed[1])

    assert "zul.sel.Listitem" in text
    expedientes = [expediente for found in _FILED.values() for expediente in found]
    for private in (_PERSON, _CSV, *expedientes, "zd0x"):
        assert private not in text


def test_a_masked_answer_keeps_widgets_and_drops_every_value() -> None:
    answer = json.dumps(
        {"rs": [["outer", ["id7", "['zul.sel.Listcell','a1',{label:'ANA 00000000T',width:120}]"]], ["echo", ["maria"]]]}
    )

    assert masked_answer(answer) == {
        "commands": [["outer", ["<text>", "['zul.sel.Listcell','_',{label:'_',width:0}]"]], ["echo", ["<text>"]]]
    }


def test_the_controls_are_found_on_a_page_the_register_really_served() -> None:
    async def read() -> Any:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page: Page = await browser.new_page()
                await page.route("**/*", lambda route: route.abort())
                await page.set_content(_SERVED_PAGE.read_text(encoding="utf-8"), wait_until="domcontentloaded")
                return await page.evaluate(CONTROLS)
            finally:
                await browser.close()

    found = asyncio.run(read())

    assert set(found["lists"]) == {"Modelo (*)", "Ejercicio (*)"}
    assert len(found["search"]) == 1
    assert any(text.startswith("100") for _, text in found["options"]["Modelo (*)"])
    assert found["message"] == []
