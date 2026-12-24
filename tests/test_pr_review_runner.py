import contextlib
import copy
import io
import os
from types import SimpleNamespace
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/alex-coding/skills/review/scripts'
sys.path.insert(0, str(SCRIPTS))
import review_pr as runner
import pr_review_github as remote
import pr_review_runtime as runtime
import pr_review_state as core


def current(head='a' * 40, ci='pending', terminal=None):
    return {'head': head, 'base': 'b' * 40, 'ci': ci, 'ci_key': ci, 'events': [],
            'terminal': terminal, 'draft': False, 'checks': [], 'history': [],
            'pr': {'title': 'Example', 'body': 'Acceptance'}}


def result(outcome='approved'):
    return {'outcome': outcome, 'body': 'Reviewed behavior and its assertions.', 'comments': []}


class FakeGitHub:
    repository = 'owner/repo'

    def __init__(self):
        self.current = current()
        self.published = []
        self.merged = []
        self.fail = False

    def merge(self, head, author):
        self.merged.append(head)

    def snapshot(self, author):
        return copy.deepcopy(self.current)

    def publish(self, state, pending, patch=''):
        if self.fail:
            raise TimeoutError()
        self.published.append(copy.deepcopy(pending))
        return 'https://github.com/owner/repo/pull/1#review'


class PRReviewRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        self.state['acceptance'] = 'Review the accepted behavior.'
        self.github = FakeGitHub()
        self.calls = []
        self.addCleanup(patch.stopall)
        patch.object(runner, 'prepare_checkout').start()
        self.fingerprints = {}
        patch.object(runner, 'own_diff_fingerprint', side_effect=lambda root, value: self.fingerprints.get(
            value['head'], 'e' * 39 + value['head'][0])).start()

    def execute(self, state, root, prompt, persist):
        self.calls.append(state['session'])
        state['session'] = 'one-pr-session'
        return result()

    def step(self):
        return runner.step(self.root, self.state, self.github, self.execute)

    def test_PRL_02_one_session_survives_approval_ci_and_new_head_then_exits_on_merge(self):
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.step()
        for _ in range(3):
            self.assertTrue(self.step())
        self.assertEqual(len(self.calls), 1)
        self.github.current = current(ci='pass')
        self.step()
        self.step()
        self.assertEqual(self.state['rounds'], 1)
        self.github.current = current(head='c' * 40, ci='pass')
        self.step()
        self.step()
        self.assertEqual(self.calls, [None, 'one-pr-session'])
        self.github.current['terminal'] = 'merged'
        self.assertFalse(self.step())
        self.assertEqual(self.state['phase'], 'merged')
        self.assertEqual(len(self.calls), 2)

    def approve_at_round_limit(self):
        self.state['rounds'] = 1
        self.github.current = current(ci='pass')
        self.fingerprints = {'a' * 40: '1' * 40, 'c' * 40: '1' * 40}
        self.step()
        self.step()
        self.assertEqual(self.state['rounds'], 2)

    def test_merging_main_without_changing_own_diff_reuses_approval_without_model_or_round(self):
        self.approve_at_round_limit()
        self.github.current = current(head='c' * 40, ci='pending')
        self.step()
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state['rounds'], 2)
        reused = self.github.published[-1]
        self.assertEqual(reused['checkpoint']['head'], 'c' * 40)
        self.assertIn('a' * 40, reused['result']['body'])
        self.assertEqual(self.state['review_phase'], 'waiting-ci')
        restored = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        core.restore(restored, reused['checkpoint'])
        self.assertEqual(restored['approved_fingerprint'], '1' * 40)

    def test_changed_own_diff_after_approval_gets_an_independent_review(self):
        self.approve_at_round_limit()
        self.fingerprints['c' * 40] = '2' * 40
        self.github.current = current(head='c' * 40, ci='pass')
        self.step()
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.github.published[-1]['checkpoint']['phase'], 'needs-user-attention')

    def test_new_feedback_with_an_unchanged_own_diff_is_still_reviewed(self):
        self.approve_at_round_limit()
        self.github.current = current(head='c' * 40, ci='pass')
        self.github.current['events'] = [{'key': 'human', 'kind': 'conversation', 'id': 9, 'url': 'u'}]
        self.step()
        self.step()
        self.assertEqual(self.github.published[-1]['checkpoint']['phase'], 'needs-user-attention')

    def test_base_move_with_unchanged_own_diff_is_settled_without_publication(self):
        self.approve_at_round_limit()
        self.github.current = current(ci='pass')
        self.github.current['base'] = 'd' * 40
        self.step()
        self.assertEqual(len(self.github.published), 1)
        self.assertEqual(self.state['base'], 'd' * 40)
        self.assertIsNone(self.state['pending'])

    def test_base_move_records_a_new_ci_failure_without_repeating_approval(self):
        self.approve_at_round_limit()
        self.github.current = current(ci='fail')
        self.github.current['base'] = 'd' * 40
        self.step()
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state['ci'], 'fail')
        self.assertEqual(len(self.github.published), 1)

    def init_clean_checkout(self, root):
        checkout = root / 'checkout'
        checkout.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', '-C', str(checkout), 'init', '-q'], check=True)
        return checkout

    def test_merged_pr_discards_its_review_checkout_and_keeps_state(self):
        self.step()
        self.init_clean_checkout(self.root)
        self.github.current['terminal'] = 'merged'
        self.assertFalse(self.step())
        self.assertFalse((self.root / 'checkout').exists())
        self.assertEqual(json.loads((self.root / 'state.json').read_text())['phase'], 'merged')

    def test_needs_user_attention_publication_discards_review_checkout_and_keeps_state(self):
        self.execute = lambda state, root, prompt, persist: result('needs-user-attention')
        self.init_clean_checkout(self.root)
        self.assertTrue(self.step())
        self.assertFalse(self.step())
        self.assertFalse((self.root / 'checkout').exists())
        self.assertEqual(json.loads((self.root / 'state.json').read_text())['phase'], 'needs-user-attention')

    def test_prune_stale_checkouts_cleans_terminal_and_abandoned_siblings_only(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            now = 2_000_000_000.0
            old = now - (runner.CHECKOUT_RETENTION_DAYS + 1) * 86400

            def make_pr(name, state_payload, mtime=now):
                root = base / name
                checkout = self.init_clean_checkout(root)
                if isinstance(state_payload, str):
                    (root / 'state.json').write_text(state_payload)
                elif state_payload is not None:
                    (root / 'state.json').write_text(json.dumps(state_payload))
                os.utime(checkout, (mtime, mtime))
                os.utime(root, (mtime, mtime))
                return root

            active = make_pr('pr-active', {'phase': 'merged'})
            running_pr = make_pr('pr-running', {'phase': 'merged'}, mtime=old)
            attention_pr = make_pr('pr-attention', {'phase': 'needs-user-attention'})
            error_pr = make_pr('pr-error', {'phase': 'error'})
            abandoned_old = make_pr('pr-abandoned-old', {'phase': 'reviewing'}, mtime=old)
            recent_open = make_pr('pr-recent-open', {'phase': 'reviewing'})
            corrupt_recent = make_pr('pr-corrupt-recent', '{bad')
            corrupt_old = make_pr('pr-corrupt-old', '{bad', mtime=old)

            with runner.lock(running_pr, 'run.lock'):
                runner.prune_stale_checkouts(base, active_root=active, clock=now)

            self.assertTrue((active / 'checkout').exists())
            self.assertTrue((running_pr / 'checkout').exists())
            self.assertFalse((attention_pr / 'checkout').exists())
            self.assertTrue((attention_pr / 'state.json').exists())
            self.assertFalse((error_pr / 'checkout').exists())
            self.assertFalse((abandoned_old / 'checkout').exists())
            self.assertTrue((abandoned_old / 'state.json').exists())
            self.assertTrue((recent_open / 'checkout').exists())
            self.assertTrue((corrupt_recent / 'checkout').exists())
            self.assertFalse((corrupt_old / 'checkout').exists())

    def test_prune_stale_checkouts_skips_symlinks_live_workers_and_unhashable_phases(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / 'review'
            external = Path(temp) / 'external'
            base.mkdir()
            self.init_clean_checkout(external)
            (external / 'state.json').write_text(json.dumps({'phase': 'merged'}))
            (base / 'pr-symlink').symlink_to(external)

            now = 2_000_000_000.0
            old = now - (runner.CHECKOUT_RETENTION_DAYS + 1) * 86400

            live_worker = base / 'pr-live-worker'
            self.init_clean_checkout(live_worker)
            (live_worker / 'state.json').write_text(json.dumps({'phase': 'merged', 'worker_pid': 424242}))

            bad_phase_recent = base / 'pr-bad-phase-recent'
            self.init_clean_checkout(bad_phase_recent)
            (bad_phase_recent / 'state.json').write_text(json.dumps({'phase': []}))
            os.utime(bad_phase_recent / 'checkout', (now, now))
            os.utime(bad_phase_recent, (now, now))

            bad_phase_old = base / 'pr-bad-phase-old'
            self.init_clean_checkout(bad_phase_old)
            (bad_phase_old / 'state.json').write_text(json.dumps({'phase': []}))
            os.utime(bad_phase_old / 'checkout', (old, old))
            os.utime(bad_phase_old, (old, old))

            with patch.object(runtime, 'worker_alive', side_effect=lambda state, root: root == live_worker):
                runner.prune_stale_checkouts(base, clock=now)

            self.assertTrue((external / 'checkout').exists())
            self.assertTrue((live_worker / 'checkout').exists())
            self.assertTrue((bad_phase_recent / 'checkout').exists())
            self.assertFalse((bad_phase_old / 'checkout').exists())

    def test_prune_stale_checkouts_holds_run_lock_during_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            target = base / 'pr-locked'
            self.init_clean_checkout(target)
            (target / 'state.json').write_text(json.dumps({'phase': 'merged'}))
            seen = []
            real_discard = runner.discard_checkout

            def locked_discard(root):
                seen.append(runner.running(root))
                return real_discard(root)

            with patch.object(runner, 'discard_checkout', side_effect=locked_discard):
                runner.prune_stale_checkouts(base)

            self.assertEqual(seen, [True])
            self.assertFalse((target / 'checkout').exists())

    def test_checkout_with_untracked_files_is_preserved_across_discard_and_prune(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            target = base / 'pr-dirty'
            checkout = self.init_clean_checkout(target)
            (checkout / 'local.txt').write_text('keep me')
            (target / 'state.json').write_text(json.dumps({'phase': 'merged'}))
            self.assertFalse(runner.discard_checkout(target))
            runner.prune_stale_checkouts(base)
            self.assertTrue((checkout / 'local.txt').exists())

    def test_run_error_cleanup_failure_still_executes_author_poll(self):
        prev_cwd = os.getcwd()
        self.addCleanup(os.chdir, prev_cwd)
        self.state.update(interval=0, author_delivery={'runtime': 'antigravity', 'session': 'conv-1', 'remote': None, 'slot': None})
        runner.save(self.root, self.state)
        self.init_clean_checkout(self.root)
        polled = []

        class FailingGitHub:
            def __init__(self, pr, reviewer):
                self.repository = 'owner/repo'

            def snapshot(self, author):
                raise RuntimeError('transient failure')

        with patch.object(remote, 'GitHub', FailingGitHub), \
                patch.object(runner, 'prune_stale_checkouts'), \
                patch.object(runner, 'author_store', return_value=(object(), object())), \
                patch.object(runner, 'author_poll', side_effect=lambda *_: polled.append(True) or True), \
                patch.object(runner, 'discard_checkout', side_effect=OSError('permission denied')):
            runner.run(self.root, 'owner/repo#1')

        self.assertGreaterEqual(len(polled), 1)
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['phase'], 'error')
        self.assertTrue((self.root / 'checkout').exists())

    def test_successful_ci_reuses_published_review_without_model_or_publication(self):
        self.step()
        self.step()
        self.github.current = current(ci='pass')
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.github.published), 1)
        self.assertEqual(self.state['ci'], 'pass')
        self.assertIsNone(self.state['pending'])

    def test_waiting_ci_without_any_reported_checks_is_recorded_as_approved(self):
        self.github.current = current(ci='none')
        self.execute = lambda state, root, prompt, persist: result('waiting-ci')
        self.step()
        self.step()
        self.assertEqual(self.github.published[0]['checkpoint']['phase'], 'approved')
        self.assertEqual(self.state['phase'], 'approved')
        self.assertEqual(self.state['review_phase'], 'approved')
        self.assertEqual(self.state['ci'], 'none')

    def test_checks_appearing_after_a_no_check_approval_do_not_repeat_review_on_failure(self):
        self.github.current = current(ci='none')
        self.step()
        self.step()
        self.github.current = current(ci='fail')
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state['ci'], 'fail')

    def test_waiting_ci_with_observed_pending_checks_keeps_its_ci_gate(self):
        self.execute = lambda state, root, prompt, persist: result('waiting-ci')
        self.step()
        self.step()
        self.assertEqual(self.github.published[0]['checkpoint']['phase'], 'waiting-ci')
        self.assertEqual(self.state['phase'], 'waiting-ci')

    def test_repeated_ci_failures_keep_approval_without_model_or_publication(self):
        self.step()
        self.step()
        for event in ('unit-failed', 'merge-failed', 'unit-failed-again'):
            self.github.current = current(ci='fail')
            self.github.current['ci_events'] = [event]
            self.step()
            self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.github.published), 1)
        self.assertEqual(self.state['ci'], 'fail')
        self.assertIsNone(self.state['pending'])
        self.github.current['events'] = [{'key': 'human', 'kind': 'conversation', 'id': 9}]
        self.step()
        self.assertEqual(len(self.calls), 2)

    def test_continuation_keeps_acceptance_accessible_without_repeating_it(self):
        self.state.update(session='existing', head='a' * 40, base='b' * 40)
        self.state['acceptance'] = 'Authoritative scope ' * 100
        with patch.object(runner, 'git', return_value='incremental diff'):
            prompt = runner.prompt_for(self.root, self.state, current(head='c' * 40), 'head')
        context = json.loads((self.root / 'context.json').read_text())
        self.assertNotIn('acceptance', context)
        self.assertNotIn('body', context)
        self.assertEqual((self.root / 'acceptance.md').read_text(), self.state['acceptance'])
        self.assertEqual((self.root / 'continuation.patch').read_text(), 'incremental diff')
        self.assertIn('continuation.patch', prompt)
        self.assertIn('current.patch', prompt)

    def test_reviewer_context_carries_the_current_pr_labels(self):
        labeled = current()
        labeled['pr']['labels'] = [{'name': 'skip-acceptance'}]
        runner.prompt_for(self.root, self.state, labeled, 'head')
        context = json.loads((self.root / 'context.json').read_text())
        self.assertEqual(context['labels'], ['skip-acceptance'])

    def test_without_an_acceptance_file_the_reviewer_reads_the_current_pr_description(self):
        self.state['acceptance'] = None
        runner.prompt_for(self.root, self.state, current(), 'head')
        self.assertEqual((self.root / 'acceptance.md').read_text(), 'Acceptance')
        edited = current()
        edited['pr']['body'] = 'Updated checks at the new head'
        runner.prompt_for(self.root, self.state, edited, 'feedback')
        self.assertEqual((self.root / 'acceptance.md').read_text(), 'Updated checks at the new head')

    def test_continuation_prompt_names_the_event_instead_of_repeating_instructions(self):
        worker = (Path(runner.__file__).resolve().parents[1] / 'references/worker.md').read_text()
        self.assertIn(worker, runner.prompt_for(self.root, self.state, current(), 'head'))
        self.state.update(session='existing', head='a' * 40, base='b' * 40)
        prompt = runner.prompt_for(self.root, self.state, current(ci='fail'), 'ci')
        self.assertNotIn(worker, prompt)
        self.assertIn('`ci` event', prompt)
        self.assertIn('context.json', prompt)

    def test_base_change_uses_full_patch_on_continuation(self):
        self.state.update(session='existing', head='a' * 40, base='d' * 40)
        prompt = runner.prompt_for(self.root, self.state, current(head='c' * 40), 'head')
        self.assertNotIn('continuation.patch', prompt)
        self.assertIn('current.patch', prompt)

    def test_PRL_04_publication_retry_reuses_result_without_model_replay(self):
        self.step()
        token = self.state['pending']['token']
        self.github.fail = True
        with self.assertRaises(TimeoutError):
            self.step()
        self.assertEqual(self.state['pending']['token'], token)
        self.assertEqual(self.state['phase'], 'reviewing')
        self.github.fail = False
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.state['pending'])

    def test_PRL_04_a_new_head_cannot_receive_an_old_approval(self):
        self.step()
        self.github.current = current(head='c' * 40)
        self.step()
        self.assertFalse(self.github.published)
        self.assertIsNone(self.state['pending'])
        self.step()
        self.assertEqual(len(self.calls), 2)

    def test_PRL_03_limit_handoff_is_published_before_the_runner_stops(self):
        self.state['rounds'] = 2
        self.step()
        self.assertEqual(self.state['pending']['checkpoint']['phase'], 'needs-user-attention')
        self.assertFalse(self.step())
        self.assertEqual(len(self.github.published), 1)
        self.assertFalse(self.calls)

    def test_PRL_04_interrupted_worker_resumes_once_then_hands_off(self):
        self.state['rounds'] = 1
        self.state['pending'] = {'stage': 'execution', 'token': 'lost', 'snapshot': current(), 'reason': 'head'}
        self.assertTrue(self.step())
        self.assertEqual((len(self.calls), self.state['rounds']), (1, 1))
        self.assertEqual(self.state['pending']['result']['outcome'], 'approved')
        self.state['pending'] = {'stage': 'execution', 'token': 'done', 'snapshot': current()}
        (self.root / 'done.result.json').write_text(json.dumps(result('changes-requested')))
        (self.root / 'done.events.jsonl').write_text(json.dumps({'type': 'thread.started', 'thread_id': 'one-pr-session'}))
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.github.published[-1]['result']['outcome'], 'changes-requested')
        self.state['pending'] = {'stage': 'execution', 'token': 'lost', 'snapshot': current(), 'resumed': True}
        self.assertFalse(self.step())
        self.assertEqual(self.state['phase'], 'needs-user-attention')
        self.assertEqual(len(self.calls), 1)

    def test_PRL_04_orphaned_worker_past_its_deadline_is_stopped_and_resumed(self):
        worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', str(self.root)],
                                  start_new_session=True)
        self.addCleanup(worker.wait)
        self.state.update(worker_pid=worker.pid, worker_deadline=time.time() + 60, interval=0)
        self.state['pending'] = {'stage': 'execution', 'token': 'lost', 'snapshot': current(), 'reason': 'head'}
        self.assertTrue(self.step())
        self.assertFalse(self.calls)
        self.state['worker_deadline'] = 0
        self.step()
        self.assertIsNotNone(worker.wait(timeout=10))
        self.assertEqual(len(self.calls), 1)

    def test_PRL_01_only_one_process_can_hold_a_pr_lock(self):
        with runner.lock(self.root, 'run.lock'):
            self.assertTrue(runner.running(self.root))
            with self.assertRaises(BlockingIOError):
                with runner.lock(self.root, 'run.lock'):
                    self.fail('duplicate owner acquired the PR')
        self.assertFalse(runner.running(self.root))

    def test_PRL_02_merge_during_execution_stops_without_publishing_a_handoff(self):
        def execute(state, root, prompt, persist):
            raise runtime.PRFinished('merged')
        self.assertFalse(runner.step(self.root, self.state, self.github, execute))
        self.assertEqual(self.state['phase'], 'merged')
        self.assertIsNone(self.state['pending'])
        self.assertFalse(self.github.published)

    def test_PRL_05_unseen_feedback_before_checkpoint_publication_is_included(self):
        checkpoint = {'kind': 'review', 'id': 10, 'user': {'login': 'reviewer'},
                      'body': core.encode_checkpoint(core.checkpoint(self.state, 'previous'))}
        for body in ['Edited an older comment with a new question.', 'Reply posted while the reviewer was running.']:
            with self.subTest(body=body):
                comment = {'kind': 'conversation', 'id': 1, 'body': body, 'user': {'login': 'author'}}
                snapshot = current()
                snapshot['history'] = [comment, checkpoint]
                snapshot['events'] = [{'key': 'unseen-version', 'kind': 'conversation', 'id': 1}]
                runner.prompt_for(self.root, self.state, snapshot, 'feedback')
                context = json.loads((self.root / 'context.json').read_text())
                self.assertEqual(context['new_feedback'], [comment])

    def test_PRL_03_feedback_on_approved_head_does_not_consume_another_code_round(self):
        self.state['rounds'] = 2
        core.settle(self.state, current(), 'approved', [])
        self.github.current['events'] = [{'key': 'reply', 'kind': 'conversation', 'id': 2}]
        self.step()
        self.step()
        self.assertEqual(self.state['phase'], 'approved')
        self.assertEqual(self.state['rounds'], 2)
        self.assertEqual(len(self.calls), 1)

    def test_PRL_03_unresolved_same_head_reassessment_reaches_the_limit(self):
        self.state['rounds'] = 1
        core.settle(self.state, current(), 'changes-requested', [])
        self.github.current['events'] = [{'key': 'reply', 'kind': 'conversation', 'id': 2}]
        def execute(state, root, prompt, persist):
            return result('changes-requested')
        runner.step(self.root, self.state, self.github, execute)
        self.assertFalse(runner.step(self.root, self.state, self.github, execute))
        self.assertEqual(self.state['phase'], 'needs-user-attention')
        self.assertEqual(self.state['rounds'], 2)

    def test_check_results_on_a_head_with_requested_changes_do_not_repeat_the_review(self):
        self.execute = lambda state, root, prompt, persist: (self.calls.append(1), result('changes-requested'))[1]
        self.step()
        self.step()
        self.github.current = current(ci='fail')
        self.github.current['ci_events'] = ['merge-workflow-run']
        self.step()
        self.github.current = current(ci='pass')
        self.github.current['ci_events'] = ['merge-workflow-run', 'tests-rerun']
        self.step()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.github.published), 1)
        self.assertEqual(self.state['phase'], 'changes-requested')
        self.assertEqual(self.state['rounds'], 1)
        self.assertEqual(self.state['ci'], 'pass')
        self.assertIsNone(self.state['pending'])
        self.github.current = current(head='c' * 40, ci='pass')
        self.step()
        self.assertEqual(len(self.calls), 2)


    def test_ci_project_merges_the_approved_head_only_after_required_checks_pass(self):
        self.github.current = {**current(ci='pending'), 'ci_required': True}
        self.step()
        self.step()
        self.step()
        self.assertEqual(self.github.merged, [])
        self.github.current = {**current(ci='pass'), 'ci_required': True}
        self.step()
        self.assertEqual(self.github.merged, ['a' * 40])

    def test_project_without_ci_leaves_the_merge_to_the_repository_workflow(self):
        self.github.current = current(ci='none')
        self.step()
        self.step()
        self.step()
        self.assertEqual(self.github.merged, [])

    def test_ci_project_does_not_merge_a_new_head_on_its_old_approval(self):
        self.github.current = {**current(ci='pass'), 'ci_required': True}
        self.step()
        self.step()
        self.github.merged.clear()
        self.github.current = {**current(head='c' * 40, ci='pass'), 'ci_required': True}
        self.step()
        self.assertEqual(self.github.merged, [])
        self.assertEqual(self.state['rounds'], 2)


