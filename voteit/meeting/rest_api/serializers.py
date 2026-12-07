from __future__ import annotations

from contextlib import suppress
from logging import getLogger
from typing import TYPE_CHECKING

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils.text import slugify
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.validators import UniqueTogetherValidator

from voteit.core.anonymise import removed_user_label
from voteit.core.anonymise import removed_userid
from voteit.core.rest_api.fields import RolesField
from voteit.core.rest_api.fields import SameOrgUserField
from voteit.core.rest_api.serializers import BaseModelSerializer
from voteit.core.rest_api.serializers import UserListSerializer
from voteit.core.rest_api.utils import validate_model_add
from voteit.meeting.dialects import dialect_registry
from voteit.meeting.models import GroupMembership
from voteit.meeting.models import GroupRole
from voteit.meeting.models import Meeting
from voteit.meeting.models import MeetingGroup
from voteit.meeting.models import MeetingRoles
from voteit.meeting.rest_api.fields import ModeratorMeetingField
from voteit.meeting.rest_api.fields import ViewableMeetingField
from voteit.meeting.rest_api.validators import RoleValidator
from voteit.meeting.rest_api.validators import DialectInstallableValidator
from voteit.meeting.roles import ROLE_DISCUSSER
from voteit.meeting.roles import ROLE_MODERATOR
from voteit.meeting.roles import ROLE_PARTICIPANT
from voteit.meeting.roles import ROLE_POTENTIAL_VOTER
from voteit.meeting.roles import ROLE_PROPOSER
from voteit.meeting.utils import existing_group_identity
from voteit.meeting.utils import is_valid_groupid
from voteit.meeting.utils import suggest_groupid
from voteit.poll.utils import get_electoral_policy_registry
from voteit.room.rest_api.serializers import CreateRoomSerializer
from voteit.speaker.rest_api.serializers import CreateSpeakerListSystemSerializer

if TYPE_CHECKING:
    from voteit.poll.abcs import ElectoralRegisterPolicy

__all__ = (
    "UserRolesMixin",
    "MeetingSerializer",
    "CreateMeetingSerializer",
    "MeetingDetailSerializer",
    "AgendaOrderSerializer",
    "MeetingRolesSerializer",
    "RoleSerializer",
    "MeetingGroupSerializer",
    "GroupRoleSerializer",
    "GroupMembershipSerializer",
    "ParticipantExportSerializer",
)

logger = getLogger(__name__)


class UserRolesMixin(serializers.Serializer):
    current_user_roles = serializers.SerializerMethodField()

    def get_current_user_roles(self, instance) -> list[str] | None:
        """
        Return current user roles, if available, for a meeting.
        user_roles should be annotated as 'assigned' from MeetingRoles
        """
        if hasattr(instance, "user_roles"):
            # Empty arrays in JS is true...
            return instance.user_roles or None
        if self.context:
            user = self.context["request"].user
            with suppress(ObjectDoesNotExist):
                return instance.roles.get(user=user).assigned


class MeetingSerializer(UserRolesMixin, serializers.HyperlinkedModelSerializer):
    class Meta:
        model = Meeting
        fields = read_only_fields = (
            "url",
            "pk",
            "title",
            "state",
            "start_time",
            "end_time",
            "public",
            "visible_in_lists",
            "current_user_roles",
        )


def validate_er_policy_name(instance: Meeting | None, value: str | None):
    if value:
        reg = get_electoral_policy_registry()
        if value not in reg:
            raise ValidationError(f"No electoral register policy named {value}")
        er_policy: ElectoralRegisterPolicy = reg[value]
        if not er_policy.available:
            # If meeting has no dialect, ER policy isn't available
            if instance is None or instance.installed_dialect is None:
                raise_dialect_only(value)
        if instance is not None and instance.installed_dialect:
            handler = dialect_registry.get_merged_handler(instance.installed_dialect)
            # Check if meeting dialect suggests selected ER policy
            if handler.data.er_policy_name != value:
                raise ValidationError("Meeting dialect locks electoral register policy")
        # ER policy requiring group_votes_active must have a meeting
        if er_policy.group_votes_active and instance is None:
            raise_dialect_only(value)
        # This is only valid for subclasses so maybe move later
        if (
            instance
            and er_policy.group_votes_active is not None
            and instance.group_votes_active != er_policy.group_votes_active
        ):
            raise ValidationError(
                f"Policy '{value}' is not compatible with the meetings group votes setting"
            )

        return value


