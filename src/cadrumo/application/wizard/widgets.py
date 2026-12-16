"""Per-widget validators and the canonical dispatch entry point.

The schema-driven wizard collects answers as canonical-token strings.
Each :class:`WizardWidget` member dispatches onto one validator that
parses the raw token, enforces the closed-set or filesystem
constraints declared on the descriptor, and returns the canonical
form. Validators raise :class:`WizardValidationError` whose message
carries the failing question's translation key so renderers can map
the failure back to a localised prompt.

Tax-ID-shaped questions (any question whose id matches ``tax-id`` or
ends with ``-tax-id``) route through
:func:`cadrumo.domain.calculations.registry.tax_id_runtime.validate_runtime_identity`
so the Spanish NIF / NIE
/ CIF checksum is enforced at every write surface: interactive,
``--quiet`` flag, and profile wizard mutations.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from ...core.errors.error_codes import resolve_error_message
from ...core.filing_year import YEAR_DIGITS, is_four_digit_year
from ...core.i18n.render import tr
from ...core.identity.documents import IdentityError
from ...core.parsing.utils import parse_bool
from ...core.redaction.rules import redact_validation_context
from ...core.spanish_postcode import is_spanish_postcode
from ...core.type_guards import is_object_list_or_tuple
from ...domain.calculations.registry.tax_id_runtime import validate_runtime_identity
from .errors import WizardValidationError
from .imputation_election import YEAR_QUESTION_ID
from .models import WizardQuestion, WizardWidget

if TYPE_CHECKING:
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource

_TAX_ID_QUESTION_IDS: frozenset[str] = frozenset({"tax-id", "spouse-tax-id"})

POSTCODE_QUESTION_IDS: frozenset[str] = frozenset({"address-postcode"})
"""Question ids whose answer must be a Spanish 5-digit postcode."""

_YEAR_QUESTION_IDS: frozenset[str] = frozenset({YEAR_QUESTION_ID})
"""Question ids whose answer must be a four-digit ejercicio."""

WIZARD_VALIDATION_REASON_CODES: Final[tuple[str, ...]] = (
    "blank_text",
    "select_unknown",
    "invalid_tax_id",
    "invalid_postcode",
    "invalid_year",
    "blank_secret",
    "invalid_confirm",
    "select_without_choices",
    "checkbox_without_choices",
    "checkbox_required",
    "checkbox_unknown",
    "blank_path",
    "blank_integer",
    "invalid_integer",
)
"""Complete finite vocabulary emitted by the widget validation failures."""


def _fail(question: WizardQuestion, reason: str, **context: object) -> WizardValidationError:
    """Build a translated :class:`WizardValidationError` for ``question``.

    ``question.prompt`` carries a translation *key*
    (``wizard.setup.profile.tax-id.prompt``), not a resolved label.
    The operator-facing error string interpolates ``prompt_key``, so
    the key path must be resolved through :func:`tr` first — otherwise
    the internal key leaks verbatim into the refusal message
    (``Invalid NIF/NIE/CIF for wizard.setup.profile.tax-id.prompt``).
    The raw key path is intentionally not carried in the context; the
    operator-facing surface only needs the resolved field label.
    """
    if reason not in WIZARD_VALIDATION_REASON_CODES:
        raise ValueError(f"unknown wizard validation reason {reason!r}")
    message_key = f"wizard.errors.{reason}"
    field_label = tr(str(question.prompt))
    render_context: dict[str, object] = {
        "prompt_key": field_label,
        "question_id": question.id,
        "flag": f"--{question.id}",
    }
    render_context.update(context)
    # A sequence interpolated straight into prose renders as its Python repr
    # (``['a', 'b']``), which is not a sentence in any of the locales and is
    # not what the operator retypes. Vocabularies are rendered as prose here,
    # once, rather than at each call site.
    choices = render_context.get("choices")
    if is_object_list_or_tuple(choices):
        render_context["choices"] = ", ".join(str(choice) for choice in choices)
    error_context = redact_validation_context(render_context)
    translated = tr(message_key, **render_context)
    return WizardValidationError(message_key, context=error_context, translated_message=translated)


def _validate_required_text(value: str, question: WizardQuestion) -> None:
    """Reject a blank text answer when the descriptor requires one."""
    if not value and question.required and question.visible_when is None:
        raise _fail(question, "blank_text")


def _validate_text_choice(value: str, raw: str, question: WizardQuestion) -> None:
    """Reject a non-blank text answer outside its declared choices."""
    if not value or not question.choices:
        return
    allowed = {choice.value for choice in question.choices}
    if value not in allowed:
        raise _fail(question, "select_unknown", raw=raw, choices=sorted(allowed))


def _validate_text_tax_id(value: str, raw: str, question: WizardQuestion, *, authority: GovernedFactSource) -> None:
    """Apply the canonical identity validator to tax-id text questions."""
    if not value or question.id not in _TAX_ID_QUESTION_IDS:
        return
    try:
        validate_runtime_identity(value, authority=authority)
    except IdentityError as exc:
        raise _fail(
            question,
            "invalid_tax_id",
            raw=raw,
            detail=resolve_error_message(exc),
        ) from exc


def _validate_text_postcode(value: str, raw: str, question: WizardQuestion) -> None:
    """Apply the canonical Spanish postcode validator when required."""
    if value and question.id in POSTCODE_QUESTION_IDS and not is_spanish_postcode(value):
        raise _fail(question, "invalid_postcode", raw=raw)


def _validate_text_year(value: str, raw: str, question: WizardQuestion) -> None:
    """Require a four-digit ejercicio; the digits stay text so no leading zero is lost."""
    if not value or question.id not in _YEAR_QUESTION_IDS:
        return
    if len(value) != YEAR_DIGITS or not (value.isascii() and value.isdigit()) or not is_four_digit_year(int(value)):
        raise _fail(question, "invalid_year", raw=raw)


def validate_text(raw: str, question: WizardQuestion, *, authority: GovernedFactSource) -> str:
    """Return the trimmed text answer; reject blank required strings.

    Tax-id-shaped questions additionally route through the Spanish
    NIF / NIE / CIF checksum validator from
    :mod:`cadrumo.core.identity`. Malformed values raise
    :class:`WizardValidationError` carrying
    ``wizard.errors.invalid_tax_id``. The validator's resolved,
    localised diagnostic — which names the correct check letter or
    the expected document shape — is interpolated as ``detail`` so
    the operator sees an actionable one-step fix rather than an
    opaque refusal.

    The ``address-postcode`` question additionally enforces the
    Spanish 5-digit postcode format (province code 01-52 followed by
    three digits). The answer stays a string throughout so leading
    zeros are preserved; it is never int-coerced.
    """
    value = raw.strip()
    _validate_required_text(value, question)
    _validate_text_choice(value, raw, question)
    _validate_text_tax_id(value, raw, question, authority=authority)
    _validate_text_postcode(value, raw, question)
    _validate_text_year(value, raw, question)
    return value


def validate_secret(raw: str, question: WizardQuestion) -> str:
    """Return the raw secret answer unchanged; reject blank required strings."""
    if not raw and question.required and question.visible_when is None:
        raise _fail(question, "blank_secret")
    return raw


def validate_confirm(raw: str, question: WizardQuestion) -> str:
    """Canonicalise a boolean answer to ``"true"`` / ``"false"``.

    Blank-answer policy mirrors :func:`validate_select`: a blank token
    is accepted for an optional question or for a conditionally-gated
    question (one that declares ``visible_when``) and returns the
    empty canonical, representing the undeclared three-state. The
    persistence layer drops blank values, so an optional CONFIRM that
    the operator never positively declared persists nothing and the
    typed projection reloads as ``None`` rather than collapsing onto
    declared-``False``. A blank answer fails only for an
    unconditionally-required CONFIRM.

    The accepted vocabulary is the canonical one rather than a set held
    here. The two sets this replaces were a fourth hand-rolled boolean
    dialect, and the only one an operator typed into directly -- every
    other divergent coercion read a value some earlier layer had already
    written. They carried no Spanish at all, so a taxpayer answering
    ``sí`` to a confirm question in a Spanish tax application was refused
    outright: not a wrong answer recorded silently, but a correct answer
    the application would not take.
    """
    token = raw.strip().lower()
    if not token:
        if question.required and question.visible_when is None:
            raise _fail(question, "invalid_confirm", raw=raw)
        return ""
    parsed = parse_bool(token)
    if parsed is not None:
        return "true" if parsed else "false"
    raise _fail(question, "invalid_confirm", raw=raw)


def validate_select(raw: str, question: WizardQuestion) -> str:
    """Reject any answer that is not declared in the question's choices.

    Blank-answer policy is keyed on the *static* descriptor, because
    the validator is handed only the question and the raw answer — the
    runner's evaluated ``visible_when`` verdict is not threaded into
    this call. A blank answer fails only for an *unconditionally*
    required question (``required`` and no ``visible_when``). A blank
    answer is accepted for an optional question, and for a
    conditionally-gated question (one that declares a ``visible_when``)
    regardless of its ``required`` flag — a gated question represents
    an undeclared closed-set fact when left blank. Any non-blank answer
    must match a declared choice.
    """
    if not question.choices:
        raise _fail(question, "select_without_choices")
    value = raw.strip()
    if not value:
        if question.required and question.visible_when is None:
            raise _fail(question, "select_unknown", raw=raw, choices=sorted({c.value for c in question.choices}))
        return value
    allowed = {choice.value for choice in question.choices}
    if value not in allowed:
        raise _fail(question, "select_unknown", raw=raw, choices=sorted(allowed))
    return value


def validate_checkbox(raw: str, question: WizardQuestion) -> str:
    """Validate a comma-separated list of choice tokens against the choices.

    Blank-answer policy matches :func:`validate_select`: an empty token
    set fails only for an *unconditionally* required question
    (``required`` and no ``visible_when``). An empty set is accepted
    for an optional question, and for a conditionally-gated question
    (one that declares a ``visible_when``) regardless of its
    ``required`` flag, because the runner's evaluated visibility is not
    threaded into this validator. Every supplied token must match a
    declared choice; the canonical form is the sorted token set.
    """
    if not question.choices:
        raise _fail(question, "checkbox_without_choices")
    allowed = {choice.value for choice in question.choices}
    tokens = [item.strip() for item in raw.split(",") if item.strip()]
    if question.required and question.visible_when is None and not tokens:
        raise _fail(question, "checkbox_required")
    for token in tokens:
        if token not in allowed:
            raise _fail(question, "checkbox_unknown", raw=token, choices=sorted(allowed))
    return ",".join(sorted(tokens))


def validate_path(raw: str, question: WizardQuestion) -> str:
    """Return the canonical filesystem string; reject blank required paths."""
    value = raw.strip()
    if not value:
        if question.required and question.visible_when is None:
            raise _fail(question, "blank_path")
        return value
    path = Path(value).expanduser()
    return str(path)


def validate_integer(raw: str, question: WizardQuestion) -> str:
    """Parse the answer as an integer and re-emit the canonical decimal form."""
    text = raw.strip()
    if not text:
        if question.required and question.visible_when is None:
            raise _fail(question, "blank_integer")
        return text
    try:
        parsed = int(text)
    except ValueError as exc:
        raise _fail(question, "invalid_integer", raw=raw) from exc
    return str(parsed)


_VALIDATORS = {
    WizardWidget.SECRET: validate_secret,
    WizardWidget.CONFIRM: validate_confirm,
    WizardWidget.SELECT: validate_select,
    WizardWidget.CHECKBOX: validate_checkbox,
    WizardWidget.PATH: validate_path,
    WizardWidget.INTEGER: validate_integer,
}


def validate_widget_answer(question: WizardQuestion, raw: str, *, authority: GovernedFactSource) -> str:
    """Dispatch ``question.widget`` onto its widget-specific validator.

    A text answer reads the identifier format from ``authority``; the other
    widgets read no governed fact.
    """
    if question.widget is WizardWidget.TEXT:
        return validate_text(raw, question, authority=authority)
    validator = _VALIDATORS[question.widget]
    return validator(raw, question)


__all__ = [
    "WIZARD_VALIDATION_REASON_CODES",
    "validate_checkbox",
    "validate_confirm",
    "validate_integer",
    "validate_path",
    "validate_secret",
    "validate_select",
    "validate_text",
    "validate_widget_answer",
]