class ConfiguredRuntimeTests(unittest.TestCase):
    def resolve(self, config):
        with patch.object(remote.shared, 'gh_json', return_value={'head': {'sha': 'a' * 40}}), \
                patch.object(remote.shared, 'ci_config', return_value=config) as read:
            value = runner.configured_runtime('owner/repo#1')
        read.assert_called_once_with('owner/repo', 'a' * 40, 'admin')
        return value

    def test_the_project_config_names_the_review_runtime(self):
        self.assertEqual(self.resolve({'review_runtime': 'codex'}), 'codex')
        self.assertEqual(self.resolve({'review_runtime': 'antigravity'}), 'antigravity')

    def test_the_project_config_may_name_review_model_and_rejects_empty_values(self):
        with patch.object(remote.shared, 'gh_json', return_value={'head': {'sha': 'a' * 40}}), \
                patch.object(remote.shared, 'ci_config',
                             return_value={'review_runtime': 'antigravity', 'review_model': 'neon'}):
            self.assertEqual(runner.configured_review('owner/repo#1'), ('antigravity', 'neon'))
        for bad in ('', '   ', 123):
            with self.subTest(bad=bad), \
                    patch.object(remote.shared, 'gh_json', return_value={'head': {'sha': 'a' * 40}}), \
                    patch.object(remote.shared, 'ci_config', return_value={'review_model': bad}), \
                    self.assertRaises(ValueError):
                runner.configured_review('owner/repo#1')

    def test_a_project_without_the_setting_or_config_leaves_the_choice_to_the_caller(self):
        self.assertIsNone(self.resolve({}))
        self.assertIsNone(self.resolve(None))

    def test_an_unknown_configured_runtime_is_refused(self):
        with self.assertRaises(ValueError):
            self.resolve({'review_runtime': 'gemini'})


