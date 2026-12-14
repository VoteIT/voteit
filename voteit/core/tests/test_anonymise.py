import tempfile
from unittest.mock import patch

from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

from voteit.core.anonymise import anonymise_user
from voteit.core.anonymise import REMOVED_MENTION
from voteit.core.anonymise import removed_user_label
from voteit.core.anonymise import removed_userid
from voteit.core.testing import mk_hashtag
from voteit.core.testing import mk_usertag
from voteit.discussion.models import DiscussionPost
from voteit.discussion.rest_api.serializers import DiscussionPostExportSerializer
from voteit.invites.models import MeetingInvite
from voteit.meeting.models import Meeting
from voteit.meeting.models import MeetingGroup
from voteit.poll.models import ElectoralRegister
from voteit.poll.models import Vote
from voteit.proposal.models import Proposal

User = get_user_model()


class AnonymiseUserTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting = Meeting.objects.get(pk=1)
        # Has meeting roles and a social auth in the fixture
        cls.user = User.objects.get(username="moderator")
        cls.user.identity_id = "abc"
        cls.user.img_url = "https://example.com/me.png"
        cls.user.is_staff = True
        cls.user.save()

    def _run(self):
        with (
            patch("voteit.core.sessions.end_tracked_sessions") as end_sessions,
            patch("voteit.messaging.close.close_user_connections") as close,
            self.captureOnCommitCallbacks(execute=True),
        ):
            anonymise_user(self.user)
        self.user.refresh_from_db()
        return end_sessions, close

    def test_blanks_user_row(self):
        pk = self.user.pk
        self._run()
        user = self.user
        self.assertEqual(pk, user.pk)
        self.assertEqual(
            ("", "", "", f"removed-{pk}", None, None, None),
            (
                user.first_name,
                user.last_name,
                user.email,
                user.username,
                user.userid,
                user.identity_id,
                user.img_url,
            ),
        )
        self.assertFalse(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.has_usable_password())
        self.assertIsNotNone(user.anonymised)

    def _mk_logged_entry(self, actor):
        with set_actor(actor, remote_addr="10.0.0.1"):
            self.meeting.agenda_items.create(title="Logged")
        entry = LogEntry.objects.filter(actor=actor).latest("pk")
        self.assertEqual(
            (actor.email, "10.0.0.1"), (entry.actor_email, entry.remote_addr)
        )
        return entry

    def test_blanks_actor_details_in_auditlog(self):
        entry = self._mk_logged_entry(self.user)
        other = self._mk_logged_entry(User.objects.get(username="participant"))
        self._run()
        entry.refresh_from_db()
        self.assertEqual((None, None), (entry.actor_email, entry.remote_addr))
        self.assertEqual(self.user, entry.actor)
        other.refresh_from_db()
        self.assertEqual("10.0.0.1", other.remote_addr)

    def test_blanks_actor_details_on_delete(self):
        user = User.objects.create(
            username="leaving", email="leaving@example.com", organisation_id=1
        )
        entry = self._mk_logged_entry(user)
        user.delete()
        entry.refresh_from_db()
        self.assertEqual(
            (None, None, None), (entry.actor, entry.actor_email, entry.remote_addr)
        )

    def test_keeps_references(self):
        self._run()
        self.assertTrue(self.meeting.has_roles(self.user, "mo"))
        self.assertEqual(self.user.organisation_id, 1)

    def test_removes_login_methods(self):
        self.assertTrue(self.user.social_auth.exists())
        self._run()
        self.assertFalse(self.user.social_auth.exists())

    def test_ends_access(self):
        end_sessions, close = self._run()
        end_sessions.assert_called_once_with(self.user.pk)
        self.assertEqual(self.user.pk, close.call_args.args[0])
        self.assertTrue(close.call_args.kwargs["flush_session"])

    def test_clears_used_invite_data(self):
        used = MeetingInvite.objects.create(
            meeting=self.meeting,
            used_by=self.user,
            state="accepted",
            user_data={"email": "moderator@voteit.se"},
        )
        other = MeetingInvite.objects.create(
            meeting=self.meeting, user_data={"email": "someone@voteit.se"}
        )
        self._run()
        used.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual({}, used.user_data)
        self.assertEqual(self.user, used.used_by)
        self.assertEqual({"email": "someone@voteit.se"}, other.user_data)

    def test_deletes_image_after_commit(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                self.user.image.save("me.png", ContentFile(b"x"), save=True)
                storage = self.user.image.storage
                name = self.user.image.name
                self.assertTrue(storage.exists(name))
                self._run()
                self.assertFalse(storage.exists(name))
                self.assertFalse(self.user.image)

    def test_deletes_votes(self):
        er = ElectoralRegister.objects.create(meeting=self.meeting)
        er.set_voters_from_dict({self.user.pk: 1})
        closed = self.meeting.polls.create(
            method_name="simple", electoral_register=er, state="closed"
        )
        ongoing = self.meeting.polls.create(
            method_name="simple", electoral_register=er, state="ongoing"
        )
        for poll in (closed, ongoing):
            Vote.objects.create(user=self.user, poll=poll, abstain=True)
        with patch("voteit.poll.jobs.schedule_poll_status_publish") as publish:
            self._run()
        self.assertFalse(Vote.objects.filter(user=self.user).exists())
        publish.assert_called_once_with(ongoing.pk)


class RemovedUserMentionsAndExportsTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting = Meeting.objects.get(pk=1)
        cls.user = User.objects.get(username="moderator")
        cls.other = User.objects.get(username="participant")
        cls.ai = cls.meeting.agenda_items.create(title="AI")

    def _mk_post(self):
        body = f"<p>Ask {mk_usertag(self.user, name='Mod Erator')} or {mk_usertag(self.other, name='Par Ticipant')}</p>"
        return DiscussionPost.objects.create(
            agenda_item=self.ai, author=self.other, body=body
        )

    def _anonymise(self, user=None):
        with (
            patch("voteit.core.sessions.end_tracked_sessions"),
            patch("voteit.messaging.close.close_user_connections"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            anonymise_user(user or self.user)

    def test_replaces_name_in_mentions(self):
        post = self._mk_post()
        modified = post.modified
        self._anonymise()
        post.refresh_from_db()
        self.assertNotIn("Mod Erator", post.body)
        self.assertIn("Par Ticipant", post.body)
        self.assertIn(f'data-id="{self.user.pk}"', post.body)
        self.assertIn(f'data-value="{REMOVED_MENTION}"', post.body)
        self.assertEqual(modified, post.modified)

    def test_replaces_name_in_auditlog_copies(self):
        post = self._mk_post()
        entries = LogEntry.objects.get_for_object(post)
        self.assertTrue(entries.exists())
        count = entries.count()
        self._anonymise()
        self.assertEqual(count, entries.count())
        for entry in entries:
            self.assertNotIn("Mod Erator", str(entry.changes))
            self.assertIn("Par Ticipant", str(entry.changes))

    def test_replaces_name_in_mentions_on_delete(self):
        user = User.objects.create(username="leaving", organisation_id=1)
        body = mk_usertag(user, name="Lee Ving")
        post = DiscussionPost.objects.create(
            agenda_item=self.ai, author=self.other, body=body
        )
        user.delete()
        post.refresh_from_db()
        self.assertNotIn("Lee Ving", post.body)
        self.assertNotIn(
            "Lee Ving", str(LogEntry.objects.get_for_object(post)[0].changes)
        )

    def test_discussion_export_userid(self):
        own = DiscussionPost.objects.create(agenda_item=self.ai, author=self.user)
        other = DiscussionPost.objects.create(agenda_item=self.ai, author=self.other)
        self._anonymise()
        own.refresh_from_db()
        self.assertEqual(
            removed_userid(self.user.pk),
            DiscussionPostExportSerializer(own).data["userid"],
        )
        self.assertEqual(
            self.other.userid, DiscussionPostExportSerializer(other).data["userid"]
        )

    def test_participant_export_name(self):
        self._anonymise(self.other)
        self.client.force_login(self.user)
        url = reverse("export-participants-json", kwargs={"pk": self.meeting.pk})
        rows = {row["userid"]: row for row in self.client.get(url).json()}
        removed = rows[removed_userid(self.other.pk)]
        self.assertEqual(removed_user_label(self.other.pk), removed["first_name"])
        self.assertEqual("", removed["email"])
        self.assertEqual(self.user.first_name, rows[self.user.userid]["first_name"])


class RemovedUserProposalIDsTests(TestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.meeting = Meeting.objects.get(pk=1)
        cls.user = User.objects.get(username="moderator")
        cls.other = User.objects.get(username="participant")
        cls.ai = cls.meeting.agenda_items.create(title="AI")
        cls.base = removed_userid(cls.user.pk)

    def _prop(self, prop_id, author=None, body="", ai=None, **kw):
        return Proposal.objects.create(
            agenda_item=ai or self.ai,
            author=author or self.user,
            prop_id=prop_id,
            body=body,
            **kw,
        )

    def _anonymise(self):
        with (
            patch("voteit.core.sessions.end_tracked_sessions"),
            patch("voteit.messaging.close.close_user_connections"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            anonymise_user(self.user)

    def test_renames_prop_id_and_own_tags(self):
        prop = self._prop("eva-1")
        modified = prop.modified
        entries = LogEntry.objects.get_for_object(prop)
        log_count = entries.count()
        self._anonymise()
        prop.refresh_from_db()
        self.assertEqual(f"{self.base}-1", prop.prop_id)
        self.assertEqual([f"{self.base}-1"], prop.tags)
        self.assertEqual(modified, prop.modified)
        self.assertEqual(log_count, entries.count())

    def test_collisions_get_next_number(self):
        self._prop(f"{self.base}-1", author=self.other)
        first = self._prop("eva-1")
        second = self._prop("eva-exempel-1")
        no_number = self._prop("imported")
        self._anonymise()
        ids = {
            p.prop_id
            for p in Proposal.objects.filter(pk__in=[first.pk, second.pk, no_number.pk])
        }
        self.assertEqual({f"{self.base}-{n}" for n in (2, 3, 4)}, ids)

    def test_keeps_group_ids(self):
        group = MeetingGroup.objects.create(
            meeting=self.meeting, groupid="board", title="Board"
        )
        MeetingGroup.objects.create(meeting=self.meeting, groupid="old", title="Old")
        as_group = self._prop("board-1", meeting_group=group, as_group=True)
        moved = self._prop("old-1", meeting_group=group, as_group=True)
        self._anonymise()
        as_group.refresh_from_db()
        moved.refresh_from_db()
        self.assertEqual("board-1", as_group.prop_id)
        self.assertEqual("old-1", moved.prop_id)

    def test_keeps_truncated_and_slugified_group_ids(self):
        for groupid in ("a" * 60, "The Board"):
            with self.subTest(groupid=groupid):
                group = MeetingGroup.objects.create(
                    meeting=self.meeting, groupid=groupid, title=groupid
                )
                # Generated prop_id
                prop = self._prop("", meeting_group=group, as_group=True)
                prop_id = prop.prop_id
                self.assertFalse(prop_id.startswith(groupid))
                self._anonymise()
                prop.refresh_from_db()
                self.assertEqual(prop_id, prop.prop_id)

    def test_renames_hashtags_in_meeting(self):
        self._prop("eva-1")
        body = f"<p>{mk_hashtag('eva-1')} {mk_hashtag('eva-10')}</p>"
        post = DiscussionPost.objects.create(
            agenda_item=self.ai, author=self.other, body=body, tags=["eva-1", "eva-10"]
        )
        other_meeting = Meeting.objects.create(
            title="Other", organisation=self.meeting.organisation
        )
        other_ai = other_meeting.agenda_items.create(title="AI")
        elsewhere = DiscussionPost.objects.create(
            agenda_item=other_ai, author=self.other, body=body, tags=["eva-1"]
        )
        modified = post.modified
        elsewhere_body = elsewhere.body
        self._anonymise()
        post.refresh_from_db()
        elsewhere.refresh_from_db()
        new = f"{self.base}-1"
        self.assertEqual([new, "eva-10"], post.tags)
        self.assertEqual(3, post.body.count(new))
        self.assertIn('data-id="eva-10"', post.body)
        self.assertNotIn('data-id="eva-1"', post.body)
        self.assertEqual(modified, post.modified)
        self.assertEqual(elsewhere_body, elsewhere.body)
        self.assertEqual(["eva-1"], elsewhere.tags)

    def test_renames_auditlog_copies(self):
        prop = self._prop("eva-1", body=f"<p>{mk_hashtag('eva-1')}</p>")
        post = DiscussionPost.objects.create(
            agenda_item=self.ai,
            author=self.other,
            body=mk_hashtag("eva-1"),
            tags=["eva-1"],
        )
        entries = LogEntry.objects.filter(
            pk__in=[
                *LogEntry.objects.get_for_object(prop).values_list("pk", flat=True),
                *LogEntry.objects.get_for_object(post).values_list("pk", flat=True),
            ]
        )
        self.assertIn("eva-1", "".join(str(e.changes) for e in entries))
        self._anonymise()
        changes = "".join(str(e.changes) for e in entries.all())
        self.assertNotIn("eva-1", changes)
        self.assertIn(f"{self.base}-1", changes)
        prop_entry = LogEntry.objects.get_for_object(prop).first()
        self.assertEqual(f"{self.base}-1", prop_entry.changes["prop_id"][1])
        self.assertEqual(f"['{self.base}-1']", prop_entry.changes["tags"][1])

    def test_organisation_language(self):
        org = self.meeting.organisation
        org.default_language = "sv"
        org.save()
        prop = self._prop("eva-1")
        self._anonymise()
        prop.refresh_from_db()
        self.assertEqual(f"borttagen-anvandare-{self.user.pk}-1", prop.prop_id)

    def test_running_twice_changes_nothing(self):
        from voteit.core.anonymise import rename_proposal_ids

        prop = self._prop("eva-1")
        self._anonymise()
        self.assertEqual(0, rename_proposal_ids(self.user))
        prop.refresh_from_db()
        self.assertEqual(f"{self.base}-1", prop.prop_id)
