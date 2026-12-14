"""
Blank a user's personal data without deleting the row.

For users who can't simply be deleted because content or roles reference
them. Every reference and the pk stay, so meeting records stay intact; what
identifies the person goes.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from itertools import groupby
from logging import getLogger
from operator import attrgetter
from typing import NamedTuple

from bs4 import BeautifulSoup
from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter
from django.apps import apps
from django.conf import settings
from django.db import models
from django.db import transaction
from django.db.models.functions import Cast
from django.utils import translation
from django.utils.text import slugify
from django.utils.timezone import now
from django.utils.translation import gettext

from voteit.core.sessions import end_user_access

logger = getLogger(__name__)


@transaction.atomic
def anonymise_user(user) -> None:
    """
    Blank the user row and the identity data of invites they used, delete their
    votes, and remove their login methods so nobody can get into the account
    again.
    """
    from voteit.invites.models import MeetingInvite
    from voteit.poll.jobs import schedule_poll_status_publish
    from voteit.poll.models import Vote
    from voteit.poll.statemachines import PollStateMachine

    image_name = user.image.name if user.image else None
    blank_mentions(user)
    rename_proposal_ids(user)
    user.first_name = ""
    user.last_name = ""
    user.email = ""
    # Unique and required, so it can't be blank.
    user.username = f"removed-{user.pk}"
    user.userid = None
    user.identity_id = None
    user.img_url = None
    user.image = None
    user.set_unusable_password()
    user.is_active = False
    user.is_staff = False
    user.is_superuser = False
    user.anonymised = now()
    user.save()
    for invite in MeetingInvite.objects.filter(used_by=user).exclude(user_data={}):
        invite.user_data = {}
        invite.save(update_fields=["user_data", "modified"])
    # Closed polls keep their ballots and result on the poll, so only ongoing
    # ones change -- their vote count needs publishing.
    votes = Vote.objects.filter(user=user)
    ongoing_poll_pks = set(
        votes.filter(poll__state=PollStateMachine.ongoing.value).values_list(
            "poll_id", flat=True
        )
    )
    votes.delete()
    for poll_pk in ongoing_poll_pks:
        transaction.on_commit(
            lambda poll_pk=poll_pk: schedule_poll_status_publish(poll_pk)
        )
    # Holds the provider's uid, tokens and verified addresses.
    user.social_auth.all().delete()
    if image_name:
        storage = user._meta.get_field("image").storage
        transaction.on_commit(lambda: storage.delete(image_name))
    blank_actor_details(user.pk)
    transaction.on_commit(lambda: end_user_access(user.pk))
    logger.info("Anonymised user %s", user.pk)


def blank_actor_details(user_pk: int) -> int:
    """
    Remove the email and IP address auditlog stores on entries the user made.
    The entries themselves stay until archive_auditlog removes them, see voteit.stats.archive.
    Also run on every user delete, see signals.py.
    """
    from auditlog.models import LogEntry

    return (
        LogEntry.objects.filter(actor_id=user_pk)
        .filter(
            models.Q(actor_email__isnull=False) | models.Q(remote_addr__isnull=False)
        )
        .update(actor_email=None, remote_addr=None)
    )


def removed_user_label(pk: int) -> str:
    """Shown in place of an anonymised user's name, in the active language."""
    return gettext("Removed user (%(pk)s)") % {"pk": pk}


def removed_userid(pk: int) -> str:
    """
    Shown in place of an anonymised user's userid: the label, slugified.

    >>> removed_userid(12)
    'removed-user-12'
    >>> from django.utils import translation
    >>> with translation.override("sv"):
    ...     removed_userid(12)
    'borttagen-anvandare-12'
    """
    return slugify(removed_user_label(pk))


#: data-value of a mention of a removed user. Can't be a userid, so the
#: frontend can tell it apart and show its own label.
REMOVED_MENTION = ":removed:"


# Written like the cleaners write it: <br> and no entities for non-ASCII text
_FORMATTER = HTMLFormatter(
    entity_substitution=EntitySubstitution.substitute_xml,
    void_element_close_prefix=None,
)


def replace_mentions(html: str, user_pk: int) -> str:
    """
    Blank the name in @mentions of the user. Quill stores it in the body, both
    as data-value and as the visible text.

    >>> from voteit.core.testing import mk_usertag
    >>> html = "<p>Hi " + mk_usertag(5) + " and " + mk_usertag(6, name="Joe") + "</p>"
    >>> result = replace_mentions(html, 5)
    >>> "Jane Doe" in result
    False
    >>> '<span class="mention" data-denotation-char="@" data-id="5" data-index="0" data-value=":removed:"></span>' in result
    True
    >>> "Joe" in result
    True

    Text around them is kept as written
    >>> replace_mentions("<p>Fråga " + mk_usertag(5) + " &amp; mig<br></p>", 5)
    '<p>Fråga \\n<span class="mention" data-denotation-char="@" data-id="5" data-index="0" data-value=":removed:"></span>\\n &amp; mig<br></p>'

    Other mentions and hashtags with the same id are left alone
    >>> from voteit.core.testing import mk_hashtag
    >>> html = mk_usertag(6) + mk_hashtag("5")
    >>> replace_mentions(html, 5) == html
    True
    """
    if f'data-id="{user_pk}"' not in html:
        return html
    soup = BeautifulSoup(html, "html.parser")
    found = False
    for tag in soup.find_all(
        "span", attrs={"data-denotation-char": "@", "data-id": str(user_pk)}
    ):
        found = True
        tag["data-value"] = REMOVED_MENTION
        tag.clear()
    return soup.decode(formatter=_FORMATTER) if found else html


