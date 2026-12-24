from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit

import pytest

from ..classification.policies import (
    RedactionRule,
    RedactionStrategy,
    SensitivityClass,
)
from ..redaction.rules import (
    CLI_BUCKET_ID_PLACEHOLDER,
    CLI_OBJECT_KEY_PLACEHOLDER,
    CLI_PROFILE_ID_PLACEHOLDER,
    default_rules_for_class,
    public_cli_uuid_references,
    redact,
    redact_for_cli_output,
    redact_structured,
    redact_structured_for_cli_output,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core, pytest.mark.usefixtures("operation")]

_PROFILE_ID = "986c0dc9-56dc-422b-9d8f-698661b9eb1e"  # was '123e4567-e89b-12d3-a456-426614174000'
# A UUID whose first segment (``1470176e`` = 7 digits + a letter) matches the
# NIF pattern; the reveal opt-out must emit it verbatim, not NIF-hashed.
_NIF_SHAPED_UUID = "1470176e-780c-46df-8b21-c6f540f142a0"
_NIF = "12345678Z"
# Entity tax identities carrying the check character AEAT's algorithm
# computes, and a same-shaped reference that does not (an invoice number
# ``F1234567B`` is exactly the CIF shape).
_CIF = "B00015016"
_CIF_OTHER = "B00010157"
_CIF_LOOKALIKE = "F1234567B"
# Bank accounts across countries -- foreign accounts are declarable, so the
# arm is not ES-only. ``_IBAN_BAD_CHECKSUM`` carries the IBAN shape with
# check digits that fail mod-97, and ``_HEX_DIGEST`` is a real 32-character
# digest lifted from the bundled corpus: both are the collision class a
# shape-only bank-account pattern would swallow.
_IBAN_ES = "ES7921000813610123456789"
_IBAN_DE = "DE89370400440532013000"
_IBAN_GB = "GB29NWBK60161331926819"
_IBAN_BAD_CHECKSUM = "ES9921000418450200051332"
_HEX_DIGEST = "EB58612F0394953A4B516B938AD3FEB1"
# Standing negative control: "ibans are sensitive, boe citations are not". A
# legal citation must reach the operator intact, so a pattern that starts
# hashing one is too wide by definition.
_BOE_CITATION = "BOE-A-2024-26694"
_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaaaaaaaaaaa.bbbbbbbbbbbb"
_URL = "https://example.test/private/path?token=secret"
#: The host-only spelling redaction leaves behind: scheme and host survive,
#: path and query do not. Compared exactly, so a look-alike host such as
#: ``https://example.test.attacker.invalid`` cannot satisfy the assertion.
_URL_HOST_ONLY = f"{urlsplit(_URL).scheme}://{urlsplit(_URL).netloc}"
_OBJECT_KEY = "wallet:2026-secret"
_OTHER_OBJECT_KEY = "wallet:2026-other"


def test_cli_output_text_redacts_sensitive_canaries() -> None:
    rendered = redact_for_cli_output(
        " ".join(
            (
                f"profile_id={_PROFILE_ID}",
                f"target_profile_id\t{_PROFILE_ID}",
                "source_profile_id\toperator",
                "active_profile=operator",
                "bucket_id=bucket-alpha",
                f"nif={_NIF}",
                f"bearer {_JWT}",
                f"url={_URL}",
                f"object_key={_OBJECT_KEY}",
            ),
        ),
    )

    assert _PROFILE_ID not in rendered
    assert _NIF not in rendered
    assert _JWT not in rendered
    assert _URL not in rendered
    assert _OBJECT_KEY not in rendered
    assert f"profile_id={CLI_PROFILE_ID_PLACEHOLDER}" in rendered
    assert f"target_profile_id\t{CLI_PROFILE_ID_PLACEHOLDER}" in rendered
    assert f"source_profile_id\t{CLI_PROFILE_ID_PLACEHOLDER}" in rendered
    assert "active_profile=operator" in rendered
    assert f"bucket_id={CLI_BUCKET_ID_PLACEHOLDER}" in rendered
    assert f"object_key={CLI_OBJECT_KEY_PLACEHOLDER}" in rendered
    surviving_url = re.search(r"\burl=(\S+)", rendered)
    assert surviving_url is not None
    assert surviving_url[1] == _URL_HOST_ONLY
    assert "private/path" not in rendered
    assert "sha256:" in rendered
    assert "token:sha256:" in rendered


