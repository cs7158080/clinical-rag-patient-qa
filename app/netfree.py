"""Detect a NetFree filter block on API calls and build the Hebrew message."""

from typing import Iterator, Optional

NETFREE_STATUS = 418
_MARKERS = ("blockbynetfree", "netfree")

SERVICES: dict[str, tuple[str, tuple[str, ...]]] = {
    "cohere": ("Cohere", ("api.cohere.com",)),
    "anthropic": ("Anthropic", ("api.anthropic.com",)),
    "pinecone": ("Pinecone", ("*.pinecone.io",)),
}

RETRY_LOAD = 'ואז ללחוץ על "נסי שוב" בדוח הטעינה'
RETRY_QUESTION = "ואז לשאול שוב"


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """exc and the exceptions it was raised from."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _status_codes(exc: BaseException) -> Iterator[int]:
    for attr in ("status_code", "status", "http_status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            yield value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None) or getattr(response, "status", None)
    if isinstance(value, int):
        yield value


def _texts(exc: BaseException) -> Iterator[str]:
    yield str(exc)
    for attr in ("body", "reason"):
        value = getattr(exc, attr, None)
        if value is not None:
            yield str(value)
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            yield str(getattr(response, "text", "") or "")
        except Exception:  # streamed / closed httpx response
            pass


def is_netfree_block(exc: BaseException) -> bool:
    for e in _chain(exc):
        if NETFREE_STATUS in _status_codes(e):
            return True
        if any(marker in text.lower() for text in _texts(e) for marker in _MARKERS):
            return True
    return False


def guess_service(exc: BaseException) -> Optional[str]:
    """'cohere' / 'anthropic' / 'pinecone' from the exception's module, else None."""
    for e in _chain(exc):
        module = type(e).__module__.split(".")[0]
        if module in SERVICES:
            return module
    return None


def netfree_message(service: Optional[str] = None, retry: str = RETRY_QUESTION) -> str:
    if service in SERVICES:
        name, hosts = SERVICES[service]
        return (
            f"החיבור לשירות {name} נחסם על ידי סינון NetFree. "
            f"יש לבקש מ-NetFree לפתוח את הכתובת {', '.join(hosts)}, {retry}."
        )
    hosts = ", ".join(h for _, hs in SERVICES.values() for h in hs)
    return (
        "החיבור לשירות חיצוני נחסם על ידי סינון NetFree. "
        f"יש לבקש מ-NetFree לפתוח את הכתובות {hosts}, {retry}."
    )
