from __future__ import annotations

from abc import abstractmethod
from logging import getLogger
from typing import TYPE_CHECKING

from django.db import models
from rules.contrib.models import RulesModelMixin

from voteit.core.abcs import MeetingContext

if TYPE_CHECKING:
    from django_stubs_ext import StrOrPromise
    from voteit.meeting.models import Meeting

logger = getLogger(__name__)


class AccessPolicy(RulesModelMixin, MeetingContext):
    """
    Subclass this to create an access policy.

    The tests for this class are in voteit.access_policy.app.automatic
    """

    active = models.BooleanField(default=False)
    meeting: models.OneToOneField[Meeting] = models.OneToOneField(
        "meeting.Meeting",
        on_delete=models.CASCADE,
        related_name="%(app_label)s_%(class)s",
    )

    class Meta:
        abstract = True

    if TYPE_CHECKING:
        name: str
        title: StrOrPromise
    else:

        @property
        @abstractmethod
        def name(self) -> str:
            """
            Name of access policy, used as ID.
            """

        @property
        @abstractmethod
        def title(self) -> str:
            """
            Human-readable name
            """

    def __str__(self):
        return f"{self.__class__.__name__} for meeting {self.meeting.pk}"
