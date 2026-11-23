from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

from marketing.office import ROLES
from marketing.office_public import PublicOfficeRelay, public_snapshot
from marketing.portal_worker import Worker


class PublicOfficeTests(unittest.TestCase):
    def setUp(self):
        self.clock = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
        self.agent_id = '02-guionista'

    def run_record(self, source='codex', age=0, **changes):
        return {'agent_id': self.agent_id, 'source': source, 'status': 'active', 'verified_active': True,
                'heartbeat_at': (self.clock - timedelta(seconds=age)).isoformat(), **changes}

    def snapshot(self, **agent_fields):
        return {'generated_at': self.clock.isoformat(), 'agents': [{'id': self.agent_id, **agent_fields}]}

    def project_agent(self, **fields):
        result = public_snapshot(self.snapshot(**fields), clock=self.clock)
        return next(agent for agent in result['agents'] if agent['id'] == self.agent_id)

    def test_only_whitelisted_fields_and_known_ids_can_leave_local_office(self):
        secret = 'PRIVATE_CUSTOMER_PROMPT_PATH_TOKEN'
        run = self.run_record(task=secret, name=secret, job_id=secret, run_id=secret, skill_id=secret, path=secret)
        snapshot = self.snapshot(live_runs=[run], last_run=run, current_task=secret, name=secret, skills=[secret])
        snapshot.update(jobs=[secret], runs=[run], events=[secret], warnings=[secret], source={'path': secret})
        snapshot['agents'].append({'id': secret, 'live_runs': [run]})
        result = public_snapshot(snapshot, clock=self.clock)
        self.assertEqual(set(result), {'schema_version', 'observed_at', 'agents'})
        self.assertEqual(result['schema_version'], 1)
        self.assertEqual(result['observed_at'], snapshot['generated_at'])
        self.assertEqual({agent['id'] for agent in result['agents']}, set(ROLES))
        for agent in result['agents']:
            self.assertEqual(set(agent), {'id', 'status', 'signal_at', 'source'})
        self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(snapshot['agents'][0]['current_task'], secret)

    def test_active_evidence_expires_at_source_specific_boundaries(self):
        for source, limit, public_source in [('codex', 90, 'codex'), ('cli', 10, 'cli'), ('local_command', 10, 'cli')]:
            for age, status in [(0, 'active'), (limit, 'active'), (limit + .001, 'stale')]:
                with self.subTest(source=source, age=age):
                    result = self.project_agent(live_runs=[self.run_record(source, age)])
                    self.assertEqual(result['status'], status)
                    self.assertEqual(result['source'], public_source)
                    self.assertEqual(result['signal_at'], (self.clock - timedelta(seconds=age)).isoformat())

    def test_activity_requires_live_run_verified_boolean_and_active_status(self):
        for changes in [{'verified_active': False}, {'verified_active': 1}, {'status': 'completed'}, {'status': 'error'}]:
            with self.subTest(changes=changes):
                self.assertEqual(self.project_agent(live_runs=[self.run_record(**changes)])['status'], 'stale')
        self.assertEqual(self.project_agent(last_run=self.run_record(), live_status='active')['status'], 'stale')
        self.assertEqual(self.project_agent(live_status='active')['status'], 'stale')
        self.assertEqual(self.project_agent(live_runs=[self.run_record(agent_id='09-montaje')])['status'], 'idle')

    def test_injected_or_unknown_sources_are_never_published_as_activity(self):
        for source in ('injected_client', 'PRIVATE_SOURCE', None, {}):
            with self.subTest(source=source):
                run = self.run_record(source=source)
                result = self.project_agent(live_runs=[run], last_run=run)
                self.assertEqual(result, {'id': self.agent_id, 'status': 'idle', 'signal_at': None, 'source': 'none'})

    def test_invalid_or_future_signals_never_establish_activity(self):
        for signal in ('PRIVATE_TEXT', '2026-11-23T12:00:00', (self.clock + timedelta(seconds=1)).isoformat(), None):
            with self.subTest(signal=signal):
                result = self.project_agent(live_runs=[self.run_record(heartbeat_at=signal)], live_status='active')
                self.assertEqual(result['status'], 'stale')
                self.assertIsNone(result['signal_at'])
                self.assertEqual(result['source'], 'none')

    def test_terminal_states_keep_only_time_and_source_without_becoming_active(self):
        for status in ('completed', 'error', 'stale', 'interrupted', 'idle'):
            with self.subTest(status=status):
                run = self.run_record(age=86400, status=status, verified_active=False, task='PRIVATE')
                result = self.project_agent(last_run=run)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['signal_at'], run['heartbeat_at'])
                self.assertEqual(result['source'], 'codex')
        for status in ('PRIVATE_STATUS', {'secret': 'value'}):
            self.assertEqual(self.project_agent(last_run=self.run_record(status=status))['status'], 'stale')

    def test_missing_agents_idle_duplicate_agents_stale_and_malformed_rows_ignored(self):
        snapshot = self.snapshot(live_runs=[self.run_record()])
        snapshot['agents'].extend([{'id': self.agent_id}, {'id': []}, None])
        result = public_snapshot(snapshot, clock=self.clock)
        rows = {row['id']: row for row in result['agents']}
        self.assertEqual(rows[self.agent_id], {'id': self.agent_id, 'status': 'stale', 'signal_at': None, 'source': 'none'})
        self.assertTrue(all(row['status'] == 'idle' for key, row in rows.items() if key != self.agent_id))

    def test_snapshot_timestamp_is_not_refreshed_and_invalid_snapshot_is_rejected(self):
        snapshot = self.snapshot()
        snapshot['generated_at'] = (self.clock - timedelta(days=1)).isoformat()
        self.assertEqual(public_snapshot(snapshot, clock=self.clock)['observed_at'], snapshot['generated_at'])
        for invalid in [None, {}, {'generated_at': 'PRIVATE'}, {'generated_at': self.clock.isoformat(), 'agents': {}},
                        {'generated_at': (self.clock + timedelta(seconds=1)).isoformat(), 'agents': []}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                public_snapshot(invalid, clock=self.clock)


class PublicOfficeRelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def snapshot(self):
        return {'generated_at': datetime.now(timezone.utc).isoformat(), 'agents': [], 'jobs': ['PRIVATE']}

    def status(self):
        return json.loads((self.root / 'runtime/office-public-status.json').read_text(encoding='utf-8'))

    def test_publishes_whitelist_only_with_own_client_and_safe_local_receipt(self):
        portal = Mock()
        portal.call.return_value = {'ok': True, 'received_at': 'IGNORED_PRIVATE_RESPONSE'}
        factory = Mock(return_value=portal)
        builder = Mock(side_effect=lambda root: self.snapshot())
        relay = PublicOfficeRelay(self.root, portal_factory=factory, snapshot_builder=builder)
        self.assertTrue(relay.publish_once())
        self.assertTrue(relay.publish_once())
        factory.assert_called_once_with()
        builder.assert_called_with(self.root)
        path, payload = portal.call.call_args.args
        self.assertEqual(path, '/office-state')
        self.assertEqual(set(payload), {'schema_version', 'observed_at', 'agents'})
        self.assertNotIn('PRIVATE', json.dumps(payload))
        self.assertEqual(set(self.status()), {'ok', 'updated_at'})
        self.assertIs(self.status()['ok'], True)

    def test_snapshot_client_network_and_receipt_failures_are_isolated_and_redacted(self):
        for stage in ('snapshot', 'client', 'network', 'receipt'):
            with self.subTest(stage=stage):
                portal = Mock()
                portal.call.return_value = {'ok': False, 'error': 'PRIVATE_TOKEN_URL_CUSTOMER'}
                factory = Mock(return_value=portal)
                builder = Mock(side_effect=lambda root: self.snapshot())
                if stage == 'snapshot':
                    builder.side_effect = RuntimeError('PRIVATE_TOKEN_URL_CUSTOMER')
                elif stage == 'client':
                    factory.side_effect = RuntimeError('PRIVATE_TOKEN_URL_CUSTOMER')
                elif stage == 'network':
                    portal.call.side_effect = RuntimeError('PRIVATE_TOKEN_URL_CUSTOMER')
                relay = PublicOfficeRelay(self.root, portal_factory=factory, snapshot_builder=builder)
                self.assertFalse(relay.publish_once())
                status = self.status()
                self.assertEqual(set(status), {'ok', 'updated_at', 'error_type'})
                self.assertIs(status['ok'], False)
                self.assertEqual(status['error_type'], 'ValueError' if stage == 'receipt' else 'RuntimeError')
                self.assertNotIn('PRIVATE', json.dumps(status))

    def test_local_status_failure_does_not_escape_or_report_private_errors(self):
        relay = PublicOfficeRelay(self.root, snapshot_builder=Mock(side_effect=RuntimeError('PRIVATE')))
        with patch('marketing.office_public.write_json', side_effect=OSError('PRIVATE_DISK_PATH')):
            self.assertFalse(relay.publish_once())

    def test_backoff_is_bounded_and_resets_after_success(self):
        relay = PublicOfficeRelay(self.root)
        waits = []
        def wait(delay):
            waits.append(delay)
            return len(waits) == 7
        relay.stop_event = types.SimpleNamespace(is_set=lambda: False, wait=wait)
        relay.publish_once = Mock(side_effect=[False, False, False, False, False, True, False])
        relay._loop()
        self.assertEqual(waits, [6, 12, 24, 30, 30, 3, 6])

    def test_relay_uses_daemon_thread_and_stop_interrupts_interval(self):
        called = threading.Event()
        portal = Mock()
        def publish(*args):
            called.set()
            return {'ok': True}
        portal.call.side_effect = publish
        relay = PublicOfficeRelay(self.root, portal_factory=lambda: portal, snapshot_builder=lambda root: self.snapshot())
        self.addCleanup(relay.stop)
        relay.start()
        self.assertTrue(called.wait(timeout=2))
        self.assertTrue(relay.thread.daemon)
        relay.stop()
        self.assertFalse(relay.thread.is_alive())
        self.assertEqual(portal.call.call_count, 1)

    def test_stop_prevents_a_pending_snapshot_from_being_sent(self):
        factory = Mock()
        relay = PublicOfficeRelay(self.root, portal_factory=factory, snapshot_builder=lambda root: self.snapshot())
        relay.stop()
        self.assertFalse(relay.publish_once())
        factory.assert_not_called()

    def test_worker_processes_queue_while_public_relay_network_is_blocked(self):
        started = threading.Event()
        release = threading.Event()
        remote = Mock()
        def pending_call(*args):
            started.set()
            release.wait(timeout=3)
            raise RuntimeError('PRIVATE_NETWORK_ERROR')
        remote.call.side_effect = pending_call
        relay = PublicOfficeRelay(self.root, portal_factory=lambda: remote, snapshot_builder=lambda root: self.snapshot())
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root))
        worker = Worker(portal=portal)
        worker.public_office = relay
        heartbeat_running = threading.Event()
        def process_queue():
            try:
                self.assertTrue(started.wait(timeout=2))
                self.assertTrue(heartbeat_running.is_set())
                self.assertFalse(release.is_set())
                return None
            finally:
                release.set()
        with patch.object(worker, 'transition'), patch.object(worker, 'start_heartbeat', side_effect=heartbeat_running.set), \
                patch.object(worker, 'stop_heartbeat', side_effect=heartbeat_running.clear), \
                patch.object(worker, 'once', side_effect=process_queue) as once:
            worker.run(once=True)
        once.assert_called_once_with()
        self.assertFalse(heartbeat_running.is_set())
        self.assertFalse(relay.thread.is_alive())
        self.assertEqual(self.status()['error_type'], 'RuntimeError')


if __name__ == '__main__':
    unittest.main()
