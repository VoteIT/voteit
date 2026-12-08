from __future__ import annotations

from contextlib import suppress
from logging import getLogger
from typing import Mapping
from typing import OrderedDict
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from pydantic.main import BaseModel
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError
from statemachine.exceptions import TransitionNotAllowed

from voteit.core import NOT_ALLOWED_SM_GUARD
from voteit.core import PERM
from voteit.core.abcs import MeetingContext
from voteit.core.anonymise import removed_userid
from voteit.core.removal import get_user_from_abort_token
from voteit.core.rest_api.validators import SMEventValidator
from voteit.core.utils import get_tagged_hashtags
from voteit.core.utils import get_tagged_userids
from voteit.core.validators import get_invalid_tags
from voteit.core.validators import valid_userid
from voteit.organisation.utils import get_enabled_backends
from voteit.organisation.utils import get_login_provider
from voteit.organisation.utils import get_user_identity_data
from voteit.organisation.utils import get_user_member_ids

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractUser
    from voteit.core.models import BaseContent
    from voteit.meeting.models import Meeting
    from voteit.agenda.models import AgendaItem
    from voteit.meeting.models import MeetingGroup

logger = getLogger(__name__)


class BaseModelSerializer(serializers.ModelSerializer):
    author_kw = "author"

    def get_request_user(self) -> AbstractUser | None:
        # Validate user?
        request = self.context.get("request")
        if request is not None:
            return request.user

    def get_meeting(self, attrs: Mapping | None = None) -> Meeting | None:
        """
        The meeting this serializer operates within, from trusted sources only:
        the instance, the context, or validated attrs.
        """
        from voteit.meeting.models import Meeting

        if self.instance is not None:
            if isinstance(self.instance, MeetingContext):
                return self.instance.meeting
            return None
        meeting = self.context.get("meeting")
        if isinstance(meeting, Meeting):
            return meeting
        if attrs:
            if agenda_item := attrs.get("agenda_item"):
                return agenda_item.meeting
            meeting = attrs.get("meeting")
            if isinstance(meeting, Meeting):
                return meeting
        return None

    def validate(self, attrs):
        """
        Validation caveats here:

        - Validation won't work outside of meeting context.
        - Only moderators can specify other authors.
        - Creating, a missing author is the request user. Updating, it's left as it is.
        """
        attrs = super().validate(attrs)
        meeting = self.get_meeting(attrs)
        if self.instance is None or self.author_kw in attrs:
            attrs[self.author_kw] = self._validate_author(
                attrs.get(self.author_kw), meeting
            )
        if attrs.get("meeting_group") is not None:
            self._validate_meeting_group(attrs["meeting_group"], meeting)
        return attrs

    def _validate_author(self, author, meeting: Meeting | None):
        """A given author, or the request user when none is given."""
        if author is None:
            return self.get_request_user()
        User = get_user_model()
        if not isinstance(author, User):
            raise ValidationError(detail={self.author_kw: "Wrong type"})
        if meeting is None:
            raise ValidationError(
                detail={
                    self.author_kw: "You've specified author outside of a meeting context"
                }
            )
        user = self.get_request_user()
        if (
            user is None
            or user != author
            and not user.has_perm(meeting.get_perm(PERM.MODERATE), meeting)
        ):
            raise PermissionDenied(
                detail={
                    self.author_kw: "You're not a moderator and may not specify author"
                }
            )
        if author not in meeting.participants.all():
            raise ValidationError(
                detail={self.author_kw: "Not an existing meeting participant"}
            )
        return author

    def _validate_meeting_group(
        self, group: MeetingGroup, meeting: Meeting | None
    ) -> None:
        """
        - Moderators can post as any group.
        - Participants can post if they're members of that group.
        """
        from voteit.meeting.models import Meeting

        user = self.get_request_user()
        if user is None:
            raise ValidationError({"meeting_group": "Can't find posting user"})
        if meeting is None:
            raise ValidationError({"meeting_group": "Not within a meeting"})
        if group.meeting_id != meeting.pk:
            raise ValidationError({"meeting_group": _("Meeting group doesn't exist")})
        if (
            user.has_perm(Meeting.get_perm(PERM.MODERATE), meeting)
            or group.members.filter(pk=user.pk).exists()
        ):
            return
        raise ValidationError({"meeting_group": _("You're not a member of this group")})


class OptionalHyperlinkedIdentityField(serializers.HyperlinkedIdentityField):
    def to_representation(self, value):
        if "request" not in self.context:
            return None
        return super().to_representation(value)


