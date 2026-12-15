from __future__ import annotations

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import SimpleTestCase
from django.test import TestCase

from voteit.agenda.models import AgendaItem
from voteit.meeting.models import Meeting
from voteit.meeting.roles import ROLE_POTENTIAL_VOTER
from voteit.meeting.statemachines import MeetingStateMachine
from voteit.poll.app.er_policies.auto_always import AutoAlways
from voteit.poll.app.er_policies.auto_before_poll import AutoBeforePoll
from voteit.poll.app.polls.combined_simple import CombinedSimple
from voteit.poll.app.polls.combined_simple import CombinedSimpleVoteSchema
from voteit.poll.app.polls.historic import HistoricVoteData
from voteit.poll.app.polls.historic import HistoricWithVoteData
from voteit.poll.app.polls.majority import Majority
from voteit.poll.app.polls.majority import MajorityVoteSchema
from voteit.poll.app.polls.simple import Simple
from voteit.poll.app.polls.simple import SimplePollResult
from voteit.poll.exceptions import ElectoralRegisterMissing
from voteit.poll.exceptions import InvalidPollMethod
from voteit.poll.exceptions import NotAllowedToVote
from voteit.poll.models import ElectoralRegister
from voteit.poll.models import Poll
from voteit.poll.registries import er_policy
from voteit.poll.registries import vote_transfer_policies
from voteit.poll.testing import UnrestrictedVoteTransferER
from voteit.poll.testing import UnrestrictedVoteTransferPolicy
from voteit.proposal.models import Proposal

User = get_user_model()


class _HistoricDummy(HistoricWithVoteData):
    """Concrete stand-in; HistoricWithVoteData is abstract."""

    name = "dummy"


class PollMethodTests(TestCase):
    @property
    def _cut(self):
        from voteit.poll.abcs import PollMethod

        return PollMethod

    def test_registration(self):
        from voteit.core.component import Registry

        poll_method = Registry(self._cut)

        @poll_method
        class HelloMethod(self._cut):
            title = "Hello"
            name = "hello"
            result_schema = None
            vote_schema = None

            class Meta:
                app_label = "poll"

            def vote_to_str(self, data):
                pass

            def vote_to_obj(self, text):
                pass

            def calculate_result(self, counter):
                pass

        self.assertIn("hello", poll_method)


class VoteJsonTests(SimpleTestCase):
    """Pin the exact bytes of every vote string built by ``vote_json``.

    ``Poll.finalize_vote_data`` uses the serialised vote verbatim as a Counter
    key and hashes it into ``ballot_checksum``, so the spacing is stored data,
    not a formatting detail. Every ballot already in the database uses pydantic
    v1's ``", "``/``": "`` separators; v2's ``model_dump_json()`` emits compact
    ones, which would split identical ballots across two keys -- and change the
    checksum -- for any poll open across an upgrade. Replacing ``vote_json``
    with ``model_dump_json()`` must fail here.
    """

    def test_majority(self):
        self.assertEqual(
            '{"choice": 42}',
            Majority(None).vote_to_str(MajorityVoteSchema(choice=42)),
        )

    def test_combined_simple(self):
        # Multi-element and empty lists together pin both separators.
        self.assertEqual(
            '{"yes": [1, 3], "no": [2], "abstain": []}',
            CombinedSimple(None).vote_to_str(
                CombinedSimpleVoteSchema(yes=[3, 1], no=[2])
            ),
        )

    def test_historic(self):
        self.assertEqual(
            '{"what": 1, "ever": "we", "want": false}',
            _HistoricDummy(None).vote_to_str(
                HistoricVoteData(what=1, ever="we", want=False)
            ),
        )

    def test_non_ascii_is_escaped(self):
        # v1 serialised through json.dumps, so ensure_ascii applied; v2 would
        # emit raw UTF-8 and change the checksum of any ballot holding one.
        self.assertEqual(
            '{"name": "\\u00c5sa"}',
            _HistoricDummy(None).vote_to_str(HistoricVoteData(name="Åsa")),
        )

    def test_compact_separators_would_regress(self):
        # Guards the reason vote_json exists at all.
        data = CombinedSimpleVoteSchema(yes=[3, 1], no=[2])
        self.assertNotEqual(
            data.model_dump_json(), CombinedSimple(None).vote_to_str(data)
        )

    def test_round_trip(self):
        for method, data in (
            (Majority(None), MajorityVoteSchema(choice=42)),
            (CombinedSimple(None), CombinedSimpleVoteSchema(yes=[3, 1], no=[2])),
        ):
            with self.subTest(method=method.name):
                self.assertEqual(data, method.vote_to_obj(method.vote_to_str(data)))


class PollTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting: Meeting = Meeting.objects.get(pk=1)
        cls.meeting.state = "ongoing"
        cls.meeting.save()
        cls.ai: AgendaItem = cls.meeting.agenda_items.create(state="ongoing")
        cls.poll: Poll = cls.ai.polls.create(method_name="simple")
        cls.prop = cls.poll.proposals.create(agenda_item=cls.ai)
        cls.moderator = User.objects.get(username="moderator")
        cls.participant = User.objects.get(username="participant")
        cls.meeting.add_roles(cls.moderator, ROLE_POTENTIAL_VOTER)
        cls.meeting.add_roles(cls.participant, ROLE_POTENTIAL_VOTER)
        cls.er: ElectoralRegister = cls.meeting.er_policy.create_er()

    def setUp(self):
        self.poll.refresh_from_db()
        self.er.refresh_from_db()

    def test_method(self):
        from voteit.poll.app.polls.simple import Simple

        self.assertIsInstance(self.poll.method, Simple)

    def test_broken_er_name_checked(self):
        self.poll.meeting.er_policy_name = "broken"
        self.poll.meeting.save()
        with self.assertRaises(ElectoralRegisterMissing):
            self.poll.ongoing(force=True)

    def test_opening_poll(self):
        self.poll.ongoing(force=True)
        self.assertEqual("ongoing", self.poll.state)

    def test_assigning_bad_poll_method(self):
        self.poll.method_name = "jeff"
        self.poll.save()
        with self.assertRaises(InvalidPollMethod):
            self.poll.ongoing(force=True)

    def test_closing_poll(self):
        self.poll.ongoing(force=True)
        vote1 = self.poll.votes.create(user=self.participant, vote="yes")
        vote2 = self.poll.votes.create(user=self.moderator, vote="yes")
        votes = self.poll.votes.all()
        self.assertIn(vote1, votes)
        self.assertIn(vote2, votes)
        self.poll.close(force=True)
        self.assertEqual(
            self.poll.result.model_dump(),
            {
                "yes": 2,
                "no": 0,
                "approved": [self.prop.pk],
                "denied": [],
                "vote_count": 2,
            },
        )

    def test_closing_de_facto_empty_poll(self):
        # Add bad votes and close it
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        vote1 = self.poll.votes.create(user=self.participant, vote="yes")
        votes = self.poll.votes.all()
        self.assertIn(vote1, votes)
        # Change ER - remove participant
        er = self.poll.electoral_register
        er.voter_data = {}  # To allow reset
        er.set_voters_from_dict(
            {k: v for k, v in er.get_weight_dict().items() if k != self.participant.pk}
        )
        self.poll.close(force=True)
        self.assertFalse(self.poll.votes.count())
        self.assertEqual("no_result", self.poll.state)

    def test_votes_from_non_voters_removed_on_close(self):
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        vote1 = self.poll.votes.create(user=self.participant, vote="yes")
        vote2 = self.poll.votes.create(user=self.moderator, vote="yes")
        votes = self.poll.votes.all()
        self.assertIn(vote1, votes)
        self.assertIn(vote2, votes)
        # Change ER - remove moderator
        er = self.poll.electoral_register
        new_vals = {
            k: v for k, v in er.get_weight_dict().items() if k != self.moderator.pk
        }
        er.voter_data = {}  # To allow set_voters_from_dict
        er.set_voters_from_dict(new_vals)
        self.poll.close(force=True)
        votes = self.poll.votes.all()
        self.assertIn(vote1, votes)
        self.assertNotIn(vote2, votes)
        self.assertEqual(
            self.poll.result.model_dump(),
            {
                "yes": 1,
                "no": 0,
                "approved": [self.prop.pk],
                "denied": [],
                "vote_count": 1,
            },
        )

    def test_no_er_causes_poll_to_have_no_result(self):
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        vote1 = self.poll.votes.create(user=self.participant, vote="yes")
        vote2 = self.poll.votes.create(user=self.moderator, vote="yes")
        votes = self.poll.votes.all()
        self.assertIn(vote1, votes)
        self.assertIn(vote2, votes)
        self.poll.electoral_register.voter_data = {}
        self.poll.electoral_register.save()
        self.poll.close(force=True)
        self.poll.save()
        votes = self.poll.votes.all()
        self.assertNotIn(vote1, votes)
        self.assertNotIn(vote2, votes)
        self.assertEqual("no_result", self.poll.state)

    def test_abstentions(self):
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        self.poll.votes.create(user=self.moderator, abstain=True)
        self.poll.votes.create(user=self.participant, vote="yes")
        self.poll.close(force=True)
        self.assertEqual(
            self.poll.result.model_dump(),
            {
                "yes": 1,
                "no": 0,
                "approved": [self.prop.pk],
                "denied": [],
                "vote_count": 1,
            },
        )
        self.assertEqual(1, self.poll.abstains)

    def test_checksum(self):
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        self.poll.votes.create(user=self.moderator, vote="no")
        self.poll.votes.create(user=self.participant, vote="yes")
        self.poll.close(force=True)
        self.poll.save()
        self.assertEqual(
            self.poll.ballot_checksum,
            "062cb36e77dd5f6c5d7fb29b96b43d2c54a7f993d37c1887e987acb47f3b03d80dd3e95a30e4197946264234595bd503782114deb1ce2d84aca0e674ab68d76f",
        )
        self.assertEqual('{"no": 1, "yes": 1}', self.poll.ballot_data)

    def test_proposal_state_exceptions(self):
        self.prop.state = "unhandled"
        self.prop.save()
        # Must not cause exception
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        self.poll.votes.create(user=self.moderator, vote="no")
        # Must not cause exception
        self.poll.close(force=True)
        self.poll.save()
        self.assertEqual(
            self.poll.proposals.get().state,
            "unhandled",
            "Proposal state must not cause an exception if it can't change.",
        )

    def test_cancel_resets_locked_proposals(self):
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        self.prop.refresh_from_db()
        self.prop2 = self.poll.proposals.create(agenda_item=self.ai, state="approved")
        self.assertEqual("voting", self.prop.state)
        self.poll.votes.create(user=self.moderator, vote="no")
        self.poll.votes.create(user=self.participant, vote="yes")
        self.poll.cancel(force=True)
        self.poll.save()
        self.prop.refresh_from_db()
        self.assertEqual("published", self.prop.state)
        self.assertEqual("approved", self.prop2.state)

    def test_lock_approved_and_denied_proposals(self):
        approved = self.poll.proposals.create(agenda_item=self.ai, state="approved")
        denied = self.poll.proposals.create(agenda_item=self.ai, state="denied")
        self.poll.upcoming(force=True)
        self.poll.save()
        for prop in (approved, denied):
            prop.refresh_from_db()
            self.assertEqual("voting", prop.state)

    def test_proposal_from_another_meeting(self):
        other_prop = Proposal.objects.create()
        with self.assertRaises(IntegrityError):
            self.poll.proposals.add(other_prop)

    def test_poll_from_another_meeting(self):
        other_prop = Proposal.objects.create()
        with self.assertRaises(IntegrityError):
            other_prop.polls.add(self.poll)

    def test_set_proposals_from_result(self):
        prop_approved = self.poll.proposals.create(agenda_item=self.ai, state="voting")
        prop_denied = self.poll.proposals.create(agenda_item=self.ai, state="voting")
        prop_neither = self.poll.proposals.create(agenda_item=self.ai, state="voting")
        self.poll.result = SimplePollResult(
            yes=2,
            no=1,
            vote_count=None,
            approved=[prop_approved.pk],
            denied=[prop_denied.pk],
        )
        self.poll.set_proposals_from_result()
        prop_approved.refresh_from_db()
        prop_denied.refresh_from_db()
        prop_neither.refresh_from_db()
        self.assertEqual("approved", prop_approved.state)
        self.assertEqual("denied", prop_denied.state)
        self.assertEqual("published", prop_neither.state)


class VoteWeightTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.er = ElectoralRegister.objects.create()
        cls.poll = Poll.objects.create(method_name="simple", electoral_register=cls.er)
        cls.user1 = User.objects.create(username="1")
        cls.user2 = User.objects.create(username="2")
        cls.user3 = User.objects.create(username="3")
        cls.er.set_voters_from_dict({cls.user1.pk: 1, cls.user2.pk: 1, cls.user3.pk: 3})

    def test_poll_result(self):
        prop = self.poll.proposals.create(body="I propose!")
        self.poll.upcoming(force=True)
        self.poll.ongoing(force=True)
        self.poll.votes.create(user=self.user1, vote_data="yes")
        self.poll.votes.create(user=self.user2, vote_data="yes")
        self.poll.votes.create(user=self.user3, vote_data="no")
        self.poll.close(force=True)
        self.assertEqual(
            self.poll.result.model_dump(),
            {
                "yes": 2,
                "no": 3,
                "approved": [],
                "denied": [prop.pk],
                "vote_count": 5,
            },
        )

    def test_get_voter_weight(self):
        self.assertEqual(self.er.get_voter_weight(self.user1), 1)
        self.assertEqual(self.er.get_voter_weight(self.user3), 3)

    def test_get_total_vote_weight(self):
        self.assertEqual(5, self.er.get_total_vote_weight())


class ElectoralRegisterTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting = Meeting.objects.get(pk=1)
        cls.meeting.state = "ongoing"
        cls.meeting.save()
        cls.participant = User.objects.get(username="participant")
        cls.moderator = User.objects.get(username="moderator")
        cls.meeting.add_roles(cls.participant, ROLE_POTENTIAL_VOTER)
        cls.meeting.add_roles(cls.moderator, ROLE_POTENTIAL_VOTER)
        cls.er: ElectoralRegister = cls.meeting.er_policy.create_er()
        cls.er.voter_data = {}  # To allow reset
        cls.er.set_voters_from_dict({cls.participant.pk: 4, cls.moderator.pk: 2})

    def setUp(self):
        # Clear cached things
        self.er: ElectoralRegister = ElectoralRegister.objects.get(pk=self.er.pk)

    def test_get_voter_weight(self):
        self.assertEqual(2, self.er.get_voter_weight(self.moderator))

    def test_get_total_vote_weight(self):
        self.assertEqual(6, self.er.get_total_vote_weight())

    def test_weight_dict(self):
        self.assertEqual(
            {self.moderator.pk: 2, self.participant.pk: 4},
            self.er.weight_dict,
        )

    def test_set_voters_from_dict(self):
        self.er.voter_data = {}  # To allow reset
        self.er.set_voters_from_dict({self.moderator.pk: 3})
        self.assertEqual({self.moderator.pk: 3}, self.er.weight_dict)

    def test_create_er_on_closed_meeting(self):
        self.meeting.state = MeetingStateMachine.closed.value
        self.meeting.save()
        self.meeting.remove_roles(self.participant, ROLE_POTENTIAL_VOTER)
        self.assertFalse(self.meeting.er_policy.new_er_needed())
        self.assertEqual(self.er, self.meeting.er_policy.create_er())

    def test_create_empty_er_on_blank_meeting(self):
        self.meeting.electoral_registers.all().delete()
        self.meeting.roles.all().delete()
        self.assertIsNone(None, self.meeting.latest_er)
        self.assertIsNone(None, self.meeting.er_policy.create_er())

    def test_create_empty_er_on_blank_meeting_er_method_poll_change(self):
        self.meeting.electoral_registers.all().delete()
        self.meeting.roles.all().delete()
        self.meeting.er_policy_name = AutoAlways.name
        self.meeting.save()
        self.assertIsNone(None, self.meeting.latest_er)
        er = self.meeting.er_policy.create_er()
        self.assertIsInstance(er, ElectoralRegister)
        self.assertEqual({}, er.weight_dict)

    def test_create_empty_er_when_last_has_voters(self):
        self.meeting.roles.all().delete()
        er = self.meeting.er_policy.create_er()
        self.assertEqual({}, er.weight_dict)