def test_a_json_document_stays_one_document_with_its_identifiers_masked() -> None:
    """A masked value ends inside its own string, whichever string of the document holds it."""
    document = {
        "source_ref": _OBJECT_KEY,
        "message": f'The record "x" of bucket_id=bucket-alpha was kept as object_key={_OBJECT_KEY}',
        "holder": {"nif": _NIF, "profile": _PROFILE_ID, "quoted": f'he said "{_OBJECT_KEY}"'},
        "authorization": f"Bearer {_JWT}",
        "count": 4,
    }

    rendered = redact_for_cli_output(json.dumps(document, separators=(",", ":")))
    parsed = json.loads(rendered)

    for private in (_OBJECT_KEY, _NIF, _PROFILE_ID, _JWT, "bucket-alpha"):
        assert private not in rendered
    assert parsed["source_ref"] == CLI_OBJECT_KEY_PLACEHOLDER
    assert parsed["message"].endswith(f"object_key={CLI_OBJECT_KEY_PLACEHOLDER}")
    assert parsed["holder"]["profile"] == CLI_PROFILE_ID_PLACEHOLDER
    assert parsed["count"] == 4


def test_cli_output_structured_redacts_keyed_values_and_string_leaves() -> None:
    payload = {
        "profile_id": _PROFILE_ID,
        "active_profile": _PROFILE_ID,
        "bucket_id": "bucket-alpha",
        "object_key": _OBJECT_KEY,
        "label": "operator",
        "display": {"active_profile": "operator"},
        "nested": {
            _PROFILE_ID: "profile keyed",
            _NIF: "tax keyed",
            _URL: "url keyed",
            f"bearer {_JWT}": "token keyed",
            _OBJECT_KEY: "object keyed",
            _OTHER_OBJECT_KEY: "second object keyed",
            "tax_id": _NIF,
            "callback": _URL,
            "authorization": f"bearer {_JWT}",
            "notes": ("attachment:raw-key", "public note"),
        },
    }

    redacted = redact_structured_for_cli_output(payload)

    assert redacted == {
        "profile_id": CLI_PROFILE_ID_PLACEHOLDER,
        "active_profile": CLI_PROFILE_ID_PLACEHOLDER,
        "bucket_id": CLI_BUCKET_ID_PLACEHOLDER,
        "object_key": CLI_OBJECT_KEY_PLACEHOLDER,
        "label": "operator",
        "display": {"active_profile": "operator"},
        "nested": {
            CLI_PROFILE_ID_PLACEHOLDER: "profile keyed",
            "sha256:1c9f9632": "tax keyed",
            "https://example.test": "url keyed",
            "token:sha256:0a2c77ea": "token keyed",
            CLI_OBJECT_KEY_PLACEHOLDER: "object keyed",
            f"{CLI_OBJECT_KEY_PLACEHOLDER}#2": "second object keyed",
            "tax_id": "sha256:1c9f9632",
            "callback": "https://example.test",
            "authorization": "token:sha256:0a2c77ea",
            "notes": (CLI_OBJECT_KEY_PLACEHOLDER, "public note"),
        },
    }
    assert payload["profile_id"] == _PROFILE_ID
    assert payload["nested"]["notes"][0] == "attachment:raw-key"
    assert payload["nested"][_OTHER_OBJECT_KEY] == "second object keyed"


