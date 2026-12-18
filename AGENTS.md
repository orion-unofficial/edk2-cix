# Codex instructions — edk2-cix-orion-unofficial

These rules supplement any global `AGENTS.md`. This repository builds **boot-critical Radxa Orion O6/O6N firmware**; safety, source identity and qualification outweigh convenience. Read only task-relevant references: `README.md` and `make help` / `make help-vars` for commands; `MAINTENANCE.md` and `docs/src/source-checkpoint-maintenance.md` for source/ref operations; `docs/src/standalone-mm.md` for STMM; `config/` manifests for current pins and policy. Session notes cannot override them.

## Authorization and state

- Respect the owner's current scope of authority. The firmware coordinator may qualify and publish compatible source through the guarded workflow. Coordinate exclusive O6 access with the kernel coordinator before diagnostics, non-destructive workloads, staging or controlled reboots. Preserve known-good entries, verify one-shot selection and check the actual boot ID, kernel and configuration on return. Report loss of required sudo, power or console access. Never change authentication policy.
- Require separate approval for firmware deployment, capsule or SPI writes, changes to trust or persistent DDR state, ECC activation, injection, tester distribution or physical tester trials. Require informed tester consent and independent recovery for potentially unbootable firmware. Preserve storage, avoid speculative controller accesses and keep private access details out of the repository. Source publication does not authorise releases, ref rewrites, tag changes or tester-image replacement.
- Give restrictions an explicit technical justification. Work O6 first and admit O6N offline where the contracts permit it. Separate implementation, offline tests, exploratory operation and production qualification. Keep vendor trusted components and StandaloneMM as defaults pending promotion. Preserve byte-identical replay, existing defaults and firmware-fix containment. Independent custom options must leave unrelated features unchanged.

- Before changes, inspect the checkout/ref, `git status` and relevant uncommitted work. Preserve unrelated changes, unpublished commits and evidence; keep local commits scoped and identify them in the result. Complete safe local work and focused tests without needless approval pauses, but stop at the authorised milestone. Do not expand release scope, restart paused automations or retry indefinitely.

## Source identities and integration

- **`build` owns** the host Makefiles, orchestration, source selection/rendering, manifests, tooling, docs, CI and tests. Rendered firmware assembles pinned `source/base/**`, `source/vendor/**`, `source/port/**` and `source/unofficial/**`. Put changes on `source/unofficial/**` only when needed inside the rendered firmware; don't duplicate host-only fixes.

- **Protected identities, never cleanup targets:** `refs/heads/build`, `refs/heads/source/{base,vendor,port,unofficial}/**`, `refs/tags/source/unofficial/edk2/stable-*`, required Git objects, `config/refs-*.json`, `config/{remotes,policies}.json` and referenced pin/identity manifests. Never delete, rename, rewrite or GC away protected identities. Retiring them requires approved migration and verified replacement trees.

- `source/cache/release/**` and `source/cache/base/edk2/**` are noncanonical **but not automatically disposable**. Before any approved pruning, prove reconstruction with `make verify-build-matrix` and representative `make verify-release-branch RELEASE=<source-target>`. Before shared-ref changes or Git-directory cleanup, inspect `git rev-parse --show-toplevel --git-dir --git-common-dir` and `git worktree list --porcelain`; worktrees share objects/refs, while `.worktrees/` may contain independent clones.

- For authorised checkpoint corrections, follow the guarded `make integrate-source-release TYPE=unofficial ... ALLOW_REPLACE=1 WRITE=1` process in the maintenance docs. Preserve ancestry, source/manifest identities and original checkpoints; maintain the active line via `SOURCE_UNOFFICIAL_REF=source/unofficial/<line>/current`. No ad hoc correction refs or checkpoint-history rewrites.

- Maintain fixes across the whole firmware campaign inventory, including point releases, intermediate platform lifts and retained Radxa versions. Check both directions at capability boundaries, cover every applicable composition in smoke tests and record concrete reasons for exceptions. Keep frozen historical selectors and replay inputs intact.
- Prove inclusion with focused tree/patch comparisons (`git range-diff`, `git cherry`, diffs), not commit ancestry alone. Review each Radxa/EDK2 boundary and dependencies; use `PROPAGATE_RELEASE_BRANCHES=all` only for reviewed, validated cross-release propagation. Changes to frozen inputs, helpers or criteria require fresh qualification while retaining earlier evidence. Never weaken tests or refresh metadata merely to conceal incoherence.

