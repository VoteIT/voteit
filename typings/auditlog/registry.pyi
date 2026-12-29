# Only what VoteIT uses. Upstream is untyped, so register() is seen as maybe returning None.
from collections.abc import Callable
from collections.abc import Collection
from typing import Any
from typing import TypeVar
from typing import overload

from django.db.models import Model

_ModelT = TypeVar("_ModelT", bound=type[Model])

class AuditlogModelRegistry:
    @overload
    def register(
        self,
        model: None = None,
        include_fields: list[str] | None = None,
        exclude_fields: list[str] | None = None,
        mapping_fields: dict[str, str] | None = None,
        mask_fields: list[str] | None = None,
        mask_callable: str | None = None,
        m2m_fields: Collection[str] | None = None,
        serialize_data: bool = False,
        serialize_kwargs: dict[str, Any] | None = None,
        serialize_auditlog_fields_only: bool = False,
    ) -> Callable[[_ModelT], _ModelT]: ...
    @overload
    def register(
        self,
        model: type[Model],
        include_fields: list[str] | None = None,
        exclude_fields: list[str] | None = None,
        mapping_fields: dict[str, str] | None = None,
        mask_fields: list[str] | None = None,
        mask_callable: str | None = None,
        m2m_fields: Collection[str] | None = None,
        serialize_data: bool = False,
        serialize_kwargs: dict[str, Any] | None = None,
        serialize_auditlog_fields_only: bool = False,
    ) -> None: ...
    def contains(self, model: type[Model]) -> bool: ...
    def unregister(self, model: type[Model]) -> None: ...

auditlog: AuditlogModelRegistry
