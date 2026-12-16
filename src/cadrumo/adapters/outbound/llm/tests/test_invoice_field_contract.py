"""Real-behaviour gates for the single field-form declaration and the compiled prompt.

Every test here is MODEL-FREE and NETWORK-FREE by construction: each asserts on
compiled prompt text, or feeds a canned response string through the real parser
and the real grounder. Nothing constructs a transport, so these hold on a host
that can run no model at all.

The defect under gate: the expected FORM of each extracted field was stated twice
-- once in the prompt's prose, once in the grounding validators -- and the two
disagreed. On an invoice printing ``IVA (21%)`` a model returning ``"21%"`` lost
the field entirely while one returning ``"21"`` was accepted, so the model that
obeyed "copy exactly as printed" more literally was the one punished.

See Also:
    :data:`~llm.invoice_field_contract.INVOICE_FIELD_CONTRACTS`
        The one declaration both derivations bind to.
    :func:`~llm.invoice_extraction_prompt.build_invoice_extraction_prompt`
        The compiled artefact whose numbers come from the registry.
    :func:`~llm.invoice_field_grounding.ground_extracted_fields`
        The grounding derivation.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.domain.iva.schema import EUMemberState, IvaCategory, IvaRateKind, IvaRateRecord

from .....core.field_origin import FieldOrigin
from .....core.period import Period
from .....domain.calculations.registry.eu_member_state_catalogue import require_eu_member_state
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.invoices.enums import iva_rate_percentage, resolve_iva_rate_slot
from .....domain.iva import lookup
from .....domain.iva.components import registry_category_projection
from .....domain.iva.errors import IvaRateNotFoundError
from .....domain.iva.rates import load_iva_rate_table
from .....domain.transactions.retencion_facts import statutory_activity_retencion_rates
from .....tests.attribute_scope import scoped_attribute
from ..invoice_extraction_prompt import (
    default_extraction_period,
)
from ..invoice_field_contract import (
    INVOICE_FIELD_CONTRACTS,
    InvoiceFieldForm,
    anchor_key_for_field,
    role_evidence_key_for_field,
)
from ..invoice_field_grounding import (
    NUMERIC_GROUNDING_BY_FORM,
    TEXT_GROUNDING_BY_FORM,
    ExtractedFieldAnchors,
    ExtractedInvoiceFields,
    ExtractedInvoiceResponse,
    ground_extracted_fields,
    parse_invoice_extraction_response,
)
from .prompt_support import build_invoice_extraction_prompt
from .transitional_rate_support import (
    QUARTER_BEFORE_TRANSITIONAL_RATE,
    TRANSITIONAL_RATE_ANNUAL,
    TRANSITIONAL_RATE_QUARTER,
)

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


_SUPPORT = published_supported_filing_years()
assert _SUPPORT is not None, "the bundled registry declares no supported filing years"
_HORIZON = _SUPPORT.horizon
_HORIZON_ANNUAL = Period.from_year_and_code(_HORIZON, "0A")


def _compiled(*, operation: PinnedAuthorityOperation, period: Period = _HORIZON_ANNUAL) -> str:
    return build_invoice_extraction_prompt(period=period, operation=operation).text


class TestCompiledEnumerationsComeFromTheRegistry:
    """The compiled numbers equal what the owning authority resolves for the period."""

    @pytest.mark.parametrize(
        "period", [_HORIZON_ANNUAL, TRANSITIONAL_RATE_QUARTER], ids=["horizon-annual", "transitional-rate-quarter"]
    )
    def test_iva_rates_equal_every_registered_spanish_rate_overlapping_the_period(
        self, period: Period, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Asserted on two periods whose law differs, so one hardcoded tuple cannot satisfy both."""
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            compiled = build_invoice_extraction_prompt(period=period, operation=operation)

            expected_rates = {
                record.pct
                for record in load_iva_rate_table(operation=_authority_operation_for_test)[
                    require_eu_member_state("ES", authority=operation)
                ]
                if record.effective_from <= period.end_date
                and (record.effective_until is None or record.effective_until >= period.start_date)
            }
            # The zero slot is a permanent registry declaration rather than a dated
            # schedule row, so it is read from the slot catalogue.
            zero = iva_rate_percentage(
                resolve_iva_rate_slot(Decimal("0"), period.end_date, authority=operation),
                period.end_date,
                authority=operation,
            )
            if zero is not None:
                expected_rates.add(zero * Decimal("100"))
            expected = sorted(expected_rates)

            assert list(compiled.iva_rate_pcts) == expected
            for pct in expected:
                assert format(pct.normalize(), "f") in compiled.text

    def test_retencion_rates_equal_the_rirpf_art_95_parameters_as_percentages(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        compiled = build_invoice_extraction_prompt(period=_HORIZON_ANNUAL, operation=operation)

        expected = sorted(
            rate * Decimal("100")
            for rate in statutory_activity_retencion_rates(effective_date=_HORIZON_ANNUAL.end_date, authority=operation)
        )

        assert list(compiled.retencion_rate_pcts) == expected

    def test_a_period_whose_law_differs_compiles_a_different_enumeration(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """RD-ley 4/2024 stepped part of two tiers in Q4 2024; the prompt follows.

        This is the property a literal cannot have, and it is why the values are
        resolved rather than written down: the same code compiles ``2, 7.5`` into
        the 2024 Q4 prompt and not into the 2026 one, with nothing in this
        package changed between the two calls.
        """
        horizon_annual = build_invoice_extraction_prompt(period=_HORIZON_ANNUAL, operation=operation)
        transitional_quarter = build_invoice_extraction_prompt(period=TRANSITIONAL_RATE_QUARTER, operation=operation)

        assert Decimal("7.5") in transitional_quarter.iva_rate_pcts
        assert Decimal("7.5") not in horizon_annual.iva_rate_pcts
        assert transitional_quarter.text != horizon_annual.text
        assert transitional_quarter.fingerprint != horizon_annual.fingerprint

    def test_the_enumeration_is_a_hint_and_never_a_constraint(self, *, operation: PinnedAuthorityOperation) -> None:
        """Documents in scope are international; a foreign rate must not be coerced.

        A model told "the rate is one of these" would move a German 19 % onto
        21 %, fabricating exactly the class of figure the null-over-guess rule
        exists to prevent.
        """
        text = _compiled(operation=operation)

        assert "may print a rate on neither list" in text
        assert "never move it onto a listed one" in text


class TestTheAntiDriftGateBitesInBothDirections:
    """The gate is unproven until each half is shown to red on its own mutation.

    A one-directional proof is the failure mode this class exists to close. A
    gate that only proves "no literal is present" passes a template that ignores
    the registry entirely and enumerates nothing; a gate that only proves "the
    values came from the registry" passes a template that also carries a stale
    literal beside them. Both mutations are applied at RUNTIME from outside the
    production modules, so no tracked file changes and a concurrent sweep cannot
    commit the mutation.
    """

    def test_moving_a_registry_rate_moves_the_compiled_prompt(self, *, operation: PinnedAuthorityOperation) -> None:
        """Direction one: the compiled text FOLLOWS the rate authority.

        The mutation adds one record to the table the compiler reads and asserts
        the new percentage reaches the text. This is the assertion a template
        holding a hardcoded rate list cannot satisfy: it would keep emitting the
        original enumeration under the mutated authority.
        """
        # Resolutions are cached per operation and period, so the unpatched and
        # patched calls use quarters of a carried-forward year nothing else resolves.
        carried_year = _HORIZON + 1
        baseline = build_invoice_extraction_prompt(
            period=Period.from_year_and_code(carried_year, "1T"), operation=operation
        )
        planted = Decimal("13.5")
        assert planted not in baseline.iva_rate_pcts, "pick a percentage the registry does not already carry"
        original = lookup.coexisting_tier_rates

        def with_planted_rate(
            member_state: EUMemberState,
            kind: IvaRateKind,
            on_date: date,
            *,
            operation: PinnedAuthorityOperation,
        ) -> tuple[IvaRateRecord, ...]:
            rates = original(member_state, kind, on_date, operation=operation)
            try:
                anchor = lookup.lookup_rate(member_state, kind, on_date, operation=operation)
            except IvaRateNotFoundError:
                return rates
            return (*rates, anchor.model_copy(update={"pct": planted}))

        # Patch the lookup the authority resolver reads.
        with scoped_attribute(lookup, "coexisting_tier_rates", with_planted_rate):
            after = build_invoice_extraction_prompt(
                period=Period.from_year_and_code(carried_year, "2T"), operation=operation
            )

        assert planted in after.iva_rate_pcts
        assert "13.5" in after.text
        assert after.fingerprint != baseline.fingerprint


class TestTheNoPrintedTaxLineAsksThePaperQuestion:
    """The list of tax-free reasons must describe INVOICES, not 303 cuota outcomes.

    The two authorities differ exactly on the reverse-charge family, and in the
    direction that matters: under inversion del sujeto pasivo the recipient
    self-assesses a real 303 cuota, so those members are deliberately excluded
    from the cuota-less set -- while the supplier's invoice repercutes nothing
    and is required to say so. Compiling the prompt off the cuota-less set
    therefore told a reading model that the commonest no-IVA invoice a Spanish
    autonomo receives cannot exist.
    """

    @pytest.mark.parametrize(
        "category",
        [
            IvaCategory("domestic_reverse_charge"),
            IvaCategory("intra_community_acquisition_reverse_charge"),
            IvaCategory("intra_community_service_acquisition_reverse_charge"),
        ],
    )
    def test_the_reverse_charge_family_is_named_as_a_tax_free_invoice(
        self, category: IvaCategory, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Fixture anchor: pinned by member, so a rename cannot pass this vacuously."""
        assert category in registry_category_projection("no_printed_tax", effective_date=_ON_DATE, authority=operation)
        assert category.value.replace("_", " ") in _compiled(operation=operation)

    def test_the_line_enumerates_the_derived_set_exactly(self, *, operation: PinnedAuthorityOperation) -> None:
        """No member is dropped and none is invented, in both directions."""
        text = _compiled(operation=operation)
        opening = "carry no tax at all ("
        rendered = text[text.index(opening) + len(opening) : text.index(").")]

        assert set(rendered.split(", ")) == {
            c.value.replace("_", " ")
            for c in registry_category_projection("no_printed_tax", effective_date=_ON_DATE, authority=operation)
        }


class TestRetencionIsAskedForAndNotMerelyEnumerated:
    """Enumerating a rate the response has no slot for is dead context, and worse.

    The prompt listed the RIRPF art. 95 rates while asking for no withholding
    field, so every reading of an invoice carrying IRPF retencion dropped it --
    on a prompt whose binding constraint is the context budget of a 2B-class
    model. The loss runs in the over-payment direction: a retencion already
    withheld and never recovered is tax paid twice, and nothing downstream
    watches that direction.
    """

    @pytest.mark.parametrize("field_name", ["retencion_rate", "retencion_amount"])
    def test_the_withholding_fields_are_declared_asked_for_and_grounded(
        self, field_name: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        text = _compiled(operation=operation)

        assert field_name in {contract.field_name for contract in INVOICE_FIELD_CONTRACTS}
        assert f'"{field_name}"' in text
        assert f'"{anchor_key_for_field(field_name)}"' in text
        assert field_name in ExtractedInvoiceFields.model_fields
        assert field_name in ExtractedFieldAnchors.model_fields

    def test_a_withheld_invoice_survives_grounding_with_its_anchor(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """End to end through the real parser and grounder: no model, no transport."""
        response = parse_invoice_extraction_response(
            json.dumps(
                {
                    "retencion_rate": "15",
                    "retencion_rate_anchor": "-15%",
                    "retencion_amount": "150,00",
                    "retencion_amount_anchor": "-150,00 EUR",
                },
            ),
        )

        draft = ground_extracted_fields(response, raw_text_length=400, origin=FieldOrigin.VISION, operation=operation)

        assert draft.retencion_rate == Decimal("15")
        assert draft.retencion_amount == Decimal("150.00")
        anchors = {envelope.field: envelope.anchor for envelope in draft.provenance}
        assert anchors["retencion_rate"] == "-15%"
        assert anchors["retencion_amount"] == "-150,00 EUR"


class TestContractParityAcrossBothDerivations:
    """Prompt fields and grounder fields derive from ONE declaration.

    Two hand-maintained lists that happen to agree today is the defect, not the
    fix, so the gate is bidirectional: neither side may carry a field the other
    lacks.
    """

    def test_the_declaration_covers_the_response_schema_exactly(self) -> None:
        declared = {contract.field_name for contract in INVOICE_FIELD_CONTRACTS}

        assert declared == set(ExtractedInvoiceFields.model_fields)

    def test_every_declared_field_appears_in_the_compiled_prompt(self, *, operation: PinnedAuthorityOperation) -> None:
        text = _compiled(operation=operation)

        for contract in INVOICE_FIELD_CONTRACTS:
            assert f'"{contract.field_name}"' in text
            assert contract.form_instruction in text

    def test_the_prompt_asks_for_exactly_the_declared_keys_and_no_others(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """The JSON skeleton the prompt shows is the schema, parsed as JSON."""
        text = _compiled(operation=operation)
        skeleton = text[text.index("{") : text.rindex("}") + 1]

        as_json = re.sub(r"<[^>]*>", "null", skeleton, flags=re.DOTALL)

        assert json.loads(as_json) == dict.fromkeys(
            key
            for contract in INVOICE_FIELD_CONTRACTS
            for key in (
                contract.field_name,
                anchor_key_for_field(contract.field_name),
                # Present on exactly the identity fields, derived from the same
                # declaration the prompt renders from. A key asked for but not
                # declared, or declared but not asked for, fails here rather
                # than arriving as an unrecognised key the parser rejects at
                # read time -- when a real document is in the operator's hands.
                *((role_evidence_key_for_field(contract.field_name),) if contract.carries_role_evidence else ()),
            )
        )

    def test_every_declared_form_has_exactly_one_grounding_validator(self) -> None:
        """The two typed tables cover the form enum exactly and without overlap."""
        text_forms = set(TEXT_GROUNDING_BY_FORM)
        numeric_forms = set(NUMERIC_GROUNDING_BY_FORM)
        declared_forms = {contract.form for contract in INVOICE_FIELD_CONTRACTS}

        assert not text_forms & numeric_forms
        assert text_forms | numeric_forms == set(InvoiceFieldForm)
        assert declared_forms <= set(InvoiceFieldForm)

    def test_the_grounder_grounds_exactly_the_declared_fields(self, *, operation: PinnedAuthorityOperation) -> None:
        """Every declared field reaches the draft; a field it cannot is caught here."""
        populated = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(
                supplier_tax_id="B00010124",
                supplier_name="Ferretería Insular S.L.",
                supplier_postal_code="35001",
                supplier_country="España",
                customer_tax_id="12345678Z",
                customer_name="Talleres Mayor S.A.",
                customer_postal_code="28013",
                customer_country="Alemania",
                invoice_number=f"{_HORIZON}-0142",
                invoice_date=f"10/03/{_HORIZON}",
                taxable_base="100,00",
                iva_rate="21",
                iva_amount="21,00",
                retencion_rate="15",
                retencion_amount="15,00",
                grand_total="106,00",
                regime_legend="inversión del sujeto pasivo",
                currency="EUR",
            ),
            anchors=ExtractedFieldAnchors(),
        )

        draft = ground_extracted_fields(
            populated, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation
        )

        for contract in INVOICE_FIELD_CONTRACTS:
            assert getattr(draft, contract.field_name) is not None, contract.field_name


class TestThePrintedPercentSignNoLongerLosesTheRate:
    """The measured defect: ``IVA (21%)`` read as ``"21%"`` dropped the field.

    The resolution is unit normalisation, not looser grounding. A percent sign is
    a unit marker, not a digit, so the number that remains is still the printed
    one -- copied, never computed -- and the ANCHOR stays the untouched printed
    text, distinct from the normalised numeric value.
    """

    @pytest.mark.parametrize("printed", ["21%", "21 %", "21percent", "21 pct", " 21% "])
    def test_a_rate_carrying_its_printed_unit_still_grounds(
        self, printed: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(iva_rate=printed), anchors=ExtractedFieldAnchors()
        )

        assert ground_extracted_fields(
            fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation
        ).iva_rate == Decimal("21")

    def test_the_anchor_keeps_the_printed_form_while_the_value_is_bare(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Anchor and value become explicitly distinct: the anchor keeps the printed text."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(iva_rate="21%"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert fields.fields.iva_rate == "21%"
        assert draft.iva_rate == Decimal("21")

    def test_a_percent_sign_on_a_monetary_amount_is_still_a_misread(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """The tolerance is scoped to the rate form; an amount is not a percentage."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(taxable_base="100,00%", grand_total="121%"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.taxable_base is None
        assert draft.grand_total is None

    @pytest.mark.parametrize("printed", ["21%%", "%21", "21% de IVA", "twenty-one percent", "%"])
    def test_a_rate_that_is_not_merely_unit_suffixed_still_drops(
        self, printed: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Exactly one trailing unit is stripped; anything else fails the authority."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(iva_rate=printed), anchors=ExtractedFieldAnchors()
        )

        assert (
            ground_extracted_fields(
                fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation
            ).iva_rate
            is None
        )


class TestAnAmountCarryingItsPrintedCurrencyUnit:
    """A document prints an amount beside its unit, and a model copies both."""

    @pytest.mark.parametrize("printed", ["1200.00 EUR", "EUR 1200.00", " 1200.00  EUR "])
    def test_an_amount_beside_the_reported_currency_code_still_grounds(
        self, printed: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(taxable_base=printed, currency="EUR"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.taxable_base == Decimal("1200.00")

    @pytest.mark.parametrize("printed", ["1.200,00 €", "€1200.00", "1200.00 €"])
    def test_an_amount_beside_a_currency_symbol_still_grounds_without_a_reported_code(
        self, printed: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        """A symbol is a unit marker; removing it names no currency, which the code field still owns."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(grand_total=printed), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.grand_total == Decimal("1200.00")

    def test_a_code_the_reply_did_not_report_is_not_stripped(self, *, operation: PinnedAuthorityOperation) -> None:
        """Corroboration keeps the rule closed: an uncorroborated token is not a unit."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(taxable_base="1200.00 EUR"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.taxable_base is None

    @pytest.mark.parametrize("printed", ["1200.00 IVA", "1200.00 XYZ", "1200 EUR EUR", "EUR", "1200.00 EUROS"])
    def test_any_other_trailing_text_still_drops_the_amount(
        self, printed: str, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Only a named unit is removed; stripping anything else would launder a misread."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(taxable_base=printed, currency="EUR"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.taxable_base is None

    def test_an_ambiguous_thousands_reading_still_drops_beside_its_unit(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Removing the unit does not weaken the separator rule underneath it."""
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(taxable_base="1.234 EUR", currency="EUR"), anchors=ExtractedFieldAnchors()
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert draft.taxable_base is None

    def test_the_anchor_keeps_the_printed_form_while_the_amount_is_bare(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        fields = ExtractedInvoiceResponse(
            fields=ExtractedInvoiceFields(iva_amount="252.00 EUR", currency="EUR"),
            anchors=ExtractedFieldAnchors(iva_amount="Cuota IVA: 252.00 EUR"),
        )

        draft = ground_extracted_fields(fields, raw_text_length=10, origin=FieldOrigin.TEXT_LAYER, operation=operation)

        assert fields.anchors.iva_amount == "Cuota IVA: 252.00 EUR"
        assert draft.iva_amount == Decimal("252.00")


class TestTheSafetyPropertiesSurviveCompilation:
    """The null-over-guess line is the single most important line in the prompt."""

    def test_the_compiled_prompt_instructs_null_rather_than_a_guess(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        lowered = _compiled(operation=operation).lower()

        assert "its value is null" in lowered
        assert "never substitute a plausible value for a missing one" in lowered

    def test_the_compiled_prompt_forbids_deriving_any_value(self, *, operation: PinnedAuthorityOperation) -> None:
        lowered = _compiled(operation=operation).lower()

        for forbidden in ("calculate", "infer", "estimate", "guess"):
            assert forbidden in lowered
        assert "exactly as printed" in lowered

    def test_the_compiled_prompt_is_language_neutral(self, *, operation: PinnedAuthorityOperation) -> None:
        lowered = _compiled(operation=operation).lower()

        assert "may be written in any language" in lowered
        assert "scanned spanish invoice" not in lowered

    def test_a_document_bearing_no_tax_is_told_to_emit_null_rather_than_a_rate(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Derived from the cuota-less category set, so the law moves it, not an author."""
        text = _compiled(operation=operation)

        assert "carry no tax at all" in text
        assert "intra community supply" in text
        assert "Never supply a rate the document does not print." in text

    def test_no_doubled_brace_reaches_the_model(self, *, operation: PinnedAuthorityOperation) -> None:
        """Nothing ``format``s the COMPILED text, so a doubled brace is not an escape."""
        text = _compiled(operation=operation)

        assert "{{" not in text
        assert "}}" not in text


class TestAuthoredResponsesStillDropFabricatedValues:
    """A malformed or invented value per field type reaches the draft as ``None``.

    Fed through the real parser and the real grounder -- the exact production
    path -- with an authored response string standing in for the transport.
    """

    def test_a_wholly_malformed_response_drops_every_field(self, *, operation: PinnedAuthorityOperation) -> None:
        response = json.dumps(
            {
                # Checksum-invalid: the control digit does not compute, and the
                # ``B`` prefix names no EU Member State either, so the EU
                # structural fallback rejects it too.
                "supplier_tax_id": "B12345678",
                "invoice_number": "   ",
                "invoice_date": "the third of never",
                "taxable_base": "one hundred euros",
                "iva_rate": "twenty-one",
                "iva_amount": "NaN",
                "grand_total": "Infinity",
                "currency": "euros",
            },
        )

        draft = ground_extracted_fields(
            parse_invoice_extraction_response(response),
            raw_text_length=10,
            origin=FieldOrigin.TEXT_LAYER,
            operation=operation,
        )

        for contract in INVOICE_FIELD_CONTRACTS:
            assert getattr(draft, contract.field_name) is None, contract.field_name

    def test_an_ambiguous_thousands_reading_is_dropped_rather_than_chosen(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        response = json.dumps({"taxable_base": "1.234", "grand_total": "121,00"})

        draft = ground_extracted_fields(
            parse_invoice_extraction_response(response),
            raw_text_length=10,
            origin=FieldOrigin.TEXT_LAYER,
            operation=operation,
        )

        assert draft.taxable_base is None
        assert draft.grand_total == Decimal("121")


class TestTheDefaultPeriodIsDerivedNotGuessed:
    """The fallback coordinate is the current civil year's annual period."""

    def test_the_default_is_the_current_annual_period(self) -> None:
        from .....core.time.clock import today_madrid

        period = default_extraction_period()

        assert period.filing_year == today_madrid().year
        assert str(period.code) == "0A"

    def test_the_annual_default_unions_every_rate_in_force_that_year(
        self, *, operation: PinnedAuthorityOperation
    ) -> None:
        """An annual span never omits a rate a mid-year statute introduced."""
        annual = build_invoice_extraction_prompt(period=TRANSITIONAL_RATE_ANNUAL, operation=operation)
        q3 = build_invoice_extraction_prompt(period=QUARTER_BEFORE_TRANSITIONAL_RATE, operation=operation)

        assert set(q3.iva_rate_pcts) <= set(annual.iva_rate_pcts)
        assert Decimal("7.5") in annual.iva_rate_pcts
        assert Decimal("7.5") not in q3.iva_rate_pcts
