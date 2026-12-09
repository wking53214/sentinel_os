"""
test_twin_receiver_token_compare -- secrets in the twin receiver are compared in constant time.

The read token and the operator secret were already checked with hmac.compare_digest, but the
ship token was checked with a plain `!=` at seven routes, which stops at the first differing
character. This guard reads the receiver's source and fails if any equality test is made
against a stored token or secret, so a new route cannot quietly bring the plain check back.
"""

import ast
import os

SOURCE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "twin_receiver.py")
SECRET_NAMES = {"ship_token", "read_token", "operator_secret", "stored"}


def _names_in(node):
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            out.add(sub.value)
        if isinstance(sub, ast.Name):
            out.add(sub.id)
    return out


def test_no_plain_equality_against_a_stored_token_or_secret():
    with open(SOURCE, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            hit = _names_in(node) & SECRET_NAMES
            if hit:
                offenders.append((node.lineno, sorted(hit)))
    assert not offenders, f"plain comparison against a secret at line(s) {offenders}; use hmac.compare_digest"