def content_models():
    from voteit.core.models import BaseContent

    for model in apps.get_models():
        # Multi-table children share their parent's body
        if (
            issubclass(model, BaseContent)
            and model._meta.get_field("body").model is model
        ):
            yield model


def blank_mentions(user) -> int:
    """
    Blank the user's name in @mentions, in content bodies and in the
    auditlog's copies of them. Written with update(), so no new log entry
    keeps the old body. Also run on every user delete, see signals.py.
    """
    from auditlog.models import LogEntry

    count = 0
    for model in content_models():
        rows = model._base_manager.filter(
            body__contains=f'data-id="{user.pk}"'
        ).values_list("pk", "body")
        for pk, body in rows:
            new_body = replace_mentions(body, user.pk)
            if new_body != body:
                model._base_manager.filter(pk=pk).update(body=new_body)
                count += 1
    # Bodies in changes are JSON strings, so their quotes are escaped
    entries = (
        LogEntry.objects.annotate(changes_str=Cast("changes", models.TextField()))
        .filter(changes_str__contains=f'data-id=\\"{user.pk}\\"')
        .values_list("pk", "changes")
    )
    for pk, changes in entries:
        new_changes = {
            field: [
                replace_mentions(v, user.pk) if isinstance(v, str) else v
                for v in values
            ]
            if isinstance(values, list)
            else values
            for field, values in changes.items()
        }
        if new_changes != changes:
            LogEntry.objects.filter(pk=pk).update(changes=new_changes)
    return count


def replace_hashtags(html: str, mapping: dict[str, str]) -> str:
    """
    Rename #hashtags in a body. Quill stores the tag as data-id, data-value
    and the visible text. Only exact tags in mapping change.

    >>> from voteit.core.testing import mk_hashtag
    >>> html = "<p>" + mk_hashtag("eva-1") + " not " + mk_hashtag("eva-10") + "</p>"
    >>> result = replace_hashtags(html, {"eva-1": "removed-user-12-1"})
    >>> result.count("removed-user-12-1")
    3
    >>> 'data-id="eva-10" data-index="0" data-value="eva-10"' in result
    True
    >>> ">eva-1<" in result or "eva-1\\n" in result
    False

    Text around them is kept as written
    >>> replace_hashtags("<p>Fråga " + mk_hashtag("eva-1") + " &amp; mig<br></p>", {"eva-1": "x-1"})
    '<p>Fråga \\n<span class="mention" data-denotation-char="#" data-id="x-1" data-index="0" data-value="x-1">\\n<span contenteditable="false"><span class="ql-mention-denotation-char">#</span>x-1</span></span>\\n &amp; mig<br></p>'

    @mentions with the same id are left alone
    >>> from voteit.core.testing import mk_usertag
    >>> html = mk_usertag("eva-1", any=True)
    >>> replace_hashtags(html, {"eva-1": "x-1"}) == html
    True
    """
    if not any(f'data-id="{old}"' in html for old in mapping):
        return html
    soup = BeautifulSoup(html, "html.parser")
    found = False
    for tag in soup.find_all("span", attrs={"data-denotation-char": "#"}):
        new = mapping.get(tag.get("data-id"))
        if new is None:
            continue
        found = True
        old = tag["data-id"]
        tag["data-id"] = new
        tag["data-value"] = new
        for text in tag.find_all(string=True):
            if text.strip() == old:
                text.replace_with(text.replace(old, new))
    return soup.decode(formatter=_FORMATTER) if found else html


def meeting_lookup(model) -> str | None:
    """Lookup from a content model to its meeting, or None if it has none."""
    from voteit.meeting.models import Meeting

    if model is Meeting:
        return "pk"
    names = {f.name for f in model._meta.get_fields()}
    if "agenda_item" in names:
        return "agenda_item__meeting"
    if "meeting" in names:
        return "meeting"


def _replace_in_logged_tags(value: str, mapping: dict[str, str]) -> str:
    """
    Auditlog stores an ArrayField as the str() of the list.

    >>> _replace_in_logged_tags("['eva-1', 'eva-10']", {"eva-1": "x-1"})
    "['x-1', 'eva-10']"
    >>> _replace_in_logged_tags("None", {"eva-1": "x-1"})
    'None'
    """
    try:
        tags = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return value
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        return value
    return str([mapping.get(t, t) for t in tags])


def _replace_in_logged_value(field: str, value, mapping: dict[str, str]):
    if not isinstance(value, str):
        return value
    if field == "prop_id":
        return mapping.get(value, value)
    if field == "tags":
        return _replace_in_logged_tags(value, mapping)
    if field == "body":
        return replace_hashtags(value, mapping)
    return value


