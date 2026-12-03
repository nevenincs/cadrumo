"""Deterministic grounding of statement movements a reader proposed.

A reader proposes the movements it believes a statement page prints. This
module decides which of them ARE printed, and it decides with no model in the
loop: every rule below is a comparison against the page's own text or an exact
sum over printed amounts.

**Anchoring.** A movement is accepted only when its printed booked date and its
printed amount appear together on one line of the page, and each line backs at
most one movement. The amount is the one the line prints: a proposal that
reformatted it is matched by its digits, and the line's printed form is what
gets parsed. Summary blocks and headings print an amount without a movement
date beside it; an invented movement prints nothing at all. Both are dropped
and reported, never imported. A dated line printing only a balance among lines
that print running balances is a balance line, kept as the opening or closing
balance rather than as a movement.

**Direction.** A printed sign decides which way money moved. For an amount
printed without one, as in separate debit and credit columns, the running
balances decide: the balance before plus or minus the amount must give the
line's balance. Only when no balance proves it does the reader's direction
apply, and then only when the printed balances confirm the movement: a
direction resting on the reader alone refuses the statement. A reader
direction that disagrees with a printed sign is reported and ignored: the date
and amount were anchored to the printed line, and the sign printed on that
line is the fact.

**Closure.** Every printed balance is checked against the one before it -- the
opening balance, a running balance, the closing balance -- across every
movement between them, whichever order the statement lists them in. A movement
inside an agreeing span is confirmed. A contradiction means a movement is
missing, invented or misread, so the statement is refused whole rather than
imported short.

**Coverage.** A line printing a complete date and a non-zero amount that no
accepted movement or balance accounts for may be a movement the reader missed.
Unless the balances chain from the printed opening balance to the printed
closing balance, which proves nothing is missing, such a line refuses the
statement.

Every value that reaches a movement is parsed by the shared provider parsers
from its printed form. No warning produced here quotes a printed value: a
warning names the page and the position of the proposal it concerns.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum

from .....application.ledger.import_ports import (
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
)
from .....application.ledger.invoice_label_vocabulary import CURRENCY_CODES
from .....application.ledger.statement_reading import (
    ProposedDirection,
    ProposedStatementMovement,
    ProposedStatementPage,
)
from .....core.decimal.grammar import DecimalSeparatorValue
from .....core.parsing.codes import IsoCurrencyCode
from .base import (
    FinancialProviderError,
    infer_day_first,
    infer_decimal_separator,
    parse_date_value,
    parse_statement_amount,
)

__all__ = [
    "GroundedMovement",
    "GroundedStatement",
    "ReconciliationOutcome",
    "StatementPageText",
    "line_finding",
]

#: A word for the description check: a run of letters or digits.
_WORD_RE = re.compile(r"\w+", re.UNICODE)

#: Words shorter than this carry no evidence a reader could invent.
_MIN_CHECKED_WORD_LENGTH = 2

#: Currency symbols a statement may print instead of an ISO code. Only symbols
#: that name exactly one currency are listed; ``$`` names several.
_UNAMBIGUOUS_CURRENCY_SYMBOLS: Mapping[str, str] = {"€": "EUR", "£": "GBP"}

#: An amount printed with cents: an optional sign or accounting brackets, digit
#: groups and a two-digit decimal part. Requiring cents keeps reference numbers,
#: years and account numbers out; dates are masked before this runs.
_AMOUNT_TOKEN_RE = re.compile(
    r"(?<![\w.,])[+\-\u2212]?\(?(?:\d{1,3}(?:[.,\u00a0\u202f]\d{3})+|\d+)[.,]\d{2}\)?-?(?![.,]?\d)"
)

#: A currency code or symbol written as its own word, at most one space after an amount.
_CURRENCY_AFTER_RE = re.compile(r"^ ?([A-Z]{3}|[€£])(?![A-Za-z])")

#: The same immediately before an amount.
_CURRENCY_BEFORE_RE = re.compile(r"(?:^|[^A-Za-z])([A-Z]{3}|[€£]) ?$")

#: A numeric date, masked out of a line before its amounts are read.
_DATE_SPAN_RE = re.compile(r"(?<!\d)\d{1,4}[./-]\d{1,2}[./-]\d{2,4}(?!\d)")

#: A date printed with its month as a name, found within a line; the shared
#: date parser decides whether the word is a month.
_NAMED_MONTH_DATE_SPAN_RE = re.compile(
    r"(?<!\d)\d{1,2}\.?[\s./-]+(?:de\s+|d'\s*)?[^\W\d_]{3,}\.?[\s./-]+(?:de\s+)?\d{4}(?!\d)"
)

#: A percent sign after an amount-shaped number: a rate, not money.
_PERCENT_AFTER_RE = re.compile(r"^ ?%")

#: No movement confirmed by a printed balance check.
_NONE_CONFIRMED = frozenset[int]()


class ReconciliationOutcome(StrEnum):
    """What the printed balances said about the accepted movements."""

    RECONCILED = "reconciled"
    """Every printed balance check that could run agreed exactly."""

    CONTRADICTED = "contradicted"
    """A printed balance disagrees with the accepted movements."""

    NOT_CHECKABLE = "not_checkable"
    """The statement prints no balance the movements could be checked against."""


@dataclass(frozen=True, slots=True)
class StatementPageText:
    """One transcribed page and what a reader proposed for it.

    Attributes:
        page_number: One-based page position in the source document.
        text: The page transcription. FINANCIAL: held in memory only.
        proposal: The reader's proposal for this page.
        transcribed_by: Name of the reader that produced ``text``.
    """

    page_number: int
    text: str
    proposal: ProposedStatementPage
    transcribed_by: str


@dataclass(frozen=True, slots=True)
class GroundedMovement:
    """One movement anchored to a printed line and parsed from its printed forms.

    Attributes:
        page_number: Page the anchoring line is printed on.
        line_number: One-based position of the anchoring line among the page's
            non-blank lines.
        booked_date: Parsed booking date.
        value_date: Parsed value date, when printed.
        signed_amount: Signed amount; negative for money leaving the account.
        currency: ISO 4217 code.
        description: Printed movement text.
        counterparty: Printed counterparty, when the reader named one the page prints.
        balance: Running balance printed on the anchoring line, if any.
        direction_source: ``printed_sign``, ``running_balance`` or ``reader``.
        printed: The printed forms the movement was parsed from, for audit.
        confirmed: Whether a printed balance check spans this movement and agrees.
    """

    page_number: int
    line_number: int
    booked_date: date
    value_date: date | None
    signed_amount: Decimal
    currency: IsoCurrencyCode
    description: str
    counterparty: str | None
    balance: Decimal | None
    direction_source: str
    printed: Mapping[str, str]
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class GroundedStatement:
    """The accepted movements of a statement and everything that was not accepted.

    Attributes:
        movements: Accepted movements in document order.
        warnings: One entry per dropped proposal or noteworthy inference.
        refusals: Statement-level reasons the statement cannot be imported.
        reconciliation: The outcome of the printed-balance checks.
        row_findings: Every printed line a proposal or check could not make a
            movement of, by page and line, with its field and problem; no value
            is quoted. They name the lines a refused statement is refused over.
        statement_problems: The typed form of each refusal that concerns the
            statement as a whole rather than one line.
    """

    movements: tuple[GroundedMovement, ...]
    warnings: tuple[str, ...]
    refusals: tuple[str, ...]
    reconciliation: ReconciliationOutcome
    row_findings: tuple[LedgerImportRowFinding, ...] = ()
    statement_problems: tuple[LedgerImportStatementProblem, ...] = ()

    @property
    def importable(self) -> bool:
        """Whether at least one movement is accepted and nothing refuses the statement."""
        return bool(self.movements) and not self.refusals


@dataclass(frozen=True, slots=True)
class _Token:
    """One amount printed on a line: its printed form, position and bare digits."""

    text: str
    start: int
    digits: str


@dataclass(frozen=True, slots=True)
class _Anchored:
    """A proposal anchored to one printed line and to the amount printed on it."""

    page: StatementPageText
    position: int
    line_index: int
    line: str
    tokens: tuple[_Token, ...]
    amount: _Token
    movement: ProposedStatementMovement


@dataclass(frozen=True, slots=True)
class MovementDraft:
    """An anchored movement parsed from its printed forms, direction not yet settled."""

    item: _Anchored
    magnitude: Decimal
    printed_sign: int | None
    balance: Decimal | None
    balance_text: str | None
    booked_date: date
    value_date: date | None
    value_text: str | None
    currency: IsoCurrencyCode


def _present(value: str | None) -> str | None:
    """Return ``value`` unless it is absent or blank."""
    return value if value is not None and value.strip() else None


def _compact(text: str) -> str:
    """Remove every whitespace character, so spacing differences do not matter."""
    return "".join(text.split())


def _digits(text: str) -> str:
    """Return the bare digits of a printed amount, separators and marks removed."""
    return "".join(char for char in text if char.isdigit())


def _words(text: str) -> set[str]:
    """Return the casefolded evidence-bearing words of ``text``."""
    return {word.casefold() for word in _WORD_RE.findall(text) if len(word) >= _MIN_CHECKED_WORD_LENGTH}


def _page_lines(text: str) -> tuple[str, ...]:
    """Return the page's non-blank lines, stripped."""
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def _amount_tokens(line: str) -> tuple[_Token, ...]:
    """Return every amount the line prints with cents, dates and percentages left out."""
    masked = _DATE_SPAN_RE.sub(lambda match: " " * len(match.group(0)), line)
    return tuple(
        _Token(text=match.group(0), start=match.start(), digits=_digits(match.group(0)))
        for match in _AMOUNT_TOKEN_RE.finditer(masked)
        if _PERCENT_AFTER_RE.match(masked[match.end() :]) is None
    )


