"""Source statements: who says a submitted case is so, in that system's own signature.

SIGNET shows which program asked for a row. It cannot show that anybody
submitted the case: the worker passes on what it read from a queue, and a
worker that was taken over could write whatever it liked. So the system a case
comes from signs it first, with a key the worker, the ledger and SIGNET never
hold. The worker seals that statement into the decision, and every checker
holds the decision to it.

    {"statement": {"schema": "sentinel-source-statement/1",
                   "ledger": "acme-lending",        the one ledger it is for
                   "source": "core_banking",        who says it
                   "episode_id": "LOAN-77",
                   "episode_digest": "<64 hex>",    the whole case as it is judged, or "" (see below)
                   "correction": false,             may it replace an earlier decision
                   "sequence": 1041,                the source's own count, so a missing one shows
                   "issued_at": 1798765432100,      the source's clock, in milliseconds
                   "events": [{"event_id": "LOAN-77:d", "sha256": "<64 hex>"}]},
     "signature": "<key id>.<base64url>"}

One statement of a submission carries the episode digest (governance_harness
.episode_digest): what was asked for, the reasons, the attributes and every
event. It lists every event of the case, whoever reported it: the chain does
not hold the whole case, so without that list a report could be left out or
another put in its place, and nobody could tell. Others may each vouch for
their own events only, with "" there, so a credit bureau can sign its report
without knowing the case.

WHO MAY SAY WHAT. A source is a purpose in SIGNET's registry, signed by the
root key. Its label names the source, the ledger and one of two roles:

    observer   saw it happen. May state any event, and the case as a whole.
    actor      did it: a decision engine, an AI. May only state its own claims
               (provenance "attested"), which are never judged as fact, and
               never the case as a whole.

An event's `source` must be the signing source's name, or that name and ":"
and more.

WHAT THIS SHOWS: this source, by this key, said exactly this, for this ledger,
once (an event id is on a ledger one time, and what a source says of a case
counts up). WHAT IT DOES NOT: that it is true.
A source that was taken over, or is wrong, signs what it says all the same.
Nor does it show what Sentinel found about the case, which is the worker's own.

Needs the `signet` and `cryptography` packages only where a statement is made
or checked. No database, and no clock except in `sign`.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from canonical_fields import (FLOOR_POLICY_RECORD_KIND, RECORDED_EVENT_DIGESTS_KEY, RECORDED_EVENTS_KEY,
                              SOURCE_STATEMENTS_KEY, observed_event_digest)
from .authorized_by_attestation import _as_keyset
from .event_coverage import events_fault
from .floor_policy import LEVEL_ENFORCED, SOURCE_FLOOR, policy_of_row
from .signet_attestation import encode_signature

SCHEMA = "sentinel-source-statement/1"
PURPOSE = "sentinel-source."
OBSERVER, ACTOR = "observer", "actor"
_LABEL = "sentinel-source-{role}/1 {source} {ledger}\n"
_FIELDS = {"schema": str, "ledger": str, "source": str, "episode_id": str, "episode_digest": str,
           "correction": bool, "sequence": int, "issued_at": int, "events": list}
_HEX64 = re.compile(r"[0-9a-f]{64}")

#: The answers of `check`.
SOURCED, UNSOURCED, FALSE, UNCHECKABLE = "sourced", "unsourced", "false", "uncheckable"


class Source(NamedTuple):
    role: str
    label: bytes


def label_for(role: str, source: str, ledger: str) -> str:
    return _LABEL.format(role=role, source=source, ledger=ledger)


def sources_of(signet: Any) -> Dict[str, Source]:
    """{name: Source} for every source the registry lists for this ledger.
    `signet` is a SignetVerifier. A label that is not exactly one this module
    would write names no source."""
    found = {}
    ledger = signet.ledger.decode("ascii")
    for purpose, label in signet.registry.purposes.items():
        name = purpose[len(PURPOSE):]
        for role in (OBSERVER, ACTOR):
            if purpose.startswith(PURPOSE) and name and label == label_for(role, name, ledger).encode("ascii"):
                found[name] = Source(role, label)
    return found


def signing_input(label: bytes, statement: Mapping[str, Any]) -> bytes:
    """What is signed: the label, then the statement as JSON with sorted keys, no spaces, and ASCII only."""
    return label + json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _malformed(envelope: Any) -> Optional[str]:
    if not isinstance(envelope, dict) or set(envelope) != {"statement", "signature"}:
        return "a source statement is exactly a statement and its signature"
    said = envelope["statement"]
    if not isinstance(said, dict) or set(said) != set(_FIELDS) or not isinstance(envelope["signature"], str):
        return f"a source statement has exactly the fields {sorted(_FIELDS)}"
    for name, kind in _FIELDS.items():
        if type(said[name]) is not kind:
            return f"its {name} is not a {kind.__name__}"
    if said["schema"] != SCHEMA:
        return f"its schema is {said['schema']!r}"
    if said["sequence"] < 1 or said["issued_at"] < 1:
        return "its sequence and issued_at count from 1"
    if said["episode_digest"] and not _HEX64.fullmatch(said["episode_digest"]):
        return "its episode_digest is not 64 hex digits"
    for item in said["events"]:
        if not isinstance(item, dict) or set(item) != {"event_id", "sha256"} or not isinstance(item["event_id"], str) \
                or not isinstance(item["sha256"], str) or not _HEX64.fullmatch(item["sha256"]):
            return "each of its events has exactly an event_id and a sha256"
    return None


def _from(body: Mapping[str, Any], source: str) -> bool:
    said = body.get("source")
    return isinstance(said, str) and (said == source or said.startswith(source + ":"))


def _one(envelope: Mapping[str, Any], episode_id: Any, row_id: Any, signet: Any,
         bodies: Mapping[Any, Mapping[str, Any]]) -> Tuple[str, str]:
    """(SOURCED, "") when this statement holds for this episode and these events."""
    said = envelope["statement"]
    name, ledger = said["source"], signet.ledger.decode("ascii")
    source = sources_of(signet).get(name)
    if source is None:
        return UNCHECKABLE, f"the registry lists no source {name!r} for this ledger"
    held, why = signet.status(PURPOSE + name, envelope["signature"], signing_input(source.label, said), row_id)
    if held is not True:
        return (FALSE if held is False else UNCHECKABLE), f"the statement of {name!r}: {why}"
    if said["ledger"] != ledger:
        return FALSE, f"the statement of {name!r} is for the ledger {said['ledger']!r}"
    if said["episode_id"] != episode_id:
        return FALSE, f"the statement of {name!r} is about episode {said['episode_id']!r}"
    if source.role == ACTOR and said["episode_digest"]:
        return FALSE, f"{name!r} is listed as an actor, which may state its own claims and not the case as a whole"
    for item in said["events"]:
        event_id, body = item["event_id"], bodies.get(item["event_id"])
        if said["episode_digest"] and body is not None and not _from(body, name):
            continue    # the case names it; its own source vouches for it
        if body is None:
            return FALSE, f"{name!r} states event {event_id!r}, which is not among the decision's"
        if observed_event_digest(dict(body)) != item["sha256"]:
            return FALSE, f"event {event_id!r} is not what {name!r} signed"
        if not _from(body, name):
            return FALSE, f"{name!r} signed event {event_id!r}, which names the source {body.get('source')!r}"
        if source.role == ACTOR and body.get("provenance") != "attested":
            return FALSE, (f"{name!r} is listed as an actor and stamped event {event_id!r} "
                           f"{body.get('provenance')!r}; what an actor says of itself is \"attested\"")
    return SOURCED, ""


def check(decision: Mapping[str, Any], bodies: Sequence[Any], signet: Any) -> Tuple[str, str]:
    """(answer, why) for one decision row ("decision_output", "input_data",
    "node", "replaces_hash", and "id" once it is on a chain) and the bodies of its observed events.

    SOURCED      exactly one statement gives this case as a whole, with every
                 event in it, and for every event its own source gives it once,
                 each a listed source that may say it, with a signature that
                 holds.
    UNSOURCED    it carries no statement.
    FALSE        it carries one that does not hold, or they do not add up to it.
    UNCHECKABLE  there is no registry here (`signet` is None), or it does not
                 list the source or its key, or lists the key as revoked.
    """
    output = decision.get("decision_output")
    output = output if isinstance(output, dict) else {}
    envelopes = output.get(SOURCE_STATEMENTS_KEY)
    if envelopes is None:
        return UNSOURCED, "no source signed the case it was made on"
    ids = output.get(RECORDED_EVENTS_KEY)
    if not isinstance(envelopes, list) or not envelopes or not isinstance(ids, list) \
            or not all(isinstance(event_id, str) for event_id in ids) or len(envelopes) > len(ids) + 1:
        return FALSE, "its source statements are not a list that fits its events"
    for envelope in envelopes:
        fault = _malformed(envelope)
        if fault:
            return FALSE, fault
    by_id = {body.get("event_id"): body for body in bodies
             if isinstance(body, dict) and isinstance(body.get("event_id"), str)}
    if len(ids) != len(bodies) or set(ids) != set(by_id):
        return FALSE, "the events it seals are not the events on the chain"
    whole = [e["statement"] for e in envelopes if e["statement"]["episode_digest"]]
    if len(whole) != 1:
        return FALSE, f"{len(whole)} of its source statements give the case as a whole, and one must"
    if not ids or sorted(item["event_id"] for item in whole[0]["events"]) != sorted(ids):
        return FALSE, f"its events are not exactly those of the case {whole[0]['source']!r} signed"
    stated = [item["event_id"] for envelope in envelopes for item in envelope["statement"]["events"]
              if envelope["statement"] is not whole[0] or _from(by_id[item["event_id"]], whole[0]["source"])]
    if sorted(stated) != sorted(ids):
        return FALSE, "its source statements do not give each of its events exactly once"
    for item in whole[0]["events"]:
        if observed_event_digest(dict(by_id[item["event_id"]])) != item["sha256"]:
            return FALSE, f"event {item['event_id']!r} is not what {whole[0]['source']!r} signed"
    for event_id, body in by_id.items():
        if body.get("domain") != decision.get("node"):
            return FALSE, f"event {event_id!r} is about {body.get('domain')!r}, and it was decided as " \
                          f"{decision.get('node')!r}"
    if whole[0]["episode_digest"] != output.get("episode_digest"):
        return FALSE, f"the case it was made on is not the one {whole[0]['source']!r} signed"
    if decision.get("replaces_hash") and not whole[0]["correction"]:
        return FALSE, f"it replaces a decision, and {whole[0]['source']!r} did not sign a correction"
    if signet is None:
        return UNCHECKABLE, "there is no registry here to check its source statements with"
    asked = decision.get("input_data")
    episode_id = asked.get("episode_id") if isinstance(asked, dict) else None
    answers = [_one(envelope, episode_id, decision.get("id"), signet, by_id) for envelope in envelopes]
    return next((a for a in answers if a[0] == FALSE), next((a for a in answers if a[0] != SOURCED), (SOURCED, "")))


def whole_case(decision: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The statement that gives the whole case a decision was made on, when it carries one that can be read."""
    output = decision.get("decision_output")
    envelopes = output.get(SOURCE_STATEMENTS_KEY) if isinstance(output, dict) else None
    for envelope in envelopes if isinstance(envelopes, list) else ():
        if _malformed(envelope) is None and envelope["statement"]["episode_digest"]:
            return envelope["statement"]
    return None


