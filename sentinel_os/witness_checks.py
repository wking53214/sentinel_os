"""witness_checks -- the replay and the floors, over rows a witness has opened.

The customer's witness (twin_detector with deep verification) and the
offline tool (tools/verify_precedent.py) hold the same thing: rows in the
clear, oldest first, whose hashes they have recomputed. This module is what
both run over them, so the floors and the lens checks are one copy. One
difference is deliberate: the offline tool fails a lens the export never
inserted, while the witness fails it only when the rows carry entries under
it, since a customer may hold a lens before its first insertion.

    floors      the lens, evidence and strictness floors, each read the way
                verify_chain reads it on the ledger: a finding is reported,
                and it fails the check only after a floor_policy row on the
                same chain enforced that floor
    lenses      for each lens the reader holds (the five values it was built
                from), whether the chain inserted it with that content hash,
                and the Binding Precedent replay under it
    unlisted    each observed event no decision lists (governance.
                event_coverage): reported, never a failure

A row that names no record_kind fails the check: read with no kind, its hash
covers no decision columns, so an entry read from it would be covered by no
hash. So does a row whose id is not an integer, since each floor names the
marker enforcing it by id. A lens whose entries the rows carry but whose
insertion they leave out fails, and a check that cannot run over the rows
is a failure, never a crash.

Every check is the library's own function (governance.lens_floor,
governance.evidence_floor, governance.strictness_floor,
regulatory_cassettes.binding_precedent); nothing here re-implements a rule.
The rows must already be verified as a chain with twin_custody.verify_rows
(the detector does so itself, and the offline tool runs it alongside): this
module reads them, it does not recompute their hashes.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping

from cassette_forensics import compute_cassette_hash
from governance.event_coverage import unlisted_findings
from governance.evidence_floor import evidence_floor_findings
from governance.lens_floor import lens_floor_findings
from governance.strictness_floor import strictness_floor_findings
from regulatory_cassette_interface import (RegulatoryValidationError,
                                           validate_regulatory_cassette)
from regulatory_cassettes import binding_precedent as bp

LENS_KEYS = ("name", "version", "profile", "regulation", "authority")
INSERTED_KIND = "regulatory_cassette_inserted"
FLOORS = (("lens", lens_floor_findings), ("evidence", evidence_floor_findings),
          ("strictness", strictness_floor_findings))


def sealed_lens(rows: List[Dict[str, Any]], spec: Dict[str, Any]) -> Dict[str, Any]:
    """The identity and content hash of the lens in hand, and whether the
    rows recorded that hash when the lens was inserted. "inserted" says
    whether the rows insert this identity at all."""
    lens = bp.BindingPrecedentLens(
        name=spec["name"], version=spec["version"], profile=spec["profile"],
        precedent_source=lambda limit: [], regulation=spec["regulation"],
        authority=spec["authority"])
    try:
        content_hash = compute_cassette_hash(validate_regulatory_cassette(lens))
    except RegulatoryValidationError as exc:
        return {"ok": False, "identity": lens.identity, "content_hash": None,
                "inserted": False, "detail": f"the lens in hand is not a valid lens: {exc}"}
    inserted = [row for row in rows if row.get("record_kind") == INSERTED_KIND
                and row.get("cassette_version") == lens.identity]
    result = {"identity": lens.identity, "content_hash": content_hash,
              "inserted": bool(inserted)}
    if not inserted:
        return dict(result, ok=False,
                    detail="the export records no insertion of this lens identity")
    other = [row for row in inserted if row.get("cassette_hash") != content_hash]
    if other:
        return dict(result, ok=False, detail=(
            f"entry {other[0].get('id')} inserted this identity with content hash "
            f"{other[0].get('cassette_hash')}, not the hash of the lens in hand"))
    return dict(result, ok=True,
                detail=f"content hash recorded at entry {inserted[0].get('id')}")


def floor_findings(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, list]]:
    """Each floor's findings, split as verify_chain splits them: "reported"
    (row id, detail) and "enforced" (row id, detail, the floor_policy row
    enforcing it since)."""
    view = [dict(row, output=row.get("decision_output")) for row in rows]
    out: Dict[str, Dict[str, list]] = {}
    for name, find in FLOORS:
        found = find(view)
        out[name] = {"reported": [(row_id, detail) for row_id, detail, since in found
                                  if since is None],
                     "enforced": [(row_id, detail, since) for row_id, detail, since in found
                                  if since is not None]}
    return out


def _entry(row: Mapping[str, Any], identity: str) -> Any:
    try:
        return bp.entry_of_row(row, identity)
    except Exception:            # a row too malformed to read carries no entry
        return None


def check_rows(rows: List[Dict[str, Any]],
               lens_specs: Iterable[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """Every answer as data: {"ok", "reasons", "floors", "lenses", "unlisted"}. A lens
    the rows never inserted is listed with replay None and is not a reason:
    a witness may hold a lens before its first insertion."""
    reasons: List[str] = []
    unnamed = next((row.get("id") for row in rows
                    if not isinstance(row.get("record_kind"), str)), None)
    if unnamed is not None:
        reasons.append(f"rows: entry {unnamed} names no record_kind, so an entry read "
                       f"from it would be covered by no hash")
    unnumbered = next((index for index, row in enumerate(rows)
                       if not isinstance(row.get("id"), int)
                       or isinstance(row.get("id"), bool)), None)
    if unnumbered is not None:
        reasons.append(f"rows: row {unnumbered} of the chain has no integer id")

    try:
        floors = floor_findings(rows)
    except Exception as exc:     # a row the floors cannot read is a failure, not a crash
        floors = {}
        reasons.append(f"floors: could not be read over these rows ({type(exc).__name__})")
    for name, found in floors.items():
        if found["enforced"]:
            row_id, detail, since = found["enforced"][0]
            reasons.append(f"{name} floor: entry {row_id} {detail}; enforced since entry {since}")

    try:
        unlisted = unlisted_findings(dict(row, output=row.get("decision_output")) for row in rows)
    except Exception as exc:
        unlisted = []
        reasons.append(f"events: could not be read over these rows ({type(exc).__name__})")

    lenses: List[Dict[str, Any]] = []
    for spec in lens_specs:
        missing = [key for key in LENS_KEYS if key not in spec]
        if missing:
            reasons.append(f"lens: a lens in hand is missing {missing}")
            continue
        sealed = sealed_lens(rows, dict(spec))
        held: Dict[str, Any] = {"identity": sealed["identity"], "sealed": sealed, "replay": None}
        lenses.append(held)
        if not sealed["ok"]:
            if sealed["content_hash"] is None or sealed["inserted"]:
                reasons.append(f"lens {sealed['identity']}: {sealed['detail']}")
            elif any(_entry(row, sealed["identity"]) is not None for row in rows):
                reasons.append(f"lens {sealed['identity']}: the rows carry entries under "
                               f"this identity but never insert it")
            continue
        try:
            held["replay"] = bp.recheck_rows(rows, sealed["identity"], spec["profile"])
        except Exception as exc:
            reasons.append(f"lens {sealed['identity']}: cannot be replayed: {exc}")
            continue
        if not held["replay"]["ok"]:
            first = held["replay"]["mismatches"][0]
            reasons.append(
                f"replay {sealed['identity']}: the decision with hash {first['hash']} "
                f"records {first['recorded']} and the rule gives {first['recomputed']}")
    return {"ok": not reasons, "reasons": reasons, "floors": floors, "lenses": lenses,
            "unlisted": unlisted}