def _token_sign(token: _Token) -> int | None:
    """Return the sign printed with an amount, or ``None`` when it prints none."""
    text = token.text.replace("\u2212", "-").strip()
    if text.startswith("-") or text.endswith("-") or (text.startswith("(") and text.endswith(")")):
        return -1
    if text.startswith("+"):
        return 1
    return None


def _label(page: StatementPageText, position: int) -> str:
    """Name a proposal without quoting any of its values."""
    return f"page {page.page_number} movement {position}"


def line_finding(
    page_number: int,
    line_index: int,
    field: LedgerImportRowField | None,
    problem: LedgerImportRowProblem,
) -> LedgerImportRowFinding:
    """Name one printed line by page and one-based line, with the field and why, quoting no value."""
    return LedgerImportRowFinding(page=page_number, row=line_index + 1, field=field, problem=problem)


def _amount_on_line(line: str, tokens: tuple[_Token, ...], printed: str) -> _Token | None:
    """Find the printed amount a proposal names on one line.

    The line's own printed form is the authority. A proposal that copied the
    form exactly, or that reformatted it (``5000,00`` for ``5.000,00``), is
    matched by its digits to the amount the line prints, and that printed form
    is what the movement is parsed from. An amount printed without cents is
    matched only by its exact printed form.
    """
    stripped = printed.strip()
    exact = next((token for token in tokens if token.text.strip() == stripped), None)
    if exact is not None:
        return exact
    digits = _digits(printed)
    if digits:
        by_digits = next((token for token in tokens if token.digits == digits), None)
        if by_digits is not None:
            return by_digits
    compact = _compact(stripped)
    if compact and compact in _compact(line):
        return _Token(text=stripped, start=line.find(stripped), digits=digits)
    return None