def raise_dialect_only(value: str):
    raise ValidationError(
        f"Policy '{value}' isn't manually selectable, it must be installed via a meeting dialect"
    )


class CreateRoomOnMeetingSerializer(CreateRoomSerializer):
    class Meta(CreateRoomSerializer.Meta):
        fields = [x for x in CreateRoomSerializer.Meta.fields if x not in ["meeting"]]


class CreateSpeakerListSystemOnMeetingSerializer(CreateSpeakerListSystemSerializer):
    class Meta(CreateSpeakerListSystemSerializer.Meta):
        fields = [
            x
            for x in CreateSpeakerListSystemSerializer.Meta.fields
            if x not in ["meeting", "room"]
        ]


class CreateMeetingSerializer(BaseModelSerializer):
    instance: Meeting | None
    install_dialect = serializers.CharField(
        validators=[DialectInstallableValidator()],
        required=False,
    )
    room = CreateRoomOnMeetingSerializer(required=False)
    sls = CreateSpeakerListSystemOnMeetingSerializer(required=False)

    class Meta:
        model = Meeting
        # FIXME: Which fields do we allow changes to here?
        read_only_fields = [
            "pk",
        ]
        fields = read_only_fields + [
            "title",
            "body",
            "er_policy_name",
            "visible_in_lists",
            "install_dialect",
            "room",
            "sls",
        ]

    def create(self, validated_data):
        user = self.get_request_user()
        if user.organisation is not None:
            validated_data["organisation"] = user.organisation
        with transaction.atomic(durable=True):
            install_dialect = validated_data.pop("install_dialect", None)
            room_data = validated_data.pop("room", None)
            sls_data = validated_data.pop("sls", None)
            instance = super().create(validated_data)
            instance.add_roles(user, ROLE_MODERATOR)
            if install_dialect:
                handler = dialect_registry.get_merged_handler(install_dialect)
                handler.install(instance)
            if room_data:
                room_serializer = CreateRoomSerializer(
                    data={"meeting": instance.pk, **room_data},
                    context=self.context,
                )
                room_serializer.is_valid(raise_exception=True)
                room = room_serializer.save()
                if sls_data:
                    sls_serializer = CreateSpeakerListSystemSerializer(
                        data={"meeting": instance.pk, "room": room.pk, **sls_data},
                        context=self.context,
                    )
                    sls_serializer.is_valid(raise_exception=True)
                    sls_serializer.save()
            else:
                if sls_data:
                    raise ValidationError(
                        {"sls": ["Specifying sls without room isn't allowed."]}
                    )
            return instance

    def validate_er_policy_name(self, value):
        return validate_er_policy_name(self.instance, value)


class MeetingDetailSerializer(UserRolesMixin, BaseModelSerializer):
    dialect = serializers.SerializerMethodField()
    vote_transfer_policy = serializers.SerializerMethodField()

    class Meta:
        model = Meeting
        read_only_fields = [
            "pk",
            "state",
            "start_time",
            "end_time",
            "organisation",
            "current_user_roles",
            "public",
            "installed_dialect",
            "dialect",
            "group_roles_active",
            "group_votes_active",
            "vote_transfer_policy",
            "vote_clearable_after",
        ]
        fields = read_only_fields + [
            "title",
            "body",
            "er_policy_name",
            "visible_in_lists",
        ]

    def validate_er_policy_name(self, value):
        self.instance: Meeting
        value = validate_er_policy_name(self.instance, value)
        if self.instance.polls.filter(state="ongoing").exists():
            raise ValidationError(
                "There are ongoing polls - close them before changing policy."
            )
        return value

    def get_dialect(self, instance: Meeting) -> dict | None:
        if instance.installed_dialect:
            # May cause key error if something's wrong. We'll probably want that.
            try:
                handler = dialect_registry.get_merged_handler(
                    instance.installed_dialect
                )
            except KeyError:
                logger.error(
                    "Installed meeting dialect %s doesn't exist. Meeting pk: %s",
                    instance.installed_dialect,
                    instance.pk,
                )
            else:
                return handler.data.dict(exclude_unset=True)

    def get_vote_transfer_policy(self, instance: Meeting) -> str | None:
        with suppress(KeyError):  # To make testing easier
            if vt := instance.vote_transfer_policy:
                return vt.name