def test_cli_output_keeps_only_canonical_control_reference_uuids_public() -> None:
    public_ids = {
        "request_id": "f2be243a-20a6-4129-b757-365835996af7",
        "grant_id": "f442b03d-613d-4704-af63-77013e55148a",
        "key_id": "15238f9b-1a56-49cf-8ddf-dca5e1a83732",
        "credential_reference": "12dc2035-61f4-44fd-8d12-76f8af51dcb3",
        "session_id": "7ef3c8c7-2378-46cc-9360-bce0bdc2f3b5",
        "target_session_id": "a2a685f1-3868-4e4a-a00d-a42679c71788",
        "parent_session_id": "b2a685f1-3868-4e4a-a00d-a42679c71788",
    }

    rendered = redact_structured_for_cli_output(
        {
            **public_ids,
            "profile_id": _PROFILE_ID,
            "bucket_id": _PROFILE_ID,
            "target_id": _PROFILE_ID,
        },
    )

    assert {key: rendered[key] for key in public_ids} == public_ids
    assert rendered["profile_id"] == CLI_PROFILE_ID_PLACEHOLDER
    assert rendered["bucket_id"] == CLI_BUCKET_ID_PLACEHOLDER
    assert rendered["target_id"] == CLI_PROFILE_ID_PLACEHOLDER
    references = {
        "session_ids": [public_ids["session_id"], _NIF],
        "reactivated_grants": [public_ids["grant_id"], _OBJECT_KEY],
    }
    assert redact_structured_for_cli_output(references) == {
        "session_ids": [public_ids["session_id"], "sha256:1c9f9632"],
        "reactivated_grants": [public_ids["grant_id"], CLI_OBJECT_KEY_PLACEHOLDER],
    }

    sensitive_non_ids = {
        "request_id": _NIF,
        "grant_id": f"Bearer {_JWT}",
        "key_id": _OBJECT_KEY,
        "credential_reference": _URL,
        "session_id": f"{_PROFILE_ID}/suffix",
    }
    redacted = redact_structured_for_cli_output(sensitive_non_ids)

    assert redacted["request_id"] == "sha256:1c9f9632"
    assert "token:sha256:" in redacted["grant_id"]
    assert redacted["key_id"] == CLI_OBJECT_KEY_PLACEHOLDER
    assert redacted["credential_reference"] == "https://example.test"
    assert redacted["session_id"] != sensitive_non_ids["session_id"]


def test_cli_output_keeps_a_record_uuid_public_by_its_field_and_a_profile_id_redacted() -> None:
    """An asset id minted as a UUID is a record id; the same shape under a profile field is not."""
    asset_id = "5f0c2a4e-9b1d-4e7a-8c3f-2d6b7a1e9c04"
    payload = {
        "profile_id": _PROFILE_ID,
        "bucket_id": _PROFILE_ID,
        "target_id": _PROFILE_ID,
        "rows": [{"asset_id": asset_id, "name": "Torno"}, {"asset_id": _NIF_SHAPED_UUID, "name": "Fresa"}],
        "movement_ids": [asset_id],
        "notes": _PROFILE_ID,
    }

    rendered = redact_structured_for_cli_output(payload)

    assert rendered["rows"] == [
        {"asset_id": asset_id, "name": "Torno"},
        {"asset_id": _NIF_SHAPED_UUID, "name": "Fresa"},
    ]
    assert rendered["movement_ids"] == [asset_id]
    assert rendered["profile_id"] == CLI_PROFILE_ID_PLACEHOLDER
    assert rendered["bucket_id"] == CLI_BUCKET_ID_PLACEHOLDER
    assert rendered["target_id"] == CLI_PROFILE_ID_PLACEHOLDER
    assert rendered["notes"] == CLI_PROFILE_ID_PLACEHOLDER
    # A record field still redacts a value that is not a record UUID.
    assert redact_structured_for_cli_output({"asset_id": _NIF})["asset_id"] == "sha256:1c9f9632"


def test_cli_text_keeps_only_the_record_uuids_its_typed_result_names() -> None:
    """A text row prints an asset id bare; only the result's own record ids survive there."""
    asset_id = "5f0c2a4e-9b1d-4e7a-8c3f-2d6b7a1e9c04"
    public = public_cli_uuid_references(
        {"rows": [{"asset_id": asset_id}, {"asset_id": _NIF_SHAPED_UUID}], "profile_id": _PROFILE_ID},
    )

    assert public == frozenset({asset_id, _NIF_SHAPED_UUID})
    assert redact_for_cli_output(f"{asset_id}\tTorno\tactive", public_uuids=public) == f"{asset_id}\tTorno\tactive"
    assert redact_for_cli_output(f"{_NIF_SHAPED_UUID}\tFresa", public_uuids=public) == f"{_NIF_SHAPED_UUID}\tFresa"
    assert redact_for_cli_output(f"{_PROFILE_ID}\t{asset_id}", public_uuids=public) == (
        f"{CLI_PROFILE_ID_PLACEHOLDER}\t{asset_id}"
    )
    assert redact_for_cli_output(f"profile_id={asset_id}", public_uuids=public) == (
        f"profile_id={CLI_PROFILE_ID_PLACEHOLDER}"
    )
    # Without the result's record ids, a bare UUID still reads as a profile id.
    assert redact_for_cli_output(f"{asset_id}\tTorno") == f"{CLI_PROFILE_ID_PLACEHOLDER}\tTorno"