def _find_unclaimed_anchor(
    lines: Sequence[str],
    compact_lines: Sequence[str],
    line_tokens: Sequence[tuple[_Token, ...]],
    claimed: set[int],
    booked: str,
    printed_amount: str,
) -> tuple[int, _Token] | None:
    """Choose the first unclaimed line carrying the proposal's printed date and amount."""
    for index, line in enumerate(lines):
        if index in claimed or booked not in compact_lines[index]:
            continue
        token = _amount_on_line(line, line_tokens[index], printed_amount)
        if token is not None:
            return index, token
    return None


def anchor_statement_page(page: StatementPageText, warnings: list[str]) -> list[_Anchored]:
    """Anchor each proposal of one page to an unclaimed line printing its date and amount.

    A proposal that anchors to no line names no printed line, so it is a warning
    only: a movement it misread that the page prints is named by the coverage
    check, and one that moves money is caught by the balances.
    """
    if not page.proposal.reply_usable:
        warnings.append(f"page {page.page_number}: the reader's reply could not be used")
    lines = _page_lines(page.text)
    compact_lines = tuple(_compact(line) for line in lines)
    line_tokens = tuple(_amount_tokens(line) for line in lines)
    claimed: set[int] = set()
    anchored: list[_Anchored] = []
    for position, movement in enumerate(page.proposal.movements, start=1):
        label = _label(page, position)
        printed_amount = _present(movement.amount)
        printed_booked = _present(movement.booked_date)
        if printed_amount is None or printed_booked is None:
            warnings.append(f"{label}: no printed date or amount was proposed; dropped")
            continue
        booked = _compact(printed_booked)
        found = _find_unclaimed_anchor(lines, compact_lines, line_tokens, claimed, booked, printed_amount)
        if found is None:
            warnings.append(f"{label}: its date and amount are not printed together on one line; dropped")
            continue
        index, token = found
        claimed.add(index)
        anchored.append(_Anchored(page, position, index, lines[index], line_tokens[index], token, movement))
    return anchored


