"""The persona-derived seed frames render from the catalogue and refuse what a persona cannot state."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.contribuyente.descendant_facts import parse_descendiente_flag
from cadrumo.entrypoints.cli.ledger_account_commands import OwnAccountAddSecrets
from cadrumo.tests.persona_types import PersonaDate

from ..persona_profile import SANDBOX_PERSONA_ID, pinned_persona
from ..seed_generator import check_seeds, parse_seed_header, render_seed, render_statement_fixture
from ..seeds import SEED_SUFFIX, load_seed_frames

pytestmark = [pytest.mark.integration, pytest.mark.hex_core, pytest.mark.docs]

_REGION = ":generated: begin\n:generated: end\n"


def test_the_committed_recipes_and_statement_match_their_personas() -> None:
    assert check_seeds() == ()


def test_a_ledger_region_records_every_row_invoice_and_document_of_the_persona() -> None:
    text = f":persona: {SANDBOX_PERSONA_ID}\n:profile: activity-start-date\n:ledger: all\n{_REGION}"
    rendered = render_seed(text, name="probe")
    with pinned_persona(SANDBOX_PERSONA_ID) as (persona, envelope):
        rows = persona.ledger
        documents = persona.documents
        in_date_order = [row.ref for row in sorted(rows, key=lambda row: (row.operation_date(envelope), row.ref))]

    added = [line for line in rendered.splitlines() if " app ledger add " in line]
    linked = [line for line in rendered.splitlines() if " app ledger link " in line]
    attached = [line for line in rendered.splitlines() if " app ledger attach " in line]
    assert [line.rsplit("--idempotency-key ", 1)[1] for line in added] == in_date_order
    assert len(linked) == sum(1 for row in rows if row.invoice_kind is not None)
    assert len(attached) == sum(len(document.attach_to) for document in documents)


def test_the_statement_fixture_carries_each_row_ref_as_its_bank_reference() -> None:
    name, text = render_statement_fixture()
    with pinned_persona(SANDBOX_PERSONA_ID) as (persona, envelope):
        year = persona.fiscal_year.resolve(envelope)
        refs = sorted(row.ref for row in persona.ledger)

    assert name == f"movimientos-{year}-1t.csv"
    assert sorted(line.rsplit(";", 1)[1] for line in text.splitlines()[1:]) == refs


@pytest.mark.parametrize(
    ("directive", "refusal"),
    [
        (":ledger: some", "':ledger:' takes only 'all'"),
        (":carry: 130", "':carry:' records only the Modelo 303"),
        (":household: ascendants", "':household:' states only 'descendants'"),
        (":accounts: refund", "':accounts:' takes only 'all'"),
    ],
)
def test_an_unsupported_directive_value_is_refused(directive: str, refusal: str) -> None:
    text = f":persona: {SANDBOX_PERSONA_ID}\n:profile: activity-start-date\n{directive}\n{_REGION}"
    with pytest.raises(ValueError, match=refusal):
        parse_seed_header(text, name="probe")


def _descendant_add(text: str) -> list[str]:
    lines = [line for line in render_seed(text, name="probe").splitlines() if " descendiente add " in line]
    assert len(lines) == 1
    return shlex.split(lines[0].split(" descendiente add ", 1)[1])


def test_a_household_region_states_each_descendant_as_a_row_the_add_command_parses() -> None:
    arguments = _descendant_add(":persona: asalariada-familia\n:profile: tax-id\n:household: descendants\n" + _REGION)
    with pinned_persona("asalariada-familia") as (persona, envelope):
        births = [dict(member.leaves)["birth_date"] for member in persona.descendants]
        expected_births = [birth.resolve(envelope) for birth in births if isinstance(birth, PersonaDate)]
        nifs = [
            persona.identities.role(member.identity).value
            for member in persona.descendants
            if member.identity is not None
        ]
    with bundled_indexed_authority().operation() as operation:
        parsed = [parse_descendiente_flag(row, authority=operation) for row in arguments[1::2]]

    assert arguments[0::2] == ["--descendiente"] * len(persona.descendants)
    assert [info.birth_date for info in parsed] == expected_births
    assert [info.nif for info in parsed] == nifs


def test_a_household_the_persona_states_empty_is_stated_as_none() -> None:
    text = ":persona: autonomo-fontanero\n:profile: tax-id\n:household: descendants\n" + _REGION
    assert _descendant_add(text) == ["--none"]


def test_filing_a_modelo_the_persona_never_owes_is_refused() -> None:
    text = f":persona: {SANDBOX_PERSONA_ID}\n:profile: activity-start-date\n:file: 349\n{_REGION}"
    with pytest.raises(ValueError, match="files Modelo 303 only"):
        render_seed(text, name="probe")


def test_a_generated_document_is_registered_from_its_fixture_and_attached_to_its_row() -> None:
    text = ":persona: autonomo-fontanero\n:profile: tax-id\n:ledger: all\n" + _REGION
    lines = render_seed(text, name="probe").splitlines()

    added = next(
        index
        for index, line in enumerate(lines)
        if "--idempotency-key persona-autonomo-fontanero-factura-fon-alq-01" in line
    )
    assert " evidence add fixtures/personas/autonomo-fontanero/factura-fon-alq-01.xml " in lines[added]
    assert lines[added + 1] == "@capture factura_fon_alq_01_evidence result.evidence_id"
    assert lines[added + 2] == (
        "@setup aeat app ledger attach {fon_alq_01} --purchase-invoice-evidence-id {factura_fon_alq_01_evidence}"
    )


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        (f":persona: {SANDBOX_PERSONA_ID}\n{_REGION}", "also declares :profile:"),
        (f":persona: {SANDBOX_PERSONA_ID}\n:profile: a\n:profile: b\n{_REGION}", "declared twice"),
        (f":persona: {SANDBOX_PERSONA_ID}\n:profile: a\n:generated: begin\n", "exactly one"),
        (f":persona: \n:profile: a\n{_REGION}", "must each carry a value"),
    ],
)
def test_an_incomplete_header_is_refused(text: str, refusal: str) -> None:
    with pytest.raises(ValueError, match=refusal):
        parse_seed_header(text, name="probe")


def test_an_accounts_region_registers_each_account_through_the_secret_channel_and_designates_it(
    tmp_path: Path,
) -> None:
    text = ":persona: asalariada-familia\n:profile: tax-id\n:accounts: all\n" + _REGION
    rendered = render_seed(text, name="probe")
    with pinned_persona("asalariada-familia") as (persona, _envelope):
        accounts = persona.own_accounts
    (tmp_path / f"probe{SEED_SUFFIX}").write_text(rendered, encoding="utf-8")
    builders, problems = load_seed_frames("probe", seeds_root=tmp_path)

    assert problems == []
    added = [builder for builder in builders if builder.argv[4:7] == ("ledger", "account", "add")]
    designated = [builder for builder in builders if builder.argv[2:5] == ("ledger", "account", "designate")]
    assert [builder.argv[7] for builder in added] == [account.label for account in accounts]
    for builder, account in zip(added, accounts, strict=True):
        assert account.iban not in builder.command_line
        assert builder.argv[builder.argv.index("--currency") + 1] == account.currency
        assert builder.stdin is not None
        iban = OwnAccountAddSecrets.model_validate_json(builder.stdin).iban
        assert iban is not None
        assert iban.get_secret_value() == account.iban
    expected_roles = [
        (designation.role, designation.modelo) for account in accounts for designation in account.designations
    ]
    assert [
        (builder.argv[builder.argv.index("--role") + 1], builder.argv[builder.argv.index("--modelo") + 1])
        for builder in designated
    ] == expected_roles


def test_registering_the_accounts_of_a_persona_that_states_none_is_refused() -> None:
    text = ":persona: sociedad-limitada\n:profile: tax-id\n:accounts: all\n" + _REGION
    with pytest.raises(ValueError, match="states no own account"):
        render_seed(text, name="probe")
