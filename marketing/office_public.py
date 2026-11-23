"""Publish a strict public projection of observed office states, never work content."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading

from .office import ROLES, build_snapshot
from .portal import Portal
from .store import write_json

INTERVAL_SECONDS = 3
MAX_BACKOFF_SECONDS = 30
STATUSES = frozenset(('active', 'idle', 'completed', 'error', 'stale', 'interrupted'))
SOURCE_AGES = {'codex': 90, 'cli': 10}


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _source(run):
    return 'codex' if run.get('source') == 'codex' else 'cli' if run.get('source') in ('cli', 'local_command') else 'none'


def _signal(run, clock):
    parsed = _timestamp(run.get('heartbeat_at') or run.get('finished_at') or run.get('started_at'))
    # Future or malformed signals cannot establish current activity.
    return parsed if parsed is not None and parsed <= clock else None


def public_snapshot(snapshot, *, clock=None):
    """Whitelist fields and sources; an assertion of activity is never enough evidence."""
    clock = clock or datetime.now(timezone.utc)
    if not isinstance(snapshot, dict):
        raise ValueError('Invalid snapshot')
    observed = _timestamp(snapshot.get('generated_at'))
    if observed is None or observed > clock:
        raise ValueError('Invalid snapshot timestamp')
    agents = snapshot.get('agents')
    if not isinstance(agents, list):
        raise ValueError('Invalid snapshot agents')
    # Duplicate rows are ambiguous. Never choose the convenient one as evidence.
    indexed = {}
    duplicates = set()
    for agent in agents:
        if not isinstance(agent, dict) or not isinstance(agent.get('id'), str) or agent['id'] not in ROLES:
            continue
        identifier = agent['id']
        if identifier in indexed:
            duplicates.add(identifier)
        else:
            indexed[identifier] = agent
    result = []
    for identifier in ROLES:
        row = {'id': identifier, 'status': 'idle', 'signal_at': None, 'source': 'none'}
        agent = indexed.get(identifier, {})
        if identifier in duplicates:
            row['status'] = 'stale'
            result.append(row)
            continue
        live_runs = agent.get('live_runs')
        live_runs = live_runs if isinstance(live_runs, list) else []
        candidates = []
        stale_signals = []
        for run in live_runs:
            if not isinstance(run, dict) or run.get('agent_id') != identifier:
                continue
            source, signal = _source(run), _signal(run, clock)
            if source == 'none' or signal is None:
                continue
            age = (clock - signal).total_seconds()
            if run.get('status') == 'active' and run.get('verified_active') is True and age <= SOURCE_AGES[source]:
                candidates.append((signal, source))
            else:
                stale_signals.append((signal, source))
        if candidates:
            signal, source = max(candidates)
            row.update(status='active', signal_at=signal.isoformat(), source=source)
        else:
            last = agent.get('last_run')
            last = last if isinstance(last, dict) and last.get('agent_id') == identifier else {}
            source, signal = _source(last), _signal(last, clock)
            if source != 'none' and signal is not None:
                status = last.get('status')
                # Even verified-active last_run cannot replace the live_runs evidence contract.
                row.update(status=status if isinstance(status, str) and status in STATUSES and status != 'active' else 'stale',
                           signal_at=signal.isoformat(), source=source)
            elif stale_signals:
                signal, source = max(stale_signals)
                row.update(status='stale', signal_at=signal.isoformat(), source=source)
            elif agent.get('live_status') == 'active':
                row['status'] = 'stale'
        result.append(row)
    # Keep the original valid observed_at; do not freshen stale snapshots during transfer.
    return {'schema_version': 1, 'observed_at': snapshot['generated_at'], 'agents': result}


class PublicOfficeRelay:
    """Independent best-effort observer; errors never affect production or its heartbeat."""
    def __init__(self, root, *, portal_factory=None, snapshot_builder=build_snapshot):
        self.root = Path(root)
        self.portal_factory = portal_factory or (lambda: Portal(root=self.root))
        self.snapshot_builder = snapshot_builder
        self.portal = None
        self.stop_event = threading.Event()
        self.thread = None

    def _status(self, ok, error_type=None):
        status = {'ok': ok, 'updated_at': datetime.now(timezone.utc).isoformat()}
        if error_type:
            status['error_type'] = error_type
        try:
            write_json(self.root / 'runtime/office-public-status.json', status)
        except (OSError, ValueError):
            pass

    def publish_once(self):
        try:
            payload = public_snapshot(self.snapshot_builder(self.root))
            if self.stop_event.is_set():
                return False
            if self.portal is None:
                self.portal = self.portal_factory()
            receipt = self.portal.call('/office-state', payload)
            if not isinstance(receipt, dict) or receipt.get('ok') is not True:
                raise ValueError('Unconfirmed office projection')
            self._status(True)
            return True
        except Exception as error:
            # Exception strings can contain URLs, credentials or customer content.
            self._status(False, type(error).__name__)
            return False

    def _loop(self):
        delay = INTERVAL_SECONDS
        while not self.stop_event.is_set():
            delay = INTERVAL_SECONDS if self.publish_once() else min(MAX_BACKOFF_SECONDS, delay * 2)
            if self.stop_event.wait(delay):
                break

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        try:
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._loop, name='portal-public-office', daemon=True)
            self.thread.start()
        except Exception as error:
            self._status(False, type(error).__name__)

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=5)