def statement_day_first(anchored: Sequence[_Anchored]) -> bool | None:
    """Infer the statement's day order from its printed dates, or ``None`` on conflict."""
    return infer_day_first(
        printed
        for item in anchored
        for printed in (item.movement.booked_date, item.movement.value_date)
        if printed is not None
    )


def statement_decimal_separator(anchored: Sequence[_Anchored], warnings: list[str]) -> DecimalSeparatorValue | None:
    """Infer the statement's decimal convention from every amount its anchored lines print."""
    separator, mixed = infer_decimal_separator(token.text for item in anchored for token in (item.amount, *item.tokens))
    if mixed:
        warnings.append(f"amounts print both decimal conventions; reading them as {separator!r}-decimal")
    return separator


def _parse_signed(printed: str, separator: DecimalSeparatorValue | None) -> Decimal | None:
    """Parse one printed amount, or ``None`` when it is unreadable or its separator stays ambiguous."""
    try:
        return parse_statement_amount(printed, decimal_separator=separator)
    except FinancialProviderError:
        return None


def resolve_statement_currency(candidate: str | None, page_text: str) -> str | None:
    """Return an ISO code for a printed currency mark the page actually prints."""
    if candidate is None or not candidate.strip():
        return None
    mark = candidate.strip()
    code = _UNAMBIGUOUS_CURRENCY_SYMBOLS.get(mark, mark.upper())
    if code not in CURRENCY_CODES or (mark not in page_text and code not in page_text):
        return None
    return code


def currency_beside_amount(line: str, token: _Token) -> str | None:
    """Return the currency printed immediately beside an amount, if any.

    Only a mark touching the amount, or one space from it, counts. A code
    elsewhere on the line -- a ``BIC`` label, an account name -- says nothing
    about this amount.
    """
    if token.start < 0:
        return None
    following = _CURRENCY_AFTER_RE.match(line[token.start + len(token.text) :])
    preceding = _CURRENCY_BEFORE_RE.search(line[: token.start])
    for match in (following, preceding):
        if match is None:
            continue
        mark = str(match.group(1))
        code = _UNAMBIGUOUS_CURRENCY_SYMBOLS.get(mark, mark)
        if code in CURRENCY_CODES:
            return code
    return None


def _grounded_text(candidate: str | None, page_words: set[str]) -> str | None:
    """Return ``candidate`` when every evidence-bearing word of it is printed on the page."""
    if candidate is None:
        return None
    collapsed = " ".join(candidate.split())
    if not collapsed or not _words(collapsed) <= page_words:
        return None
    return collapsed


def _line_remainder(line: str, printed: Sequence[str | None]) -> str:
    """Return the anchoring line with its date, amount and balance forms removed."""
    remainder = line
    for value in printed:
        present = _present(value)
        if present is not None:
            remainder = remainder.replace(present.strip(), " ")
    collapsed = " ".join(remainder.split())
    return collapsed or line


