---
name: implement
description: "Implement and deliver accepted repository changes from a Semina task card or the user's direct request, keeping Semina decisions aligned with what ships. Exclude discussion, setup and review-only work."
---

# Implement Accepted Repository Work

Own implementation, verification, the code PR and author feedback. Read [repository entry and declared context](../../references/project-context.md) and [delivery policy](../../references/delivery-policy.md); reuse unchanged guidance within the same task and load only the runtime in use.

## Acceptance and focused entry

Pick the tier by whether project knowledge changes:

- **Small direct fix** (the user asks directly, no Plan, no task card): the user's request and direct clarifications are the acceptance. No task card is created and no card reads are required beyond the repository entry. At wrap-up, check only whether a reusable pitfall or a changed decision emerged; record just that under its module and send the user the card link.
- **Task-card work** (a task card from Plan or a paired Issue): read the task card and the decision cards it references before code. Its body or the paired Issue holds the reviewer's acceptance criteria.

Do not repeat acceptance. Preserve project rules for protected documents and human approvals; ask only about ambiguity that prevents implementation or verification.

For a diagnosed Issue, batch the Issue, named code, relevant tests and verification entry points. Verify the diagnosis and affected callers; suggestions are evidence, not instructions. Expand only for missing facts, changed locations, dependencies or contradictions. Do not repeat repository discovery when current context is adequate.

A feature, fix or removal PR may add, remove, replace or update the direct dependencies it needs with matching manifest and lockfile changes in the same PR. Disclose each dependency change in the PR description, update affected versioned engineering sources in that delivery, and follow the declared provider for authorized durable knowledge updates at the applicable delivery point. Reviewers must not require a separate Setup PR or treat these dependency changes as a blocker. If implementation needs another unmerged technical foundation such as a runtime, framework, database or package-manager change, route that prerequisite through `alex-coding:setup` and resume from the resulting default-branch baseline. Other manifest fields follow their actual product or technical meaning.

## Direction changes during work

- No decision involved: continue and tell the user what changed.
- One decision: ask the user, then write the decision card immediately (send the link) and continue.
- Several decisions, multiple PRs, or the user is unsure: suggest switching to `alex-coding:plan`. The user decides; never switch automatically. Keep the worktree; this same delivery resumes after Plan.

With a task card, record every user-approved direction change on the task card as soon as it is approved, not at the end.

Send every Semina card or task link as a Markdown link whose text names the module or task and the card title, such as the link text `卡片模型 · 六类资料卡的挂载与写入校验`, never a bare URL; use the web `url` from the MCP receipt when present.

## Implement and deliver

1. Resolve default/current branches and checkout ownership. Use the [disposable worktree lifecycle](../../references/worktree-lifecycle.md): reuse the fresh worktree explicitly assigned by the execution host after verifying its synchronized baseline; otherwise synchronize the primary default checkout and create one task worktree with the bundled script. Resume an existing delivery in its existing worktree. Keep development off the primary checkout.
2. Read [execution.md](references/execution.md). Record acceptance before code in one existing task/PR location, mapping observable outcomes to test identifiers without renaming adequate tests solely for IDs. Reuse this record for review rather than maintaining duplicate narratives.
3. Apply the test-value decision in execution.md before adding tests. Reuse adequate coverage and choose the least costly verification that establishes the accepted outcome. New APIs, changed lines and unit-testability alone do not require new tests. For a justified new unit test, prefer scenario-driven TDD: natural Red, implementation, Green. Never manufacture Red. Follow relevant specialist guidance and accepted scope.
4. Run unchanged project gates and record exact-revision results and limits. In a CI project (`.ci/config.json` on the work branch), CI runs those gates: push and open the PR without running local tests or polishing the description first, and add test results to the description afterwards. Do not repeat adequate checks solely because another Agent reads them. Human/UI acceptance remains separate and never gates PR creation by itself: open the PR once the user has accepted the UI or has authorized the work for acceptance after delivery. Opening a PR needs no separate user approval. Builds and screenshots do not supply human acceptance.
5. Open a ready PR with the configured author identity; Draft only when requested or required. Start the independent review the moment the PR is open, in parallel with CI; never wait for CI, local tests or description edits first. Whichever of review and CI finishes last leads to the merge. The bundled [delivery helper](references/delivery.md), `scripts/delivery.py`, composes creation and the PR's single runner, which carries independent review, author delivery and post-merge cleanup, with compact receipts. Reuse an assigned reviewer and runtime transport; report unavailable execution as inactive, never self-approve. Leave `--complexity` out unless the project or user selects a reviewer whose [model policy](../review/references/runtime.md#model-and-effort-policy) uses it. When a [review exemption](references/review-exemptions.md) may apply, read it before calling `open`.
6. Handle current feedback under existing authorization, following Monitor's [feedback guide](../monitor/references/feedback-and-completion.md). Create required follow-up Issues for independent non-blockers. A push or queue receipt is not resolution. Keep the PR's runner attached to this exact PR; waiting invokes no model, so end the turn after startup (for Antigravity, after starting its returned local `wait_command` in the background) instead of sleeping or polling review, CI or PR status in-turn. Respect cumulative review limits and human-owned gates. User-authorized fresh review uses Review's `continue --decision-file`, independently of old publication.
7. The author never merges a reviewed PR; the [delivery policy](../../references/delivery-policy.md#authorization-and-identities) says what does. An exempt PR merges with `pin-merge` under its [exemption](references/review-exemptions.md); never add the `ci-skip-approved` label yourself. After the merge the PR's runner synchronizes the default checkout and disposes of the owned worktree. Preserve unproven identities and closed-unmerged deliveries.

For task-card work, read [semina-bound.md](references/semina-bound.md): it sets the task status points, and after reviewer approval and before merge (the worktree is force-removed after merge) it aligns the referenced decision cards and the module card with the final diff. Leave task status to the dispatching agent only when it says it keeps the card.

Continue through acceptance and authorized delivery; pause only for a real blocker or user-owned decision. Report outcome, verification, PR and remaining limits. A merge does not authorize milestone changes or a retrospective. Use bundled Monitor by default unless opted out; its runtime owns queue/acknowledgement behavior.

For requested cost comparisons, use [usage.md](references/usage.md) and `scripts/usage_report.py`; ordinary deliveries need no telemetry artifacts or live comparisons. Routing fixtures are in `evals/` for skill maintenance.