def test_cli_output_text_bucket_id_tabular_heuristic_cases() -> None:
    """Headers pass through, but genuine ``key<TAB>value`` rows still redact."""

    for line, expected, forbidden in (
        (
            "filing_record_id\tbucket_id\tmodelo\tyear\tperiod\tstatus\tfiled_at\tfiled_by",
            "filing_record_id\tbucket_id\tmodelo\tyear\tperiod\tstatus\tfiled_at\tfiled_by",
            (CLI_BUCKET_ID_PLACEHOLDER,),
        ),
        (
            f"bucket_id\t{_PROFILE_ID}",
            f"bucket_id\t{CLI_BUCKET_ID_PLACEHOLDER}",
            (_PROFILE_ID,),
        ),
    ):
        rendered = redact_for_cli_output(line)

        assert rendered == expected
        for fragment in forbidden:
            assert fragment not in rendered


def test_cli_output_history_row_redacts_nif_shaped_uuid_as_one_identifier() -> None:
    """A bare history-row UUID becomes one profile placeholder before NIF redaction."""

    line = f"2026-01-01T00:00:00+00:00\tCREATED\tPROFILE\t{_NIF_SHAPED_UUID}\toperator"

    rendered = redact_for_cli_output(line)

    assert rendered == (f"2026-01-01T00:00:00+00:00\tCREATED\tPROFILE\t{CLI_PROFILE_ID_PLACEHOLDER}\toperator")
    assert "sha256:<profile-id>" not in rendered


def test_cli_output_reveal_identifiers_unredacts_only_profile_and_bucket() -> None:
    """The reveal opt-out exposes profile/bucket ids but keeps PII and keys redacted."""

    line = " ".join(
        (
            f"profile_id={_PROFILE_ID}",
            f"bucket_id\t{_PROFILE_ID}",
            f"nif={_NIF}",
            f"object_key={_OBJECT_KEY}",
            f"url={_URL}",
        ),
    )

    revealed_text = redact_for_cli_output(line, reveal_identifiers=True)

    assert f"profile_id={_PROFILE_ID}" in revealed_text
    assert f"bucket_id\t{_PROFILE_ID}" in revealed_text
    assert CLI_PROFILE_ID_PLACEHOLDER not in revealed_text
    assert CLI_BUCKET_ID_PLACEHOLDER not in revealed_text
    # Identity, secure-object keys, and URL paths stay redacted regardless.
    assert _NIF not in revealed_text
    assert "sha256:" in revealed_text
    assert _OBJECT_KEY not in revealed_text
    assert CLI_OBJECT_KEY_PLACEHOLDER in revealed_text
    assert "private/path" not in revealed_text

    payload = {
        "profile_id": _PROFILE_ID,
        "bucket_id": _PROFILE_ID,
        "object_key": _OBJECT_KEY,
        "tax_id": _NIF,
        "taxId": _NIF,
        "callback": _URL,
        "modelo": "130",
    }

    default_redacted = redact_structured_for_cli_output(payload)
    revealed_structured = redact_structured_for_cli_output(payload, reveal_identifiers=True)

    assert default_redacted["profile_id"] == CLI_PROFILE_ID_PLACEHOLDER
    assert default_redacted["bucket_id"] == CLI_BUCKET_ID_PLACEHOLDER

    assert revealed_structured["profile_id"] == _PROFILE_ID
    assert revealed_structured["bucket_id"] == _PROFILE_ID
    assert revealed_structured["modelo"] == "130"
    # Object key, tax id, and URL stay redacted in the reveal path.
    assert revealed_structured["object_key"] == CLI_OBJECT_KEY_PLACEHOLDER
    revealed_tax_id = revealed_structured["tax_id"]
    assert isinstance(revealed_tax_id, str)
    assert revealed_tax_id != _NIF
    assert revealed_tax_id.startswith("sha256:")
    revealed_camel_tax_id = revealed_structured["taxId"]
    assert isinstance(revealed_camel_tax_id, str)
    assert revealed_camel_tax_id != _NIF
    assert revealed_camel_tax_id.startswith("sha256:")
    assert revealed_structured["callback"] == "https://example.test"

    text = redact_for_cli_output(
        f"bucket_id\t{_NIF_SHAPED_UUID} nif={_NIF}",
        reveal_identifiers=True,
    )
    assert f"bucket_id\t{_NIF_SHAPED_UUID}" in text
    assert "sha256:e03f" not in text  # the NIF-hash of the UUID segment
    assert "nif=sha256:" in text  # the genuine NIF is still hashed

    structured = redact_structured_for_cli_output(
        {"bucket_id": _NIF_SHAPED_UUID, "profile_id": _NIF_SHAPED_UUID},
        reveal_identifiers=True,
    )
    assert structured == {"bucket_id": _NIF_SHAPED_UUID, "profile_id": _NIF_SHAPED_UUID}


