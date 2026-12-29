from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.utils.timezone import now

from voteit.core.abcs import MeetingContext
from voteit.meeting.models import Meeting

if TYPE_CHECKING:
    from voteit.core.models import User


class ParticipantNumber(models.Model):
    """
    A specific number for a specific user within a meeting.
    This works as an alias in situations where it would be impractical to use usernames,
    for instance a plenary debate with bad internet connections. Speakers (users)
    could then have signs with a number on that the moderator simply enters to queue them.
    """

    name = "participant_number"

    number = models.PositiveSmallIntegerField(blank=True)
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    pns: models.ForeignKey[PNSystem] = models.ForeignKey(
        "PNSystem", on_delete=models.CASCADE, related_name="numbers"
    )
    created = models.DateTimeField(editable=False, default=now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "pns"],
                name="%(app_label)s_%(class)s_unique_check_for_user",
            ),
            models.UniqueConstraint(
                fields=["pns", "number"],
                name="%(app_label)s_%(class)s_unique_check_for_number",
            ),
        ]

    def __repr__(self):
        return f"<{self.__class__.__name__}: {self.number}>"

    def __str__(self):
        return f"{self.user}: PN-{self.number}"

    def save(self, **kwargs):
        if self.number is None:
            pn = self.pns.numbers.order_by("-number").first()
            if pn is None:
                self.number = 1
            else:
                self.number = pn.number + 1
        super().save(**kwargs)


class PNSystem(MeetingContext):
    """
    The Participant number system has a 1-1 relation to a meeting.

    Most of the permission checks for this system is delegated to the related meeting,
    so there's no separate role.
    """

    name = "pnsystem"

    meeting = models.OneToOneField(
        Meeting, on_delete=models.CASCADE, null=True, related_name="pn_system"
    )

    def get_user(self, pn: int, default=None) -> User | None:
        for pn_obj in self.numbers.filter(number=pn).all().prefetch_related("user"):
            return pn_obj.user
        return default

    def __repr__(self):
        try:
            return f"<{self.__class__.__name__}: {self.meeting}>"
        except Meeting.DoesNotExist:
            return f"<{self.__class__.__name__} PK:{self.pk}>"

    def __str__(self):
        try:
            return f"PN: {self.meeting}"
        except Meeting.DoesNotExist:
            return f"{self.__class__.__name__} PK:{self.pk}>"

    # Annotations
    numbers: models.QuerySet
    objects: models.Manager
