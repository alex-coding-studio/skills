---
name: project-monitor
description: "Work in a pooled worktree slot assigned by a project coordinator and follow its PR until merge or close, then release the slot. Use for Claude Project threads and Codex workers in a repository with a worktree pool, and to take over a stopped PR; exclude ordinary task-owned worktrees."
---

# Monitor a Project Thread's PR from a Pooled Slot

A Claude Project or a coordinator of Codex workers runs a fixed pool of long-lived worktree slots per repository, plus the primary checkout as the pool main. The coordinator decides which thread gets work; the pool decides which slot it lands in. Slots are never deleted, so each keeps a warm build cache. This Skill replaces the disposable cleanup of `alex-coding:monitor` with a slot release for those threads. Feedback arrives as state deliveries without acknowledgement; handle it and publish replies as [feedback-and-completion.md](../monitor/references/feedback-and-completion.md) describes.

Use the installed Skill's absolute script paths. Every pool command accepts `--repo <any checkout>` and prints JSON.

## Acquire a slot before the first edit

```sh
python3 <skill>/scripts/worktree_pool.py --repo <checkout> acquire --holder <thread-id> --branch <new-branch>
```

The pool picks the first free slot, fetches the remote default, creates the branch from it, runs the pool's `prepare` command and records the holder. Repeating the same holder and branch returns the same slot. Work only in the returned `path`. Never create a worktree for this task, never run the generic lifecycle script, and always pass the slot with `--slot`. `delivery.py open/start` and `review_pr.py start` refuse a pool slot passed as `--checkout` before writing any registration or state.

Exit status 3 with `"status": "busy"` means every slot is held. Do not create another checkout. Tell the coordinator; it either queues the work or explicitly asks for the pool main as overflow with `acquire --main`. The pool main must be on the default branch with no uncommitted changes, and nothing syncs it while it is held.

`acquire` refuses a slot with uncommitted changes or untracked files left by an earlier task. Report the paths to the coordinator instead of deleting someone else's files.

Continue only when the JSON says the slot was acquired. Run `acquire` as its own command and read its result; never chain a checkout, reset or clean after it, because after a refusal those commands run in a slot that another task holds.

`acquire` and `release` stop build and test processes still running for that slot (command lines naming the slot path or its `ios.derivedDataPath`, such as `xcodebuild`, `swift-frontend` or the test watchdog, plus their children). Builds started from the Xcode app are left alone. The JSON lists what was stopped under `stopped_processes`.

## Open the PR and start its runner

Open the PR through Implement's delivery helper with the slot, from the slot path, right after the push: `open` starts the review in parallel with CI, so do not run local tests or polish the description first, and add test results to the description afterwards.

```sh
python3 <implement>/scripts/delivery.py open --runtime claude --session <stable-session-id> \
  --repository owner/repo --slot <slot-path> --title 'Concrete outcome' --body-file <pr-body> \
  --reviewer <verified-admin-login> --complexity medium --max-rounds 3
```

The review runtime comes from `review_runtime` in the head's `.ci/config.json`, or the script default when the file does not set it. Leave out `--review-runtime` unless the user or coordinator names a runtime.

A Codex worker uses `--runtime codex --session <existing-task-uuid>` with the same `--slot`. Its runner is detached and delivers the current PR state to the task through the native Codex queue (or `--session-remote` when the host supplies one), without acknowledgement. An Antigravity session uses `--runtime antigravity --session <stable-session-id>` with the same `--slot`: its detached runner writes state deliveries to the local outbox and returns `wait_command` to run in the background.

It binds the PR to the slot in the pool, so only this PR or its holder can release it (PR identities compare case-insensitively on owner and repository and are stored in canonical lowercase form), and starts the PR's single runner: independent review, state delivery to this session and the slot release below. Without a host endpoint the receipt says `native-monitor-required`: start its `monitor_command` through the `Monitor` tool, then repeat `delivery.py start --pr owner/repo#123 --slot <slot-path>` with the same arguments to confirm it is active. Pass `--session-remote` when the host supplies an endpoint. A PR registered with `project_pr_monitor.py` before this version keeps that listener until the PR ends.