# ── entity tax identity (CIF) ───────────────────────────────────────────────


def _expected_sha256_prefix(value: str) -> str:
    """Derive the documented ``SHA256_PREFIX`` form independently of the rules.

    Computed here from the strategy's stated contract — the first eight hex
    characters of the value's SHA-256 digest — rather than copied from an
    observed run, so a change to how the redactor derives the digest fails
    this test instead of being ratified by it.
    """
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:8]}"


def test_cli_output_hashes_an_entity_tax_identity() -> None:
    """A sociedad's CIF is hashed exactly as a natural person's NIF is.

    The two arrive on the same field (``identity.tax_id``) and reach the
    same export header, so protecting one and not the other would make the
    operator's entity type decide their privacy.
    """
    for cif in (_CIF, _CIF.lower(), _CIF_OTHER):
        redacted = redact_for_cli_output(f"tax_id={cif}")
        assert cif not in redacted
        assert redacted == f"tax_id={_expected_sha256_prefix(cif)}"


def test_cli_output_leaves_a_cif_shaped_document_reference_verbatim() -> None:
    """A lookalike that fails its check character is not an identity.

    The CIF shape is letter-led over fifteen letters, which is also the
    shape of an ordinary document reference. Hashing those would make a
    ledger row unidentifiable to the operator to protect nothing, so the
    check character is what admits a match.
    """
    for lookalike in (_CIF_LOOKALIKE, "B12345678", "A12345678"):
        assert redact_for_cli_output(f"ref={lookalike}") == f"ref={lookalike}"


# ── bank accounts ───────────────────────────────────────────────────────────


def test_cli_output_hashes_a_bank_account_in_any_country() -> None:
    """An IBAN is hashed whether the account is Spanish or foreign.

    Foreign accounts are declarable in this domain, so an ES-only arm would
    protect the domestic case and leak the one a taxpayer holds abroad.
    """
    for iban in (_IBAN_ES, _IBAN_DE, _IBAN_GB):
        redacted = redact_for_cli_output(f"cuenta={iban}")
        assert iban not in redacted
        assert redacted == f"cuenta={_expected_sha256_prefix(iban)}"


def test_a_boe_citation_survives_the_funnel_untouched() -> None:
    """A legal citation must reach the operator intact.

    The standing negative control for every identifier pattern here, not an
    incidental case: a citation is how an operator checks the law behind a
    number, and a pattern wide enough to hash one is too wide by definition.

    A citation is held out by SHAPE rather than by any checksum -- it never
    matches in the first place -- so this case guards against a future
    widening of the pattern itself, which is a different failure from the
    checksum gate the next test covers.
    """
    assert redact_for_cli_output(f"ref={_BOE_CITATION}") == f"ref={_BOE_CITATION}"
    assert redact_for_cli_output(f"see {_BOE_CITATION} art. 29") == f"see {_BOE_CITATION} art. 29"


def test_bank_account_lookalikes_that_fail_the_checksum_survive() -> None:
    """The mod-97 gate, not the shape, is what admits a bank account.

    Both survivors carry the IBAN shape exactly: one is a real 32-character
    hex digest taken from the bundled corpus, the other has check digits that
    fail mod-97. A shape-only pattern would hash each into unidentifiability,
    which is the cost that made matching on the checksum worth it.
    """
    for survivor in (_IBAN_BAD_CHECKSUM, _HEX_DIGEST):
        assert redact_for_cli_output(f"ref={survivor}") == f"ref={survivor}"


