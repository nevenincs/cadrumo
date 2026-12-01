"""Which Modelo 303 declaration an IVA wallet read targets.

AEAT's wallet answers for one target declaration, and the reconciliation the
capture stores is kept for exactly that declaration's calculation. Every read
that brings the wallet without a caller-named target, and every frontend that
offers one, takes it from :func:`next_iva_wallet_target` over the profile
projection :func:`wallet_taxpayer_profile` builds, so the target is one backend
rule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...core.bucket_pointer import require_active_bucket_id
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.deadlines.engine import DeadlineEngine, next_deadline
from ...domain.deadlines.errors import DeadlineError

if TYPE_CHECKING:
    from datetime import date

    from ...core.period import Period
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.deadlines.models import ModeloDeadline, TaxpayerProfile
    from ...domain.user_profile.values import UserProfileRecord


def wallet_taxpayer_profile(
    record: UserProfileRecord, *, operation: PinnedAuthorityOperation, as_of: date
) -> TaxpayerProfile:
    """Project the profile's facts in force on ``as_of`` as the deadline engine reads them.

    Core type: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.

    A claimed Modelo IVA block whose required facts are unanswered is left out
    of the projection instead of refused, so an incomplete profile serves no
    target rather than failing the read that asks for one.
    """
    from ..user_profile.projections import projection_for_taxpayer

    return projection_for_taxpayer(
        record, schema=operation.profile_schema(), as_of=as_of, withhold_unanswered_iva_block=True
    )


def next_iva_wallet_target(
    profile: TaxpayerProfile, *, today: date, operation: PinnedAuthorityOperation
) -> Period | None:
    """Name the next Modelo 303 declaration the profile has to file, the one a wallet read serves.

    Core type: :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.

    A read takes the wallet for the declaration being prepared now: the
    profile's Modelo 303 obligation, under the registry's filing schedules and
    windows, whose window has not closed by ``today`` (a Madrid civil date), as
    the deadline engine's :func:`next_deadline` picks it. The last period of a
    year is filed in the next calendar year, so the year before ``today``'s is
    read too; only years the registry supports are read. ``None`` when the
    profile has no such obligation, for instance while a fact that selects
    quarterly or monthly filing is unanswered.

    Raises:
        DeadlineError: When the deadline engine cannot compute the profile's schedule.
    """
    modelo = form_for_role("iva.periodic")
    engine = DeadlineEngine(authority=operation)
    years = sorted(year for year in operation.supported_filing_years().years if today.year - 1 <= year <= today.year)
    found: list[ModeloDeadline] = []
    for year in years:
        schedule = engine.compute(profile, year, today=today)
        own = schedule.model_copy(
            update={"obligations": tuple(item for item in schedule.obligations if str(item.modelo) == modelo)}
        )
        upcoming = next_deadline(own, today)
        if upcoming is not None:
            found.append(upcoming)
    if not found:
        return None
    chosen = min(found, key=lambda item: (item.adjusted_closes_on, item.period.filing_year, item.period.registry_token))
    return chosen.period


def resolve_iva_wallet_target(operation: PinnedAuthorityOperation, today: date) -> Period | None:
    """Read the active profile's record and name its wallet target on ``today``.

    ``None`` when the profile has no Modelo 303 obligation open on ``today``
    or the deadline engine cannot compute its schedule. A record that cannot
    be read propagates: it says nothing about what the taxpayer declared.
    """
    from ..user_profile.profile_record_repository import ProfileRecordRepository

    bucket_id = require_active_bucket_id()
    record = ProfileRecordRepository.for_current_session(
        bucket_id, profile_decode_context=operation.profile_decode_context()
    ).load(bucket_id)
    try:
        return next_iva_wallet_target(
            wallet_taxpayer_profile(record, operation=operation, as_of=today), today=today, operation=operation
        )
    except DeadlineError:
        return None


__all__ = ["next_iva_wallet_target", "resolve_iva_wallet_target", "wallet_taxpayer_profile"]
