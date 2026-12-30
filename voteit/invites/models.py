from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import timedelta
from functools import reduce
from logging import getLogger
from operator import or_
from typing import TYPE_CHECKING

from auditlog.registry import auditlog
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError
from django.db import models
from django.utils.timezone import now
from rules.contrib.models import RulesModelMixin
from voteit.core.statemachines import StateMachineModelMixin

from voteit.core.abcs import MeetingContext
from voteit.core.decorators import ensure_atomic
from voteit.core.decorators import has_exact_filter
from voteit.core.fields import RolesField
from voteit.invites.statemachines import InviteStateMachine
from voteit.invites.utils import get_invite_adapter_registry
from voteit.meeting.dialects import dialect_registry
from voteit.meeting.models import GroupRole
from voteit.meeting.models import MeetingRoles
from voteit.meeting.models import MeetingGroup
from voteit.meeting.models import Meeting
from voteit.meeting.statemachines import MeetingStateMachine
from voteit.stats.registry import history_log

if TYPE_CHECKING:
    from voteit.core.models import User
    from voteit.core.role import Role
    from voteit.organisation.models import Organisation

logger = getLogger(__name__)


@dataclass
class InviteResult:
    pks: set[str]
    added: int
    changed: int
    existed: int


class MeetingInviteManager(models.Manager):
    """
    Helper to find invites matching a specific user's data.
    """

    def find_open_invites(
        self, *, organisation: Organisation | None = None, **kw
    ) -> models.QuerySet[MeetingInvite]:
        kw["organisation"] = organisation
        return self.find_invites(**kw).filter(state=InviteStateMachine.open.id)

    def find_invites(
        self, *, organisation: Organisation | None = None, **kw
    ) -> models.QuerySet:
        """
        Return any invites matching data.
        This assumes that the data is from a trusted source and is validated somehow.
        """
        reg = get_invite_adapter_registry()
        queries = []
        for k, values in kw.items():
            if not values:
                continue
            if k not in reg:
                logger.warning("Invite search with indexes that doesn't exist: %s", k)
                continue
            adapter = reg[k]
            if not adapter.is_user_data:
                logger.warning("Invite search with indexes that isn't user_data: %s", k)
                continue
            if isinstance(values, str) or not isinstance(values, Collection):
                values = [values]
            queries.append(adapter.query(*values))
        if queries:
            or_queries = reduce(or_, queries)
            qs = self.get_queryset().filter(or_queries)
            if organisation:
                return qs.filter(meeting__organisation=organisation)
            return qs
        return MeetingInvite.objects.none()

    def _ignore_roles(self, meeting: Meeting):
        if meeting.installed_dialect:
            handler = dialect_registry.get_merged_handler(meeting.installed_dialect)
            return set(handler.data.block_roles)
        return set()

    def _update_assigned_roles(
        self,
        meeting: Meeting,
        invites: Collection[MeetingInvite],
        *,
        ignore_roles: set[Role],
    ):
        invites = {x for x in invites if x.used_by_id}
        assigned_user_pks = {x.used_by_id for x in invites if x.used_by_id}
        meeting_roles_dict = {
            user_id: assigned
            for user_id, assigned in meeting.roles.filter(
                user_id__in=assigned_user_pks
            ).values_list("user_id", "assigned")
        }
        for invite in invites:
            current_roles = set(meeting_roles_dict.get(invite.used_by_id, set()))
            set_roles = set(invite.roles)
            if remove_roles := current_roles - set_roles - ignore_roles:
                meeting.remove_roles(invite.used_by, *remove_roles)
            if add_roles := set_roles - current_roles - ignore_roles:
                meeting.add_roles(invite.used_by, *add_roles)

    @ensure_atomic
    def create_or_update_typed(
        self,
        *,
        invite_type,
        values: list[str],
        roles: list[str],
        meeting: Meeting,
    ) -> InviteResult:
        data = [{invite_type: x} for x in values]
        return self.create_or_update_mixed(data=data, roles=roles, meeting=meeting)

    def _build_user_data_query_dict(
        self, *items: dict[str, str]
    ) -> dict[str, set[str]]:
        result = defaultdict(set)
        for item in items:
            for k, v in item.items():
                result[k].add(v)
        return result

    @has_exact_filter("meeting")
    def find_mixed_user_data(
        self, *items: dict[str, str]
    ) -> tuple[
        models.QuerySet[MeetingInvite],
        dict[str, models.QuerySet[MeetingInvite]],
    ]:
        """
        Queries db and checks for intersecting data between different types.
        It's only relevant for data that has several user_data types.

        Returns a sequence with exact matches first, and then the items that might match just one contained in a dict where key is the user data matched.
        """
        # Let's check exact matches first.
        if not items:
            return self.get_queryset().none(), {}
        or_queries = reduce(or_, [models.Q(user_data__contains=x) for x in items])
        exact_qs = self.get_queryset().filter(or_queries)
        # And any values reused in other invites, which could be problematic
        conflicting_single_match = {}
        user_data_query_dict = self._build_user_data_query_dict(*items)
        if len(user_data_query_dict) > 1:
            # No point in doing queries if there was only one query type
            for user_data_type, values in user_data_query_dict.items():
                single_type_qs = self.find_invites(**{user_data_type: values}).exclude(
                    pk__in=exact_qs
                )
                if single_type_qs.exists():
                    conflicting_single_match[user_data_type] = single_type_qs
        return exact_qs, conflicting_single_match

    @ensure_atomic
    def create_or_update_mixed(
        self,
        *,
        data: list[dict[str, str]],
        roles: list[str],
        meeting: Meeting,
    ) -> InviteResult:
        """
        Create invites with mixed data
        """
        exact_qs, conflicting_single_match = self.find_mixed_user_data(*data)
        if conflicting_single_match:
            # FIXME: How do we handle this?
            raise IntegrityError("Partial invites found")
        ignore_roles = self._ignore_roles(meeting)
        roles = sorted(str(x) for x in roles if x not in ignore_roles)
        total_existing = exact_qs.count()
        # This prefetch and the role update is very inefficient. It should be refactored when we have time.
        invite_pks = set(exact_qs.values_list("pk", flat=True))
        needs_role_update_qs = exact_qs.exclude(roles=roles).prefetch_related("used_by")
        for invite in needs_role_update_qs:
            invite.roles = roles
            # We've already excluded var exclude_states
            if invite.state not in (
                InviteStateMachine.open.id,
                InviteStateMachine.accepted.id,
            ):
                invite.state = InviteStateMachine.open.id
            invite.save()
        # Change state of other invites that haven't been touched
        for invite in exact_qs.exclude(
            state__in={InviteStateMachine.open.id, InviteStateMachine.accepted.id}
        ).exclude(pk__in=needs_role_update_qs):
            invite.state = InviteStateMachine.open.id
            invite.save()
        self._update_assigned_roles(
            meeting, needs_role_update_qs, ignore_roles=ignore_roles
        )
        already_correct_count = total_existing - needs_role_update_qs.count()
        already_handled_user_data = list(exact_qs.values_list("user_data", flat=True))
        # Filter any intersecting user_data,
        # ie {'email': 'boo@bees.com'} in {'email': 'boo@bees.com', 'something': 'blabla'} is a match
        add_data = []
        for item in data:
            items = item.items()
            # Is this a subset of any handled data?
            if any(items <= x.items() for x in already_handled_user_data):
                continue
            if item not in add_data:  # Avoid duplicate
                add_data.append(item)
        new_invites = []
        # Bulk create instead? We miss signals but that might not be a problem
        for value in add_data:
            new_invites.append(
                self.create(
                    roles=roles,
                    user_data=value,
                )
            )
        # New, updated, untouched (skipped - either existed and matched exactly or in exclude_states)
        invite_pks.update({x.pk for x in new_invites})
        return InviteResult(
            pks=invite_pks,
            added=len(new_invites),
            changed=needs_role_update_qs.count(),
            existed=already_correct_count,
        )

    def should_expire(self, days: int = 30) -> models.QuerySet[MeetingInvite]:
        """
        We care about both close time for meeting and created time for invites,
        since creating invites for closed meetings should be possible.
        """
        threshold_ts = now() - timedelta(days=days)
        meeting_qs = Meeting.objects.filter(
            state=MeetingStateMachine.closed.value, end_time__lt=threshold_ts
        )
        return MeetingInvite.objects.filter(
            meeting__in=meeting_qs,
            state=InviteStateMachine.open.id,
            created__lt=threshold_ts,
        )


