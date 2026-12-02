# Running Sidegraph in a team

> **Start here:** Follow the steps below in order for your current repository. Use the linked reference only when a command or result needs more detail. [Glossary](../concepts/glossary.md).

Commit the decision store in version control alongside the code and docs it describes.
Each `Decision`, `Fact`, `Domain`, durable `Entity`, and anchor set is a small text file
(or, in a packed format-2 store, a line in a shard file), so changes can be reviewed and
merged using the team's usual git workflow. See
[`reference/store-format.md`](../reference/store-format.md) for the full on-disk layout.

## Commit the store

The store lives at `.sidegraph/` (the `SIDEGRAPH_DIR` default — see
[`reference/configuration.md`](../reference/configuration.md)), as a directory of small JSON
files: one per decision, fact, domain, durable entity, and anchored record's binding set. A
packed store (format 2, since 0.17) also holds `shards/`, where `sidegraph-compact` folds the
settled ones. Commit it like any other repo-owned artifact:

```bash
git add .sidegraph/
git commit -m "record: gotcha on Trader order-locking"
```

`.sidegraph/index.db` (the local, derived query index) is **not part of that commit** — the
store writes `.sidegraph/.gitignore` itself the first time it opens, so `index.db` and any
crash-debris temp files never show up in `git status` in the first place. Record/query state
and anchor mappings are rebuilt from canonical files and the graph. Local retrieval/touch
telemetry is not reconstructible; deleting the index loses those local statistics, but never
loses the team's durable decisions or facts.

Everything else under `.sidegraph/` (all but what its own `.gitignore` lists) **is** the
team's memory: the record directories `decisions/`, `facts/`, `domains/`, `entities/`
and `bindings/` (plus `initiatives/` in a store from before 0.24, kept as history), plus `shards/` in a packed store, optional `archive/`
segments, `verifications/`, the `format` marker and `domain-snapshot.json`. Never `.gitignore` those paths, and never treat them as disposable local cache the way you
might Graphify's `graph.json` — that one really is regenerated on every build; the decision
store is the opposite, deliberately durable, and is the one piece of Sidegraph's state that
must survive a laptop being wiped.

## Writes that never reach the team

A record follows the branch and the checkout it was written on, because the store is committed
with the repository. Two things strand one without anyone noticing:

- **It was never committed.** An agent wrote a decision or a supersession into the checkout, a
  later session took it for a foreign change and kept it out of every pull request, and it sat
  there for days. Other checkouts and teammates never saw it, and a `git clean` or a re-clone
  would lose it.
- **It sits on a branch nobody merges.** A proposal made on a feature branch is invisible to
  `main`'s session start, which counts the proposals it can see, until the branch merges.