def out_of_order(said: Mapping[str, Any], last: Optional[int]) -> Optional[str]:
    """Why this statement about a case comes too late, given the number of the last one the same source made about the
    same episode that is on the chain. An older figure would otherwise replace the newer one."""
    if last is None or said["sequence"] > last:
        return None
    return f"{said['source']!r} numbered it {said['sequence']}, and its number {last} about the same episode is " \
           f"recorded before it"


class SourceWalk:
    """Holds the decisions of a chain to their source statements. Give `see`
    every row, oldest first, with parsed bodies, after the row's own signature
    was checked. A row that failed is passed with `believed` false: it sets and
    releases nothing.

    A statement that does not hold is always a finding. A decision without one
    is a finding from the floor_policy row that enforces the "source" floor on,
    until one that releases it. Only a person's signature makes such a row.

    `keys` None: this reader was given nothing to check a signature with. It
    still sees a missing statement and one that does not fit."""

    def __init__(self, keys: Any) -> None:
        self._signet, self._blind = (None, True) if keys is None else (_as_keyset(keys).signet, False)
        self._since: Any = None
        self._open: Optional[Tuple[Mapping[str, Any], int, List[Any], Any, bool]] = None
        self._episodes: Dict[Any, Any] = {}
        self._last: Dict[Tuple[str, str], int] = {}
        self._sealing = False

    def see(self, row: Mapping[str, Any], believed: bool = True) -> Optional[Tuple[Any, str]]:
        """(the decision's row id, why), or None. Comes with the decision's last event."""
        kind, found = row.get("record_kind"), None
        if kind == "observed_event" and self._open is not None:
            self._open[2].append(row.get("input_data"))
        elif self._open is not None:
            found = self.end()
        if kind == FLOOR_POLICY_RECORD_KIND and believed:
            policy = policy_of_row(row)
            if policy and policy[0] == SOURCE_FLOOR:
                self._since = (self._since or row.get("id")) if policy[1] == LEVEL_ENFORCED else None
        if kind == "governance_decision":
            output = row.get("decision_output")
            ids = output.get(RECORDED_EVENTS_KEY) if isinstance(output, dict) else None
            self._open = (row, len(ids) if isinstance(ids, list) else 0, [], self._since, believed)
        if self._open is not None and len(self._open[2]) >= self._open[1]:
            found = found or self.end()
        return found

    def end(self) -> Optional[Tuple[Any, str]]:
        """Judge the decision that is open, if one is: the chain has no more rows for it."""
        if self._open is None:
            return None
        (row, _, bodies, since, believed), self._open = self._open, None
        asked = row.get("input_data")
        episode = asked.get("episode_id") if isinstance(asked, dict) else None
        answer, why = check(row, bodies, self._signet)
        replaced = row.get("replaces_hash")
        if answer == SOURCED and replaced and self._episodes.get(str(replaced)) != episode:
            answer, why = FALSE, "it replaces no earlier decision of this ledger about the same episode"
        self._episodes[str(row.get("current_hash"))] = episode
        if answer == SOURCED:
            said = whole_case(row)
            late = out_of_order(said, self._last.get((episode, said["source"])))
            if late:
                answer, why = FALSE, late
            elif believed and not events_fault(row, ({"record_kind": "observed_event", "input_data": body}
                                                     for body in bodies), self._sealing):
                self._last[episode, said["source"]] = said["sequence"]
        output = row.get("decision_output")
        self._sealing = self._sealing or isinstance(output, dict) and output.get(RECORDED_EVENT_DIGESTS_KEY) is not None
        if answer == SOURCED or (answer == UNSOURCED and since is None) or (answer == UNCHECKABLE and self._blind):
            return None
        if answer == UNSOURCED:
            why = f"{why}; a source's signature has been required since entry {since}"
        return row.get("id"), why