def test_redacting_an_already_redacted_line_changes_nothing() -> None:
    """Redaction is idempotent, which the LLM cache relies on when re-read.

    A digest that a later rule matched again would corrupt a stored payload
    on every subsequent read, so the property is asserted rather than assumed.
    """
    line = f"nif={_NIF} cif={_CIF} iban={_IBAN_ES} ref={_BOE_CITATION}"
    once = redact_for_cli_output(line)
    assert redact_for_cli_output(once) == once
    for raw in (_NIF, _CIF, _IBAN_ES):
        assert raw not in once
    assert _BOE_CITATION in once


def test_cif_rule_is_enrolled_in_every_policy_that_carries_the_nif_rule() -> None:
    """Enrolment is the only thing that makes a rule reachable.

    A rule resolves through the policy's ``redaction_rules`` name tuple, so
    a rule declared but never enrolled is inert everywhere.
    """
    for sensitivity in SensitivityClass:
        names = {rule.name for rule in default_rules_for_class(sensitivity)}
        if "nif-hash" in names:
            assert "cif-hash" in names, f"{sensitivity.name} hashes a NIF but not a CIF"
            assert "iban-hash" in names, f"{sensitivity.name} hashes a NIF but not a bank account"


def test_structured_redaction_hashes_a_cif_leaf() -> None:
    """The structured path is the one that reaches persisted artefacts.

    The LLM disk cache redacts through this path before materializing its
    JSON file, so a leaf the rules miss is written to disk in cleartext.
    """
    redacted = redact_structured(
        {
            "party_tax_id": _CIF,
            "refund_iban": _IBAN_ES,
            "note": f"invoice {_CIF_LOOKALIKE} under {_BOE_CITATION}",
        },
        rules=default_rules_for_class(SensitivityClass.DIAGNOSTIC),
    )
    assert redacted == {
        "party_tax_id": _expected_sha256_prefix(_CIF),
        "refund_iban": _expected_sha256_prefix(_IBAN_ES),
        "note": f"invoice {_CIF_LOOKALIKE} under {_BOE_CITATION}",
    }


def test_structured_redaction_hashes_a_tax_id_written_as_a_mapping_key() -> None:
    """A key is as readable as a value once the JSON is on disk.

    A dict key derived from taxpayer data must be redacted as a value is.
    Otherwise it is written into the persisted artefact in cleartext while
    the value beside it is hashed.
    """
    redacted = redact_structured(
        {_NIF: "seen", _IBAN_ES: {"nested": _CIF}},
        rules=default_rules_for_class(SensitivityClass.DIAGNOSTIC),
    )
    assert redacted == {
        _expected_sha256_prefix(_NIF): "seen",
        _expected_sha256_prefix(_IBAN_ES): {"nested": _expected_sha256_prefix(_CIF)},
    }
    assert _NIF not in repr(redacted)
    assert _IBAN_ES not in repr(redacted)


def test_structured_redaction_keeps_two_colliding_keys_distinct() -> None:
    """A redacted log must not lose an entry to a key collision.

    Hashing rules keep distinct inputs distinct, but the collapsing
    strategies do not: ``HOST_ONLY`` maps every URL sharing a host onto
    that host, and ``ELLIPSIS`` maps every match onto one string. Letting
    the second key overwrite the first would silently drop a record from
    a diagnostic artefact, so the duplicate is suffixed instead.
    """
    host_only = RedactionRule(
        name="host-only",
        pattern=r"https?://\S+",
        strategy=RedactionStrategy.HOST_ONLY,
    )
    redacted = redact_structured(
        {"https://aeat.es/expediente/a": 1, "https://aeat.es/expediente/b": 2},
        rules=(host_only,),
    )
    assert len(redacted) == 2, f"a colliding key overwrote another entry: {redacted}"
    assert set(redacted.values()) == {1, 2}

    ellipsis = RedactionRule(name="ellipsis", pattern=r"secret-\w+", strategy=RedactionStrategy.ELLIPSIS)
    collapsed = redact_structured({"secret-alpha": 1, "secret-beta": 2}, rules=(ellipsis,))
    assert len(collapsed) == 2, f"a colliding key overwrote another entry: {collapsed}"