class AgendaOrderSerializer(serializers.Serializer):
    order = serializers.ListSerializer(child=serializers.IntegerField())


class InstallDialectSerializer(serializers.Serializer):
    dialect = serializers.CharField(validators=[DialectInstallableValidator()])


class RemoveDialectSerializer(serializers.Serializer):
    groups = serializers.BooleanField(default=False, required=False)


class MeetingRolesSerializer(serializers.ModelSerializer):
    meeting = serializers.IntegerField(source="context_id", read_only=True)
    user = UserListSerializer(read_only=True)
    assigned = serializers.ListSerializer(child=serializers.CharField())

    class Meta:
        model = MeetingRoles
        fields = read_only_fields = (
            "pk",
            "user",
            "meeting",
            "assigned",
        )


class RoleSerializer(serializers.Serializer):
    role = serializers.CharField(
        max_length=20, validators=[RoleValidator(roles_cls=MeetingRoles)]
    )


class MeetingChangeRolesSerializer(serializers.Serializer):
    meeting = ViewableMeetingField()
    user = SameOrgUserField()
    roles = serializers.ListField(
        child=serializers.CharField(
            max_length=20, validators=[RoleValidator(roles_cls=MeetingRoles)]
        )
    )


class CreateMeetingGroupSerializer(BaseModelSerializer):
    pk = serializers.IntegerField(read_only=True)
    # Optional, generated from title when missing
    groupid = serializers.CharField(max_length=100, required=False, allow_blank=True)

    class Meta:
        model = MeetingGroup
        fields = [
            "pk",
            "body",
            "groupid",
            "meeting",
            "tags",
            "title",
            "votes",
            "show_on_speaker",
            "post_as",
        ]
        # Uniqueness is checked in validate(), DRF's generated validators would make groupid required
        validators = []

    def validate_meeting(self, value):
        validate_model_add(self, MeetingGroup, value)
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None:
            meeting = attrs["meeting"]
            others = meeting.groups.all()
        else:
            meeting = self.instance.meeting
            others = meeting.groups.exclude(pk=self.instance.pk)
        title = attrs.get("title")
        if title is not None and others.filter(title__iexact=title).exists():
            raise ValidationError({"title": "A group with that title already exists."})
        groupid = attrs.get("groupid")
        if groupid:
            # Legacy groupids that aren't slugs stay editable as long as they're unchanged
            if self.instance is None or groupid != self.instance.groupid:
                if not is_valid_groupid(groupid):
                    raise ValidationError({"groupid": "Must be lowercase URL-friendly"})
                if others.filter(groupid=groupid).exists():
                    raise ValidationError(
                        {"groupid": f"GroupID {groupid} already exists"}
                    )
        elif self.instance is None:
            taken = set(others.values_list("groupid", flat=True))
            attrs["groupid"] = suggest_groupid(title, taken)
        else:
            attrs.pop("groupid", None)
        return attrs


