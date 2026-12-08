from __future__ import annotations

import re
from string import ascii_lowercase
from typing import TYPE_CHECKING

from django.utils.crypto import get_random_string
from django.utils.text import slugify

from voteit.proposal.models import Proposal

if TYPE_CHECKING:
    from voteit.core.models import User as UserType
    from voteit.meeting.models import MeetingGroup

__all__ = ("new_prop_id", "preview_prop_id", "prop_id_base")

BASE_MAX_LEN = 45
FORMAT = "{base}-{n}"


def prop_id_base(
    author: UserType | None = None,
    meeting_group: MeetingGroup | None = None,
    as_group: bool = False,
) -> str | None:
    """
    The prop_id without its number: the group's id, the author's userid or the author's name.
    """
    base = None
    if meeting_group and as_group:
        base = meeting_group.groupid
    elif author is not None:
        base = author.userid or author.get_full_name()
    base = slugify(base, allow_unicode=True)
    if base:
        return base[:BASE_MAX_LEN]


def preview_prop_id(
    author: UserType | None = None,
    meeting_group: MeetingGroup | None = None,
    as_group: bool = False,
) -> str | None:
    """
    The prop_id a proposal not created yet would get, with "{n}" for the number.
    """
    if base := prop_id_base(
        author=author, meeting_group=meeting_group, as_group=as_group
    ):
        return FORMAT.format(base=base, n="{n}")


def new_prop_id(proposal: Proposal) -> str:
    """
    Next free prop_id for this base within the proposal's meeting, like "jane-doe-1".
    Random when there's no meeting or nothing to base it on.
    """
    if proposal.meeting is not None and (
        base := prop_id_base(
            author=proposal.author,
            meeting_group=proposal.meeting_group,
            as_group=proposal.as_group,
        )
    ):
        # Use an exact-prefix regex to avoid "anna" matching "annabel-1".
        # The UniqueConstraint is the backstop for race conditions.
        pattern = rf"^{re.escape(base)}-(\d+)$"
        matching = Proposal.objects.filter(
            agenda_item__meeting=proposal.meeting,
            prop_id__regex=pattern,
        ).values_list("prop_id", flat=True)
        num_part = max(
            (int(re.search(pattern, pid).group(1)) for pid in matching), default=0
        )
        return FORMAT.format(base=base, n=num_part + 1)
    return get_random_string(8, ascii_lowercase)
