# SPDX-License-Identifier: Apache-2.0
"""Minimal dependency-injection container.

Public API for wiring framework services without a third-party DI framework.
See ADR-0016.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar, cast

T = TypeVar("T")


class ResolutionError(KeyError):
    """Raised when a type has not been registered."""


class Container:
    """Explicit register/resolve container with optional singletons.

    Parameters are not auto-wired. Factories may call ``container.resolve`` for
    dependencies when needed.
    """

    def __init__(self) -> None:
        self._factories: dict[type[Any], Callable[[], Any]] = {}
        self._singletons: dict[type[Any], Any] = {}
        self._singleton_flags: dict[type[Any], bool] = {}

    def register(
        self,
        service_type: type[Any],
        factory: Callable[[], Any],
        *,
        singleton: bool = True,
    ) -> None:
        """Register ``factory`` as the provider for ``service_type``."""
        self._factories[service_type] = factory
        self._singleton_flags[service_type] = singleton
        self._singletons.pop(service_type, None)

    def register_instance(self, service_type: type[Any], instance: Any) -> None:
        """Register an already-built instance as a singleton."""
        self._factories[service_type] = lambda: instance
        self._singleton_flags[service_type] = True
        self._singletons[service_type] = instance

    def resolve(self, service_type: type[T]) -> T:
        """Return an instance of ``service_type``."""
        if service_type in self._singletons:
            return cast(T, self._singletons[service_type])
        factory = self._factories.get(service_type)
        if factory is None:
            raise ResolutionError(f"No provider registered for {service_type!r}")
        instance = factory()
        if self._singleton_flags.get(service_type, True):
            self._singletons[service_type] = instance
        return cast(T, instance)

    def has(self, service_type: type[Any]) -> bool:
        """Return True if ``service_type`` can be resolved."""
        return service_type in self._factories
