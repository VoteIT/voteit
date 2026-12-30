from contextlib import contextmanager
from contextvars import ContextVar
from typing import List

from django.utils.translation import gettext_lazy as _

from pydantic import field_validator, StringConstraints, ConfigDict, BaseModel
from pydantic import ValidationInfo
from pydantic import Field

from voteit.core.validators import ensure_unique
from voteit.invites.utils import get_invite_adapter_registry
from voteit.messaging.base import AddedOrUpdatedSchema
from typing_extensions import Annotated


class _SchemaContextSettings(BaseModel):
    limit: int | None = 1000


_inv_schema_vars = ContextVar("inv_schema_vars", default=_SchemaContextSettings())


@contextmanager
def schema_context(**kwargs):
    """
    Override defaults when checking schema
    """

    token = _inv_schema_vars.set(_SchemaContextSettings(**kwargs))
    try:
        yield
    finally:
        _inv_schema_vars.reset(token)


def normalize_row(row: str | list) -> list:
    r"""
    Split a raw tab separated row and strip its string cells.

    >>> normalize_row(" a@x.com \t mo ")
    ['a@x.com', 'mo']
    >>> normalize_row([" a@x.com ", None, 1])
    ['a@x.com', None, 1]
    """
    if isinstance(row, str):
        row = row.split("\t")
    return [x.strip() if isinstance(x, str) else x for x in row]


def is_blank_row(row: str | list) -> bool:
    r"""
    True for rows ``RowColInvitesBaseSchema.convert_rows`` will silently drop.

    Anything that builds a per row structure alongside the rows -- see
    ``extract_roles_per_row`` -- has to drop the same rows, or the two lists
    stop being index parallel.

    >>> is_blank_row(["", "  "])
    True
    >>> is_blank_row(" \t ")
    True
    >>> is_blank_row(["", "a@x.com"])
    False
    """
    return not any(normalize_row(row))


def _as_text(cell) -> str:
    """
    Render one cell for an error message. Cells may be None or int.

    >>> [_as_text(c) for c in ["a", None, 1]]
    ['a', '', '1']
    """
    return "" if cell is None else str(cell)