class UserListSerializer(serializers.ModelSerializer):
    """
    Drops ``email`` unless the context sets ``show_email`` -- participants can
    list each other, but only moderators may read addresses. Nested use takes
    the flag from the parent's context. See ``voteit.meeting.utils.can_see_emails``.
    """

    def get_fields(self):
        fields = super().get_fields()
        if not self.context.get("show_email"):
            fields.pop("email", None)
        return fields

    class Meta:
        model = get_user_model()
        fields = read_only_fields = (
            "pk",
            "email",
            "img_url",
            "image",
            "userid",
            "first_name",
            "last_name",
            "anonymised",
        )


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = get_user_model()
        read_only_fields = (
            "pk",
            "img_url",
            "organisation",
            "anonymised",
        )
        fields = read_only_fields + (
            "userid",
            "first_name",
            "last_name",
            "email",
            "image",
        )

    def validate_userid(self, value: str):
        try:
            valid_userid(value)
        # FIXME We may want to change to djangos default exception
        except ValueError as exc:
            raise ValidationError(str(exc))
        user = self.context["request"].user
        if (
            self.Meta.model.objects.exclude(pk=user.pk)
            .filter(userid=value, organisation=user.organisation)
            .exists()
        ):
            raise ValidationError("Not unique, try something else")
        return value

    def validate_email(self, value: str):
        user = self.context["request"].user
        if user.email == value:
            return value
        valid_emails = get_user_identity_data(user).get("email", [])
        if value not in valid_emails:
            raise ValidationError(
                _("Email you specified isn't validated. It must exist on your profile.")
            )
        return value


class UserAndRolesSerializer(UserSerializer):
    """
    Expensive operation, should never be used with many objects, due to O(1+n).
    """

    organisation_roles = serializers.SerializerMethodField()
    login_provider = serializers.SerializerMethodField()
    member_ids = serializers.SerializerMethodField()

    def get_organisation_roles(self, instance: AbstractUser):
        roles = instance.organisation_roles.first()
        return [] if roles is None else roles.assigned

    def get_login_provider(self, instance: AbstractUser) -> str | None:
        """
        Which login method this session signed in with, or null.

        A property of the session, not of the user: an account can hold several
        credentials, and only one of them opened this session. It is what the
        client needs to end the session at the provider too -- pair it with that
        provider's ``logout_url`` from ``/api/organisation/``.
        """
        request = self.context.get("request")
        return get_login_provider(request) if request else None

    def get_member_ids(self, instance: AbstractUser) -> list[str] | None:
        """
        Member ids vouched for by the login providers, or null for anyone but the
        requesting user -- ``alternate`` would otherwise pay a query per account.
        Changes are announced with ``user.inv`` on the user's own channel.
        """
        request = self.context.get("request")
        if request is None or request.user.pk != instance.pk:
            return None
        return sorted(get_user_member_ids(instance))

    class Meta(UserSerializer.Meta):
        read_only_fields = UserSerializer.Meta.read_only_fields + ("removal_requested",)
        fields = UserSerializer.Meta.fields + (
            "organisation_roles",
            "login_provider",
            "member_ids",
            "removal_requested",
        )


class MessageSerializer(serializers.Serializer):
    level = serializers.IntegerField()
    level_tag = serializers.CharField()
    message = serializers.CharField()
    tags = serializers.CharField()


class LogoutSerializer(serializers.Serializer):
    everywhere = serializers.BooleanField(
        default=False,
        help_text=(
            "Also end this user's other sessions, on every device, and close "
            "the websockets belonging to them."
        ),
    )


class RequestRemovalSerializer(serializers.Serializer):
    request_removal = serializers.BooleanField(
        help_text=(
            "Ask to have this account and its data removed. False withdraws "
            "the request."
        ),
    )


class AbortRemovalSerializer(serializers.Serializer):
    token = serializers.CharField(help_text="The token from the removal email.")
    invalid_message = _lazy(
        "This link is no longer valid. The removal may already have been aborted."
    )

    def validate_token(self, value: str):
        """Returns the user."""
        user = get_user_from_abort_token(value)
        if user is None:
            raise ValidationError(self.invalid_message)
        return user


class UserConnectionSerializer(serializers.Serializer):
    """
    One way of logging in to this account.
    """

    pk = serializers.IntegerField(read_only=True)
    provider = serializers.CharField(read_only=True)
    title = serializers.SerializerMethodField()
    created = serializers.DateTimeField(read_only=True)
    modified = serializers.DateTimeField(read_only=True)
    is_only_login_method = serializers.SerializerMethodField()

    def get_title(self, instance) -> str:
        backend = get_enabled_backends().get(instance.provider)
        return backend.get_title() if backend else instance.provider

    def get_is_only_login_method(self, instance) -> bool:
        """
        Removing this one would leave the account with no way in.

        Not a refusal -- a credential can land on the wrong account, and its
        owner has to be able to take it back off. The UI warns on this.
        """
        return not instance.user.social_auth.exclude(
            provider=instance.provider
        ).exists()


