"""The epoch a verification is published under, beside what its own ledger reads keep."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.ledger_month_results import LedgerMonthResultStore
from cadrumo.adapters.persistence.storage.secure_object_namespaces import MODELO_WORK_UNIT_CATALOGUE_NAMESPACE
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.core.secure_object_write import SecureObjectWrite
from cadrumo.core.time.clock import now
from cadrumo.entrypoints.adapter_composition_work_ports import build_verification_publication

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET_ID = "47474747-4747-4474-8474-474747474747"


def test_a_kept_month_leaves_the_source_epoch_a_verification_is_published_under(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        source_epoch, _commit = build_verification_publication(profile.repository)
        taken = source_epoch()

        LedgerMonthResultStore(profile.repository, _BUCKET_ID).keep_result(
            "iva-rows-0A", now().strftime("%Y-%m"), b"derived by the workflow's own ledger read"
        )
        after_a_kept_month = source_epoch()

        work_units = MODELO_WORK_UNIT_CATALOGUE_NAMESPACE
        profile.repository.apply_batch(
            (
                SecureObjectWrite(
                    namespace=work_units.namespace,
                    object_key=work_units.require_default_object_key(),
                    classification=work_units.sensitivity,
                    schema_version=work_units.schema_version,
                    written_at=now(),
                    payload=b"a source the verification reads",
                ),
            ),
        )
        after_a_source_write = source_epoch()

    assert after_a_kept_month == taken
    assert after_a_source_write != taken
