# Review Exemptions

Read this only when a PR may merge without independent review. Every other PR follows the [delivery policy](../../../references/delivery-policy.md).

## Declared review exemptions

A repository may waive independent review for version/pin bumps and text-only changes by declaring it in the `.shared-config` at its repository root:

```sh
review_exempt="pin text"
```

`pin` covers existing lockfiles (`Package.resolved`, `Podfile.lock`, `package-lock.json` and similar) and `.yml`, `.yaml`, `.xcconfig`, `.toml` or `.pbxproj` files whose every changed line sets a version or pin key (`MARKETING_VERSION`, `CURRENT_PROJECT_VERSION`, `exactVersion`, `revision`, `version`). `text` covers `.md`, `.markdown`, `.txt` and `.rst` documents, including added, removed or renamed-from-text files. A PR is `review-exempt` only when every file falls into a declared kind; any other file, line or omitted patch is `review-required`. The declaration is read from the PR's base commit, so a PR never exempts itself.

`open` and `start` run this check after registering Monitor. A `review-exempt` receipt means no reviewer was started; for pure `text` exemptions (`kinds == ['text']`), merge directly with `pin-merge` without waiting for CI, and for `pin` (or mixed `pin` + `text`), merge once checks pass:

```sh
python3 <implement>/scripts/delivery.py pin-merge --pr owner/repo#123 \
  --expected-head <full-head-sha> --merge-method merge
```

It rechecks the current head, requires a ready open PR at that head, clean mergeability and admin push permission (without `--admin`), and merges with a matching-head guard. For `pin` or mixed `pin` + `text` exemptions, it still requires passing or absent checks (a CI project's required checks must all succeed). For a PR covered solely by a declared `text` exemption (`kinds == ['text']`), it waives CI waiting (even when checks are pending, failing, or absent), records `exemption: text`, `merged_without_waiting_for_ci: true`, and the audit message `纯文本/文档改动：免独立审查、免等待 CI 直接合并`, and requests cancellation of any queued/in-progress workflow runs on that head via `cancel_pending_runs`. Then run the registered Monitor's `complete`. A new commit is reclassified on the next `pin-merge`; a head that is no longer exempt needs `start` to launch the reviewer. Threads that do not use `open`/`start` run `delivery.py pin-check --pr owner/repo#123` themselves before starting Review.

## Coordinator-approved mechanical changes and pending CI

The default remains independent review and passing CI, except for the base revision's existing `pin`/`text` declarations. For purely mechanical changes explicitly approved by the user (moves, deletions or straightforward interface narrowing), a coordinator or human may apply `ci-skip-approved` after the local repository hooks pass. The label also approves exemption from independent review for source changes that do not fit `pin`/`text`. It is not authorization for behavioral changes or Setup. The author and script never add this label.

`pin-check` recognizes the label and reports `review-exempt` with `exemption: coordinator-approved-mechanical` when the declared exemptions do not already cover the PR. `open`/`start` then register only Monitor, without starting an independent reviewer. Since a newly created PR cannot already have a coordinator-applied label, the mechanical path is to create the ready PR using the normal author identity, report its exact head and successful hooks to the coordinator, wait for the coordinator to add the label, then call `delivery.py start` with the normal runtime/session/checkout (or slot) arguments. Do not call `open` before the label if the intent is to avoid reviewer startup: without a label it follows the unchanged review path. A labeled PR with an existing active reviewer runner is refused rather than creating a competing Monitor; retain that review path or stop the existing runner through its owning workflow before registering Monitor. Keep its state and review rounds.

The merge additionally requires the existing explicit flag; no new coordinator flag is needed:

```sh
python3 <implement>/scripts/delivery.py pin-merge --pr owner/repo#123 \
  --expected-head <full-head-sha> --merge-method merge --allow-pending-ci
```

For a source PR exempted only by the coordinator label, both label and flag are mandatory even when CI has already passed or is absent. Without them, source changes still need independent review. Declared `pin` (and mixed `pin` + `text`) merges without the flag retain their passing-CI requirement and existing receipt; declared pure `text` merges waive CI waiting and cancel pending runs on that head without needing the flag.

Both the explicit flag and label waive CI waiting. A missing required check alone does not activate a pending-CI merge: at least one queued/running check or pending status must be present. In this coordinator mode each latest completed check must be `SUCCESS`, `NEUTRAL` or `SKIPPED`, including when no other check is pending; status contexts must be `SUCCESS`, `PENDING` or `EXPECTED`. Failures, cancellations, timeouts, action-required and unknown terminal results refuse the exception. Only the latest run of each check within its workflow counts, ordered by workflow run, so a rerun of an older run never replaces a newer run's result. Required CI checks still need an actual successful run unless the pending-CI exception applies; a skipped-only required check does not establish success. The expected Ready head, role-aware admin identity/push permission and GitHub mergeability/protection checks remain enforced. The label and Ready head are rechecked immediately before every coordinator-mode merge, including passing/absent-CI merges. The flag never enables `--admin`; report branch-protection errors without bypassing them. It remains available only to `pin-merge`, not `open`, `start` or `pin-check`.

After a confirmed coordinator-mode merge, the helper requests cancellation only for unfinished workflow runs matching the PR's exact head SHA, head branch and head repository. The JSON receipt includes `exemption: coordinator-approved-mechanical`, `approval_label: ci-skip-approved`, `head`, `merged_without_waiting_for_ci: true`, the explicit audit message `协调者批准的机械改动：免独立审查、未等 CI 合并`, `cancel_requested_run_ids` and `cancel_errors`. Cancellation errors retain the confirmed `status: merged` and identify the remaining work; an accepted cancellation request does not prove the run has stopped. Do not repeat the merge to repair cancellation errors. Refetch those exact runs before retrying cancellation, then run the registered Monitor's `complete` for cleanup or pool release. Declared `pin` (and mixed `pin` + `text`) merges outside coordinator mode keep their existing receipt and do not cancel runs.