def _new_proposal_ids(base: str, meeting_pk: int, proposals) -> dict[str, str]:
    """
    Old to new prop_id within one meeting: base plus the old number if it's
    free, else the next one. new_prop_id numbers per meeting too.
    """
    from voteit.proposal.models import Proposal

    pattern = re.compile(rf"^{re.escape(base)}-(\d+)$")
    taken = {
        int(pattern.match(pid).group(1))
        for pid in Proposal._base_manager.filter(
            agenda_item__meeting_id=meeting_pk, prop_id__regex=pattern.pattern
        ).values_list("prop_id", flat=True)
    }
    mapping = {}
    for prop_id in proposals:
        num = re.search(r"-(\d+)$", prop_id)
        num = int(num.group(1)) if num else None
        if num is None or num in taken:
            num = max(taken, default=0) + 1
        taken.add(num)
        mapping[prop_id] = f"{base}-{num}"
    return mapping


class _Prop(NamedTuple):
    pk: int
    prop_id: str
    tags: list[str]
    meeting: int


def rename_proposal_ids(user) -> int:
    """
    Give the user's proposals IDs that don't identify them, like
    "removed-user-12-1" in the organisation's language, and rename the
    hashtag wherever it's used in the same meeting: prop_id, tags, bodies
    and the auditlog's copies of them. IDs of a meeting group (groupid-N)
    are kept. Written with update(), like blank_mentions.
    """
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    from voteit.meeting.models import MeetingGroup
    from voteit.proposal.app.proposal_id import prop_id_base
    from voteit.proposal.models import Proposal

    language = (
        user.organisation.get_language()
        if user.organisation_id
        else settings.LANGUAGE_CODE
    )
    with translation.override(language):
        base = removed_userid(user.pk)
    renamed = re.compile(rf"^{re.escape(base)}-\d+$")
    proposals = [
        _Prop(*row)
        for row in Proposal._base_manager.filter(author=user, agenda_item__isnull=False)
        # groupby below needs them grouped by meeting
        .order_by("agenda_item__meeting_id", "created", "pk")
        .values_list("pk", "prop_id", "tags", "agenda_item__meeting_id")
    ]
    if not proposals:
        return 0
    meeting_pks = {prop.meeting for prop in proposals}
    group_patterns = defaultdict[int, list[re.Pattern]](list)
    for group in MeetingGroup.objects.filter(meeting_id__in=meeting_pks):
        # Slugified and truncated like in the IDs, None if nothing is left
        if group_base := prop_id_base(meeting_group=group, as_group=True):
            group_patterns[group.meeting_id].append(
                re.compile(rf"^{re.escape(group_base)}-\d+$")
            )
    count = 0
    proposal_ct = ContentType.objects.get_for_model(Proposal)
    for meeting_pk, group in groupby(proposals, key=attrgetter("meeting")):
        meeting_props = [
            prop
            for prop in group
            if not renamed.match(prop.prop_id)
            and not any(p.match(prop.prop_id) for p in group_patterns[meeting_pk])
        ]
        if not meeting_props:
            continue
        mapping = _new_proposal_ids(
            base, meeting_pk, [p.prop_id for p in meeting_props]
        )
        olds = list(mapping)
        for p in meeting_props:
            Proposal._base_manager.filter(pk=p.pk).update(
                prop_id=mapping[p.prop_id], tags=[mapping.get(t, t) for t in p.tags]
            )
            count += 1
        # Other content, and the proposals' own bodies
        in_body = models.Q()
        for old in olds:
            in_body |= models.Q(body__contains=f'data-id="{old}"')
        for model in content_models():
            lookup = meeting_lookup(model)
            if lookup is None:
                continue
            content = (
                model._base_manager.filter(**{lookup: meeting_pk})
                .filter(models.Q(tags__overlap=olds) | in_body)
                .values_list("pk", "body", "tags")
            )
            for pk, body, tags in content:
                new_body = replace_hashtags(body, mapping)
                new_tags = [mapping.get(t, t) for t in tags]
                if new_body != body or new_tags != tags:
                    model._base_manager.filter(pk=pk).update(
                        body=new_body, tags=new_tags
                    )
        # Auditlog copies: entries in the meeting, and the proposals' own
        # entries in case they lack "m". Substring match is a prefilter only.
        in_changes = models.Q()
        for old in olds:
            in_changes |= models.Q(changes_str__contains=old)
        entries = (
            LogEntry.objects.filter(
                models.Q(additional_data__m=meeting_pk)
                | models.Q(
                    content_type=proposal_ct,
                    object_pk__in=[str(p.pk) for p in meeting_props],
                )
            )
            .annotate(changes_str=Cast("changes", models.TextField()))
            .filter(in_changes)
            .values_list("pk", "changes")
        )
        for pk, changes in entries:
            new_changes = {
                field: [_replace_in_logged_value(field, v, mapping) for v in values]
                if isinstance(values, list)
                else values
                for field, values in changes.items()
            }
            if new_changes != changes:
                LogEntry.objects.filter(pk=pk).update(changes=new_changes)
    return count
