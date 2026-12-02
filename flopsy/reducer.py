"""
reducer.py -- @reducer and @mutates decorators for Store methods

@mutates declares that a method will mutate certain state elements.
The default SET_ reducer will be used.

@reducer declares that a method is a reducer
"""

import inspect
from typing import Callable, Awaitable, List, Dict, Any, Coroutine, Sequence

from .store import Store
from .action import Action


type ReducerMethod = Callable[[Action, str, Any], Any]


class mutates:
    """
    class to be used as a decorator for methods that
    directly change state. It's helpful in migrating an
    existing app to using Flopsy but should be avoided
    for new code.

    @mutates('myattr')
    def make_some_changes(self):
        self.myattr = newvalue

    will dispatch a SET_MYATTR action with newvalue
    IF newvalue is different from the old value
    """

    def __init__(self, *states: str, **kwargs: Any):
        self.states = states
        self.kwargs = kwargs
        self.func_name = None

    async def _async_wrapper(
        self, target: Store, prev_values: Dict[str, Any], func_awaitable: Awaitable[Any]
    ) -> Any:
        retval = await func_awaitable
        for state in self.states:
            new_value = getattr(target, state)
            prev_value = prev_values.get(state, None)
            action = f'SET_{state.upper()}'
            if new_value != prev_value:
                await target.dispatch(
                    target.action(action, value=new_value, **self.kwargs),
                    previous=prev_values
                )

        return retval

    async def _async_completion_helper(
        self, awaitables: Sequence[Coroutine[Any, Any, Any]]
    ) -> None:
        for a in awaitables:
            await a

    def _sync_wrapper(self, target: Store, prev_values: Dict[str, Any], retval: Any) -> Any:
        update_awaitables = []
        for state in self.states:
            new_value = getattr(target, state)
            prev_value = prev_values.get(state, None)
            action = f'SET_{state.upper()}'
            if new_value != prev_value:
                update_awaitables.append(
                    target.dispatch(
                        target.action(action, value=new_value, **self.kwargs),
                        previous=prev_values
                    )
                )
        target._launch_task(
            self._async_completion_helper(update_awaitables)
        )
        return retval

    def __call__(self, func: Callable[..., Any]):
        def wrapper(instance, *args, **kwargs):
            prev_states = {
                s: getattr(instance, s)
                for s in self.states
            }
            self.func_name = func.__name__
            retval = func(instance, *args, **kwargs)
            if inspect.isawaitable(retval):
                return self._async_wrapper(instance, prev_states, retval)
            if any(getattr(instance, s) != prev_states[s] for s in self.states):
                try:
                    # silence INCONSISTENT messages from the inspector
                    instance._state_changes_pending = True
                    return self._sync_wrapper(instance, prev_states, retval)
                finally:
                    instance._state_changes_pending = False
            return retval
        return wrapper


class reducer:
    """
    class to be used as a decorator for reducer methods.
    the name of the method is used as the action name, and the
    method is reassigned to a new name with a preceding _

    @reducer
    def MY_ACTION(self, action, state, previous_value):
        # this is a reducer for MY_ACTION, the method is now
        # present on cls._MY_ACTION(), cls.MY_ACTION is now
        # the string "MY_ACTION" (the action type name)
        pass

    if the reducer has args, they are interpreted as the
    state elements that this reducer affects.
    """
    def __init__(self, *args: ReducerMethod | str):
        self.owning_class: Store|None = None
        self.func: ReducerMethod|None = None
        self.states: List[str]|None = None
        self.action_name: str|None = None
        self.method_name: str|None = None

        # if no args to @reducer
        if len(args) == 1 and callable(args[0]):
            self._assign_func(args[0])
        else:
            self.states = [str(a) for a in args]

    def __call__(self, *args, **kwargs):
        if len(args) == 1 and callable(args[0]):
            self._assign_func(args[0])
            return self
        else:
            if self.func is None:
                raise RuntimeError("Reducer not initialized with a function")
            return self.func(*args, **kwargs)

    def _assign_func(self, func: ReducerMethod):
        self.func = func
        self.action_name = func.__name__.upper()
        self.method_name = '_' + self.action_name

    # __set_name__ gets called because @reducer is a "descriptor",
    # at the right time in the init process
    def __set_name__(self, owner: Store, name: str):
        self.owning_class = owner
        if self.method_name is None:
            raise ValueError("No method name set")
        if self.action_name is None:
            raise ValueError("No action name set")
        setattr(owner, self.method_name, self.func)
        setattr(owner, self.action_name, self.action_name)

        # ... but sometimes it's not exactly the right time
        if '_next_reducer_id' not in self.owning_class.__dict__:
            self.owning_class._next_reducer_id = 1
        if '_store_reducers' not in self.owning_class.__dict__:
            # write to the class's own dict so reducers for this class
            # cannot leak into (or out of) parent/sibling classes
            setattr(self.owning_class, '_store_reducers', {})

        if self.states is None:
            # copy so later mutations of store_attrs can't retarget this
            # reducer, and two classes can't share one list
            self.states = list(self.owning_class.store_attrs)

        if not self.states:
            return

        handlers = self.owning_class._store_reducers.setdefault(
            self.action_name, [])

        reducer_id = self.owning_class._next_reducer_id
        self.owning_class._next_reducer_id += 1
        for state in self.states:
            handlers.append((reducer_id, state, self))
