"""Deployer (creator) intelligence — spec Part 5.

Computes per-creator metrics from stored ``tokens`` / ``token_events`` /
``market_observations`` / ``holder_snapshots`` / ``bundle_observations``
rows and writes ``deployer_metrics`` rows.

Point-in-time discipline (hard requirement): :func:`metrics_as_of` only
uses launches and observations at or before the supplied timestamp. No
future data can leak into a historical metric.

Phase 6 as-of semantics (fixing the F-46 leaks): when ``as_of`` is given,
an outcome counts only if it is *evidenced at or before* ``as_of``:

* graduation requires a stored MIGRATION / GRADUATED / GRADUATION event
  for the mint at/before ``as_of`` — the token's *current* status is
  never projected backwards (previously a token that migrated after
  ``as_of`` counted as graduated at ``as_of``);
* failure has no event source in stored data and a token's current
  FAILED-family status carries no timestamp, so as-of failure is
  reported as 0 with the untimeable count in
  ``extra["untimeable_failed_status"]`` rather than leaked;
* rows whose timestamp is NULL cannot be proven to be at/before
  ``as_of`` and are excluded (events, holder snapshots, bundle
  observations alike);
* ``suspicious_launches`` is counted over the same as-of-filtered
  bundle rows as the concentration it feeds (previously unfiltered).

With ``as_of=None`` ("now") the legacy current-state semantics apply:
the present moment is the one time current status is not future data.

Creator categories (Part 5): ``new``, ``established-favourable``,
``established-poor``, ``high-frequency``, ``repeatedly-suspicious``,
``insufficient-info``. Frequency/suspicion cut-offs below are EXPERIMENTAL
settings (as labelled in config/strategies.yaml's spirit), not facts, and
a high launch count alone never makes a creator "suspicious".
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from backend.database.schema import (
    BundleObservation, Creator, DeployerMetric, HolderSnapshot,
    MarketObservation, Token, TokenEvent,
)
from .common import median, naive, parse_payload
from .reputation_engine import dump_probability, reputation_score

# EXPERIMENTAL classification thresholds — hypotheses to test, not facts.
HIGH_FREQ_24H = 5
HIGH_FREQ_7D = 20
ESTABLISHED_MIN_LAUNCHES = 3
FAVOURABLE_GRAD_RATE = 0.30
SUSPICIOUS_MIN_LAUNCHES = 3
SUSPICIOUS_FAILED_FRACTION = 0.8
SUSPICIOUS_INSIDER_CONCENTRATION = 0.50


@dataclass
class DeployerMetrics:
    creator_wallet: str
    as_of: object = None
    total_launches: int = 0
    launches_24h: int = 0
    launches_7d: int = 0
    graduation_rate: float | None = None
    survival_rate: float | None = None
    avg_performance: float | None = None
    median_performance: float | None = None
    best_performance: float | None = None
    worst_performance: float | None = None
    avg_first_sale_minutes: float | None = None
    developer_holdings_at_launch: float | None = None
    historical_insider_concentration: float | None = None
    failed_fraction: float | None = None
    suspicious_launches: int = 0
    deployer_reputation_score: float = 50.0
    deployer_risk_score: float = 50.0
    developer_dump_probability: float = 0.5
    dump_probability_basis: str = ""
    classification: str = "insufficient-info"
    sample_size: int = 0
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def _token_time(tok):
    return naive(tok.block_time) or naive(tok.detected_at)


def _events_by_mint(session, mints, as_of):
    if not mints:
        return {}
    rows = session.query(TokenEvent).filter(TokenEvent.mint.in_(mints)).all()
    out = {}
    for ev in rows:
        if as_of is not None:
            et = naive(ev.event_time) or naive(ev.observed_at)
            if et is None or et > as_of:
                # Phase 6 (F-46): a NULL-time event cannot be proven to
                # be at/before as_of — excluded, never assumed earlier.
                continue
        out.setdefault(ev.mint, []).append(ev)
    return out


def _performance_by_mint(session, mints, as_of):
    """Per-mint return = last mark / first mark - 1, using obs <= as_of."""
    if not mints:
        return {}
    rows = (session.query(MarketObservation)
            .filter(MarketObservation.mint.in_(mints))
            .order_by(MarketObservation.observed_at).all())
    by_mint = {}
    for row in rows:
        if row.mark_price is None:
            continue
        if as_of is not None and (naive(row.observed_at) is None or naive(row.observed_at) > as_of):
            continue  # Phase 6 (F-46): NULL-time rows are unprovable as-of
        by_mint.setdefault(row.mint, []).append(row.mark_price)
    return {m: (prices[-1] / prices[0] - 1.0) for m, prices in by_mint.items()
            if len(prices) >= 2 and prices[0]}


def classify_creator(m: DeployerMetrics) -> str:
    """Part 5 categories. Order matters; sample size is always recorded."""
    n = m.total_launches
    if n == 0:
        return "insufficient-info"
    if n == 1:
        return "new"
    suspicious = (
        n >= SUSPICIOUS_MIN_LAUNCHES
        and m.suspicious_launches >= 2
        and ((m.failed_fraction or 0) >= SUSPICIOUS_FAILED_FRACTION
             or (m.historical_insider_concentration or 0) >= SUSPICIOUS_INSIDER_CONCENTRATION))
    if suspicious:
        return "repeatedly-suspicious"
    if m.launches_24h >= HIGH_FREQ_24H or m.launches_7d >= HIGH_FREQ_7D:
        return "high-frequency"
    if n < ESTABLISHED_MIN_LAUNCHES:
        return "insufficient-info"
    if (m.graduation_rate or 0) >= FAVOURABLE_GRAD_RATE or (m.avg_performance or 0) > 0:
        return "established-favourable"
    return "established-poor"


def metrics_as_of(session, creator_wallet, as_of=None):
    """Metrics for ``creator_wallet`` using ONLY data at/before ``as_of``.

    ``as_of=None`` means "now" (all stored data). Returns DeployerMetrics.
    """
    as_of_n = naive(as_of)
    tokens = session.query(Token).filter(Token.creator_wallet == creator_wallet).all()
    launches = []
    for tok in tokens:
        t = _token_time(tok)
        if as_of_n is not None and t is not None and t > as_of_n:
            continue  # future launch — excluded (point-in-time discipline)
        launches.append((tok, t))
    launches.sort(key=lambda x: x[1] or x[0].id)

    m = DeployerMetrics(creator_wallet=creator_wallet, as_of=as_of)
    m.total_launches = len(launches)
    m.sample_size = len(launches)
    if as_of_n is not None:
        m.launches_24h = sum(1 for _, t in launches if t and t >= as_of_n - timedelta(hours=24))
        m.launches_7d = sum(1 for _, t in launches if t and t >= as_of_n - timedelta(days=7))
    else:
        times = [t for _, t in launches if t]
        ref = max(times) if times else None
        m.launches_24h = sum(1 for t in times if ref and t >= ref - timedelta(hours=24))
        m.launches_7d = sum(1 for t in times if ref and t >= ref - timedelta(days=7))
    if not launches:
        m.classification = classify_creator(m)
        return m

    mints = [tok.mint for tok, _ in launches]
    events = _events_by_mint(session, mints, as_of_n)
    perfs = _performance_by_mint(session, mints, as_of_n)

    graduated = survived = failed = 0
    untimeable_failed = 0
    first_sales = []
    for tok, t in launches:
        evs = events.get(tok.mint, [])
        types = {(e.event_type or "").upper() for e in evs}
        status_now = (tok.status or "").upper()
        if as_of_n is not None:
            # Phase 6 (F-46): as-of outcomes must be evidenced by events
            # at/before as_of. Stored migrations are event_type MIGRATION
            # (the old GRADUATED/GRADUATION type check never matched a
            # stored event, so graduation came entirely from the token's
            # CURRENT status — future information at any past as_of).
            is_grad = bool(types & {"MIGRATION", "GRADUATED", "GRADUATION"})
            # Failure has no event source and current FAILED status has
            # no timestamp: untimeable, counted separately, never leaked.
            is_failed = "FAILED" in types
            if not is_grad and status_now in ("FAILED_OR_UNAVAILABLE", "INACTIVE", "FAILED"):
                untimeable_failed += 1
        else:
            is_grad = "GRADUATED" in types or "GRADUATION" in types or status_now in (
                "GRADUATED", "PUMPSWAP_ACTIVE")
            is_failed = "FAILED" in types or status_now in ("FAILED_OR_UNAVAILABLE", "INACTIVE", "FAILED")
        graduated += int(is_grad)
        failed += int(is_failed and not is_grad)
        survived += int(not is_failed)
        # First creator sale, if observable from stored event payloads.
        if t is not None:
            sales = []
            for e in evs:
                payload = parse_payload(e.raw_payload)
                if (e.event_type or "").upper() in ("SELL", "CREATOR_SELL") or payload.get("side") == "sell":
                    if payload.get("wallet") in (None, creator_wallet):
                        et = naive(e.event_time) or naive(e.observed_at)
                        if et is not None:
                            sales.append(et)
            if sales:
                first_sales.append((min(sales) - t).total_seconds() / 60.0)
    n = len(launches)
    m.graduation_rate = round(graduated / n, 4)
    m.survival_rate = round(survived / n, 4)
    m.failed_fraction = round(failed / n, 4)
    if perfs:
        vals = list(perfs.values())
        m.avg_performance = round(sum(vals) / len(vals), 4)
        m.median_performance = round(median(vals), 4)
        m.best_performance = round(max(vals), 4)
        m.worst_performance = round(min(vals), 4)
    if first_sales:
        m.avg_first_sale_minutes = round(sum(first_sales) / len(first_sales), 4)

    holders = (session.query(HolderSnapshot).filter(HolderSnapshot.mint.in_(mints)).all())
    dev_holds = [h.developer_holdings_pct for h in holders
                 if h.developer_holdings_pct is not None
                 and (as_of_n is None or (naive(h.snapshot_at) is not None
                                          and naive(h.snapshot_at) <= as_of_n))]
    if dev_holds:
        m.developer_holdings_at_launch = round(sum(dev_holds) / len(dev_holds), 4)

    bundles = (session.query(BundleObservation).filter(BundleObservation.mint.in_(mints)).all())
    if as_of_n is not None:
        # Phase 6 (F-46): ONE as-of-filtered bundle set feeds both the
        # concentration and suspicious_launches (previously the latter
        # was counted over ALL bundle rows regardless of as_of), and a
        # NULL observed_at cannot be proven at/before as_of.
        bundles = [b for b in bundles
                   if naive(b.observed_at) is not None and naive(b.observed_at) <= as_of_n]
    concs = [b.estimated_bundle_concentration for b in bundles
             if b.estimated_bundle_concentration is not None]
    if concs:
        m.historical_insider_concentration = round(sum(concs) / len(concs), 4)
    m.suspicious_launches = sum(
        1 for b in bundles
        if (b.estimated_bundle_concentration or 0) >= SUSPICIOUS_INSIDER_CONCENTRATION)
    m.extra["untimeable_failed_status"] = untimeable_failed
    m.extra["performance_sample_size"] = len(perfs)
    m.extra["first_sale_sample_size"] = len(first_sales)

    rep, risk = reputation_score(m.graduation_rate, m.survival_rate, m.avg_performance,
                                 m.historical_insider_concentration, m.sample_size)
    m.deployer_reputation_score = rep
    m.deployer_risk_score = risk
    dump, basis = dump_probability(first_sales, m.failed_fraction, m.sample_size)
    m.developer_dump_probability = dump
    m.dump_probability_basis = basis
    m.classification = classify_creator(m)
    return m


def compute_and_store(session, creator_wallet, as_of=None):
    """Compute metrics_as_of and persist a deployer_metrics row + creator row.

    Phase 6 (F-27): the stored row is ALWAYS stamped with the moment it
    describes — the supplied ``as_of``, or the computation time when
    ``as_of`` is None — never NULL, so "the metrics as of time T" stays
    reconstructable from the stored table. A row for the same
    (creator, as_of) is updated in place instead of duplicated.
    Creator first/last-seen are bounded by ``as_of`` when one is given
    (previously derived from ALL tokens regardless of as_of — F-46).
    """
    m = metrics_as_of(session, creator_wallet, as_of=as_of)
    stamp = naive(as_of) or naive(datetime.now(timezone.utc))
    row = (session.query(DeployerMetric)
           .filter(DeployerMetric.creator_wallet == creator_wallet,
                   DeployerMetric.as_of == stamp).first())
    if row is None:
        row = DeployerMetric(creator_wallet=creator_wallet, as_of=stamp)
        session.add(row)
    row.launches_24h = m.launches_24h
    row.launches_7d = m.launches_7d
    row.historical_graduation_rate = m.graduation_rate
    row.historical_survival_rate = m.survival_rate
    row.deployer_reputation_score = m.deployer_reputation_score
    row.deployer_risk_score = m.deployer_risk_score
    row.developer_dump_probability = m.developer_dump_probability
    row.historical_insider_concentration = m.historical_insider_concentration
    row.sample_size = m.sample_size
    creator = session.query(Creator).filter(Creator.wallet == creator_wallet).first()
    if creator is None:
        creator = Creator(wallet=creator_wallet)
        session.add(creator)
    creator.total_launches = m.total_launches
    creator.classification = m.classification
    times = [naive(t.block_time) or naive(t.detected_at)
             for t in session.query(Token).filter(Token.creator_wallet == creator_wallet).all()]
    times = [t for t in times if t and (naive(as_of) is None or t <= naive(as_of))]
    if times:
        creator.first_seen_at, creator.last_seen_at = min(times), max(times)
    session.commit()
    return m