## Release when the PR ends

When the listener sees the PR merged or closed, it releases the slot itself:

- A slot detaches to the fetched remote default. The pool main switches back to the default branch and fast-forwards.
- The local branch is deleted only when its head is the PR's final head, matches the remote branch, or has already landed on the default branch. Otherwise it is kept and reported, so committed work is never lost.
- Uncommitted changes stop the release and keep the slot held.
- After a merge, the pool main fast-forwards when it is free, on the default branch and has no uncommitted changes. Untracked files there are left alone. When it moves, the pool runs `prepare` and starts the background `warm` command.

The terminal delivery carries the release result; no acknowledgement is needed. When it says `released`, tell the coordinator the slot is free. Otherwise the slot stays held and nothing retries on its own: fix the reported cause and run `complete`, which re-verifies the PR and retries the release:

```sh
python3 <skill>/scripts/project_pr_monitor.py --session <stable-session-id> --pr 'owner/repo#123' \
  --state-dir <runner-state-directory>/author complete
```

A Codex worker passes `--thread <task-uuid>` instead of `--session`; an Antigravity session passes `--runtime antigravity --session <stable-session-id>`. The runner's status (`review_pr.py status --pr owner/repo#123`) names its `state_directory`. For a PR registered before this version, omit `--state-dir`.

`open` and `start` run the review-exemption check themselves. A `review-exempt` receipt means the repository's `.shared-config` exemption or a coordinator/human-applied `ci-skip-approved` label covers the PR: no reviewer starts, a standalone `project_pr_monitor.py` listener follows the PR (start the receipt's `monitor_command` through the `Monitor` tool), and you merge with `delivery.py pin-merge` under the applicable declared-exemption or coordinator approval checks; the listener then releases the slot. For labeled mechanical source changes, use the Implement [coordinator-approved path](../implement/references/delivery.md#coordinator-approved-mechanical-changes-and-pending-ci): label before `start`, explicit `--allow-pending-ci` at merge, no failed checks or branch-protection bypass, then `complete`/release. The script never adds the label. See also the [declared exemptions](../implement/references/delivery.md#declared-review-exemptions).

## Take over a stopped PR

When a PR's runner has stopped and its old session cannot continue, the new owner acquires a slot (or reuses the PR's slot if the coordinator hands it over) and repeats `start` with `--takeover`:

```sh
python3 <implement>/scripts/delivery.py start --runtime codex --session <new-task-uuid> \
  --pr owner/repo#123 --slot <slot-path> --reviewer <verified-admin-login> \
  --max-rounds 3 --takeover
```

It is refused while the old runner's lock is held or its runner or review-worker PID is alive, and a different session or slot without `--takeover` is still refused. Takeover keeps the ledger's history, review rounds, findings and approved fingerprint, records itself under `takeovers`, binds the PR to the new slot and restarts the runner. It does not release the old slot or delete any state; report an old slot that is still held to the coordinator. The same entry moves a PR opened with `--checkout <slot>` by a version before 0.9.16 onto `--slot`, so its slot is released instead of disposed.

## Pool administration

These commands belong to the pool owner, not to a task thread:

```sh
python3 <skill>/scripts/worktree_pool.py --repo <checkout> init --prepare '<command>' --warm '<command>'
python3 <skill>/scripts/worktree_pool.py --repo <checkout> add-slot --slot <existing-linked-worktree>
python3 <skill>/scripts/worktree_pool.py --repo <checkout> remove-slot --slot <free-slot>
python3 <skill>/scripts/worktree_pool.py --repo <checkout> status
python3 <skill>/scripts/worktree_pool.py --repo <checkout> sync-main
```

The pool state lives in the repository's Git common directory, so every checkout sees the same pool. `add-slot` locks the worktree with `git worktree lock`, which also keeps generic post-merge cleanup from removing it.

## Validation

Run `python3 -m unittest discover -s tests -p test_worktree_pool.py -v` from the public skills repository.
