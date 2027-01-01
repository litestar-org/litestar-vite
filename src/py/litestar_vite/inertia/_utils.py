from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from litestar_vite.inertia.types import InertiaHeaderType


class InertiaHeaders(StrEnum):
    """Enum for Inertia Headers.

    See: https://inertiajs.com/the-protocol

    This includes both core protocol headers and v2 extensions (partial excludes, reset, error bags,
    and infinite scroll merge intent).
    """

    ENABLED = "X-Inertia"
    VERSION = "X-Inertia-Version"
    LOCATION = "X-Inertia-Location"
    REDIRECT = "X-Inertia-Redirect"
    REFERER = "Referer"

    PARTIAL_DATA = "X-Inertia-Partial-Data"
    PARTIAL_COMPONENT = "X-Inertia-Partial-Component"
    PARTIAL_EXCEPT = "X-Inertia-Partial-Except"
    EXCEPT_ONCE_PROPS = "X-Inertia-Except-Once-Props"

    RESET = "X-Inertia-Reset"
    ERROR_BAG = "X-Inertia-Error-Bag"

    INFINITE_SCROLL_MERGE_INTENT = "X-Inertia-Infinite-Scroll-Merge-Intent"

    PRECOGNITION = "Precognition"
    PRECOGNITION_SUCCESS = "Precognition-Success"
    PRECOGNITION_VALIDATE_ONLY = "Precognition-Validate-Only"


def get_headers(inertia_headers: "InertiaHeaderType") -> "dict[str, Any]":
    """Return headers for Inertia responses.

    Args:
        inertia_headers: The inertia headers.

    Raises:
        ValueError: If the inertia headers are None.

    Returns:
        The headers for inertia.
    """
    if not inertia_headers:
        msg = "Value for inertia_headers cannot be None."
        raise ValueError(msg)
    header: "dict[str, Any]" = {}
    enabled = inertia_headers.get("enabled")
    if enabled is not None:
        header[InertiaHeaders.ENABLED.value] = "true" if enabled else "false"
    partial_data = inertia_headers.get("partial_data")
    if partial_data is not None:
        header[InertiaHeaders.PARTIAL_DATA.value] = partial_data
    partial_component = inertia_headers.get("partial_component")
    if partial_component is not None:
        header[InertiaHeaders.PARTIAL_COMPONENT.value] = partial_component
    version = inertia_headers.get("version")
    if version is not None:
        header[InertiaHeaders.VERSION.value] = version
    return header