def test_iso_instant_survives_the_diagnostic_funnel_unchanged() -> None:
    """A serialised UTC timestamp is not a tax identity.

    ``model_dump(mode="json")`` writes the ``Z``-suffixed fractional form, and
    its seconds-plus-microseconds field is a valid NIF by shape AND by check
    character.
    """
    rules = default_rules_for_class(SensitivityClass.DIAGNOSTIC)

    for stamp in (
        "2026-08-08T09:32:12.345678Z",
        "2026-08-08T09:32:12.345678+00:00",
        "2026-08-08T09:32:12Z",
        "2026-08-08 09:32:12.345678Z",
    ):
        assert redact(stamp, rules=rules) == stamp, f"the funnel corrupted the timestamp {stamp!r}"


def test_identities_beside_a_timestamp_are_still_redacted() -> None:
    """Positive control: the exemption covers the stamp, not the line."""
    rules = default_rules_for_class(SensitivityClass.DIAGNOSTIC)

    line = "2026-08-08T09:32:12.345678Z declarante 12345678Z presented the filing"
    redacted = redact(line, rules=rules)

    assert "2026-08-08T09:32:12.345678Z" in redacted, "the timestamp must survive"
    assert "12345678Z" not in redacted, "a real identity beside a timestamp must still be redacted"
    assert "sha256:" in redacted, "the identity must be replaced by its hash"


#: A profile id whose inner groups (``bf82-490d-a09d``) read as a prefixed IVA
#: number to the wide scan.
_IVA_SHAPED_UUID = "7c150b93-bf82-490d-a09d-747b58b055e7"


@pytest.mark.parametrize("profile_id", (_IVA_SHAPED_UUID, _NIF_SHAPED_UUID))
@pytest.mark.parametrize("sensitivity", (SensitivityClass.AUDIT, SensitivityClass.DIAGNOSTIC))
def test_a_profile_id_survives_the_diagnostic_funnel_whole(profile_id: str, sensitivity: SensitivityClass) -> None:
    """A UUID is an opaque identifier, not a tax identity.

    Its groups must pass through unhashed, so no identity arm may match inside
    one.
    """
    rules = default_rules_for_class(sensitivity)

    assert redact(f"profile {profile_id} refused", rules=rules) == f"profile {profile_id} refused"


def test_identities_and_urls_beside_a_profile_id_are_still_redacted() -> None:
    """Positive control: the exemption covers the UUID, not its line or a URL around it."""
    rules = default_rules_for_class(SensitivityClass.AUDIT)

    line = f"{_IVA_SHAPED_UUID} {_NIF} DE811234567 https://example.test/s/{_IVA_SHAPED_UUID}?token=x"
    redacted = redact(line, rules=rules)

    assert redacted.startswith(f"{_IVA_SHAPED_UUID} "), "the leading profile id must survive"
    assert _NIF not in redacted
    assert "DE811234567" not in redacted
    assert redacted.endswith(" https://example.test"), "a URL embedding a UUID is still reduced to its host"


@pytest.mark.parametrize(
    "path",
    (
        f"/data/cadrumo/buckets/{_PROFILE_ID}/profile.db",
        rf"C:\data\cadrumo\keystore\{_PROFILE_ID}",
        f"/data/cadrumo/profile-custody-holds/owner/{_PROFILE_ID}/hold.toml",
    ),
)
def test_a_profile_id_inside_custody_storage_is_masked(path: str) -> None:
    """The custody directories are named by the profile they hold."""
    rendered = redact_for_cli_output(f"log written to {path}")

    assert _PROFILE_ID not in rendered
    assert CLI_PROFILE_ID_PLACEHOLDER in rendered


@pytest.mark.parametrize(
    "path",
    (
        f"/home/op/exports/{_PROFILE_ID}/backup.cadrumo-bucket.tar.gz",
        rf"C:\Users\op\AppData\Local\Temp\{_PROFILE_ID}\repair.log",
        f"/data/cadrumo/profile-custody-holds/{_PROFILE_ID}",
    ),
)
def test_a_uuid_the_operator_chose_for_a_directory_survives(path: str) -> None:
    """An operator path is only useful if it still names a real place.

    The hold root itself is not an owner directory, so a UUID
    directly beneath it with nothing further is not treated as one either.
    """
    assert redact_for_cli_output(f"written to {path}") == f"written to {path}"
