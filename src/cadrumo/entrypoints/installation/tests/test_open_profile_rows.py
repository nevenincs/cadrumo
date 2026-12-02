"""A repair report fills the rows the act could not check from the signed-in profile's own diagnosis."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from cadrumo_client.contracts.installation_requests import RepairReportReply

from ....application.diagnostics_repair_documents import (
    RepairCheckDocument,
    RepairNamespaceDocument,
    RepairReportDocument,
    RepairSecureObjectsDocument,
    with_profile_rows,
)
from ..door import ActCompleted, ActOutcome, with_open_profile_rows

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _check(name: str, status: str, summary: str = "-") -> RepairCheckDocument:
    return RepairCheckDocument(name=name, status=status, summary=summary, audience="operator", findings=())


def _act_report(*checks: RepairCheckDocument) -> RepairReportReply:
    return RepairReportReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        overall="not_checked",
        package_name="cadrumo",
        package_version="1.2.3",
        python_version="3.13.0",
        log_file="C:/synthetic/logs/cadrumo.log",
        setup=None,
        secure_objects=None,
        checks=checks,
    )


_TOTALS = RepairSecureObjectsDocument(
    namespaces=(RepairNamespaceDocument(namespace="cadrumo.workflow", readable=3, unreadable=1),),
    readable_total=3,
    unreadable_total=1,
)


def _profile_report(*checks: RepairCheckDocument) -> RepairReportDocument:
    return RepairReportDocument(
        overall="fail",
        package_name="cadrumo",
        package_version="1.2.3",
        python_version="3.13.0",
        log_file="C:/synthetic/logs/cadrumo.log",
        setup=None,
        secure_objects=_TOTALS,
        checks=checks,
    )


def test_the_profiles_rows_fill_only_the_rows_the_act_could_not_check() -> None:
    act = _act_report(
        _check("environment.python", "ok", "act"),
        _check("profile.storage", "not_checked"),
        _check("secure_objects.integrity", "not_checked"),
    )
    profile = _profile_report(
        _check("environment.python", "warn", "worker"),
        _check("profile.storage", "ok", "worker"),
        _check("secure_objects.integrity", "fail", "worker"),
    )

    merged = with_profile_rows(act, profile)

    assert type(merged) is RepairReportReply
    assert merged.request_id == act.request_id
    assert [(check.name, check.status, check.summary) for check in merged.checks] == [
        ("environment.python", "ok", "act"),
        ("profile.storage", "ok", "worker"),
        ("secure_objects.integrity", "fail", "worker"),
    ]
    assert merged.overall == "fail"
    assert merged.secure_objects == _TOTALS


def test_a_row_the_profile_could_not_check_either_stays_not_checked() -> None:
    act = _act_report(_check("environment.python", "ok"), _check("auth.readiness", "not_checked"))
    profile = _profile_report(_check("environment.python", "ok"), _check("auth.readiness", "not_checked"))

    merged = with_profile_rows(act, profile)

    assert [check.status for check in merged.checks] == ["ok", "not_checked"]
    assert merged.overall == "not_checked"


def _settle(outcome: ActOutcome, opened: list[str]) -> ActOutcome:
    """Settle ``outcome`` with an opener that finds no one signed in, recording that it was asked."""

    async def open_profile() -> None:
        opened.append("profile")

    return asyncio.run(with_open_profile_rows(outcome, open_profile))


def test_with_no_one_signed_in_the_acts_report_stands() -> None:
    outcome = ActCompleted(_act_report(_check("profile.storage", "not_checked")))
    opened: list[str] = []

    assert _settle(outcome, opened) is outcome
    assert opened == ["profile"]


def test_a_report_with_every_row_checked_opens_no_profile() -> None:
    outcome = ActCompleted(_act_report(_check("profile.storage", "ok")))
    opened: list[str] = []

    assert _settle(outcome, opened) is outcome
    assert opened == []


def test_a_profile_that_cannot_be_reached_leaves_the_rows_not_checked() -> None:
    outcome = ActCompleted(_act_report(_check("profile.storage", "not_checked")))

    async def unreachable() -> None:
        raise ConnectionError("synthetic runtime unavailable")

    assert asyncio.run(with_open_profile_rows(outcome, unreachable)) is outcome
