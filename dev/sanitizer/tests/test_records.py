"""Unit tests for :mod:`dev.sanitizer.records`.

The tests focus on three load-bearing contracts:

* Strict-frozen behaviour — records reject mutation and unknown
  fields, and accept only the declared types under ``strict=True``.
* :class:`pydantic.SecretStr` repr-leak guard — the cleartext
  value of any ``real`` field must never surface through ``repr``,
  ``str``, or ``model_dump`` (with ``mode="json"`` defaults).
* Synthetic-shape validators — the per-replacement subclasses
  enforce shape on the synthetic value so a sanitised fixture
  round-trips through production validators unchanged.
"""

from __future__ import annotations

import re
from hashlib import sha256
from typing import Any, cast

import pytest
from pydantic import SecretStr, ValidationError

from cadrumo.core.identity.documents import IdentityError
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_boundary import create_governed_model

from ..records import (
    AddressReplacement,
    ArbitraryReplacement,
    CsvReplacement,
    DeterminismFlags,
    ExpedienteReplacement,
    IbanReplacement,
    ImporteReplacement,
    NameReplacement,
    NifReplacement,
    NrcReplacement,
    Replacement,
    ReplacementBase,
    SanitizationResult,
    SanitizationWarning,
    ScrubbedSurface,
    TokenMap,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core, pytest.mark.usefixtures("published_authority_scope")]


_SHA = "0" * 64
_REAL_NIE_CANARY = "Y0001500L"
_REAL_NIF_CANARY = "00001506B"
_REAL_NAME_CANARY = "PERSONA PRUEBA UNO"
_SYNTHETIC_NIE = "Y0001006P"
_SYNTHETIC_NIF = "12345678Z"
_SYNTHETIC_NAME = "APELLIDO APELLIDO NOMBRE"

_ReplacementRecordType = type[
    NifReplacement
    | NameReplacement
    | ExpedienteReplacement
    | CsvReplacement
    | NrcReplacement
    | IbanReplacement
    | ImporteReplacement
    | ArbitraryReplacement
    | AddressReplacement
]


def _determinism_flags() -> DeterminismFlags:
    return DeterminismFlags(
        deterministic_id=True,
        static_id=False,
        object_stream_mode="preserve",
        linearize=False,
        recompress_flate=False,
        compress_streams=True,
    )


_VALID_REPLACEMENT_CASES: tuple[tuple[str, _ReplacementRecordType, str, str, str], ...] = (
    ("nif-nie", NifReplacement, _REAL_NIE_CANARY, _SYNTHETIC_NIE, "taxpayer NIE"),
    ("nif-nif", NifReplacement, _REAL_NIF_CANARY, _SYNTHETIC_NIF, "taxpayer NIF"),
    ("name", NameReplacement, _REAL_NAME_CANARY, _SYNTHETIC_NAME, "taxpayer name"),
    ("expediente", ExpedienteReplacement, "ABC2024-0042", "9999202400000001", "expediente id"),
    ("csv", CsvReplacement, "FNBB57PE9KZ5TN4R", "SANITIZED1002021", "csv"),
    ("nrc", NrcReplacement, "ABCDEFGHIJKLMNOP", "0000000000000XXXXXXXXX", "nrc"),
    ("iban", IbanReplacement, "ES7621000418401234567891", "ES8023100001180000012345", "bank account"),
    ("importe-positive", ImporteReplacement, "9.876,54", "1.000,00", "importe"),
    ("importe-negative", ImporteReplacement, "9.876,54", "-1.000,00", "importe"),
    ("arbitrary", ArbitraryReplacement, "opaque-fingerprint", "SANITIZED-OPAQUE", "ad-hoc"),
    (
        "address",
        AddressReplacement,
        "CALLE DEL SOL 12 28010 MADRID",
        "CALLE CALLE 0 0 CIUDAD (PROVINCIA)",
        "address",
    ),
)