class RowColInvitesBaseSchema(BaseModel):
    r"""<- Note raw string for doctests here!
    >>> s = RowColInvitesBaseSchema

    Double empty should be okay
    >>> s(columns={'email'}, rows=[[''], ['hello@voteit.se'], ['']]).dict(include={'rows'})
    {'rows': [['hello@voteit.se']]}

    As text
    >>> s(columns={'email'}, rows="  \n \n hello@voteit.se \n \n ").dict(include={'rows'})
    {'rows': [['hello@voteit.se']]}

    With important data outside included columns
    >>> s(columns={'email'}, rows=[['', 'hello@voteit.se']])
    Traceback (most recent call last):
    ...
    pydantic.ValidationError: 1 validation error for RowColInvitesBaseSchema
        rows
    """

    columns: Annotated[
        List[
            Annotated[
                str,
                StringConstraints(
                    strip_whitespace=True,
                    to_lower=True,
                ),
            ]
        ],
        Field(
            max_length=20,
        ),
    ]
    rows: Annotated[
        List[
            Annotated[
                List[str | None | int],
                Field(
                    max_length=30,
                ),
            ]
        ],
        Field(),
    ]
    dryrun: bool = False  # Abort transaction when complete!

    @field_validator("columns")
    @classmethod
    def validate_columns_unique(cls, v: list[str]):
        # Uniqueness is enforced here rather than via conlist(unique_items=True)
        # so that it runs *after* constr() has stripped and lowercased -- the v1
        # form compared the raw input and so missed case/whitespace duplicates.
        return ensure_unique(v)

    @field_validator("columns")
    @classmethod
    def validate_columns_requirements(cls, v: list[str]):
        reg = get_invite_adapter_registry()
        reg.check_column_req(v)
        return v

    @field_validator("rows", mode="before")
    @classmethod
    def convert_rows(cls, v, info: ValidationInfo):
        if isinstance(v, str):
            v = v.splitlines()
        if isinstance(v, list):
            result = []
            for i, row in enumerate(v):
                if not isinstance(row, (str, list)):
                    raise ValueError(
                        _("Got bogus value on row %(row_no)s: %(row)s")
                        % {"row_no": i, "row": row}
                    )
                row = normalize_row(row)
                if any(row):
                    result.append(row)
            if "columns" not in info.data:
                raise ValueError(
                    _("Couldn't validate rows because of invalid column names")
                )
            reg = get_invite_adapter_registry()
            reg.preflight(info.data["columns"], result)
            return result
        raise ValueError(_("Initial value of rows must be either string or list"))

    @field_validator("rows")
    @classmethod
    def validate_rows_unique(cls, v: list[list]):
        for row in v:
            ensure_unique(row)
        return ensure_unique(v)

    @field_validator("rows")
    @classmethod
    def check_row_len(cls, v: list):
        """
        >>> v = list(range(5))
        >>> RowColInvitesBaseSchema.check_row_len(v)
        [0, 1, 2, 3, 4]
        >>> with schema_context(limit=2):
        ...     RowColInvitesBaseSchema.check_row_len(v)
        Traceback (most recent call last):
        ...
        ValueError: We only allow 2 rows to be added this way at one time
        >>> with schema_context(limit=None):
        ...     RowColInvitesBaseSchema.check_row_len(v)
        [0, 1, 2, 3, 4]

        # Default
        >>> RowColInvitesBaseSchema.check_row_len(list(range(1001)))
        Traceback (most recent call last):
        ...
        ValueError: We only allow 1000 rows to be added this way at one time

        """
        ctx = _inv_schema_vars.get()
        if ctx.limit and len(v) > ctx.limit:
            raise ValueError(
                _("We only allow %(limit)s rows to be added this way at one time")
                % {"limit": ctx.limit}
            )
        return v

    @field_validator("rows")
    @classmethod
    def check_important_data_outside_read_columns(
        cls, v: list[list[str | int | None]], info: ValidationInfo
    ):
        col_len = len(info.data["columns"])
        bad_rows = []
        first_offender = None
        for i, row in enumerate(v):
            if any(row[col_len:]):
                if first_offender is None:
                    first_offender = row
                bad_rows.append(i)

        if bad_rows:
            msg = str(
                _(
                    "You have rows that contain data that wouldn't be used since "
                    "they have too many columns. Example on line %(line)s - with "
                    "tabs replaced:\n'%(example)s'\n"
                )
                % {
                    "line": bad_rows[0],
                    "example": "', '".join(_as_text(c) for c in first_offender),
                }
            )
            if len(bad_rows) > 1:
                if len(bad_rows) > 5:
                    msg += str(
                        _("\nThere are %(count)s other lines too - check your data.")
                        % {"count": len(bad_rows) - 1}
                    )
                else:
                    msg += str(
                        _("\n%(lines)s are also too long")
                        % {"lines": ", ".join(str(i) for i in bad_rows[1:])}
                    )
            raise ValueError(msg)
        return v

    @field_validator("rows")
    @classmethod
    def check_user_data_intersections(
        cls, v: list[list[str | int | None]], info: ValidationInfo
    ):
        reg = get_invite_adapter_registry()
        reg.check_intersections(info.data["columns"], v)
        return v

    @field_validator("rows")
    @classmethod
    def check_conflicting_annotations(
        cls, v: list[list[str | int | None]], info: ValidationInfo
    ):
        """
        Rows that collapse into one annotation record must agree about it,
        otherwise a later row would silently overwrite an earlier one.
        """
        reg = get_invite_adapter_registry()
        reg.check_conflicting_annotations(info.data["columns"], v)
        return v


class InvitesResultSchema(BaseModel):
    added: int = 0
    changed: int = 0
    existed: int = 0


class AnnotationResultSchema(InvitesResultSchema):
    # added, changed and existed should be used equally for registered
    # users and users who haven't used an invitation yet.
    name: str
    msg: str | None = None
    # Progress
    curr: int | None = None
    total: int | None = None
    # Any invite that got a new annotation - ie we might want to send InviteChanged message with has_annotations
    newly_annotated_invites: list[int] = Field(default_factory=list)


class InviteDataTypesSchema(BaseModel):
    name: str
    title: str
    is_user_data: bool
    is_annotation: bool
    is_clearable: bool
    is_runnable: bool

    @field_validator("title", mode="before")
    @classmethod
    def translate(cls, v):
        if not isinstance(v, str):
            return str(v)
        return v

    model_config = ConfigDict(from_attributes=True)


class InviteAddedOrUpdatedSchema(AddedOrUpdatedSchema):
    user_data: dict
    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    @field_validator("user_data")
    @classmethod
    def mask_sensitive(cls, v: dict):
        """
        >>> InviteAddedOrUpdatedSchema(pk=1, user_data={'email': 'jane@voteit.se', 'swedish_ssn': '191212121212'})
        InviteAddedOrUpdatedSchema(pk=1, user_data={'email': 'jane@voteit.se', 'swedish_ssn': '19121212'})
        """
        reg = get_invite_adapter_registry()
        return reg.get_masked_user_data(v)