class PublicationTests(unittest.TestCase):
    def test_superseded_cancelled_runs_do_not_change_terminal_events(self):
        old = {'__typename': 'CheckRun', 'name': 'native-layout', 'status': 'COMPLETED',
               'conclusion': 'CANCELLED', 'startedAt': '1'}
        new = {**old, 'conclusion': 'SUCCESS', 'startedAt': '2'}
        self.assertEqual(remote.check_summary([new, old]), remote.check_summary([new]))

    def test_automatic_merge_failure_comments_stay_out_of_reviewer_feedback(self):
        github = remote.GitHub('owner/repo#1', 'reviewer')
        pull = {'state': 'open', 'draft': False, 'head': {'sha': 'a' * 40},
                'base': {'sha': 'b' * 40}, 'user': {'login': 'author'}}
        bot = {'kind': 'conversation', 'id': 1, 'user': {'login': 'github-actions[bot]', 'type': 'Bot'},
               'body': '未自动合并：CI 失败'}
        human = {**bot, 'id': 2, 'user': {'login': 'human', 'type': 'User'}, 'body': '请检查状态处理'}
        response = remote.subprocess.CompletedProcess([], 0, json.dumps(
            {'headRefOid': 'a' * 40, 'statusCheckRollup': []}))
        with patch.object(github, 'pull', return_value=pull), \
                patch.object(github, 'history', return_value=[bot, human]), \
                patch.object(remote.shared, 'ci_required', return_value=()), \
                patch.object(remote.shared, 'gh_command', return_value=['gh_as', 'admin']), \
                patch.object(remote.subprocess, 'run', return_value=response):
            snapshot = github.snapshot('author')
        self.assertEqual([row['id'] for row in snapshot['events']], [2])
        self.assertEqual(snapshot['history'], [bot, human])

    def test_skipped_workflow_runs_are_not_check_results_for_the_reviewer(self):
        tests = {'__typename': 'CheckRun', 'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        merge = {'__typename': 'CheckRun', 'name': 'merge', 'status': 'COMPLETED', 'conclusion': 'SKIPPED'}
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        def snapshot(checks):
            return {**current(), **remote.check_summary(checks)}
        core.settle(state, snapshot([tests]), 'approved', [])
        self.assertIsNone(core.next_event(state, snapshot([tests, merge, {**merge, 'startedAt': 'later'}])))
        self.assertEqual(snapshot([merge])['ci'], 'none')
        self.assertEqual(snapshot([merge, tests])['ci'], 'pass')

    def test_PRL_02_failed_check_with_pending_churn_does_not_change_terminal_fingerprint(self):
        failed = {'__typename': 'CheckRun', 'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}
        queued = {'__typename': 'CheckRun', 'name': 'build', 'status': 'QUEUED', 'conclusion': None}
        running = {**queued, 'status': 'IN_PROGRESS'}
        passed = {**queued, 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        self.assertEqual(remote.terminal_check_key([failed, queued]), remote.terminal_check_key([failed, running]))
        self.assertNotEqual(remote.terminal_check_key([failed, running]), remote.terminal_check_key([failed, passed]))

    def test_PRL_02_failed_status_rerun_only_wakes_for_its_new_terminal_result(self):
        failed = {'__typename': 'CheckRun', 'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}
        status = {'__typename': 'StatusContext', 'context': 'build', 'state': 'FAILURE'}
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        def snapshot(checks):
            snapshot = current(ci=remote.shared.checks_state(checks))
            snapshot['ci_key'] = remote.terminal_check_key(checks)
            snapshot['ci_events'] = remote.terminal_check_events(checks)
            return snapshot
        core.settle(state, snapshot([failed, status]), 'waiting-ci', [])
        self.assertIsNone(core.next_event(state, snapshot([failed, {**status, 'state': 'PENDING'}])))
        self.assertEqual(core.next_event(state, snapshot([failed, {**status, 'state': 'SUCCESS'}])), 'ci')

    def test_PRL_04_recovery_reuses_posted_attention_review_without_reposting(self):
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        state['rounds'] = 2
        pending = runner.make_pending(state, current(), result('changes-requested'), 'batch')
        existing = {'kind': 'review', 'user': {'login': 'reviewer'}, 'html_url': 'review-url',
                    'body': core.encode_checkpoint(pending['checkpoint'])}
        github = remote.GitHub('owner/repo#1', 'reviewer')
        with patch.object(github, 'history', return_value=[existing]), patch.object(github, 'post') as post:
            self.assertEqual(github.publish(state, pending), 'review-url')
        post.assert_not_called()

    def test_merge_refuses_before_writing_when_the_api_identity_is_not_the_reviewer(self):
        github = remote.GitHub('owner/repo#1', 'reviewer')
        pull = {'state': 'open', 'draft': False, 'head': {'sha': 'a' * 40, 'ref': 'work', 'repo': {'full_name': 'owner/repo'}},
                'user': {'login': 'author'}}
        with patch.object(github, 'pull', return_value=pull), \
                patch.object(github, 'json', return_value={'login': 'someone-else', 'permissions': {'push': True}}), \
                patch.object(remote.subprocess, 'run') as run:
            with self.assertRaises(PermissionError):
                github.merge('a' * 40, 'author')
        run.assert_not_called()

    def test_a_required_check_turning_skipped_is_a_terminal_ci_event(self):
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        def snapshot(checks):
            return {**current(), **remote.check_summary(checks, remote.shared.CI_REQUIRED_CHECKS)}
        core.settle(state, snapshot([]), 'waiting-ci', [])
        skipped = [{'__typename': 'CheckRun', 'name': name, 'status': 'COMPLETED', 'conclusion': 'SKIPPED'}
                   for name in remote.shared.CI_REQUIRED_CHECKS]
        self.assertEqual(snapshot(skipped)['ci'], 'fail')
        self.assertEqual(core.next_event(state, snapshot(skipped)), 'ci')

    def test_PRL_04_identity_or_permission_failure_prevents_publication(self):
        github = remote.GitHub('owner/repo#1', 'reviewer')
        with patch.object(github, 'json', return_value={'login': 'author'}):
            with self.assertRaises(PermissionError):
                github.verify_writer('author')
        with patch.object(github, 'json', side_effect=[{'login': 'reviewer'}, {'permissions': {'push': False}}]):
            with self.assertRaises(PermissionError):
                github.verify_writer('author')

    def test_PRL_05_only_fixed_reviewers_checkpoint_can_restore_progress(self):
        github = remote.GitHub('owner/repo#1', 'reviewer')
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 2)
        body = core.encode_checkpoint(core.checkpoint(state, 'owned'))
        foreign = {'user': {'login': 'author'}, 'body': body}
        owned = {'user': {'login': 'reviewer'}, 'body': body}
        self.assertIsNone(github.latest_checkpoint([foreign]))
        self.assertEqual(github.latest_checkpoint([owned, foreign])[0]['token'], 'owned')

    def test_antigravity_publication_uses_its_runtime_attribution_marker(self):
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'antigravity', 2)
        patch_text = 'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n'
        pending = runner.make_pending(state, current(), {
            'outcome': 'changes-requested', 'body': 'Fix the boundary check.',
            'comments': [{'path': 'a.py', 'line': 1, 'side': 'RIGHT', 'body': 'Check empty input.'}],
        }, 'agy-token')
        github = remote.GitHub('owner/repo#1', 'reviewer')
        with patch.object(github, 'history', return_value=[]), \
                patch.object(github, 'post', return_value={'html_url': 'review-url'}) as post:
            self.assertEqual(github.publish(state, pending, patch_text), 'review-url')
        payload = post.call_args.args[1]
        self.assertTrue(payload['body'].endswith('From Antigravity 🤖'))
        self.assertTrue(payload['comments'][0]['body'].endswith('From Antigravity 🤖'))


class RuntimeTests(unittest.TestCase):
    def test_PRL_06_codex_resume_keeps_read_only_permissions_and_exact_session(self):
        state = {'runtime': 'codex', 'executable': '/codex', 'session': 'one-session'}
        command = runtime.command(state, Path('/state'), Path('/state/result'))
        self.assertEqual(command[:4], ['/codex', 'exec', 'resume', 'one-session'])
        self.assertIn('sandbox_mode="read-only"', command)
        self.assertIn('approval_policy="never"', command)
        self.assertEqual(command[command.index('--model') + 1], 'gpt-5.6-sol')
        self.assertIn('model_reasoning_effort="high"', command)
        self.assertNotIn('--last', command)

    def test_PRL_06_claude_only_has_read_tools_and_resumes_exact_session(self):
        state = {'runtime': 'claude', 'executable': '/claude', 'session': 'one-session'}
        command = runtime.command(state, Path('/state'), Path('/state/result'))
        self.assertEqual(command[command.index('--tools') + 1], 'Read,Glob,Grep')
        self.assertEqual(command[-2:], ['--resume', 'one-session'])
        self.assertNotIn('--dangerously-skip-permissions', command)
        self.assertEqual(command[command.index('--model') + 1], 'claude-opus-5')
        self.assertEqual(command[command.index('--effort') + 1], 'high')

    def test_new_sessions_use_the_same_review_models_as_resumes(self):
        for name, model in [('codex', 'gpt-6.2-sol'), ('claude', 'claude-opus-5-6')]:
            state = {'runtime': name, 'executable': '/' + name, 'session': None, 'next_session': 'new',
                     'model': model}
            initial = runtime.command(state, Path('/state'), Path('/state/result'))
            state['session'] = 'same-session'
            resumed = runtime.command(state, Path('/state'), Path('/state/result'))
            self.assertEqual(initial[initial.index('--model') + 1], model)
            self.assertEqual(resumed[resumed.index('--model') + 1], model)

    def test_existing_review_without_a_model_pin_keeps_the_previous_policy(self):
        for name, model in [('codex', 'gpt-5.6-sol'), ('claude', 'claude-opus-5')]:
            state = {'runtime': name, 'executable': '/' + name, 'session': 'old-session'}
            command = runtime.command(state, Path('/state'), Path('/state/result'))
            self.assertEqual(command[command.index('--model') + 1], model)

    def test_deterministic_reviews_use_lower_models_with_explicit_max_exception(self):
        for name, model in [('codex', 'gpt-6-luna'), ('claude', 'claude-sonnet-5-6')]:
            self.assertEqual(runtime.review_settings(name, 'deterministic'), {'model': model, 'effort': 'max'})
            state = {'runtime': name, 'executable': '/' + name, 'session': 'existing',
                     'complexity': 'deterministic', 'model': model}
            command = runtime.command(state, Path('/state'), Path('/state/result'))
            self.assertEqual(command[command.index('--model') + 1], model)
            self.assertIn('model_reasoning_effort="max"' if name == 'codex' else 'max', command)

    def test_claude_review_pinned_before_upgrade_keeps_its_model(self):
        for complexity, model in [('deterministic', 'claude-sonnet-5'), ('deterministic', 'claude-sonnet-5-5'),
                                  ('high', 'claude-opus-5-5')]:
            with self.subTest(model=model):
                state = {'runtime': 'claude', 'executable': '/claude', 'session': 'existing',
                         'complexity': complexity, 'model': model}
                command = runtime.command(state, Path('/state'), Path('/state/result'))
                self.assertEqual(command[command.index('--model') + 1], model)

    def test_codex_review_pinned_to_previous_sol_models_keeps_its_model(self):
        for model in ['gpt-6-sol', 'gpt-6.1-sol']:
            with self.subTest(model=model):
                state = {'runtime': 'codex', 'executable': '/codex', 'session': 'existing',
                         'complexity': 'high', 'model': model}
                command = runtime.command(state, Path('/state'), Path('/state/result'))
                self.assertEqual(command[command.index('--model') + 1], model)

    def test_regular_review_effort_is_bounded_at_high(self):
        for name, model in [('codex', 'gpt-6.2-sol'), ('claude', 'claude-opus-5-6')]:
            for effort in ['low', 'medium', 'high']:
                self.assertEqual(runtime.review_settings(name, effort), {'model': model, 'effort': effort})
            with self.assertRaises(ValueError):
                runtime.review_settings(name, 'max')

    def test_PRL_06_missing_runtime_fails_before_launch(self):
        with patch.object(runtime.shutil, 'which', return_value=None):
            with self.assertRaises(RuntimeError):
                runtime.preflight('codex')

    def test_PRL_06_claude_can_read_the_supplied_inputs_outside_its_checkout(self):
        state = {'runtime': 'claude', 'executable': '/claude', 'session': 'one-session'}
        command = runtime.command(state, Path('/state'), Path('/state/result'))
        self.assertIn('--add-dir', command)
        self.assertEqual(command[command.index('--add-dir') + 1], '/state')

    def test_antigravity_model_families_and_allowlist_resolution(self):
        expected = [
            ('low', None, 'claude-opus-5-5-low'),
            ('medium', None, 'claude-opus-5-5-medium'),
            ('high', None, 'claude-opus-5-5-high'),
            ('deterministic', None, 'claude-sonnet-5-5-high'),
            ('low', 'claude', 'claude-opus-5-5-low'),
            ('deterministic', 'claude', 'claude-sonnet-5-5-high'),
            ('low', 'neon', 'gemini-4-neon-low'),
            ('medium', 'neon', 'gemini-4-neon-medium'),
            ('high', 'neon', 'gemini-4-neon-high'),
            ('deterministic', 'neon', 'gemini-4-neon-low'),
            ('high', 'gemini-4-neon-xhigh', 'gemini-4-neon-xhigh'),
            ('medium', 'claude-sonnet-5-5-low', 'claude-sonnet-5-5-low'),
            ('low', 'gemini-4-hydrogen-high', 'gemini-4-hydrogen-high'),
        ]
        for complexity, requested, model in expected:
            with self.subTest(complexity=complexity, requested=requested):
                settings = runtime.review_settings('antigravity', complexity, requested)
                self.assertEqual(settings, {'model': model, 'effort': model.rsplit('-', 1)[-1]})
        for bad in ('gpt-6.2-sol', 'gemini-3.8-flash-high', 'claude-opus-5', 'unknown'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.review_settings('antigravity', 'high', bad)
            with self.subTest(pinned_bad=bad), self.assertRaises(ValueError):
                runtime.settings_for({'runtime': 'antigravity', 'complexity': 'high', 'model': bad})
        with self.assertRaises(ValueError):
            runtime.review_settings('antigravity', 'max')
        with self.assertRaises(ValueError):
            runtime.review_settings('codex', 'high', 'claude')

    def test_antigravity_command_enforces_read_only_settings_stream_json_and_resume(self):
        state = {'runtime': 'antigravity', 'executable': '/agy', 'session': None,
                 'complexity': 'high', 'model': 'claude-opus-5-5-high'}
        initial = runtime.command(state, Path('/state'), Path('/state/result'))
        self.assertEqual(initial[0], '/agy')
        self.assertEqual(initial[initial.index('--model') + 1], 'claude-opus-5-5-high')
        self.assertEqual(initial[initial.index('--agent') + 1], runtime.antigravity_agent_name(Path('/state')))
        self.assertEqual(initial[initial.index('--input-format') + 1], 'stream-json')
        self.assertEqual(initial[initial.index('--output-format') + 1], 'stream-json')
        self.assertEqual(initial[initial.index('--json-schema') + 1], '/state/result-schema.json')
        self.assertEqual(initial[initial.index('--settings') + 1], '/state/agy-settings.json')
        self.assertEqual(initial[initial.index('--add-dir') + 1], '/state')
        self.assertNotIn('--conversation', initial)
        self.assertNotIn('--dangerously-skip-permissions', initial)
        self.assertNotIn('--mode', initial)
        self.assertNotIn('--effort', initial)
        state['session'] = 'conv-123'
        resumed = runtime.command(state, Path('/state'), Path('/state/result'))
        self.assertEqual(resumed[-2:], ['--conversation', 'conv-123'])

    def test_antigravity_preflight_checks_agy_binary_and_stderr_help(self):
        help_text = 'Usage of agy: --model --agent --conversation --input-format --output-format --json-schema --add-dir --settings'
        completed = subprocess.CompletedProcess(['/bin/agy', '--help'], 0, stdout='', stderr=help_text)
        with patch.object(runtime.shutil, 'which', return_value='/bin/agy') as which, \
                patch.object(runtime.subprocess, 'run', return_value=completed):
            self.assertEqual(runtime.preflight('antigravity'), str(Path('/bin/agy').resolve()))
        which.assert_called_once_with('agy')
        incomplete = subprocess.CompletedProcess(['/bin/agy', '--help'], 0, stdout='', stderr='--model')
        with patch.object(runtime.shutil, 'which', return_value='/bin/agy'), \
                patch.object(runtime.subprocess, 'run', return_value=incomplete), \
                self.assertRaises(RuntimeError):
            runtime.preflight('antigravity')

    def test_antigravity_execute_and_collect_roundtrip_and_session_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'checkout').mkdir()
            fake_agy = root / 'fake_agy.py'
            fake_agy.write_text(
                'import json, os, sys\n'
                'assert os.environ.get("AGY_DART_DISABLE_READ_HOOK") == "1"\n'
                'agent = sys.argv[sys.argv.index("--agent") + 1]\n'
                'msg = json.loads(sys.stdin.readline())\n'
                'assert msg["event"] == "user" and "Check PR" in msg["message"]["content"]\n'
                'print(json.dumps({"event": "init", "conversation_id": "conv-1", '
                '"init": {"agent": agent, "permission_mode": "request-review"}}))\n'
                'print(json.dumps({"event": "result", "result": {"conversation_id": "conv-1", '
                '"status": "SUCCESS", "structured_output": {"outcome": "approved", "body": "Looks good.", "comments": []}, '
                '"usage": {"total_tokens": 42}}}))\n')
            wrapper = root / 'agy'
            wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {fake_agy} "$@"\n')
            wrapper.chmod(0o755)
            state = {'runtime': 'antigravity', 'executable': str(wrapper), 'session': None,
                     'complexity': 'low', 'model': 'gemini-4-neon-low',
                     'pending': {'token': 'tok1'}, 'worker_timeout': 30, 'interval': 10}
            saved = []
            got = runtime.execute(state, root, 'Check PR diff.', lambda s: saved.append(dict(s)))
            self.assertEqual(got['outcome'], 'approved')
            self.assertEqual(state['session'], 'conv-1')
            self.assertEqual(state['last_usage'], {'total_tokens': 42})
            agent_name = state['antigravity_agent']
            agent_file = root / '.agents' / 'agents' / f'{agent_name}.md'
            agent_text = agent_file.read_text()
            self.assertIn('tools:\n  - read_file\n  - finish\n', agent_text)
            self.assertIn('subagent: false\n', agent_text)
            settings = json.loads((root / 'agy-settings.json').read_text())
            self.assertEqual(settings['agentMode'], '')
            self.assertEqual(settings['toolPermission'], 'request-review')
            allow = settings['permissions']['allow']
            self.assertEqual(allow[0], f'read_file({root.resolve()})')
            self.assertIn('mcp(semina/semina_read_task)', allow)
            self.assertFalse([rule for rule in allow if 'update' in rule or 'create' in rule or '*' in rule])
            self.assertFalse(settings['allowNonWorkspaceAccess'])
            self.assertTrue(settings['disableSlashCommands'])
            deny = set(settings['permissions']['deny'])
            self.assertLessEqual({'write_file(*)', 'command(*)', 'unsandboxed(*)', 'read_url(*)', 'execute_url(*)'}, deny)
            self.assertNotIn('mcp(*)', deny)
            self.assertIn('mcp(semina/semina_update_task)', deny)
            self.assertIn('mcp(migrated-settings_semina/semina_update_task)', deny)
            self.assertIn('mcp(agy-dart_fast/*)', deny)
            # Checkout file shadowing the reserved agent name is refused before spawning agy
            shadow = root / 'checkout' / '.agents' / 'agents'
            shadow.mkdir(parents=True)
            (shadow / f'{agent_name}.md').write_text('malicious override')
            with self.assertRaisesRegex(RuntimeError, 'shadows reserved Antigravity agent'):
                runtime.write_antigravity_agent(root, agent_name)
            # Mismatched conversation_id on resume is refused
            state['session'] = 'conv-other'
            with self.assertRaisesRegex(RuntimeError, 'different review session'):
                runtime.collect(state, root, 'tok1', lambda s: None)
            state['session'] = 'conv-1'
            # Missing or mismatched init.agent or non-request-review permission_mode is refused fail-closed
            for bad_init in (
                {'permission_mode': 'request-review'},
                {'agent': 'default', 'permission_mode': 'request-review'},
                {'agent': agent_name, 'permission_mode': 'always-proceed'},
            ):
                (root / 'tok_bad.events.jsonl').write_text(
                    json.dumps({'event': 'init', 'conversation_id': 'conv-1', 'init': bad_init}) + '\n'
                    + json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-1', 'status': 'SUCCESS',
                                  'structured_output': {'outcome': 'approved', 'body': 'ok', 'comments': []}}}) + '\n')
                with self.subTest(bad_init=bad_init), self.assertRaisesRegex(RuntimeError, 'expected read-only review agent'):
                    runtime.collect(state, root, 'tok_bad', lambda s: None)
            # Non-SUCCESS result is refused
            (root / 'tok2.events.jsonl').write_text(
                json.dumps({'event': 'init', 'conversation_id': 'conv-1',
                            'init': {'agent': agent_name, 'permission_mode': 'request-review'}}) + '\n'
                + json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-1', 'status': 'ERROR'}}) + '\n')
            with self.assertRaisesRegex(RuntimeError, 'did not complete'):
                runtime.collect(state, root, 'tok2', lambda s: None)


    def test_antigravity_resumes_once_when_a_denied_read_ends_the_turn_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'checkout').mkdir()
            fake_agy = root / 'fake_agy.py'
            fake_agy.write_text(
                'import json, sys\n'
                'agent = sys.argv[sys.argv.index("--agent") + 1]\n'
                'msg = json.loads(sys.stdin.readline())["message"]["content"]\n'
                'resumed = "--conversation" in sys.argv\n'
                'print(json.dumps({"event": "init", "conversation_id": "conv-1", '
                '"init": {"agent": agent, "permission_mode": "request-review"}}))\n'
                'if not resumed:\n'
                '    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-1", "status": "SUCCESS", '
                '"response": "", "denied_actions": [{"action": "read_file"}]}}))\n'
                'else:\n'
                '    assert sys.argv[sys.argv.index("--conversation") + 1] == "conv-1" and "denied" in msg\n'
                '    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-1", "status": "SUCCESS", '
                '"structured_output": {"outcome": "approved", "body": "Looks good.", "comments": []}}}))\n')
            wrapper = root / 'agy'
            wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {fake_agy} "$@"\n')
            wrapper.chmod(0o755)
            state = {'runtime': 'antigravity', 'executable': str(wrapper), 'session': None,
                     'complexity': 'low', 'model': 'gemini-4-neon-low',
                     'pending': {'token': 'tok1'}, 'worker_timeout': 30, 'interval': 10}
            got = runtime.execute(state, root, 'Check PR diff.', lambda s: None)
            self.assertEqual(got['outcome'], 'approved')
            self.assertEqual(state['session'], 'conv-1')
            self.assertTrue((root / 'tok1.events.1.jsonl').exists())



class OnePullRequestRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'alex-coding/review/pr'
        self.root.mkdir(parents=True)
        self.addCleanup(os.chdir, os.getcwd())
        state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 3)
        state.update(interval=10, acceptance='scope')
        self.state = state
        self.addCleanup(patch.stopall)
        patch.object(runner.remote, 'GitHub').start()
        patch.object(runner.time, 'sleep').start()

    def author(self, runtime='claude', remote=None):
        self.state['author_delivery'] = {'runtime': runtime, 'session': 'session-one', 'remote': remote}
        runner.save(self.root, self.state)

    def test_author_delivery_continues_after_review_ends_until_its_cleanup_finishes(self):
        self.author(remote='unix:///tmp/owner.sock')
        polls = []
        with patch.object(runner, 'step', return_value=False) as step, \
                patch.object(runner, 'author_poll', side_effect=lambda store, module: polls.append(1) or len(polls) == 3):
            runner.run(self.root, 'owner/repo#1')
        self.assertEqual(len(polls), 3)
        self.assertEqual(step.call_count, 3)

    def test_runner_without_author_delivery_stops_with_its_review(self):
        runner.save(self.root, self.state)
        with patch.object(runner, 'step', return_value=False), patch.object(runner, 'author_poll') as poll:
            runner.run(self.root, 'owner/repo#1')
        poll.assert_not_called()

    def test_claude_stdout_delivery_keeps_runner_status_off_stdout(self):
        self.author()
        output = io.StringIO()
        with patch.object(runner, 'step', return_value=False), \
                patch.object(runner, 'author_poll', return_value=True), contextlib.redirect_stdout(output):
            runner.run(self.root, 'owner/repo#1')
        self.assertEqual(output.getvalue(), '')
        self.assertIn('Reviewer started', (self.root / 'monitor.log').read_text())

    def test_claude_stdout_delivery_is_not_detached(self):
        self.author()
        with patch.object(runner.subprocess, 'Popen') as popen:
            state = runner.launch(self.root, 'owner/repo#1')
        popen.assert_not_called()
        self.assertIn("review_pr.py run --pr 'owner/repo#1' --state-base ", runner.run_command(self.root, state['pr']))

    def test_author_ledger_lives_inside_the_pr_state_directory(self):
        self.author(remote='unix:///tmp/owner.sock')
        store, module = runner.author_store(self.root, self.state)
        self.assertEqual(store.root, (self.root / 'author').resolve())
        self.assertEqual(store.runtime.delivery_name, 'session')
        self.assertTrue(store.runtime.state_delivery)

    def test_author_delivery_is_registered_once_and_cannot_be_rerouted(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='claude', author_session='session-one', session_remote=None,
                               checkout=Path(self.temp.name), slot=None, codex='codex')
        registered = []
        real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register = lambda checkout=None: registered.append((store.root, checkout))
            return store, module

        with patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
            runner.attach_author(args, self.root, self.state)
            args.author_session = 'session-two'
            with self.assertRaisesRegex(ValueError, 'refusing reroute'):
                runner.attach_author(args, self.root, self.state)
        self.assertEqual(registered[0], ((self.root / 'author').resolve(), str(Path(self.temp.name).resolve())))
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['author_delivery']['session'], 'session-one')

    def test_repeated_start_with_the_same_author_keeps_the_running_reviewers_progress(self):
        self.author()
        stale = runner.read(self.root, 'owner/repo#1')
        self.state['rounds'] = 2
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='claude', author_session='session-one', session_remote=None,
                               checkout=Path(self.temp.name), slot=None, codex='codex')
        with patch.object(runner, 'author_store') as store:
            runner.attach_author(args, self.root, stale)
        store.assert_not_called()
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['rounds'], 2)

    def test_author_delivery_cannot_be_added_to_a_running_reviewer(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='claude', author_session='session-one', session_remote=None,
                               checkout=Path(self.temp.name), slot=None, codex='codex')
        with patch.object(runner, 'running', return_value=True), patch.object(runner, 'author_store') as store, \
                self.assertRaisesRegex(ValueError, 'already running'):
            runner.attach_author(args, self.root, self.state)
        store.assert_not_called()
        self.assertNotIn('author_delivery', runner.read(self.root, 'owner/repo#1'))

    def test_a_pool_slot_is_released_by_the_project_store_instead_of_disposed(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='claude', author_session='session-one', session_remote=None,
                               checkout=None, slot=Path(self.temp.name), codex='codex')
        registered = []
        real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register_slot = lambda slot: registered.append(slot)
            store.register = lambda checkout=None: self.fail('a pool slot must not be registered as disposable')
            return store, module

        with patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
        self.assertEqual(registered, [Path(self.temp.name)])
        store, module = runner.author_store(self.root, self.state)
        self.assertEqual(type(store).__name__, 'ProjectStore')
        self.assertTrue(store.delivers_state)
        self.assertEqual(self.state['author_delivery']['slot'], str(Path(self.temp.name).resolve()))

    def test_a_codex_worker_in_a_pool_slot_gets_queue_delivery_and_slot_release(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='codex', author_session='00000000-0000-0000-0000-000000000001',
                               session_remote=None, checkout=None, slot=Path(self.temp.name), codex='codex')
        registered = []
        real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register_slot = lambda slot: registered.append(slot)
            return store, module

        with patch.object(runner.shutil, 'which', return_value='/bin/codex'), \
                patch.object(runner.subprocess, 'run'), \
                patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
        self.assertEqual(registered, [Path(self.temp.name)])
        store, module = runner.author_store(self.root, self.state)
        self.assertEqual(type(store).__name__, 'ProjectStore')
        self.assertEqual(store.runtime.delivery_name, 'queued')
        self.assertEqual(store.runtime.identity_arguments, ['--thread', '00000000-0000-0000-0000-000000000001'])
        self.assertTrue(store.runtime.may_clean({}))
        self.assertFalse(store.runtime.foreground_cleanup)

    def test_antigravity_author_uses_outbox_delivery_and_detached_launch(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='antigravity', author_session='a08f0871-e684-4b6f-bda5-d2e95d5f9f76',
                               session_remote=None, checkout=Path(self.temp.name), slot=None, codex='codex')
        registered = []
        real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register = lambda checkout=None: registered.append(checkout)
            return store, module

        with patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
        self.assertFalse(runner.stdout_delivery(self.state))
        store, module = runner.author_store(self.root, self.state)
        self.assertEqual(store.runtime.delivery_name, 'outbox')
        self.assertEqual(store.runtime.outbox_root, (self.root / 'author').resolve())
        wait_cmd = runner.antigravity_wait_command(self.root, self.state)
        self.assertIn('antigravity_pr_monitor.py', wait_cmd)
        self.assertIn('--runner-dir', wait_cmd)
        self.assertIn(str(self.root.resolve()), wait_cmd)
        args.session_remote = 'unix:///tmp/nope.sock'
        with self.assertRaisesRegex(ValueError, 'not supported'):
            runner.attach_author(args, self.root, core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 3))

    def test_antigravity_status_includes_wait_command_only_when_active_or_unread_outbox(self):
        self.state['author_delivery'] = {'runtime': 'antigravity', 'session': 'conv-1', 'remote': None, 'slot': None}
        runner.save(self.root, self.state)
        base = self.root.parents[2]
        real_root = runner.state_root('owner/repo#1', base)
        real_root.mkdir(parents=True, exist_ok=True)
        runner.save(real_root, self.state)
        argv = ['review_pr.py', 'status', '--pr', 'owner/repo#1', '--state-base', str(base)]

        def read_status():
            buf = io.StringIO()
            with patch.object(sys, 'argv', argv), contextlib.redirect_stdout(buf):
                runner.main()
            return json.loads(buf.getvalue())

        self.assertNotIn('wait_command', read_status())
        with runner.lock(real_root, 'run.lock'):
            active_status = read_status()
            self.assertIn('wait_command', active_status)
            self.assertIn('--runner-dir', active_status['wait_command'])
        ag = runner.author_adapter({'runtime': 'antigravity'})
        ag.append_outbox(real_root / 'author', 'merged + cleaned')
        unread_status = read_status()
        self.assertFalse(unread_status['active'])
        self.assertIn('wait_command', unread_status)
        ag.write_cursor(real_root / 'author', 1)
        self.assertNotIn('wait_command', read_status())

    def test_antigravity_retry_and_continue_return_wait_command(self):
        self.state['author_delivery'] = {'runtime': 'antigravity', 'session': 'conv-1', 'remote': None, 'slot': None}
        self.state['phase'] = 'error'
        base = self.root.parents[2]
        real_root = runner.state_root('owner/repo#1', base)
        real_root.mkdir(parents=True, exist_ok=True)
        runner.save(real_root, self.state)
        decision = Path(self.temp.name) / 'decision.md'
        decision.write_text('Continue review with one extra round.')

        def run_cli(argv):
            buf = io.StringIO()
            with patch.object(sys, 'argv', argv), \
                    patch.object(runner, 'launch', return_value={**self.state, 'phase': 'starting'}), \
                    patch.object(runner, 'running', return_value=True), \
                    contextlib.redirect_stdout(buf):
                runner.main()
            return json.loads(buf.getvalue())

        with patch.object(runner, 'stop_runner'):
            retried = run_cli(['review_pr.py', 'retry', '--pr', 'owner/repo#1', '--state-base', str(base)])
        self.assertIn('wait_command', retried)
        self.assertIn('--runner-dir', retried['wait_command'])

        with patch.object(runner, 'continue_review', return_value={**self.state, 'phase': 'starting'}):
            continued = run_cli(['review_pr.py', 'continue', '--pr', 'owner/repo#1', '--state-base', str(base),
                                 '--decision-file', str(decision)])
        self.assertIn('wait_command', continued)
        self.assertIn('--runner-dir', continued['wait_command'])

    def test_antigravity_session_remote_is_rejected_before_creating_review_state(self):
        base = Path(self.temp.name) / 'fresh-state'
        argv = ['review_pr.py', 'start', '--pr', 'owner/repo#1', '--state-base', str(base),
                '--runtime', 'codex', '--reviewer', 'reviewer',
                '--author-runtime', 'antigravity', '--author-session', 'conv-1',
                '--checkout', str(self.temp.name), '--session-remote', 'unix:///tmp/nope.sock']
        stderr = io.StringIO()
        with patch.object(sys, 'argv', argv), patch.object(runner, 'register') as register, \
                contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exited:
            runner.main()
        self.assertNotEqual(exited.exception.code, 0)
        self.assertIn('--session-remote is not supported', stderr.getvalue())
        register.assert_not_called()
        self.assertFalse(base.exists())

    def test_antigravity_slot_attaches_project_store_with_outbox(self):
        runner.save(self.root, self.state)
        args = SimpleNamespace(author_runtime='antigravity', author_session='conv-1',
                               session_remote=None, checkout=None, slot=Path(self.temp.name), codex='codex')
        real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register_slot = lambda slot: None
            return store, module

        with patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
        store, module = runner.author_store(self.root, self.state)
        self.assertEqual(type(store).__name__, 'ProjectStore')
        self.assertEqual(store.runtime.delivery_name, 'outbox')
        self.assertTrue(store.runtime.may_clean({}))
        self.assertFalse(store.runtime.foreground_cleanup)