_INVALID_REPLACEMENT_CASES: tuple[tuple[str, _ReplacementRecordType, str, str, str, str], ...] = (
    ("nif-blank", NifReplacement, _REAL_NIE_CANARY, "", "taxpayer NIE", r"at least 1 character"),
    ("arbitrary-blank", ArbitraryReplacement, "opaque", "", "ad-hoc", r"at least 1 character"),
    (
        "nif-bad-checksum",
        NifReplacement,
        _REAL_NIE_CANARY,
        "Y0000001Z",
        "taxpayer NIE",
        # The synthetic-shape validator surfaces the identity failure as a
        # localisation key on the wrapped IdentityError, not a raw English
        # literal; assert the key rather than prose so the operator-facing
        # message stays localisable.
        "errors.identity.nie_check_letter_mismatch",
    ),
    (
        "name-mixed-case",
        NameReplacement,
        _REAL_NAME_CANARY,
        "Apellido Nombre",
        "taxpayer name",
        r"synthetic name must be uppercase",
    ),
    (
        "name-digits",
        NameReplacement,
        _REAL_NAME_CANARY,
        "APELLIDO 1",
        "taxpayer name",
        r"synthetic name must not contain digits",
    ),
    (
        "expediente-punctuation",
        ExpedienteReplacement,
        "ABC2024-0042",
        "9999-2024",
        "expediente id",
        r"synthetic expediente must be alphanumeric",
    ),
    (
        "csv-short",
        CsvReplacement,
        "FNBB57PE9KZ5TN4R",
        "TOO_SHORT",
        "csv",
        r"synthetic CSV must be exactly 16 characters",
    ),
    (
        "csv-lowercase",
        CsvReplacement,
        "FNBB57PE9KZ5TN4R",
        "sanitized1002021",
        "csv",
        r"synthetic CSV must be uppercase alphanumeric",
    ),
    (
        "nrc-too-long",
        NrcReplacement,
        "ABCDEFGHIJKLMNOP",
        "X" * 64,
        "nrc",
        r"synthetic NRC must be 16-32 characters",
    ),
    (
        "iban-bad-checksum",
        IbanReplacement,
        "ES7621000418401234567891",
        "ES0000000000000000000000",
        "bank account",
        r"synthetic IBAN fails the ISO 13616 mod-97 check",
    ),
    (
        "importe-dot-decimal",
        ImporteReplacement,
        "9.876,54",
        "1000.00",
        "importe",
        r"synthetic IMPORTE must contain a decimal comma",
    ),
    (
        "importe-one-decimal-digit",
        ImporteReplacement,
        "9.876,54",
        "1.000,5",
        "importe",
        r"synthetic IMPORTE must end with two decimal digits",
    ),
)


def test_replacement_subclasses_accept_valid_synthetic_values() -> None:
    with bundled_indexed_authority().operation() as operation:
        for case_id, replacement_cls, real, synthetic, surface_label in _VALID_REPLACEMENT_CASES:
            replacement = create_governed_model(
                replacement_cls,
                authority=operation,
                real=SecretStr(real),
                synthetic=synthetic,
                surface_label=surface_label,
            )
            assert replacement.synthetic == synthetic, case_id
            assert replacement.real.get_secret_value() == real, case_id


def test_replacement_subclasses_reject_invalid_synthetic_values() -> None:
    with bundled_indexed_authority().operation() as operation:
        for case_id, replacement_cls, real, synthetic, surface_label, expected_message in _INVALID_REPLACEMENT_CASES:
            with pytest.raises((ValidationError, IdentityError)) as exc_info:
                create_governed_model(
                    replacement_cls,
                    authority=operation,
                    real=SecretStr(real),
                    synthetic=synthetic,
                    surface_label=surface_label,
                )
            if expected_message.startswith("errors.identity."):
                assert isinstance(exc_info.value, IdentityError), case_id
                assert exc_info.value.translated_message == expected_message, case_id
            else:
                assert isinstance(exc_info.value, ValidationError), case_id
                assert exc_info.value.errors(), case_id
                assert re.search(expected_message, str(exc_info.value)), case_id