@dataclass(frozen=True, slots=True)
class StatementConventions:
    """Statement-wide readings every movement is parsed under."""

    day_first: bool
    separator: DecimalSeparatorValue | None
    page_currency: Mapping[int, str | None]
    default_currency: str


def _line_balance(item: _Anchored, separator: DecimalSeparatorValue | None) -> tuple[Decimal | None, str | None]:
    """Return the running balance the anchoring line prints after the movement's amount.

    The balance the reader proposed is used when the line prints it after the
    amount; otherwise the last amount printed after the movement's amount is
    the line's running balance. A line printing nothing after the amount has
    none.
    """
    after = tuple(token for token in item.tokens if token.start > item.amount.start)
    if not after:
        return None, None
    proposed = _present(item.movement.balance)
    chosen = next((token for token in after if proposed is not None and token.digits == _digits(proposed)), after[-1])
    value = _parse_signed(chosen.text, separator)
    return (value, chosen.text) if value is not None else (None, None)


def _direction_disagrees(movement: ProposedStatementMovement, sign: int | None) -> bool:
    """Use the printed sign when an explicitly proposed direction contradicts it."""
    return (
        sign is not None
        and movement.direction is not None
        and (movement.direction is ProposedDirection.OUT) != (sign < 0)
    )


def _draft_value_date(item: _Anchored, conventions: StatementConventions) -> tuple[date | None, str | None]:
    """Admit a proposed value date only when the page prints its complete parseable token."""
    value_text = _present(item.movement.value_date)
    value_date: date | None = None
    if value_text is not None and _compact(value_text) in _compact(item.page.text):
        try:
            value_date = parse_date_value(value_text, day_first=conventions.day_first, label="value date")
        except FinancialProviderError:
            value_text = None
    else:
        value_text = None
    return value_date, value_text


def draft_anchored_movement(
    item: _Anchored,
    conventions: StatementConventions,
    warnings: list[str],
    findings: list[LedgerImportRowFinding],
) -> MovementDraft | None:
    """Parse one anchored proposal's printed forms, or report why it cannot be a movement."""
    label = _label(item.page, item.position)
    movement = item.movement
    page_number = item.page.page_number
    amount = _parse_signed(item.amount.text, conventions.separator)
    if amount is None:
        warnings.append(f"{label}: the printed amount is not a readable amount; dropped")
        findings.append(
            line_finding(page_number, item.line_index, LedgerImportRowField.AMOUNT, LedgerImportRowProblem.UNREADABLE)
        )
        return None
    if amount == 0:
        warnings.append(f"{label}: the printed amount is zero; dropped")
        findings.append(
            line_finding(page_number, item.line_index, LedgerImportRowField.AMOUNT, LedgerImportRowProblem.ZERO_AMOUNT)
        )
        return None
    sign = -1 if amount < 0 else _token_sign(item.amount)
    if _direction_disagrees(movement, sign):
        warnings.append(f"{label}: the reader's direction disagrees with the printed sign; the printed sign is used")
    try:
        booked_date = parse_date_value(movement.booked_date or "", day_first=conventions.day_first, label="booked date")
    except FinancialProviderError:
        warnings.append(f"{label}: the printed booked date is not a complete date; dropped")
        findings.append(
            line_finding(
                page_number, item.line_index, LedgerImportRowField.BOOKED_DATE, LedgerImportRowProblem.UNREADABLE
            )
        )
        return None
    value_date, value_text = _draft_value_date(item, conventions)
    balance, balance_text = _line_balance(item, conventions.separator)
    currency = (
        currency_beside_amount(item.line, item.amount)
        or conventions.page_currency.get(item.page.page_number)
        or conventions.default_currency
    )
    return MovementDraft(
        item=item,
        magnitude=abs(amount),
        printed_sign=sign,
        balance=balance,
        balance_text=balance_text,
        booked_date=booked_date,
        value_date=value_date,
        value_text=value_text,
        currency=currency,
    )


