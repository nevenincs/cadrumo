"""Diagnostics helpers for the declarations register walker."""

from __future__ import annotations

import re
from typing import Final

from .....core.hashing import sha256_hex
from ..html import parse_html
from ..playwright import Page, PlaywrightError
from .adapter_utils import bounded_text, normalize_response_text, redacted_url
from .declarations_listbox import NO_RESULTS_TEXT, has_class

# The page header has buttons of its own, and one is captioned with the signed-in
# person's name. Only the register's captions are recorded; the rest are counted.
_REGISTER_BUTTON_CAPTIONS: Final = frozenset({"Buscar", "Limpiar", "Dar de baja", "Ver"})

_OMITTED: Final = "_"
_INTERCEPTOR: Final = re.compile(r"<(?P<tag>[\w-]+)(?P<attributes>[^>]*)>[^\n]*intercepts pointer events")
_NAMING_ATTRIBUTE: Final = re.compile(r'(?<![\w-])(id|class)="([^"]*)"')
_UNREADY_STATES: Final = (
    "not visible",
    "not stable",
    "not enabled",
    "outside of the viewport",
    "detached from the DOM",
)


def click_obstacle(error: PlaywrightError) -> str:
    """Return what kept a click from landing, naming a covering element by tag, id and class only.

    The browser's own message can quote the element's text, which may be the
    signed-in person's.
    """
    message = str(error)
    covering = [
        " ".join(
            (
                found["tag"],
                *(f"{name}={value!r}" for name, value in _NAMING_ATTRIBUTE.findall(found["attributes"])),
            )
        )
        for found in _INTERCEPTOR.finditer(message)
    ]
    if covering:
        return f"covered by {bounded_text(covering[-1])}"
    states = [state for state in _UNREADY_STATES if state in message]
    return ", ".join(states) or "control not found"


def impersonal_words(text: str) -> str:
    """Return what a page message says without anything that could name a person.

    Only all-lower-case words are kept. Names, tax numbers, references and
    amounts are capitalised or carry digits, and each run of them becomes one mark.
    """
    kept: list[str] = []
    for word in text.split():
        if word.strip(".,;:()¿?¡!\"'").isalpha() and word.islower():
            kept.append(word)
        elif not kept or kept[-1] != _OMITTED:
            kept.append(_OMITTED)
    return bounded_text(" ".join(kept))


async def declarations_page_shape_context_from_page(
    page: Page,
    *,
    stage: str,
    modelo: str | None = None,
    ejercicio: int | None = None,
) -> dict[str, object]:
    """Project the live page's shape into a diagnostic context, tolerating an unreadable page."""
    try:
        html = await page.content()
    except PlaywrightError:
        html = ""
    return declarations_page_shape_context(
        html,
        landing_url=getattr(page, "url", "") or "",
        stage=stage,
        modelo=modelo,
        ejercicio=ejercicio,
    )


def declarations_page_shape_context(
    html: str,
    *,
    landing_url: str,
    stage: str,
    modelo: str | None = None,
    ejercicio: int | None = None,
) -> dict[str, object]:
    """Project one register page's observable shape into a diagnostic context.

    ``modelo`` and ``ejercicio`` are optional because the availability reader
    navigates the same form with no pair in hand. They are reported as ``None``
    rather than as a placeholder, so a diagnostic never states a pair the caller
    was not querying.
    """
    from bs4 import Tag

    soup = parse_html(html)
    normalized_text = normalize_response_text(soup.get_text(" ", strip=True))
    captions = tuple(" ".join(button.get_text(" ", strip=True).split()) for button in soup.find_all("button"))
    buttons = tuple(dict.fromkeys(caption for caption in captions if caption in _REGISTER_BUTTON_CAPTIONS))
    headers = tuple(
        bounded_text(header.get_text(" ", strip=True))
        for header in soup.find_all(class_=has_class("z-listheader"))[:12]
    )
    _title_tag = soup.find("title")
    _title_text = bounded_text(_title_tag.get_text(" ", strip=True)) if isinstance(_title_tag, Tag) else ""
    return {
        "stage": stage,
        "modelo": modelo,
        "ejercicio": ejercicio,
        "landing_url": redacted_url(landing_url),
        "title": _title_text,
        "has_modelo_label": "modelo (*)" in normalized_text,
        "has_ejercicio_label": "ejercicio (*)" in normalized_text,
        "has_buscar_button": "Buscar" in buttons,
        "has_no_results_text": normalize_response_text(NO_RESULTS_TEXT) in normalized_text,
        "listbox_count": len(soup.find_all(class_=has_class("z-listbox"))),
        "listitem_count": len(soup.find_all(class_=has_class("z-listitem"))),
        "comboitem_count": len(soup.find_all(class_=has_class("z-comboitem"))),
        "table_count": len(soup.find_all("table")),
        "form_count": len(soup.find_all("form")),
        "button_count": len(captions),
        "buttons": buttons,
        "list_headers": headers,
        "raw_sha256": sha256_hex(html.encode("utf-8")),
    }


__all__ = [
    "click_obstacle",
    "declarations_page_shape_context",
    "declarations_page_shape_context_from_page",
    "impersonal_words",
]
