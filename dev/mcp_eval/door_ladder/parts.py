"""The parts a rung's capability is made of, each detected from the product's own facts.

A part is present when the product shows it: an option of the door entry, an
operation in the shipped contract manifest, a frame in the contracts package,
a door frame a real runtime serves, or a literal or name in the door's own
source. A runtime frame is detected from a runtime that serves it, never from
its contract alone: the contracts carry a frame before any runtime serves it.
Each detection is one
predicate over :class:`ProductFacts`, kept beside the part's description, so
that a capability that lands under a name these predicates do not yet match
is corrected here, in the same change that lands it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final

from .product_facts import ProductFacts, operation_tokens


@dataclass(frozen=True, slots=True)
class Part:
    """One product capability a rung needs, and how its presence is read from the product."""

    name: str
    capability: str
    detect: Callable[[ProductFacts], bool]


def _help_option(pattern: str) -> Callable[[ProductFacts], bool]:
    compiled = re.compile(pattern, re.IGNORECASE)
    return lambda facts: compiled.search(facts.door_help) is not None


def _operation(*groups: frozenset[str]) -> Callable[[ProductFacts], bool]:
    """Present when one operation id carries a word of every group."""
    return lambda facts: any(all(operation_tokens(item) & group for group in groups) for item in facts.operation_ids)


def _matching(values: Iterable[str], pattern: re.Pattern[str]) -> frozenset[str]:
    return frozenset(value for value in values if pattern.search(value))


def _action(pattern: str) -> Callable[[ProductFacts], bool]:
    compiled = re.compile(pattern, re.IGNORECASE)
    return lambda facts: bool(_matching(facts.frame_actions, compiled))


def _served(pattern: str | re.Pattern[str]) -> Callable[[ProductFacts], bool]:
    """Present when a real runtime served a door frame whose action matches ``pattern``."""
    compiled = re.compile(pattern, re.IGNORECASE) if isinstance(pattern, str) else pattern
    return lambda facts: bool(_matching(facts.served_frames, compiled))


def _kind(pattern: str) -> Callable[[ProductFacts], bool]:
    compiled = re.compile(pattern, re.IGNORECASE)
    return lambda facts: bool(_matching(facts.frame_kinds, compiled))


_KEY: Final = frozenset({"key", "keys"})
_KEY_VERIFICATION: Final = re.compile(r"key.*verif|verif.*key", re.IGNORECASE)


_SECRET_REPLY_FIELD: Final = re.compile(r"\.secret_?(?:byte|count|size|length)", re.IGNORECASE)
_SECRET_REPLY_WORDS: Final = re.compile(r"secret[ _-]?reply", re.IGNORECASE)


def _door_sends_key_verification(facts: ProductFacts) -> bool:
    """The door calls a client function that builds the contracts' key-verification frame, or calls one that does."""
    actions = _matching(facts.frame_actions, _KEY_VERIFICATION)
    return any(facts.frame_senders.get(action, frozenset()) & facts.door_calls for action in actions)


def _key_secret_reply(facts: ProductFacts) -> bool:
    """A reply contract announces a secret frame by its size, and the key add's registered result says its key took it.

    The result schema comes from the product's own operation registry: the
    key add's result carries no key string and names the secret reply instead.
    """
    announced = any(_SECRET_REPLY_FIELD.search(name) for name in facts.contract_fields)
    return announced and any(
        operation_tokens(item) & _KEY
        and operation_tokens(item) & {"add", "create"}
        and _SECRET_REPLY_WORDS.search(schema) is not None
        for item, schema in facts.key_result_schemas.items()
    )


def _switch(facts: ProductFacts) -> bool:
    return _operation(frozenset({"switch"}))(facts) or _action(r"switch")(facts)


def _key_list_with_expiry(facts: ProductFacts) -> bool:
    return any(
        operation_tokens(item) & _KEY and "list" in operation_tokens(item) and "expired" in schema.lower()
        for item, schema in facts.key_result_schemas.items()
    )


def _surface_pin(facts: ProductFacts) -> bool:
    return any(
        re.search(r"(?i)(forbidden|withheld|pinned)_?(tokens?|terms?|words?)", name) for name in facts.door_names
    )


def _redaction_key_rule(facts: ProductFacts) -> bool:
    return any(re.search(r"(?i)(door|bare|access|agent)_?key", name) for name in facts.redaction_names)


def _activity(facts: ProductFacts) -> bool:
    pattern = r"(?i)external[_-]?activity|activity[_-]?projection"
    return any(re.search(pattern, name) for name in facts.contract_names) or _kind(pattern)(facts)