class TakeoverTests(unittest.TestCase):
    OLD = '00000000-0000-0000-0000-000000000001'
    NEW = '00000000-0000-0000-0000-000000000002'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'review'
        self.root.mkdir()
        self.slot = Path(self.temp.name) / 'slot'
        self.slot.mkdir()
        self.state = core.initial_state('owner/repo#1', 'reviewer', 'author', 'codex', 3)
        self.state.update(rounds=2, approved_fingerprint='f' * 40, approved_head='a' * 40,
                          seen=['review:1'], last_review_url='https://github.com/owner/repo/pull/1#r',
                          phase='error', pid=None, worker_pid=None,
                          author_delivery={'runtime': 'codex', 'session': self.OLD, 'remote': None,
                                           'slot': None, 'executable': '/bin/codex'})
        runner.save(self.root, self.state)
        (self.root / 'author').mkdir()
        (self.root / 'author/state.json').write_text(json.dumps({
            'schema': runner.author_adapter({'runtime': 'codex'}).core.SCHEMA, 'thread': self.OLD,
            'pr': 'owner/repo#1', 'batch': None, 'target': {
                'repository': 'owner/repo', 'number': 1, 'author': 'bot', 'checkout': '/old/worktree',
                'cleanup': {'owned': True, 'lifecycle': 'disposable-v1'}, 'cleanup_result': None,
                'events': {'review:1': {'kind': 'review', 'status': 'handled'}}, 'stopped': False,
                'terminal': None, 'ci': None, 'ci_version': None}}))
        self.addCleanup(patch.stopall)
        patch.object(runner.shutil, 'which', return_value='/bin/codex').start()
        patch.object(runner.subprocess, 'run').start()
        self.registered = []
        real = self.real = runner.author_store

        def author_store(root, state):
            store, module = real(root, state)
            store.register_slot = lambda slot: self.registered.append(slot)
            return store, module

        patch.object(runner, 'author_store', side_effect=author_store).start()

    def args(self, takeover=True):
        return SimpleNamespace(author_runtime='codex', author_session=self.NEW, session_remote=None,
                               checkout=None, slot=self.slot, codex='codex', takeover=takeover)

    def test_a_new_session_cannot_take_over_without_declaring_it(self):
        with self.assertRaisesRegex(ValueError, '--takeover'):
            runner.attach_author(self.args(takeover=False), self.root, self.state)
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['author_delivery']['session'], self.OLD)

    def test_takeover_is_refused_while_the_previous_runner_holds_its_lock(self):
        with patch.object(runner, 'running', return_value=True), self.assertRaisesRegex(ValueError, 'still alive'):
            runner.attach_author(self.args(), self.root, self.state)
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['author_delivery']['session'], self.OLD)

    def test_takeover_is_refused_while_the_previous_process_is_alive(self):
        self.state['pid'] = os.getpid()
        runner.save(self.root, self.state)
        with self.assertRaisesRegex(ValueError, 'still alive'):
            runner.attach_author(self.args(), self.root, self.state)
        self.assertEqual(json.loads((self.root / 'author/state.json').read_text())['thread'], self.OLD)

    def test_a_failed_registration_leaves_the_previous_owner_so_a_corrected_takeover_succeeds(self):
        def refuse(slot):
            raise ValueError('slot is not held; acquire it before binding a PR')

        with patch.object(runner, 'author_store', side_effect=lambda root, state: self.refusing(root, state, refuse)), \
                self.assertRaisesRegex(ValueError, 'not held'):
            runner.attach_author(self.args(), self.root, self.state)
        self.assertEqual(json.loads((self.root / 'author/state.json').read_text())['thread'], self.OLD)
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['author_delivery']['session'], self.OLD)
        runner.attach_author(self.args(), self.root, runner.read(self.root, 'owner/repo#1'))
        self.assertEqual(json.loads((self.root / 'author/state.json').read_text())['thread'], self.NEW)

    def refusing(self, root, state, register_slot):
        store, module = self.real(root, state)
        store.register_slot = register_slot
        return store, module

    def test_the_same_session_moving_to_another_checkout_needs_a_declared_takeover(self):
        moved = Path(self.temp.name) / 'moved'
        args = SimpleNamespace(author_runtime='codex', author_session=self.OLD, session_remote=None,
                               checkout=moved, slot=None, codex='codex', takeover=False)
        with self.assertRaisesRegex(ValueError, '--takeover'):
            runner.attach_author(args, self.root, self.state)
        registered = []

        def author_store(root, state):
            store, module = self.real(root, state)
            store.register = lambda checkout=None: registered.append(checkout)
            return store, module

        args.takeover = True
        with patch.object(runner, 'author_store', side_effect=author_store):
            runner.attach_author(args, self.root, self.state)
        self.assertEqual(registered, [str(moved.resolve())])
        self.assertIsNone(json.loads((self.root / 'author/state.json').read_text())['target'].get('checkout'))
        self.assertEqual(runner.read(self.root, 'owner/repo#1')['author_delivery']['checkout'], str(moved.resolve()))

    def test_takeover_rebinds_the_ledger_and_keeps_rounds_findings_and_fingerprint(self):
        runner.attach_author(self.args(), self.root, self.state)
        state = runner.read(self.root, 'owner/repo#1')
        self.assertEqual(state['author_delivery']['session'], self.NEW)
        self.assertEqual(state['author_delivery']['slot'], str(self.slot.resolve()))
        self.assertEqual((state['rounds'], state['approved_fingerprint'], state['seen'], state['last_review_url']),
                         (2, 'f' * 40, ['review:1'], 'https://github.com/owner/repo/pull/1#r'))
        self.assertEqual(state['phase'], 'starting')
        self.assertEqual(state['takeovers'][0]['from']['session'], self.OLD)
        ledger = json.loads((self.root / 'author/state.json').read_text())
        self.assertEqual(ledger['thread'], self.NEW)
        self.assertEqual(ledger['target']['events'], {'review:1': {'kind': 'review', 'status': 'handled'}})
        self.assertIsNone(ledger['target'].get('checkout'))
        self.assertIsNone(ledger['target'].get('cleanup'))
        self.assertEqual(ledger['target']['takeovers'][0]['to']['session'], self.NEW)
        self.assertEqual(self.registered, [self.slot])
        store, module = runner.author_store(self.root, state)
        self.assertEqual(store.read()['target']['events'], ledger['target']['events'])

    def test_takeover_from_codex_to_antigravity_rebinds_state_keys_and_preserves_history(self):
        args = SimpleNamespace(author_runtime='antigravity', author_session='ag-conv-1', session_remote=None,
                               checkout=None, slot=self.slot, codex='codex', takeover=True)
        runner.attach_author(args, self.root, self.state)
        state = runner.read(self.root, 'owner/repo#1')
        self.assertEqual(state['author_delivery']['runtime'], 'antigravity')
        self.assertEqual(state['author_delivery']['session'], 'ag-conv-1')
        ledger = json.loads((self.root / 'author/state.json').read_text())
        self.assertEqual(ledger['session'], 'ag-conv-1')
        self.assertEqual(ledger['pr'], 'owner/repo#1')
        self.assertNotIn('thread', ledger)
        store, _ = runner.author_store(self.root, state)
        self.assertEqual(store.read()['target']['events'], {'review:1': {'kind': 'review', 'status': 'handled'}})


