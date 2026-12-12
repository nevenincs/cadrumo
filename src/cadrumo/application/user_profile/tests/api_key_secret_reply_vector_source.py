"""Author the key acts' secret reply vectors and write them where the native readers include them.

Each vector is one settled key act as the runtime frames it on the person's
desktop connection: the ``operation_projected`` document, built by the same
models and frame encoder the runtime writes it with, naming
``secret_byte_count``, and the one secret frame that follows it, built by the
act's own encoder. The key is synthetic. The Rust relay and the desktop host
include the same file from the native tree, which the desktop host's build
copies whole, so a reply the runtime sends is a reply they must read.

Regenerate with ``uv run --no-sync python -m cadrumo.application.user_profile.tests.api_key_secret_reply_vector_source``;
pass ``--check`` to fail when the file differs from fresh output.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

from cadrumo.application.operations.contract_manifest import OPERATION_CONTRACT_MANIFEST_PARTS
from cadrumo.application.operations.frontend_requests import OperationResultProjectionSuccessV1
from cadrumo.application.user_profile.agent_client_configurations import DOOR_DEFAULT_ADDRESS
from cadrumo.application.user_profile.api_key_administration import (
    API_KEY_ADD_DEFINITION_ID,
    API_KEY_DISPLAY_DEFINITION_ID,
    ApiKeyAddProjection,
    ApiKeyDisplayProjection,
    ApiKeySummary,
    _secret_reply,
)
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.resources.bundled_data import packaged_data
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo_client.contracts.operation_access import OperationProjected
from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT

VECTORS_PATH = (
    Path(__file__).parents[5] / "native" / "application" / "tests" / "data" / "api-key-secret-reply-vectors.json"
)

_PROFILE = UUID("0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d")
_KEY_ID = UUID("6f1b0c1e-2a3d-4e5f-8a9b-0c1d2e3f4a5b")
_SYNTHETIC_KEY = b"cdk1_synthetic-vector-key-not-a-real-key-0000"
_OPERATION = "a" * 64
_REQUEST = UUID("11111111-1111-4111-8111-111111111111")
_BOOT = UUID("55555555-5555-4555-8555-555555555555")
_CONNECTION = UUID("33333333-3333-4333-8333-333333333333")

_ABOUT = (
    "Secret reply vectors for the key acts. Each entry names the act's public contract as the operation "
    "contract manifest ships it; projected is the operation_projected reply document exactly as the runtime "
    "frames it on the person's desktop connection, with secret_byte_count; secret is the UTF-8 text of the one "
    "secret frame that follows it, exactly secret_byte_count bytes. key_id is the key the reply names. The key "
    "is synthetic."
)


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _at() -> datetime:
    return datetime(_anchor_year(), 12, 10, 9, 30, tzinfo=UTC)


def _contract(definition_id: str) -> dict[str, object]:
    """The act's public contract as the shipped manifest spells it, its sets in the manifest's order."""
    manifest: object = json.loads(packaged_data(*OPERATION_CONTRACT_MANIFEST_PARTS).read_bytes())
    entries = manifest.get("operations") if isinstance(manifest, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        contract: object = entry.get("contract") if isinstance(entry, dict) else None
        if isinstance(contract, dict) and contract.get("definition_id") == definition_id:
            return {str(key): value for key, value in contract.items()}
    raise LookupError(definition_id)


def _vector(definition_id: str, success: type[BaseModel], projection: BaseModel) -> dict[str, object]:
    contract = _contract(definition_id)
    document = success.model_validate(
        {
            "result_schema": contract["result_schema"],
            "definition_contract_digest": contract["definition_contract_digest"],
            "projection": projection,
        }
    )
    secret = _secret_reply(_KEY_ID, _SYNTHETIC_KEY, address=DOOR_DEFAULT_ADDRESS, port=DOOR_PORT_DEFAULT)
    projected = OperationProjected(
        request_id=_REQUEST,
        runtime_boot_id=_BOOT,
        connection_id=_CONNECTION,
        operation_id=_OPERATION,
        projection_kind="result",
        document=document.model_dump(mode="json"),
        secret_byte_count=len(secret),
    )
    # As the frame writer does: a member the model omits while unset travels only when set.
    unset = {name for name in OperationProjected.frame_omits_when_unset if getattr(projected, name) is None}
    framed = canonical_json_bytes(projected.model_dump(mode="json", exclude=unset))
    return {
        "contract": contract,
        "projected": json.loads(framed),
        "secret": bytes(secret).decode("utf-8"),
        "key_id": str(_KEY_ID),
    }


def vectors() -> dict[str, object]:
    """Return the vectors file's content."""
    summary = ApiKeySummary(
        key_id=_KEY_ID,
        label="laptop",
        created_at=_at(),
        expires_at=None,
        all_eligible=True,
        operations=frozenset(),
    )
    return {
        "about": _ABOUT,
        "profile_id": str(_PROFILE),
        "add": _vector(
            API_KEY_ADD_DEFINITION_ID,
            OperationResultProjectionSuccessV1[ApiKeyAddProjection],
            ApiKeyAddProjection(profile_id=_PROFILE, key=summary),
        ),
        "display": _vector(
            API_KEY_DISPLAY_DEFINITION_ID,
            OperationResultProjectionSuccessV1[ApiKeyDisplayProjection],
            ApiKeyDisplayProjection(profile_id=_PROFILE, key_id=_KEY_ID, displayed_at=_at()),
        ),
    }


def render() -> str:
    """Return the vectors file's exact text."""
    return json.dumps(vectors(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    """Write the vectors file, or with ``--check`` report whether it is current."""
    text = render()
    if argv == ["--check"]:
        current = VECTORS_PATH.read_text(encoding="utf-8") if VECTORS_PATH.exists() else None
        if current != text:
            sys.stderr.write(f"{VECTORS_PATH.name} is stale; regenerate it\n")
            return 1
        return 0
    if argv:
        sys.stderr.write("usage: api_key_secret_reply_vector_source [--check]\n")
        return 2
    VECTORS_PATH.write_bytes(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