class ProviderSerializer(serializers.Serializer):
    """
    Names one of the organisation's login methods.
    """

    provider = serializers.CharField(write_only=True)

    def validate_provider(self, value: str):
        organisation = self.context["request"].user.organisation
        if organisation is None:
            raise ValidationError(_("Organisation required"))
        try:
            provider = organisation.get_provider(value)
        except ObjectDoesNotExist:
            raise ValidationError(_("No such login method here."))
        if provider.backend is None:
            # Configured for the org, but left out of this deployment.
            raise ValidationError(_("That login method is not available."))
        return provider


class SMEventSerializer(serializers.Serializer):
    event = serializers.CharField(validators=[SMEventValidator()])

    def __init__(self, instance=None, *args, **kwargs):
        super().__init__(instance=instance, *args, **kwargs)
        if instance is not None and hasattr(instance, "sm"):
            choices = [(e.id, str(e.name)) for e in instance.sm.allowed_events]
            self.fields["event"] = serializers.ChoiceField(choices=choices)

    def to_representation(self, instance):
        return {}

    def update(self, instance, validated_data):
        user = self.context["request"].user
        try:
            self.instance.sm.send(validated_data["event"], user=user)
        except ValidationError as exc:
            if isinstance(exc.detail, Mapping):
                raise exc from exc
            raise ValidationError({"event": exc.detail}) from exc
        except TransitionNotAllowed as exc:
            raise ValidationError({"event": str(exc)}) from exc
        self.instance.save()
        return self.instance


class StateMachineSchemaSerializer(serializers.Serializer):
    """
    Serializes a StateMachine instance into a dict-based schema.

    Shape:
      {
        "states": { "<id>": {"name": "...", "initial": true} },
        "events": {
          "<id>": {
            "name": "...",
            "transitions": [{"from": "...", "to": "...", "validators": [...], "cond": [...]}]
          }
        }
      }
    """

    def to_representation(self, sm):
        event_names = {e.id: str(e.name) for e in sm.events}

        states = {}
        for state in sm.states:
            entry = {"name": str(state.name)}
            if state.initial:
                entry["initial"] = True
            if state.final:
                entry["final"] = True
            states[state.id] = entry

        events = {}
        for state in sm.states:
            for trans in state.transitions:
                cond_names = [c.attr_name for c in trans.cond]
                if NOT_ALLOWED_SM_GUARD in cond_names:
                    continue
                for event in trans.events:
                    event_id = event.id
                    if event_id not in events:
                        events[event_id] = {
                            "name": event_names.get(event_id, event_id),
                            "transitions": [],
                        }
                    events[event_id]["transitions"].append(
                        {
                            "from": trans.source.id,
                            "to": trans.target.id,
                            "validators": [v.attr_name for v in trans.validators],
                            "cond": cond_names,
                        }
                    )

        events = {eid: edata for eid, edata in events.items() if edata["transitions"]}

        return {"states": states, "events": events}


class PydanticFieldSerializer(serializers.JSONField):
    """
    Handles Pydantic representations and changes them to a rest friendly format.
    It doesn't force pydantic in any way, if it's not a pydantic model it's handled as JSON.
    Note that it has no knowledge of what schema it should expect.

    The encoder/decoder doesn't use pydantic either
    >>> from datetime import datetime

    >>> class Greeting(BaseModel):
    ...     msg: str = "Hello"
    ...     timestamp: datetime = datetime(year=1999, month=12, day=24)
    ...

    Any other object just passes through since this is not really a validator
    >>> field = PydanticFieldSerializer()
    >>> field.to_internal_value({"hello": 1})
    {'hello': 1}

    JSON will be handled via pydantic instead
    >>> result = field.to_internal_value(Greeting(msg="hello"))
    >>> result["msg"]
    'hello'
    >>> result["timestamp"]
    datetime.datetime(1999, 12, 24, 0, 0)

    Empty should be okay too
    >>> field.to_internal_value(None)

    Same goes for the other way around - a dict or pydantic model loaded from model field
    >>> field.to_representation({"hi": "there"})
    {'hi': 'there'}

    >>> result = field.to_representation(Greeting(msg="hello"))
    >>> result["msg"]
    'hello'
    >>> result["timestamp"]
    datetime.datetime(1999, 12, 24, 0, 0)
    """

    def __init__(self, *args, **kwargs):
        """Default to DjangoJSONEncoder since it handles more formats"""
        kwargs.setdefault("encoder", DjangoJSONEncoder)
        super().__init__(*args, **kwargs)

    def to_internal_value(self, data):
        if isinstance(data, BaseModel):
            data = data.model_dump()
        return super().to_internal_value(data)

    def to_representation(self, value):
        if isinstance(value, BaseModel):
            value = value.model_dump()
        return super().to_representation(value)


