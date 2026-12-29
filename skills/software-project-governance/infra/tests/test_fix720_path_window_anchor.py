import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import authority_ledger as al
import loop_workflow
import review_record
from checks import review_domain

TASK = 'FIX-991'
DAY = '2026-12-27'
CASES = ('numeric', 'empty-object', 'broken-json', 'deleted', 'duplicate')
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from test_fix717_task_line_window import (
    _append_path, _prepare_project, _register, _runtime_unit,
    _seed_review_event,
)


def _project(root):
    _prepare_project(root)
    loop_workflow.start(
        root, unit_id=TASK, tier='inner', gate='G6',
        goal='Deliver ' + TASK, acceptance='The specified behavior is observed')
    summary = _register(
        root, round_n=0, gate_id='G6', unit_id=TASK,
        reviewer='Code Reviewer')
    if summary.get('error'):
        raise AssertionError(summary)
    return summary


def _face(record_path):
    lines = Path(record_path).read_text(encoding='utf-8').splitlines()
    line = [item for item in lines if item.startswith('- path_window: ')][0]
    return json.loads(line[len('- path_window: '):])


def _review_event(root, review_id):
    path = Path(root) / '.governance/authority-ledger/events.jsonl'
    for raw in path.read_text(encoding='utf-8').splitlines():
        if not raw.strip():
            continue
        event = json.loads(raw)
        payload = event.get('payload') or {}
        if event.get('kind') == 'review_recorded' and payload.get('review_id') == review_id:
            return event
    raise AssertionError('no review event for ' + review_id)


def _strip_anchor_from_ledger(root):
    path = Path(root) / '.governance/authority-ledger/events.jsonl'
    events = [json.loads(raw) for raw in path.read_text(encoding='utf-8').splitlines()
              if raw.strip()]
    for event in events:
        payload = event.get('payload')
        if event.get('kind') == 'review_recorded' and isinstance(payload, dict):
            payload.pop('path_window', None)
    previous = al.GENESIS_HASH
    for event in events:
        event['prev_hash'] = previous
        event['hash'] = al._event_hash(event)
        previous = event['hash']
    blob = ''.join(al._canonical_event(event) + '\n' for event in events)
    path.write_text(blob, encoding='utf-8', newline='\n')
    snapshot = path.with_name('snapshot.json')
    if snapshot.exists():
        snapshot.unlink()


