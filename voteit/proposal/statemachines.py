from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied
from statemachine import Event
from statemachine import State
from statemachine import StateChart

from voteit.core import PERM
from voteit.core.rest_api.utils import perm_denied_msg
from voteit.core.statemachines import TransitionSignalMixin
from voteit.proposal import PERM_RETRACT


class ProposalStateMachine(StateChart, TransitionSignalMixin):
    catch_errors_as_events = False

    published = State(value="published", name="Published", initial=True)
    retracted = State(value="retracted", name="Retracted")
    voting = State(value="voting", name="Voting")
    approved = State(value="approved", name="Approved")
    denied = State(value="denied", name="Denied")
    unhandled = State(value="unhandled", name="Unhandled")

    retract = Event(
        published.to(retracted, validators=["has_retract_permission"]),
        name=_("Retract"),
    )
    lock_for_vote = Event(
        published.to(voting, validators=["has_change_permission"])
        | approved.to(voting, validators=["has_change_permission"])
        | denied.to(voting, validators=["has_change_permission"]),
        name=_("Lock for vote"),
    )
    # Event names differ from state names to avoid class-attribute clash
    approve = Event(
        published.to(approved, validators=["has_change_permission"])
        | voting.to(approved, validators=["has_change_permission"])
        | denied.to(approved, validators=["has_change_permission"]),
        name=_("Approve"),
    )
    deny = Event(
        published.to(denied, validators=["has_change_permission"])
        | voting.to(denied, validators=["has_change_permission"])
        | approved.to(denied, validators=["has_change_permission"]),
        name=_("Deny"),
    )
    mark_unhandled = Event(
        published.to(unhandled, validators=["has_change_permission"]),
        name=_("Mark as unhandled"),
    )
    publish = Event(
        retracted.to(published, validators=["has_change_permission"])
        | voting.to(published, validators=["has_change_permission"])
        | approved.to(published, validators=["has_change_permission"])
        | denied.to(published, validators=["has_change_permission"])
        | unhandled.to(published, validators=["has_change_permission"]),
        name=_("Publish"),
    )

    def has_change_permission(self, *, user=None, force=False, **kw):
        if force:
            return
        perm = self.model.get_perm(PERM.CHANGE)
        if not user.has_perm(perm, self.model):
            raise PermissionDenied(perm_denied_msg(perm, self.model))

    def has_retract_permission(self, *, user=None, force=False, **kw):
        if force:
            return
        perm = self.model.get_perm(PERM_RETRACT)
        if not user.has_perm(perm, self.model):
            raise PermissionDenied(perm_denied_msg(perm, self.model))


# A poll locks proposals in these states for voting when it becomes upcoming or ongoing
LOCKABLE_STATES = (
    ProposalStateMachine.published.value,
    ProposalStateMachine.approved.value,
    ProposalStateMachine.denied.value,
)
# Proposals in these states may be added to a poll: all but retracted and unhandled
POLLABLE_STATES = LOCKABLE_STATES + (ProposalStateMachine.voting.value,)
