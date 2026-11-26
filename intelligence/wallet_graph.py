"""Wallet relationship graph — spec Part 6 (NetworkX).

Language rule (hard): edges describe wallets as "potentially related" or
having a "shared funding relationship". Nothing here asserts that two
wallets belong to the same person, and no label in this module does so.

Every relationship carries: relationship type, transaction signature,
timestamp, evidence source, confidence and supporting-observation count.

Launch-time lookups are served from precomputed indexes built once in
:meth:`WalletGraph.build` (adjacency dict + cluster map) — a lookup never
scans the full relationship history.
"""
from __future__ import annotations

import networkx as nx

from backend.database.schema import FundingEvent, WalletRelationship
from .common import naive

RELATIONSHIP_DESCRIPTION = "potentially related (shared funding relationship); identity NOT asserted"


class WalletGraph:
    def __init__(self, min_confidence: float = 0.0):
        self.graph = nx.Graph()
        self.min_confidence = min_confidence
        self._adjacency: dict[str, list[dict]] = {}
        self._clusters: dict[str, frozenset] = {}
        self._cluster_list: list[frozenset] = []

    # -- construction -----------------------------------------------------
    def add_relationship(self, wallet_a, wallet_b, relationship_type, signature=None,
                         timestamp=None, evidence_source=None, confidence=0.5,
                         supporting_observations=1):
        if not wallet_a or not wallet_b or wallet_a == wallet_b:
            return
        conf = float(confidence if confidence is not None else 0.5)
        attrs = dict(relationship_type=relationship_type, signature=signature,
                     timestamp=naive(timestamp), evidence_source=evidence_source,
                     confidence=conf, supporting_observations=int(supporting_observations or 1),
                     description=RELATIONSHIP_DESCRIPTION)
        if self.graph.has_edge(wallet_a, wallet_b):
            existing = self.graph[wallet_a][wallet_b]
            attrs["supporting_observations"] = existing["supporting_observations"] + attrs["supporting_observations"]
            attrs["confidence"] = max(existing["confidence"], conf)
        self.graph.add_edge(wallet_a, wallet_b, **attrs)

    @classmethod
    def build_from_db(cls, session, min_confidence: float = 0.0):
        g = cls(min_confidence=min_confidence)
        for rel in session.query(WalletRelationship).all():
            if (rel.confidence or 0) < min_confidence:
                continue
            g.add_relationship(rel.wallet_a, rel.wallet_b, rel.relationship_type,
                               signature=rel.signature, timestamp=rel.observed_at,
                               evidence_source=rel.evidence_source,
                               confidence=rel.confidence,
                               supporting_observations=rel.supporting_observations)
        for ev in session.query(FundingEvent).all():
            g.add_relationship(ev.from_wallet, ev.to_wallet, "direct_funding",
                               signature=ev.signature, timestamp=ev.observed_at,
                               evidence_source=ev.source or "funding_events",
                               confidence=0.9, supporting_observations=1)
        g._precompute()
        return g

    def _precompute(self):
        self._adjacency = {}
        for a, b, attrs in self.graph.edges(data=True):
            entry = dict(wallet=b, **attrs)
            self._adjacency.setdefault(a, []).append(entry)
            self._adjacency.setdefault(b, []).append(dict(entry, wallet=a))
        self._cluster_list = []
        self._clusters = {}
        subgraph = nx.Graph((a, b) for a, b, at in self.graph.edges(data=True)
                            if at.get("confidence", 0) >= self.min_confidence)
        subgraph.add_nodes_from(self.graph.nodes)
        for comp in nx.connected_components(subgraph):
            frozen = frozenset(comp)
            self._cluster_list.append(frozen)
            for w in comp:
                self._clusters[w] = frozen

    # -- fast launch-time lookups (precomputed; no history scan) ----------
    def neighbors(self, wallet):
        """Potentially related wallets for ``wallet`` (precomputed adjacency)."""
        return list(self._adjacency.get(wallet, []))

    def related_wallets(self, wallet):
        return [n["wallet"] for n in self.neighbors(wallet)]

    def cluster_of(self, wallet):
        """Precomputed cluster (connected component) containing ``wallet``."""
        return self._clusters.get(wallet, frozenset({wallet}) if wallet in self.graph else frozenset())

    def clusters(self, min_confidence=None):
        """Connected components over edges at/above a confidence threshold."""
        if min_confidence is None or min_confidence == self.min_confidence:
            return list(self._cluster_list)
        sub = nx.Graph((a, b) for a, b, at in self.graph.edges(data=True)
                       if at.get("confidence", 0) >= min_confidence)
        sub.add_nodes_from(self.graph.nodes)
        return [frozenset(c) for c in nx.connected_components(sub) if len(c) > 1]

    def edge_evidence(self, wallet_a, wallet_b):
        if not self.graph.has_edge(wallet_a, wallet_b):
            return None
        return dict(self.graph[wallet_a][wallet_b])
