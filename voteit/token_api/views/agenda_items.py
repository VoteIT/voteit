from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins

from voteit.agenda.models import AgendaItem
from voteit.agenda.rest_api.serializers import AgendaItemListSerializer
from voteit.agenda.rest_api.serializers import AgendaItemSerializer
from voteit.agenda.statemachines import AgendaItemStateMachine
from voteit.token_api import register_meeting_api
from voteit.token_api.base import MeetingApiBaseViewSet
from voteit.token_api.filters import AgendaItemFilterSet


@register_meeting_api("agenda-items")
class AgendaItemsView(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    MeetingApiBaseViewSet,
):
    """
    Read-only view of the agenda for the meeting associated with the API key.

    Authenticate with `Api-Key <key>` in the `Authorization` header.
    Private agenda items are never exposed — they're moderator-only drafts.

    **Scopes**

    | Action   | Required scope                              |
    |----------|---------------------------------------------|
    | list     | `agenda_items.list` or `agenda_items.*`     |
    | retrieve | `agenda_items.retrieve` or `agenda_items.*` |

    **Query params (list)**

    - `state` — e.g. `?state=ongoing`. One of `upcoming`, `ongoing`, `closed` or
      `archived`. Separate values with commas to match any of them
      (`?state=ongoing,upcoming`). Invalid values return 400.

    `?state=ongoing` is how a display finds what is being handled right now. It
    can match several items: nothing in VoteIT enforces that only one is ongoing.
    """

    token_api_scope = "agenda_items"
    queryset = AgendaItem.objects.none()
    serializer_class = AgendaItemListSerializer
    detail_serializer_class = AgendaItemSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = AgendaItemFilterSet

    def get_queryset(self):
        if api_key := getattr(self.request, "meeting_api_key", None):
            # The token API runs no rules checks, so this queryset is the whole
            # visibility gate. Excluding private matches what a participant sees.
            return (
                AgendaItem.objects.filter(meeting_id=api_key.meeting_id)
                .exclude(state=AgendaItemStateMachine.private.value)
                .with_related_modified()
            )
        # No key means a session request; expose nothing, as the base view does.
        return AgendaItem.objects.none()

    def get_serializer_class(self):
        if self.action == "retrieve":
            return self.detail_serializer_class
        return super().get_serializer_class()