def _tamper(record_path, case):
    path = Path(record_path)
    lines = path.read_text(encoding='utf-8').splitlines()
    index = next(i for i, line in enumerate(lines)
                 if line.startswith('- path_window: '))
    line = lines[index]
    if case == 'numeric':
        face = json.loads(line[len('- path_window: '):])
        face['nc'] = 99
        lines[index] = '- path_window: ' + json.dumps(
            face, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    elif case == 'empty-object':
        lines[index] = '- path_window: {}'
    elif case == 'broken-json':
        lines[index] = '- path_window: {not json'
    elif case == 'deleted':
        lines.pop(index)
    elif case == 'duplicate':
        lines.insert(index + 1, line)
    else:
        raise AssertionError(case)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


class Fix720PathWindowAnchorTests(unittest.TestCase):
    def setUp(self):
        from datetime import date as _date
        from checks import review_fuse
        patcher = mock.patch.object(
            review_fuse, 'PATH_RECORD_EFFECTIVE_DATE', _date(2026, 12, 27))
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def _new_project(self, name):
        root = self.root / name
        root.mkdir()
        return root, _project(root)

    def test_registration_stores_anchor_copy_matching_record_line(self):
        root, summary = self._new_project('anchor')
        face = _face(summary['review_file'])
        self.assertEqual(summary['path_window'], face)
        event = _review_event(root, 'REVIEW-' + TASK + '-R0')
        payload = event['payload']
        self.assertIn('path_window', payload)
        self.assertEqual(face, payload['path_window'])

    def test_five_tamper_shapes_pin_replay_trust_gate_next_and_check30(self):
        baseline_root, _ = self._new_project('gate-baseline')
        baseline = loop_workflow.gate_review(
            baseline_root, TASK, 'G6', 'REVIEW-' + TASK + '-R0')
        baseline_decision = baseline.get('decision')
        for case in CASES:
            with self.subTest(case=case):
                self._pin_one_case(case, baseline_decision)

    def _pin_one_case(self, case, baseline_decision):
        root, summary = self._new_project('tamper-' + case)
        record_path = Path(summary['review_file'])
        gov = Path(root) / '.governance'
        ledger_path = gov / 'authority-ledger/events.jsonl'
        baseline_violations = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])[0]
        _tamper(record_path, case)
        record_before = record_path.read_bytes()
        ledger_before = ledger_path.read_bytes()
        violations = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])[0]
        self.assertEqual(baseline_violations, violations)
        replay = _register(
            root, round_n=0, gate_id='G6', unit_id=TASK,
            reviewer='Code Reviewer')
        if case == 'duplicate':
            self.assertTrue(replay.get('error'), replay)
            self.assertEqual('loop_gate_pending', replay.get('code'), replay)
            self.assertIn('duplicate review receipt field path_window',
                          replay.get('error') or '')
        else:
            self.assertNotIn('error', replay, replay)
            window = replay['path_window']
            if case == 'numeric':
                self.assertEqual('stored_mismatch', window.get('replay'), window)
                self.assertEqual(1, window.get('nc'), window)
                self.assertIn('anchor', window.get('replay_reason', ''))
            elif case == 'deleted':
                self.assertEqual('stored_mismatch', window.get('replay'), window)
                self.assertEqual(1, window.get('nc'), window)
                self.assertIn('missing', window.get('replay_reason', ''))
            else:
                self.assertEqual('stored_invalid', window.get('replay'), window)
                self.assertTrue(window.get('replay_reason'), window)
                self.assertEqual('ok', window.get('state'), window)
                self.assertEqual(1, window.get('nc'), window)
        self.assertEqual(record_before, record_path.read_bytes())
        self.assertEqual(ledger_before, ledger_path.read_bytes())
        trust = review_record.verify_review_trust(
            record_path, repo_root=root)
        self.assertEqual('CONFLICT', trust.get('verdict'), trust)
        anchor_checks = [item for item in trust.get('checks', [])
                         if item.get('check') == 'path_window_anchor']
        self.assertEqual(1, len(anchor_checks), trust)
        self.assertEqual('mismatch', anchor_checks[0].get('state'))
        self.assertIn('path_window', anchor_checks[0].get('detail', ''))
        self.assertIn('path_window', trust.get('reason', ''))
        self.assertEqual(record_before, record_path.read_bytes())
        self.assertEqual(ledger_before, ledger_path.read_bytes())
        self.assertEqual(baseline_violations,
                         review_domain._review_limit_path_face(
                             gov, task_ids=[TASK])[0])
        next_summary = _register(
            root, round_n=1, gate_id='G6', unit_id=TASK,
            reviewer='Code Reviewer')
        self.assertNotIn('error', next_summary, next_summary)
        self.assertEqual(2, next_summary['path_window']['nc'],
                         next_summary['path_window'])
        self.assertEqual(3, next_summary['path_window']['limit'],
                         next_summary['path_window'])
        gate_root, gate_summary = self._new_project('gate-' + case)
        gate_record = Path(gate_summary['review_file'])
        _tamper(gate_record, case)
        if case == 'duplicate':
            history_before = list(
                _runtime_unit(gate_root, TASK).get('gate_history') or [])
            with self.assertRaisesRegex(
                    ValueError, 'duplicate review receipt field path_window'):
                loop_workflow.gate_review(
                    gate_root, TASK, 'G6', 'REVIEW-' + TASK + '-R0')
            self.assertEqual(
                history_before,
                _runtime_unit(gate_root, TASK).get('gate_history'))
        else:
            consumed = loop_workflow.gate_review(
                gate_root, TASK, 'G6', 'REVIEW-' + TASK + '-R0')
            self.assertTrue(consumed.get('wired'), consumed)
            self.assertEqual(baseline_decision, consumed.get('decision'), consumed)

    def test_legacy_no_anchor_records_keep_dec656_disclosure(self):
        root, summary = self._new_project('legacy')
        record_path = Path(summary['review_file'])
        original = record_path.read_text(encoding='utf-8')
        _strip_anchor_from_ledger(root)
        event = _review_event(root, 'REVIEW-' + TASK + '-R0')
        self.assertNotIn('path_window', event['payload'])
        ledger_path = Path(root) / '.governance/authority-ledger/events.jsonl'
        legacy_ledger = ledger_path.read_bytes()
        expectations = {
            'numeric': (None, 99),
            'empty-object': ('stored_invalid', 1),
            'broken-json': ('stored_invalid', 1),
            'deleted': ('recomputed', 1),
        }
        for case, (status, nc) in expectations.items():
            with self.subTest(case=case):
                record_path.write_text(original, encoding='utf-8')
                _tamper(record_path, case)
                record_before = record_path.read_bytes()
                trust = review_record.verify_review_trust(
                    record_path, repo_root=root)
                self.assertEqual('CLEAN', trust.get('verdict'), trust)
                replay = _register(
                    root, round_n=0, gate_id='G6', unit_id=TASK,
                    reviewer='Code Reviewer')
                self.assertNotIn('error', replay, replay)
                window = replay['path_window']
                if status is None:
                    self.assertNotIn('replay', window)
                else:
                    self.assertEqual(status, window.get('replay'), window)
                self.assertEqual(nc, window.get('nc'), window)
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(legacy_ledger, ledger_path.read_bytes())
        record_path.write_text(original, encoding='utf-8')
        _tamper(record_path, 'duplicate')
        replay = _register(
            root, round_n=0, gate_id='G6', unit_id=TASK,
            reviewer='Code Reviewer')
        self.assertTrue(replay.get('error'), replay)
        self.assertIn('duplicate review receipt field path_window',
                      replay.get('error') or '')
        record_path.write_text(original, encoding='utf-8')

    def test_check30_window_ignores_record_line(self):
        root = self.root / 'check30-guard'
        root.mkdir()
        gov = _prepare_project(root)
        for round_n in range(8):
            _seed_review_event(gov, TASK, round_n, 'NEEDS_CHANGE', gate='G6')
        first = _append_path(
            root, n=1, path_trigger_review='REVIEW-' + TASK + '-R3')
        self.assertFalse(first.get('error'), first)
        record_path = gov / ('review-' + TASK + '-R7.md')
        record_path.write_text(review_record._review_file_text(
            TASK, 7, 'NEEDS_CHANGE', 'Code Reviewer', 'observation-7.md',
            DAY, 'pending', path_window={
                'line': 'task', 'state': 'ok', 'nc': 0, 'limit': 3,
                'switches': 0}), encoding='utf-8')
        violations = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])[0]
        self.assertTrue(
            [item for item in violations
             if item.get('rule') == 'V7'
             and ('R7' in item.get('reason', '')
                  or 'limit' in item.get('reason', '').lower())],
            violations)