- **Publication (separate authorisation):** dry-run `make publish-source-update`; verify exact objects/trees, author/committer identity and remote leases; atomically publish `build` plus affected source refs, then `make check-remote-source-coherence`. `FORCE=1` bypasses only the publisher's commit-identity guard.

## Engineering constraints

- Prefer **explicit, reviewable build rules and source patches**: Makefile variables, conditionals, includes and dependencies rather than Python/shell rewriting of Makefiles, build helpers or firmware source at render/build time. Do not introduce opaque build behaviour or redundant frameworks when standard mechanisms suffice. Keep normal native and container builds correctly invalidated by **uncommitted** input edits.

- If a transformation is genuinely required (e.g. a historical port), scope it to reviewed inputs, require unambiguous anchors/match counts, reject unknown preimages, verify output and actual intended behaviour, and test negative cases. Never silently skip substitutions or discard unrelated content. Make the rendered recipe inspectable and its identity reproducible; whole-file hashes alone cannot replace checks of the specific compatibility contract.

- Preserve imported/vendor bytes, symlinks, binaries, crypto inputs and byte-sensitive fixtures; avoid incidental line-ending changes (use LF for new project text). Generate patches from exact preimages and ordered predecessors, never hand-edit hunks; use ≥3 context lines where possible, check application on a clean preimage, and retain diff metadata unless a consumer needs complete `index` lines removed. Stop if the preimage is unavailable.

## Qualification and CI

- Identify **exact inputs and evidence**: commit/tree, release/board, component/payload pins, compiler/container, acceptance criteria, output hashes and run IDs as relevant. Passing `build` CI does not qualify unpublished firmware. Distinguish unverified inclusion, qualified isolated candidate, integrated but unqualified descendant, and independently qualified maintained descendant.

- Report pass/fail/blocked/skipped/incomplete/inherited failures separately; never transfer results between distinct inputs. Preserve material failures and negative controls. Exit codes, partial matrices and stale CI alone do not prove acceptance. Required byte-level and behavioural tests cannot be replaced by size/hash/count proxies; host tests, emulation, signed-image checks and physical O6/O6N boot, UART, SPI-NOR persistence and Secure Boot tests establish different claims.

- **Clean-build invariant:** Normal builds and fresh qualification must work from a clean checkout using declared upstream/vendor inputs and dependencies, without retained container images, volumes or caches. Reconstruct generated inputs; record actual identities and evidence. Require historical artifact bytes only for explicit exact replay. Preserve authentic vendor/security inputs and qualification criteria; do not substitute unverified dependencies.

- Prefer targeted deterministic tests, then full matrices at meaningful gates. Before CI dispatch, verify the workflow and checkout/harness identity (`harness_sha` where applicable) on the required published ref; do not substitute mutable tips. CI must fail closed on missing/stale/duplicate/contradictory evidence or artifact-upload failures; preserve essential artifacts before expiry. For workflow edits preserve published floating major-version Action tags, reviewed compiler/OCI inputs when required and runner requirements; never depend on locally retained images or a compulsory private registry. Avoid duplicate jobs and repeated polling; inspect summaries before large logs.

## Resources and handoff

- Before large builds, check space, existing jobs and expected peak usage; normally leave **≥10 GiB free after the peak** unless agreed otherwise. Use `.agent-work/session-<id>/` only for essential non-reconstructible evidence/resume state; `.worktrees/session-<id>-<purpose>/` for necessary isolation; `.cache/` for bounded regenerable data. Don't create reports, worktrees or manifests just because a task starts.

- Before cleanup, verify ownership, active use and recoverability. Never use blanket `git clean -fdx`, broad worktree/container pruning, forced lock removal or aggressive Git GC. Retain protected pins, unpublished objects, firmware candidates and material failure/qualification evidence; follow global disk/ownership safeguards.

- Prefer a concise final response with baseline, changes, validation/qualification, blockers and next action. Persist a minimal checkpoint only if Git, tests, CI and existing evidence cannot support a safe resumption; record outstanding jobs/owned resources only when needed. Keep transient local paths and private/session evidence out of published docs. Durable procedures belong in `MAINTENANCE.md` / `docs/src/`, tools/tests in `scripts/`, pins in `config/`.
