"""Round 4 (2026-11-25) — dashboard live-data fetch failure.

The Pages app silently fell back to a build-time static snapshot.json
whenever the Worker API fetch failed, rendering stale data (generated_at
2026-11-24T21:03:50Z, system_online false, everything empty) as if it
were current. These tests pin the fix: no static fallback exists, the
fetch has a timeout + one retry, failure renders an explicit LIVE DATA
UNREACHABLE state, the static file is gone from the deployable frontend,
assets are cache-busted at r4, and the Worker forbids caching.
"""
import pathlib

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
FRONTEND = PROJECT_ROOT / "dashboard" / "frontend"


def _app_js() -> str:
    return (FRONTEND / "app.js").read_text()


def test_no_static_snapshot_fallback_in_app_js():
    src = _app_js()
    assert "snapshot.json" not in src
    assert "tries.push" not in src  # the old multi-source fallback loop is gone


def test_fetch_has_timeout_and_retry():
    src = _app_js()
    assert "AbortController" in src
    assert "fetchSnapshot" in src
    # exactly one API source, attempted twice (initial + one retry)
    assert 'API_BASE + "/api/snapshot"' in src
    assert "attempt < 2" in src


def test_explicit_unreachable_state():
    src = _app_js()
    assert "LIVE DATA UNREACHABLE" in src
    assert "CANNOT REACH LIVE DATA" in src
    # the old misleading empty-state wording must not return
    assert "Start the local engine and run the dashboard sync" not in src


def test_static_snapshot_file_removed_from_frontend():
    assert not (FRONTEND / "snapshot.json").exists()


def test_assets_cache_busted_r4():
    html = (FRONTEND / "index.html").read_text()
    # Phase 9 bumped the tag to r5-20261126 (mandated cache-bust) and the
    # Winning Trades panel bumped it to r6-20261127; the pin now asserts
    # the current tag while keeping the round-4 intent: assets are always
    # referenced with a version query, never bare.
    assert "app.js?v=r6-" in html
    assert "styles.css?v=r6-" in html


def test_worker_forbids_response_caching():
    worker = (PROJECT_ROOT / "dashboard" / "cloudflare-worker" / "worker.js").read_text()
    assert '"Cache-Control": "no-store"' in worker
    assert '"Vary": "Origin"' in worker