def test_every_replacement_subclass_is_reached_by_the_case_tables() -> None:
    """Every shipped Replacement subclass appears in the accept table, and every
    validating one in the reject table.

    The two tests above walk the CASE TABLES. That is the right traversal for
    what each case asserts - a table-driven check of a pure validator, where the
    table is the input space - but it is the wrong traversal for the claim the
    test names make, which quantifies over *subclasses*. Driven by the table, the
    loops can only ever construct the classes already listed: a tenth subclass
    landing in ``_records`` with a broken synthetic validator is not merely
    untested, it is unreached, and both tests stay green having never constructed
    it once. Demonstrated by adding one: the accept loop passed unchanged.

    So the coverage claim gets the traversal the case loops cannot have. The
    population is ``_ReplacementBase.__subclasses__()``, read from the live class
    hierarchy rather than restated here, and the two sides are independent roots:
    the subclasses are declared in ``_records``, the cases in this module, and
    neither can be edited into agreement with the other.

    The reject table is anchored to a narrower and equally independent root - the
    subclasses that declare their own ``synthetic`` field validator, read out of
    pydantic's decorator metadata. A subclass with no validator of its own
    (``AddressReplacement``, ``ArbitraryReplacement``) has no subclass-specific
    rejection to demonstrate, so it is not required to carry a reject case. The
    converse is permitted rather than required: a case that exercises a
    ``ReplacementBase`` constraint on a subclass that adds none is still a real
    rejection, which is why only the validator-without-case direction fails.
    """
    subclasses = tuple(ReplacementBase.__subclasses__())
    assert len(subclasses) >= 9, (
        f"only {len(subclasses)} Replacement subclass(es) were discovered; the coverage "
        "assertions below quantify over this population, so a truncated one proves nothing"
    )

    accepted = {case[1].__name__ for case in _VALID_REPLACEMENT_CASES}
    unaccepted = sorted(cls.__name__ for cls in subclasses if cls.__name__ not in accepted)
    assert not unaccepted, (
        f"these Replacement subclasses are never constructed with a valid synthetic value: "
        f"{unaccepted}; the accept table bounds its own loop, so an unlisted subclass is "
        "exercised by nobody while the test reads clean"
    )

    def _declares_synthetic_validator(cls: type) -> bool:
        # `__pydantic_decorators__` is populated by the model metaclass at
        # class-creation time and is absent from pydantic's stubs, so the
        # attribute is real but unresolvable; the cast says so in one place.
        decorators = cast("Any", cls).__pydantic_decorators__.field_validators
        return any("synthetic" in decorator.info.fields for decorator in decorators.values())

    rejected = {case[1].__name__ for case in _INVALID_REPLACEMENT_CASES}
    validating = tuple(cls for cls in subclasses if _declares_synthetic_validator(cls))
    assert validating, "no subclass declares a synthetic validator; the reject anchor is empty"
    unrejected = sorted(cls.__name__ for cls in validating if cls.__name__ not in rejected)
    assert not unrejected, (
        f"these Replacement subclasses validate their synthetic value but no case ever "
        f"violates it: {unrejected}; the validator ships unproven"
    )


#: The sanitised bytes every SanitizationResult fixture below ships. The
#: model binds output_sha256 and output_size_bytes to these bytes, so both
#: are DERIVED at the call site rather than written as literals: a fixture
#: carrying arbitrary output facts is the exact shape the binding exists to
#: refuse, and it is what these tests used to construct.
_OUTPUT_BYTES = b"%PDF-1.4\n"


class TestTokenMapShape:
    """TokenMap is strict-frozen and supports empty construction."""

    def test_default_construction_is_empty_and_categories_default_to_empty_tuples(self) -> None:
        mapping = TokenMap()
        assert mapping.is_empty()
        for category in ("nif", "name", "address", "expediente", "csv", "nrc", "iban", "importe", "arbitrary"):
            assert getattr(mapping, category) == (), category

    def test_frozen_rejects_mutation(self) -> None:
        mapping = TokenMap()
        with pytest.raises(ValidationError, match=r"frozen"):
            # `frozen=True` causes pydantic to reject this assignment;
            # `setattr` is a generic attribute write so the static type
            # checker does not flag the read-only field.
            attr = "nif"
            setattr(mapping, attr, ())

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            TokenMap.model_validate({"unknown_field": "x"})

    def test_is_empty_returns_false_when_any_category_populated(self) -> None:
        mapping = TokenMap(
            arbitrary=(
                ArbitraryReplacement(
                    real=SecretStr("opaque"),
                    synthetic="X",
                    surface_label="ad-hoc",
                ),
            ),
        )
        assert not mapping.is_empty()


class TestSecretStrRepr:
    """The cleartext ``real`` value must NOT surface through repr/str/dump."""

    _CLEARTEXT_NIF = _REAL_NIE_CANARY
    _CLEARTEXT_NAME = _REAL_NAME_CANARY

    def test_cleartext_real_values_do_not_leak_through_renderings(self) -> None:
        nif_record = NifReplacement(
            real=SecretStr(self._CLEARTEXT_NIF),
            synthetic=_SYNTHETIC_NIE,
            surface_label="taxpayer NIE",
        )
        name_record = NameReplacement(
            real=SecretStr(self._CLEARTEXT_NAME),
            synthetic=_SYNTHETIC_NAME,
            surface_label="taxpayer name",
        )
        mapping = TokenMap(
            nif=(nif_record,),
            name=(name_record,),
        )

        renderings = (
            repr(nif_record),
            str(name_record),
            # mode="python" default returns SecretStr objects, not raw values.
            str(nif_record.model_dump()),
            str(nif_record.model_dump(mode="json")),
            nif_record.model_dump_json(),
            repr(mapping),
        )
        for rendering in renderings:
            assert self._CLEARTEXT_NIF not in rendering
            assert self._CLEARTEXT_NAME not in rendering


