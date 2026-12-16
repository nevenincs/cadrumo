"""What LIVA art. 105 lets a taxpayer declare, and what it requires as evidence.

Three refusals, each a legal rule rather than an input-shape preference:

The art. 105.Cinco interrupted-activity percentage is COMPUTED from the
register's own stored volumes over the last three active years. Accepting it as
a declaration would let an operator assert a figure the law derives, and the
asserted one would stand in place of the computation for that ejercicio.

An AEAT-authorised percentage (art. 105.Dos) and an inicio-de-actividades
percentage (art. 105.Tres via art. 111.Dos) each stand on a document. Recorded
without their reference, the register holds a percentage whose authority cannot
be produced when it is asked for.

And a reference against a provenance that carries no document records evidence
for an authority that does not exist.
"""

from __future__ import annotations

import pytest

from ....core.prorrata_register import ProrrataProvisionalProvenance
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.prorrata_register_catalogue import (
    prorrata_electable_provenances,
    prorrata_provenance_precedence,
    prorrata_referenced_provenances,
)
from ..election import ProrrataElectionError, ProrrataElectionRefusal, validate_prorrata_election

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def test_the_carried_prior_definitive_needs_no_reference(operation: PinnedAuthorityOperation) -> None:
    """The art. 105.Uno normal case: carried from the prior settlement."""
    provenance, reference = validate_prorrata_election(
        provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
        reference=None,
        authority=operation,
    )

    assert provenance == ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva")
    assert reference is None


@pytest.mark.parametrize(
    "provenance",
    [
        ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
        ProrrataProvisionalProvenance.from_registry("inicio_actividad"),
    ],
)
def test_a_document_backed_provenance_records_its_reference(
    provenance: ProrrataProvisionalProvenance, operation: PinnedAuthorityOperation
) -> None:
    """Both document-backed provenances are checked, not just one."""
    resolved, reference = validate_prorrata_election(provenance=provenance, reference="AUT-2026-1", authority=operation)

    assert resolved is provenance
    assert reference == "AUT-2026-1"


def test_the_computed_interrupted_percentage_cannot_be_declared(operation: PinnedAuthorityOperation) -> None:
    """Art. 105.Cinco is derived; asserting it would displace the computation."""
    with pytest.raises(ProrrataElectionError) as excinfo:
        validate_prorrata_election(
            provenance=ProrrataProvisionalProvenance.from_registry("interrumpida_tres_ultimos"),
            reference=None,
            authority=operation,
        )

    assert excinfo.value.refusal is ProrrataElectionRefusal.PROVENANCE_NOT_ELECTABLE


@pytest.mark.parametrize(
    "provenance",
    [
        ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
        ProrrataProvisionalProvenance.from_registry("inicio_actividad"),
    ],
)
def test_a_document_backed_provenance_without_its_reference_is_refused(
    provenance: ProrrataProvisionalProvenance, operation: PinnedAuthorityOperation
) -> None:
    """A percentage whose authority cannot be produced is not recordable."""
    with pytest.raises(ProrrataElectionError) as excinfo:
        validate_prorrata_election(provenance=provenance, reference=None, authority=operation)

    assert excinfo.value.refusal is ProrrataElectionRefusal.REFERENCE_REQUIRED


def test_a_blank_reference_does_not_satisfy_the_document_requirement(operation: PinnedAuthorityOperation) -> None:
    """Whitespace is not an authorisation.

    Accepting it would store a reference field that looks populated to every
    later reader while naming no document at all.
    """
    with pytest.raises(ProrrataElectionError) as excinfo:
        validate_prorrata_election(
            provenance=ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
            reference="   ",
            authority=operation,
        )

    assert excinfo.value.refusal is ProrrataElectionRefusal.REFERENCE_REQUIRED


def test_a_reference_against_an_undocumented_provenance_is_refused(operation: PinnedAuthorityOperation) -> None:
    """Evidence for an authority the provenance does not have."""
    with pytest.raises(ProrrataElectionError) as excinfo:
        validate_prorrata_election(
            provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
            reference="AUT-2026-1",
            authority=operation,
        )

    assert excinfo.value.refusal is ProrrataElectionRefusal.REFERENCE_NOT_PERMITTED


def test_every_electable_provenance_is_a_real_art_105_provenance(operation: PinnedAuthorityOperation) -> None:
    """The declarable set is a subset of the regulated one, never an extension."""
    assert set(prorrata_electable_provenances(authority=operation)) <= set(
        prorrata_provenance_precedence(authority=operation)
    )


def test_every_referenced_provenance_is_itself_electable(operation: PinnedAuthorityOperation) -> None:
    """A provenance requiring evidence but not declarable would be unreachable.

    The two sets are maintained separately, so nothing but this stops one
    drifting into naming a provenance the other refuses.
    """
    assert set(prorrata_electable_provenances(authority=operation)) >= set(
        prorrata_referenced_provenances(authority=operation)
    )


def test_exactly_one_electable_provenance_carries_no_document(operation: PinnedAuthorityOperation) -> None:
    """The carried prior definitive is the only one standing on the register.

    Pinned as a count so adding a fourth declarable provenance has to state
    which side of the evidence rule it falls on rather than defaulting.
    """
    undocumented = set(prorrata_electable_provenances(authority=operation)) - set(
        prorrata_referenced_provenances(authority=operation)
    )

    assert undocumented == {ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva")}