@dataclass(frozen=True, slots=True)
class PrintedBalances:
    """Opening and closing balances read off dated balance lines, before any reader claim.

    Attributes:
        opening: The balance brought in, when a dated balance line prints it.
        closing: The balance carried on, when a dated balance line prints it.
        lines: Every dated balance line, as page number and line index.
        values: The value each of those lines prints.
    """

    opening: Decimal | None
    closing: Decimal | None
    lines: frozenset[tuple[int, int]]
    values: frozenset[Decimal]


def _signed_value(draft: MovementDraft) -> Decimal:
    """Return the draft's printed value, signed only where the line prints a sign."""
    return -draft.magnitude if draft.printed_sign == -1 else draft.magnitude


def _balance_line_role(index: int, drafts: Sequence[MovementDraft]) -> str | None:
    """Classify a dated line that prints only a balance among lines that print one.

    A ``brought forward`` or ``carried forward`` line prints a date and one
    amount, which is the running balance itself rather than a movement. It is
    recognised arithmetically: next to a movement line printing a running
    balance, its value either equals that balance (the balance carried on) or
    is the balance before that movement (the balance brought in).
    """
    draft = drafts[index]
    if draft.balance is not None:
        return None
    value = _signed_value(draft)
    for neighbour_index in (index - 1, index + 1):
        if not 0 <= neighbour_index < len(drafts):
            continue
        neighbour = drafts[neighbour_index]
        if neighbour.balance is None:
            continue
        signs = (neighbour.printed_sign,) if neighbour.printed_sign is not None else (1, -1)
        if any(value + sign * neighbour.magnitude == neighbour.balance for sign in signs):
            return "opening"
        if value == neighbour.balance:
            return "closing"
    return None


def separate_balance_lines(
    drafts: Sequence[MovementDraft], warnings: list[str]
) -> tuple[list[MovementDraft], PrintedBalances]:
    """Drop dated balance lines from the movements and keep their values as printed balances."""
    movements: list[MovementDraft] = []
    opening: Decimal | None = None
    closing: Decimal | None = None
    lines: set[tuple[int, int]] = set()
    values: set[Decimal] = set()
    for index, draft in enumerate(drafts):
        role = _balance_line_role(index, drafts)
        if role is None:
            movements.append(draft)
            continue
        warnings.append(f"{_label(draft.item.page, draft.item.position)}: prints a balance, not a movement; dropped")
        lines.add((draft.item.page.page_number, draft.item.line_index))
        values.add(_signed_value(draft))
        if role == "opening" and opening is None:
            opening = _signed_value(draft)
        elif role == "closing":
            closing = _signed_value(draft)
    return movements, PrintedBalances(
        opening=opening, closing=closing, lines=frozenset(lines), values=frozenset(values)
    )


def _balance_sign(index: int, movements: Sequence[MovementDraft], opening: Decimal | None) -> int | None:
    """Return the direction the running balances prove for an unsigned amount, if they prove one.

    The balance printed before this movement -- the previous line's in an
    oldest-first statement, the next line's in a newest-first one, the opening
    balance at either end -- plus or minus the amount must give this line's
    balance. Exactly one of the two can hold for a non-zero amount.
    """
    draft = movements[index]
    if draft.balance is None:
        return None
    previous = movements[index - 1].balance if index > 0 else opening
    following = movements[index + 1].balance if index + 1 < len(movements) else opening
    for before in (previous, following):
        if before is None:
            continue
        if before + draft.magnitude == draft.balance:
            return 1
        if before - draft.magnitude == draft.balance:
            return -1
    return None