class MeetingGroupSerializer(CreateMeetingGroupSerializer):
    pk = serializers.IntegerField(read_only=True)

    class Meta(CreateMeetingGroupSerializer.Meta):
        read_only_fields = [
            "meeting",
        ]
        fields = [
            "pk",
            "body",
            "delegate_to",
            "groupid",
            "tags",
            "title",
            "votes",
            "show_on_speaker",
            "post_as",
        ] + read_only_fields

    def validate_delegate_to(self, value: MeetingGroup | None):
        if value:
            if not isinstance(value, MeetingGroup):
                raise ValidationError("Not a meeting group")
            if self.instance == value:
                raise ValidationError("Delegate to yourself? No.")
            if value.delegate_to_id:
                raise ValidationError("Already delegates to another group.")
            if self.instance.delegations_from.exists():
                raise ValidationError(
                    "Other groups delegates to your group already, clear them first."
                )
        return value


class GroupRoleSerializer(BaseModelSerializer):
    pk = serializers.IntegerField(read_only=True)
    roles = RolesField()

    class Meta:
        model = GroupRole
        exclude = (
            "id",
            "users",
        )


class CreateGroupMembershipSerializer(serializers.ModelSerializer):
    pk = serializers.IntegerField(read_only=True)

    class Meta:
        model = GroupMembership
        exclude = ("id",)
        validators = [
            UniqueTogetherValidator(
                queryset=GroupMembership.objects.all(), fields=["meeting_group", "user"]
            )
        ]

    def validate(self, attrs):
        """
        Make sure role (if it exists) is attached to same meeting as meeting_group
        """
        meeting = attrs["meeting_group"].meeting
        user = attrs["user"]
        if not meeting.has_roles(user, ROLE_PARTICIPANT):
            raise ValidationError(
                {"user": "No user with that ID exist in this meeting"}
            )
        role = attrs.get("role", None)
        if role:
            if not meeting.group_roles_active:
                raise ValidationError(
                    {
                        "role": "'group_roles_active' not set on meeting - no roles can be added to users in groups"
                    }
                )

            if role.meeting != meeting:
                raise ValidationError({"role": "Role doesn't exist in this meeting"})
        return attrs

    def validate_meeting_group(self, value):
        validate_model_add(self, GroupMembership, value)
        return value


class GroupMembershipSerializer(serializers.ModelSerializer):
    pk = serializers.IntegerField(read_only=True)

    class Meta:
        model = GroupMembership
        exclude = ("id",)
        read_only_fields = ["meeting_group", "user", "pk"]

    def validate_role(self, value):
        if value:
            if not self.instance.meeting.group_roles_active:
                raise ValidationError(
                    "'group_roles_active' not set on meeting - no roles can be added to users in groups"
                )
            if value.meeting != self.instance.meeting:
                raise ValidationError("Role doesn't exist in this meeting")
        return value


class BulkMeetingGroupItemSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=100)
    groupid = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=""
    )
    votes = serializers.IntegerField(allow_null=True, required=False, default=None)
    show_on_speaker = serializers.BooleanField(default=True)
    post_as = serializers.BooleanField(default=False)

    def validate_groupid(self, value):
        return slugify(value.strip())


