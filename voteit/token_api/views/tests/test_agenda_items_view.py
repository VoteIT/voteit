from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.reverse import reverse
from rest_framework.test import APITestCase

from voteit.agenda.models import AgendaItem
from voteit.agenda.statemachines import AgendaItemStateMachine
from voteit.organisation.models import Organisation
from voteit.token_api.models import MeetingAPIKey
from voteit.token_api.models import create_api_key_user

User = get_user_model()

LIST_URL = "token-api:agenda-items-list"
DETAIL_URL = "token-api:agenda-items-detail"

PRIVATE = AgendaItemStateMachine.private.value
UPCOMING = AgendaItemStateMachine.upcoming.value
ONGOING = AgendaItemStateMachine.ongoing.value
CLOSED = AgendaItemStateMachine.closed.value


class AgendaItemsViewTest(APITestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.org = Organisation.objects.get(pk=1)
        cls.meeting = cls.org.meetings.get(pk=1)
        cls.participant = User.objects.get(username="participant")
        # States are set directly - make_ongoing needs an ongoing meeting, and
        # this view never touches the state machine.
        cls.closed_ai = cls.meeting.agenda_items.create(title="Closed", state=CLOSED)
        cls.ongoing_ai = cls.meeting.agenda_items.create(title="Ongoing", state=ONGOING)
        cls.upcoming_ai = cls.meeting.agenda_items.create(
            title="Upcoming", state=UPCOMING
        )
        cls.private_ai = cls.meeting.agenda_items.create(title="Private", state=PRIVATE)
        # A second meeting the key must never reach
        cls.other_meeting = cls.org.meetings.create(title="Other meeting")
        cls.other_ai = cls.other_meeting.agenda_items.create(
            title="Other", state=ONGOING
        )

    def _create_key(self, scopes, meeting=None):
        meeting = meeting or self.meeting
        obj, key = MeetingAPIKey.objects.create_key(
            name="Test key",
            scopes=scopes,
            meeting=meeting,
            user=create_api_key_user(meeting),
        )
        return obj, key

    def _api_key_client(self, scopes=("agenda_items.*",)):
        _, key = self._create_key(scopes=list(scopes))
        self.client.credentials(HTTP_AUTHORIZATION=f"Api-Key {key}")

    def _titles(self, response):
        return sorted(x["title"] for x in response.json())

    # --- authentication ---

    def test_unauthenticated_returns_403(self):
        self.assertEqual(self.client.get(reverse(LIST_URL)).status_code, 403)

    def test_revoked_key_returns_403(self):
        obj, key = self._create_key(scopes=["agenda_items.*"])
        obj.revoked = True
        obj.save(update_fields=["revoked"])
        self.client.credentials(HTTP_AUTHORIZATION=f"Api-Key {key}")
        self.assertEqual(self.client.get(reverse(LIST_URL)).status_code, 403)

    def test_session_auth_returns_empty(self):
        self.client.force_login(self.participant)
        response = self.client.get(reverse(LIST_URL))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.ongoing_ai.pk])).status_code,
            404,
        )

    # --- scopes ---

    def test_wrong_scope_returns_403(self):
        self._api_key_client(scopes=["meeting.list"])
        response = self.client.get(reverse(LIST_URL))
        self.assertEqual(response.status_code, 403)
        self.assertIn("agenda_items.list", response.json()["detail"])
        self.assertIn("agenda_items.*", response.json()["detail"])

    def test_retrieve_scope_does_not_grant_list(self):
        self._api_key_client(scopes=["agenda_items.retrieve"])
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.ongoing_ai.pk])).status_code,
            200,
        )
        response = self.client.get(reverse(LIST_URL))
        self.assertEqual(response.status_code, 403)
        self.assertIn("agenda_items.list", response.json()["detail"])

    def test_wildcard_scope_grants_all_actions(self):
        self._api_key_client(scopes=["agenda_items.*"])
        self.assertEqual(self.client.get(reverse(LIST_URL)).status_code, 200)
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.ongoing_ai.pk])).status_code,
            200,
        )

    def test_exact_scopes_allowed(self):
        self._api_key_client(scopes=["agenda_items.list", "agenda_items.retrieve"])
        self.assertEqual(self.client.get(reverse(LIST_URL)).status_code, 200)
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.ongoing_ai.pk])).status_code,
            200,
        )

    # --- list ---

    def test_list_is_scoped_to_key_meeting(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Other", self._titles(response))
        self.assertTrue(all(x["meeting"] == self.meeting.pk for x in response.json()))

    def test_list_excludes_private(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL))
        self.assertEqual(self._titles(response), ["Closed", "Ongoing", "Upcoming"])

    def test_list_serializer_has_no_body(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL))
        self.assertNotIn("body", response.json()[0])
        self.assertIn("related_modified", response.json()[0])
        self.assertIn("order", response.json()[0])

    def test_list_query_count_is_flat(self):
        self._api_key_client()
        url = reverse(LIST_URL)
        self.client.get(url)  # warm up: last_used is written once per minute
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for i in range(10):
            self.meeting.agenda_items.create(title=f"Extra {i}", state=UPCOMING)
        with CaptureQueriesContext(connection) as many:
            response = self.client.get(url)
        self.assertEqual(len(response.json()), 13)
        # with_related_modified() annotates instead of resolving per row
        self.assertEqual(len(many), len(few))

    # --- filtering ---

    def test_filter_by_state(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL), {"state": "ongoing"})
        self.assertEqual(self._titles(response), ["Ongoing"])

    def test_filter_by_state_returns_every_match_in_order(self):
        # Nothing enforces a single ongoing item, so ?state=ongoing can hold
        # several - a display must cope with that.
        second = self.meeting.agenda_items.create(title="Also ongoing", state=ONGOING)
        AgendaItem.objects.filter(pk=second.pk).update(order=0)
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL), {"state": "ongoing"})
        self.assertEqual(
            [x["pk"] for x in response.json()], [second.pk, self.ongoing_ai.pk]
        )

    def test_filter_by_state_is_scoped_to_key_meeting(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL), {"state": "ongoing"})
        self.assertNotIn("Other", self._titles(response))

    def test_filter_by_several_states(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL), {"state": "ongoing,upcoming"})
        self.assertEqual(self._titles(response), ["Ongoing", "Upcoming"])

    def test_filter_by_private_is_rejected(self):
        self._api_key_client()
        response = self.client.get(reverse(LIST_URL), {"state": "private"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("state", response.json())

    def test_filter_by_unknown_state_is_rejected(self):
        self._api_key_client()
        self.assertEqual(
            self.client.get(reverse(LIST_URL), {"state": "nonsense"}).status_code, 400
        )

    # --- retrieve ---

    def test_retrieve_includes_body(self):
        self.ongoing_ai.body = "Some text"
        self.ongoing_ai.save(update_fields=["body"])
        self._api_key_client()
        response = self.client.get(reverse(DETAIL_URL, args=[self.ongoing_ai.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["pk"], self.ongoing_ai.pk)
        self.assertIn("Some text", response.json()["body"])

    def test_retrieve_private_returns_404(self):
        self._api_key_client()
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.private_ai.pk])).status_code,
            404,
        )

    def test_retrieve_other_meeting_returns_404(self):
        self._api_key_client()
        self.assertEqual(
            self.client.get(reverse(DETAIL_URL, args=[self.other_ai.pk])).status_code,
            404,
        )