Sidegraph says so instead of changing where records go. A write tool's result carries a
`commit_hint` when the store is inside a git repository ([MCP tools](../reference/mcp-tools.md#commit-hint)).
At session start, two checks look: `store-uncommitted` reports store files that stayed
uncommitted for a day, and `branch-only-records` reports records that exist only on unmerged
local branches, with a notice when such a branch is more than a week old
([troubleshooting](troubleshooting.md#store-uncommitted)). The fix is the ordinary one: commit
`.sidegraph/` in the same pull request as the work that produced the records, and merge the
branch that holds the rest. Fully staged store files do not count toward `store-uncommitted`,
so that one check never blocks the commit that fixes it. A pre-commit hook that runs
`sidegraph-doctor --check` still fails often. `--check` makes every advisory finding except the exempt ones (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`) exit `2`,
and `code-drift` is one of them: it fires after any commit that touches a file an accepted
record is anchored to. For a gate on the store itself, use `sidegraph-verify`. It exits `2`
only for a violation of the store's own write rules, and `0` for a clean store whatever the
code did ([CLI reference](../reference/cli.md#sidegraph-verify)).

## Ratification as part of PR review

Because each new decision is its own small file, a raw `git diff` on a branch that ratified
something is directly readable — a PR that adds `decisions/01J8Z....json` reads as exactly
what it is: a new gotcha, lesson, ADR, or constraint entering the team's memory, with its
`rejected` field right there in the diff for a reviewer to weigh in on before it's permanent.
That's the founding promise of moving off a single opaque database file: ratification is
**batched into the PR diff itself**, not hidden behind a tool you have to remember to run.

That gate holds only under the `manual` ratification policy. A terminal `sidegraph-init`
answered with Enter writes `SIDEGRAPH_RATIFY_POLICY=auto-low-risk` to
`.claude/settings.json`, and under it (on Claude Code, which applies that file; Codex, Grok and
Muse honour a committed value only when it is stricter than their own environment's policy) an
eligible gotcha, lesson or standalone fact arrives in the diff already `accepted`, stamped
`ratified_by: "auto:auto-low-risk"` rather than a person's name
([auto-ratification policy](capturing-decisions.md#5-auto-ratification-policy)).
Reviewers should read that field, not just `status`. A record accepted through the
agent's `ratify` tool reads `agent-relayed:<name>`. A team that wants no automatic
acceptance answers no at init (or runs `sidegraph-init --ratify-policy manual` before
anything is set), or changes the value in `.claude/settings.json`. `manual` stops only the
policy: an agent with the MCP tools can still write an accepted record (`add_decision`) or
call `ratify` itself, so the review of the `.sidegraph/` diff is the gate.

Two things still help beyond just reading the diff:

- **The file path is the signal.** Any PR touching `.sidegraph/decisions/*.json` or
  `.sidegraph/domains/*.json` is a PR that added, superseded, or (via a domain file) named an
  area of the system — worth a second look before reading the content, the same way a
  migration file in a diff draws attention.
- **Run the tools for anything still pending.** `sidegraph-ratify` (no flags) against a
  checkout of the branch lists everything still `proposed`, or call `list_proposed` from an
  agent session. Both list the whole queue. `retrieve_decisions(status="proposed")` does not:
  it omits proposals older than the 30-day surfacing window, and every proposal when
  `SIDEGRAPH_UNRATIFIED=off`. With no `--db` flag, `sidegraph-ratify` resolves
  the store via `$SIDEGRAPH_DIR` if set, else the deprecated `$SIDEGRAPH_DB` dispatch, else
  the default `.sidegraph/` — existing, or created fresh with a stderr warning (see
  [`reference/cli.md`](../reference/cli.md)) — so this "just works" from a checkout of the
  branch as long as the store lives at the recommended path. Review the `rejected` field
  especially — that's the part worth arguing about before it becomes permanent memory. Ratify
  (`--accept`) or drop (`--drop`) as part of the review, the same gesture as approving a code
  change, before merging.

Facts ride the same queue but in two shapes. An **attached** fact (named in a decision draft's
own `facts` list) never gets a ratify id of its own to remember — it's nested under its
decision in the listing as an indented `  evidence: ...` line, and rides that decision's
verdict automatically: one `--accept` on the decision accepts it and its nested evidence in
the same call; dropping the decision drops a fact only once every decision it supports is now
rejected (a fact still backing another live decision survives). A **standalone** fact
(proposed via `propose_decisions`'s top-level `facts` parameter — not `add_fact`, which lands
`accepted` immediately with no ratify hop, same rule as `add_decision`) is its own row under
`Facts:`, with its own id to `--accept`/`--drop` explicitly. `sidegraph-ratify --all` sweeps
every pending decision, domain, AND standalone fact in one pass; a nested fact is never listed
there too — its decision's cascade already covers it.

Treat an un-ratified proposal sitting in a PR the same as an open review comment: it's
visible (tagged `[unratified]`, see
[`guides/retrieval-in-sessions.md`](retrieval-in-sessions.md)) but not yet part of the team's
accepted memory until someone signs off.

## Two branches ratifying different decisions: merges silently

This is the case the file-per-record layout exists for. Branch A records a gotcha; branch B,
started from the same base and never seeing A's work, records an unrelated lesson. Both are
new files (`decisions/<ulid-a>.json`, `decisions/<ulid-b>.json`) — ULIDs make a filename
collision between two independently-authored records essentially impossible. Merging A and B
is an ordinary git merge with **no conflict**: both files land side by side. The next time
anyone opens the store (or the next `sidegraph-sync`/`get_task_context` call triggers the lazy
freshness check), the on-disk digest no longer matches what's indexed, the index reloads from
the committed files, and both decisions become retrievable — no extra command, no manual
reconciliation.

The same holds for two branches that each name a different domain, or each supersede a
different decision: different files, silent merge, absorbed on next open.

## When it isn't silent: a same-record dispute

The one case a merge doesn't resolve automatically is two branches disagreeing about the
**same** record — say, one branch accepts a proposed decision while another drops it (in the
file that reads `"status": "accepted"` vs `"status": "rejected"` — a dropped decision is
recorded as `rejected`; the word `dropped` is domain vocabulary). Both
changes land in the same `decisions/<ulid>.json` file, so git reports a real, ordinary text
conflict in that one small JSON file. This is exactly what should happen: it's a genuine
disagreement about team memory, and it deserves a human resolving it in the merge, reading
both sides and picking (or reconciling) the outcome — the same way you'd resolve a conflict in
any other source file. There is no silent "last write wins" here, and there never was one to
lose: the whole point of moving to file-per-record was making this kind of disagreement visible
instead of an unmergeable binary diff.

In a packed (format 2) store a record that maintenance has folded lives as a line in
`shards/NN.shard` instead of its own file. A branch that edits such a record while main has
folded it meets a modify/delete conflict rather than a text conflict, and one case merges
clean and can lose an edit. The recipes are in
[Open branches](migrating-to-0.17.md#open-branches) and
[The limits: what a clean merge can lose](migrating-to-0.17.md#the-limits-what-a-clean-merge-can-lose).

A rarer version of the same shape: two branches independently name a domain with the **same
slug**. Because they're different `domain_id`s, the files themselves don't conflict — both
merge in cleanly. `find_domain_by_slug` resolves the ambiguity deterministically in the
meantime (accepted beats proposed, and within a status the newest wins), so retrieval keeps
working either way. You don't have to notice this yourself, though: every `sidegraph-sync`
run recomputes this live and flags it for you — a `slug conflict: 'payments' held by 2 live
domains (...) — drop one` line in the sync report (note `sidegraph-sync` needs a readable
`graphify-out/graph.json` to run at all — it exits with `graph not readable` otherwise), and
the same warning on stderr the moment any tool opens the store fresh, graph or no graph. Nothing resolves it automatically (a live duplicate
stays flagged until you act on it), so treat it as something to resolve by hand — pick a
survivor and retire the other:

- `sidegraph-ratify --drop <loser-id>` flips the loser to `dropped`, which ends the conflict.
  The dropped domain still holds the slug against new proposals; supersede it to release
  the slug.
  This works whether the loser is still `proposed` or already `accepted` — dropping an
  accepted domain is a legitimate, append-only-safe retirement (the file stays, only its
  status flips), unlike dropping an accepted *decision*, which the store deliberately never
  allows. This is the right tool for the common case: both duplicates independently reached
  `accepted`, and you just want one of them gone.
- `supersede_domain` (via the `supersede_domain` MCP tool) is the right tool only when the
  retiring domain's content should live on under a **different** slug — its successor can't
  reuse the SAME slug while the other duplicate is still live (both would then collide on
  it), so pick a distinct slug for the successor if you go this route.

## Compaction: team hygiene, not a merge fix

In a packed (format 2) store, `sidegraph-compact` is maintenance: it folds per-record files that
have settled (landed on the default branch at least seven days ago) into the shard files, byte
for byte, and deletes a file only once a shard line holds its exact content. It also folds scoped
drift-check files into `verifications/packed.shard`, drops dead ones, and on the first such run
raises the store's minimum version to 0.22.0 for the whole team. It runs on the
default branch and never commits, so review and commit the result in a pull request. See
[`reference/cli.md`](../reference/cli.md#sidegraph-compact) and the
[0.17 migration guide](migrating-to-0.17.md). The rest of this section describes the
format-1 command, which a store that is not yet migrated still runs.

Once a decision or domain reaches a terminal status (`superseded`/`rejected`/`deprecated` for
decisions, `superseded`/`dropped` for domains), it can never change again — append-only rules
guarantee it — with one exception: a `dropped` domain can still be superseded
(`supersede_domain`), which is how a mass-drop is recovered. `sidegraph-compact` packs those closed records out of the individual-file
directories into an immutable `archive/<date>-<seq>-<hash12>.jsonl` segment, so a repo that's
been accumulating history for a year doesn't accumulate an ever-growing pile of small files
that no PR will ever touch again. See [`reference/store-format.md`](../reference/store-format.md#archive-segments-sidegraph-compact)
for the segment format and [`reference/cli.md`](../reference/cli.md#sidegraph-compact) for the
flags.

This is explicit, human-run maintenance — run it on the default branch periodically, not on
every commit, and never from sync/retrieval/ratify (nothing calls it for you). It's also
designed so it never causes the cross-branch pain the rest of this page is about: the segment
filename bakes in a content hash, so two branches compacting on the same day, archiving
different records normally land different content-hash filenames; exclusive creation and a
sequence retry prevent overwrites even in the unlikely event of a 48-bit hash-prefix
collision. The loader deduplicates a record ULID seen in more than one segment. Compaction
never removes a record — it *moves* into an archive segment and stays retrievable exactly
the way it was before.

## The onboarding effect

The store travels with `git clone`. With the host configured and a current graph available,
`sidegraph-session-start` supplies a memory map, and `get_task_context` retrieves decisions
for the files a new developer works on. Mistakes, lessons, and constraints on those files
rank first, within the retrieval budget. Use the
[verification checklist](verifying-your-setup.md) to check a new checkout's wiring.

## Handling disagreement: supersede, don't delete

The store is append-only by design (see the [write rules](../reference/store-format.md#append-only-write-rules)) — there
is no operation that hard-deletes a `Decision`. When the team disagrees with a past decision,
or a new decision reverses an old one:

- For an accepted decision with `valid_to` unset, use `supersede_decision` or `supersedes`
  in a `propose_decisions` draft. The predecessor closes
  (`valid_to` set, `status=superseded`) at the moment its successor becomes accepted.
  A `supersede_decision`
  call an agent makes on its own, and a `propose_decisions` draft with `supersedes`, both
  land `proposed`: the predecessor stays `accepted` and visible until the successor is
  ratified, which closes it then. (Under the `auto-all` policy either one is accepted at
  write time when it has a live anchor.) `supersede_decision` with `source="human"`, for a
  reversal the owner asked for and worded, writes an accepted replacement and closes the
  predecessor in the same call — both committed files land together. Dropping the proposal leaves the
  predecessor exactly as it was. Only the live (accepted) head can be superseded, and it
  takes one pending successor at a time: to amend a pending proposal, drop it and propose
  again. A pending proposal that supersedes a live record is amended differently: a
  re-proposed draft that keeps the title is answered `deduped` and writes nothing, so drop
  the proposal, then call `supersede_decision` on the predecessor with the corrected text.
  For closed history, inspect its live head or restate current knowledge when none
  exists. Follow the [status-sensitive recovery](surviving-refactors.md#reading-and-healing-stale-decisions-warnings).
  See [the supersession invariant](../concepts/data-model.md#the-supersession-invariant)
  for facts and domains, including recovery of a dropped domain.
- The old record stays retrievable via `get_entity_history` and the `~ tried, reverted 2026-01:
  ...` one-liners in `## Related` — "we tried this, here's why we stopped" is exactly the memory
  that keeps the next person from re-litigating a settled argument or re-discovering the same
  dead end.
- Dropping a still-`proposed` draft you disagree with (`sidegraph-ratify --drop`) is different
  from superseding: it rejects a *pending* proposal that never got accepted, versus reversing
  one that already had.

## Non-git corpora: works, but not committable this way

Sidegraph can work with a plain folder of documents. Without a recorded Git commit, it
versions the graph by a content hash, so change detection and sync still work. See the
[sync triggers](../reference/anchoring-internals.md#sync-triggers). What breaks is the
team-memory story above: with no repo, there's no natural "commit the store next to the code"
mechanism, no PR to ratify against, and no `git clone` onboarding path. The store still works
locally (add, retrieve, sync all function the same), but you're responsible for distributing
`.sidegraph/` some other way if more than one person needs the same memory.
