# Compact delivery operations

Use `scripts/delivery.py` from the installed Implement skill to start the PR's single runner. It creates no extra ledger and does not change repository gates, review requirements, round limits, identities or human acceptance. Use existing direct procedures for project-assigned reviewers, explicit review exemptions, Draft PRs or non-default target branches. The helper never merges a reviewed PR.

Keep the acceptance checklist and shareable evidence in the PR description. Use the review runtime’s [local input](../../review/references/runtime.md#launch-after-pr-creation) for evidence that cannot be published. Use this short template, written in the language the project's human-facing records require:

1. What changed.
2. Why: the request, Issue or Semina task card it fulfils, with the card link.
3. Checks: which gates and tests ran, with the exact head they ran on.
4. Limits and human acceptance: what remains unverified, and the status of any required human or UI acceptance.

Do not include private reasoning or a suggested verdict. When later commits change the evidence, edit the description; the reviewer rereads it on every invocation.

Run it once the changes are committed and pushed and the repository gates pass (in a CI project, right after the push), and, for UI work, the user has accepted the UI or authorized acceptance after delivery:

```sh
python3 <implement>/scripts/delivery.py open --runtime codex --session <existing-task-uuid> \
  --repository owner/repo --checkout <owned-checkout> --title 'Concrete outcome' \
  --body-file <pr-body> --reviewer <verified-admin-login> --max-rounds 3
```

For a change with a visible or device-dependent effect, pass `--skip-acceptance` once the user has accepted it or authorized acceptance after delivery; it adds the `skip-acceptance` label before the reviewer starts, so the reviewer checks the code alone. Never pass it without the user's word. On an open PR, repeat `start` with it, then reply on the PR.

`open` verifies the bot writer/push permission and committed remote work-branch head, creates a ready PR targeting the remote default, or reuses the matching existing bot-authored PR. If a write response is uncertain, reconcile the remote PR before retrying. `start` takes `--pr owner/repo#123` instead of repository/title/body and attaches to an already opened PR. Both start or reuse one `review_pr.py` runner for the PR: it reviews independently, delivers author feedback to this session and, after merge, synchronizes the default checkout and disposes of the registered owned checkout. The author ledger lives in the runner's state directory under `author/`. `--review-runtime` and `--review-model` override the [default reviewer](../../review/references/runtime.md#ownership-and-capabilities). A Claude Project thread, Codex worker or Antigravity session in a pool slot passes `--slot <slot-path>` instead of `--checkout`; see `alex-coding:project-monitor`. A pool slot passed as `--checkout` is refused with a nonzero exit before anything is created or registered. Pass the project's actual review-round limit. `--acceptance-file` is for evidence that cannot live in the PR description, such as a private frozen source or a scoped MCP snapshot for a reviewer without provider access. A PR already registered with a standalone Monitor before this version, or covered by a [review exemption](review-exemptions.md), keeps a standalone Monitor.

Pass `--body-file -` to read the PR body from standard input and forward it to `gh`; file paths remain supported.

## Take over a PR

When the PR's runner has stopped and another session must take over the PR (a replaced worker, a lost session, or a PR opened with `--checkout <slot>` by a version before 0.9.16), repeat `start` from the new session with `--takeover` and the new `--checkout` or `--slot`. The helper refuses while the previous runner holds the PR's lock or its runner or review-worker PID is alive, and without `--takeover` a different session, checkout or slot is still refused. Takeover rebinds the same author ledger to the new session and checkout or slot, keeps its events, review rounds, published findings and approved fingerprint, records the change under `takeovers` in both the runner state and the author ledger, and starts the runner again. It never deletes state or releases the previous slot; tell the coordinator about a previous slot that is still held. A PR followed by a standalone Monitor has no takeover entry.

## Runtime differences

For Codex the helper launches the runner with disconnected stdin and verifies its lock and PID. If the host supplies an explicit persistent endpoint, pass `--session-remote`; never invent one. Queue acceptance and reviewer publication remain distinct from startup.

For Claude use `--runtime claude --session <existing-session-id>`. When the execution host supplies an explicit persistent endpoint, pass `--session-remote`; the helper binds it and launches the runner the same way it does for Codex. Never invent one. Without a bound endpoint the receipt says `native-monitor-required`: start its `monitor_command` (the runner itself, whose stdout carries only author deliveries) through the native `Monitor` tool, then repeat `start` with the returned exact PR identity to confirm it is active. No background Bash substitute is used. An unavailable Monitor remains a reported limitation. Deliveries carry the complete current PR state and need no acknowledgement; see Monitor's [feedback handling](../../monitor/references/feedback-and-completion.md).

For Antigravity use `--runtime antigravity --session <existing-session-id>`. The helper launches the detached runner (or standalone Monitor for review-exempt PRs) with local outbox delivery, verifies it is live, and returns `wait_command` in the receipt. Start `wait_command` as a single background command (`WaitMsBeforeAsync=500`) and end the turn; `wait` polls only local files and exits with the latest complete PR state on feedback, runner failure, or post-merge cleanup. After handling non-terminal feedback, run the printed next `wait` command in the background and end the turn again. Never pass `--session-remote` for Antigravity; see Monitor's [Antigravity runtime](../../monitor/references/antigravity-runtime.md).

Read the compact receipt. `started` establishes active processes, not approval or completed event delivery. An occupied lock without verifiable startup, inactive reviewer, attention gate or failed step is a reported exception. Inspect the retained state/log for that exact PR; do not repeatedly call status during quiet waiting, launch another owner or erase state to retry.

For a user-authorized fresh review, use Review's [`continue --decision-file`](../../review/references/runtime.md#continue-after-user-intervention) directly. Repeating this helper's `start` only reuses the existing reviewer. The continuation entrypoint replaces its verified process/session and retains previous findings without requiring a failed publication to succeed first.

## Merge and cleanup

The repository's `.github/workflows/auto-merge.yml` runs when an approving review is submitted, waits for the other workflow runs on the approved commit, and merges only when that commit is still the head and every other check passed (no other checks also passes); otherwise it comments on the PR and leaves it open. In a [CI project](../../../references/delivery-policy.md#authorization-and-identities) the PR's runner also merges the approved head itself once the required checks pass, and keeps waiting while they are pending; a failed result reaches the author as a CI event. The repository's own gate stays in force because a private repository may have no required checks. A repository without that workflow or CI has no Agent merge path: report the approved PR as waiting for a human merge or for the workflow to be added.

Before the independent approval, handle feedback, create required follow-up Issues and satisfy project/human acceptance, then end the turn. UI acceptance the user explicitly authorized for after delivery stays pending without blocking approval or merge. Monitor's per-PR `complete` remains for standalone registrations.

When one PR is based on another PR's branch, change the upper PR's base to the default branch before the lower one merges. Deleting the merged lower branch otherwise closes the upper PR.

Preserved/error cleanup stays an explicit exception and is never described as completed or blindly retried. Closed-unmerged PRs keep local work. Other PR listeners and ledgers remain untouched.
