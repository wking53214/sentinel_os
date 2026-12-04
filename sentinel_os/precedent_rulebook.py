"""precedent_rulebook -- load a Binding Precedent rulebook and its reviewer roster.

A rulebook is a JSON file holding the lens's five values (name, version,
profile, regulation, authority) less the reviewers, plus:

    mode             "watch_only", the only mode a rulebook may ask for today:
                     the lens is inserted live, so its entry is sealed with
                     each recorded decision and the casebook grows, but every
                     finding it raises is a flag (on_break and
                     on_not_comparable must be "flag"), so it never blocks
    excluded_fields  fields that must never be a factor or the shortfall field
                     (required; compared ignoring case and surrounding spaces)
    placeholder      optional text; when present the values are stand-ins

The reviewer roster (reviewer name -> base64 Ed25519 public key) is a
separate file the operator holds, so no key is written into the repository,
and the loader refuses to start without at least MIN_REVIEWERS distinct
reviewer keys (one key under two names is refused). The
roster becomes the profile's reviewers and so part of the lens's sealed
content: a roster change under the same version is refused at insertion, and
a new roster is a new version (removing a reviewer without one is a
reviewer_revocation row).

    python precedent_rulebook.py keygen NAME --roster R --private-key-out P
        make a reviewer's key pair: the public key is added to the roster R,
        the private key is written to P (mode 0600, never overwritten)
    python precedent_rulebook.py spec --rulebook B --roster R
        print the complete lens (the five values) for twin_detector --lens
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Mapping

from regulatory_cassettes import binding_precedent as bp
from regulatory_cassette_interface import validate_regulatory_cassette
from witness_checks import LENS_KEYS

WATCH_ONLY = "watch_only"
MIN_REVIEWERS = 2


class RulebookError(ValueError):
    """The rulebook or roster cannot be used. The message says why."""


def _read_json(path: str, what: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise RulebookError(f"{what} {path!r} cannot be read: {exc}") from exc


def roster_violations(roster: Any) -> list:
    if not isinstance(roster, dict):
        return ["the roster must be a mapping of reviewer name to public key"]
    found = [f"reviewer {name!r} needs a base64 Ed25519 public key"
             for name, key in roster.items() if not bp._is_public_key(key)]
    holders: Dict[str, list] = {}
    for name, key in roster.items():
        if isinstance(key, str):
            holders.setdefault(key, []).append(name)
    found += [f"reviewers {sorted(names)} share one key; each reviewer needs their own"
              for names in holders.values() if len(names) > 1]
    if len(holders) < MIN_REVIEWERS:
        found.append(f"the roster holds {len(holders)} distinct reviewer key(s); at least "
                     f"{MIN_REVIEWERS} are required")
    return found


def _field(name: Any) -> Any:
    """A field name as the excluded-field check compares it."""
    return name.strip().lower() if isinstance(name, str) else name


def spec_from(rulebook: Mapping[str, Any], roster: Mapping[str, Any]) -> Dict[str, Any]:
    """The complete lens (the five values), or RulebookError naming every
    reason the rulebook and roster cannot be used."""
    if not isinstance(rulebook, dict):
        raise RulebookError("the rulebook must be a JSON object")
    found = [f"the rulebook is missing '{key}'" for key in LENS_KEYS + ("mode",)
             if key not in rulebook]
    if found:
        raise RulebookError("; ".join(found))
    profile = rulebook["profile"]
    if not isinstance(profile, dict):
        raise RulebookError("the rulebook's profile must be a JSON object")
    if rulebook["mode"] != WATCH_ONLY:
        found.append(f"mode must be '{WATCH_ONLY}'; no other mode is approved")
    if bp.REVIEWERS_KEY in profile:
        found.append("the profile must not carry reviewers: they come from the roster file")
    for key in ("on_break", bp.ON_NOT_COMPARABLE_KEY):
        if profile.get(key, bp.ACTION_FLAG) != bp.ACTION_FLAG:
            found.append(f"{key} must be '{bp.ACTION_FLAG}' while the mode is '{WATCH_ONLY}'")
    excluded = rulebook.get("excluded_fields")
    if (not isinstance(excluded, list) or not excluded
            or any(not isinstance(name, str) or not name.strip() for name in excluded)):
        found.append("excluded_fields must be a non-empty list of field names")
    else:
        barred = {_field(name) for name in excluded}
        used = list(profile["factors"]) if isinstance(profile.get("factors"), dict) else []
        found += [f"factor '{name}' is an excluded field"
                  for name in used if _field(name) in barred]
        if _field(profile.get(bp.SHORTFALL_KEY)) in barred:
            found.append(f"{bp.SHORTFALL_KEY} '{profile[bp.SHORTFALL_KEY]}' is an excluded field")
    found += roster_violations(roster)
    if found:
        raise RulebookError("; ".join(found))
    full = dict(profile, **{bp.REVIEWERS_KEY: dict(roster)})
    violations = bp.profile_violations(full)
    if violations:
        raise RulebookError("; ".join(violations))
    spec = {"name": rulebook["name"], "version": rulebook["version"], "profile": full,
            "regulation": rulebook["regulation"], "authority": rulebook["authority"]}
    try:     # the name, version and the rest as the deck will check them at insertion
        validate_regulatory_cassette(bp.BindingPrecedentLens(
            name=spec["name"], version=spec["version"], profile=full,
            precedent_source=lambda limit: [], regulation=spec["regulation"],
            authority=spec["authority"]))
    except Exception as exc:
        raise RulebookError(f"the deck would refuse this lens: {exc}") from exc
    return spec


def load_spec(rulebook_path: str, roster_path: str) -> Dict[str, Any]:
    return spec_from(_read_json(rulebook_path, "rulebook"),
                     _read_json(roster_path, "reviewer roster"))


def placeholder_note(rulebook_path: str) -> Any:
    rulebook = _read_json(rulebook_path, "rulebook")
    return rulebook.get("placeholder") if isinstance(rulebook, dict) else None


CHECK_FAILED = "precedent_check_failed"


class WatchOnlyPrecedentLens(bp.BindingPrecedentLens):
    """The Binding Precedent lens with two differences. A check that fails
    (its ledger read raises, or anything else inside the lens does) never
    stops the decision. annotate() seals no entry (None, so the replay
    reports the row as screened by nothing) and review() returns one flag
    saying the check failed and why, by exception type only. Its content,
    and so its content hash, is the plain lens's.

    RECORDS_EVERY_DECISION asks the harness to record every decision this
    lens screens, below the governance trigger too (marked "governed":
    False), so a full approval joins the casebook."""

    RECORDS_EVERY_DECISION = True

    def annotate(self, material):
        try:
            return super().annotate(material)
        except Exception:
            self._pending = None
            return None

    def review(self, material):
        try:
            return super().review(material)
        except Exception as exc:
            self._pending = None
            return [bp.RegulatoryFinding(
                check=bp.CHECK_NAME, subject_id=material.subject_id,
                regulation=self._regulation, action=bp.ACTION_FLAG,
                classification=CHECK_FAILED, score=1.0,
                evidence={"error": type(exc).__name__,
                          "why": "The precedent check could not run on this decision, so it "
                                 "was not held to the record and seals no entry.",
                          "score_meaning": "1.0 = the decision was not checked; not a "
                                           "measure of severity"})]


def build_lens(spec: Mapping[str, Any], ledger) -> bp.BindingPrecedentLens:
    """The watch-only lens over a ledger's own decision and revocation read
    paths."""
    lens = WatchOnlyPrecedentLens(
        name=spec["name"], version=spec["version"], profile=dict(spec["profile"]),
        precedent_source=bp.ledger_rows_source(ledger),
        regulation=spec["regulation"], authority=spec["authority"],
        revocation_source=lambda: ledger.revoked_reviewers(lens.identity))
    return lens


def keygen(name: str, roster_path: str, private_key_out: str) -> str:
    """Make a reviewer's key pair. Returns the public key."""
    from twin_custody import generate_signing_keypair

    if not isinstance(name, str) or not name.strip() or name != name.strip():
        raise RulebookError("a reviewer name must be a non-empty, trimmed string")
    roster: Dict[str, Any] = {}
    if os.path.exists(roster_path):
        roster = _read_json(roster_path, "reviewer roster")
        if not isinstance(roster, dict):
            raise RulebookError(f"reviewer roster {roster_path!r} is not a JSON object")
    if name in roster:
        raise RulebookError(f"reviewer {name!r} is already in the roster")
    if os.path.realpath(roster_path) == os.path.realpath(private_key_out):
        raise RulebookError("the roster and the private key must be different files")
    private, public = generate_signing_keypair()
    try:
        fd = os.open(private_key_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise RulebookError(f"{private_key_out!r} exists; a key is never overwritten") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(private + "\n")
    roster[name] = public
    with open(roster_path, "w", encoding="utf-8") as fh:
        json.dump(roster, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return public


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen", help="make a reviewer's key pair")
    k.add_argument("name")
    k.add_argument("--roster", required=True)
    k.add_argument("--private-key-out", required=True)
    s = sub.add_parser("spec", help="print the complete lens for twin_detector --lens")
    s.add_argument("--rulebook", required=True)
    s.add_argument("--roster", required=True)
    args = ap.parse_args(argv)
    try:
        if args.command == "keygen":
            public = keygen(args.name, args.roster, args.private_key_out)
            print(f"{args.name}: {public} (added to {args.roster}; private key in "
                  f"{args.private_key_out})")
        else:
            print(json.dumps(load_spec(args.rulebook, args.roster), indent=2, sort_keys=True))
    except RulebookError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
