from __future__ import annotations

from datetime import datetime
from datetime import timedelta

from django.db import models
from django.db.models import Q
from django.utils.timezone import now

# The RFC 6455 close codes we care about. 1006 is never sent in a close frame --
# it means "closed abnormally, no close frame received", which is exactly what a
# socket that vanished looks like, so it is what we record for one.
NORMAL_CLOSURE = 1000
GOING_AWAY = 1001
# A close frame without a status code. uvicorn's websockets-sansio also reports
# a lost connection with it, so most of these are sockets that vanished.
NO_STATUS_RECEIVED = 1005
ABNORMAL_CLOSURE = 1006

# 4000-4999 is the application-private range. These two say "the session behind
# this socket is gone", which is all the client needs to react to a logout on
# its own -- no notice has to be sent alongside them. They are split because
# the client words the two cases differently: one device, or all of them.
LOGGED_OUT = 4000
LOGGED_OUT_EVERYWHERE = 4001

NORMAL_CLOSE_CODES = (
    NORMAL_CLOSURE,
    GOING_AWAY,
    LOGGED_OUT,
    LOGGED_OUT_EVERYWHERE,
)


class ConnectionQuerySet(models.QuerySet["Connection"]):
    def open(self):
        """Connections that have not reported a close code yet."""
        return self.filter(code__isnull=True)

    def active_since(self, timestamp: datetime):
        return self.filter(last_action__gt=timestamp)

    def online(self, within: timedelta):
        """Open connections that did something within the given window.

        Channels never tells us about connections that vanish without closing,
        so an open connection is only evidence of presence if it has been
        active recently.
        """
        return self.open().active_since(now() - within)

    def stale(self, within: timedelta):
        """Open connections that have been silent for longer than the window.

        The complement of :meth:`online` over the open rows, and served by the
        same partial index. These are almost always sockets that died with the
        process rather than closing, so nothing ever wrote a close code.
        """
        return self.open().filter(last_action__lte=now() - within)

    def with_duration(self):
        """Annotate ``duration`` so it can be shown and sorted on.

        As rough as ``last_action`` itself -- see the class docstring.
        """
        return self.annotate(
            duration=models.ExpressionWrapper(
                models.F("last_action") - models.F("connected_at"),
                output_field=models.DurationField(),
            )
        )

    def user_ids(self):
        """For use as a subquery: ``.filter(pk__in=...user_ids())``."""
        return self.values("user_id")


class Connection(models.Model):
    """A single websocket connection.

    Created when a consumer connects and updated -- throttled -- as it sends
    messages, so ``last_action`` is an estimate rather than exact. ``code`` is
    the websocket close code and is null while the connection is open, so
    "currently online" is ``code__isnull=True``.

    Note there is no foreign key to the user: rows outlive the connection they
    describe and are read in bulk by the stats jobs, so they are deliberately
    decoupled from user deletion.
    """

    user_id = models.PositiveBigIntegerField()
    channel_name = models.CharField(max_length=150)
    connected_at = models.DateTimeField(default=now, blank=True)
    last_action = models.DateTimeField(default=now, blank=True)
    code = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ("-last_action",)
        indexes = [
            # Stats and the active-user purge look connections up by user.
            # The envelope model got this for free from its unique_together.
            models.Index(fields=["user_id"], name="conn_user_id_idx"),
            # "seen recently", regardless of whether the socket is still open.
            models.Index(fields=["last_action"], name="conn_last_action_idx"),
            # "currently online" -- by far the hottest query, and a partial
            # index keeps it small since most rows are long-closed.
            models.Index(
                fields=["last_action"],
                condition=Q(code__isnull=True),
                name="conn_open_last_action_idx",
            ),
        ]

    objects: ConnectionQuerySet = ConnectionQuerySet.as_manager()  # pyright: ignore[reportAssignmentType]

    def __str__(self):
        state = "open" if self.code is None else f"closed ({self.code})"
        return f"Connection {self.channel_name} for user {self.user_id} [{state}]"