class TestReplacementShape:
    """Replacement audit row records hashes, never cleartext."""

    def test_accepts_canonical_row(self) -> None:
        record = Replacement(
            surface="content_stream",
            surface_index=(2, 17),
            real_sha256=_SHA,
            synthetic="Y0001006P",
            encoding="literal",
        )
        assert record.surface == "content_stream"

    def test_rejects_invalid_sha(self) -> None:
        with pytest.raises(ValidationError, match=r"real_sha256"):
            Replacement(
                surface="content_stream",
                surface_index=(0,),
                real_sha256="not-a-hash",
                synthetic="X",
                encoding="literal",
            )

    def test_rejects_unknown_enum_fields(self) -> None:
        payloads: tuple[tuple[str, dict[str, object]], ...] = (
            (
                "surface",
                {
                    "surface": "unknown_surface_kind",
                    "surface_index": (0,),
                    "real_sha256": _SHA,
                    "synthetic": "X",
                    "encoding": "literal",
                },
            ),
            (
                "encoding",
                {
                    "surface": "content_stream",
                    "surface_index": (0,),
                    "real_sha256": _SHA,
                    "synthetic": "X",
                    "encoding": "bogus",
                },
            ),
        )
        for case_id, payload in payloads:
            try:
                with pytest.raises(ValidationError, match=r"Input should be"):
                    Replacement.model_validate(payload)
            except AssertionError as exc:
                raise AssertionError(f"unknown enum payload was accepted: {case_id}") from exc


class TestScrubbedSurfaceShape:
    """ScrubbedSurface records non-negative counts."""

    def test_accepts_zero_count(self) -> None:
        record = ScrubbedSurface(surface="attachments", count=0)
        assert record.count == 0

    def test_rejects_negative_count(self) -> None:
        negative: int = -1
        with pytest.raises(ValidationError, match=r"greater than or equal to 0"):
            ScrubbedSurface(surface="attachments", count=negative)


class TestSanitizationWarningShape:
    """SanitizationWarning enforces the closed warning-code set."""

    def test_accepts_known_code(self) -> None:
        record = SanitizationWarning(
            code="structtree_dropped_lossy",
            detail="Dropped /StructTreeRoot defensively.",
        )
        assert record.code == "structtree_dropped_lossy"

    def test_rejects_unknown_code(self) -> None:
        with pytest.raises(ValidationError, match=r"Input should be"):
            SanitizationWarning.model_validate(
                {"code": "unknown_warning_kind", "detail": "—"},
            )


class TestDeterminismFlagsShape:
    """DeterminismFlags exposes the captured save-flag set."""

    def test_accepts_canonical_flags(self) -> None:
        flags = _determinism_flags()
        assert flags.object_stream_mode == "preserve"

    def test_rejects_unknown_object_stream_mode(self) -> None:
        with pytest.raises(ValidationError, match=r"Input should be"):
            DeterminismFlags.model_validate(
                {
                    "deterministic_id": True,
                    "static_id": False,
                    "object_stream_mode": "rebuild",
                    "linearize": False,
                    "recompress_flate": False,
                    "compress_streams": True,
                },
            )


