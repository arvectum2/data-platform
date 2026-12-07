# Repository lifecycle: trunk-based development

Status: repository development policy. This policy does not authorize runtime changes, deletion of a particular source, promotion, or operational acceptance.

## Permanent and temporary state

- `main` is the only permanent development branch. The canonical development checkout remains on main. GitHub and GitVerse mirror main and release tags.
- Active tasks may use uniquely named, isolated temporary branches and worktrees from the exact approved base. Record owner/task, base, purpose, dependencies, and applicable reservation. Do not share mutable worktrees. Keep concurrent work within actual resource and reservation limits.
- Idle target: one local branch, one remote branch on each mirror, one development worktree and zero open PRs. Temporary worktrees and explicitly protected runtime/release registrations are counted separately; a protected exception is not a cleanup failure and must not be removed to satisfy a numerical target.

## Candidate acceptance and retirement

1. Verify exact candidate and base, scope, regression gates, independent acceptance where required, and CI checkout/tree provenance. Do not merge unaccepted changes or infer operational readiness from CI.
2. After merge, verify resulting main tree, main CI and mirror parity. Preserve source requirements and unresolved work; a superseded patch is not evidence of its operational acceptance.
3. Before retiring a temporary worktree, verify current exact head, branch occupancy, open PRs, owners/reservations, process/open-file/launcher dependencies, ignored/untracked artifacts and external consumers. Missing evidence or concurrent activity blocks retirement. A process snapshot alone does not establish exclusive ownership.
4. Preserve unique history and required artifacts in checksummed, independently restorable bundles/snapshots. Preserve content and necessary filesystem metadata; critical recovery history has independently verified copies on separate storage. Never publish credentials or private runtime archives.
5. Recheck pins and activity immediately before mutation. Use normal worktree removal, exact expected-SHA ref deletion and checked mirror synchronization. Never force-remove a dirty worktree, globally prune unknown registrations, rewrite shared history or run destructive GC as routine cleanup. Delete only authorized objects. Retain rollback material until separately authorized retirement.
6. Verify post-state, remaining registrations, archive checksums and Git integrity; report partial failures precisely. Clean up the temporary branch/worktree after its accepted merge and retention gates, not during review.

## Releases, rollback and deployment

- Release identity is immutable: exact commit/tree, version/tag, artifact hashes and a reviewed manifest. Do not create standing release branches merely for storage. Do not overwrite published release tags or assets.
- Keep runtime, release and staging files outside development checkout lifecycle. A release may still require a Git registration for compatibility with existing tools. Before detaching, verify all actual tooling/consumer dependencies and migrate any required provenance checks to an independently accepted immutable manifest contract. A caller-supplied SHA or a directory name alone is not proof of release integrity.
- A release manifest must bind source identity to actual content, distinguish tracked source from allowed local/config/build artifacts, and have explicit failure/rollback semantics. Never capture secrets in public manifests or require live credentials for source-only verification.
- Real runtime/rollback/staging detachment is a separate authorized operation. Preserve paths, bytes, permissions, symlinks, environments and configurations. Require a bounded operational preflight and rollback witness; stop on unknown dependencies or failed checks. Repository maintenance does not permit service restarts, deployment, database changes, release promotion or production cutover.
- Historical rollback and release evidence are not execution instructions. Preserve the prior validation capability until its replacement is proven.

## Periodic review

Inventory local/remote branches, remote-tracking references, worktrees, open PRs, retained artifacts, ownership and outstanding requirements. Explain retained exceptions; apply the same review gates rather than deleting by age or count. No automatic cleanup job is authorized by this policy.
