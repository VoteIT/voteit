from __future__ import annotations

import functools
import uuid
from abc import abstractmethod
from logging import getLogger
from operator import or_
from typing import TYPE_CHECKING

from auditlog.registry import auditlog
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager
from django.contrib.postgres.fields import ArrayField
from django.db import IntegrityError
from django.db import models
from django.utils.timezone import now
from rules.contrib.models import RulesModelMixin

from voteit.core.abcs import ABCModel
from voteit.core.abcs import AuditLogMixin
from voteit.core.abcs import OrganisationContext
from voteit.core.fields import RichTextField
from voteit.core.role import Role
from voteit.core.signals import roles_added
from voteit.core.signals import roles_removed
from voteit.core.utils import strict_clean_html
from voteit.core.validators import ImageValidator
from voteit.core.validators import UserIDValidator
from voteit.stats.registry import history_log

if TYPE_CHECKING:
    from voteit.agenda.models import LastRead
    from voteit.meeting.models import MeetingRoles
    from social_django.models import UserSocialAuth
    from voteit.notes.models import Note
    from voteit.organisation.models import Organisation, OrganisationRoles
    from voteit.participant_tags.models import ParticipantTags


__all__ = ("RoleContextMixin", "Roles", "BaseContent", "User")


logger = getLogger(__name__)


_IMAGE_SAFE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp"})


def user_image_upload_to(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in _IMAGE_SAFE_EXTENSIONS:
        ext = "bin"
    org_dir = (
        f"org_{instance.organisation_id}" if instance.organisation_id else "no_org"
    )
    return f"{org_dir}/images/{uuid.uuid4().hex}.{ext}"


@history_log("organisation")
@auditlog.register(
    include_fields=[
        "organisation",
        "userid",
        "username",
        "identity_id",
        "first_name",
        "last_name",
        "email",
        "last_login",
        "is_staff",
        "is_active",
        "is_superuser",
    ],
)
class User(AuditLogMixin, AbstractUser):
    """Custom user model linked to organisation"""

    name = "user"
    userid_validator = UserIDValidator()

    # Note that this is only null to make testing easier, it should never be null!
    organisation: models.ForeignKey[Organisation | None] = models.ForeignKey(
        "organisation.Organisation",
        on_delete=models.CASCADE,
        null=True,
        related_name="users",
    )
    # Some meetings may require this to be set
    userid = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        validators=[userid_validator],
    )
    identity_id = models.CharField(max_length=80, blank=True, null=True)
    img_url = models.URLField(
        "Profile image url", blank=True, null=True
    )  # FIXME Validator and scheme
    image = models.FileField(
        upload_to=user_image_upload_to,
        validators=[ImageValidator()],
        blank=True,
        null=True,
    )
    # GDPR: when the user asked to have their data removed. Null means no request.
    removal_requested = models.DateTimeField(blank=True, null=True)
    # When personal data was blanked by voteit.core.anonymise. The row stays for
    # everything that references it.
    anonymised = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["userid", "organisation"], name="unique org userid"
            ),
        ]

    def __str__(self):
        if self.userid:
            return f"{self.get_full_name()} ({self.userid})"
        return f"{self.get_full_name()} (PK:{self.pk})"

    objects = UserManager()

    # Annotations
    id: int
    last_read_set: models.QuerySet[LastRead]
    organisation_id: int | None
    organisation_roles: models.QuerySet[OrganisationRoles]
    meeting_roles: models.QuerySet[MeetingRoles]
    meeting_tags: models.QuerySet[ParticipantTags]
    social_auth: models.QuerySet[UserSocialAuth]
    notes: models.QuerySet[Note]


def real_user_only(method):
    """Role method should never return true for anon users."""

    def _inner(context, user, *args, **kwargs):
        if not user.is_authenticated:
            return set()  # OK as bool false too
        return method(context, user, *args, **kwargs)

    return _inner


class RoleContextMixin(OrganisationContext):
    """A model where roles can be assigned."""

    if TYPE_CHECKING:
        roles_cls: type[Roles]
    else:

        @property
        @abstractmethod
        def roles_cls(self) -> type[Roles]:
            """
            Return the Roles class that this context uses.
            """

    def add_roles(self, user: User, *roles: Role | str) -> set[Role] | None:
        assert isinstance(user, User)
        roles_model, created = self.roles_cls.objects.get_or_create(
            user=user, context=self
        )
        return roles_model.add(*roles)

    def remove_roles(self, user: User, *roles: Role | str) -> set[Role] | None:
        assert isinstance(user, User)
        roles_model = self.roles_cls.objects.filter(user=user, context=self).first()
        if roles_model is not None:
            return roles_model.remove(*roles)

    @real_user_only
    def get_roles(self, user: User) -> set[Role] | None:
        roles_model = self.roles_cls.objects.filter(user=user, context=self).first()
        if roles_model is not None:
            # Note, may raise AssertionError if some roles are invalid
            roles = roles_model.validate_roles(*roles_model.assigned)
            if roles:
                return roles
        return None

    @real_user_only
    def has_roles(self, user: User, *roles: str | Role) -> bool:
        qs = self.roles_cls.objects.filter(user=user, context=self)
        for role in roles:
            qs = qs.filter(assigned__contains=role)
        return qs.exists()

    @real_user_only
    def has_any_roles(self, user: User, *roles: str | Role) -> bool:
        qs = self.roles_cls.objects.filter(user=user, context=self)
        or_queries = functools.reduce(
            or_, [models.Q(assigned__contains=r) for r in roles]
        )
        return qs.filter(or_queries).exists()

    def get_userids_with_roles(self, *roles: str | Role):
        qs = self.roles_cls.objects.filter(context=self)
        for role in roles:
            qs = qs.filter(assigned__contains=role)
        return qs.values_list("user", flat=True)

    def get_userids_with_any_roles(self, *roles):
        qs = self.roles_cls.objects.filter(context=self)
        or_queries = functools.reduce(
            or_, [models.Q(assigned__contains=r) for r in roles]
        )
        return qs.filter(or_queries).values_list("user", flat=True)

    class Meta:
        abstract = True