def unaccounted(rows: Iterable[Mapping[str, Any]]) -> Dict[str, List[Tuple[int, int]]]:
    """{source: [(first, last) sequence missing]} between the lowest and the
    highest this chain holds from it. A report. A missing one was dropped on
    the way, or refused as malformed, or is still waiting; the source knows
    what it was. Nothing here shows a statement missing at the end: for that,
    the source compares its own count."""
    held: Dict[str, set] = {}
    for row in rows:
        output = row.get("decision_output") if row.get("record_kind") == "governance_decision" else None
        envelopes = output.get(SOURCE_STATEMENTS_KEY) if isinstance(output, dict) else None
        for envelope in envelopes if isinstance(envelopes, list) else ():
            if _malformed(envelope) is None:
                held.setdefault(envelope["statement"]["source"], set()).add(envelope["statement"]["sequence"])
    missing = {}
    for source, seen in held.items():
        ordered = sorted(seen)
        gaps = [(low + 1, high - 1) for low, high in zip(ordered, ordered[1:]) if high - low > 1]
        if gaps:
            missing[source] = gaps
    return missing


def sign(payload: Mapping[str, Any], *, source: str, role: str, ledger: str, key: Any, key_id: str, sequence: int,
         whole: bool = True, issued_at: Optional[int] = None) -> Dict[str, Any]:
    """The statement of `source` about one submission, for its
    "source_statements" list. For the source's own side: `key` is its private
    key. It covers the events that name this source; with `whole` the case as the
    worker will judge it, with every event in it. Raises ValueError for a submission no worker
    would record as given."""
    from event_v1 import assemble_episode, make_event
    from governance_harness import episode_digest
    from .ledger_postgres import event_v1_to_body, jsonb_stored_form
    events = [make_event(**item) for item in payload["events"]]
    episode = assemble_episode(payload["episode_id"], events[0].domain, payload["requested"], events,
                               outcome_reasons=payload.get("outcome_reasons") or (),
                               attributes=payload.get("attributes")).episode
    bodies = [jsonb_stored_form(event_v1_to_body(event), f"event {event.event_id!r}") for event in events]
    statement = {
        "schema": SCHEMA, "ledger": ledger, "source": source, "episode_id": payload["episode_id"],
        "episode_digest": episode_digest(episode) if whole else "", "correction": payload.get("correction") is True,
        "sequence": sequence, "issued_at": int(time.time() * 1000) if issued_at is None else issued_at,
        "events": [{"event_id": body["event_id"], "sha256": observed_event_digest(body)}
                   for body in bodies if whole or _from(body, source)]}
    data = signing_input(label_for(role, source, ledger).encode("ascii"), statement)
    envelope = {"statement": statement, "signature": encode_signature(key_id.encode("ascii") + b":" + key.sign(data))}
    fault = _malformed(envelope)
    if fault:
        raise ValueError(fault)
    return envelope