def settle_statement_drafts(
    movements: Sequence[MovementDraft],
    opening: Decimal | None,
    warnings: list[str],
    findings: list[LedgerImportRowFinding],
) -> list[tuple[MovementDraft, Decimal, str]]:
    """Give every movement its signed amount: printed sign, then running balance, then reader."""
    settled: list[tuple[MovementDraft, Decimal, str]] = []
    for index, draft in enumerate(movements):
        if draft.printed_sign is not None:
            settled.append((draft, draft.magnitude * draft.printed_sign, "printed_sign"))
            continue
        proven = _balance_sign(index, movements, opening)
        if proven is not None:
            settled.append((draft, draft.magnitude * proven, "running_balance"))
            continue
        proposed = draft.item.movement.direction
        if proposed is None:
            warnings.append(
                f"{_label(draft.item.page, draft.item.position)}: the amount prints no sign, no running balance "
                "proves its direction and no direction was proposed; dropped",
            )
            findings.append(
                line_finding(
                    draft.item.page.page_number,
                    draft.item.line_index,
                    LedgerImportRowField.DIRECTION,
                    LedgerImportRowProblem.MISSING,
                )
            )
            continue
        settled.append((draft, draft.magnitude if proposed is ProposedDirection.IN else -draft.magnitude, "reader"))
    return settled


def grounded_movement(draft: MovementDraft, signed_amount: Decimal, direction_source: str) -> GroundedMovement:
    """Build the accepted movement and the printed forms it was parsed from."""
    item = draft.item
    movement = item.movement
    page_words = _words(item.page.text)
    description = _grounded_text(movement.description, page_words) or _line_remainder(
        item.line,
        (movement.booked_date, item.amount.text, draft.value_text, draft.balance_text),
    )
    printed = {
        "page_number": str(item.page.page_number),
        "line_number": str(item.line_index + 1),
        "booked_date_printed": movement.booked_date or "",
        "amount_printed": item.amount.text,
        "value_date_printed": draft.value_text or "",
        "balance_printed": draft.balance_text or "",
        "direction_source": direction_source,
        "transcribed_by": item.page.transcribed_by,
    }
    return GroundedMovement(
        page_number=item.page.page_number,
        line_number=item.line_index + 1,
        booked_date=draft.booked_date,
        value_date=draft.value_date,
        signed_amount=signed_amount,
        currency=draft.currency,
        description=description,
        counterparty=_grounded_text(movement.counterparty, page_words),
        balance=draft.balance,
        direction_source=direction_source,
        printed=printed,
    )


def proposed_statement_balance(
    pages: Sequence[StatementPageText],
    separator: DecimalSeparatorValue | None,
    *,
    opening: bool,
) -> Decimal | None:
    """Return the first opening or last closing balance a reader proposed that its page prints."""
    ordered = pages if opening else tuple(reversed(pages))
    for page in ordered:
        printed = _present(page.proposal.opening_balance if opening else page.proposal.closing_balance)
        if printed is None:
            continue
        value = _printed_balance_value(printed, page, separator)
        if value is not None:
            return value
    return None


def _printed_balance_value(
    printed: str,
    page: StatementPageText,
    separator: DecimalSeparatorValue | None,
) -> Decimal | None:
    """Read a balance the reader named from the amount the page prints for it.

    A reader may copy the amount, the amount with its label, or only the label.
    Whatever it copied must be printed on the page. Its one amount is read; a
    copy naming only a label is read from the one amount printed on the one line
    carrying that label. Anything less definite is no balance.
    """
    compact = _compact(printed)
    if not compact or compact not in _compact(page.text):
        return None
    tokens = _amount_tokens(printed)
    if tokens:
        return _parse_signed(tokens[0].text, separator) if len(tokens) == 1 else None
    carrying = [line for line in _page_lines(page.text) if compact in _compact(line)]
    if len(carrying) != 1:
        return None
    line_tokens = _amount_tokens(carrying[0])
    return _parse_signed(line_tokens[0].text, separator) if len(line_tokens) == 1 else None


@dataclass(frozen=True, slots=True)
class _BalanceWalk:
    """The printed balance checks of one listing order.

    Attributes:
        checks: How many printed balances were checked against the one before.
        agreed: Whether every check agreed.
        confirmed: Positions, in the walked order, of the movements an agreeing
            check spans.
        complete: Whether agreeing checks chain from the opening balance to the
            closing balance, so no movement can be missing between them.
    """

    checks: int
    agreed: bool
    confirmed: frozenset[int]
    complete: bool