def _reachability(facts: ProductFacts) -> bool:
    return any(re.search(r"(?i)host_?firewall|reachability", name) for name in facts.contract_names) or _kind(
        r"host_firewall"
    )(facts)


DOOR_HTTP: Final = Part(
    "door.http-serving",
    "the door entry serves MCP over HTTP with a bind and port",
    _help_option(r"--(?:[\w-]+-)?(?:http|bind|port)\b"),
)
DOOR_PIPE: Final = Part(
    "door.starter-pipe",
    "the door entry is started from its starter's pipe",
    _help_option(r"--(?:[\w-]+-)?pipe\b"),
)
DOOR_REGISTRATION: Final = Part(
    "runtime.door-registration",
    "a real runtime serves the door registration frame",
    _served(r"door.*regist|regist.*door"),
)
CONNECTION_TICKET: Final = Part(
    "runtime.connection-ticket",
    "a real runtime serves the connection ticket frame",
    _served(r"ticket"),
)
SWITCH: Final = Part(
    "runtime.switch",
    "the switch is changed by an operation or frame of the product",
    _switch,
)
KEY_VERIFICATION: Final = Part(
    "runtime.key-verification",
    "a real runtime serves the key-verification frame",
    _served(_KEY_VERIFICATION),
)
KEY_ADD: Final = Part(
    "key.add-act",
    "a key is added by a registered operation of the signed-in person",
    _operation(_KEY, frozenset({"add", "create"})),
)
KEY_SECRET_REPLY: Final = Part(
    "key.secret-reply",
    "a new key's secret reaches the person on a one-shot secret frame after the add act's result",
    _key_secret_reply,
)
DOOR_KEY_BINDING: Final = Part(
    "door.key-binding",
    "the door presents a request's key to the runtime on the key-verification frame",
    _door_sends_key_verification,
)
KEY_REMOVE: Final = Part(
    "key.remove-act",
    "a key is removed by a registered operation of the signed-in person",
    _operation(_KEY, frozenset({"remove", "delete"})),
)
CLOCK_ACT: Final = Part(
    "key.clock-act",
    "the person's act that accepts the present clock is a registered operation",
    _operation(frozenset({"clock"})),
)
KEY_LIST_EXPIRY: Final = Part(
    "key.list-expiry",
    "the key list's result carries the expired state",
    _key_list_with_expiry,
)
SESSION_END_ACT: Final = Part(
    "session.end-act",
    "ending one key-admitted session is a registered operation",
    _operation(frozenset({"session"}), frozenset({"end"})),
)
DECISION_RECORDS: Final = Part(
    "records.decision",
    "typed decision records of admissions and refusals are read on a frame of their own",
    lambda facts: _action(r"decision[_-]?records?")(facts) or _kind(r"decision[_-]?records?")(facts),
)
REFUSAL_COUNTS: Final = Part(
    "door.refusal-counts",
    "the door reports bounded pre-verification refusal counts on a frame of its own",
    _action(r"refusal.*count|count.*refusal"),
)
SURFACE_PIN: Final = Part(
    "door.surface-pin",
    "the door pins the words no tool, result or guidance may carry",
    _surface_pin,
)
ACTIVITY: Final = Part(
    "activity.projection",
    "the external-activity projection is a contract of the product",
    _activity,
)
REDACTION_KEY: Final = Part(
    "redaction.key-pattern",
    "the product's redaction rules hold a pattern for a bare key",
    _redaction_key_rule,
)
REACHABILITY: Final = Part(
    "reach.conditions",
    "the product serves reachability conditions of the door's addresses",
    _reachability,
)

KEY_PATH: Final = (
    DOOR_HTTP,
    DOOR_PIPE,
    DOOR_REGISTRATION,
    CONNECTION_TICKET,
    SWITCH,
    KEY_VERIFICATION,
    KEY_ADD,
    KEY_SECRET_REPLY,
    DOOR_KEY_BINDING,
)
"""Every part a request with a key needs: a started door, its switch, the key made and verified per request."""

PARTS: Final = (
    *KEY_PATH,
    KEY_REMOVE,
    CLOCK_ACT,
    KEY_LIST_EXPIRY,
    SESSION_END_ACT,
    DECISION_RECORDS,
    REFUSAL_COUNTS,
    SURFACE_PIN,
    ACTIVITY,
    REDACTION_KEY,
    REACHABILITY,
)
"""The closed set of parts; a rung names only parts from here."""


def missing_parts(parts: Iterable[Part], facts: ProductFacts) -> tuple[str, ...]:
    """Return the names of the parts the product does not show, in the order given."""
    return tuple(part.name for part in parts if not part.detect(facts))
