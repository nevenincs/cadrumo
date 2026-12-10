"""Localized, passive guidance for unavailable client connections."""

from cadrumo_client.contracts.contracts import RefusalCode

from ...core.i18n.render import tr
from ...core.product_identity import PRODUCT_IDENTITY


def connection_unavailable_remedy(code: str | None, *, locale: str | None = None) -> str | None:
    """Name the manager without requesting lifecycle work or changing refusal codes.

    ``locale`` words it for a reader whose language is not this process's output language.
    """
    if code != RefusalCode.UNAVAILABLE.value:
        return None
    return tr("common.runtime.manager_unavailable_remedy", locale=locale, product=PRODUCT_IDENTITY.prose_name)