def _closing_balance_check(
    running: Decimal | None, total: Decimal, closing: Decimal | None, pending: Sequence[int], confirmed: set[int]
) -> tuple[int, bool]:
    """Check the final pending span when both its starting and closing balances are printed."""
    if closing is None or running is None:
        return 0, True
    if running + total == closing:
        confirmed.update(pending)
        return 1, True
    return 1, False


def _walk_balances(
    ordered: Sequence[GroundedMovement], opening: Decimal | None, closing: Decimal | None
) -> _BalanceWalk:
    """Check each printed balance, oldest first, against the balance printed before it.

    The movements between two printed balances must carry the earlier into the
    later exactly. A movement whose line prints no balance is checked inside
    the span that contains it, so a misread line between two balances cannot
    pass unnoticed.
    """
    running = opening
    pending: list[int] = []
    total = Decimal(0)
    confirmed: set[int] = set()
    checks = 0
    agreed = True
    for position, movement in enumerate(ordered):
        pending.append(position)
        total += movement.signed_amount
        if movement.balance is None:
            continue
        if running is not None:
            checks += 1
            if running + total == movement.balance:
                confirmed.update(pending)
            else:
                agreed = False
        running = movement.balance
        pending = []
        total = Decimal(0)
    closing_checks, closing_agreed = _closing_balance_check(running, total, closing, pending, confirmed)
    checks += closing_checks
    agreed = agreed and closing_agreed
    complete = agreed and opening is not None and closing is not None and len(confirmed) == len(ordered)
    return _BalanceWalk(checks=checks, agreed=agreed, confirmed=frozenset(confirmed), complete=complete)


def reconcile_statement(
    movements: Sequence[GroundedMovement],
    opening: Decimal | None,
    closing: Decimal | None,
) -> tuple[ReconciliationOutcome, frozenset[int], bool]:
    """Check the accepted movements against every printed balance, in either listing order.

    A statement may list oldest first or newest first; each order makes a
    different claim about consecutive balances, so the statement reconciles when
    every check agrees under one of them.

    Returns:
        The outcome, the positions of the movements an agreeing check confirms,
        and whether the balances prove that no movement is missing.
    """
    ascending = _walk_balances(movements, opening, closing)
    newest_first = _walk_balances(tuple(reversed(movements)), opening, closing)
    last = len(movements) - 1
    descending = replace(newest_first, confirmed=frozenset(last - position for position in newest_first.confirmed))
    if not ascending.checks:
        return ReconciliationOutcome.NOT_CHECKABLE, _NONE_CONFIRMED, False
    agreeing = [walk for walk in (ascending, descending) if walk.agreed]
    if not agreeing:
        return ReconciliationOutcome.CONTRADICTED, _NONE_CONFIRMED, False
    best = max(agreeing, key=lambda walk: len(walk.confirmed))
    return ReconciliationOutcome.RECONCILED, best.confirmed, best.complete


def _prints_date(line: str, *, day_first: bool) -> bool:
    """Whether the line prints a complete date the shared parser reads."""
    for pattern in (_DATE_SPAN_RE, _NAMED_MONTH_DATE_SPAN_RE):
        for match in pattern.finditer(line):
            try:
                parse_date_value(match.group(0), day_first=day_first, label="date")
            except FinancialProviderError:
                continue
            return True
    return False


def unaccounted_statement_lines(
    pages: Sequence[StatementPageText],
    accounted: frozenset[tuple[int, int]],
    balances: frozenset[Decimal],
    conventions: StatementConventions,
) -> list[tuple[int, int]]:
    """Name every line, by page and zero-based line, that prints a date and a non-zero amount nothing accounts for.

    A line is accounted for when an accepted movement or a dated balance line
    is anchored to it, or when every amount it prints is one of the
    statement's printed balances, as a ``balance on`` line prints.
    """
    found: list[tuple[int, int]] = []
    for page in pages:
        for index, line in enumerate(_page_lines(page.text)):
            if (page.page_number, index) in accounted or not _prints_date(line, day_first=conventions.day_first):
                continue
            values = {
                value
                for token in _amount_tokens(line)
                if (value := _parse_signed(token.text, conventions.separator)) is not None and value != 0
            }
            if values and not values <= balances:
                found.append((page.page_number, index))
    return found