class TestSanitizationResultShape:
    """SanitizationResult assembles the typed outcome of a sanitisation run."""

    def test_accepts_canonical_result(self) -> None:
        flags = _determinism_flags()
        result = SanitizationResult(
            output_bytes=_OUTPUT_BYTES,
            source_sha256="a" * 64,
            output_sha256=sha256(_OUTPUT_BYTES).hexdigest(),
            source_size_bytes=10,
            output_size_bytes=len(_OUTPUT_BYTES),
            sanitizer_version="0.1.0",
            determinism_flags=flags,
            replacements_applied=(),
            surfaces_scrubbed=(),
            warnings=(),
        )
        assert result.sanitizer_version == "0.1.0"
        # The positive control for the binding assertions below: a model that
        # refused every result would satisfy them and nothing else.
        assert result.output_sha256 == sha256(_OUTPUT_BYTES).hexdigest()
        assert result.output_size_bytes == len(_OUTPUT_BYTES)

    def test_rejects_an_output_digest_that_does_not_describe_the_bytes(self) -> None:
        """The declared digest must be the digest of the bytes shipped with it.

        Shape was the only check before, so a result could claim any
        lowercase hex-64 digest for any content. This record is an audit
        trail: a sidecar describing a different artefact from the one it
        carries makes a later verification unable to tell a sanitiser bug
        from a substituted file.
        """
        with pytest.raises(ValidationError, match=r"output_sha256 does not describe output_bytes"):
            SanitizationResult(
                output_bytes=_OUTPUT_BYTES,
                source_sha256="a" * 64,
                output_sha256="b" * 64,
                source_size_bytes=10,
                output_size_bytes=len(_OUTPUT_BYTES),
                sanitizer_version="0.1.0",
                determinism_flags=_determinism_flags(),
                replacements_applied=(),
                surfaces_scrubbed=(),
                warnings=(),
            )

    def test_rejects_an_output_size_that_does_not_describe_the_bytes(self) -> None:
        """Non-negative was the only constraint, so any length passed."""
        with pytest.raises(ValidationError, match=r"output_size_bytes does not describe output_bytes"):
            SanitizationResult(
                output_bytes=_OUTPUT_BYTES,
                source_sha256="a" * 64,
                output_sha256=sha256(_OUTPUT_BYTES).hexdigest(),
                source_size_bytes=10,
                output_size_bytes=999,
                sanitizer_version="0.1.0",
                determinism_flags=_determinism_flags(),
                replacements_applied=(),
                surfaces_scrubbed=(),
                warnings=(),
            )

    def test_an_empty_output_still_binds_rather_than_being_exempt(self) -> None:
        """Zero bytes have a digest too, and it is not the zero digest.

        The empty case is where a length-only check is most tempting to skip,
        and where a stale digest carried from a previous run would otherwise
        pass unnoticed.
        """
        result = SanitizationResult(
            output_bytes=b"",
            source_sha256="a" * 64,
            output_sha256=sha256(b"").hexdigest(),
            source_size_bytes=10,
            output_size_bytes=0,
            sanitizer_version="0.1.0",
            determinism_flags=_determinism_flags(),
            replacements_applied=(),
            surfaces_scrubbed=(),
            warnings=(),
        )
        assert result.output_size_bytes == 0

        with pytest.raises(ValidationError, match=r"output_sha256 does not describe output_bytes"):
            SanitizationResult(
                output_bytes=b"",
                source_sha256="a" * 64,
                output_sha256=sha256(_OUTPUT_BYTES).hexdigest(),
                source_size_bytes=10,
                output_size_bytes=0,
                sanitizer_version="0.1.0",
                determinism_flags=_determinism_flags(),
                replacements_applied=(),
                surfaces_scrubbed=(),
                warnings=(),
            )

    def test_rejects_invalid_source_sha(self) -> None:
        flags = _determinism_flags()
        with pytest.raises(ValidationError, match=r"source_sha256"):
            SanitizationResult(
                output_bytes=_OUTPUT_BYTES,
                source_sha256="not-a-hash",
                output_sha256=sha256(_OUTPUT_BYTES).hexdigest(),
                source_size_bytes=10,
                output_size_bytes=len(_OUTPUT_BYTES),
                sanitizer_version="0.1.0",
                determinism_flags=flags,
                replacements_applied=(),
                surfaces_scrubbed=(),
                warnings=(),
            )

    def test_rejects_unknown_field(self) -> None:
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            SanitizationResult.model_validate(
                {
                    "output_bytes": b"%PDF-1.4\n",
                    "source_sha256": "a" * 64,
                    "output_sha256": "b" * 64,
                    "source_size_bytes": 10,
                    "output_size_bytes": 10,
                    "sanitizer_version": "0.1.0",
                    "determinism_flags": {
                        "deterministic_id": True,
                        "static_id": False,
                        "object_stream_mode": "preserve",
                        "linearize": False,
                        "recompress_flate": False,
                        "compress_streams": True,
                    },
                    "replacements_applied": (),
                    "surfaces_scrubbed": (),
                    "warnings": (),
                    "bonus_field": "x",
                },
            )