@history_log("meeting__organisation")
@auditlog.register(
    include_fields=[
        "state",
        "used_by",
        "meeting",
        "roles",
        "user_data",
    ],
    mask_fields=["user_data"],
    mask_callable="voteit.invites.utils.user_data_mask",
)
class MeetingInvite(RulesModelMixin, MeetingContext, StateMachineModelMixin):
    name = "meeting_invite"
    sm: InviteStateMachine
    state_machine_name = "voteit.invites.statemachines.InviteStateMachine"
    state = models.CharField(
        default=InviteStateMachine.open.id,
        choices=[(x.id, str(x.name)) for x in InviteStateMachine.states],
    )
    created = models.DateTimeField(default=now, editable=False)
    modified = models.DateTimeField(auto_now=True, editable=False)
    used_at = models.DateTimeField(null=True, blank=True)
    used_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="used_invites",
        null=True,
        blank=True,
    )
    meeting: models.ForeignKey[Meeting] = models.ForeignKey(
        "meeting.Meeting",
        on_delete=models.CASCADE,
        related_name="invites",
    )
    roles = RolesField(max_length=60, role_choices=MeetingRoles.valid_roles.values())
    user_data: models.JSONField[dict, dict] = models.JSONField(
        encoder=DjangoJSONEncoder,
        blank=True,
        default=dict,
    )

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["meeting", "user_data"],
                name="unique_meeting_invite_user_data",
                condition=~models.Q(user_data__exact={}),
            ),
        )

    @ensure_atomic
    def accept(self, user: User):
        """
        Important! Must always run within an atomic block!
        """
        self.sm.accept(user=user)

    def reject(self, user: User | None = None):
        self.sm.reject(user=user)

    def revoke(self, user: User | None = None, force=False):
        self.sm.revoke(user=user, force=force)

    @ensure_atomic
    def change_roles(self, roles: Collection[str]) -> None:
        """
        Set roles, and sync them to the user if the invite was accepted.
        Roles blocked by the meeting's dialect are left out, like in create_or_update_mixed.
        """
        ignore_roles = MeetingInvite.objects._ignore_roles(self.meeting)
        self.roles = sorted(str(x) for x in roles if x not in ignore_roles)
        self.save()
        if self.state == InviteStateMachine.accepted.id:
            MeetingInvite.objects._update_assigned_roles(
                self.meeting, [self], ignore_roles=ignore_roles
            )

    objects = MeetingInviteManager()

    def __repr__(self):
        return f"<{self.__class__.__name__}: {self}>"

    def __str__(self):
        return f"invite:{self.pk}"

    def save(self, **kwargs):
        # very basic don't shoot ourselves in the foot-validation
        if self.user_data:
            if not isinstance(self.user_data, dict):
                raise ValueError("user_data isn't a dict")
            for v in self.user_data.values():
                if not isinstance(v, str):
                    raise IntegrityError(
                        f"All user_data values must be strings. Found: {v}"
                    )
        if self.roles:
            # Make sure they're in the same order all the time
            self.roles = sorted(str(x) for x in self.roles)
        super().save(**kwargs)

    # annotations
    group_annotations: models.QuerySet[MeetingGroupAnnotation]
    meeting_id: int
    used_by_id: int | None


if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    class RelatedMeetingInviteManager(
        RelatedManager[MeetingInvite],  # pyright: ignore[reportGeneralTypeIssues]
        MeetingInviteManager,
    ):
        """Type of ``meeting.invites``."""


@auditlog.register(
    include_fields=[
        "meeting_group",
        "meeting_invite",
        "group_role",
    ],
)
class MeetingGroupAnnotation(models.Model):
    meeting_group = models.ForeignKey(
        MeetingGroup,
        on_delete=models.CASCADE,
        related_name="invite_annotations",
    )
    meeting_invite = models.ForeignKey(
        MeetingInvite,
        on_delete=models.CASCADE,
        related_name="group_annotations",
    )
    group_role = models.ForeignKey(
        GroupRole,
        on_delete=models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["meeting_group", "meeting_invite"],
                name="unique_invite_group_annotation",
            ),
        )

    def get_additional_data(self):
        """For auditlog"""
        return self.meeting_group.get_additional_data()

    objects: models.Manager

    # Annotations
    meeting_group_id: int
    meeting_invite_id: int
    group_role_id: int | None
