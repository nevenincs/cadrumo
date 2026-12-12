"""Canonical audit evidence for an export recorded in a disposable sandbox.

An audit event correctly names its real absolute destination. Its hash can only
be made portable after verifying that complete event, never by masking an ID.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, JsonValue, ValidationError

from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import derive_ledger_export_id
from cadrumo.application.modelo.export_cited_values import EXPORT_CITED_VALUES_DIGEST_KEY
from cadrumo.application.modelo.export_contracts import ModeloExportAccountReference
from cadrumo.application.modelo.export_projection import (
    ModeloIvaWalletDecisionPublicProvenance,
    ModeloPriorDomiciliationPublicProvenance,
)
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.hashing import canonical_json_bytes, content_hash_hex
from cadrumo.core.hex import Hex64Str
from cadrumo.core.models import STRICT_FROZEN_CONFIG
from cadrumo.core.payment_election import PaymentElection
from cadrumo.core.refund_election import RefundElection
from cadrumo.core.result_disposition import ResultDisposition, result_disposition_offers_refund_election
from cadrumo.domain.buckets.event import BucketEventObjectType, BucketEventType, derive_bucket_event_id
from cadrumo.domain.calculations.registry.ids import RevisionId
from cadrumo.domain.modelos.work_unit import derive_work_unit_id

_EVIDENCE_PROOF_DESTINATION = "<verified-export-destination>"


class _RowIdentity(BaseModel):
    model_config = STRICT_FROZEN_CONFIG
    transaction_id: Hex64Str


class _ExportEvidence(BaseModel):
    """Only the finite public facts used by the canonical export event."""

    model_config = STRICT_FROZEN_CONFIG
    bucket_id: str
    export_id: Hex64Str
    export_format: ExportSerializationFormat
    sha256: Hex64Str
    output_path: str
    row_count: int = Field(ge=0)
    byte_size: int = Field(ge=0)
    bucket_event_ids: list[Hex64Str] = Field(min_length=1, max_length=1)
    rows: list[_RowIdentity]


class ModeloExportEvidence(BaseModel):
    """Public BOE and XML receipt coordinates that reconstruct their audit payload.

    The account a fichero carries is projected as its role and own-account
    identity, never its material, exactly as the event records it. Other
    unprojected payload branches cannot pass the exact event derivation below;
    their event IDs remain visible in comparison.
    """

    model_config = STRICT_FROZEN_CONFIG
    operation: Literal["modelo.export"]
    bucket_id: str
    work_unit_id: Hex64Str
    calculation_revision_id: Hex64Str
    modelo: str = Field(min_length=1, max_length=8)
    filing_year: int
    period: PublicPeriod
    output_path: str
    byte_size: int = Field(ge=0)
    file_sha256: Hex64Str
    format: Literal["fichero-boe", "xml-dictionary"]
    bucket_event_id: Hex64Str
    resolved_result_disposition: ResultDisposition | None
    payment_election: PaymentElection | None
    refund_election: RefundElection | None
    prior_domiciliation_election: ModeloPriorDomiciliationPublicProvenance
    selected_account: ModeloExportAccountReference | None = None
    iva_wallet_decision_provenance: ModeloIvaWalletDecisionPublicProvenance | None = None


def _option(argv: tuple[str, ...], name: str) -> str | None:
    value = None
    for index, argument in enumerate(argv):
        if argument == name and index + 1 < len(argv):
            value = argv[index + 1]
        elif argument.startswith(name + "="):
            value = argument[len(name) + 1 :]
    return value


def _export_work_unit_argument(argv: tuple[str, ...]) -> str | None:
    """Read only the enrolled exact-ID position immediately after the export verb."""
    for index in range(len(argv) - 2):
        if argv[index : index + 3] == ("app", "modelo", "export"):
            tail = argv[index + 3 :]
            return tail[0] if tail and not tail[0].startswith("--") else None
    return None


def modelo_export_selector_matches(
    evidence: ModeloExportEvidence,
    *,
    argv: tuple[str, ...],
    profile_id: str,
    registry_revision_id: RevisionId | None = None,
) -> bool:
    """Bind either enrolled selector form to the receipt's actual filing target.

    Exact IDs replace the visible flags only when both IDs agree and the work
    identity can be independently derived from the law-selected registry revision.
    """
    coordinates = tuple(_option(argv, name) for name in ("--modelo", "--year", "--period"))
    calculation_revision = _option(argv, "--revision")
    if not _modelo_revision_matches(evidence, calculation_revision):
        return False
    work_unit = _export_work_unit_argument(argv)
    if work_unit is None:
        return coordinates == (
            evidence.modelo,
            str(evidence.filing_year),
            evidence.period.to_period().registry_token,
        )
    if (
        any(value is not None for value in coordinates)
        or _option(argv, "--registry-revision") is not None
        or calculation_revision is None
        or work_unit != evidence.work_unit_id
        or registry_revision_id is None
    ):
        return False
    return evidence.work_unit_id == derive_work_unit_id(
        bucket_id=profile_id,
        modelo=evidence.modelo,
        filing_year=evidence.filing_year,
        period=evidence.period.to_period(),
        revision_id=registry_revision_id,
    )


def _modelo_revision_matches(evidence: ModeloExportEvidence, revision: str | None) -> bool:
    return evidence.period.filing_year == evidence.filing_year and (
        revision is None or revision == evidence.calculation_revision_id
    )


def normalise_ledger_export_evidence(
    document: dict[str, JsonValue],
    *,
    argv: tuple[str, ...],
    profile_id: str,
    instant: datetime,
    workdir: str,
    destination_token: str,
) -> dict[str, JsonValue]:
    """Rename a verified sandbox destination in the event's canonical hash.

    Invalid, foreign or incomplete evidence remains byte-exact. Every public
    result field and the command arguments still participate in comparison.
    """
    result = document.get("result")
    if document.get("command") != "ledger.export" or not isinstance(result, dict):
        return document
    authored = _option(argv, "--output")
    if authored is None or result.get("output_path") != str(Path(authored)):
        return document
    root = Path(workdir)
    destination = (root / authored).absolute()
    checked = _ledger_evidence(result, root, destination)
    if checked is None:
        return document
    evidence, relative = checked
    if not _ledger_identity_matches(evidence, profile_id):
        return document
    ids = tuple(row.transaction_id for row in evidence.rows)
    if evidence.export_id != derive_ledger_export_id(
        bucket_id=profile_id, export_format=evidence.export_format.value, sha256=evidence.sha256, transaction_ids=ids
    ):
        return document
    payload = _ledger_event_payload(evidence, ids, argv, destination)

    def event_id(event_payload: dict[str, str]) -> str:
        return derive_bucket_event_id(
            bucket_id=profile_id,
            event_type=BucketEventType.LEDGER_TRANSACTION_EXPORTED,
            occurred_at=instant,
            actor=_option(argv, "--actor") or profile_id,
            object_type=BucketEventObjectType.LEDGER_EXPORT,
            object_id=evidence.export_id,
            payload=event_payload,
        )

    if evidence.bucket_event_ids != [event_id(payload)]:
        return document
    canonical = event_id({**payload, "output_path": destination_token + "/" + relative.as_posix()})
    return {**document, "result": {**result, "bucket_event_ids": [canonical]}}


def _ledger_identity_matches(evidence: _ExportEvidence, profile_id: str) -> bool:
    return evidence.bucket_id in {profile_id, "<bucket-id>"} and evidence.row_count == len(evidence.rows)


def _ledger_event_payload(
    evidence: _ExportEvidence, ids: tuple[str, ...], argv: tuple[str, ...], destination: Path
) -> dict[str, str]:
    include_inactive = False
    for argument in argv:
        if argument in {"--include-inactive", "--no-include-inactive"}:
            include_inactive = argument == "--include-inactive"
    payload = {
        "source_command": "aeat app ledger export",
        "export_format": evidence.export_format.value,
        "include_inactive": str(include_inactive).lower(),
        "row_count": str(evidence.row_count),
        "byte_size": str(evidence.byte_size),
        "sha256": evidence.sha256,
        "output_path": str(destination),
        "transaction_ids_sha256": content_hash_hex(ids),
        "first_transaction_id": ids[0] if ids else "",
        "last_transaction_id": ids[-1] if ids else "",
    }

    return payload


def _ledger_evidence(
    result: dict[str, JsonValue], root: Path, destination: Path
) -> tuple[_ExportEvidence, Path] | None:
    try:
        relative = destination.resolve().relative_to(root.resolve())
        rows = result.get("rows")
        if not isinstance(rows, list):
            return None
        identities: list[dict[str, JsonValue]] = []
        for row in rows:
            if not isinstance(row, dict):
                return None
            identities.append({"transaction_id": row.get("transaction_id")})
        evidence = _ExportEvidence.model_validate_json(
            canonical_json_bytes(
                {**{key: result[key] for key in _ExportEvidence.model_fields if key != "rows"}, "rows": identities},
            ),
        )
    except (KeyError, ValueError, ValidationError, OSError):
        return None
    return evidence, relative


def normalise_modelo_export_evidence(
    document: dict[str, JsonValue],
    *,
    argv: tuple[str, ...],
    profile_id: str,
    instant: datetime,
    workdir: str,
    destination_token: str,
    cited_values_digest: str | None,
) -> dict[str, JsonValue]:
    """Tokenize only a destination bound to the complete real modelo event.

    This preserves the real production event identity. Invalid evidence,
    outside destinations and unprojected payload branches stay unnormalized.
    ``cited_values_digest`` is the production digest of the values the file
    cites, read while the sandbox was open: the receipt does not carry it, yet
    the event identity does.
    """
    result = document.get("result")
    if document.get("command") != "modelo.export" or not isinstance(result, dict):
        return document
    authored = _option(argv, "--output")
    if authored is None:
        return document
    parsed = _modelo_evidence(result, workdir, authored)
    if parsed is None:
        return document
    evidence, destination, relative = parsed
    actor = _modelo_valid_actor(evidence, destination, argv, profile_id, document)
    if actor is None:
        return document
    payload = _modelo_event_payload(evidence, cited_values_digest)
    if payload is None or cited_values_digest is None:
        return document

    def event_id(event_payload: dict[str, str]) -> str:
        return derive_bucket_event_id(
            bucket_id=profile_id,
            event_type=BucketEventType.MODELO_EXPORTED,
            occurred_at=instant,
            actor=actor,
            object_type=BucketEventObjectType.CALCULATION_REVISION,
            object_id=evidence.calculation_revision_id,
            payload=event_payload,
        )

    if evidence.bucket_event_id != event_id(payload):
        return document
    canonical = event_id({**payload, "output_path": destination_token + "/" + relative.as_posix()})
    return {**document, "result": {**result, "bucket_event_id": canonical}}


def modelo_export_recorded_event(
    document: dict[str, JsonValue],
    *,
    argv: tuple[str, ...],
    profile_id: str,
    workdir: str,
) -> tuple[ModeloExportEvidence, str, dict[str, str]] | None:
    """The export a modelo receipt reports, its actor, and the event payload before its cited-values digest.

    ``None`` when the document is not a verified export of this sandbox: the
    same refusals as :func:`normalise_modelo_export_evidence`, short of the
    event identity, which needs the digest this payload is read to obtain.
    """
    result = document.get("result")
    authored = _option(argv, "--output")
    if document.get("command") != "modelo.export" or not isinstance(result, dict) or authored is None:
        return None
    parsed = _modelo_evidence(result, workdir, authored)
    if parsed is None:
        return None
    evidence, destination, _ = parsed
    actor = _modelo_valid_actor(evidence, destination, argv, profile_id, document)
    payload = _modelo_event_payload(evidence, None)
    if actor is None or payload is None:
        return None
    return evidence, actor, payload


def _modelo_valid_actor(
    evidence: ModeloExportEvidence,
    destination: Path,
    argv: tuple[str, ...],
    profile_id: str,
    document: dict[str, JsonValue],
) -> str | None:
    if evidence.bucket_id not in {profile_id, "<bucket-id>"} or evidence.output_path != str(destination):
        return None
    try:
        registry_revision_id = _modelo_registry_revision(evidence, argv)
    except CadrumoError:
        return None
    if not modelo_export_selector_matches(
        evidence, argv=argv, profile_id=profile_id, registry_revision_id=registry_revision_id
    ):
        return None
    actor = _option(argv, "--actor") or document.get("active_profile") or profile_id
    return actor if isinstance(actor, str) else None


def _modelo_evidence(
    result: dict[str, JsonValue], workdir: str, authored: str
) -> tuple[ModeloExportEvidence, Path, Path] | None:
    try:
        root = Path(workdir).resolve()
        destination = (root / authored).resolve()
        relative = destination.relative_to(root)
        evidence = ModeloExportEvidence.model_validate_json(
            canonical_json_bytes({key: result[key] for key in ModeloExportEvidence.model_fields if key in result}),
        )
    except (ValueError, ValidationError, OSError):
        return None
    return evidence, destination, relative


def _modelo_registry_revision(evidence: ModeloExportEvidence, argv: tuple[str, ...]) -> RevisionId | None:
    if _export_work_unit_argument(argv) is None:
        return None
    from cadrumo.application.modelo.work_addressing import law_selected_revision_for_work_target
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

    with bundled_indexed_authority().operation() as operation:
        return law_selected_revision_for_work_target(
            modelo=evidence.modelo,
            filing_year=evidence.filing_year,
            period=evidence.period.to_period(),
            operation=operation,
        )


def _modelo_event_payload(evidence: ModeloExportEvidence, cited_values_digest: str | None) -> dict[str, str] | None:
    payload = {
        "calculation_revision_id": evidence.calculation_revision_id,
        "work_unit_id": evidence.work_unit_id,
        "output_path": evidence.output_path,
        "byte_size": str(evidence.byte_size),
        "file_sha256": evidence.file_sha256,
        "format": evidence.format,
        "modelo": evidence.modelo,
        "filing_year": str(evidence.filing_year),
        "period": evidence.period.to_period().registry_token,
        "prior_domiciliation_election": evidence.prior_domiciliation_election.election.value,
    }
    disposition = evidence.resolved_result_disposition
    if disposition is not None:
        payload["resolved_result_disposition"] = disposition.value
    if disposition in {
        ResultDisposition.INGRESO,
        ResultDisposition.DOMICILIACION,
        ResultDisposition.CUENTA_CORRIENTE_INGRESO,
    }:
        if evidence.payment_election is None:
            return None
        payload["payment_election"] = evidence.payment_election.value
    if disposition in {
        ResultDisposition.COMPENSACION,
        ResultDisposition.DEVOLUCION,
        ResultDisposition.CUENTA_CORRIENTE_DEVOLUCION,
        ResultDisposition.DEVOLUCION_TRANSFERENCIA_EXTRANJERO,
    } and result_disposition_offers_refund_election(evidence.modelo):
        if evidence.refund_election is None:
            return None
        payload["refund_election"] = evidence.refund_election.value
    account = evidence.selected_account
    if account is not None:
        payload["selected_account_role"] = account.role.value
        if account.own_account_id is not None:
            payload["selected_own_account_id"] = account.own_account_id
    _add_modelo_provenance(payload, evidence)
    if cited_values_digest is not None:
        payload[EXPORT_CITED_VALUES_DIGEST_KEY] = cited_values_digest
    return payload


def _add_modelo_provenance(payload: dict[str, str], evidence: ModeloExportEvidence) -> None:
    prior = evidence.prior_domiciliation_election
    if prior.baseline_filing_record_id is not None:
        payload.update(
            {
                "prior_domiciliation_baseline_filing_record_id": prior.baseline_filing_record_id,
                "prior_domiciliation_baseline_evidence_reference_id": prior.baseline_evidence_reference_id or "",
                "prior_domiciliation_baseline_result_disposition": (
                    prior.baseline_result_disposition.value if prior.baseline_result_disposition is not None else ""
                ),
                "prior_domiciliation_baseline_source_header_locator": prior.baseline_source_header_locator or "",
            },
        )
    wallet = evidence.iva_wallet_decision_provenance
    if wallet is not None:
        payload.update(
            {
                "iva_wallet_decision_ref": wallet.decision_ref,
                "iva_wallet_selected_authority": wallet.selected_authority,
                "iva_wallet_divergence": wallet.divergence,
                "iva_wallet_target_year": str(wallet.target_year),
                "iva_wallet_target_period": wallet.target_period.to_period().registry_token,
                "iva_wallet_authority_source_kinds": ",".join(wallet.authority_source_kinds),
                "iva_wallet_authority_source_refs": ",".join(wallet.authority_source_refs),
            },
        )


def _modelo_problem_result(document: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
    result = document.get("result")
    if (
        document.get("command") != "modelo.export"
        or not isinstance(result, dict)
        or result.get("format") not in ("fichero-boe", "xml-dictionary")
    ):
        return None
    return result


def modelo_export_evidence_problem(
    document: dict[str, JsonValue],
    *,
    argv: tuple[str, ...],
    profile_id: str,
    instant: datetime,
    workdir: str,
    cited_values_digest: str | None,
) -> str | None:
    """Verify live BOE and XML evidence before release-dependent fields are masked.

    The central release mask legitimately permits another product version's
    file digest. It cannot establish that this run's digest and event describe
    its actual artifact. Unsupported private event branches remain an explicit
    evidence failure rather than disappearing through that mask.
    """
    result = _modelo_problem_result(document)
    if result is None:
        return None
    label = "fichero" if result["format"] == "fichero-boe" else "XML"
    verified = normalise_modelo_export_evidence(
        document,
        argv=argv,
        profile_id=profile_id,
        instant=instant,
        workdir=workdir,
        destination_token=_EVIDENCE_PROOF_DESTINATION,
        cited_values_digest=cited_values_digest,
    )
    if verified is document:
        return f"{label} receipt does not prove its canonical export event and sandbox destination"
    try:
        evidence = ModeloExportEvidence.model_validate_json(
            canonical_json_bytes({key: result[key] for key in ModeloExportEvidence.model_fields if key in result}),
        )
        artifact = Path(evidence.output_path)
        if artifact.stat().st_size != evidence.byte_size:
            return f"{label} artifact size differs from its export receipt"
        with artifact.open("rb") as stream:
            actual_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except (ValidationError, ValueError, OSError):
        return f"{label} export artifact cannot be verified"
    if actual_digest != evidence.file_sha256:
        return f"{label} artifact digest differs from its export receipt"
    return None
