"""Application-owned provider-ID normalization and refusal contracts."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import override

import pytest

from ....core.decimal.grammar import DecimalSeparatorValue
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.transactions.errors import TransactionValidationError
from ..actions_import import LedgerProviderID, resolve_financial_provider
from ..import_ports import LedgerImportPorts, LedgerImportRowFinding
from ..protocols import FinancialProviderProtocol, ParsedLedgerRowProtocol, ProviderValidationProtocol

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _FinancialProviderFake(FinancialProviderProtocol):
    """Typed provider capability used only as the resolver's returned value."""

    @override
    def ingest(self, path: Path, *, operation: PinnedAuthorityOperation) -> Iterator[ParsedLedgerRowProtocol]:
        del path, operation
        raise AssertionError("provider ingestion is outside this dispatch test")

    @override
    def validate_source(self, path: Path, *, operation: PinnedAuthorityOperation) -> ProviderValidationProtocol:
        del path, operation
        raise AssertionError("provider validation is outside this dispatch test")

    @override
    def set_aside_rows(self) -> tuple[LedgerImportRowFinding, ...]:
        raise AssertionError("provider ingestion is outside this dispatch test")

    @override
    def mixed_decimal_separator(self) -> DecimalSeparatorValue | None:
        raise AssertionError("provider ingestion is outside this dispatch test")


_DEFAULT_PROVIDER = _FinancialProviderFake()


class _ProviderResolverFake:
    """Record normalized IDs without constructing a concrete parser."""

    def __init__(self, result: FinancialProviderProtocol | None = _DEFAULT_PROVIDER) -> None:
        self.result = result
        self.provider_ids: list[str] = []

    def resolve(
        self, *, provider_id: str, path: Path, operation: PinnedAuthorityOperation
    ) -> FinancialProviderProtocol | None:
        del path, operation
        self.provider_ids.append(provider_id)
        return self.result


class _CatalogueLocationFake:
    def path_for(self, *, bucket_id: str) -> str:
        return f"fake://{bucket_id}"


def _ports(resolver: _ProviderResolverFake) -> LedgerImportPorts:
    return LedgerImportPorts(
        provider_resolver=resolver,
        catalogue_location=_CatalogueLocationFake(),
    )


def test_ledger_provider_id_enum_contract() -> None:
    """LedgerProviderID covers every operator-facing dispatch value."""
    expected = {"auto", "csv", "ofx", "qfx", "xlsx", "xls", "pdf"}
    actual = {provider.value for provider in LedgerProviderID}
    assert actual == expected
    for member in LedgerProviderID:
        reconstructed = LedgerProviderID(member.value)
        assert reconstructed is member


def test_ledger_provider_id_dispatch_is_case_and_whitespace_normalised() -> None:
    """Application input normalization precedes the provider capability."""
    resolver = _ProviderResolverFake()

    with bundled_indexed_authority().operation() as operation:
        resolved = resolve_financial_provider(
            "  CSV  ", Path("statement.csv"), ports=_ports(resolver), operation=operation
        )

    assert resolved is resolver.result
    assert resolver.provider_ids == ["csv"]


def test_unknown_ledger_provider_reports_known_enum_values() -> None:
    """Unknown provider refusal cites the complete application enum."""
    resolver = _ProviderResolverFake(result=None)

    with bundled_indexed_authority().operation() as operation, pytest.raises(TransactionValidationError) as exc_info:
        resolve_financial_provider("bank-json", Path("statement.json"), ports=_ports(resolver), operation=operation)

    assert exc_info.value.translated_message == "errors.transaction.unknown_ledger_provider"
    context = exc_info.value.context
    assert context is not None
    assert context["provider"] == "bank-json"
    assert context["providers"] == ", ".join(provider.value for provider in LedgerProviderID)
