# Upstream types Event names as str, but lazy translations work too.
import statemachine.registry as _registry
from django_stubs_ext import StrOrPromise
from statemachine.event import Event as _Event
from statemachine.state import HistoryState as HistoryState
from statemachine.state import HistoryType as HistoryType
from statemachine.state import State as State
from statemachine.statemachine import StateChart as StateChart
from statemachine.statemachine import StateMachine as StateMachine
from statemachine.statemachine import TModel as TModel
from statemachine.transition import Transition
from statemachine.transition_list import TransitionList

class Event(_Event):
    def __new__(
        cls,
        transitions: str | Transition | TransitionList | None = None,
        id: str | None = None,
        name: StrOrPromise | None = None,
        delay: float = 0,
        internal: bool = False,
        _sm: StateChart | None = None,
    ) -> Event: ...

registry = _registry