class ElectoralRegisterManagerTests(TestCase):
    def _mk_meeting_user(self, _id: int):
        meeting = Meeting.objects.create(
            title="Test meeting",
            er_policy_name=AutoBeforePoll.name,
        )
        meeting.state = "ongoing"
        meeting.save()
        user = User.objects.create(username=f"user-{_id}")
        meeting.add_roles(user, ROLE_POTENTIAL_VOTER)

        ai = meeting.agenda_items.create(title="Test agenda item")
        ai.state = "ongoing"
        ai.save()

        poll = ai.polls.create(
            title="Simple test poll",
            method_name=Simple.name,
        )
        poll.proposals.add(ai.proposals.create(author=user))
        poll.upcoming(force=True)
        poll.ongoing(force=True)
        poll.save()
        return meeting, user

    def test_manager(self):
        from voteit.poll.models import ElectoralRegister

        meeting1, user1 = self._mk_meeting_user(1)
        meeting2, _ = self._mk_meeting_user(2)
        self.assertEqual(ElectoralRegister.objects.for_user(user1).count(), 1)
        self.assertEqual(
            ElectoralRegister.objects.for_user(user1).get().meeting, meeting1
        )
        self.assertNotEqual(
            ElectoralRegister.objects.for_user(user1).get().meeting, meeting2
        )


class VoteTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting: Meeting = Meeting.objects.get(pk=1)
        cls.meeting.state = "ongoing"
        cls.meeting.save()
        cls.ai: AgendaItem = cls.meeting.agenda_items.create(state="ongoing")
        cls.poll: Poll = cls.ai.polls.create(method_name="simple")
        cls.prop = cls.poll.proposals.create(agenda_item=cls.ai)
        cls.voter = User.objects.get(username="participant")
        cls.meeting.add_roles(cls.voter, ROLE_POTENTIAL_VOTER)
        cls.poll.ongoing(force=True)
        cls.poll.save()

    def setUp(self):
        self.poll.refresh_from_db()

    def test_add_vote(self):
        self.poll.votes.create(user=self.voter, vote="yes")

    def test_add_abstain_clears_vote(self):
        vote = self.poll.votes.create(user=self.voter, vote="yes")
        self.assertIsNotNone(vote.vote_data)
        vote.abstain = True
        vote.save()
        self.assertIsNone(vote.vote_data)

    def test_lacking_er(self):
        self.poll.electoral_register = None
        self.poll.save()
        self.assertRaises(
            ElectoralRegisterMissing,
            self.poll.votes.create,
            user=self.voter,
            vote="yes",
        )

    def test_not_in_er(self):
        er = self.poll.electoral_register
        er.voter_data = {}  # To allow set_voters_from_dict
        er.set_voters_from_dict(
            {k: v for k, v in er.get_weight_dict().items() if k != self.voter.pk}
        )
        self.assertRaises(
            NotAllowedToVote,
            self.poll.votes.create,
            user=self.voter,
            vote="yes",
        )


@patch.dict(
    vote_transfer_policies,
    {UnrestrictedVoteTransferPolicy.name: UnrestrictedVoteTransferPolicy},
)
@patch.dict(
    er_policy,
    {UnrestrictedVoteTransferER.name: UnrestrictedVoteTransferER},
)
class VoteTransferTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting = Meeting.objects.get(pk=1)
        cls.meeting.state = "ongoing"
        cls.meeting.er_policy_name = UnrestrictedVoteTransferER.name
        cls.meeting.save()
        cls.participant = cls.meeting.participants.get(username="participant")
        cls.other_participant = cls.meeting.participants.create(username="other")
        cls.moderator = cls.meeting.participants.get(username="moderator")
        cls.meeting.add_roles(cls.moderator, ROLE_POTENTIAL_VOTER)
        cls.transfer = cls.meeting.vote_transfers.create(
            source=cls.moderator, target=cls.participant
        )

    def test_trigger_er(self):
        er = self.meeting.er_policy.create_er()
        self.assertEqual({self.participant.pk: 1}, er.weight_dict)
        self.transfer.delete()
        er = self.meeting.er_policy.create_er()
        self.assertEqual({self.moderator.pk: 1}, er.weight_dict)

    def test_duplicate_source(self):
        with self.assertRaises(IntegrityError):
            self.meeting.vote_transfers.create(
                source=self.moderator, target=self.other_participant
            )