class BulkCreateMeetingGroupsSerializer(serializers.Serializer):
    meeting = ModeratorMeetingField()
    groups = serializers.ListField(
        child=BulkMeetingGroupItemSerializer(),
        min_length=1,
        max_length=250,
    )

    def to_internal_value(self, data):
        groups_raw = data.get("groups")
        if isinstance(groups_raw, str):
            data = {**data, "groups": self._parse_tsv(groups_raw)}
        return super().to_internal_value(data)

    def _parse_tsv(self, tsv: str) -> list[dict]:
        rows = []
        for line in tsv.splitlines():
            parts = line.split("\t")
            row = {}
            if len(parts) > 0 and parts[0]:
                row["title"] = parts[0]
            if len(parts) > 1 and parts[1]:
                row["groupid"] = parts[1]
            if len(parts) > 2 and parts[2]:
                row["votes"] = parts[2]
            if "title" in row:
                rows.append(row)
        return rows

    def validate_groups(self, value: list[dict]) -> list[dict]:
        found_titles: set[str] = set()
        found_ids: set[str] = set()
        dup_title_rows = []
        dup_id_rows = []
        for i, item in enumerate(value, 1):
            title_lower = item["title"].lower()
            if groupid := item["groupid"]:
                if groupid in found_ids:
                    dup_id_rows.append(i)
                found_ids.add(groupid)
            if title_lower in found_titles:
                dup_title_rows.append(i)
            found_titles.add(title_lower)
        errors = []
        if dup_title_rows:
            errors.append(
                f"Duplicate titles at rows: {', '.join(map(str, dup_title_rows))}"
            )
        if dup_id_rows:
            errors.append(
                f"Duplicate groupids at rows: {', '.join(map(str, dup_id_rows))}"
            )
        if errors:
            raise ValidationError(errors)
        return value

    def validate(self, data):
        meeting = data["meeting"]
        taken, title_map = existing_group_identity(meeting)
        taken.update(item["groupid"] for item in data["groups"] if item["groupid"])
        explicit_ids = {item["groupid"] for item in data["groups"] if item["groupid"]}
        clash_rows = []
        dup_id_rows = []
        for i, item in enumerate(data["groups"], 1):
            existing = title_map.get(item["title"].lower())
            if not item["groupid"]:
                if existing is None:
                    item["groupid"] = suggest_groupid(item["title"], taken)
                elif existing in explicit_ids:
                    # Another row targets that group by groupid
                    dup_id_rows.append(i)
                else:
                    # Titles are unique, so this updates the group that has it
                    item["groupid"] = existing
            elif existing is not None and existing != item["groupid"]:
                clash_rows.append(i)
        errors = []
        if clash_rows:
            errors.append(
                f"Titles already used by other groups at rows: {', '.join(map(str, clash_rows))}"
            )
        if dup_id_rows:
            errors.append(
                f"Rows match a group another row sets by groupid: {', '.join(map(str, dup_id_rows))}"
            )
        if errors:
            raise ValidationError({"groups": errors})
        return data


class BulkDeleteMeetingGroupsSerializer(serializers.Serializer):
    meeting = ModeratorMeetingField()
    pks = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=250
    )

    def validate_meeting(self, value: Meeting):
        if not value.is_upcoming:
            raise ValidationError(
                f"Meeting must be in 'upcoming' state to bulk delete groups, current state is '{value.state}'."
            )
        return value

    def validate(self, data):
        meeting = data["meeting"]
        pks = data["pks"]
        qs = MeetingGroup.objects.filter(pk__in=pks, meeting=meeting)
        if qs.count() != len(set(pks)):
            raise ValidationError(
                "One or more groups not found in the specified meeting."
            )
        data["groups"] = qs
        return data


class MeetingGroupExportSerializer(serializers.ModelSerializer):
    class Meta:
        model = MeetingGroup
        fields = [
            "title",
            "groupid",
            "votes",
        ]


class ParticipantExportSerializer(serializers.ModelSerializer):
    first_name = serializers.SerializerMethodField()
    last_name = serializers.CharField()
    email = serializers.CharField()
    userid = serializers.SerializerMethodField()
    moderator = serializers.SerializerMethodField()
    potential_voter = serializers.SerializerMethodField()
    discusser = serializers.SerializerMethodField()
    proposer = serializers.SerializerMethodField()

    def get_first_name(self, roles: MeetingRoles) -> str:
        if roles.anonymised:
            return removed_user_label(roles.user_id)
        return roles.first_name

    def get_userid(self, roles: MeetingRoles) -> str | None:
        if roles.anonymised:
            return removed_userid(roles.user_id)
        return roles.userid

    def get_moderator(self, roles: MeetingRoles) -> bool:
        return ROLE_MODERATOR in roles.assigned

    def get_potential_voter(self, roles: MeetingRoles) -> bool:
        return ROLE_POTENTIAL_VOTER in roles.assigned

    def get_discusser(self, roles: MeetingRoles) -> bool:
        return ROLE_DISCUSSER in roles.assigned

    def get_proposer(self, roles: MeetingRoles) -> bool:
        return ROLE_PROPOSER in roles.assigned

    class Meta:
        model = MeetingRoles
        exclude = ("id", "assigned", "context", "user")