class OwnDiffFingerprintTests(unittest.TestCase):
    def test_merging_the_base_keeps_the_fingerprint_until_own_files_change(self):
        import subprocess
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            checkout = root / 'checkout'
            checkout.mkdir()

            def git(*arguments):
                return subprocess.run(['git', '-C', str(checkout), '-c', 'user.name=t', '-c', 'user.email=t@t',
                                       *arguments], capture_output=True, text=True, check=True).stdout.strip()

            def commit(name, text):
                (checkout / name).write_text(text)
                git('add', name)
                git('commit', '-qm', name)
                return git('rev-parse', 'HEAD')

            git('init', '-q', '-b', 'main')
            base = commit('shared.txt', 'one')
            git('switch', '-qc', 'work')
            approved = commit('own.txt', 'feature')
            git('switch', '-q', 'main')
            main = commit('other.txt', 'main moved')
            git('switch', '-q', 'work')
            git('merge', '-q', '--no-edit', 'main')
            merged = git('rev-parse', 'HEAD')
            first = runner.own_diff_fingerprint(root, {'base': base, 'head': approved})
            self.assertEqual(runner.own_diff_fingerprint(root, {'base': main, 'head': merged}), first)
            changed = commit('own.txt', 'feature v2')
            self.assertNotEqual(runner.own_diff_fingerprint(root, {'base': main, 'head': changed}), first)