class Roles(ABCModel):
    """Context for role assignments"""

    assigned: list[str] | set[str]
    valid_roles: dict[str, Role]

    # It's a good idea to override the user relation to have a sane related_name
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="roles_%(app_label)s_%(class)s",
    )

    @property
    @abstractmethod
    def context(self) -> RoleContextMixin:
        """
        Create a ForeignKey relation to the model that acts as context for this roleset. For instance Meeting
        """

    class Meta:
        abstract = True
        # Note: This isn't inherited to any other subclassing model!
        unique_together = (("user", "context"),)

    def add(self, *roles: Role | str) -> set[Role] | None:
        checked = self.validate_roles(*roles)
        assigned = {self.valid_roles[x] for x in self.assigned}
        query_add = self.get_required_roles(*checked)
        new_roles = query_add - assigned
        if new_roles:
            self.assigned = assigned | new_roles
            self.save()
            roles_added.send(sender=self.__class__, instance=self, roles=new_roles)
            return new_roles
        return None

    def remove(self, *roles: Role | str) -> set[Role] | None:
        checked = self.validate_roles(*roles)
        assigned = set(self.assigned)
        query_remove = self.get_reverse_required_roles(*checked)
        remove_roles = assigned & query_remove
        if remove_roles:
            self.assigned = assigned - remove_roles
            self.save()
            roles_removed.send(sender=self.__class__, instance=self, roles=remove_roles)
            # Cleanup roles if all were removed
            if not self.assigned:
                self.delete()
            return remove_roles
        return None

    def get_required_roles(self, *roles: Role) -> set[Role]:
        required = set()
        for x in roles:
            required.add(x)
            if x.requires:
                required.update(self.get_required_roles(*x.requires))
        return required

    def get_reverse_required_roles(self, *roles: Role) -> set[Role]:
        """If you aim to remove for instance the role Proposer - the participant role will be removed also."""
        required = set()
        to_check = set(roles)
        for role in self.valid_roles.values():
            if role.requires & to_check or role in to_check:
                required.add(role)
        return required

    def validate_roles(self, *roles: Role | str) -> set[Role]:
        found = set()
        for x in roles:
            if isinstance(x, Role):
                assert x in self.valid_roles, (
                    f"{x} is not a valid role for this context"
                )
            else:
                assert isinstance(x, str), f"{x} is not an instance of Role"
                x = self.valid_roles[x]
            found.add(x)
        return found

    def __contains__(self, role: Role | str):
        if isinstance(role, Role):
            role = role.name
        return role in self.assigned

    @classmethod
    def related_model_natural_key(cls) -> str:
        related = cls.context.field.related_model
        return f"{related._meta.app_label}.{related._meta.model_name.lower()}"

    def save(self, **kwargs):
        # FIXME: This will cause a lot of lookups
        if self.user.organisation is None:
            # Just skip this
            ...
        elif self.context.organisation is None:
            logger.warning(
                f"Context {self.context} has no organisation, assigning user roles blindly"
            )
        else:
            if self.user.organisation != self.context.organisation:
                raise IntegrityError(
                    f"User {self.user} is attached to another organisation."
                )
        super().save(**kwargs)

    def __str__(self):
        return f"{self.__class__.__name__} ({self.pk}) {getattr(self.context, 'title', self.context)}"

    def __repr__(self):
        return f"{self.__class__.__name__} ({self.pk})"

    # annotations


class BaseContent(RulesModelMixin, ABCModel):
    body = RichTextField(blank=True, default="", html_cleaner=strict_clean_html)
    created = models.DateTimeField(editable=False, default=now)
    author: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        editable=False,
        null=True,
        related_name="author_%(app_label)s_%(class)s",
    )
    modified = models.DateTimeField(editable=False, auto_now=True)
    mentions = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="mentions_%(app_label)s_%(class)s",
        blank=True,
    )
    tags = ArrayField(
        models.CharField(max_length=100), default=list, blank=True, editable=True
    )
    # Annotations
    id: int

    class Meta:
        abstract = True

    def __repr__(self):
        return f"<{self.__class__.__name__}: {self}>"

    def __str__(self):
        for attr in ("title", "body"):
            v = getattr(self, attr, None)
            if v:
                break
        if not v:
            v = f"M:{self.pk}"
        return v[:50]