class RichTextSerializerMixin:
    """
    On models with body, tags and mentions, like voteit.core.models.BaseContent

    Beware of this since it overrides the validate method
    """

    partial: bool
    instance: BaseContent
    # Should body tags always exist within tags field?
    add_body_tags: bool = True
    add_body_mentions: bool = True

    def get_user_queryset(self, attrs: OrderedDict) -> models.QuerySet:
        """
        Figure out which queryset to use depending on what's sent in attrs.
        """
        meeting: Meeting | None = attrs.get("meeting", None)
        if isinstance(meeting, models.Model):
            return meeting.participants
        ai: AgendaItem | None = attrs.get("agenda_item", None)
        if isinstance(ai, models.Model):
            return ai.meeting.participants
        # We won't catch errors here. This is kind of the last chance to not "leak" data
        # about users through mentions, so if this doesn't work we need to raise a validation error.
        with suppress(AttributeError, ObjectDoesNotExist):
            return self.instance.meeting.participants
        with suppress(AttributeError, ObjectDoesNotExist):
            return self.instance.agenda_item.meeting.participants
        logger.warning(
            "There's no suitable context to pick up user mentions from. Serializer: %s Data:\n%s",
            self.__class__.__name__,
            attrs,
        )
        User = get_user_model()
        return User.objects.none()

    # FIXME: body might contain bad html-tags. That will be cleaned on save, but do we want to send error messages?
    def validate(self, attrs: OrderedDict):
        """
        We'll use this to populate attrs. Pretty silly but there's no other obvious way?
        """
        if self.partial and "body" not in attrs:
            body = self.instance.body
        else:
            body = attrs.get("body", "")
        if self.partial and "tags" not in attrs:
            tags = self.instance.tags and set(self.instance.tags) or set()
        else:
            tags = set(attrs.get("tags", []))
            # We only need to check updated
            if bad_tags := get_invalid_tags(tags):
                raise ValidationError(
                    {"tags": ["Tags with invalid format: %s" % ", ".join(bad_tags)]}
                )
        # Body tags
        if self.add_body_tags:
            body_tags = get_tagged_hashtags(body)
            if bad_tags := get_invalid_tags(body_tags):
                raise ValidationError(
                    {"body": ["Tags with invalid format: %s" % ", ".join(bad_tags)]}
                )
            tags.update(body_tags)
        # Proper tag check
        attrs["tags"] = sorted(tags)
        # Body mentions
        body_mentions = self.add_body_mentions and get_tagged_userids(body) or set()
        if self.partial and "mentions" not in attrs:
            mentions = set(self.instance.mentions.all().values_list("pk", flat=True))
        else:
            User = get_user_model()
            mentions = set(
                map(
                    lambda x: isinstance(x, User) and x.pk or x,
                    attrs.get("mentions", []),
                )
            )
        # Validate in 2 steps, so we know where things went wrong
        combined_mentions = mentions | body_mentions
        user_qs = self.get_user_queryset(attrs)
        found_users_qs = user_qs.filter(pk__in=combined_mentions)
        found_user_pks = set(found_users_qs.values_list("pk", flat=True))
        invalid = combined_mentions - found_user_pks
        if invalid:
            msg = _("You can only pick existing users within this meeting")
            if body_mentions - found_user_pks:
                raise ValidationError({"body": msg})
            raise ValidationError({"mentions": msg})
        attrs["mentions"] = list(found_users_qs)
        return super().validate(attrs)


class ExportBaseSerializerMixin(serializers.Serializer):
    userid = serializers.SerializerMethodField()
    group_title = serializers.CharField(source="meeting_group.title", required=False)
    group_id = serializers.CharField(source="meeting_group.groupid", required=False)
    tags = serializers.SerializerMethodField()

    class Meta:
        fields = ["userid", "group_title", "group_id", "tags"]

    def get_userid(self, obj) -> str | None:
        if obj.author is None:
            return None
        if obj.author.anonymised:
            return removed_userid(obj.author.pk)
        return obj.author.userid

    def get_tags(self, obj):
        if hasattr(obj, "tags"):
            return ",".join(obj.tags)
        return ""
