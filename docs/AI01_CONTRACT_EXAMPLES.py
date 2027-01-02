"""AI01 design illustration ONLY; stdlib, synthetic data, no I/O/network/app.
The ledger is deliberately in-memory and serial, NOT a PG atomicity proof.
"""
from dataclasses import dataclass
import hashlib
import json
import unittest


@dataclass(frozen=True)
class Chunk:
    handle: str
    text: str
    owner: str | None
    active: bool
    anchor: str


@dataclass(frozen=True)
class Profile:
    enabled: bool = False
    paid_enabled: bool = False
    model: str = "fake"
    price_known: bool = True
    private_transfer: bool = False


class FakeAdapter:
    def __init__(self):
        self.calls = []

    def invoke(self, admitted):
        self.calls.append(tuple(c.handle for c in admitted))
        return {"handle": admitted[0].handle, "quote": admitted[0].text} if admitted else {}


class Ledger:
    """Illustrative one-thread two-period reservation."""
    def __init__(self, daily=10, monthly=20):
        self.available = [daily, monthly]
        self.records = {}

    def reserve(self, operation, fingerprint, cap):
        if operation in self.records:
            old = self.records[operation]
            if old[0] != fingerprint:
                raise ValueError("conflict")
            return False
        if cap < 0 or any(x < cap for x in self.available):
            raise ValueError("budget")
        self.available = [x - cap for x in self.available]
        self.records[operation] = [fingerprint, cap, "reserved", None]
        return True

    def unknown(self, operation):
        row = self.records[operation]
        if row[2] == "reserved":
            row[2] = "unknown"

    def settle(self, operation, actual):
        row = self.records[operation]
        if row[2] == "settled":
            if row[3] != actual:
                raise ValueError("conflict")
            return False
        if not 0 <= actual <= row[1]:
            raise ValueError("bound")
        self.available = [x + row[1] - actual for x in self.available]
        row[2:] = ["settled", actual]
        return True


def authorize(profile, actor, scope, credential, current_actor):
    if (not profile.enabled or profile.model != "fake" or not profile.price_known
            or credential != "outbound" or actor != current_actor
            or scope not in {"public", "author"} or (scope == "author" and not actor)):
        raise ValueError("policy")
    if not profile.paid_enabled:
        raise ValueError("paid_disabled")


def retrieve(chunks, scope, actor, private_transfer):
    # ACL before rank/dispatch. The mock models an external adapter.
    admitted = [c for c in chunks if c.active and
                (c.owner is None or (scope == "author" and c.owner == actor
                                     and private_transfer))]
    return sorted(admitted, key=lambda c: c.handle)


def validate(result, admitted, current, scope, actor, private_transfer):
    if not isinstance(result, dict):
        return "insufficient"
    allowed = {c.handle: c for c in retrieve(current, scope, actor, private_transfer)}
    sent = {c.handle: c for c in admitted}
    handle, quote = result.get("handle"), result.get("quote")
    if not isinstance(handle, str) or not isinstance(quote, str) or not quote:
        return "insufficient"
    c = sent.get(handle)
    if c is None or allowed.get(handle) != c or quote not in c.text:
        return "insufficient"
    return (quote, c.anchor)


def request(profile, actor, scope, credential, current_actor, chunks, adapter,
            ledger, operation, query):
    authorize(profile, actor, scope, credential, current_actor)
    admitted = retrieve(chunks, scope, actor, profile.private_transfer)
    signature = hashlib.sha256(json.dumps(
        [actor, scope, profile.model, query, [(c.handle, c.text, c.anchor)
                                               for c in admitted]],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if not ledger.reserve(operation, signature, 4):
        return ledger.records[operation][2]  # no second dispatch
    result = adapter.invoke(admitted)
    return validate(result, admitted, chunks, scope, actor, profile.private_transfer)


class DesignExamples(unittest.TestCase):
    def setUp(self):
        self.chunks = [
            Chunk("p", "Synthetic public evidence", None, True, "#public"),
            Chunk("a", "Synthetic A", "A", True, "#a"),
            Chunk("b", "Synthetic B", "B", True, "#b"),
            Chunk("old", "Removed synthetic text", None, False, "#old"),
        ]
        self.adapter = FakeAdapter()
        self.ledger = Ledger()
        self.enabled = Profile(enabled=True, paid_enabled=True, private_transfer=True)

    def call(self, profile=None, actor="A", current="A", scope="public",
             credential="outbound", op="op", query="q"):
        return request(profile or self.enabled, actor, scope, credential, current,
                       self.chunks, self.adapter, self.ledger, op, query)

    def test_public_prefilter(self):
        self.assertEqual(self.call(), ("Synthetic public evidence", "#public"))
        self.assertEqual(self.adapter.calls, [("p",)])

    def test_private_explicit_owner(self):
        self.assertEqual(self.call(scope="author"), ("Synthetic A", "#a"))
        self.assertEqual(self.adapter.calls, [("a", "p")])
        self.assertEqual(self.call(profile=Profile(True, True), scope="author", op="other"),
                         ("Synthetic public evidence", "#public"))

    def test_defaults_and_inbound_credential_no_dispatch(self):
        for profile in [Profile(), Profile(True, False), Profile(True, True, "unknown"),
                        Profile(True, True, price_known=False)]:
            with self.assertRaises(ValueError):
                self.call(profile=profile)
        with self.assertRaises(ValueError):
            self.call(credential="inbound_grant")
        with self.assertRaises(ValueError):
            self.call(current="B")
        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(self.ledger.available, [10, 20])

    def test_exact_replay_and_unknown_charge(self):
        self.call()
        self.ledger.unknown("op")
        self.assertEqual(self.call(), "unknown")
        self.assertEqual(self.adapter.calls, [("p",)])
        self.assertEqual(self.ledger.available, [6, 16])
        with self.assertRaises(ValueError):
            self.call(query="changed")

    def test_settle_once(self):
        self.call()
        self.ledger.unknown("op")
        self.assertTrue(self.ledger.settle("op", 2))
        self.assertFalse(self.ledger.settle("op", 2))
        self.assertEqual(self.ledger.available, [8, 18])
        with self.assertRaises(ValueError):
            self.ledger.settle("op", 3)

    def test_both_period_budget(self):
        for limits in [(0, 20), (10, 0)]:
            self.ledger = Ledger(*limits)
            with self.assertRaises(ValueError):
                self.call()
            self.assertEqual(self.ledger.available, list(limits))
        self.assertEqual(self.adapter.calls, [])

    def test_citations_unknown_or_fabricated(self):
        sent = retrieve(self.chunks, "public", "A", False)
        for result in [{"handle": "b", "quote": "Synthetic B"},
                       {"handle": "p", "quote": "invented"}, {"handle": "old"},
                       {"handle": ["p"], "quote": "Synthetic"}]:
            self.assertEqual(validate(result, sent, self.chunks, "public", "A", False),
                             "insufficient")

    def test_citation_revoked_after_dispatch(self):
        sent = retrieve(self.chunks, "author", "A", True)
        result = {"handle": "a", "quote": "Synthetic A"}
        self.assertEqual(validate(result, sent, self.chunks, "author", "B", True),
                         "insufficient")
        self.assertEqual(validate(result, sent, self.chunks[::2], "author", "A", True),
                         "insufficient")

    def test_over_bound_retains_hold(self):
        self.call()
        with self.assertRaises(ValueError):
            self.ledger.settle("op", 5)
        self.assertEqual(self.ledger.available, [6, 16])


if __name__ == "__main__":
    unittest.main()
