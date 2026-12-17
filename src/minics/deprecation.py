"""Deprecation helpers — public MiniCS policy.

Every deprecated symbol emits a :class:`DeprecationWarning` with a migration
hint **and** the version where it will be removed.  Nothing is removed until it
has been deprecated for **at least two minor releases**::

    @deprecated(since="0.8.0", removed_in="0.10.0", alternative="minics.new_fn")
    def old_fn(...): ...

The window is validated when the decorator is applied (``ValueError`` if
``removed_in`` is fewer than two minors after ``since``), so a too-early
removal cannot be scheduled by accident.

Policy summary (see ``docs/public-api.md``):

* semver: minor releases add, never break; patch releases fix;
* deprecation = ``DeprecationWarning`` + CHANGELOG entry with migration guide;
* removal = next major or at least ``since + 2 minor`` releases, never sooner.
"""

from __future__ import annotations

import functools
import inspect
import re
import warnings
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(?:[-+].*)?$")


def _parse_version(version: str) -> tuple[int, int, int]:
    match = _VERSION_RE.match(str(version or "").strip())
    if not match:
        raise ValueError(f"Invalid version string: {version!r} (expected 'MAJOR.MINOR[.PATCH]')")
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def validate_deprecation_window(since: str, removed_in: str) -> None:
    """Enforce the ``>= 2 minors`` warning window before removal."""
    since_major, since_minor, _ = _parse_version(since)
    removed_major, removed_minor, _ = _parse_version(removed_in)
    minors_apart = (removed_major - since_major) * 1000 + (removed_minor - since_minor)
    if minors_apart < 2:
        raise ValueError(
            f"Deprecation window too short: since {since} → removed_in {removed_in}. "
            "MiniCS requires at least two minor releases of deprecation warnings."
        )


def deprecation_message(
    name: str,
    *,
    since: str,
    removed_in: str,
    alternative: str = "",
    reason: str = "",
) -> str:
    """Build the standard deprecation message with migration guidance."""
    message = f"{name} is deprecated since {since} and will be removed in {removed_in}."
    if alternative:
        message += f" Use {alternative} instead."
    if reason:
        message += f" {reason}"
    return message


def warn_deprecated(
    name: str,
    *,
    since: str,
    removed_in: str,
    alternative: str = "",
    reason: str = "",
    stacklevel: int = 3,
) -> None:
    """Emit the standard ``DeprecationWarning`` for ``name``."""
    validate_deprecation_window(since, removed_in)
    warnings.warn(
        deprecation_message(
            name, since=since, removed_in=removed_in, alternative=alternative, reason=reason
        ),
        DeprecationWarning,
        stacklevel=stacklevel,
    )


def deprecated(
    name: str | None = None,
    *,
    since: str,
    removed_in: str,
    alternative: str = "",
    reason: str = "",
) -> Callable[[F], F]:
    """Decorate a function or class as deprecated (warns on every use).

    Usable as ``@deprecated(since="0.8.0", removed_in="0.10.0")``; classes keep
    their identity (``isinstance`` works) and warn when instantiated.
    """
    validate_deprecation_window(since, removed_in)

    def decorator(target: F) -> F:
        display_name = name or getattr(target, "__qualname__", getattr(target, "__name__", ""))
        if inspect.isclass(target):
            original_init = target.__init__  # type: ignore[misc]

            @functools.wraps(original_init)
            def deprecated_init(self, *args: Any, **kwargs: Any) -> None:
                warn_deprecated(
                    display_name,
                    since=since,
                    removed_in=removed_in,
                    alternative=alternative,
                    reason=reason,
                    stacklevel=3,
                )
                original_init(self, *args, **kwargs)

            target.__init__ = deprecated_init  # type: ignore[misc]
            return target

        @functools.wraps(target)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            warn_deprecated(
                display_name,
                since=since,
                removed_in=removed_in,
                alternative=alternative,
                reason=reason,
                stacklevel=3,
            )
            return target(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


__all__ = [
    "deprecated",
    "deprecation_message",
    "validate_deprecation_window",
    "warn_deprecated",
]
