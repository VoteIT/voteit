"""
Blank a user's personal data without deleting the row.

For users who can't simply be deleted because content or roles reference
them. Every reference and the pk stay, so meeting records stay intact; what
identifies the person goes.
"""

from __future__ import annotations

from logging import getLogger

from bs4 import BeautifulSoup
from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter
from django.apps import apps
from django.db import models
from django.db import transaction
from django.db.models.functions import Cast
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


def _content_models():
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
    for model in _content_models():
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