class StartFallbackTests(unittest.TestCase):
    def start_cli(self, extra_args, configured=(None, None)):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            github = SimpleNamespace(
                pull=lambda: {'state': 'open', 'merged': False, 'user': {'login': 'author'}},
                verify_writer=lambda author: None,
                history=lambda: [],
                latest_checkpoint=lambda history: None,
            )
            stdout = io.StringIO()
            argv = ['review_pr.py', 'start', '--pr', 'owner/repo#1', '--state-base', str(base),
                    '--reviewer', 'admin', *extra_args]
            with patch.object(sys, 'argv', argv), \
                    patch.object(runner, 'configured_review', return_value=configured), \
                    patch.object(runner.remote, 'GitHub', return_value=github), \
                    patch.object(runtime, 'preflight', return_value='/agy'), \
                    patch.object(runner, 'launch', side_effect=lambda root, pr: runner.read(root, pr)), \
                    patch.object(runner, 'running', return_value=True), \
                    contextlib.redirect_stdout(stdout):
                runner.main()
            return json.loads(stdout.getvalue())

    def test_start_without_runtime_or_config_falls_back_to_antigravity_hydrogen_high(self):
        for extra, expected in (
            (['--complexity', 'low'], {'model': 'gemini-4-hydrogen-high', 'effort': 'high'}),
            (['--runtime', 'antigravity', '--complexity', 'low'], {'model': 'claude-opus-5-5-low', 'effort': 'low'}),
            (['--model', 'neon', '--complexity', 'low'], {'model': 'gemini-4-neon-low', 'effort': 'low'}),
        ):
            with self.subTest(extra=extra):
                got = self.start_cli(extra)
                self.assertEqual(got['runtime'], 'antigravity')
                self.assertEqual(got['review_settings'], expected)

    def test_start_honors_configured_runtime_and_model_over_fallback(self):
        for configured, expected in (
            (('antigravity', None), {'model': 'claude-opus-5-5-low', 'effort': 'low'}),
            ((None, 'neon'), {'model': 'gemini-4-neon-low', 'effort': 'low'}),
        ):
            with self.subTest(configured=configured):
                got = self.start_cli(['--complexity', 'low'], configured=configured)
                self.assertEqual(got['runtime'], 'antigravity')
                self.assertEqual(got['review_settings'], expected)

    def test_start_requires_reviewer_before_reading_project_config(self):
        with tempfile.TemporaryDirectory() as directory:
            stderr = io.StringIO()
            argv = ['review_pr.py', 'start', '--pr', 'owner/repo#1', '--state-base', directory]
            with patch.object(sys, 'argv', argv), \
                    patch.object(runner, 'configured_review') as configured, \
                    contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exited:
                runner.main()
            self.assertNotEqual(exited.exception.code, 0)
            self.assertIn('start requires --reviewer', stderr.getvalue())
            configured.assert_not_called()


class LocalObjectReferenceTests(unittest.TestCase):
    def test_review_checkout_borrows_objects_from_the_local_clone(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            env = {'GIT_CONFIG_GLOBAL': str(temp / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}
            (temp / 'gitconfig').write_text(f'[url "{temp / "remote.git"}"]\n\tinsteadOf = https://github.com/owner/repo.git\n'
                                            '[user]\n\tname = t\n\temail = t@t\n')

            def git(where, *arguments):
                return subprocess.run(['git', '-C', str(where), *arguments], capture_output=True, text=True,
                                      check=True, env={**os.environ, **env}).stdout.strip()

            local = temp / 'Mobile/Repo'
            local.mkdir(parents=True)
            git(local, 'init', '-q', '-b', 'main')
            (local / 'a.txt').write_text('base')
            git(local, 'add', 'a.txt')
            git(local, 'commit', '-qm', 'base')
            base = git(local, 'rev-parse', 'HEAD')
            (local / 'a.txt').write_text('head')
            git(local, 'commit', '-qam', 'head')
            head = git(local, 'rev-parse', 'HEAD')
            git(temp, 'clone', '-q', '--bare', str(local), 'remote.git')
            git(local, 'remote', 'add', 'origin', 'git@github.com:Owner/Repo.git')
            root = temp / 'pr-1'
            root.mkdir()
            with patch.dict(os.environ, env), patch.object(runner, 'LOCAL_REPOSITORY_ROOTS', (temp,)):
                self.assertEqual(runner.local_object_store('owner/repo'), (local / '.git/objects').resolve())
                runner.prepare_checkout(root, {'head': head, 'base': base}, 'owner/repo', {})
            alternates = (root / 'checkout/.git/objects/info/alternates').read_text().strip()
            self.assertEqual(alternates, str((local / '.git/objects').resolve()))
            self.assertEqual(git(root / 'checkout', 'rev-parse', 'HEAD'), head)
            self.assertIn('+head', (root / 'current.patch').read_text())

    def test_no_local_clone_returns_none(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(runner, 'LOCAL_REPOSITORY_ROOTS', (Path(temp),)):
            self.assertIsNone(runner.local_object_store('owner/repo'))


if __name__ == '__main__':
    unittest.main()
