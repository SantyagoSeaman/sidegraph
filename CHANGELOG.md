# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows
[SemVer](https://semver.org/) (pre-1.0: minor bumps may break interfaces). Which
interfaces, exactly, and what each one promises: [`docs/reference/stability.md`](docs/reference/stability.md).

## [Unreleased]

## [0.41.0] — 2026-12-09

### Added

- Experimental, off by default: a memory helper agent in the Claude Code plugin. With
  `SIDEGRAPH_MEMORY_HELPER=on`, the agent starts `sidegraph:memory-helper` before it changes code.
  The helper searches the decision graph in its own context and returns at most two rules. See
  `docs/integrations/claude-code.md`.

## [0.40.0] — 2026-12-05

### Added

- Antigravity CLI (`agy`) plugin: `agy plugin install` from the repository gives the agent the
  MCP server, the shared skills and the SessionStart memory map. The MCP server finds the
  project through the workspace folder agy reports, and its calls are attributed to the agy
  conversation. See `docs/integrations/antigravity.md`.

### Fixed

- A Portal search with no hits no longer loads the code graph: the graph is read only when
  there is a hit to label with its domains. Since 0.39.0 every non-empty search loaded it.

## [0.39.0] — 2026-12-03

### Fixed

- The SessionStart introduction opens with the read order again: "Before you search
  or read files…, call retrieve_decisions(…)" is its first line, ahead of what
  Sidegraph is. Since 0.37.0 the order sat below the introduction, and agents given
  a bare file name more often read the file before they asked memory.
- Ranked `retrieve_decisions` gives own-text literals priority, recognizes release versions
  at the end of paths, and distinguishes explicit single-segment paths from prose.
- Ranked lookups reuse postings on read-only indexes and skip cache installation when SQLite
  has little space for ordinary writes. Exact-session claims check only relevant evidence.
- Portal Graph search reads matches and domain labels from one snapshot. Graph and Queue
  display the matched record when a decision and a fact share an ID.

## [0.38.0] — 2026-12-03

### Changed (Contract change)

- When legacy matching finds no full match, `retrieve_decisions` can append up to
  six leads marked `"match": "ranked"` in the existing `decisions` and `facts`
  arrays. Counts, omissions and hints describe the legacy answer. Read both
  arrays when present, even if `returned` is zero, and use each ranked row's
  `compact` flag. Portal search still uses legacy matching.

## [0.37.0] — 2026-12-02

### Added

- PreToolUse file gists include a clipped excerpt of the decision's rejected alternative.

### Changed

- SessionStart explains what Sidegraph remembers and when to retrieve, propose or supersede
  records. Grok's session map uses the same introduction.
- Refreshed the pinned dependency closure, including filelock 4.3.2, python-discovery 1.9.9,
  uvicorn 0.55.0 and virtualenv 21.15.14. `pip-audit` reports no known vulnerabilities.

### Fixed

- Mixed `get_task_context` and `query_decisions` calls give named symbols first use of the
  budget, including when the same call names a whole file through a stored alias.
- PreToolUse skips malformed rejection text and checks Grok Build's serialized output size
  before claiming file records.
- SessionStart omits the project memory map when it has no entries. An older graph refresh
  helper that uses a directory as a lock is reported by `sidegraph-doctor`. SessionStart
  sends a notice to the person when the hook's `mkdir` identifies itself as uutils.
- SessionStart sends graph refresh setup, deprecated auto-accept, store migration, and
  routine maintenance notices to the person. Doctor reports those findings, including a
  missing refresh hook as an advisory.
- **Codex hooks and MCP server use the current checkout** when Codex inherits
  `CLAUDE_PROJECT_DIR` from another project's Claude Code session.
- The notice for a missing store format marker puts the reason and the repair command before
  the store path, so a long path no longer clips them.

## [0.36.1] — 2026-11-28

### Fixed

- **Kimi Code: the memory tools now reach the project's store.** The 0.36.0 plugin bundled the
  MCP server, but Kimi Code starts a plugin's server in the plugin's own folder, so every tool
  call answered `no store at …/.kimi-code/plugins/…`. The plugin now ships the skills only.
  **Kimi users must add the MCP server to their user `mcp.json` by hand** and keep its version
  up to date themselves. See the [Kimi Code guide](docs/integrations/kimi.md).

## [0.36.0] — 2026-11-27

### Added

- **Kimi Code plugin.** The repository root carries a Kimi manifest, so `/plugins` → Custom with
  `https://github.com/SantyagoSeaman/sidegraph` installs the decision MCP server (the exact
  PyPI pin, like every host) and the shared skills. There are no hooks: no session map, no
  records on reads, no subagent brief and no capture reminder. See the
  [Kimi Code guide](docs/integrations/kimi.md).

## [0.35.0] — 2026-11-25

### Added

- **Experimental SessionStart briefing for Claude Code and Codex.** A second SessionStart
  handler emits up to eight blocks, each behind its own `SIDEGRAPH_BRIEFING_*` variable and
  off by default. On Codex 0.171.0, the upgrade marks the three standing hooks `modified`
  and the new briefing `untrusted`. Review and approve all four through `/hooks`.
  A small Claude Code pilot before release did not establish a reliable reduction in mistakes,
  so all eight blocks remain experimental and off. See the
  [hooks reference](docs/reference/hooks.md#sidegraph-session-briefing).
- **New console script `sidegraph-session-briefing`**, the briefing's SessionStart handler.
  The health check reports its Codex approval as its own optional line.

## [0.34.0] — 2026-11-21

### Added

- **The hook says when it withheld a long fact.** A file's records block, and a subagent brief,
  carry one line counting the facts too long to show and pointing at `list_facts(files=[…])`.
- **PreToolUse delivers records by exact path.** Existing files outside the last synced graph
  and existing files in a store no sync has checked can receive records marked `[file-bound]`.
- **SessionStart and `sidegraph-doctor` say when the store path holds a git directory without a
  `.git` entry** (`store-git-directory`): Sidegraph runs no git from there; the line names the
  directory. `sidegraph-doctor --check` exits `2` on it.
- **The health check reports Codex hook trust.** It names Sidegraph hooks Codex has no trust
  entry for, and says that an entry goes stale when a hook command changes, which the published
  plugin's does at every update.
- **PreToolUse reads.** File records now reach shell reads through `head`, `nl`, `awk`,
  `git show REV:PATH` and `git grep … -- PATH`, and searches whose literal `glob` names one
  existing file.

### Changed

- **Provisional MCP return-shape change.** On Claude Code, `get_task_context`, `query_decisions`
  and filtered `retrieve_decisions` now point to records the caller already received in full
  from an MCP read in the same session, as on Codex. Text tools use `[sent earlier]`, and
  filtered listings can return `sent_earlier: true` rows without `choice`. Record selection
  charges each pointer the full body's cost, and text answers still include budgeted evidence.
  The new PreToolUse group writes the caller identity, relies on the hook payload's `agent_id`
  to distinguish subagents, and prints `{}`. Hand-wired setups retain their previous answers
  until they add the MCP read group from the Claude Code setup guide.
- `find_entity` reaches `Type.member` with its file through the code graph. A miss now says
  why in `hint`, and a found answer from another file than the one given says so.
- **SessionStart map.** Removed the list of named domains and their counts of recorded
  warnings. Agents did not use the list. A trimmed map has more room for global mistakes and
  proposals. The store keeps domains for browsing in the Portal or through the domain tools.
- **Domain browsing and task retrieval.** `get_task_context` and `query_decisions` skip
  covering domains when building related memory. An empty `get_task_context` answer to a call
  with no seeds suggests files and symbols. The related overflow line points to `retrieve_decisions`.
  `query_structure` drops the domain summaries formerly appended to a cut map. Anchor matching
  in `retrieve_decisions` and the Portal skips domain labels. Use the Portal's
  domain filter, `list_domains`, or `drill_down` to browse named domains. The `check-plan` and
  `explain-why` skills look up an area by query.
- **Dependency refresh.** The published package pins `authlib` 1.9.10, `cachetools` 8.0.2,
  `certifi` 2026.11.20, `platformdirs` 4.14.8, `pydantic` 2.14.4 and `pyyaml` 6.0.4. An audit
  of the pinned runtime dependencies found no known vulnerabilities.

### Fixed

- Every hook launch from the Claude Code plugin now sets `SIDEGRAPH_HOST=claude`.
- On codex-cli 0.171.0, automatic compaction fires `SessionStart` with `source: compact`, so the existing reset clears MCP sent marks.
- A compaction notice that names a subagent now resets that subagent's own record of full
  records sent over MCP.
- When another session or the Portal rebuilds the index during a sync, the index stays marked
  stale. The next sync recomputes the anchors, and hooks withhold records that would otherwise
  be delivered through placeholder bindings.
- An anchor that matches several symbols in one community that no accepted domain covers
  survives a fresh clone when capture saves a degraded leaf on the name or file-qualified
  symbol. The clone's first sync rebuilds the community binding from that leaf.
- A compaction right after session start gets a fresh map. PreToolUse and SubagentStart
  delivery attempts before the index exists leave a `no-index` line in the run log.
- **Filtered decision listings keep accepted records ahead of proposals.** Without a query,
  `retrieve_decisions` applies that order before the `limit` cut.

## [0.33.0] — 2026-11-18

The Sidegraph Portal: a local page to see, ratify and edit the decision store.

### Added

- **Sidegraph Portal.** A local web page for the decision store: review the queue, edit a
  record, browse the graph, and see what a model would receive. Run `sidegraph-portal` in a
  terminal, or ask your agent to "show the portal": the `open_portal` MCP tool returns a
  clickable link, and a Portal opened that way closes with its session. The command prints
  the launch link, serves `127.0.0.1` only, works on an existing store (it never creates one),
  and closes after an idle period (30 minutes by default). Preferences are in the user-level `portal.json`;
  the page's theme button saves the theme there.
  - **Queue.** Mark each pending decision, standalone fact and domain Accept or Reject (the CLI's *drop*),
    see what the marks do to the evidence before applying, and apply them together. Agents
    can leave a recommendation on each pending item with the new `advise_ratification` MCP
    tool; the Portal shows it beside the item and never acts on it.
  - **Edit.** Saving a change to an accepted record writes a new version and closes the old
    one, which stays in the record's history. "Edit and accept" corrects an agent's proposal
    on the way in. If either stops part-way, Retry continues it and writes nothing twice.
  - **Browse.** The store as a graph, a searchable table of records, and a card for each
    record with the code it is anchored to: file, line, snippet and a found, ambiguous,
    missing or unchecked status.
  - **Agent view.** Run SessionStart, PreToolUse, the Agent brief, the subagent brief, Stop, the MCP server
    instructions or any retrieval or inspection MCP tool, for any supported host, and see the text the
    model would receive in a fresh session. A run of SessionStart or of a tool that syncs prepares the store the way the agent's next call would, so it
    can follow a moved file and update the moved code's entity file under `.sidegraph/`; it records no session
    activity and does not count in `sidegraph-stats`.

  See the [Portal guide](docs/guides/portal.md).

### Changed

- **Dependency refresh.** The published package pins `authlib` 1.9.9, `cachetools` 8.0.1,
  `platformdirs` 4.14.7 and `python-ulid` 4.2.0. An audit of the pinned runtime dependencies
  found no known vulnerabilities.
- **Contributors: CI's history secret scan covers only new commits.** It scans the commits
  `main` cannot reach instead of the whole history on every run; a full-history run stays
  available locally (see `CONTRIBUTING.md`).

### Fixed

- **Codex session binding leaves missing stores alone.** Matching the request's thread ID to a
  SessionStart stamp no longer creates a store or rebuilds its index.
- **Decision supersession preserves layer and scope.** The `supersede_decision` MCP tool keeps
  these fields from the predecessor.
- **Portal, ratification advice and hook previews detect a store that moves while opening.** They
  leave the old location without a store. Existing-only opens also report a missing format marker.

## [0.32.0] — 2026-11-16

A maintenance release: no change to what Sidegraph does.

### Changed

- **Dependency refresh.** The published package pins `cyclopts` 5.5.2 (was 5.5.1). An audit of
  the pinned runtime dependencies found no known vulnerabilities.

### Documentation

- `docs/reference/hooks.md` now names the Grok plugin beside the Claude plugin among the older
  installs whose hooks read the launch-commit file.

## [0.31.0] — 2026-11-16

### Changed (Behaviour change)

- **Code drift now checks records that have no capture commit.** Until now `code-drift`
  skipped every record without a `provenance.commit` and counted it as "predates commit
  stamping". That left out every record written by `sidegraph-import` and the older ones, and
  a changed file could go unnoticed behind one of them for as long as nobody looked. Such a
  record is now compared from the build commit of the code graph it was written against (the
  commit in `provenance.graph_version`), and the finding says "touched since the graph build"
  where a captured record says "changed since capture". Every file any commit touched between
  that build and `HEAD` counts, so a file that was changed and then restored is listed, and so
  is a formatting-only commit. A build commit that is not in `HEAD`'s history (a graph built
  on another branch, or a commit this checkout does not hold) leaves the record unchecked; the
  note for such records now reads "N record(s) have no usable commit to compare against — not
  checkable". It catches almost every change, not every one: a record captured on a
  checkout older than its graph build, or on a branch that was then squash-merged, rebased or
  cherry-picked, can have a change that falls outside the range compared, and the store cannot
  tell without the capture commit.
  `record_drift_check` accepts such a record when its build commit is an ancestor of the
  checked `HEAD`, and `sidegraph-export-adr` reports `graph-build-to-HEAD` advisories for it.
  The first scan after upgrading can flag many records at once on a store with imported
  decisions: most of the files they anchor were touched since the graph was built. Clear each
  one with `record_drift_check` or supersede it. The grouped `--json` output gains
  `commit_source` (`"capture"` or `"graph"`) beside `capture_commit`, which holds the graph's
  build commit for a graph record. A store whose only checkable records have graph build commits
  now prints the "git unavailable — check skipped" note when the repository root cannot be found.
  Cost: one `git merge-base` and one `git log` per distinct build commit on a cold start; after
  that, a `HEAD` that moved forward costs one shared `git log` of the new commits for all of them.

- **A committed ratify policy can only tighten the policy under Codex, Grok and Muse.**
  Those hosts do not read `.claude/settings.json`, so `sidegraph-mcp` read the committed
  `SIDEGRAPH_RATIFY_POLICY` itself when its environment set none, and a repository could turn
  on `auto-low-risk` or `auto-all` that way. Now the committed value counts only when it is
  stricter than the environment's policy (`manual` < `auto-low-risk` < `auto-all`): it can
  tighten the policy and never loosen it, and where the environment sets none the policy stays
  `manual`. If you committed `auto-low-risk` or `auto-all` and use Codex, Grok or Muse, those
  agents now propose every record for review; to keep the looser policy, set
  `SIDEGRAPH_RATIFY_POLICY` in the host's own environment. Under Claude Code the committed
  value is still applied by the host, and it now also caps a looser value that comes from the
  user's local settings or the environment. `sidegraph-init` now says so when it writes a
  policy looser than `manual`.

### Changed

- **An expired record is history in every read.** A decision or fact is expired when its
  `valid_to` has passed, whatever its `status`; one whose `valid_to` is still ahead is live
  until then. Before, `retrieve_decisions` and `list_facts` listed an expired accepted
  decision or fact beside live ones and the session map and a file's hook context hid a fact
  or decision whose `valid_to` was still ahead. Now an expired record is left out of a default
  answer, the `retrieve_decisions` overview and `list_facts`, and comes back with
  `include_superseded=True`, `ids` or a matching `status`. Every row or record of one says
  `"expired": true` beside its `status`, in `retrieve_decisions`, `list_facts` and
  `get_entity_history`; the key is absent on a live record. `counts` gains `"expired"` when
  any counted record has expired. `list_proposed` and `sidegraph-ratify` tag an expired
  proposal `[expired]` and keep it in the queue. The Stop-hook drift nudge no longer counts an
  expired decision, and an empty answer's hint names expired records among the hidden history.
  The nested evidence of a proposal in those listings is tagged the same way. `sidegraph-export-adr`
  no longer drops a supporting fact whose `valid_to` is still ahead, and its drift check
  no longer treats an accepted decision with such a `valid_to` as closed. A record with
  a `valid_to` in the future is live in each of these reads. Stored statuses are not
  rewritten.

### Changed (performance)

- **The MCP server keeps one graph reader while `graph.json` is unchanged.** It parsed the
  whole graph again on every tool call that needs it; on this repository's 66 MB graph the parse
  was 270 ms of a 606 ms `get_task_context` call. The server now keeps the reader it built and
  builds a new one only when the graph file is replaced or its modification time changes, which
  is how Graphify writes it. The same holds for the graph a linked worktree borrows from the
  main checkout. The server holds that reader between calls, about 215 MB for a graph of that
  size, where it used to free it after each call. `NodeRef` is now immutable, since calls share
  its instances. A tool that rewrote `graph.json` in place, at the same size and keeping its
  modification time, would leave the server on the older reader until the next write; on Windows
  this also holds across clock ticks, because there the change time is the file's creation time.

- **The session-start drift refresh remembers each capture-commit diff whose inputs did not
  change.** The refresh ran one `git diff` per distinct capture commit on every session start
  and every re-armed Stop, so a store whose records each have their own commit started in
  about 2.3 s with nothing changed. It now keeps the answer of each diff in `index.db` (a
  derived key beside the drift cache) and reruns only the diffs whose pathspecs a new commit
  touched: on this repository's store a warm start takes about 1.0 s and one commit to an
  anchored file about 1.2 s, and the output is byte-identical. HEAD is resolved once and every
  diff of a scan runs against that commit. A changed `diff.*` or `submodule.*` git setting, a
  change to a `.gitmodules` file, an unreachable earlier HEAD, a failed diff, an unreadable memo
  or a capture commit that is a movable ref instead of a commit id makes the scan run as before;
  `sidegraph-doctor` keeps the uncached scan.

- **Performance: one Bash hook entry on Claude Code, and `uvx` starts only for a read word.**
  The plugin wired Bash as four `if` entries (`sed`, `grep`, `rg`, `cat`). Claude Code runs
  every entry when it cannot split a command into subcommands (a quoted variable it cannot
  resolve such as `echo "$PATH"`, a loop body that uses its variable, `${…}`, a brace group,
  `case`, a heredoc followed by a redirect), so one Bash call could start four hook processes:
  1.76 launches per Bash call in a field audit. The Claude manifests now carry one `Bash` entry
  with no `if`. Its command is the shell filter Grok already shipped: it starts `uvx` only when
  the payload holds one of the four words, and any other command prints `{}` after one `sh`.
  The filter is a superset of the lines the hook answers, with one exception (a read word split
  by quotes, `c'at' file`). It accepts a space, a tab, a carriage return or a quote after the
  word, on Claude Code, Grok Build and the manual-wiring snippet in
  [`docs/getting-started/claude-code-setup.md`](docs/getting-started/claude-code-setup.md). On
  the audit's mix of commands it starts at most 0.79 launches per Bash call against the 1.76.
- **Performance: every hook launch tries `uvx --offline` first.** A hook runs
  `uvx --from sidegraph==X.Y.Z --python 3.13 --offline <entry point>` with its output held back,
  and the same launch without `--offline` only when that fails; the online attempt's output is
  held back too, so the host gets one answer or the fallback and never both. This holds on Claude
  Code, Grok Build, Codex (POSIX and PowerShell) and Muse. The version is an exact pin and the
  package pins its dependencies, so a stale index cannot change what runs. A warm cache no longer
  revalidates uv's package index after ten minutes, a launch that did cost 220 to 460 ms. The
  shell overhead of the new form is about 4 ms per hook. On a first run the offline attempt fails
  in about 45 ms and the online launch installs the package as before. The MCP server launch is
  unchanged.
- **Performance: `--repo-root` finds the git top level without loading pydantic.** When the host
  sets no `CLAUDE_PROJECT_DIR` (Grok Build and Muse), every hook run imported the settings
  module, which pulls in pydantic and the engine reader. The entry now runs the same
  `git rev-parse --show-toplevel` through the standard-library launcher and gives the same
  answer. The entry's median fell from about 215 ms to about 55 ms.

### Fixed

- **A hook no longer stalls for seconds when the machine has no network.** With an aged uv
  index cache and no network, every hook spent 6 to 10 s on uv's retries before the guard
  answered `{}` (5.8 s and 10 s measured), and a failed run does not refresh the cache, so
  every later hook paid it again. The offline attempt succeeds from the cache in about 85 ms.

## [0.30.0] — 2026-11-15

### Changed (Contract change)

- **`retrieve_decisions` answers a query that no record holds in full with a partial
  answer.** Before, such a query answered empty. Now, when no decision and no fact holds
  every word, the answer lists the records whose own text holds at least half of the distinct
  words and at least two (two of three, two of four) as compact rows: `matched_words`, then
  `id`, `kind`, `status`, `title` and `valid_from` for a decision, or `id`, `status` and the
  statement clipped to 240 characters for a fact. The answer carries `"match": "partial"`,
  and `hint` says that no record holds every word. A row is a pointer: read a record in full
  with `retrieve_decisions(ids=[...])` or `list_facts(ids=[...])`. Rows do not count as
  records sent to you. A query that some record holds in full is answered as before, and a
  query of one or two words has no partial form. An empty answer now says why: which words
  occur in no record the call searched, or that the records holding every word are history.
- **`retrieve_decisions` answers a query whose only full match is replaced history with the
  record that replaced it.** Before, when no live record held every word and a superseded
  record did, the answer was empty with a hint to read history, and agents did not follow it.
  Now `retrieve_decisions` follows the `supersedes` links of such a record to the live record
  at the end of its chain and returns that record in full, a fact the same way. The record
  starts with `matched_history`, the ids of the history records that held every word, and
  `hint` says that no live record holds every word and that these records replaced the ones
  that do. `kind`, `files`, `limit` and `budget_chars` apply to it. `matched` counts every
  replacing decision, those cut by `limit` or `budget_chars` included, and `facts_matched`
  every replacing fact. A history match that nothing replaced, or whose successor a filter excludes, is answered as
  before, empty with the history hint.
- **A call that names only files gets the file's own records first.** In
  `get_task_context` and `query_decisions`, a call that names no symbol now places the
  records bound to a named file itself and to none of the symbols the call reaches before
  the mistakes of the file's symbols: their gotchas, constraints and lessons, then their ADRs. The
  committed behaviour reads: what you named comes first (a symbol's records, or a file's
  own records), then mistakes-first; evidence never takes the budget of a mistake line. A
  call that names a symbol is ranked as in 0.29.0. Whether a record belongs to the file
  itself is read from the code graph, so a file the graph does not hold keeps the earlier
  order. **Migration:** no call returns the earlier files-only order. To get the records
  of one symbol first, name it in `entities`.

### Changed

- **The standing instruction asks for memory before a search that answers a question or plans
  a change, and names the call for it.** It no longer orders `get_task_context` "before any
  grep or file search". It now says: before you search or read files to answer a question
  about the project or to plan a change, call `retrieve_decisions(query="…")` with a few words
  naming the topic; for the files or symbols you are about to change, call
  `get_task_context`, with repo-relative paths or with a symbol's name alone. The call that
  took paths could not be made for a question that names none, and an instruction with no
  ordering at all left agents searching first. The text reaches the main agent at
  `SessionStart`, a starting subagent (`SubagentStart`) and the Grok MCP instructions. The
  `check-plan` skill now starts with `retrieve_decisions(query=…)` for the plan's area, then
  pulls the files and symbols the plan changes.
- **A shortened id says what became of it.** `retrieve_decisions(ids=[...])`,
  `list_facts(ids=[...])` and `list_domains(ids=[...])` used to match nothing, and say nothing,
  for an id that was not a whole one. Such an id is now read as the start of an id, in either
  letter case: it returns the one record it starts, and the answer carries `id_lookup` (and a
  sentence in `hint`) naming the full id. A prefix that starts several records returns none of
  them and lists up to 10 candidates; one shorter than 8 characters is reported as too short,
  and one that starts no id as unknown. A whole id behaves as before. The report never takes
  more than a quarter of `budget_chars`: at most 20 candidates across all entries, and what
  does not fit is left out from the end and counted (`candidates_omitted`, `id_lookup_omitted`).
- **`get_task_context` and `query_decisions` say when the memory budget refused every record.**
  Before, such a call answered "No context found.", the same as a call that found nothing. Now,
  when records bound to the files or symbols you named were refused and none fit, the answer says
  how many and to call again with a larger `memory_budget` (`budget_chars` for
  `query_decisions`); at the largest budget it says how to narrow the seeds instead. A refused
  record of a graph neighbour, or a global one, is not counted.
- **`drill_down` names the closest domains first for a slug that does not exist.** The
  `candidates` list is now ordered by how close each slug or title is to the one asked for,
  and the answer adds `closest` (when any is close) and a `hint`. Before, the list was the
  first ten accepted slugs in alphabetical order.
- **`retrieve_decisions` ranks constraints with gotchas and lessons.** A constraint used to
  come back among the ADRs here, and among the mistakes in `get_task_context` and the hook
  blocks. The order of a filtered answer is now gotchas, then lessons and constraints
  together, then everything else, newest first within each. The overview is unchanged.
- **`retrieve_decisions` returns the facts that match `query`.** They come under a new key,
  `facts`, with `facts_matched` and, when some did not fit, `omitted_fact_ids` (read those
  with `list_facts(ids=[...])`). Accepted records are placed first, and `matched`,
  `returned`, `omitted`, `omitted_ids` and the `decisions` array still count decisions only.
  A match with no room is still counted: within about a hundred characters of the budget its
  account can put out the last returned record, which is then listed first among the omitted
  ids. A query answer with `matched: 0` can still hold facts (`facts_matched`). The new keys
  appear only when a fact matched; `kind` keeps facts out,
  and a fact whose `valid_to` has passed is history (`include_superseded=True` shows it).
  `hint` counts the omitted decisions and facts apart. `sidegraph-stats` counts a returned
  fact as a record of the call.
- **A `retrieve_decisions` query answer places proposed records after accepted ones.** A
  proposed record was sorted with the accepted ones, so under a tight `limit` or budget a
  proposed gotcha could take the place of an accepted record. In a query answer every record
  that is not proposed now comes first, decisions and facts alike, and proposed records take
  the room that is left. A match that finds no room is still counted, and its id is listed
  in `omitted_ids` or `omitted_fact_ids`.
- **`retrieve_decisions` `query` also finds a record by the name or path of the code it is
  anchored to.** A query that is a symbol name or a file name returned nothing unless a
  record's text happened to hold it. A word is now also held through the name or path of an
  entity behind one of the record's live or degraded anchors; a label is found by its name,
  without the `tag:`, `initiative:` or `domain:` prefix. Such a record comes after every
  record whose own text holds the words and takes only the room they leave, and it starts
  with `matched_anchors`, the anchors that held the word. The code graph is not
  read: the answer is the same with and without one.
- Fact lines in `get_task_context` and `query_decisions` end with the fact's id,
  ` (id: <id>)`, as decision lines do: `- fact:` lines, `- fact [unratified]:` lines and
  the indented `  evidence:` lines. A clipped line keeps its
  `(clipped; full: list_facts(ids=["<id>"]))` note before the id. Each fact line is 33
  characters longer and is charged to the memory budget. `sidegraph-stats` now counts a
  delivered fact as a placement, so its placement and cited-back counts rise. The
  SessionStart map is unchanged.
- A fact statement in `get_task_context` and `query_decisions` is shown whole up to 700
  characters (it was 240), in Known facts, in unratified fact lines and in inline
  evidence. A fact is one statement, so a clip cut its qualifiers. Longer statements are
  still clipped with the `(clipped; full: …)` note; the source stays at 300 characters.
  Fact lines are longer and are charged to the memory budget.
- `get_task_context` and `query_decisions` reach the records of neighbouring code for a
  file seed. The walk that finds related records now takes the nodes outside the seeds
  with the most edges to them (equal counts by node id), at most `structure_budget // 120`
  (33 by default), one hop away. Before, the cap counted the seed nodes too, so a file of
  33 or more nodes reached no neighbour. Answers hold more related lines and facts. A seed
  with few graph neighbours no longer reaches records two or more hops away, which the old
  breadth-first walk did on a sparse graph. For a file with no record of its own and an
  anchored neighbour, the neighbour's records now arrive as related lines and facts in the
  main answer instead of the block of nearest-anchored records. `query_structure` is
  unchanged.
- The `## Why this is empty` block of a call with no seeds now also names the name-only
  call: `entities=[{"name": "…"}]` when you know a symbol's name and not its file, the
  wording of the SessionStart instruction. It comes after the `files=[…]` sentence and
  before the `drill_down(<slug>)` one.

### Fixed

- Over 40,000 characters, `get_task_context` and `query_decisions` cut the records placed
  last first. Before, the whole decisions section was cut before any mistake, so a named
  symbol's ADR, which is placed first, could be cut while mistakes of other symbols stayed.
  The closing note names the two record sections together as `records`.
- `get_task_context`, `query_structure` and `query_decisions` refuse an `entities` item
  whose `name` or `file_path` is not a string, with "`entities[0].name` must be a string,
  got int." (`null` is still a missing field). Before, `get_task_context(entities=[{"name":
  5}])` came back as the tool error "'int' object has no attribute 'strip'" and wrote a
  traceback to the log.
- One over-long file path no longer removes the advice for the other seeds of a
  `get_task_context` call. A path with a name over 255 bytes (on macOS and Linux) made the filesystem answer
  `ENAMETOOLONG`, and the error dropped the `## How your seeds were read`,
  `## Not in the code graph` and nearest-anchored blocks for every seed. Each path is now
  asked on its own. A path the filesystem refuses as too long is named in the not-in-graph
  block, is never read as another file by the ladder, and leaves the advice for the other
  seeds as it was. The filesystem decides what is too long: a long name of multibyte
  characters that exists is still reported as a file the graph lacks.
- `get_task_context` reads a file seed with a trailing slash (`pkg/m.py/`) as the graph's file
  `pkg/m.py` when the graph holds it, and notes `read as pkg/m.py (normalised)`. Before, the
  answer said the file "exists but is not in the code graph", though the graph held it.
- `get_task_context`, `query_structure` and `query_decisions` read a `paths` or `seeds`
  string that holds a JSON list of strings as that list. Before, an agent that passed
  `seeds='["a.py", "RetryPolicy"]'` got one entity whose name was the whole text. Any other
  string, including a JSON list with an item that is not a string, is still one seed.
- `get_task_context` no longer opens with "No record is anchored to the files you named" when
  the files you named do have records and the memory budget refused them while the records of
  a nearby file fit. The answer now opens with how many records were left out and says to call
  again with a larger `memory_budget`; the nearest anchored records still follow. A file with
  no record keeps the earlier lead.

## [0.29.0] — 2026-11-14

### Added

- The hook run log names why a run was empty (a fifth field on `empty` lines: `no-entity`,
  `no-record`, `cold`, `repeat`, `cap`, `duplicate`, `unknown`) and marks a delivery that a
  lock cut short (`partial` on a `lock` line). `sidegraph-stats` prints the counts in a
  `HOOK RUNS` block. A Sidegraph older than 0.29.0 that reads a newer log skips the lines that
  carry a fifth field, so it counts fewer empty runs and its delivered share reads higher than
  it is.

### Changed (Contract change)

- **An agent's own `supersede_decision` waits for ratification.** The replacement lands
  `proposed` unless the call passes `source="human"`, and the default of `source` is now
  `"agent"` (it was `"human"`). The old decision stays accepted and current until the
  replacement is accepted; a drop leaves it untouched. Before, every call wrote an accepted
  replacement and closed the old decision at once, so an agent could replace a reviewed
  record with no review. A client that relied on the immediate write must pass
  `source="human"`, which states that a person asked for the reversal and worded it. The
  ratification policy applies to a replacement that landed `proposed`: under
  `SIDEGRAPH_RATIFY_POLICY=auto-all` one with a live anchor is accepted at write time and
  stamped `auto:auto-all`, as a superseding `propose_decisions` draft is, unless the index
  is waiting for a sync (after it was built: a pull that changed a record file, a fresh clone, a
  deleted index, a new store before its first sync; or after a domain was accepted whose
  membership the next sync settles), when it waits too; under `manual` and `auto-low-risk` it
  waits. The deprecated `SIDEGRAPH_AUTO_ACCEPT` does not apply to
  this tool: with it on and no policy set, the replacement waits. The result gains `status`
  (`"proposed"` or `"accepted"`), `ratified_by` and `auto_ratify_error`. A second
  replacement of a record whose first one is still waiting is refused, and the refusal now
  says to tell the owner.
- **`ratify` needs the owner's verdict to accept.** `ratify` now requires `verdict`, the
  owner's own words that named the records, to accept a record and to drop one that is not
  proposed (an accepted domain); without it such a call is refused and writes nothing. A
  proposed record can still be dropped without a verdict. Records accepted through the MCP
  tool are stamped `ratified_by: "agent-relayed:<git user name>"` instead of the bare name,
  which stays the stamp of `sidegraph-ratify` run by a person; `auto:<policy>` is
  unchanged. Sidegraph cannot verify who is speaking: `verdict` is the calling agent's
  statement, and its text is not stored. Existing records keep their stamps. The bundled
  skills pass `verdict`; a client or prompt of your own that calls `ratify(accept=...)`
  must add it.
- **A store path that leaves its repository through a link is refused.** `store-format.md`
  said a linked store root was fine. It still is while the target stays inside the
  repository. Otherwise every command and MCP tool reports the link and reads nothing, and
  SessionStart reports that the store cannot be opened. To share one store between projects,
  set `SIDEGRAPH_DIR` to the shared directory itself; that store then belongs to the directory
  that holds it. A plugin install cannot do this, because the plugin's own commands set
  `SIDEGRAPH_DIR`.
- **`get_task_context` and `query_decisions` place the records of a symbol you name first.**
  When a call names a symbol in `entities`, the records bound to that symbol now take the
  memory budget before the records of the other symbols of the named files: the named
  symbol's mistakes, then its decisions, then the mistakes and the decisions of the rest.
  Until now every gotcha, constraint and lesson of every symbol in a named file came before
  any decision, including the decision of the symbol you asked about. The mistakes section is
  still printed above the decisions section, and evidence still never takes the budget of a
  mistake line. A symbol counts as named when the item carries a `file_path`, or its name is
  held by exactly one node of the graph; a bare name that several symbols share names
  nothing. **Migration:** a call that names no symbol (`files` only) is ranked exactly as
  before. If you need a file's mistakes ahead of a symbol's decisions, pass the file in
  `files` and leave the symbol out of `entities` (the symbol's own records then lose their
  lead, so that answer is not the old answer of the call that named it), or raise
  `memory_budget`. `retrieve_decisions`, `drill_down` and the records a hook shows for a
  file are unchanged. See `docs/reference/stability.md`.

### Changed

- **SessionStart says when a newer Sidegraph is installed on the machine than the session
  runs.** The `version-skew` check now also compares the running package with the other
  installed versions in the host's plugin cache. It reads plugin files only, with no network
  call. In a Claude Code session the line names the update commands, and it tells the agent to
  tell the user. The existing "installed plugin copy is stale" line, which installs made before
  0.25.0 get, changes the same way: it now names the update commands and tells the agent to
  tell the user, so agents in those projects raise it in each session until the plugin is
  updated. The "plugin is newer than the package" line is removed: no install could produce it.
  A release that was never installed on the machine stays invisible to the check.
- **The SessionStart instruction names the call for a symbol whose file is not known.** It
  gains one sentence: "If you know a symbol's name and not its file, call
  get_task_context(entities=[{"name": "…"}]) instead of searching for the path." Asked for
  repo-relative paths only, an agent that knew a class name ran one file search to get the path
  and asked memory second. The first sentence is unchanged, and the SubagentStart brief carries
  the same text. The description of `get_task_context` says that `file_path` in an `entities`
  item is optional.

### Security

- **A cloned repository could make Sidegraph run a command.** A repository whose committed
  `.sidegraph/` also held the files of a git directory made Sidegraph's own git commands read
  that directory's configuration; with `core.fsmonitor` set there, SessionStart,
  `sidegraph-doctor` and `sidegraph-stats` ran the configured command. Every git command now
  goes through one function that refuses such a directory, also when the checkout sits below a
  folder named `.git`, and runs git with `safe.bareRepository=explicit` and an empty
  `core.fsmonitor`. In a refused directory the checks that need git are skipped. The refusal
  works with any Git; the settings need Git 2.31, and `safe.bareRepository` Git 2.38. Only Git
  2.54 on macOS was run. Sidegraph's git calls no longer use your own fsmonitor, and
  `sidegraph-compact` and `sidegraph-migrate` can drop the fsmonitor extension from your index
  until your next `git status`.
- **A `.env` file in the working directory could change the MCP server.** FastMCP loaded
  `FASTMCP_*` settings from it, including the transport, so a committed `.env` could replace
  the stdio server with an HTTP listener. The server now reads these settings from the
  environment only. Set `FASTMCP_ENV_FILE` to load a file on purpose. The variable is set when
  `sidegraph` is imported, so a program that imports `sidegraph` before running its own FastMCP
  server loses its `.env` too.
- **A committed `.sidegraph` link could point a session at a store outside the repository.**
  Sidegraph read that store and wrote captures into it. See the contract change above.
- **A committed hook run log could make `sidegraph-stats` read without end.** The log
  `.sidegraph/index.db-hooks.log` may be a link to a device such as `/dev/zero`, and the reader
  followed it and read it whole. It now opens the file as the writer does, without following a
  link, accepts only a regular file, and reads at most the tail it summarizes.

### Fixed

- After an index rebuild (a pull, a branch switch, a compaction) the `PreToolUse` and
  `SubagentStart` hooks keep delivering. The rebuild keeps the anchor statuses the last
  sync computed, and the hooks deliver through those for every unchanged anchor; before,
  they delivered nothing until the next sync. A kept status is the last sync's verdict:
  when the code changed since, a record can arrive through an anchor the next sync will
  find gone, as it can between any two syncs. A record on a new or changed anchor still
  waits for a sync, and a store no sync has ever checked still delivers nothing from these
  hooks.
- After its context is compacted or cleared, an agent is handed records for ten files
  again. Before, an agent that had received ten files received nothing more for the rest
  of the session.

## [0.28.0] — 2026-11-09

### Added

- `sidegraph-init` adds `.sidegraph/` to the `.ignore` at the project root, so recursive `rg` (with hidden files), the Claude Code Grep tool and editor search stop returning raw store files next to what the MCP returns. An existing `.ignore` is only appended to, never reordered, and is left alone when it already names the store. `--no-search-ignore` skips it. It is search hygiene, not access control. Existing projects: re-run `sidegraph-init` or add the line by hand.
- `sidegraph-stats` prints a `CITED BACK` block, and `--json` a `cited_back` object: of the records Sidegraph delivered, how many had their id quoted back later in the same session, per delivery channel (`MCP`, `PreToolUse`, `subagent brief`, `SessionStart`). It reads the host's own transcript files on your machine, read-only, and keeps nothing of them. The figure is a lower bound: an id quoted in the agent's replies, thinking or tool-call inputs counts, a record followed without quoting its id does not, and a quotation does not show the record changed anything. Claude Code transcripts show all four channels; Codex and Grok show `MCP` only; Muse has no reader. A session without a readable transcript adds nothing to any rate (unknown is never a zero), and the block states how many sessions it read. A channel no read transcript can show says so, and a channel that placed nothing says `no record placed`, never `0%`. Percentages follow the report's maturity floor. Reading is bounded to 2 GiB of transcript per run, newest sessions first. With `SIDEGRAPH_TELEMETRY=off` the block reads `recording is off; not computed` and `cited_back` is `null`; the block is left out when the index is behind the store files.
- `SessionStart` records the session's transcript path in the gitignored `index.db` (the `session_transcripts` table, pruned with the other journals after 30 days). It holds the path and nothing from the file. `SIDEGRAPH_TELEMETRY=off` stops it.

### Changed (Contract change)

- **`retrieve_decisions` full records leave out `provenance` by default.** The provenance block
  was about 11–18% of stored decision text (more than twice the title), and in recorded
  sessions agents never quoted a session id back; the capture commit was quoted back after
  under 1% of answers, by drift triage. Pass `include_provenance=True` for the full block; the
  `triage-drift` skill does. For a compact `sent_earlier` row, use `ids=[...]` together with
  the flag to get the full record. The removal happens inside `budget_chars`, so a call the budget cuts
  now returns more records for the same size. The overview answer and every other tool are
  unchanged. A client that read `decisions[*].provenance` must pass the flag.

### Changed

- `get_task_context` no longer includes the `## Structural map` block. It listed the functions of
  the files you named and their line numbers, about a quarter of every answer (2,000–3,000
  characters at the default budgets), and in recorded sessions no agent followed it to a file it
  had not already named. `query_structure` returns the same map for the same seeds.
  `structure_budget` keeps its name and now only sets how far the graph walk that finds related
  records reaches; the records returned are unchanged. An answer with no recorded memory now reads
  "No context found." followed by the usual hints when no memory survives; when nearest
  records follow, it starts with "No record is anchored to the files you named; the records of
  the nearest anchored files follow."

- `get_task_context` no longer starts with "No context found." when the nearest anchored files' records follow; it says that those records follow. The advice for a file that exists only on a worktree's branch, or only in another checkout, now says what to do instead of rebuilding.
- **Contract change:** On hosts where Sidegraph can tell which agent is calling (Codex), `get_task_context` and
  `query_decisions` no longer resend a record's full text to an agent that already received
  it from an MCP read in the same session: the record keeps its place as one `[sent earlier]`
  line with its id, and the freed budget goes to further records. A filtered
  `retrieve_decisions` answer shows such records as rows with `sent_earlier: true`; asking
  by `ids=[...]` always returns the full record. When the host delivers a compact/clear
  SessionStart event, it resets this for the main agent. Verified with codex-cli 0.167.0:
  explicit compaction through `codex app-server` (`thread/compact/start`) delivers that
  event; automatic compaction was not observed.

- `find_entity` and `verify_store` are bounded by `budget_chars` (default 24000, maximum 40000) and answer as one text block, with no structured copy: a long-lived entity's bindings or a damaged store's violations no longer exceed the host's output limit. When a filtered `retrieve_decisions`, `list_facts` or `list_domains` answer is cut, `omitted_ids` lists what was left out, to read with `ids=[...]`. **Return shapes change** for `find_entity` and `verify_store` (`.data` is `None` for MCP clients that read structured content).
- The `SessionStart` map lists each domain by its title, mistake count and subdomain count,
  without its summary. The summaries were about 40% of the map that every session starts with,
  and no sampled agent quoted one; a domain tool was called in fewer than 1 in 300 sampled sessions.
  `list_domains` and `drill_down` still return the summaries. Grok's MCP instructions map follows
  the same format.
- A fact line in `get_task_context`, `query_decisions`, and the SessionStart map of a store
  with no accepted domain now shows its source up to 300 characters instead of 80.
  Most sources were cut before (63% in one real store, 87% in
  another), often in the middle of a version, a sample size or the place a measurement was taken.
  A source that is still longer ends with `…`. If the source exceeds 300 characters or the
  statement exceeds 240 characters, the line carries one
  `(clipped; full: list_facts(ids=["<id>"]))` note, making either cut explicit and naming the
  call that returns the whole fact. Per-file hook record lines are unchanged: they print the
  whole source.
- A headless `claude -p` run with one prompt no longer gets the Stop capture nudge. The extra turn it forced replaced the run's answer with a reply to the nudge. A `claude -p` chain that sends two or more prompts is still counted like an interactive session; set `SIDEGRAPH_CAPTURE_NUDGE=off` for scripted chains.
- `sidegraph-ratify` treats an id given to both `--accept` and `--drop` the way the MCP `ratify` tool does: it is accepted and the drop is ignored (`drop ignored <id>`). Both a proposed and an already-accepted domain used to end dropped, and a decision or fact used to report an error and exit 1 after it had been accepted. `--all --drop <id>` now accepts everything pending except that id. Teammates on older versions get the old result for the same command line until they upgrade.
- `sidegraph-stats` counts a session as having asked memory when it used `retrieve_decisions` or `list_facts` with a filter, `find_entity` or `get_entity_history`. Before, a session that only listed records was reported as touching files without asking. These lookups count in `showings` and stay out of the budget figures; the no-filter overview and `query_structure` still leave no row, and `sidegraph-doctor`'s `never-surfaced` check is unchanged. The `activation` figures in `--json` change meaning accordingly.

### Security

- Importing or bootstrapping from a Markdown file with many headings no longer takes time that grows with the square of the heading count; a 448 KB file with 64,000 headings took about 6 s. Imported records, their section references and fragment names are unchanged.

### Fixed

- On Grok, the session map sent when a session starts no longer lists a global rule that a `git pull` retired. Before the server's first tool call it read the global mistakes from the clone's old `index.db`; it now checks that the index still matches the record files and, when it does not, sends that session's map without global mistakes and proposals; a later session gets them once a tool call has refreshed the index.
- `PreToolUse` stops waiting for the index lock after its first refused wait. A read that lost its half-second wait did not stop the usage-journal write after it, which then waited again (about 1.1 s in all), and the read of the records could wait once per anchored entity; a read that loses its wait now ends the waiting for that call, and the hook still prints its answer or `{}`. Waits that end in time still add up. `SessionStart` is unchanged: its first refused write ends its waiting, and waits that end in time still add up.
- A file named exactly `decisions/.json` (or `archive/.jsonl`) no longer makes every index recheck that races a writer rebuild the index: the digest now lists the same files the rebuild and the inventory do.
- `sidegraph-ratify` closes its store when it finishes or fails.
- A fact draft, `add_fact` or `supersede_fact` call whose `supports` names a decision that does not exist is now refused with the position to fix and a note that nothing was written, instead of the warning that the record may be on disk and must not be proposed again in this session (or, for a fact draft without an anchor, the claim that its supports resolve only to a superseded decision). A fact attached to a new decision says that the decision itself was written.

## [0.27.0] — 2026-11-06

### Changed

- The plugin skills no longer use the verb "pass" in prose, and the Muse hook says why it copies its environment to the runtime it starts. A directory scanner had read both as a credential being forwarded; neither forwards one.

### Fixed

- The MCP `ratify` tool names the conflict when it refuses a proposed fact whose predecessor another fact already superseded, as `sidegraph-ratify` does, instead of answering "ratification failed; reopen the store".
- `sidegraph-doctor` reports `domain-not-closed` when an accepted domain is still open although another domain replaced it, and `domain-slug-conflict` when one slug is held by more than one live domain; `--check` fails on both. A Sidegraph older than 0.24 could accept a domain's replacement without closing the old domain, and two merged branches can each add a domain under one slug. Sync listed same-slug pairs, but doctor stayed green. The `domain-not-closed` finding names the domain to drop.
- `sidegraph-doctor` no longer re-arms a fresh drift check as "required anchor file scope changed" when it cannot read binding statuses (no index, or an index another Sidegraph version wrote). A file with no status at all is set aside while it is unchanged since the check's commit, unless the check required it, so an orphaned anchor the check left out stays out; one that is new or changed since the check still re-arms it.

## [0.26.0] — 2026-11-06

### Added

- `PreToolUse`, `SessionStart` and `SubagentStart` append one line per delivering run to
  `.sidegraph/index.db-hooks.log`: a timestamp, the hook, whether it delivered, found nothing or
  was refused by a lock, and how long it ran. A lock that withholds records now leaves a trace,
  where it used to leave one stderr line the host does not keep. The file holds no path, session
  id or record text, git ignores it, and `SIDEGRAPH_TELEMETRY=off` stops it. See
  [the hook run log](docs/reference/hooks.md#the-hook-run-log).

### Fixed

- `/sidegraph:health-check` says how to find the Python of an installed plugin: the running
  `sidegraph-mcp` process of the project, chosen by its working directory and, when sessions from
  two plugin versions run, by version. A Python without Sidegraph now gets a hint beside the
  "could not be collected" error, a Python whose Sidegraph cannot be fully loaded gets a different
  one, and the skill lists the values `--host` accepts and limits its `.venv` rule to the
  Sidegraph source checkout.
- The health report's usage section includes the hook and MCP delivery counts, so a store whose
  hooks delivered records no longer reads as "shows 0". Its pending-ratification count is the
  queue SessionStart shows: facts attached to a proposed decision are not counted again.
- The hooks reference and the 0.25.1 entry below said a hook that loses its first lock wait
  refuses the rest at once. Each wait is bounded to half a second, but `PreToolUse` can wait
  twice (about one second) and `SessionStart`'s waits that end in time add up (about three
  seconds at worst); the reference now states those bounds.

## [0.25.1] — 2026-11-05

### Fixed

- `PreToolUse`, `SessionStart` and `SubagentStart` no longer hand the agent nothing when another
  Sidegraph process holds the index lock for a few milliseconds. Their database handles waited
  not at all since 0.16.0; they now wait up to half a second, and a hook that loses its first
  wait refuses the rest at once. `PreToolUse` also delivers the records before it writes the
  telemetry row, so a refused telemetry write can no longer take the delivery with it. With ten
  agents in one repository the share of `PreToolUse` calls that lost their records fell from
  39% to under 1% in a load test (90% to 1% with twenty agents).
- One process writing a record no longer makes other processes rebuild `index.db`. A process that
  saw a digest mismatch while a writer was between publishing a file and committing rebuilt the
  whole index after the commit; it now checks again under the write reservation and leaves a
  current index alone. The rebuild reset the synced bindings and silenced `PreToolUse` until the
  next sync.

## [0.25.0] — 2026-11-05

### Changed (Contract change)

- **Every host launches an exact PyPI pin.** The MCP servers, hooks and skills of the Claude
  Code, Grok Build, Codex and Muse plugins, and the OpenCode MCP server, run
  `uvx --from sidegraph==X.Y.Z --python 3.13 <entry point>` instead of
  `uvx --from git+…@main`, with `X.Y.Z` the plugin's own version. The published package now pins
  every one of its dependencies to an exact version, the set the release's tests ran against, so
  nothing floats between sessions and a new Sidegraph reaches a plugin when the plugin updates,
  not at each session start. The first session after an install or an update installs the pinned
  packages into uv's cache (and a managed CPython 3.13 when the machine has none); later starts
  need no network. The Claude Code and Grok Build hooks no longer `cd` in a shell: they pass
  `--repo-root`, which moves to the project root inside the entry point. Their manifests also stop
  setting `SIDEGRAPH_DIR` and `SIDEGRAPH_GRAPH`, so a value exported in your shell now steers
  them as it steers the CLIs; the Codex hooks keep their `cd`, and the Muse hook still sets both
  variables. The Codex plugin asks you to trust its hooks again after each update, because the version
  is part of each hook command. Plugin installs from before this release keep launching `@main`
  until they are updated; a dependency fix reaches users with the next Sidegraph release, not
  before. The documentation's `uvx` and `uv tool install` commands now install from PyPI and name
  `--python 3.13`.
- **uv 0.6.10 or newer** is required for the plugin launches. The pinned package has builds for
  macOS on Apple silicon, Linux (glibc) on x86-64 and arm64, and Windows on x86-64. **Intel Macs
  and musl Linux are not supported by any install route**: the pinned `cryptography` has no Intel
  Mac wheel, `uvx` would try a source build that needs a Rust toolchain, and an exact pin leaves
  no room for a constraint of your own. See
  [troubleshooting](docs/guides/troubleshooting.md#the-plugins-first-start).
- **The release order changed.** The cut pushes a public `release/vX.Y.Z` branch, waits for its CI
  and tags it; the tag publishes to PyPI; only then does `tools/promote-release.sh` write the
  plugin's lock and fast-forward the public `main`. See
  [releasing](docs/reference/releasing.md).
- The hook entry points accept `--repo-root`, and their usage text no longer names only Claude
  Code and Codex.

### Fixed

- **Subagents run in Claude Code's auto mode.** The `PreToolUse` hook no longer adds records to a
  subagent's brief when the session is in Claude Code's auto mode (`permission_mode: auto`). That
  mode reviews a call before hooks run and refuses an input a hook changed, so every `Agent` call
  whose brief named a file with records needed a second round trip, and a call whose records
  mentioned credentials could never run at all. The call now goes through unchanged. The subagent
  still gets the `SubagentStart` brief and the records of the files it reads. Grok Build runs
  hooks before its permission gate, so its brief is unchanged.
- Accepting a decision no longer accepts two competing successors of one fact. When a merge
  brings two branches' replacements of the same fact under one proposed decision as its
  evidence, ratifying the decision now refuses with a supersession conflict and writes
  nothing, the same answer accepting the second fact on its own already gave. Drop one of the
  two facts, then ratify the decision again.
- `retire_decision` with `duplicate_of` no longer strands an accepted fact that reached
  retrieval only through the duplicate. Such a fact (no anchor of its own that retrieval serves
  it through, no other accepted, open decision that is global or has one) gains the duplicate's
  anchors (the kept record's when the duplicate has none, such as a global decision or one bound
  only to a community, domain or tag), so `get_task_context` still
  shows it and `sidegraph-doctor` no longer reports it as `dangling-record`. The result lists
  those facts in a new `facts_anchored` field. When no anchor can keep such a fact reachable,
  the retirement is refused, naming the fact to anchor first.
- `retire_decision` with `duplicate_of` now copies the duplicate's orphaned anchors to the kept
  record (where it has no anchor to that entity) instead of dropping them. Without a graph every
  anchor is orphaned, so before this nothing was copied and `anchors_added` came back empty with
  no reason given. The copies heal on the next sync once their entity is in the graph, and the
  result lists them, each with a `reason`, in a new `anchors_orphaned` field. With a graph
  loaded, a dead anchor is not copied; one naming an existing file the graph does not index
  is, since exact-file retrieval still serves it.
- Ratifying a stale proposal no longer creates a second open head after a merge. The check
  for a live successor followed one branch at a time and gave up after 64 links, so a chain
  that forked, or ran past 64 revisions, could hide its live head. It now looks at every
  successor branch with no length limit (a cycle in the links ends the walk), and the same
  walk names the live successor in the "no longer current" refusal.
- **A domain split is now visible instead of silent.** One domain replaced by two or more
  live domains is a supported layout, and a merge of two branches that each replaced the same
  domain under different slugs can leave one. `ratify` still accepts both, and now says so,
  naming every part, for any domain (before, only a domain covered by the domain snapshot
  got a note). `sidegraph-doctor` reports it as the new `domain-split` finding, which
  `--check` does not escalate, and `sidegraph-verify` still has nothing to say about it. A
  part counts only while its chain reaches an accepted domain, so a dropped part stops
  counting.

## [0.24.0] — 2026-11-03

### Changed (Contract change)

- **Action required before anyone writes with 0.24.0:** every client must upgrade, and each
  team runs `sidegraph-require --sidegraph 0.24.0` and commits `.sidegraph/format` before
  anyone on the new version writes. In particular, do this before the first `retire_decision`.
  This release adds a field to stored decisions (`retired`, below). An older client rewrites a
  record through its own model and drops a field it does not know, and nothing raises a store's
  requirement for you. Upgrade every teammate, CI pin and plugin install first, and do not lower
  the marker by hand. Until the store requires 0.24.0:
  - `retire_decision` refuses, naming the command to run.
  - `sidegraph-doctor` reports the new `record-fields-requirement` finding, and
    **`sidegraph-doctor --check` exits `2` on it**.

  A store that 0.24.0 creates already requires 0.24.0, and so does the marker
  `sidegraph-migrate` writes, so older clients refuse those stores. See
  [Mixed versions](docs/reference/stability.md#mixed-versions).
- **CLI exit codes.**
  - **Exit `1`, not `2`, for refusals and operational errors:** `sidegraph-compact`,
    `sidegraph-migrate`, `sidegraph-stats`, `sidegraph-viz` and `sidegraph-export-okf` now exit
    `1` on a refusal or an operational error. So does a stopped `compact` or `migrate` run, and
    so does `sidegraph-export-adr` on an I/O or value error.
  - **`2` now means findings:** `sidegraph-verify` violations, `sidegraph-doctor` findings and
    `sidegraph-sync --check`, plus argparse usage errors. `sidegraph-export-adr` still exits `2`
    when its plan holds conflicts.
  - **Out-of-range values:** an out-of-range `sidegraph-stats --window` or
    `sidegraph-doctor --stale-days` exits `1` before the store is touched. A value that is not a
    number at all is still a usage error with exit `2`.

  See [Exit codes and streams](docs/reference/cli.md#exit-codes-and-streams).
- **Error messages go to stderr.**
  - **Which commands:** store, graph and flag errors from `sidegraph-init`, `sidegraph-ratify`,
    `sidegraph-sync`, `sidegraph-import`, `sidegraph-domains`, `sidegraph-compact`,
    `sidegraph-migrate`, `sidegraph-verify` and `sidegraph-doctor` now print on stderr instead
    of stdout. So do `sidegraph-export-adr`'s message under `--json` and failures of
    `sidegraph-init --hooks` / `--remove-hooks`.
  - **Reports stay on stdout:** findings, a stopped run's report and the ids `ratify`
    processed. A stopped `compact` or `migrate` run also prints its stop reason on stderr.
- **`--json` always prints one JSON object.** On an operational error (exit `1`),
  `sidegraph-sync`, `sidegraph-stats`, `sidegraph-viz` and `sidegraph-blame` print
  `{"error": <message>}` instead of leaving stdout empty.
  - **`verify` and `doctor`:** `sidegraph-verify` and `sidegraph-doctor` print their usual shape
    with `clean: false` and an `error` key.
  - **Tracebacks:** paths that used to end in a traceback now print the error object: an
    unreadable index row in `viz`, a bad `blame` range, an oversized `--stale-days`, or a
    symlink loop in a record directory.
- **Supersession follows one rule: a predecessor closes when its successor is accepted.**
  - **Proposals no longer close their predecessor:** a superseding proposal leaves its accepted
    predecessor live under every ratify policy, `manual` included. Ratifying the proposal closes
    the predecessor, and dropping it leaves the predecessor untouched. Before, dropping such a
    proposal left the old decision `superseded` with no live successor.
  - **Only the live head can be superseded:** this covers decisions, facts and domains.
    Superseding a proposal or a closed record is refused, and the message names the live
    successor when there is one.
  - **One pending successor at a time:** a record takes one pending successor at a time. A
    dropped domain can still be superseded, for mass-drop recovery.
  - **Domains:** `supersede_domain` now leaves an accepted domain live until its successor is
    ratified.
  - **Cross-branch conflicts:** `ratify` refuses a successor whose predecessor already has
    another live head.

  See [the supersession invariant](docs/concepts/data-model.md#the-supersession-invariant).
- **`ratify` answers a record that is already settled from its current status.**
  - **A repeated verdict is a no-op:** it returns `already accepted`, `already rejected` or
    (for a domain) `already dropped` instead of an error. The opposite verdict returns a
    specific refusal. For an accepted decision, that refusal names supersession or
    `retire_decision`.
  - **CLI:** `sidegraph-ratify` prints `already accepted <id>` and the like without failing the
    exit code.
  - **Concurrent writers:** a record that another writer settled between the read and the write
    is re-read and answered the same way.
- `retrieve_decisions` leaves out `deprecated` (retired) decisions by default, as it already did
  for `superseded` and `rejected`. Pass `status="deprecated"` or `include_superseded=True` to see
  them.
- Without a graph, `add_decision` and `supersede_decision` no longer drop the requested
  anchors. Each one binds as an orphaned leaf, reported in `anchors_orphaned` with reason
  `no-graph`, and the next ordinary sync heals it once a graph holds the name. `add_fact` and
  `supersede_fact` now also report `reason: "no-graph"` on those entries.
- `sidegraph-import --docs` on a document whose stored record is still a proposal:
  - **An edited document:** the stale proposal is dropped and a fresh record is written with no
    `supersedes` link.
  - **A document flipped to `rejected`:** it is skipped and reported, and the proposal is left
    for you to ratify or drop.
  - **Another pending proposal on the same record:** when another pending proposal already
    supersedes the accepted record, the document is skipped with that proposal's id
    (`skipped-pending-proposal`).

### Added

- **Contract change:** a new MCP tool, `retire_decision(id, reason, duplicate_of=None)`. It
  closes an accepted decision that has nothing to be replaced with: a duplicate, or a decision
  whose subject is gone.
  - **The record:** moves to `deprecated`, gets `valid_to`, and gains a `retired` object with
    `reason` and `duplicate_of`.
  - **Duplicates:** the kept record gains the duplicate's live and degraded anchors, so the
    rule still surfaces for those files.
  - **Visibility:** retrieval, `get_task_context`, `query_decisions`, `drill_down`, the hooks
    and sync's possibly-stale report stop serving the record. `get_entity_history` and
    `retrieve_decisions(status="deprecated")` still show it with its reason.
  - **Exports:** `sidegraph-export-adr` and `sidegraph-export-okf` show the retirement.
  - **Refusals:** the tool refuses below the store requirement above, and while a proposed
    successor or a proposed supporting fact is pending.

  See [`retire_decision`](docs/reference/mcp-tools.md#retire_decision).
- `list_facts` takes a `supports` filter: decision ids, returning the facts attached to any of
  them. An unknown id matches nothing.
- The ratification queue (`list_proposed`, `sidegraph-ratify`) shows a `supersedes:` line, with
  the id and title of the record that ratifying the proposal will close.
- `sidegraph-doctor` reports `superseded-no-live-successor`: a superseded decision or fact whose
  successors were all rejected, left by the old drop behaviour. The heal is a fresh record, and
  the finding stays as history, so `--check` never fails on it.
- `sidegraph-doctor` reports `record-fields-requirement` when the store requires less than the
  release that last added a record field. See the action required above.

### Deprecated

- `SIDEGRAPH_AUTO_ACCEPT` keeps its exact behaviour and will be removed in a later release,
  announced here. Use `SIDEGRAPH_RATIFY_POLICY=auto-all` instead, which stamps `ratified_by` and
  still requires a live anchor. While `SIDEGRAPH_AUTO_ACCEPT=on`:
  - SessionStart prints a notice.
  - `sidegraph-doctor` reports `deprecated-auto-accept`; `--check` never fails on it.
  - each `written` `propose_decisions` result carries a `deprecation` key.

### Removed

- **Contract change:** the `ratify_decisions` MCP tool, an exact alias of `ratify` deprecated
  since 0.1.0. Call `ratify`.
- Pre-0.1.0 single-file SQLite stores (`decisions.db`, stamped `0.2.0` / `0.3.0`) are no longer
  migrated on open.
  - **Refusal:** every command and SessionStart refuses them, naming the remedy: open the store
    once with 0.23.x to migrate it, then upgrade. `sidegraph-init` exits `1` with
    `store not writable`.
  - **Interrupted migrations:** a store whose 0.23.x migration was interrupted is refused
    instead of opening as an empty store.
- The `Initiative` record type and `sidegraph.Initiative` are removed (nothing wrote one).
  - **New stores:** they no longer get an `initiatives/` directory.
  - **Existing stores:** a store that still holds `initiatives/*.json` opens, verifies, syncs,
    compacts and migrates as before, and those files are left untouched.
  - **Unchanged:** `initiative:<label>` anchors are unchanged.

### Fixed

- The SessionStart and PreToolUse output now stays within host limits.
  - **The limits:** each context string is capped at 9,500 characters (Claude Code replaces
    anything over 10,000 with a file path and a preview). The whole printed SessionStart line is
    held to 14 KiB (Muse discards hook output over 16 KiB).
  - **SessionStart over the limit:** whole map entries are dropped in a fixed order, and one
    closing line counts them and names the tool that lists each kind.
  - **PreToolUse over the limit:** a file whose block would not fit is left out for a later
    read, and a closing line points to `get_task_context`.

  See [Output size budget](docs/reference/hooks.md#output-size-budget).
- `sidegraph-bootstrap` imports ADRs saved with a UTF-8 byte-order mark. They used to parse
  silently to zero records.
- An unreadable document no longer aborts a `sidegraph-import --docs` run. A dangling `*.md`
  link, a permission error or a path that cannot be probed is counted as `skipped_unreadable`
  and listed under `N file(s) skipped: could not be read:`. A FIFO named `*.md` is skipped the
  same way instead of hanging the run.
- On a format-2 store, `sidegraph-verify` and `sidegraph-doctor` no longer crash with
  `PermissionError` on a record file that cannot be stat'ed, and no longer report such a store
  as clean. The entry is reported as `parse-error` or `bad-archive-segment`.
- A write queued behind `sidegraph-require` or `sidegraph-migrate` now rechecks the format
  marker once it holds the store lock, so it can no longer land one write that the new marker
  refuses.
- Record writes are flushed to disk with their directory, and so are new store directories and
  the format marker. A record reported as written now survives a power loss.
- Large `sidegraph-migrate` and `sidegraph-compact` runs, dry runs included, no longer slow down
  quadratically with the number of files.
- The setup skill offers domain naming once, after verifying the wiring and before the optional
  configuration questions, when graph communities exist and no live domains do.

### Changed

- The PyPI description and the plugin manifests now describe Sidegraph as "The project's
  decision graph for AI coding agents: decisions, rejected alternatives and gotchas, anchored to
  your code."
- The plugin folder has a README for Anthropic's plugin directory: what Sidegraph runs, stores,
  sends and fetches, where it works and how to remove it. A new privacy page covers the same
  ground, and the Claude manifest names an icon, documentation, support and privacy links.
- The release runbook includes an owner-requested desktop smoke check after the public snapshot
  push and before tagging, with per-surface evidence and fix-forward recovery.
- Desktop integration steps cover Claude Desktop's local Code tab and the Codex view of the
  ChatGPT desktop app, with per-surface capabilities and macOS live-run boundaries.
- Troubleshooting maps symptoms and every doctor finding to a cause and next action. The
  installation guide separates operating-system CI coverage from host-session and desktop GUI
  checks. Linked capture, ratification, drift and anchor skills use status-sensitive proposal
  and successor recovery.
- Documentation adds a shared glossary, start-here guidance, captured output examples and a
  host feature matrix. Detailed hook, retrieval, sync and health contracts move to reference
  pages while existing links remain usable.
- The CLI reference documents a status-only re-import: when only a document's status changes,
  `sidegraph-import --docs` leaves the stored record's status alone, except for a change to or
  from `rejected`.
- The README introduces the project decision graph, quotes the two Laws of Software Architecture
  and shows captured PreToolUse output under How it works.

### Security

- **The lockfile moves `joserfc` from 1.7.2 to 1.8.0.** It comes in through Authlib and FastMCP,
  and Sidegraph does not import it. The update fixes
  [GHSA-jpxq-7h8p-2q76](https://github.com/advisories/GHSA-jpxq-7h8p-2q76) (high: an unbounded
  JWE `recipients` array exhausts the CPU) and
  [GHSA-9pg5-8c7x-5hfx](https://github.com/advisories/GHSA-9pg5-8c7x-5hfx) (medium: the compact
  JWS size guard allocates attacker-sized segments before it rejects them). The runtime
  dependency floors are unchanged.

## [0.23.0] — 2026-10-31

### Security

- **The lockfile moves `authlib` from 1.7.2 to 1.9.1 and `dnspython` from 2.8.0 to 2.9.1.**
  Both come in through FastMCP. The Authlib releases fix one critical, two high, four medium
  and one low advisory, among them
  [GHSA-6v38-4h7w-rj9h](https://github.com/advisories/GHSA-6v38-4h7w-rj9h) and
  [GHSA-8m4g-j4wp-wgcg](https://github.com/advisories/GHSA-8m4g-j4wp-wgcg); dnspython 2.9.0
  fixes [GHSA-45c3-73f7-pv4m](https://github.com/advisories/GHSA-45c3-73f7-pv4m) (high). The
  runtime floors rise to `authlib>=1.9.1` and `dnspython>=2.9.0`, so standalone wheel installs
  also exclude the affected versions.
- **`get_entity_history` and `propose_decisions` neighbors obey the proposal-surfacing
  policy.** History returned `proposed` records, and a proposal result named neighboring
  proposals by title, under `SIDEGRAPH_UNRATIFIED=off` and after the surfacing window, while
  every other raw MCP listing withheld them. History still includes superseded and rejected
  records; deduplication still sees every proposal; `list_proposed` and `sidegraph-ratify`
  still show the whole review queue.

### Fixed

- `sidegraph-compact` no longer drops a committed drift-check file because an untracked or
  modified `verifications/packed.shard` holds a newer check for the same decision. While the
  packed file is uncommitted, its lines are kept but make no check dead.

### Changed

- Muse is no longer marked experimental. What it supports is unchanged: MCP, shared skills,
  the session map and a subagent brief.

### Documentation

- The README is rewritten: what Sidegraph is for, how it works and a two-command plugin
  quickstart. Per-agent install and update recipes moved to
  [installation](docs/getting-started/installation.md#host-plugins-install-and-update).
- A verified audit corrected the user docs against the code. Corrections that change advice:
  - Without a graph, records get no code anchors and file retrieval finds nothing.
  - A terminal `sidegraph-init` defaults to the `auto-low-risk` policy, so review the
    `.sidegraph/` diff, not only `status`.
  - The headless CI triage recipe limits built-in tools with `--tools`.
  - `graphify merge-graphs` must not be written over the repository graph.
- `SECURITY.md` states that ratification is a workflow, not an access control, and how
  conduct reports are handled.

## [0.22.0] — 2026-10-30

### Changed (Contract change)

- **Action required before the first packing compact:** upgrade every teammate and CI pin to
  0.22.0. The first `sidegraph-compact` run that packs or drops a drift check raises the
  store's `requires-sidegraph` to `0.22.0`; Sidegraph 0.17 to 0.21 then refuse the store, and
  an older pinned `sidegraph-verify` reports `requirement-above-verifier`. The dry run says so.
  A format-1 store and `sidegraph-migrate` are unchanged.
- **Packed drift checks.** On a format-2 store, `sidegraph-compact` now folds the committed
  scoped drift-check files (`verifications/<id>.json`) into one file,
  `verifications/packed.shard`, and drops dead checks: a check whose decision has a newer
  check or is superseded, rejected or deprecated. A check file folds once it is tracked and
  unmodified against `HEAD`. See
  [Scoped drift checks](docs/reference/store-format.md#scoped-drift-checks).
- **Verification.** `sidegraph-verify` reports `packed-checks-without-requirement` and, with
  `--against`, `packed-check-without-source`; a deleted check is judged per check instead of
  always illegal. Drift-check files now count toward the `maintenance-due` threshold.

## [0.21.1] — 2026-10-30

### Added

- Muse sessions get the Sidegraph session map at start and a memory brief for subagents,
  through two plugin hooks that run on the stock macOS `python3`. Approve the hook
  capabilities with `muse plugins approve sidegraph`.

### Fixed

- On Grok Build, records now reach the agent when it reads, searches, edits or writes a file and when
  it starts a subagent. The hook did not recognise Grok's tool names, and resolved a relative
  path against the repository root instead of the directory the session started in; see
  [`docs/integrations/grok.md`](docs/integrations/grok.md).
- On Grok Build, the hook now starts for shell reads (`sed`, `grep`, `rg`, `cat`), and the Hooks
  tab no longer shows the four `if` errors. The plugin gives Grok its own hooks file without the
  `if` field Grok skips.
- On Grok Build, every session shared one session key, because Grok names each transcript
  `updates.jsonl`. A file's records reached the agent once across all Grok sessions, and after
  ten files no Grok session got records at all. Each Grok session is now keyed by its own id.
- Grok Build sessions are attributed to Grok, not to Claude Code: hooks stamp the `grok` host
  family, and MCP calls from Grok are bound to the same session as its hooks. A Grok session
  no longer gets the notice about Claude Code's settings in subdirectories.
- Grok Build sessions now see the project's session map. Grok drops the SessionStart hook's
  output, so as a workaround the MCP server sends the map as its instructions, to Grok clients
  only; the map carries the domain table of contents but not SessionStart's status lines. It
  goes away once Grok passes hook context to the model.
- On Grok Build, the Stop hook now asks for a capture once a session has had two prompts: it
  reads Grok's own transcript, ignores the Stop Grok sends when a process exits and on the
  turns Grok starts itself, and never asks in a headless `grok -p` run, where the request would
  be printed into the run's output.
- On Grok Build, the first `SessionStart` after installing no longer runs out of time: it downloads
  and builds Sidegraph (5–7 seconds measured on its own, about 10 inside Grok), past Grok's
  5-second default for a hook. The Grok hooks file now gives `SessionStart` 30 seconds and the
  file and subagent hooks 10.
- Grok Build is no longer marked experimental: with the hooks, the session map and the capture
  request working, the README and the Grok guide list it beside Claude Code and Codex. The Grok
  guide adds what to do when the plugin is disabled, and that under `--sandbox read-only` the
  hooks deliver no records.
- A malformed line in a session transcript (a `method`, `origin.kind` or `promptSource` that is
  a list or an object) no longer stops the prompt count, which had silently dropped the capture
  reminder for that session.
- The Muse install and update instructions in the README and the Muse guide now use the
  public marketplace (`muse plugins marketplace add`, `install sidegraph@sidegraph`) instead
  of a maintained local clone of the repository.

## [0.21.0] — 2026-10-28

### Changed

- Draft pull requests run only the quick CI checks. The full test matrix runs when a pull
  request is marked ready for review, on `main` and before release, behind one aggregate
  `full-ci` gate.

### Fixed

- `sidegraph-bootstrap` recognises a plugin install. When the manual registration files are
  not complete, an enabled Sidegraph plugin satisfies the host check: Claude Code prints
  `INTEGRATION  Claude Code plugin sidegraph@sidegraph enabled (MCP + hooks)`, Codex prints
  `INTEGRATION  Codex best-effort` with `plugin sidegraph@sidegraph enabled; its hooks run
  once trusted in Codex (/hooks)`, and a run that is otherwise complete exits `0` instead of
  `2`. The `--report` integration section gains `- via: plugin` or `- via: manual`, and
  `--report` refuses the user-level Claude Code settings and Codex config the check now reads.

- `sidegraph-viz` (with or without `--json`) and `sidegraph-export-okf` report a store that
  cannot be opened, such as a damaged `index.db`, a format marker from another version or a
  minimum-version requirement this release does not meet, as one
  `store not readable (<path>): <error>` line on stderr and exit `2`, the documented
  operational-error code. Before, they ended with a traceback and exit `1`. With `--json`,
  nothing is printed on stdout in that case.

- Opening a store while git checks out a commit that changes `.sidegraph/format` (a pull of
  a raised requirement or a migration, a branch switch, a clone) no longer writes a default
  marker in its place. Git removes the old file before writing the new one. An open in that
  moment could publish `sidegraph-store 0.6.0`, and git could not create its own file,
  leaving the default without its `requires-sidegraph` line. The open now waits up to 2 seconds
  for git's marker and refuses without writing if git stays busy or `HEAD` records a missing
  marker. The message names the recovery step.

## [0.20.0] — 2026-10-28

### Added

- **Contract change:** `record_drift_check` takes an optional `sections` argument for
  markdown files: the sections you read, plus sections to also watch. The record then
  re-arms on that file only when one of them, or the file's link reference definitions,
  changes. The result echoes `declared_sections` (`first_line`, `lines`) and eleven new
  fixed error codes name each refusal. The capsule gains an optional `declared_sections`
  field inside `schema_version` 1 (hashes only, no heading text); plain capsules write an
  empty list. An older release ignores the field, compares whole blobs and warns more,
  never less. An unknown scheme or role, or a file whose structure cannot be bounded, still
  compares by whole blob, and so does a partial clone on Git older than 2.45, where reading
  section text could fetch objects.
- `sidegraph-doctor` groups per-record `code-drift` by the drifted file. Each record names the
  blob it was compared against (a capture, check or scope baseline, with its mode) and shares
  one `git diff <old blob> <new blob>` per distinct change; a mode-only or type change says so.
  A record whose anchored Python function or Markdown section is identical at both ends carries
  `anchored region unchanged; sibling sections of the file may still matter`, a reading aid
  that never clears or reorders anything. `--json` gains a `drift_groups` key; `findings` is
  unchanged. `--flat` restores one line per record and skips the grouping.
- `markdown-it-py>=4,<5` is a direct dependency (Markdown heading spans for the hint and for
  declared sections).

### Changed

- The SessionStart drift line says how many of the records needing review are recent:
  `Sidegraph: 190 record(s) need content review (12 new in the last 7 days): …`, or
  `(none new in the last 7 days)`. A record without a recorded first-seen time counts as
  unknown age, never as new. An index built before this version prints the line without the
  clause on its first day, `(none new since <date>)` while its stamping is younger than
  7 days, and `(none new in the last 7 days)` from then on, until a record newly drifts.
  `SIDEGRAPH_DRIFT_NUDGE=off` silences it with the rest of the line.
- `sidegraph-doctor --json` findings carry `first_seen`: the ISO time a `code-drift`
  record was first seen drifted, otherwise `null`.
- The default `sidegraph-doctor` text for per-record `code-drift` is the grouped block above
  instead of one line per record. The summary count, `--check` and the exit codes are unchanged.

## [0.19.0] — 2026-10-27

### Changed

- `sidegraph-doctor --check` no longer exits `2` on `maintenance-due` alone. The finding is
  still printed, listed in `--json` and shown as a session notice; `store-not-migrated` and
  every other finding still fail `--check`.
- `sidegraph-export-adr` names store records (the ADR's own record, supporting facts,
  domains, successors without a document) by id instead of linking into `.sidegraph/`.
  Migrating or maintaining the store no longer rewrites every exported ADR. The first export
  with this version rewrites each generated document once. The `$record_link` template
  placeholder is now a code span with the id, not a link target.

### Fixed

- One record file that cannot be read or decoded no longer fans out into findings at every
  record that refers to it. `sidegraph-verify` reports the one `parse-error`; a fact that
  supports it, a successor that supersedes it and a binding to such an entity raise nothing
  more, and `sidegraph-doctor` adds no `dangling-record` for the supporting fact.
- `sidegraph-verify --against` no longer reports `illegal-deletion` or `illegal-field-change`
  for a committed file the store never loads: a stray copy under an unsafe name, or a file
  whose baseline id is unsafe. Deleting such a file is the fix; the snapshot still reports it
  as `unsafe-record-id` while it exists.
- Ratifying, dropping or closing a decision written before the `scope` field existed no longer
  reads as an illegal `scope` change. `sidegraph-verify`, `sidegraph-compact` and maintenance
  accept the default `repo` that the writer or the archive line adds, so such a record can be
  compacted and packed again. A real `scope` edit is still refused. Entities without `kind`
  get the same treatment for its default, `concrete`.
- `sidegraph-export-okf` no longer exports a domain's superseded row when its successor's id
  happens to sort lower, which can happen for two ids minted in the same millisecond, or
  after a domain is renamed away and back. A row with a later revision under the same slug
  never becomes that slug's page.

## [0.18.0] — 2026-10-26

### Changed

- `get_task_context` and `query_decisions` show at most 5 lines of related memory reached by
  expansion. Each line has a short choice snippet and the record's id. The rest are counted
  in one closing `- (+N more related not shown: …)` line. Global-scope rules and a seed's
  superseded one-liners are not capped.

### Fixed

- Internal Windows directory junctions are refused by the store's link guard, including
  junctions added before maintenance. Deliberately linked store roots remain supported.

### Tests

- Native Windows CI exercises packed-store migration, edits, compaction, Git checkout under
  both autocrlf settings, long paths, busy files, case aliases and older-reader refusal.

## [0.17.3] — 2026-10-26

### Fixed

- Graph refresh hooks acquire both the runner lock and stale-breaker gate with exclusive
  shell PID files. Concurrent hooks remain serialized on systems whose external `mkdir`
  can report success to two racing callers, while live legacy directory locks are respected.
- Installer cleanup coordinates with the same breaker gate and preserves a lock whose owner
  changed during its PID check. Optional native-lock failures no longer prevent publishing
  an updated helper, and a failed gate PID write no longer leaves a permanent gate.
- Doctor detects the complete older directory-lock helper; plain `sidegraph-init` repairs
  it while keeping hook bytes and the recorded choice. Automatic detection conservatively
  preserves unfamiliar scripts and quoted examples. Run `sidegraph-init` after upgrading
  in each clone that uses the old helper.
- Native Windows installer cleanup leaves PID-bearing locks untouched, instead of using
  Python signal probes on process ids from a potentially different POSIX-shell namespace.

## [0.17.2] — 2026-10-25

### Fixed

- Doctor identifies per-record advisory findings with `record_id` and `record_type` in
  JSON and prints the subject beside its physical path in text. Decisions sharing one
  packed shard, source file and capture commit can now be triaged separately. This also
  covers never-surfaced, orphaned-record, binding and other record findings; global notes
  remain subjectless. Fixes [#1](https://github.com/SantyagoSeaman/sidegraph/issues/1).
- MCP domain-listing hints use the local Store API for oversized records, including packed
  domains, and pending-proposal hints explain the visibility policy instead of promising
  that an explicit id can bypass it.
- Drift checks distinguish missing required anchor files, absent checkable anchors and
  untracked inspected paths with safe fixed diagnostics. Missing-scope errors explain how
  to inspect the full anchor scope locally without reading SQLite. Unavailable anchor
  entities and failed Git scope lookups get specific diagnostics before any check is published.
- Ratification refusals explain that an accepted decision or fact is not proposed. The
  drift and anchor playbooks no longer recommend dropping accepted decisions, and clarify
  that drift markers appear in formatted context rather than raw decision-listing JSON.
- PreToolUse refuses delivery before claiming files if a record-selection read fails.
  Concurrent zero-wait hooks therefore cannot skip an unreadable early file and consume
  different three-file sets from the same command.
- Complete the headless anchor-healing example's write-tool deny list with drift-check
  writes and domain proposals.

## [0.17.1] — 2026-10-25

### Security

- Upgrade locked certifi, FastMCP/full+slim, opentelemetry-api, filelock and virtualenv
  beyond their reported vulnerable ranges. Raise the runtime floors to FastMCP 3.4.10,
  certifi 2026.10.19 and opentelemetry-api 1.45.1 so standalone wheel installs also exclude
  the affected versions; retain FastMCP `<4` and MCP SDK `>=1.30,<2` compatibility.
- Remove the misleading private redaction-helper name that CodeQL interpreted as a
  secret-producing function. All 24 reported logging paths originated at its already
  redacted output or integer replacement count; redaction and terminal output are unchanged.

## [0.17.0] — 2026-10-24

### Changed (Contract change)

- **Store format 2: packed shards.** A store can now hold its settled records in 16, 64 (the
  default) or 256 shard files (`shards/NN.shard`, one JSON line per record) instead of one
  file per record. The `format` marker for it is `sidegraph-store 2.0.0` with a
  `requires-sidegraph` line and a `shards N` line. A fresh store is created in format 2 and
  requires `>= 0.17.0`. New and edited records are still written as one file each; shards
  change only in maintenance. Format 1 stays fully served, so a store keeps working until you
  migrate. 0.14–0.16 refuse a format-2 store, with a message that says "use a fresh store":
  upgrade instead. See [Migrate to Sidegraph 0.17](docs/guides/migrating-to-0.17.md) and the
  [store format](docs/reference/store-format.md#format-2-packed-shards).

### Added

- `sidegraph-migrate`: switch a store to format 2 and fold every per-record file and archive
  segment into the shards, on the default branch; it never commits. `--dry-run`, `--shards`,
  `--any-branch`.
- `sidegraph-compact` on a format-2 store is maintenance: it folds settled per-record files and
  archive segments into the shards, moving bodies verbatim (`--settled-days`, default 7;
  `--any-branch`). `--older-than` stays for format 1.
- `sidegraph-verify` findings for packed stores: `bad-shard-line`, `shard-conflict`,
  `duplicate-packed-record`, `shadow-divergence`, `binding-entry-dropped`, `shard-name-case`,
  `shards-without-format2`, and, with `--against`, `shard-body-without-source` and
  `format-downgrade`.
- `sidegraph-doctor` and SessionStart notices: `store-not-migrated` (a store with records in the
  older layout) and `maintenance-due` (a packed store with work for maintenance). `--check`
  exits `2` on either.
- The `/sidegraph:compact` skill runs the dry run, asks, runs maintenance or migration and
  verifies, without committing.

### Changed

- The shipped test suite is about three times faster: duplicate and coverage-only tests are
  gone, expensive setup is shared, and slow rare-case tests (crash and kill matrices, stress
  races, fault injection) no longer ship; the maintainers run them before each release.

## [0.16.0] — 2026-10-20

See [Using Sidegraph 0.16](docs/guides/using-0.16.md) for update, compatibility, and
limitation notes.

### Security

- Raise the minimum MCP Python SDK to 1.30.0, which includes the upstream fix for
  [GHSA-84m7-p3x7-pcfv](https://github.com/advisories/GHSA-84m7-p3x7-pcfv). The supported
  SDK major remains 1.

### Added

- Add `/sidegraph:health-check`, a read-only installation report with six evidence sections
  and prioritized manual recommendations. It uses an already identified Python interpreter
  and skips doctor and stats paths when an existing SQLite index is unsafe to open.

### Changed

- Hook-owned SQLite handles now refuse lock contention immediately across session, stop,
  tool-use and subagent entry paths. SessionStart's dedupe remains best-effort under overlap;
  its graph, filesystem and Git work is outside this lock-wait bound.
- Retrieval and file listings reuse a lazy, per-call descriptor lookup, avoiding repeated
  full entity scans while preserving seed selection and rendered output.
- `sidegraph-compact` reports distinct hot files retained when their content is not fully
  represented in the immutable archive, with warnings that distinguish extra fields from
  shared-value or structure differences.

### Fixed

- `list_domains` now bounds its complete MCP text response and reports matched, returned and
  omitted counts with whole rows. Its provisional return shape changes from a bare list to a
  JSON-text envelope; exact domain-id and query filters can retrieve rows left out by the cap.
- `sidegraph-stats` withholds anchor health counts while a fresh index's binding statuses await
  `sidegraph-sync`, while keeping the record inventory and reach figures available.

## [0.15.0] — 2026-10-18

### Added

- `sidegraph-export-adr` previews and explicitly writes profile-driven ADR sets with stable
  identity, status/history links, full supporting evidence and preserved human notes.
  Import and bootstrap withhold generated projections instead of duplicating memory.

- Explicit `record_drift_check` inspections preserve decision capture history and clear
  only the checked advisory. Changed inspected files or anchor scope re-arm review;
  immutable auxiliary evidence is linted without changing the shared store digest.

- Local delivery evidence distinguishes prepared answers, rendered record placements and
  anchor relations, with record status at emission and explicit unknown/empty/error outcomes.
  Stats keeps MCP and automatic hooks separate. Optional bounded index-only writes cannot
  block delivery and retain no task/response text or hashes.
- Automatic point-of-read context and appended task briefs can include eligible facts with
  their complete statement, source and id, using existing record caps and trust rules.
  Fact lines over 512 characters are withheld whole; full facts remain available through
  `list_facts`. SubagentStart's awareness counts still cover decisions only.

### Fixed

- Automatic file-read context and appended agent briefs replace later identical record bodies
  within one answer with explicit references. First copies, per-file applicability, trust,
  selection limits and journal placements stay intact; no state crosses calls or agents.
- Explicit file lookups return eligible decisions and facts by their exact durable file
  binding when an available graph lacks the file, marked as file applicability with
  unverified symbol anchors. Remaining-record pointers name both decision and fact listings.
- Failed lifecycle hooks emit at most one content-free diagnostic line on stderr while
  preserving their existing fail-open output. Missing indexes and deliberate format
  refusals remain quiet; diagnostics do not depend on the index or create a log file.

### Known limitations

- Selection still uses file/entity/domain context and can include off-task records.
  Task-query ranking remains future work; this release makes no measured relevance or
  time-saving claim. See the [0.15 update and case guide](https://github.com/SantyagoSeaman/sidegraph/blob/v0.15.0/docs/guides/using-0.15.md).

## [0.14.0] — 2026-10-16

### Graphify 0.9.90

Migration steps: [migrate to Sidegraph 0.14](docs/guides/migrating-to-0.14.md).

- Anchors to files with the same basename keep resolving after the engine upgrade.
- External names resolve when Graphify emits several identical stub nodes.
- Re-importing rationale does not duplicate compatible labels shortened by a newer engine.
- `sidegraph-domains snapshot` preserves domain membership across engine regrouping.
- A store can require a minimum Sidegraph version before clients read or write it.
- Graphify leaves installed agent skills alone when Sidegraph runs it.

### Changed

- OpenCode V2 can install Sidegraph as a native Git package with shared skills and MCP
  tools. Existing skill IDs and explicit MCP server settings take precedence. See the
  [OpenCode installation guide](.opencode/INSTALL.md).
- Muse has an experimental native plugin with shared skills and MCP tools. Launch Muse
  from the intended project directory; lifecycle hooks are deferred. See the
  [Muse installation guide](docs/integrations/muse.md).
- A graph community that holds code and documents is split in two before domains are
  computed. Graphify 0.9.62 and later link documents to the code they mention, which merged
  them.
- Domain membership is computed by each sync and kept per node. A path prefix now adds its
  files at sync time, not when a domain is read. A decision anchored under a path rule that
  the 20% cap kept off the communities now reaches that domain too.
- A domain whose refresh fails keeps its previous membership whole and is reported again by
  every later sync until its cause is fixed; `--force` retries it.
- A domain-membership pass that cannot run because another process holds the store is
  reported once, as `domain membership not refreshed: the store's writer was busy`, and the
  next sync runs it; `--check` does not count it. A pass that fails as a whole is reported
  as `*` (every accepted domain) until its cause is fixed.
- The `supersede_domain` answer carries `snapshot_note` when the domain's membership is
  frozen.

### Fixed

- SessionStart and Stop no longer create an absent store. Missing host-relative stores are
  selected at the Git root; MCP first use requires explicit setup for nested or non-Git
  destinations. Init distinguishes an empty scaffold from a store with authored content
  and still prints setup guidance.
- The MCP server applies the committed ratification policy from the selected store's
  project when no policy is set in its environment, including cross-project and symlinked
  stores. Missing settings keep the manual default.
- Doctor excludes committed file deletions from code drift while binding statuses are
  uncomputed, and qualifies remaining changes as having unknown binding status. Projects
  without a graph still report changes to surviving anchored files.
- Hot hooks withhold records and memory counts on a new store or after an index reload until
  sync computes binding statuses, so placeholder `live` rows cannot revive orphaned anchors.
- Community names from newer Graphify builds are read from curated labels, pending hub names,
  then node names. Hub labels use the file's basename within their own community.
- Graphify's post-merge hook marker is recognised alongside its other refresh-hook markers.
- SessionStart and doctor advise when a graph's engine stamp is outside the tested releases.
  The advisory adds no human notice; doctor's `--check` exits 2 when it is present.

- `sidegraph-import` recognises compatible re-cut rationale labels by their exact file/node
  context as well as the existing title/origin key, reducing duplicate imports after a
  Graphify upgrade or rollback.

- Every Graphify run Sidegraph starts or tells you to start now sets `GRAPHIFY_NO_AUTO_REFRESH=1`.
  Graphify 0.9.87 and later refresh the agent skills they installed (such as
  `~/.claude/skills/graphify/`) on the first run after a Graphify upgrade unless that variable is
  set. The graph refresh hook's helper, the CI recipes, the copyable commands in the docs and the
  setup skill set it, and the rebuild instructions Sidegraph prints name it. Graphify 0.9.6 does
  not read the variable.
- Anchors to files that share a basename keep resolving on newer Graphify. Graphify 0.9.87 and
  later label such a file by a path suffix (`sidegraph/cli.py`) instead of its basename; Sidegraph
  reads those nodes as basenames again, so an anchor `cli.py` in `src/sidegraph/cli.py` still
  finds its node, and the engine's own label still resolves too.
- A path-named anchor (`src/sidegraph/store.py` with its own `file_path`) now resolves to that
  file's node on any Graphify version, and is stored under the basename. Entities an earlier
  version named by the full path heal at the one-time resync that follows the upgrade.
- `find_entity` reads the spelling twins of one file (an entity named by the file's path beside
  one named by its basename) as one entity, and `get_entity_history` lists the records bound to
  any twin. New anchors, lookups and duplicate detection compare names the same way.
- An anchor `file_path` given as an absolute path under the repository, with backslashes on
  Windows, or with a leading `./` is stored repo-relative with forward slashes and binds live
  instead of orphaning, through the MCP write tools and through capture. When a store sits in a
  subdirectory of its repository, the root whose path the graph holds is the one used.
- An anchor naming an imported external type (`BaseModel`, `Path`) now binds even when Graphify
  emits one stub node per importing file. The stubs count as one match when none has a file and
  they share a label and a node type, and the anchor gets a group binding only when they share a
  community. This applies on every Graphify version. A type and a module of one name (`FastMCP`
  and `fastmcp`) and repository code are still told apart. Document mentions of such names do
  not gain a precise leaf binding, and reading surfaces keep their earlier resolution answers.
- Sync reports an anchor whose file disappeared and whose name now matches only external stubs
  as orphaned. A resolved external anchor without a community no longer prevents other anchors'
  previous community bindings from being retired. A formerly shared group also retires when
  the stubs split. Ambiguous anchors and failed rebinds keep those bindings when their current
  community is unknown.

### Added

- `sidegraph-domains snapshot` freezes every accepted domain's membership into
  `.sidegraph/domain-snapshot.json`, so a Graphify upgrade that regroups communities does not
  move domains. It raises the store's minimum Sidegraph version to 0.14.0. `--build-with
  VERSION` takes the snapshot from `HEAD` rebuilt with an older Graphify; `--refresh`
  re-freezes it; `--dry-run` prints the counts it would freeze and leaves committed files unchanged.
- `sidegraph-verify` reports `bad-domain-snapshot` and `snapshot-without-requirement`;
  `sidegraph-doctor` reports `snapshot-split`; `sidegraph-sync --json` and `sync_anchors`
  carry `snapshot_splits`.


- `sidegraph-require --sidegraph X.Y.Z` makes a store require at least that Sidegraph release:
  the committed marker is raised atomically and never lowered. New clients check it before
  using the store; verification reports malformed requirements and requirements above its version.

- `sidegraph-doctor` prints informational `spelling twins` lines for an entity named by a path of
  its file beside one named by the basename. They are not findings and do not change the exit
  code. `duplicate-entity` no longer reports such a pair.

- A new advisory check, `refresh-helper-outdated`, reports a graph refresh hook whose helper runs
  Graphify without `GRAPHIFY_NO_AUTO_REFRESH=1` (the helper an earlier `sidegraph-init` wrote). It
  shows as a SessionStart line and notice and as a `sidegraph-doctor` finding, and
  `sidegraph-doctor --check` exits `2` on it. Run `sidegraph-init` with no flag: it rewrites the
  helper and keeps your recorded hook choice. The helper lives in `.git/hooks`, so each clone
  runs it once.

## [0.13.0] — 2026-10-14

### Fixed

- On Windows, hooks misread the payload the host sends when a path in it has a non-ASCII
  character (an accented or Cyrillic user name or project folder). The Stop capture reminder
  never fired, PreToolUse delivered no records, and for some names SessionStart and
  SubagentStart printed nothing.
- On Windows, a non-ASCII git user name, branch name or repository path was read back garbled:
  a ratified record could carry a garbled name in its provenance, and `sidegraph-verify
  --against` failed or reported false changes for records containing non-ASCII text.
- A change to a file whose name has non-ASCII characters, spaces or quotes was missed by the
  drift check and the commit-trailer candidates, because git escaped the name.
- On Windows, a Codex hook started from a subdirectory of a repository whose path has non-ASCII
  characters now runs from the repository root.
- A default Git for Windows install no longer breaks the MCP server. Its installer puts only
  `Git\cmd` on PATH, which has no `sh`, so the server, which started with `sh`, did not start.
  The Codex hooks have a Windows command for the same reason (see Changed).
- The project's ratify policy now applies under Codex. `sidegraph-init` commits it to
  `.claude/settings.json`, which Codex does not read, so under Codex every agent proposal
  waited for review whatever the team chose. The plugin's MCP server now reads the committed
  value when its environment sets none; an explicit `SIDEGRAPH_RATIFY_POLICY` still wins.

### Changed

- The plugins launch without `sh` on PATH. Both MCP launchers start `uvx` (`uv` in the
  development manifest) directly, and `sidegraph-mcp --repo-root` anchors the server to the
  project: `CLAUDE_PROJECT_DIR`, else the git top-level, else the working directory. The Codex
  hooks gain a PowerShell `commandWindows` that Windows PowerShell 5.1 parses. On native Windows
  you need no PATH change and no PowerShell 7; Git for Windows at its default options is
  enough. The Codex hooks need a Codex release that supports `commandWindows` (verified with
  0.162.1). The Windows hook definition changes, so approve the changed hooks once in `/hooks`
  on Windows; other platforms are unaffected.
- The optional terminal CLI now installs from the same place as the plugin, the public
  repository's `main` branch: `uv tool install git+https://github.com/SantyagoSeaman/sidegraph.git@main`,
  updated after each release with `uv tool upgrade sidegraph`. The docs no longer send you to
  PyPI for it; PyPI still carries every release for pinning an exact version. The `path-skew`
  SessionStart line now offers `uv tool install --reinstall git+https://github.com/SantyagoSeaman/sidegraph.git@main`,
  which moves an older install from PyPI, pinned or not, to the latest release.
- README: the Quickstart is one numbered sequence with the plugin commands inline, a teammate
  path, and the rarer options below it; "How it works" is a numbered list instead of a diagram.

## [0.12.0] — 2026-10-12

### Fixed

- The Codex plugin's `SessionStart` hook now starts on native Windows. Its command used POSIX
  syntax (`VAR=value command`, `$(...)`) that the PowerShell Codex runs hooks in cannot parse, so
  Windows sessions showed "the SessionStart hook could not start" although the entry point itself
  worked when run directly. It is now wrapped in `sh -c`, like the `Stop` and `SubagentStart`
  hooks, and keeps the same message if the launch fails. Codex records trust per hook definition,
  so approve the changed `SessionStart` hook once in `/hooks`. On Windows the Codex hooks need
  PowerShell 7: Codex runs hooks in PowerShell, and Windows PowerShell 5.1 cannot run them.
- On native Windows, `sidegraph-import` now imports the documents a profile covers: their
  repo-relative paths were built with backslashes, so every in-repo document was counted as
  outside the profile and nothing was imported. Record keys, anchor lookups and `provenance.ref`
  now use the POSIX path Graphify's `source_file` carries, so a later re-import on another
  platform does not duplicate records going forward, and a symlink that resolves outside the
  repository is refused there as on other platforms. A document on another drive than the
  repository no longer crashes the import. A store that already holds backslash-keyed records
  from an earlier Windows `--any-doc` import gets a second, POSIX-keyed record for the same
  document on re-import; supersede the old ones.
- On native Windows, records are now delivered before a Read, Edit, Write or Grep, and before a
  Bash `cat`, `sed`, `grep` or `rg`, and a subagent brief's files find their records. These paths
  were built with backslashes (`src\sample.py`) and never matched the POSIX paths anchors use.
  Touch events and the usage statistics now record POSIX paths, and `query_decisions(files=…)`
  without a graph finds the file's records. A root-level file whose name starts with `..` is no
  longer mistaken for a path outside the repository. Hooks now key a Windows session by its
  transcript file name, as on other platforms, instead of the whole `C:\…` path, so hook showings,
  touch events and capture state join the session the MCP server attributes calls to.
- The 40,000-character hard cap on `get_task_context` and `query_decisions` now keeps its advice
  blocks (how the seeds were read, what is not in the graph, the supersede hint) when a record's
  text contains a `## ` line or a seed path is absurdly long, and the closing note names what was
  cut. Seed paths echoed in those blocks are clipped to their head and file name. The usage
  statistics count only the records left in the text after the cap, nearest-anchored records
  included, and a worktree seed written as an absolute or nested path is journaled as the
  repo-relative path the answer shows. A record spanning several lines is cut whole, never
  without its id line, and `degraded` and `chars_used` describe the delivered text too. The
  bound-record count of the nearest-anchored block reads "at least N" for a path whose bound
  records include some of the nearest records shown.
- `drill_down` bounds the whole answer, not only the decisions: a domain summary, titles and member
  lines too long for `budget_chars` (measured as serialized JSON, a slug included) are clipped with a
  marker, and subdomains or members that do not fit are left out with `subdomains_omitted` /
  `members_omitted` counts and a `hint`.
- `sidegraph-doctor` no longer crashes on an `index.db` that has `anchor_bindings` but no `meta`
  table: such an index counts as having its binding statuses computed, so the checks run. Only an
  unreadable index is reported as skipped.
- `sidegraph-doctor` no longer reports zero `degraded-binding`/`orphaned-binding` findings while
  binding statuses are not computed for the current graph (after an index reload and before the
  next `sidegraph-sync`). It lists `binding-status` among the skipped checks, and the text
  line for it and `orphaned-records` no longer blames a missing `index.db`.
- `get_task_context` no longer calls a real file of a sibling linked worktree "not a
  repo-relative path", guesses it to be a same-named graph file, or reads a nested worktree path
  as the main checkout's file. It names the worktree and branch; a well-formed path that is a file in no checkout is "not a
  file in this checkout", and only malformed paths keep the old sentence. A path with records
  bound to a file the graph lacks and not shown elsewhere in the answer says so in the
  nearest-anchored block, and
  `retrieve_decisions(files=[...])` reads such a path exactly.
- Attribute each MCP call to its own session instead of the last `SessionStart` of any host
  in the repository. A write that omits `session_id` and a retrieval-journal row now carry the
  calling host's session: `CLAUDE_CODE_SESSION_ID` for Claude Code (2.1.154 or later for exact
  attribution, 2.1.163 or later to keep one id across `--resume`) and the request `threadId`
  for Codex. A client that names its host but no session falls back to the one fresh stamp of
  the same host family, else to nothing; a retrieval that cannot be attributed is journaled as
  `unattributed` and `sidegraph-stats` reports those calls instead of counting their sessions
  as silent. The `sidegraph-mcp` console script moves to `sidegraph.host.mcp_entry:main`
  (the command name is unchanged; `python -m sidegraph.server` still starts the server, without
  host identity). Hook commands set the new `SIDEGRAPH_HOST` variable. Hand-written
  SessionStart wiring should add `SIDEGRAPH_HOST=claude` or `SIDEGRAPH_HOST=codex`.
- Serialize Store state checks and publication behind a SQLite writer reservation,
  including pending verdicts and server-side domain/fact preconditions. Busy admission
  reports conservative inspect-before-retry guidance; file and index commits remain
  separate operations.
- Read graph/label JSON and Claude settings as UTF-8 independently of the default locale;
  retry incomplete graph encodings and close temporary descriptors on setup failures.
- Isolate noninteractive Git subprocess stdin from the MCP protocol pipe, resolving
  native Windows first-write stalls in the installed-wheel stdio checks.
- Set MCP `isError` for complete anchor-operation failures while retaining structured
  payloads and partial-batch outcomes. Unknown tool names receive bounded discovery advice.

### Changed

- The Quickstart no longer installs the CLI for plugin users: its commands run through `uvx`,
  as the plugin does. `uv tool install sidegraph` is documented as optional beside a plugin
  and the usual setup without one, and its install now includes a mandatory update after every
  release, `uv tool install sidegraph@latest`. The plugin's skills run every
  `sidegraph-*` command at the session's version through `uvx` and never the copy on `PATH`.
- The PreToolUse hook records what it hands over as showings: each record printed in a
  file-read block (`inject`) or appended to a subagent's brief (`inject_brief`) is journaled
  and bumps `retrieval_shows`. `sidegraph-stats` gains a `record showings delivered by hooks`
  line (`activation.hook_showings` in `--json`), and `no recorded showing` and the doctor's
  `never-surfaced` check count a record the hook printed as shown. Upgrade `sidegraph-stats`
  together with the plugin: an older CLI reads the new journal rows as memory lookups.
  The Agent-brief path, read-only until now, writes one transaction (up to the one-second busy
  timeout under a held lock; a failed write never costs the brief).
- Bound the output of five listing tools. `list_facts`, `get_entity_history`, `drill_down`,
  `list_domain_candidates` and `list_proposed` now take `budget_chars` (default 24000,
  maximum 40000) and say what was left out and how to narrow; `list_facts` gains `status`,
  `files`, `query`, `ids` and `limit`, and `get_entity_history` gains `status` and `limit`.
  Before, a store with a few hundred facts or a long-lived entity produced answers (up to
  170,000 characters) that Claude Code replaced with an "exceeds maximum allowed tokens"
  notice. **Return shapes change:** `list_facts` and `get_entity_history` return a JSON
  object instead of a list; `drill_down` and `list_domain_candidates` add
  `hint`/`truncated`-style fields (`omitted_ids`, `omitted_by_budget`); the first four are sent
  once, as text, with no `structuredContent` copy. `list_domain_candidates` shows fewer
  candidates by default (the budget cuts first; narrow with `paths`; `limit=0` still lifts the
  count limit). `retrieve_decisions`'s maximum `budget_chars` falls from 60000 to 40000, below
  Claude Code's 50,000-character limit, and `get_task_context`, `query_structure`,
  `query_decisions` and `list_proposed` never return more than 40,000 characters (a cut says
  so in a closing note and keeps the advice blocks).
- Text-only MCP tools `get_task_context`, `query_structure`, `query_decisions`, and
  `list_proposed` no longer advertise an output schema or duplicate text in
  `structuredContent`. Machine-oriented dictionary results retain their schemas.
- Bound supported dependency majors to FastMCP 3 (`>=3.4.2`) and MCP Python SDK 1 (`>=1.24`).

### Added

- A SessionStart advisory, `path-skew`, on macOS and Linux, when a `sidegraph-*` command on
  `PATH` (outside the session's own environment) is a different version than the session, such
  as a forgotten `uv tool install sidegraph`. It reads the install's dist-info and runs nothing.
- Per-process MCP tool admission: burst 200, refill 100 calls/second, immediate refusal
  before tool work; initialization, ping, and discovery remain available.
- Native Windows x64 CI for Python 3.13/3.14, covering selected core/MCP contracts and
  an exact installed-wheel CLI/stdio probe outside the checkout.

### Documentation

- Reorganize the README around setup, usage, limits, and contribution paths; remove
  unsupported comparisons and clarify the runtime versus host data boundary.
- Document tested platform coverage, the locked MCP protocol range, result error
  handling, and recovery after a cancelled write. Align guides and reference pages
  with the current release and stability policies.
- Explain Windows plugin shell/PATH requirements, WSL setup, native MCP-only limits,
  and the distinction between core/wheel CI and full agent-plugin validation.

## [0.11.1] — 2026-10-10

### Fixed

- **Bootstrap excludes special files and validates one bounded regular descriptor.** FIFO,
  sockets and devices cannot become selected text sources, including through `--include`.
  Available nonblocking/no-follow flags guard final-component replacement; the opened
  descriptor is rechecked before strict incremental UTF-8 validation. Directory aliases
  are rechecked against exclusions. Include retains its size override but observed growth
  past opened size is excluded. Later planner/apply reads and ancestor races retain their
  existing scope.

- **Git verification preserves unusual filenames through binary NUL framing.** Verify and
  doctor detect immutable edits and archive deletions at paths containing Unicode, TAB,
  LF, CR, quotes, backslashes or surrounding whitespace. Malformed or unsupported diff
  output is an operational error (exit `1`), never a partial clean report. Shared Git
  callers keep their decoded-text behavior; only diff reads raw pathname bytes.

- **Git verification resolves `--against` to one protected, frozen commit ID.** Verify and
  doctor reject option-shaped, empty, NUL-containing, unavailable and non-commit baselines
  operationally (exit `1`). Diff and every baseline record read use the same full SHA-1 or
  SHA-256 ID, so a branch moving between those operations cannot hide an immutable edit.
  There is no raw-ref fallback. Current working-tree reads retain
  their existing concurrency limits.

- **Malformed write diagnostics omit raw input and arbitrary failure causes.** Capture
  errors use bounded schema fields/codes; logical MCP writes apply raw admission before
  signature coercion and intercept exceptions before framework warning/error logging.
  Unknown write arguments keep valid parameter help without echoing their names.
  Unsupported registrations fail closed. Partial-write warnings and recovery guidance
  remain truthful; domain/ratify causes are controlled. Read diagnostics and upstream
  FastMCP DEBUG argument tracing retain their existing scope.

- **Capture and direct writes reject oversized input before redaction or canonical writes.**
  Limits are 256 KiB UTF-8 per string, 4 MiB admitted strings and 65,536 admitted nodes per
  request, depth 32 and 4,096 nodes per draft, and 100 agent drafts including attached facts.
  Combined decisions/facts share one budget; item violations reject the containing draft,
  while request-wide violations fail before any write. Documents have an independent 8 MiB
  per-file limit with whole-file skips, matching real/dry reports and no total-import cap.
  Import tags and free-text options are bounded separately; input is never silently truncated.
  Raw Python batches use lists/tuples; supported scalar, mapping and model fields are
  inspected. Other opaque Python values (including sets, deques, generators and non-string
  Enum objects) are rejected before Pydantic coercion, without consuming iterators. Numeric
  enums can become strings rather than behave as numbers in Pydantic string fields; only
  string-derived enums keep their measured base-string behavior.
- **Redaction avoids repeated suffix searches in four known attack families.** Linear
  assignment-key, URL-credential, JWT and private-key-block recognizers preserve matching
  order/counts and the existing conservative quoted-value behavior. This does not claim
  universal regex linearity or complete secret detection. See [security policy](SECURITY.md).

- **Secret-bearing tags are redacted before document import stores their slugs.** Capture,
  direct MCP writes and document import share tag normalization. Import reports tag
  substitutions once per batch in real and dry runs, including duplicate raw tags.
  Comma-separated MCP strings are cleaned before splitting; a secret-bearing string with
  commas drops all its tags conservatively. List input keeps explicit boundaries.

- **Quoted assignment redaction consumes multiline, triple-quoted and unterminated values.**
  Escaped closers and glued tails stay covered. An unterminated value removes the
  remaining input conservatively if no legal closer is found. An assignment span,
  including URL/card expansion, that would swallow another assignment's key also consumes
  the remaining input and following prose. A multiline quoted span splitting a URL
  credential or checksum-valid grouped card number does so too. Bare values and
  single-line glued tails extend through crossing URL/card matches while otherwise
  preserving later prose. Prior tag entities and Git history remain: review old tags and
  rotate exposed credentials. Unicode letters/digits after a single quote keep it inside
  the value as an apostrophe; an unclosed value removes the remainder.

- **Secret scanning covers store-only commits and committed CI history.** The pinned
  Gitleaks hook runs even when changed files are excluded from formatting. A separate manual
  `gitleaks-history` hook scans committed HEAD history, also run by CI with a full checkout.
  Scanner integration tests exercise staged, committed, and removed synthetic secrets.

- **Store verification checks the content of newly archived history.** A matching archive ID
  alone no longer permits deletion of a committed hot decision or domain: every archive copy
  must be compactable and a legal transition from the baseline, preserving raw immutable keys.
  The snapshot check also reports nonterminal archive records. Legal supersede/drop followed
  by compaction, older absent `null`/empty defaults, identical merge copies, and crash cleanup
  still pass.

### Changed

- **Security documentation states the limits explicitly.** The privacy overview describes
  best-effort redaction and writes outside the store. CLI documentation distinguishes
  argument syntax errors from rejected Git baselines and recommends JSON output when
  a terminal cannot encode a reported pathname.

## [0.11.0] — 2026-10-09

### Changed

- **`index.db` no longer creates and deletes its journal in every write transaction.** SQLite's
  default rollback mode (`DELETE`) created `index.db-journal` at the start of each write and
  removed it at the end, and the hooks write on every tool call, so one store produced
  hundreds of thousands of file-system events an hour. Every connection that writes now runs
  `journal_mode=TRUNCATE`: the same rollback journal, locking and crash safety, but the journal
  is emptied rather than deleted, so a 0-byte `index.db-journal` stays beside `index.db`
  (gitignored by `index.db*`, as before). Each transaction still writes, truncates and syncs
  that file, so the events do not vanish: they fall most for back-to-back writes (tests, bulk
  imports: about nine times fewer on the journal) and by about a third for hook traffic.
  Read-only connections still write nothing, and there is normally no `-wal`/`-shm`; an index
  that another connection has pinned in WAL stays in WAL, which Sidegraph tolerates. A crash
  mid-transaction still leaves a non-empty journal that the next writer rolls back.

### Fixed

- **The `UNANCHORED` line of `sidegraph-bootstrap` now names the graph in use.** It always said
  to run `graphify update .`, which rebuilds only the default graph, so with `--graph` or
  `$SIDEGRAPH_GRAPH` elsewhere the advice could not make the next run write the document. It now
  uses the same step as the `ANCHORS` line: `rebuild the graph at <path> and rerun` for a custom
  graph, `run `graphify update .` and rerun` for the default one.
- **A fresh `sidegraph-bootstrap` run now lists the store's creation marker as changed.** The
  `CHANGED` lines and `--report` named `format` and `.gitignore` but not the committed
  `stamping_live_since` file the same run created.
- **`sidegraph-bootstrap` now says what is wrong when a ratified or revived record is out of the
  graph's reach.** For an accepted candidate with no anchor in the current graph whose content
  is already stored (ratified in place, or revived from a rejected record), every rerun used to
  print `ANCHORS incomplete: accepted candidate has unresolved or ambiguous anchors`,
  `PROOF incomplete: selected decision did not surface` and a `RESUME` line that could never
  succeed, and exit 2. The anchors are now judged by whether the
  record still surfaces through production retrieval, the same test as `PROOF`: when it does
  not, the run still exits 2 but prints ``ANCHORS      incomplete: stored record <id> for
  <source> has no anchor in the current graph; run `graphify update .` and rerun``, a matching
  `PROOF` reason and a `NEXT` line with that command instead of `RESUME`; once the graph has the
  node, the rerun exits 0. The exact `RESUME` stays when something a resume can fix (a failed
  write, missing host wiring) is also wrong, and with `--graph` the line names the graph to
  rebuild instead. The `--report` file carries the same remedy. A written record with an
  unresolved backticked mention keeps its old message.
- **A directory named like a record no longer makes the whole store unopenable.** A directory
  (or a dangling or looping symlink) called `.x.json`, or `01ABC.json`, in `decisions/`,
  `facts/`, `domains/`, `entities/` or `initiatives/` (or in `bindings/` under a safe name, or
  `archive/` as `*.jsonl`) crashed every open of the store, so every hook and MCP call failed
  (`IsADirectoryError` for a directory, `Too many levels of symbolic links` for a looping
  link), and a FIFO there blocked the open for ever. The reload now skips any entry that is not
  a regular file before reading it, lists it in the skipped files with the reason `not a
  regular file`, and the startup warning names it; the other records load and the next open
  takes the fast path. `sidegraph-verify` reports such an entry once, as `unsafe-record-id`
  for an unsafe record name and as `parse-error` (`bad-archive-segment` in `archive/`,
  whatever the segment's name) otherwise, and no longer blocks on a FIFO, including
  `--against` when a tracked file was replaced by one. A stale directory or looping symlink
  named `*.tmp` no longer fails the open either. `sidegraph-stats` no longer ends in a
  traceback on a looping link, and no longer reports the index as behind for ever because of a
  dangling symlink. The skip reason for a file with an unsafe name now says `unsafe filename`
  instead of "id 'A' does not match the filename".
- **`sidegraph-prepare-commit-msg` no longer leaves its candidate block in `git commit -m`
  messages under the `pre-commit` framework.** The framework passes the hook only the message
  file and hands git's source in `PRE_COMMIT_COMMIT_MSG_SOURCE`, so the hook always saw "source
  absent" and wrote its `# Sidegraph: uncomment the trailers…` and `# Sidegraph-Decision: …`
  lines, which `-m` commits keep. With exactly one argument the hook now reads the source from
  that variable (unset or empty means a plain commit); with two or three arguments, as raw git
  passes them, the arguments still win.
- **The hook entry points answer `--help` instead of running.** `sidegraph-session-start --help`
  ran the SessionStart hook in the current directory and wrote into its `index.db`, and the other
  three hook scripts (`sidegraph-stop`, `sidegraph-pre-tool-use`, `sidegraph-subagent-start`)
  ignored their arguments the same way, while `sidegraph-prepare-commit-msg --help` printed
  nothing and `sidegraph-mcp --help` started the server. Each now prints a short usage text for
  `-h` or `--help` and exits 0 before it reads stdin, opens the store or writes anything. Any
  other argument to a hook script is a usage error on stderr with exit 2. The git hook
  `sidegraph-prepare-commit-msg` stays fail-open: it prints the same error for an unknown option
  or a fourth argument but exits 0 and leaves the message untouched, so `git commit` never fails
  because of a stray `args:` entry; git's one to three positional arguments are unchanged. Hosts call the hook scripts without
  arguments, so nothing a host runs changes.
- **`sidegraph-bootstrap` now converges when an accepted candidate has no anchor.** A document
  with no backticked symbol and no node in the graph (typically one newer than the last graph
  build) was never written, yet stayed pending: every run, `--resume` included, ended
  `partial-recoverable` or `incomplete` with exit 2 and a `FAILED REF <none>` the operator
  could not act on. Review now flags it with a `no-anchor` warning, and apply skips it by name
  on an `UNANCHORED` line with its source path (`skipped_unanchorable_keys` in the report object)
  and counts it as neither durable nor pending, so it no longer keeps the run partial. A run
  where every approved candidate is skipped this way writes no record and ends as a diagnostic
  that exits 0. It keeps the checks a run with records has, except the anchor and proof ones:
  the store reopens and verifies clean, the host integration is verified, and `--report` is
  written. A missing host integration or a store violation exits 2 instead (`STORE
  incomplete`, with `RESUME`, or `sidegraph-verify` for a violation), as does an anchored
  candidate kept proposed. Run `graphify update .` (or rebuild the `--graph` file) and the next
  run writes it.
  `sidegraph-import` is unchanged.
- **`sidegraph-verify` now reports a domain whose `parent_id` is not a domain, or whose parent
  chain loops.** The store refuses to write either, but a hand-edited domain with
  `parent_id: "not-a-domain"` passed `sidegraph-verify` and `sidegraph-doctor` with exit 0. A
  `parent_id` that names no domain, hot or archived, is now a `dangling-parent`, and a parent
  chain that comes back to itself (a domain that is its own parent included) is one
  `parent-cycle` per cycle, at the domain with the smallest id on it. A superseded, dropped or
  compacted parent still counts as existing, so a history written through the tools stays
  clean, and a parent held by a file skipped for its name is not reported twice. A non-string
  `parent_id` stays a `parse-error` (a `bad-archive-segment` in an archive segment).
- **A record directory the process cannot list or search is reported as unreadable, not as
  missing records.** With `decisions/` at mode 000, `sidegraph-verify` printed a
  `dangling-fact-support` for every fact and `--against` an `illegal-deletion` for every
  record, as if the store had been tampered with. `sidegraph-verify` and `sidegraph-doctor` now
  stop with one `store not readable` line naming the directory and exit 1, before any
  cross-reference or deletion check runs. `sidegraph-stats` likewise says `cannot read the
  store index` instead of `no store index` when the store directory cannot be searched, and no
  longer ends in a traceback when a record directory cannot be listed. An empty record
  directory without the search bit is reported the same way.
- **`sidegraph-verify` reports only `unsafe-record-id` for a record file the store skips for
  its name or id.** A copy such as `decisions/.x.json` was also reported as
  `filename-id-mismatch` and `duplicate-ulid`, and a file with a safe name but an unsafe id as
  `filename-id-mismatch` too, though the store never indexes either. A file with an unsafe
  name that was not valid JSON, not UTF-8 or not an object showed only `parse-error`, and the
  same went for a `bindings/` file that was not a JSON list, so the real problem, the name,
  went unreported. The name is now checked before the content, in every record directory. A
  file skipped for its name no longer counts as a second copy of a record, but a record that
  points at its id is not reported either: renaming the file back is the only fix.
- **`sidegraph-compact` no longer warns "DIFFERENT content" for a hot file that only lacks
  newer keys.** A decision or domain written before `ratified_at`, `ratified_by` or
  `provenance.commit` existed has no such keys, while its archive line, dumped from the model,
  carries them as `null`. The raw comparison read that as a difference, kept the hot file and
  repeated the warning on every index rebuild and every later compact. The visible damage was
  that `sidegraph-verify` then exited 2 with a `duplicate-ulid` for each kept hot file, so the
  store-lint gate failed after a compact. A key the hot file lacks now matches an explicit
  `null` or an empty list or object in the archive, recursively, as `sidegraph-verify
  --against` already treats it. The match is one-directional: a key only the hot file holds, at
  any depth and whatever its value, still warns and keeps the file, so a field written by a
  newer version is never lost to a compact by an older one.
- **`sidegraph-doctor` keeps its `auto share` and `auto supersede rate` lines on a hand-edited
  archived record.** An archived decision, a fact or a domain whose `status` was a list or a
  dict made the auto-share tally raise, and doctor swallowed the error and dropped both lines
  without a word. The bad value now counts as not retired and the lines print. Any other error
  in the ratification lines is no longer swallowed.
- **`sidegraph-verify` no longer crashes on a non-string `supersedes`.** A hand-edited record
  whose `supersedes` was a list or a dict ended the run with a `TypeError` and lost every
  other violation. The bad value is now reported as the violation it is and the run goes on.
- **`sidegraph-verify` no longer crashes on an unhashable `supports` item, a status in
  `--against`, or the malformed id of a deleted record.** Each used a raw hand-edited value as a
  set member or lookup key; the run died with exit 1 where it should find the violation and exit
  2. A malformed old status in `--against` is now reported as an illegal status jump.
- **A symlinked store directory now stops `sidegraph-verify` and `sidegraph-doctor` at the
  link.** Verify reported the link but still read through it: `facts -> decisions` linted every
  decision as a fact, a link out of the store linted foreign files, and a linked-out `entities`,
  `decisions` or `archive` made references into it look dangling. Both commands now report the
  `symlinked-store-entry` findings, skip every other check (doctor's advisory checks and
  `--against` included) and print one line saying so in text output; the exit code stays 2. An
  `--against` ref that does not resolve, or a store outside git, is still checked first and exits
  1 without reporting the links. A
  symlinked `format` marker is no longer read, so its target's text cannot reach a CI log. A bindings file with
  an unsafe name no longer also reports its entities as dangling, since the store skips that
  file whole.
- **`sidegraph-verify` and `sidegraph-doctor` report a store directory they cannot search as
  `store not readable` on every Python.** With the store directory (or a parent) lacking the
  search bit, for example `chmod 000` or `chmod 600 .sidegraph`, Python 3.14 reported
  `unknown-schema-version … format marker missing` or `store directory not found` with exit 2
  or 1, which read as a bad schema version or a missing store; Python 3.13 already printed
  `store not readable (…)` with exit 1. Both commands now look the directory and its `format`
  marker up with `os.stat`/`os.lstat`, which raise on every Python, and take the exit-1 path.
  A directory that is searchable but not listable (`chmod 300`) is still checked normally.
  The MCP `verify_store` tool now raises on 3.14 as it did on 3.13 instead of reporting
  `unknown-schema-version`, and a store path that is a symlink loop reports the OS error
  (`Too many levels of symbolic links`) instead of `store directory not found`, still with
  exit 1.
- **`sidegraph-doctor` no longer crashes on a list or dict `status` or `entity_id`.** A
  hand-edited decision whose `status` was a list or a dict, or an anchor-set entry whose
  `entity_id` was one, made the dangling-record, unreferenced-entity, expired-open-validity,
  never-surfaced and code-drift checks raise a `TypeError`. The run exited 1 and lost the whole
  report, including the `parse-error` that `sidegraph-verify` found for the same file, and the
  hooks that swallow the error silently switched the code-drift line off for every record. The
  bad value is now skipped by those checks and reported once, by the model check, so the run
  exits 2 with the rest of its findings.

## [0.10.0] — 2026-10-04

### Added

- **Every MCP tool now carries annotations, so a host's auto-reviewer stops rejecting memory
  reads.** In the field, Codex's auto-reviewer rejected 20 `get_task_context` calls, and each
  one lost memory for that step: an unannotated tool takes the MCP defaults (destructive,
  open-world), and the review's verdict then depends on the prompt. The seven tools that never
  change a tracked file are read-only; the other 17 are non-destructive, closed-world local
  writes. No tool sends anything off the machine and none deletes a record. A test runs the
  read-only tools on a store where a lazy sync would adopt a moved symbol, and fails if one of
  them changes a tracked file, so the annotation cannot drift from what the tool does. See the
  [reference](docs/reference/mcp-tools.md#annotations) and the
  [Codex page](docs/integrations/codex.md#the-auto-reviewer-and-memory-reads).
- **The seed tools accept the argument names agents try, and every tool names its parameters in
  an error.** `get_task_context`, `query_structure` and `query_decisions` accept `paths` (as
  `files`) and `seeds`; each seed goes to `files` when it looks like a path and to `entities`
  otherwise. `task` is refused with a line saying there is no free-text query. Any other
  unknown argument, on any tool, is an error that names it and lists the tool's real parameters;
  FastMCP's own error named the argument but not the parameters.

### Changed

- **`retrieve_decisions` no longer returns the whole store.** One call returned a full dump of
  every visible decision: about 143,000 tokens on a store of 260 records, more than a host would
  show, and in a field report most agents passed `include_superseded: true` and then either
  printed the dump or filtered it by hand. The call now has two answers.
  - With no narrowing filter it returns an **overview**: the total, counts by status and kind
    (superseded and rejected records included, so the counts say that history exists), and the
    newest records as compact rows (`id`, `kind`, `status`, `title`, `valid_from`).
  - With a narrowing filter it returns **full records**, gotchas and lessons first and newest
    first, cut at `limit` (default 25, at most 100) or `budget_chars` (default 24,000, at most
    60,000), whichever comes first. A `hint` says what cut the list, or why it is empty.
  - The filters are new arguments, and they combine with AND: `status` and `kind` (a string or a
    list), `files`, `query` (every word must occur in the record's text) and `ids` (exact record
    ids, superseded ones too). `include_superseded` keeps its meaning: it widens the overview's
    `newest` and a filtered call that has no `status`.
  - `files` are read the way `get_task_context` reads them: a basename, a suffix, a directory or
    a letter-case slip works. `unresolved_files` lists, for each path nothing could read (at most
    ten, with `unresolved_omitted` counting the rest), why (`ambiguous`, `directory-too-large`,
    `not-in-graph` or `no-graph`) and the candidates to pass instead.
  - **The return type changed from a list to a JSON object, sent once as a single text block
    with no structured copy**, so `budget_chars` is the real cost on every host. A client that
    read the list now reads `decisions` of a filtered answer. The proposal policy is unchanged
    and applies to every shape.
  - The `check-plan`, `explain-why`, `triage-drift` and `heal-anchors` skills now call it with a
    filter, and a test fails if a skill calls it without one. See the
    [reference](docs/reference/mcp-tools.md#retrieve_decisions).

### Fixed

- **A fault converting a reviewed item in `sidegraph-bootstrap` now prints the RESUME line.** The
  conversion of each reviewed item, and the check that its ref still matches the candidate,
  ran outside the per-item error handling. A fault there, after an earlier item had been
  written, left `apply_review` without a report: an `AssertionError` ended the run as a
  traceback, a `ValueError` was reported as a failure before anything was written, and neither
  printed `RESUME`, though canonical files were already on disk. The fault now takes the path a
  write error takes: the run stops, reports `partial-recoverable` with the durable candidates and
  the failing ref, and prints the resume command. A fault on the first item, before anything is
  written, now exits 2 with `STORE incomplete`, the failing ref and the resume command, where a
  `ValueError` used to exit 1 with an `ERROR` line; the terminal shows the failing ref and not the
  reason.
- **`sidegraph-import --dry-run` now says what auto-ratification would do.** Both import paths
  decided auto-ratification only after a real write, so under a non-`manual`
  `SIDEGRAPH_RATIFY_POLICY` a dry run could not show which records a real run would land
  accepted without a human: on one fixture it reported 0 where the real run auto-ratified 2. The
  dry run now runs the same eligibility gate on the record the write would produce and reports
  the result in a new `would_auto_ratify` field on `ImportReport` and `DocImportReport`, and as
  `auto_ratify_eligible` on each dry-run item. `auto_ratified` keeps its meaning, transitions
  that actually happened, so it stays 0 in a dry run.
  - **Behaviour change:** under a non-`manual` policy the summary line gains `would
    auto-ratify M` before `(skipped:` and an eligible item line ends with ` [auto]`. Under
    `manual` both are unchanged. A dry run still never carries the real run's `auto-ratified K`.
  - The count is eligibility, not a guarantee: a real run's transition can still fail, for
    example on a race or a refused cascade.
  - A key repeated within one run no longer counts twice in the dry run. Two rationales with the
    same title in one file count once. A document ref met more than once (one file named twice, a
    directory plus a file inside it, or a live and an archived copy that a profile maps to one
    ref) is classified against the records the earlier copies would have left there, as the real
    run sees them: an identical repeat is skipped, a differing one supersedes, and a copy after a
    `rejected` first copy is a fresh write. Two rare shapes can still differ in the
    `superseded`/`skipped` split, not in the eligibility count where checked: a ref met three
    times with the first content returning, under an auto policy, and a repeat with no anchor of
    its own.
- **`find_entity` no longer calls a dangling record a decision.** Each binding was labelled
  `fact` if a fact lookup found it and `decision` otherwise, so a binding whose record exists in
  neither table (a record file removed by hand, or lost in a merge) came back as a decision that
  `get_decision` could not fetch, and each binding cost a query of its own. The types of all of an
  entity's bindings now come from one read of the index, and a binding with no record reports
  `record_type: "unknown"`. The value is additive: a client that handles `decision` and `fact`
  is unaffected. `get_entity_history` uses the same read and still skips such a binding. See the
  [reference](docs/reference/mcp-tools.md#find_entity).
- **A document status like `should not be rejected` no longer lands `rejected`.** The check for
  a turned-down status saw a negation only as `not` and one space directly before the word, so
  `should not be rejected`, `not  rejected` (two spaces), `never rejected` and `isn't rejected`
  all read as rejections, and a false `rejected` lands closed and invisible to retrieval. A
  negation is now `not`, `never` or a word ending `n't` within the three words before the word in
  the same clause. A clause ends at `,` `;` `.` `:`, a pipe, a slash, an em or en dash, or a spaced
  hyphen or `->`, so `not reviewed, rejected`, `Not accepted — rejected` and `Won't do / rejected`
  still read as rejections, as does `not rejected, rejected`. A conjunction does not end a
  clause: `Not adopted and rejected` reads as negated, and lands accepted unless `--propose` or
  a draft marker sends it to the ratification queue. See the
  [reference](docs/reference/cli.md#sidegraph-import).

## [0.9.0] — 2026-10-04

### Added

- **Host wiring that silently switched memory off is now visible.** Two field failures went
  unnoticed for weeks: hooks that ran an old install under a newer plugin, and sessions started in
  a subdirectory where the plugin was off. `SessionStart` now prints `Sidegraph <version>` right
  after the standing instruction, and two advisory checks report the wiring, each with a notice
  at most once a day (`plugin-off-in-subdirectories` only when a nested directory's own settings
  leave the plugin off).
  - `version-skew` compares the running package with the plugin manifest under
    `$CLAUDE_PLUGIN_ROOT` (or else `$PLUGIN_ROOT`, which Codex sets) by numeric parts, and says
    which side is stale. It does not run without a plugin root, a manifest named `sidegraph`, or a
    version.
  - `plugin-off-in-subdirectories` applies Claude Code's settings model (a launch directory's own
    project settings only, the repository root's `.claude/settings.local.json` for every launch,
    `enabledPlugins` merged key by key over user settings) to the directories of the repository.
    It reports a plugin enabled only in the root's `.claude/settings.json`, and nested directories
    whose own `enabledPlugins` leave it off. User settings are read from
    `$CLAUDE_CONFIG_DIR/settings.json` when that variable is set, else from `~/.claude/settings.json`. It also lists in `sidegraph-doctor` under the finding code
    `plugin-off-in-subdirectories`, and **`--check` exits `2` on it** like any finding.
  The getting-started pages now say that enabling the plugin at user scope, or in the root's
  `.claude/settings.local.json`, covers every subdirectory, and the setup skill reads the doctor
  finding. See [troubleshooting](docs/guides/troubleshooting.md#version-skew).

- **A subagent's brief carries the records for the files it names.** The task a subagent works
  on is in the brief its parent wrote, which the `SubagentStart` brief cannot see. The
  `sidegraph-pre-tool-use` entry point now also handles `Agent` (and `Task`, the older name): it
  reads the files the brief names, and the files named in a `.md`, `.txt` or `.rst` document the
  brief names (one hop, the first 64 KB), finds the records anchored to them, and returns the
  call's own input with a block appended to `prompt` (`updatedInput`; no `permissionDecision`).
  The subagent finds the block at the end of its first message. **The parent's view of its own
  call does not show it**: its transcript keeps the prompt it wrote. A path resolves exactly when
  it is an existing regular file inside the project root, and otherwise by a unique suffix among
  the anchored files (`sub/x.py` for `pkg/sub/x.py`; an ambiguous suffix names nothing), tried
  from the directory the agent was launched in before the root. A document is followed only when
  it is a regular file inside the root, and **no hop goes through a project-instruction file**
  (`CLAUDE.md`, `AGENTS.md` and their `.public` twins): they are still shown when records are
  anchored to them, but the files they list are not followed. The block is grouped by file, two
  records each, at most six record lines and 3,000 characters, and it ends with a
  `More: get_task_context(files=[…])` line for the files shown; a file that misses the sixth
  line by one still gets its first record there. It is **on by default**;
  `SIDEGRAPH_AGENT_BRIEF=off` disables it. The plugin manifests (Claude Code only, the Codex ones
  are unchanged) and the manual recipe gain a third `PreToolUse` group, matcher `Agent|Task`, on
  the same command; a hand-wired setup needs that group added. Not tested: agent-team teammates
  and `fork` spawns. See the
  [hooks reference](docs/reference/hooks.md#subagent-briefs).

- **Every subagent starts knowing that memory exists and how to ask it.** A subagent gets no
  `SessionStart` context, and Explore and Plan agents load no `CLAUDE.md` either, so nothing
  standing told one that decision memory exists. The new `sidegraph-subagent-start` hook, wired
  to `SubagentStart` in the Claude Code and Codex plugins, answers with a short brief: the same
  standing `get_task_context(files=[…])` call `SessionStart` gives the main agent, and one
  sentence of what memory holds ("N records anchored to code in M files, K of them recorded
  mistakes"). The counts are what `get_task_context` could return: live records that may surface,
  with a live or degraded binding to an entity that names a file. It carries no records, prints
  `{}` where there is nothing anchored to code, and, like `PreToolUse`, reads the index directly
  and builds no `Store`. `SIDEGRAPH_SUBAGENT_BRIEF=off` disables it. Codex records trust per hook
  definition, so approve the new hook once in `/hooks`; manual recipes for both hosts gain the
  entry. See the [hooks reference](docs/reference/hooks.md#sidegraph-subagent-start).

### Changed

- **The capture nudge comes back after more work, instead of firing once per session.** A session
  that runs for a day and spawns subagents used to get one chance to record what it decided, at
  its first substantial `Stop`, often before the work worth recording. A session that was already
  nudged is now nudged again when at least 30 minutes have passed since its last nudge and at
  least 10 commits authored since then are reachable from a local branch or `HEAD`; the text of
  that nudge ends with `Since the last capture prompt: N commits.`, and the first nudge is
  unchanged. The count is one `git log --branches HEAD`, run in the project the store belongs to
  with a 2-second timeout, and it goes by author dates, so a rebase or cherry-pick of old commits
  is not new work. A git failure means no re-arm. The last nudge is the meta key
  `capture_rearm:<session>`, which the first nudge writes too and SessionStart expires after 30
  days; a session captured by an older version has no key and counts from the `captured_at` of its
  `capture_sessions` row. The new stamp is written with a compare-and-swap, so two parallel `Stop`
  hooks cannot both nudge. A `Stop` inside the 30 minutes still exits on the read-only peek and
  runs no git: a subprocess measured on a copy of this repository's store with a 1,000-commit
  repository takes about 39 ms inside the gap and about 47 ms past it with too few commits. The
  nudge's length bound is 850 characters, up from 800, for the added sentence. The count includes
  commits that other sessions or people make on the same machine's branches.
  `SIDEGRAPH_CAPTURE_NUDGE=off` silences re-armed nudges too. See the
  [hooks reference](docs/reference/hooks.md#re-arm-after-more-work).

- **`PreToolUse` hands the agent the records of a file when it reads or edits it, instead of
  asking it to fetch them.** The hook used to print a one-line nudge (a count, or the titles of
  two records) and ask the agent to call `get_task_context`, which for a tool the host lists only
  by name means loading it first. In the field study the one nudge that named a record worked and
  the five that named counts did not, Edit and Write never nudged, and Bash, which is how current
  Claude Code reads and searches, was never wired. The hook now prints the records themselves: the
  guard line, then for each file a header and its top two records (three when the first two are
  mistakes), each as `- [kind] title — first sentence of the choice (id …)`, accepted mistakes
  first, proposals last and marked `[unratified]`, and a `More: get_task_context(files=[…])` line
  when records were left out. It covers `Read`, `Grep`, `Edit` and `Write`, and four Bash read
  commands, `sed`, `grep`, `rg` and `cat`, wired as four `if` entries on one command (`if` needs
  Claude Code 2.1.89 for correct matching; an older host runs the hook on every Bash call, which
  exits early with no output). A Bash line delivers the first three files it reads that have
  records. Each file arrives once per agent, and an agent receives at most ten files: one SQL
  statement counts and inserts a `pretool_file:<session>:<agent>:<path>` key, where `<agent>` is
  `-` for the session's own agent, so concurrent hooks cannot exceed the cap. The counting form
  (`this project has a decision memory … N domains, M decisions`) is gone, the `pretool_nudge:`
  and `pretool_nudge_path:` keys are no longer written (SessionStart still prunes them, and the
  new keys after 30 days), and a Bash read is still not a touch event. **`SIDEGRAPH_GREP_NUDGE=off`
  keeps its name and now turns off all of this**, on every tool that reads (not the `Agent`
  brief below, which has its own switch); it stops neither the hook from
  launching on a Bash call nor touch recording. A subprocess median of nine on this repository's
  store: about 26 ms when nothing is delivered, about 35 ms for a `Read` of the file with the most
  records, about 38 ms for a Bash line naming three anchored files. A hand-wired
  `.claude/settings.json` gains the Bash group (see the
  [setup guide](docs/getting-started/claude-code-setup.md#2-add-the-hooks)). The `PreToolUse`
  commands, in the plugin and in that snippet, no longer set `SIDEGRAPH_GRAPH`, which the hook
  never read: Graphify's `graphify claude install` and `uninstall` remove a `Bash` entry whose
  text mentions `graphify`, and would otherwise have removed the hand-wired group. See the
  [hooks reference](docs/reference/hooks.md#sidegraph-pre-tool-use).

- **The plugin's hot hooks start from the commit `SessionStart` resolved, not from `@main`.**
  `uv` re-resolves a branch reference on every call, about 0.8 s on a warm cache, and `Stop` and
  `PreToolUse` run many times a session. `SessionStart` now records the commit `uv` resolved for
  an `@main` install in `${XDG_CACHE_HOME:-$HOME/.cache}/sidegraph/launch-commit`: 40 hex bytes,
  one file per machine, never written by an install pinned to a tag or SHA, an editable install
  or a PyPI install. The public `Stop` and `PreToolUse` commands (Claude Code) and `Stop` (Codex)
  launch `uvx --from` that commit, which `uv` serves from its cache in about 0.2 s, and fall back
  to `@main` when there is no valid file, as before. A plugin pinned to a tag or commit ignores
  the file and launches its own ref. `SessionStart` and the MCP server still run `@main`. A release therefore reaches a running session at the next `SessionStart` on the
  machine, in any project and either host, not at its next hook call. The Codex `Stop` command is
  wrapped in `sh -c '…'` so a fish login shell parses one literal. Codex records trust per hook
  definition, so approve the changed `Stop` hook once in `/hooks`; the command no longer changes
  between releases. `sidegraph-bootstrap`'s verification finds an entry point inside such a
  `sh -c` script. See [troubleshooting](docs/guides/troubleshooting.md#the-launch-commit-file).

- **`PreToolUse` and `Stop` start about three times faster, and a tool call no longer creates a
  store.** `import sidegraph.<anything>` used to load pydantic, ulid and every model, and
  `PreToolUse` constructed a `Store`, which walks every record file, once for the touch row and
  once for the nudge. The package root now resolves its re-exports on first access;
  `PreToolUse` reads and writes `index.db` through one raw SQLite handle, with the same nudge
  text, the same one-shot claim and the same touch row; and `Stop` imports `Store` only past its
  early exits. On this repository's own store (about 1,500 record files), a subprocess median of
  nine: a hook call that does nothing falls from about 83 ms to about 25 ms, an `Edit` from about
  96 ms to about 30 ms, a `Read` from about 127 ms to about 35 ms, and the two `Stop` early exits
  from about 87 ms to about 34 ms. The handle trusts the index as the last full open left it and
  does nothing, printing `{}`, when the index is missing, a store-owned entry is a symlink, the
  `schema_version` is not this version's, `retrieval_events` has no `agent` column, or opening it
  fails. A `Store` open (a `SessionStart`, a command, a started MCP server) repairs a missing, empty or
  older-layout index and refuses a symlinked entry or an unknown `schema_version`, as before; a
  running server does not recreate a deleted index. A write that waits out the one-second lock timeout is not
  retried in that run. **Behaviour change:** a `Read` or
  `Edit` in a project without a store no longer creates `.sidegraph/`, and the nudge path no
  longer prints "creating new store"; `SessionStart` and the MCP server still create the store.
  A record that arrives mid-session can be missing from the nudge's titles until the next MCP
  call. See the [hooks reference](docs/reference/hooks.md#sidegraph-pre-tool-use).

### Fixed

- **A finished background agent, an agent-team message or a `!` command's output no longer counts
  as a typed prompt.** Claude Code writes each of these into the transcript as a `type: "user"`
  line without the `isMeta` flag, so the `Stop` gate counted it: a session with one request and two
  background agents passed the two-prompt gate at its first stop, and the capture nudge, which fires
  once per session, was spent before there was anything to record. The gate now skips content that
  starts `<task-notification>`, `<teammate-message` (the tag carries attributes, and is how a
  teammate's own session receives a message), `Another Claude session sent a message` (how the
  lead's session receives one) or `<bash-stdout>`, next to the three slash-command wrappers it
  already skipped. It also skips a line that newer Claude Code marks with
  `origin.kind: "task-notification"` or `promptSource: "system"`, which catches task
  notifications written in plain prose. A slash command the
  person typed, which starts `<command-message>`, and a `!` command's own `<bash-input>` still
  count. Codex rollouts share the prefixes. See the
  [hooks reference](docs/reference/hooks.md#sidegraph-stop).
- **A running MCP server sees a record that arrives mid-session.** The server keeps one `Store`,
  and a `Store` checks the record files only when it is opened, so after a `git pull`
  `get_task_context` and `retrieve_decisions` kept answering from the index as it stood until the
  server restarted. The `PreToolUse` hook, which opened a `Store` on every call, was what
  refreshed it, by accident. Every tool call now first re-checks the record files: a digest walk
  (about 8 ms on 1,500 files), and a rebuild only when something changed. A filesystem error during
  that check, such as a checkout deleting a record file mid-walk, does not fail the call: the tool
  answers from the previous index and one line goes to stderr.
- **One record file that does not parse no longer switches memory off.** A merge that left
  conflict markers in a decision, entity, fact or bindings file made the index rebuild raise, so
  the store could not be opened: every hook fell back to "cannot open its store", and the MCP
  server served nothing. The rebuild now skips such a file, whether it is invalid JSON, invalid
  UTF-8, a wrong shape, rejected by its model or impossible to serialise, lists it as
  `parse-error`, and loads the rest. The usual notice names the first such file, and
  `sidegraph-verify` reports each of them; a file that fails validation no longer hides its
  archived copy. A bindings file is skipped whole, so a half-valid file never leaves half of its
  anchors in the index, and its record stays retrievable without them. A file that cannot be
  opened at all (a permission or I/O error) still fails the open.
- **An archive line that cannot be read costs that line, not the store.** A line of an archive
  segment that is not valid UTF-8 or JSON, or whose decision or domain fails its model, is skipped
  with a warning in the rebuild, the rest of the segment loads, and the segment is listed as
  `bad-archive-segment`. `sidegraph-verify` reports each such line with its segment and line
  number. `sidegraph-compact` keeps the strict rule: it refuses to run over a segment it cannot
  fully read and names the segment and the line (`--dry-run` included, with exit code 1 and no
  traceback), and a hot file the rebuild left out no longer makes `--dry-run` fail with a bare
  `JSONDecodeError`.
- **A file the rebuild left out is never overwritten.** With the store open again, a write that
  recomputes a record's bindings from the index (`add_anchors`, `add_binding`) would have replaced
  a conflicted bindings file with only the new anchor. All six canonical writers now refuse to
  replace a listed file, with an error that names it. `add_anchors` checks first, so its refusal
  leaves no orphan entity file behind. `supersede_decision` and `supersede_fact` refuse to inherit
  anchors from a predecessor whose bindings file is skipped, since the successor would silently
  start with none. `sidegraph-doctor` now says a skipped bindings file is skipped (unreadable),
  not absent or empty. While an entity file is skipped, an anchor to the
  same name mints a second entity, which `sidegraph-doctor`'s `duplicate-entity` check shows once
  the file is fixed.
- **The skip warning no longer says "remove".** Removing a record file breaks the append-only
  store, and removing an archive segment destroys every archived record in it. The warning now
  says to restore the file with git or fix it by hand, and never to delete a segment. The
  `store-files-skipped` notice says the same when the first listed file is an archive segment:
  its lines that could not be read are left out, restore it with git, never delete it.
- **`sidegraph-verify` and `sidegraph-doctor` report what the rebuild leaves out.** They read an
  archive segment as one string, so a line of invalid UTF-8 made them exit 1 with "store not
  readable" and no file, and a line whose decision or domain fails its model was not reported at
  all. They now split a segment into lines as bytes and report each bad line as
  `bad-archive-segment`, with its segment and line number. A record file of invalid UTF-8, one
  nested past the recursion limit and one that validates but cannot be serialised (a lone
  surrogate) are `parse-error`s naming the file, where the first two exited 1 and the third
  reported clean. A title holding U+2028 or U+0085 no longer gives a false `bad-archive-segment`.
- **Compacting a decision whose title holds U+2028 or U+0085 no longer leaves a store that will
  not open.** The archive reader split a segment with `str.splitlines`, which breaks a line at
  those characters (the segment holds them raw), so the next rebuild raised "corrupt archive
  segment". A segment is now split as bytes, at `\n` and `\r` only.

## [0.8.0] — 2026-10-03

### Added

- **`get_task_context` says where the memory is when your file has none.** A file seed the graph
  lacks, or one that resolved with no current record anchored to it, now gets a `## Nearest anchored`
  sentence naming up to three files that do carry records: the graph neighbours first (the two
  with the most records), then the files under the nearest directory that has any, skipping a
  directory that holds more than a quarter of all anchored files (and more than four) and never
  the repository root.
  When the answer has no decision memory at all, the records of those files follow under `##
  Nearest anchored records (not anchored to your files)`, labelled as not about your files, with
  the same supersede line the main answer carries. An empty answer carries the sentence under `##
  Why this is empty`. At most three seeds get a sentence. The records count as shown in
  `sidegraph-stats`, and the neighbour files are never recorded as seeds. See
  [the tool reference](docs/reference/mcp-tools.md#the-nearest-anchored-records).

- **Records that never reach the team are now visible.** A record follows the branch and
  checkout it was written on, and on one field corpus two supersessions sat uncommitted for five
  days and 32 proposals lived only on branches that `main`'s session start never saw. Two new
  checks run at session start. `store-uncommitted` (degraded, with a notice, also in
  `sidegraph-doctor` and `sidegraph-stats`) reports store files nobody committed for a day, aged
  by the ULID in a new file's name (a `git stash` cannot rewrite it) and by the modification time
  otherwise; fully staged files do not count, so `sidegraph-doctor --check` in a pre-commit hook
  never blocks the fixing commit. `branch-only-records` (advisory) scans every unmerged local branch,
  oldest first, for open records the default branch lacks (each counted once, for the newest
  branch that holds it), and sends a notice when such a branch is more than a week old: the fix is
  to merge it. The write tools (`add_decision`,
  `supersede_decision`, `add_fact`, `supersede_fact`, `add_anchors`, `add_domain`,
  `supersede_domain`, and the written elements of `propose_decisions` and `propose_domains`) add a
  `commit_hint` to their result when the store is inside a git repository, except a store that is a
  symlink to a directory outside it: git commits the link, not the records behind it. Where records
  are written does not change. See the
  [troubleshooting guide](docs/guides/troubleshooting.md#store-uncommitted) and the
  [MCP tools reference](docs/reference/mcp-tools.md#commit-hint).

- **Sidegraph tells you when it needs attention, not only the model.** One list of integrity
  checks now runs at every session start and in `sidegraph-doctor` and `sidegraph-stats`. The model
  still gets a status line per problem, with the five existing lines unchanged and in the same
  order. Problems that need a person also reach you as a `systemMessage`, which Claude Code shows as
  a warning: at most once a day for each check, again at once when a problem gets worse, and not
  again once the check finds nothing. New checks: a store that cannot be opened (a merge conflict
  left in `.sidegraph/`, a damaged index, a store written by another version) now says so and
  names the fix instead of switching memory off silently; a missing or unreadable code graph;
  open records whose every code anchor is orphaned (degraded, with a notice, when three or more were
  written in the last 14 days; advisory otherwise); and store files the last reload could not
  index. A proposal that has waited 30 days earns a notice too. `sidegraph-doctor` gains an
  `orphaned-record` finding and, with no graph, a skipped-checks line (`"graph"` in `--json`'s
  `skipped`) instead of a finding, so `--check` does not start failing CI jobs that run without
  one. `sidegraph-stats` opens with a `HEALTH` line (`health` in `--json`). The checks, their
  severities and fixes are in the new [troubleshooting guide](docs/guides/troubleshooting.md), and
  the output is in the [hooks reference](docs/reference/hooks.md#notices-for-the-human).

- **`sidegraph-init` asks whether to keep the code graph fresh, and installs the hook that does
  it.** A graph nobody rebuilds goes stale, and on one field corpus it fell 314 commits behind
  because the setup hint was printed and skipped. In a terminal, init now asks once (default yes);
  `--hooks` installs without asking, `--no-hooks` declines and records it
  (`git config sidegraph.graphRefresh false`), and `--remove-hooks` takes everything out and exits
  without creating a store (it exits 1, and says the removal was partial, when a hook is a symlink
  or has damaged markers and so keeps its block). The hook is a marked block in `post-commit`, `post-merge` and
  `post-checkout`, inserted right after the shebang line so that a foreign hook that ends in `exit`
  cannot skip it, plus a helper that rebuilds the graph in the background, in the main checkout
  only (a linked worktree reads its graph), one rebuild at a time. It never replaces a hook: one that
  is a symlink, not executable, CRLF or not a shell script is left alone and the line to add by hand
  is printed. With `core.hooksPath` set it writes no hook file and prints the lines instead. Without
  a terminal nothing is written, and a new advisory check, `refresh-hook-missing`, tells the model
  to ask you, and tells you once a day, until the hook is installed or declined. A call you add by hand
  counts only when its hook is executable and the call is not in a comment. The three flags are
  a Committed surface ([stability](docs/reference/stability.md)); see
  [keeping the graph fresh](docs/integrations/graphify.md#keeping-the-graph-fresh-git-hooks) and the
  [troubleshooting guide](docs/guides/troubleshooting.md#refresh-hook-missing).

### Changed

- **`get_task_context` reads a wrong seed the way you meant it, and an empty answer says why.**
  A seed the graph does not hold as written used to come back as "No context found." Now `./x.py`,
  `x.py:12`, an absolute path inside the repository, a missing or invented directory prefix, a bare
  file name, a directory, and a `Type.member` with no file are read through a short ladder, and a
  `## How your seeds were read` block says what each one became and that a rewrite is a guess. A
  file that exists on disk but not in the graph is never swapped for a namesake. A directory reads
  as up to eight files, or is listed when it holds more than 24. A path that differs from a graph
  file only by letter case reads as that file, even on a case-insensitive filesystem. A path or
  name that could mean several is reported and read as none. Guessed seeds rank in the related
  tier below the seeds you got right. The not-in-graph block now names the normalised path, so
  `./pkg/n.py` gets the stale-or-new advice instead of "check the path". A name with no file that
  matches several symbols is no longer expanded to all of them: it is reported as ambiguous. A call
  with no seeds at all names the accepted domains you can drill into. Telemetry records a rewritten
  path under the path that was read and a directory under its normalised key, and keeps a seed
  whose name starts with `..` that it used to drop. See
  [the tool reference](docs/reference/mcp-tools.md#seeds-are-read-tolerantly).

### Fixed

- **A symlinked store's capture commit, code drift and refresh-hook check come from the project
  that holds the link.** A store can be a symlink (`.sidegraph -> ../shared/store`). Its records
  are anchored to code in the project that holds the link, but git resolved the link and answered
  for the repository it points into: `provenance.commit` named that repository's `HEAD`, or was
  empty when the target sits in no repository, so the code-drift check passed silently or never
  ran, and the refresh-hook check read the wrong hooks. Capture now stamps the project's `HEAD`
  (empty while the project has no commits), the code-drift check diffs it in the project's
  repository, and the refresh-hook check reads the project's hooks and recorded choice, the ones
  `sidegraph-init` writes. A store that is not a symlink behaves as before, and
  `--against` (`sidegraph-verify`, `sidegraph-doctor`) still diffs the history of the repository
  that holds the store's files. Three behaviour changes come with it. A store directory that is itself a repository or
  submodule inside another repository now stamps the enclosing project's `HEAD` and measures drift
  there, and its refresh-hook check now runs against the enclosing project; a top-level store
  repository with no enclosing one is unchanged. A record stamped before the fix with the link
  target's (or the nested repository's) `HEAD` now gets `sidegraph-doctor`'s existing
  `code-drift: git unavailable — check skipped` note for that commit, where it used to pass
  silently. And the records of a symlinked store now match in git-bindings rule (a) and in
  `sidegraph-blame`, which read `provenance.commit`. See [the store
  format](docs/reference/store-format.md).

### Security

- **The lockfile moves `PyJWT` from 2.13.0 to 2.15.1 and `virtualenv` from 21.7.0 to
  21.14.4.** The PyJWT 2.14.0 and 2.15.0 fixes cover one critical advisory (an asymmetric
  PEM key with mutated whitespace skips the HMAC key-confusion guard), five high ones (key
  material accepted as HMAC secrets, JWKS redirects, a BOM bypass) and several moderate
  ones. The virtualenv fixes cover seed wheels that were not integrity-checked and
  activation scripts that run commands embedded in a path or a prompt. PyJWT reaches Sidegraph only
  through the MCP SDK's `crypto` extra, and Sidegraph never decodes a token; virtualenv is
  a development dependency through pre-commit. The published package pins neither, so this
  changes development and CI environments and installs made from `uv.lock`; a fresh install
  already resolves fixed versions.

## [0.7.0] — 2026-10-02

### Changed

- **The hooks and the MCP server look a missing relative store up inside the repository.** The
  precedence between `--db`, `SIDEGRAPH_DIR`, `SIDEGRAPH_DB` and the default is unchanged, and a
  store that exists where its relative path is anchored still wins. What is new: when a relative
  `SIDEGRAPH_DIR` (or the default `.sidegraph`) does not exist there, the three hooks and the MCP
  server visit the parent directories, nearest first, up to and including the repository root (the
  nearest directory holding a `.git` entry, a directory or a file), and use the first store found.
  The lookup never leaves the repository (a `.git` entry at your home directory or above it is not
  a repository root, so a dotfiles repository does not turn `~/.sidegraph` into every project's
  store) and does not run for `--db`, an absolute `SIDEGRAPH_DIR`, `SIDEGRAPH_DB`, a value with a
  `..` part, or an anchor that is a symlink. The CLI, `sidegraph-init`
  and `sidegraph-bootstrap` are unchanged: from a subdirectory they still need `--db`. To keep the
  old outcome on a host surface, pass an absolute `SIDEGRAPH_DIR`.

### Fixed

- **A SessionStart hook registered twice on one host no longer injects the map twice.** Two
  copies firing for one session at once both read the old duplicate-check ledger and both emitted;
  the check now decides and stamps inside one write transaction, and a duplicate still answers
  without waiting for a lock. The ledger keeps one row, so a repeat is still let through when
  another session starts in between, or when two sessions with doubled hooks start together.
- **Sync's moved rung adopts only a real move.** When an anchor's file is gone, sync looks the
  name up across the whole graph and follows a unique hit to its new file. That lookup ignores
  case and decoration, and the check behind it (the old path is out of `HEAD`, the new one is in
  it) did not ask whether the new path was there before. A type deleted together with its file
  could therefore be re-anchored onto an unrelated file that held an old member of the same name:
  a deleted `Priority` followed `.priority` into another file, silently rewriting the entity's
  committed `descriptor.file_path`. Two rules now close it. The hit must be the same name once
  the call decoration (`()`, a leading `.`) is stripped from both sides, with case kept. And git
  must show the new path arriving in the change that removed the old one: the mainline commit that
  deleted the old path (a branch merged with `--no-ff` counts as one change) must have a first
  parent without the new path and must hold it itself. With `SIDEGRAPH_TRUST_DIRTY_TREE=on` and the
  old path still in `HEAD`, the new path must be absent from `HEAD`. Every git failure refuses, as
  does a history with no deletion in it, so a move out of a path git never held (a gitignored
  directory) and a move that a shallow clone cannot prove now end `orphaned`, which
  `sidegraph:heal-anchors` repairs, instead of being adopted. An uncommitted delete onto a path
  that is already in `HEAD` is `orphaned` too, not remembered as a move waiting for a commit: no
  commit can make it one. The search matches the old path literally (a path such as
  `app/[id]/view.tsx` is not a glob) and ignores `log.showSignature`.

  Some real moves are refused as well, because git's history alone does not show them as one
  change. Each ends `orphaned` and `sidegraph:heal-anchors` re-anchors it:
  - the new file added in one commit and the old one deleted in another on the first-parent line,
    including a branch merged fast-forward or rebase-merged;
  - a second move before any sync ran (`A` to `B` to `C` while the descriptor still names `A`);
  - an old path that was re-added and then deleted again.

  To check what an earlier release adopted, list the descriptor rewrites:
  `git log -p --diff-filter=M -- .sidegraph/entities/ | grep -E '^(commit |[-+]\s+"file_path")'`.
  A rewrite is a real move only if the new path was added by the commit that deleted the old one
  (`git log --first-parent -m -1 --diff-filter=D -- <old path>` finds that commit; the new path
  must be missing from its first parent and present in it). Re-anchor a wrong one by superseding
  the record with fresh anchors.

- **The `SessionStart` instruction names a call the tool accepts, and a domain's mistake count
  counts what the domain holds.** The standing line told the agent to call
  `get_task_context(seeds)`, but the tool takes `files` and `entities` and rejects anything else,
  so an agent that followed it made a call that failed validation. It now says
  `get_task_context(files=[…])` with repo-relative paths, points at the check-plan skill before a
  non-trivial change when it is available, and says to load the tool first if the host lists it
  only by name. Separately, the per-domain count in the `SessionStart` map read "0 mistake(s)"
  over a domain whose gotchas were anchored to its own code, because it counted only decisions
  tagged to the domain itself. It now counts the accepted `gotcha`, `lesson` and `constraint`
  decisions that `drill_down` serves for the domain, so the two show one number. The map's cache
  records the store's digest, so a retrieval call on an unchanged store no longer rebuilds it, and
  `SessionStart` reads the unratified list without building the whole map. The bindings table gains
  an index by entity (an existing store gets it on its next open), which takes a rebuild of the map
  from about 0.1 s to under 0.03 s on a real store, so the cost of a session start is what it was
  before the count changed, also right after a store change and in a linked worktree. A worktree
  builds its map with the main checkout's graph reader, so it counts the same decisions the main
  checkout does. A map written by a path that has no graph reader (ratify, capture) leaves out
  decisions anchored to a whole document until the next sync.

- **A Claude Code subagent gets its own read nudges, and its touches are told apart.** A
  subagent's hook payload carries its parent's session id plus an `agent_id` of its own, and
  the `PreToolUse` nudge keys were per session: once the main agent had been nudged, every
  subagent it started read anchored files blind. Each agent, the session's own and every
  subagent, now gets one generic and one path-specific nudge. The
  keys are claimed in a single statement, so a subagent's parallel opening reads cannot both
  nudge, and `SessionStart` expires keys older than 30 days. The `retrieval_events` journal
  gains a nullable `agent` column, added to an existing index on its next open, that records
  which subagent made a touch; the row stays under the parent's session, so `sidegraph-stats`
  counts the same sessions as before. Only `agent_id` counts, never `agent_type`: a main
  session started with `claude --agent <name>` is still the session's own agent.

- **An anchor written `Type.member` now resolves to the member.** Graphify labels a method
  `.playClip()` and links it to its type, an agent writes `AudioPlayback.playClip`, and the two
  never met: the anchor was born orphaned, and a seed naming it never reached the record, which
  surfaced only through its community, as an unratified proposal. With a `file_path`, a name
  with no exact match now falls back to a member of the named type in that file. It is for code
  identifiers only (prose, a numbered heading or a hyphenated file name never reads as a
  member). The name is split at the last `.`, `::` or `#` and the member is compared with its
  case kept. A candidate that an edge ties to a different type is refused, and the answer stays
  orphaned, never guessed, when several remain or when the file holds a case-only twin of the
  member (a struct `Message` beside a method `.message()`, which the store treats as one
  anchor). Without a file, and for a path-qualified name (`src/pkg/mod.py`), nothing changes.
  On the read path a seed that names a stored anchor, and every node a seed resolves to, now
  map to their store entities by the engine mapping, in the neighbour walk as well, so such a
  record ranks as a mistake or decision again. The first `sidegraph-sync` after the upgrade
  reruns once on its own (the sync stamp now carries a resolver revision, which a report does
  not show) and heals the orphans this left behind. The skills and guides no longer say
  `Type.member` names never resolve; the bare name with its file stays the preferred form.

- **A hook command that cannot start no longer blocks or loops the host.** On `Stop`, both hosts
  feed a hook's stderr back when the hook exits 2: Codex continues the turn, and Claude Code
  continues the conversation, and Claude Code also blocks the tool call on `PreToolUse`. `uv`
  exits 2 on some of its own errors (a project it cannot find, a cache it cannot write) and `dash`
  exits 2 when the `cd` fails, so a hook command that never reached Python could do exactly that,
  over and over in a headless `codex exec` run. Every shipped hook command, in both plugins and in
  the manual recipes in the docs, now ends with a guard: `Stop` and `PreToolUse` answer `{}`, and
  `SessionStart` answers a one-line `systemMessage` that says the hook could not start and to run
  the hook command in a terminal to see the error. A command that starts Python behaves as
  before. **Codex users: approve the two hooks again once after updating.** Codex records trust
  per hook definition and the definition includes its command, so the changed commands do not run
  until you approve them in `/hooks` or at the next interactive session's trust prompt. **If you
  wired the hooks by hand**, append the guard to your own commands in `.claude/settings.json` or
  `.codex/hooks.json`; the recipes in the docs show it. The Codex page also now says how to run a
  headless review without Sidegraph's hooks.
- **The capture nudge now arms on Codex.** The Stop hook's substance gate understood only Claude
  Code transcripts, so on a Codex rollout it counted zero prompts and never nudged: every Codex
  session ended without the capture reminder. The gate now reads a rollout too. A person's prompt
  is a user message that is not text Codex wrote itself (the project instructions and environment
  blocks, plugin and skill blocks, an aborted-turn note, a Stop hook's own block reason fed back);
  nor does an answer to the agent's question, which arrives mid-turn, count as one. Each prompt
  counts once although Codex mirrors it as an event. A thread arms after two real prompts, never
  on tool calls. Subagent threads, Codex's automatic reviewer and headless `codex exec` runs, including
  ones started through the Codex TypeScript SDK, never arm, so a review panel's `-o` output is
  never replaced by a continuation. The nudge text, the once-per-session ledger and the hook
  definitions are unchanged, so Codex's trust in the installed hooks stays valid. Claude Code
  sessions are counted exactly as before.
- **A session started in a subdirectory no longer opens a second, empty store.** Claude Code sets
  `CLAUDE_PROJECT_DIR` to the directory it was launched in, so a launch in `repo/pkg` with the
  plugin active created `repo/pkg/.sidegraph` beside the repository's own store, and the session
  saw no memory. The hooks and the MCP server now use `repo/.sidegraph`, record touches relative
  to it (`pkg/a.py`, so they join the anchors) and keep the nested-store case (`.config/sidegraph`)
  repo-relative. The hooks also read the graph the store's project holds, as the CLI and the MCP
  server do, so a store in a nested directory finds its own `graphify-out/graph.json`; a relative
  `SIDEGRAPH_GRAPH` is no longer looked up under `$CLAUDE_PROJECT_DIR`. A store the old behaviour
  already created is not touched: when the store a session uses is empty and the repository's
  store above it holds records, `SessionStart` adds one line naming both. Remove the empty
  `<subdirectory>/.sidegraph` to use the repository's. A stray store that holds any record (one
  proposed decision from an old capture is enough) is not reported and keeps hiding the
  repository's: review it with `sidegraph-ratify --db <subdirectory>/.sidegraph`, record what
  matters again in the repository's store, then remove the stray directory.

- **A code graph that never caught up with `HEAD` now says so.** Nothing compared the commit
  `graph.json` was built at (`built_at_commit`) with `HEAD`, so a graph stuck at an old commit
  looked up to date for good, and every `get_task_context` call seeded with a file added since
  returned a bare `No context found.` The comparison now runs in the engine reader and counts a
  graph as stale only when a file it should hold changed or appeared since the build (a commit
  touching only file types the graph does not hold does not, and a graph built from a dirty tree
  and committed afterwards does not). It surfaces in four places:
  - `SessionStart` adds one line when the graph is stale, with the rebuild command
    (`graphify update .` from the repository root);
  - `get_task_context` appends a `## Not in the code graph` block after its answer when a seed is
    not a file the graph holds, saying whether the graph is stale, shows no committed change since
    its build (the file may be newer than the build, or one the engine skips) or could not be
    compared, or whether the path is a directory, missing or not a normalized repo-relative path
    (an absolute path, `./x`). Seeds the graph holds leave the answer byte-identical and cost no git call;
  - `sidegraph-doctor` reports a new advisory finding, `graph-stale`. **`sidegraph-doctor --check`
    now exits `2` on a stale graph**; a CI job that rebuilds the graph before running doctor is
    unaffected;
  - `sidegraph-stats` adds a `stale:` continuation line under the GRAPH counts, and its `--json`
    gains `graph.freshness`, `built_at`, `commits_behind` and `stale_files`.

  The docs no longer call a missed refresh "self-healing": the lazy check re-syncs a graph that
  was rebuilt, and only a rebuild fixes one that never was.

- **A linked worktree reads the main checkout's code graph, and a missing graph is said.**
  `graphify-out/` is gitignored, so a `git worktree add` checkout had the tracked store and no
  graph, and `get_task_context` resolved nothing there. When the store's own graph is missing and
  its repository is a linked worktree of a main checkout, the read tools (`get_task_context`,
  `query_structure`, `query_decisions`, `drill_down`) and `SessionStart` now open the main
  checkout's graph, found from the worktree's `.git` file alone (no git call). That graph is synced
  index-only: a worktree's index starts cold, and without the derived state (domain communities,
  community bindings, engine mappings) `drill_down` lost most of a domain's decisions and
  `get_task_context` its `## Related` section. The sync never rewrites a tracked file (its moved
  rung, the one step that can, abstains), so the worktree's store stays as git checked it out.
  `SessionStart` builds the domain map in memory from the store, adds a line saying whose graph it
  reads, and names the main checkout in its stale-graph line. `get_task_context` tells a file that
  exists only on the branch apart from one the main checkout's graph is stale for. A file the
  branch changed that the main checkout also has is described as it is in the main checkout (its
  symbols and the edges between them), and nothing warns about it.
  `sync_anchors`, `list_domain_candidates`, every write tool and every CLI default keep reading the
  store's own graph. A bare repository (also one cloned into `x/.git`), a git directory that is
  separate and not itself named `.git`, a submodule and a plain `git clone` have no main checkout
  to borrow from.
- **`get_task_context` says when there is no code graph at all.** With no reader and at least one
  seed, the answer ends with a `## No code graph` block naming the path that was looked at and
  how to build it, instead of an answer that looked like a search with no hits. A graph that is
  there and cannot be read is reported as not readable, not as missing.

## [0.6.0] — 2026-10-01

### Added

- **`sidegraph-verify` reports `unsafe-record-id`.** A record file, `bindings/` file or
  archive line whose id is not a single safe path segment is now a finding, and a
  non-string id in a record or archive file no longer crashes the run with `unhashable type`.
- **`sidegraph-verify` reports a symlinked store entry as `symlinked-store-entry`.** One
  violation per store-owned directory or file that is a symlink, so a committed link fails the
  CI gate; `sidegraph-doctor` inherits it.

### Changed

- **A `--graph` typed as a relative path resolves against the shell in `sidegraph-ratify`
  and `sidegraph-stats`.** It used to resolve against the store's project. The default and
  `$SIDEGRAPH_GRAPH` still follow the store. The same holds in every command that reads a
  graph, so the copy-and-sync workflow works with `--graph graphify-out/graph.json` typed from
  the repository.
- **A store in a nested directory needs an absolute `SIDEGRAPH_GRAPH`.** With
  `SIDEGRAPH_DIR=.config/sidegraph` and a relative `SIDEGRAPH_GRAPH`, the CLI now looks for the
  graph under `.config/` (the store's project) instead of using the shell's copy. A command
  that needs the graph fails with a hint; `init`, `ratify`, `doctor` and `stats`, for which it
  is optional, continue and print the hint (`stats` reports its graph metrics as unavailable). Set an absolute `SIDEGRAPH_GRAPH` or pass `--graph`. The MCP server now
  follows the same rule (next entry); the hooks are unaffected.
- **The MCP server reads the graph that belongs to its store.** A relative `SIDEGRAPH_GRAPH`
  (or the default `graphify-out/graph.json`) used to resolve against the server's working
  directory, so a store reached by an absolute `SIDEGRAPH_DIR`, or a store in a nested directory,
  could be synced against one project's graph by the CLI and another's by `sync_anchors` and the
  retrieval tools, and the store's graph version flipped back and forth. It now resolves against
  the store's project, the same rule the CLI uses, and an empty `SIDEGRAPH_GRAPH` counts as unset.
  With the default layout (`.sidegraph` in the project, the server started there) nothing changes.
  A nested store needs an absolute `SIDEGRAPH_GRAPH`; `sync_anchors` reports `graph not readable`
  with the path and names the graph it found beside the working directory, when there is one.
- **A document is imported again once, if its `provenance.ref` changes.** A document
  imported before this release from a subdirectory or by an absolute path is imported
  again under its repository path. The old record stays. A leftover that is still `proposed` can be dropped with
  `sidegraph-ratify --drop <id>`. An `accepted` leftover has no one-step retirement: leave
  it, or supersede it by hand with `supersede_decision`, which writes a new record.
- **`sidegraph-import --path` (and domain `--paths`) match on directory boundaries.**
  `--path payments` no longer imports `payments_v2/b.py`, and a partial-name prefix such as
  `--path docs/adr/00` matches nothing; a prefix matches a file under that directory or
  that exact file. `--path ""` still matches everything, and mixed with a real prefix it is
  ignored. The domain `--paths` help already behaved this way and now says so.
- **The Stop hook skips the transcript of a session that is already captured.** It now peeks
  at the capture ledger read-only before parsing the transcript, so every Stop after the
  capturing one no longer re-reads the whole file.

### Fixed

- **The derived initiative names the store's repository branch.** It used to come from the
  branch of whatever directory the MCP server or CLI ran in. An inherited `GIT_DIR` or
  `GIT_WORK_TREE` no longer redirects either the derived initiative or the captured commit.
- **A timestamp in the future no longer counts as fresh.** The capture session-id fallback and
  the session attribution of retrieval telemetry treated a marker stamped ahead of the clock
  as current; they now ignore it. The SessionStart dedupe still treats a same-session stamp
  less than 60 seconds ahead as a duplicate (a parallel hook can write one), but a stamp
  further ahead no longer suppresses the map until the clock catches up.
- **Every CLI command that takes a store and a `--graph` pairs the store with its own
  project's graph by default.** `sidegraph-sync`, `sidegraph-import` (both modes),
  `sidegraph-domains bootstrap`, `sidegraph-doctor` and `sidegraph-init` (whose found/missing
  line used the shell's path) read the default graph relative to the
  shell, so `--db A/.sidegraph` run from project B stamped A's store with B's graph version
  and could rewrite A's anchors, import decisions, or bootstrap domains from B's graph. The
  default and `$SIDEGRAPH_GRAPH` (an empty value counts as unset) now resolve against the
  store's project, as `sidegraph-ratify` and `sidegraph-stats` already did; a store reached
  through a symlinked `.sidegraph` keeps the link's project. When the store's project has no
  graph but the same path exists beside the shell (a store copied elsewhere), one stderr hint
  names `--graph <path>`; when both exist, a note says which was used. Error lines name the
  resolved path.
- **`SIDEGRAPH_DB` naming a missing path no longer scaffolds its parent.** A missing
  `SIDEGRAPH_DB=/proj/.sidegraph`, or a dangling link, resolved to `/proj` and a store was
  created in the project root. Only a path ending in `.db` is rescued to its parent now; any
  other missing path is used as given, and a dangling link fails to open without creating
  anything.
- **`sidegraph-sync --check` documents domain-refresh failures.** The help and the module
  docstring omitted the finding that already makes `--check` exit 2.
- **A move left `moved_uncommitted` is now re-verified after you commit it, even when the
  graph was not rebuilt.** Committing a rename does not change `graph.json`, so the version
  gate skipped every later sync and the leaf kept its old path until `--force`. Sync now
  remembers such entities with the git `HEAD` it saw, and the first sync after `HEAD` moves
  re-verifies just them (a narrow pass that leaves domain membership alone). The comment that
  promised the next sync would heal it was wrong, and is corrected.
- **A decision with two leaves in one community no longer loses that community's binding when
  one leaf leaves it.** Both leaves share one Tier-1 `community:*` row, and a renumber that
  moved one leaf orphaned the row the other still held, so the decision stopped surfacing for
  that community. Sync now settles a record's community rows after every leaf has been
  rebound, and a new row carries the moved leaf's relation instead of `affects`. Damage from
  earlier syncs is repaired when a later repoint touches the record, or when the index is
  next rebuilt from the committed files.
- **Secret redaction covers quoted values and quoted keys.** `password: "one two"`,
  `` token: `abc def` `` and `password = 'a b c'` were cut at the first space, leaving the rest
  of the secret in the store, and `{"password": "hunter2 two"}` was not matched at all. A
  quoted value is now taken whole, with any text glued to its closing quote, and a quoted
  key matches too. JSON keys such as `"token_count"` now redact like the unquoted
  `token_count:` already did. An escaped quote (`"alpha\" beta"`) does not end a quoted
  value, and a quoted key stops at the next JSON field, so `{"password":"x y","reason":"z"}`
  keeps `reason`.
- **A decision whose attached fact failed is left proposed under an auto-ratify policy,** and
  an auto-accepted fact's write-guard message points to `add_anchors` instead of a drop that
  the store refuses.
- **An initiative name is redacted before it becomes an entity, on every write path.** A
  secret in `initiative`, or in a branch name the propose path derives one from, used to land
  in the canonical `initiative:<name>` entity file. A blank or all-secret initiative now binds
  nothing, and a padded name is trimmed (`"  proj  "` keys as `initiative:proj`).
- **`add_decision` binds its initiative with no graph or no anchors.** The Tier-0 binding was
  made only inside the per-anchor loop, so a call without a reader or without an anchor
  dropped it silently.
- **`add_domain`, `supersede_domain` and `sidegraph-domains add` redact the title and
  summary.** Only `propose_domains` and the bootstrap did. The MCP results now carry
  `redactions`, and the CLI prints a count line when it redacted something.
- **`propose_decisions` dedups a decision on its redacted title.** A title that held a secret
  was compared raw against the stored, redacted one, so proposing it twice wrote it twice.
- **One failing draft no longer aborts a propose batch.** A step after the write (anchors,
  initiative, tags, attached facts, auto-ratify) now leaves the result `written` with a
  `reason`; an error before the write makes that draft `rejected`; each attached fact and each
  domain is isolated the same way, and a failed TOC rebuild after `propose_domains` is
  reported as a `toc:` warning. `KeyboardInterrupt` still propagates.
- **A record id can no longer become a path outside the store.** Every canonical writer built
  `<dir>/<id>.json` from the id as given, so an id like `../../x` wrote outside the store.
  The store now refuses to write an id that is not a single path segment, and the OKF export
  skips such a decision, fact or entity with a warning.
- **A canonical file whose JSON id does not match its filename is skipped on reload, with a
  warning on every open.** A file with a crafted id was indexed under that id, so one later
  ratify could write outside the store. Duplicate ids let the later file silently win, and a
  file with no id got a fresh ULID on every rebuild. Such files are now left out of the index
  and named in a warning until they are fixed or removed. An existing index reloads once to
  apply the rule. An archive line with an unsafe or non-string id is skipped instead of
  making `Store()` fail.
- **An interrupted legacy migration no longer loses its staged work.** The legacy file is
  renamed to its backup only after the staged directories have moved in, so an interruption
  leaves it in place and the next open migrates again. A bare-file migration, which has to
  rename first, keeps its staging directory and leaves a sentinel so the next open says what
  to do. A sentinel younger than 60 seconds means a migration is running now: the open
  refuses with "retry in a minute" and touches nothing, and deleting that sentinel early is
  unsafe. A legacy row with an unsafe id fails the migration before anything is written, and
  a row whose JSON omits its id takes its SQL primary key instead of a fresh one per retry.
- **The bootstrap catalog applies the same identity rule.** A record file with no id was
  given a fresh ULID on every load, so the catalog fingerprint changed between two loads of
  one store. Such files are now skipped with a warning.
- **The store refuses a symlinked directory or store file inside itself.** A symlinked
  `decisions/` sent every record write, from the MCP server, the hooks and bootstrap alike, to
  the link's target, and a symlinked `index.db` made SQLite write there. `Store()` now raises
  before any migration or write, naming the entry, and `sidegraph-bootstrap` refuses before
  the review prompts. A symlinked store root stays allowed. Bootstrap's action summary now
  names the store path and any symlink between the repository root and it.
- **`sidegraph-bootstrap --report` no longer overwrites a file it is hard-linked to, and
  protects the Codex hooks file the verifier really reads.** The guard compared resolved
  paths, so a hard link to a host config passed it and the report truncated the shared file.
  It also protected only the legacy `.codex/hooks/hooks.json`, not `.codex/hooks.json`. The
  report is now published by replace, and one list of host-config paths feeds both the
  verifier and the guard. The guard covers every host's config file, whichever `--host` is
  selected.
- **`sidegraph-import --docs` keys a document inside the repository by its repository path,
  whatever directory it runs from.** Run from a subdirectory or given an absolute path, a
  document used to miss its file node in the graph, skip as unanchorable, and get a
  different `provenance.ref` from the same document imported at the root. Profile discovery
  also finds the profile's documents from any directory in the repository, and the
  unanchorable warning now fires only outside a git work tree, where the current directory
  stands in for the root. Build the graph from the repository root: a graph built from a
  subdirectory leaves documents unanchorable.
- **`--docs` refuses a markdown file that is a symlink to a target outside the repository.**
  It used to read the target under `--any-doc`. The document is counted as `refused: a symlink
  pointing outside the repository`, and so is a profile-discovery hit that resolves outside
  the repository (for example through a symlinked directory). A symlinked directory inside
  the repository that points inside it imports under the path you named, and one that points
  outside the repository is refused. A symlink to a file inside the repository imports under
  its link path.
- **A re-import repairs a record that has no anchors.** A document whose record was written
  but whose bindings never landed (a run that stopped in between, leaving no anchor other
  than `tag:` bindings) used to be skipped as existing for good. It is now bound on the next import and reported as `had their anchors
  repaired`.
- **The `import_docs` docstring describes what it does:** the five compared fields, the
  statuses it matches, the repair and the refusal.
- **`sidegraph-init` no longer writes `.claude/settings.json` through a symlink, and no
  longer prints a traceback when the write fails.** A symlinked `.claude/` or `settings.json`
  (live or dangling) is left untouched and the `env` line to add by hand is printed. A merge
  into an existing file is now published by replacing it atomically, so an interruption
  cannot leave a truncated file, and any write failure (a read-only `.claude/`, for example)
  is reported the same way instead of raising. An `env` block that is `null` or not an
  object, and a settings file that changes while init runs, are skipped the same way, not
  raised, and a link swapped in just before the write is refused. A write-protected file is
  respected when init runs as root too.
- **`sidegraph-doctor`, the drift refresh the session hooks run, and `sidegraph-stats` now
  open the index correctly when the store's path contains `#`, `?`, or `%` followed by two
  hex digits.** Their read-only SQLite URI was built from the unquoted path.
  **Doctor reported its index checks as skipped**, blaming a missing index and suggesting
  `sidegraph-sync`, which could not help. **The session drift refresh silently stopped
  excluding orphaned bindings.** **Stats failed.** For `#` and `?`, an empty file was also
  created at the store path cut short at that character, and an unrelated database there
  could be read instead.
- **The session-link gate checks every line that gets published.** Lines starting with `#` in
  a PR description, and in commit messages made with `git commit -m`/`-F`, which git records,
  are now checked. The PR title and the PR's recorded commit messages are checked too. The
  check re-runs when a PR description is edited. The public repository runs the check too:
  the release snapshot ships the checker, and the workflow fails when the checker is missing
  instead of skipping.
- **`sidegraph-export-okf` refuses a symlinked `--out`, and a failed export no longer
  destroys the previous one.** A symlinked output directory used to be written through, or
  cleared, wherever it pointed, and a write that failed midway left a partial bundle after
  the old export was already deleted. The new bundle is now built beside `--out` and
  swapped in only when complete, except for a mount point, a `--out` that is the current
  directory, an unwritable or non-directory parent, or a previous export that cannot be
  renamed aside, which are written in place as before (a write failure there can leave a
  partial export). The in-place write goes to the validated, resolved directory.
- **An unreadable store or graph directory no longer ends in a traceback.** On Python 3.13 a store or
  graph whose directory could not be read (permission denied) made `sidegraph-sync`,
  `sidegraph-import`, `sidegraph-domains bootstrap`, `sidegraph-init`, `sidegraph-stats` and
  `sidegraph-ratify` (on a domain accept) exit with an uncaught `PermissionError`. An unreadable
  store is now reported on the command's error line (exit 1; 2 for `sidegraph-stats`). An
  unreadable graph is treated as a missing one: `sidegraph-sync`, `sidegraph-import` and
  `sidegraph-domains bootstrap` stop with `graph not readable`, and the other commands carry on
  without a graph.
  A working directory that cannot be read skips the graph hint and the `sync_anchors` hint instead of
  raising; other code that resolves a relative path against it may still raise.
- **A retried Tier-1 reconcile that could not run is no longer reported as done.** A
  remembered community reconcile whose record still has a live or degraded Tier-2 anchor
  with no recorded community kept being treated as a success: the key was cleared, the sync
  said `moved`, and the stale row stayed live. It is now kept, and retried silently on every
  sync.
- **Sync, verify and doctor ask git about the repository their own files are in.**
  `sidegraph-sync` (the graph's directory), `sidegraph-verify --against` and
  `sidegraph-doctor` (the store's, and its graph-root check's) no longer inherit an ambient `GIT_DIR` or
  `GIT_WORK_TREE`, which could make sync read another repository's `HEAD` and adopt a rename
  that was never committed. The lazy sync run by `SessionStart` and retrieval, and the
  `SessionStart` drift cache, are fixed too. `sidegraph-init` and `sidegraph-import` resolve
  the repository root from the current directory the same way. A work tree whose repository
  is found only through `GIT_DIR` now needs a `.git` file containing `gitdir: <path>`, and
  `core.bare=false` in that repository.
- **The sync docs list every condition that prevents a skip.** A remembered Tier-1
  reconcile that is repaired or fails again also makes a plain sync report instead of
  skipping.
- **Documentation and help text match what the code does.** The PreToolUse docs name the
  real `Read|Grep|Edit|Write` matcher and the two nudge forms, each at most once per session.
  The `add_decision`, `supersede_decision`, `add_fact`, `supersede_fact` and
  `propose_decisions` tool descriptions list `anchors_orphaned`. `sidegraph-ratify --help`
  says `--all` also accepts standalone facts, and `--help` for `sidegraph-verify`,
  `-doctor` and `-blame` no longer promises a legacy `*.db` migration they never perform.
  `SECURITY.md` states local retrieval telemetry and the output paths commands write to.

## [0.5.0] — 2026-09-23

### Changed

- **The public `main`, which the plugin manifests install from, moves only at releases.**
  The plugin runs whatever `main` holds, so a snapshot pushed between releases used to reach
  every plugin user at once. The release script now pushes `main` only for a release: it
  refuses unless the version it carries is untagged in the public repository and
  `CHANGELOG.md` dates it.

### Fixed

- **`sidegraph-init` now says to restart the Claude Code session after it writes
  `SIDEGRAPH_RATIFY_POLICY`.** The Sidegraph MCP server reads the policy from the
  environment it started with, so a server started before `sidegraph-init` kept proposing
  under the old policy until the session restarted, and nothing said so.
- **`sidegraph-verify --against` no longer flags a ratification of an already-committed
  proposal, or a supersede/drop that touches a record written before a later schema addition
  (`Provenance.commit`, `Domain.seed_anchors`/`path_prefixes`) existed.** Ratifying a
  decision, fact, or domain stamps `ratified_at`/`ratified_by`, and neither field was on the
  transition layer's mutable allow-list, so the stamp alone was reported as an illegal field
  change. Separately, rewriting an old record that predates a field added to its schema
  serializes that field back in as its default, which a plain top-level or whole-list
  comparison also read as a change. The ratifier stamp may now be set once, from a proposed
  record, landing on any state reached through accepted within the diffed range; an absent
  field now counts as the same value as an explicit `null` or an empty list/object, at every
  nesting depth and inside list items. A field whose default is a non-empty value is not
  covered by this.
- **`sidegraph-import --docs` no longer aborts on a file that is not valid UTF-8.** It
  decoded every document as strict UTF-8 with no handler, so one document saved in
  `cp1251` (or carrying a stray non-UTF-8 byte) raised and stopped the whole run, with
  nothing after it imported and no report printed. The file is now a named skip
  (`skipped_undecodable`) instead: the run continues, and both the real run and
  `--dry-run` print the skipped path(s), last.
- **`sidegraph-import --docs` now reads a UTF-8 document that starts with a byte-order mark
  (BOM).** The BOM used to survive into the parsed text, so the H1 and any frontmatter never
  matched, and a real decision document was silently counted `skipped_not_decision`. It is
  now stripped before parsing. `sidegraph-bootstrap` still reads such a file without
  stripping it.

  Re-importing a BOM document that an earlier version did import can change its record,
  once:
  - On the `openspec` profile, a BOM `proposal.md` had imported under a title built from its
    path. The re-import supersedes it with the real H1 title.
  - Frontmatter the BOM hid is now honoured. A document marked `status: superseded` now
    counts `skipped_superseded_frontmatter`, and its earlier live record stays as it is.
  - A document marked as a draft, proposed, pending or under review keeps its earlier
    `accepted` record: a re-import compares content, not status, and the content is
    unchanged.

  Retiring or re-proposing such a record is manual.

### Security

- **The lockfile moves `anyio` from 4.14.1 to 4.15.1**, past three advisories fixed in
  4.14.2: TLS certificate spoofing through IDNA 2003 host-name encoding (critical),
  `run_process` keeping the parent's supplementary groups (high), and process-pool workers
  blocking on undrained stderr (moderate). The published package does not pin `anyio`, so
  this changes development and CI environments and installs made from `uv.lock`; a fresh
  install already resolves a fixed version.

## [0.4.0] — 2026-09-22

### Fixed

- **`supersede_decision` no longer half-applies when an anchor is invalid.** It wrote the
  successor and closed the predecessor before checking the anchors, so an illegal `relation`
  left an accepted successor with none, or only some, of its bindings: wholly or partly
  invisible to task-seeded retrieval, and permanent in an append-only store. An anchor list
  in which no anchor had a `name` reached the same state without any error.
- **All five anchor-taking tools (`add_decision`, `supersede_decision`, `add_fact`,
  `supersede_fact`, `add_anchors`) now validate the whole anchor list before their first
  write.** An illegal `relation` is now rejected on every path; `supersede_decision` used to
  accept it silently when no graph was present or the anchor had no `name`. Two cases are
  newly rejected. The first is a `name` or `file_path` that is not a string, which used to
  half-write on the fact paths and `add_anchors`, and on the decision paths whenever a graph
  was present. The second is a non-empty list in which no anchor has a `name`, which used to
  succeed while binding nothing. On `add_fact` it also bypassed the check that an anchorless
  fact supports a live decision.

## [0.3.1] — 2026-09-19

### Fixed

- **A session is now identified by its transcript, not by the host's `session_id`.** That
  field does not mean the same thing on every host: Claude Code mints one per session (and
  names the transcript after it), while Codex reports the *workspace* session — one id that
  outlives a single session, survives `resume`, and is shared by every thread beneath it. On
  Codex that put a whole store's history in one bucket (measured: 1928 of 1929 recorded events
  in one live store, spanning 27 hours) and, worse, made every per-session guard fire once per
  workspace instead of once per session: the second thread opened within a minute had its
  context map dropped as a duplicate injection, and the first thread to finish spent the
  capture nudge for all of them. All four hook sites now take the session from
  `transcript_path`'s file name, falling back to `session_id` when no transcript is given.
  On Claude Code this is the same string it already recorded — verified against a live store,
  where all 74 recorded session ids are exactly transcript names — so nothing moves there.
  The workspace session is kept beside it in the new `telemetry:session_group` meta key, as
  the only link between sibling threads. See
  [`docs/reference/hooks.md`](docs/reference/hooks.md#which-session-a-hook-is-in).

## [0.3.0] — 2026-09-19

### Added

- **`sidegraph-stats` — one screen of local usage statistics.** Reads the gitignored
  `.sidegraph/index.db` and reports how often memory was asked for, how much of the code
  worked on has memory anchored to it, what the store holds, and anchor health, with activation
  first. It states what was shown, asked and touched, and makes no claim about effect.
  Flags: `--db`, `--window DAYS` (default 30, the journal's retention), `--graph` and
  `--json` (the same report as data, with a figure the text withholds as `null`, never a
  zero). Read-only: it never creates or rebuilds the index,
  exits `2` on a bad `--window`, a missing index, an unreadable one or an unparseable record
  row, and says so in the report when there is too little data to print a ratio, when
  recording is off, when the budget counts were never recorded, or when the index is behind
  the committed records after a `git pull` (it never opens the store, so it states that
  rather than printing the old numbers). A new console script, so a committed surface: see
  [`docs/reference/cli.md`](docs/reference/cli.md) and
  [`docs/reference/stability.md`](docs/reference/stability.md).
- **`/sidegraph:stats` skill**, with its Codex twin (explicit invocation only). It runs
  `sidegraph-stats` and shows the output verbatim, without restating or interpreting the
  numbers.
- **A `render_events` journal and an optional `intent` parameter.** `get_task_context` and
  `query_decisions` now record what each render selected and what survived the budget in a
  new table of the local index (`drill_down` records the decisions it returned there too, with
  no budget figures), and accept an optional `intent` label for what asked. The
  label is recorded for statistics only and never affects what is returned. Both stay local:
  no network calls, `SIDEGRAPH_TELEMETRY=off` stops the recording, and the 30-day pruning
  keeps running when it is off, so opting out only reduces what is kept. See
  [`docs/reference/store-format.md`](docs/reference/store-format.md) and
  [`docs/reference/mcp-tools.md`](docs/reference/mcp-tools.md).

### Changed

- **The README's privacy note describes the local diagnostics as what was shown and
  touched**, rather than which memory is "earning its keep".

## [0.2.0] — 2026-09-18

### Added

- **`sidegraph-init` asks before auto-ratifying, instead of writing the policy silently.**
  In an interactive terminal it now asks one question, ratify low-risk records
  automatically, default answer yes (`auto-low-risk`), and commits whichever answer the
  person gives to the project's `.claude/settings.json` explicitly, so the choice is
  visible and changeable later. Outside a terminal (CI, a script, an agent-driven session)
  it asks nothing and writes nothing, printing the one line to add by hand instead: a
  silent write with nobody to answer is exactly what this avoids. An already-set policy,
  or an unparseable settings file, is reported directly with no prompt, since any write
  would be a no-op regardless of the answer. Two new flags make a scripted setup possible
  with no prompt: `--ratify-policy VALUE` sets an explicit value, and `--no-settings`
  skips the step entirely (the two are mutually exclusive). An existing value is never
  overwritten, other keys and file shape are preserved, and no settings problem can fail
  store creation. The README also drops its `sidegraph-import` mentions: that command's
  rationale-node import is undocumented for now, pending a review of the comment junk it
  currently writes into the store. See
  [`docs/reference/cli.md`](docs/reference/cli.md) and
  [`docs/reference/configuration.md`](docs/reference/configuration.md).
- **`sidegraph-doctor` gains a `graph-root-mismatch` finding and a `--graph` flag.** When
  `graphify update` runs from a subdirectory instead of the repo root, every anchor
  descriptor stops matching the graph's own `source_file` values, and sync used to mass
  orphan the whole store with no explanation. `sidegraph-doctor --graph <path>` samples the
  graph's anchorable paths and, only when a high fraction are missing relative to the repo
  root and one subdirectory resolves them all, reports the mismatch by name instead of
  leaving a person to hunt through false orphans.
- **`.github/secret_scanning.yml`** excludes the redaction regression suite's seeded fake
  secrets from GitHub's own secret scanning, so the fixtures that prove Sidegraph's
  redaction works stop tripping GitHub's scanner on every push.
- **Test suite hermeticity**: `tests/conftest.py` now strips every `SIDEGRAPH_`-prefixed
  environment variable before each test, so a developer's own shell (an exported
  `SIDEGRAPH_RATIFY_POLICY`, `SIDEGRAPH_TRUST_DIRTY_TREE`, and so on) can no longer change
  what the suite reports.
- **Session-link gate**: a `commit-msg`-stage pre-commit hook (`no-session-links`, backed
  by `tools/check_no_session_links.py`) rejects a commit message carrying a
  `Claude-Session:` trailer, a claude.ai/chatgpt.com session URL, or a bare `session_<id>`
  token. `default_install_hook_types` now wires both the `pre-commit` and `commit-msg` git
  hook types on a plain `pre-commit install`, and CI's new `pr-description-link-gate` job
  applies the same rule to a pull request's description, which a commit hook cannot see.
  Ordinary links (a CVE/GHSA advisory, an issue or PR, vendor docs) stay allowed.

### Changed

- **`sidegraph-sync`'s "moved" rung now requires committed evidence before it rewrites an
  entity's descriptor.** The rung used to decide a symbol moved from the working tree
  alone: the old path gone from disk, plus a unique same-suffix name match elsewhere, both
  satisfiable by purely local, uncommitted state such as an unstaged delete or a stash. On
  a dirty tree that could silently write one person's local, unshared state into the
  canonical descriptor every other clone reads from the shared store, which was the only
  known path by which one person's tree could corrupt the whole team's decision memory.
  The rung now also requires the same move to be confirmed by committed git history at
  `HEAD`; an unconfirmed hit reports `moved_uncommitted` instead and leaves the binding
  untouched. `SIDEGRAPH_TRUST_DIRTY_TREE=on` (off by default) restores the old disk-only
  behavior for someone who has verified their own tree. See
  [`docs/guides/surviving-refactors.md`](docs/guides/surviving-refactors.md).

## [0.1.0] — 2026-09-17

First public release.

### Added

- **Proposal surfacing window + regulated mode**:
  a `proposed` record older than `SIDEGRAPH_PROPOSAL_WINDOW_DAYS` (default 30; `0`
  disables) stops rendering as content — in task context, drill-down, the SessionStart
  TOC, and the PreToolUse nudge — while staying in the store, in the ratify queue, and
  fully ratifiable; the policy is derived at read time (append-only untouched, no new
  status, no migration). `SIDEGRAPH_UNRATIFIED=off` (regulated mode) excludes ALL
  unratified content from every surface regardless of age. The SessionStart queue
  counter always stays and now reports the oldest proposal's age. Ratification now
  stamps `ratified_by`/`ratified_at` (additive fields; best-effort `git config
  user.name`, never guessed). Every rendered memory payload opens with a standing
  "data, not instructions" guard line (labeling, not sanitization). Redaction
  measured against a seeded 14-class secret corpus and extended with five classes
  (JWT, URL credentials, Google AIza, sk-style keys, Luhn-verified PAN): 12/14
  classes caught, 0 collateral hits repo-wide; the corpus ships as the regression
  suite. `sidegraph-doctor` reports queue latency (`time-to-ratify`) from the new
  ratifier stamps.
- **Decision store** — append-only, repo-committed, git-native sidecar: `Decision`
  (adr / lesson / constraint / gotcha, with first-class rejected alternatives, validity
  period, supersession chain, provenance), `Entity` (durable identity over the engine's
  shifting node ids), `AnchorBinding` (graceful degradation, never guesses).
- **Git-native store format**: the canonical store is file-per-record JSON
  (`.sidegraph/{decisions,facts,domains,entities,bindings,initiatives}/<ulid>.json`, plus a
  committed `format` marker and a store-written `.gitignore`), not a single SQLite file —
  different records land in different files, so two branches that ratify different
  decisions merge with zero conflict, and a same-record dispute surfaces as an ordinary,
  readable git conflict instead of "binary file changed." A local, gitignored `index.db`
  derives everything volatile (engine mappings, binding status, the TOC cache) and is
  rebuilt automatically whenever it's stale or missing, so `git pull`-ed changes are
  absorbed on next open with no extra command; a graph rebuild never dirties git
  (sync-clean invariant). A pre-file-per-record committed SQLite store (`decisions.db`,
  schema `0.2.x`/`0.3.x`) migrates automatically on first open — fail-closed (every row
  validated before anything is written) — and the original file is kept as
  `<name>.migrated-backup`, never deleted (`0.3.0` was additive over `0.2.0`: a new
  `domains` table, `Decision.layer`, `AnchorBinding.relation`). This release set `SCHEMA_VERSION` to `0.5.0` (later bumped to
  `0.6.0` — see the derived-community-bindings entry below), across six canonical subdirectories (`decisions`, `facts`, `domains`,
  `entities`, `bindings`, `initiatives`). See
  [`docs/reference/store-format.md`](docs/reference/store-format.md).
- **`SIDEGRAPH_DIR`**: the primary store-location environment variable (default
  `.sidegraph`), replacing `SIDEGRAPH_DB` as the recommended knob. `SIDEGRAPH_DB` still
  works (deprecated, one-line stderr notice) via a back-compat dispatch rule that resolves
  old `SIDEGRAPH_DB=.sidegraph/decisions.db`-style configs straight to `.sidegraph/`. See
  [`docs/reference/configuration.md`](docs/reference/configuration.md).
- **`sidegraph-compact`**: packs terminal-status (superseded/rejected/deprecated
  decisions; superseded/dropped domains) records into immutable, write-once
  `archive/<date>-<seq>-<hash12>.jsonl` segments and removes their now-redundant hot
  files — explicit, human-run maintenance (recommended on the default branch) that keeps
  every record retrievable while trimming the individual-file count for records that can
  never change again.
- **`sidegraph-import --docs`**: a second, deterministic importer (no LLM, no API key) that
  parses decision-shaped markdown files directly — ADR/Nygard and spec-style documents — and
  writes one anchored `Decision` per qualifying document, idempotent per source file
  (an edited doc supersedes its prior import). Complements the existing rationale-node
  importer for teams with an existing ADR/spec corpus.
- **Mind-model layer**: `Domain` — a named, described area of the system (title +
  required WHY-IT-EXISTS summary, optional `parent_id`/subdomains), authored via three
  paths (`sidegraph-domains bootstrap` from graph communities, agent-in-session
  `propose_domains`, manual `add_domain`/`sidegraph-domains add`) through one unified
  ratification gate (`ratify`, covering decisions and domains together; the old
  decisions-only `ratify_decisions` name is kept as a deprecated alias). Cross-cutting
  `tag:<slug>` labels and `Decision.layer`/`AnchorBinding.relation` fields. Domain-aware
  Tier-1 anchoring (an accepted domain covering a community wins over the bare
  `community:<id>` entity). `sidegraph-sync` refreshes each accepted domain's community
  mapping (REPLACE, not union — Leiden ids are recycled across rebuilds) and flags
  domains that recompute to empty.
- **Named table of contents**: `SessionStart` now renders accepted domains (title,
  summary, mistake/subdomain counts) instead of a bare community listing the moment the
  first domain is ratified — precomputed on the sync path, no extra read-time cost.
  `drill_down(domain_slug)` walks one domain's summary, subdomains, member sample, and
  decisions — where `decisions` is the union of the domain's directly-tagged decisions and
  the decisions anchored to any code/doc entity in one of the domain's communities (a
  bounded, deduplicated community-membership join), so imported ADRs and other memory that
  anchored to the code rather than the domain abstraction surface under the area they belong
  to instead of showing zero. Budget-tight `get_task_context` now falls back to domain summary lines
  instead of hard-truncating the structural map. `query_structure`/`query_decisions`
  expose the two halves of `get_task_context` as standalone thin tools.
- **Domain onboarding, agent-curated**: a read-only `list_domain_candidates` MCP tool exposes
  bootstrap's own candidate selection (path-grouped, every Gate-5 guard already applied,
  each candidate carrying a durable `anchor`) without writing anything, and `DraftDomain`
  (the `propose_domains` path) gained a `seed_anchors` field — durable, entity-anchored
  membership (resolved into `communities` by `ratify`/`sidegraph-sync`, never populated
  directly) — so an agent-curated merge with no single shared path prefix can still land
  through the ratify gate, and its membership survives a fresh clone or a graph rebuild
  (an earlier raw community-id seed did not: Leiden renumbers communities every rebuild).
  Two new MCP tools round out the surface: `list_domains(status=None)` — a full listing of
  every domain (any status), with membership/lineage counts (`member_count`,
  `seed_anchor_count`, `parent_slug`/`child_slugs`) — and `supersede_domain`, which exposes
  the existing `Store.supersede_domain` primitive (previously reachable only via direct
  `Store` access) as the lineage-correct rename/re-scope path: closes the old domain, writes
  a `status=proposed` successor with `supersedes` set, and also directly fixes the mass-drop
  community-recovery case the naming guide documents. Two plugin skills build on all of
  this: `sidegraph:name-domains` (primary onboarding — studies the candidates, offers 2–3
  domain sets of different granularity built from `seed_anchors`, and writes only after an
  explicit human pick) and `sidegraph:manage-domains` (the escape hatch: add/rename/drop a
  domain by hand, now via `list_domains`/`supersede_domain` instead of "no tool for this").
  Replaces hand-curating a raw `sidegraph-domains bootstrap` listing as the recommended
  onboarding path; the CLI stays for scripted/CI use. See
  [naming your domains](docs/guides/naming-your-domains.md).
- **Five lifecycle plugin skills**: beyond the two domain skills, the plugin now carries
  the whole memory lifecycle as procedural skills — `sidegraph:setup` (end-to-end first
  run: engine → graph → store → wiring check, then hand-offs to the other skills),
  `sidegraph:record-decision` (the authoring craft: the write-path rule — human-asked
  `add_decision` vs agent-initiated `propose_decisions`, never `add_decision` on the
  agent's own initiative — the kind matrix, `rejected` as the highest-value field, anchor
  discipline), `sidegraph:ratify-decisions` (the in-session human gate over the pending
  queue: present each proposal with a recommendation, wait for explicit verdicts, one
  `ratify` call), `sidegraph:import-adrs` (drives `sidegraph-import` dry-run-first, with
  report triage and a human-gated real run), and `sidegraph:heal-anchors` (routes every
  `sidegraph-sync` finding — stale decisions, ambiguous/orphaned anchors, empty domains,
  overbroad path rules, slug conflicts — to its correct heal; supersede-with-fresh-anchors
  over binding inheritance, never a guessed rebind).
- **Redaction on the direct write paths**: `add_decision` and `supersede_decision` now run
  the same secret redaction as the propose/import pipelines (title/context/choice/rejected/
  consequences, plus tag text before slugification; an all-secret tag is skipped, never
  minted as `tag:redacted`), and their results carry a `redactions` count. Previously the
  direct MCP path committed its text verbatim into the repo-committed store — a gap against
  the redact-first rule, surfaced by a blind audit of the skills.
- **`GraphifyReader` no longer hangs on large graphs**: `neighbors()`, `resolve()`, and
  `nodes_in_file()` are backed by prebuilt indexes instead of re-scanning every edge/node on
  each call. On an Apache Airflow-scale graph (23K nodes / 233K edges ≈ 5.4B comparisons) the
  old per-call O(E)/O(V) scans made `sidegraph-import` hang indefinitely (killed after 90s of
  CPU with zero output); the indexed reader returns promptly. A correctness/reliability fix
  for any large corpus, not just a speed-up.
- **Scale-aware default `limit` for domain candidates**: on a monorepo-scale corpus (a
  cross-project test found Apache Airflow returning 2,578 candidates, ~276K tokens),
  `list_domain_candidates` and `sidegraph-domains bootstrap` now default `limit`/`--limit`
  to 100 (the measured sweet spot, ~10K tokens) instead of unlimited — `limit=0`/`--limit 0`
  is the "all" convention when you really want everything. The response/output signals a
  truncation explicitly (`"truncated"`, `"total_significant"` on the tool; a stderr note
  naming the full count on the CLI) instead of silently showing a partial list as if it were
  everything. `sidegraph-domains bootstrap` also moved its over-50-domains nag to a
  read-only pre-check printed *before* a real run writes anything, instead of after —
  a large, unbounded run could previously flood the store with thousands of
  proposed-domain records before the nag ever printed.
- **Document templates are never imported as decisions**: `sidegraph-import --docs` detects a
  document TEMPLATE — a filename stem of `template` (`ADR-template.md`, `_ADR-template.md`,
  …), a `type: template` frontmatter field, or a placeholder-dominated Context/Decision body —
  and skips it outright, counted separately as `skipped_template` (`N skipped as template(s)
  (not decisions)` on both a real run and `--dry-run`) instead of importing it as a
  false-positive decision (a blank template's own `**Status:** APPROVED` line used to be
  enough to land it accepted).
- **`sidegraph-import --docs` warns on a likely wrong-cwd absolute path**: when at least half
  of anchor-attempted documents come back unanchorable and an absolute `--docs` path was
  passed, the command now prints a stderr warning naming the actual cause (doc paths resolve
  against the current working directory to match `graph.json`'s root-relative `source_file`
  entries, so an absolute path run from anywhere but the repo root misses every anchor)
  instead of leaving a silent `0 imported, N unanchorable` unexplained.
- **Overbroad `path_prefixes` no longer zeroes a domain's `seed_anchors`**: `sidegraph-sync`'s
  20%-of-communities cap on a domain's `path_prefixes` now applies to that path contribution
  alone — a domain with both an over-broad path rule and precise `seed_anchors` keeps its
  anchor-resolved membership (the path contribution is dropped and flagged, the anchors still
  replace `communities`); only a domain whose overbroad path had no `seed_anchors` to rescue it
  keeps its previous mapping, unchanged. A path candidate that resolves to a single community
  is never capped, regardless of ratio.
- **`drill_down` surfaces imported decisions on doc corpora**: a real-corpus accuracy eval
  found `drill_down` missing 8/9 imported ADR decisions under their covering domains on a
  pure-document corpus, even though the community-membership join (above) already existed.
  Root cause: `sidegraph-import --docs` anchors an ADR decision to the document's OWN
  file-level node, but Graphify clusters ALL doc file-level nodes into one hub community —
  so that entity's community is essentially never among a domain's `communities`, which come
  from the document's HEADING nodes in per-document communities instead. `decisions` is now
  the union of three sources, not two: (a) domain-tagged, (b) the community-membership join,
  and (c) a decision anchored to a whole-document entity whose file_path is covered by one of
  the domain's member nodes (i.e. the domain covers at least one heading from that same
  file). Branch (c) is scoped to whole-document anchors only — a code entity's node is never
  `file_type == "document"` — so a code corpus, where one file spans many communities, still
  can't have a decision anchored to an unrelated function in that file falsely surface.
  Verified against a real 3-domain/9-decision ADR corpus: decisions surfaced per domain went
  0/0/1 → 3/3/2 (8/9 total; the ninth ADR isn't a `seed_anchor` of any of the three domains,
  so it correctly stays unsurfaced everywhere).
- **`PreToolUse` hook**: a non-blocking nudge toward `get_task_context` on a blind
  `Read`/`Grep` of a source file, when the store has memory to offer
  (`SIDEGRAPH_GREP_NUDGE=off` to disable). It **names what memory holds about the path
  being opened** — up to two anchored record titles, mistakes first then newest first,
  clipped, `[unratified]` tagged when still proposed — falling back to domain/decision
  counts when the path carries nothing or a `Grep` has no path. The two forms hold
  SEPARATE once-per-session keys, so the generic form cannot consume the specific one.
  The counting-only form was measured across 168 sessions: it fires and agents read the
  file anyway.
- **`SessionStart` standing search instruction**: the injected context now leads with an
  unconditional instruction to call `get_task_context` before any search — bash
  `grep`/`rg`/`find` and MCP structure-query tools included, not just `Read`/`Grep` (the
  `PreToolUse` nudge above stays a just-in-time backstop for those two tools only).
  Prepended once at the hook-assembly level, so `render_toc`/`top_tier_map` themselves stay
  pure content formatters.
- **`Stop` hook, calmer by default**: the block-to-distill nudge now fires only once a
  session has produced >= 2 real user prompts (a substance gate over the transcript,
  distinguishing real prompts from tool-result noise) — it no longer fires at the end of
  a session's very first turn — and the nudge text itself shrank to a compact one-liner
  (`suppressOutput: true` set on the block response); `SIDEGRAPH_CAPTURE_NUDGE=off` to
  disable it entirely.
- **MCP server** (`sidegraph-mcp`, 22 tools as of this bullet — see the CI integrity toolkit
  bullet below for the 22 → 24 that followed later in this same 0.1.0 section):
  `get_task_context`, `query_structure`,
  `query_decisions` (budgeted, mistakes-first), `drill_down`, `list_domain_candidates`,
  `list_domains`, `add_decision`, `supersede_decision` (anchor inheritance), `add_fact`,
  `supersede_fact` (evidence layer — see below), `find_entity`, `get_entity_history`,
  `retrieve_decisions`, `list_facts`, `propose_decisions`, `propose_domains`, `add_domain`,
  `supersede_domain`, `list_proposed`, `ratify`, `ratify_decisions` (deprecated alias),
  `sync_anchors` (see below).
- **Claude Code integration**: SessionStart context map + Stop-hook capture/domain
  nudge + PreToolUse redirect nudge; secret redaction on drafts; human ratification
  gate. Codex CLI supported at configuration level (same hook contract).
- **Refactor-surviving sync** (`sidegraph-sync`): deterministic rebind ladder with
  cross-type suffix guard, community re-pointing, content-hash graph versioning
  (dirty-tree and non-git corpora covered).
- **Documentation corpora**: anchor decisions to markdown headings and files; LLM-free
  graph build; non-git folders supported.
- **Semantic docs layer** (optional, one API key): concept/rationale anchoring over
  Graphify's semantic pass; thematic cross-file retrieval.
- **Bootstrap import** (`sidegraph-import`): seed the store from rationale already in
  your sources (docstrings — no LLM required; document prose after the semantic pass),
  with dry-run, path/limit filters, file-aware idempotency, and an optional
  ratification gate.
- **CLIs**: `sidegraph-init` (bootstrap + wiring snippets, now including the
  `PreToolUse` hook), `sidegraph-ratify` (decisions and domains together),
  `sidegraph-sync`, `sidegraph-import` (rationale nodes and `--docs` markdown),
  `sidegraph-domains` (`bootstrap`/`add`), `sidegraph-compact`; meaningful exit codes.
- **Claude Code plugin + marketplace manifest** — `/plugin marketplace add
  SantyagoSeaman/sidegraph` then `/plugin install sidegraph@sidegraph` installs the MCP
  server and all three hooks in one step, functional today: it builds straight from this
  repository via `uvx --from git+...`, no PyPI publish required.
- **Plugin-first install docs**: README and the getting-started guides now lead with the
  plugin (or a bare `uvx --from git+https://github.com/SantyagoSeaman/sidegraph.git@main
  <entrypoint>` for manual/no-plugin wiring) as the primary install path; the source-checkout
  (`git clone` + `uv sync` + `uv run --project`) form moves to a "from source (contributors)"
  section. `graphifyy` installs without the `[mcp]` extra by default — `[mcp]` is documented
  as an optional extra for Graphify's own MCP server, which coexists with Sidegraph but isn't
  required by it.
- **PyPI package + `pip install sidegraph`**: Sidegraph packages as a pure-Python PyPI
  distribution; `pip install sidegraph` (or `uv tool install sidegraph`) puts `sidegraph-mcp`
  and every `sidegraph-*` CLI on your PATH. The README/getting-started guides lead Quickstart
  with it as the primary install (a PyPI version badge and a green-tests badge sit at the top). A
  tag-triggered `publish.yml` GitHub Actions workflow builds the sdist + wheel
  and publishes via **PyPI Trusted Publishing** (OIDC — no stored token), gated on the full
  test suite (it reuses the `ci.yml` lint+type+test workflow) and a check that the git tag
  matches the `pyproject` version, so a mistyped tag never ships. The plugin and
  `uvx --from git+…@main` paths keep working unchanged for the latest/unreleased build.
- **Facts layer**: a new `Fact` record captures compact, falsifiable, non-derivable
  knowledge that informed a decision — benchmarks, external constraints, trial-learned
  lessons ("the code does X" stays out; that's the engine's job and goes stale with every
  commit). `add_fact`/`supersede_fact` mirror the decision-side direct paths (redaction, a
  `redactions` count, append-only supersession) but fix a no-graph gap rather than repeat
  it: with no reader present, an anchor still binds an ORPHANED Tier-2 leaf instead of being
  silently dropped the way `add_decision`'s anchors are. `propose_decisions` grows a `facts`
  list per draft (attached — inherits the decision's anchors unless it names its own) and a
  top-level `facts` parameter (standalone — needs its own anchor or `supports` id, or the
  draft is rejected as unreachable). Ratification gates facts the same way as decisions, but
  cascades: accepting or dropping a decision accepts or drops every still-proposed fact that
  supports it too (`list_proposed`/`sidegraph-ratify` show these nested as `evidence: ...`
  lines under the decision, one verdict covering both); standalone facts are their own queue
  rows, and `--all`/batch-accept never double-counts a nested one. Retrieval renders a live
  supporting fact inline under its decision (`evidence: <statement> [<source>]`) and
  standalone facts in a new `## Known facts` block placed right after `## Decisions`,
  within the same shared budget — mistakes never lose budget to facts, by construction (a
  two-phase mistakes bucket places every mistake decision line before any evidence line is
  spent). Facts reuse the existing `AnchorBinding` machinery — `decision_id` renamed to
  `record_id` (it now holds a decision OR a fact id), `find_entity` gains `record_type`.
  This change is what bumps `SCHEMA_VERSION` to `0.5.0` (see the store-format bullet above):
  a store still stamped `0.4.0` reloads its index and re-stamps to `0.5.0` automatically on
  open (no hard failure — the 0.4.0 canonical layout is fully forward-compatible).
  `facts/<ulid>.json` isn't yet covered by `sidegraph-compact` (deferred — facts stay
  entirely hot for now).
- **Derived community bindings**: Tier-1 `community:*` bindings, and the abstract entities
  they point at, are now fully DERIVED — index-only, never written to a canonical file, at
  capture time and at sync time alike (the scope condition is the entity: any abstract entity
  whose `canonical_name` starts with `community:`; `domain:*`/`tag:*`/initiative anchors are
  unaffected and stay canonical). Closes a real sync-clean violation found live: a pure
  `get_task_context` read had rewritten 8 committed `bindings/<record>.json` files and minted
  4 new canonical `community:*` entities on a graph rebuild that only renumbered Leiden
  communities. A fresh clone self-heals via the ordinary first `sidegraph-sync` (no committed
  community baseline is needed, for any decision whose community binding has a Tier-2 leaf to
  regenerate from); a store carrying old-format committed community entries tolerates them on
  reload — the stale *binding* entry sheds lazily, the next time that record's binding file is
  legitimately rewritten for an unrelated reason, but the stale *entity* file itself has no
  decay path and persists until a future cleanup command — no proactive cleanup command in
  this release.
  Bumps `SCHEMA_VERSION` to `0.6.0`: a `0.5.0` store reloads its index and re-stamps
  automatically on open, same forward-compatible pattern as the `0.4.0` → `0.5.0` step.
  Mixed-version teams: a teammate still on pre-`0.6.0` code will transiently re-mint
  committed community entries until they upgrade (new code tolerates and lazily decays
  them — no data loss, self-healing). See
  [`docs/reference/store-format.md`](docs/reference/store-format.md#community-bindings-are-derived-not-committed).
- **`SessionStart` surfaces the pending-ratification queue**: the injected context now ends
  with one more line, own `try/except` so a count failure never costs the map above it —
  `Sidegraph: N record(s) awaiting ratification (X decisions, Y facts, Z domains) — review
  with the ratify MCP tool or sidegraph-ratify.` — whenever the queue is non-empty (nothing
  is appended at zero). The count is a new `Store.pending_ratification_counts()` query:
  proposed decisions, standalone proposed facts (a fact riding a proposed decision's cascade
  is covered by it and never double-counted), and proposed domains. Renders with or without a
  graph — it's store-only information. `SIDEGRAPH_RATIFY_NUDGE=off` disables the line
  entirely, same convention as `SIDEGRAPH_CAPTURE_NUDGE`/`SIDEGRAPH_GREP_NUDGE`. Closes a real
  adoption risk: the proposed→ratify gate is the store's only noise filter, but with no queue
  visibility the realistic failure mode wasn't "users reject the gate," it was "users forget
  it exists."
- **`SIDEGRAPH_AUTO_ACCEPT` — sanctioned opt-out, off by default**: set it to `on` and every
  agent capture through `propose_decisions` — each decision draft, its attached facts, and
  standalone facts passed via the top-level `facts` parameter — lands `status="accepted"`
  directly instead of `"proposed"`, skipping the ratification queue entirely.
  `provenance.source` still stamps `"agent"` regardless, so history never lies about
  authorship, only about whether a human reviewed it. **Domains are always exempt**:
  `propose_domains` never consults this variable, so a domain draft always lands `"proposed"`
  — few in number, high cost of a bad name/scope, and `drill_down`/retrieval hard-gate on
  accepted domains. No TTL/auto-promote path was considered and rejected — it would silently
  legitimize noise. Recommended for solo use; not recommended for team stores, since it
  removes the store's only noise filter. See
  [`docs/guides/capturing-decisions.md#4-auto-accept-opt-in`](docs/guides/capturing-decisions.md#4-auto-accept-opt-in).
- **`list_facts` MCP tool**: the `retrieve_decisions` counterpart for the facts layer —
  previously a fact had no direct read path at all (`retrieve_decisions` returns decisions
  only). Mirrors `retrieve_decisions`'s contract: excludes `superseded`/`rejected` by
  default, `include_superseded=True` to see that history too; sorted newest-first
  (`valid_from` descending, `id` descending tiebreak — facts carry no `kind`, so there is no
  mistakes-first ranking analogue).
- **`get_entity_history` no longer drops facts**: it used to call `get_decision` per binding
  only — a fact-only binding silently vanished from an entity's history with no trace. Now
  tries a decision lookup, then a fact lookup, per binding (an unknown record kind stays
  skipped, as before); every returned dict gains an additive `"record_type": "decision" |
  "fact"` key so a caller can tell them apart, and the merged list stays sorted `valid_from`
  descending.
- **`sync_anchors` MCP tool**: the diagnostic/heal MCP counterpart to `sidegraph-sync` — runs
  the same rebind pass (`force=True` to re-run even when `graph_version` already matches) and
  returns the report as data (`synced`, `from_version`/`to_version`, `counts`, `repointed`,
  `outcomes` filtered to non-`unchanged`/`rebound` entities, `stale_decisions`,
  `empty_domains`, `overbroad_domains`, `slug_conflicts`, `domains_refreshed`) instead of only
  printing it to stdout. A `synced: false` skip (version match, no `force`) returns every
  other field as an empty default, never a stale prior report. An unreadable graph returns
  `{"synced": false, "error": "..."}` instead of crashing — explanatory, matching this tool's
  diagnostic purpose, unlike every other tool's silent best-effort degrade. Closes the last
  MCP coverage gap: anchor-health diagnostics (stale decisions, orphaned anchors, slug
  conflicts) were previously CLI-only, so the `heal-anchors` skill couldn't run MCP-only — it
  now leads with `sync_anchors`, with `sidegraph-sync` kept as the CLI fallback.
- **CI integrity toolkit**: store integrity is now a checkable CI contract, not just a
  human convention.
  - **`sidegraph-sync --json`/`--check`**: `--json` prints the full sync report as one JSON
    object (`sync.report_as_dict` — the same shape `sync_anchors` returns, so a CI script
    and an in-session tool call never disagree about the fields); `--check` exits `2` when
    the report has an attention finding (an `error` outcome, a non-empty `stale_decisions`,
    or a non-empty `slug_conflicts` — `orphaned`/`ambiguous` outcomes and
    `empty_domains`/`overbroad_domains` stay informational, never fail the check). The two
    flags compose; exit `0` still covers a clean report and a version-skip, exit `1` the
    existing operational-error paths.
  - **`sidegraph-verify`** (new CLI + `verify_store` MCP tool): a store-integrity lint with
    two layers. The **snapshot layer** (always runs, pure read — never opens a `Store`,
    never migrates, never touches `index.db`) checks schema validity, `valid_to >=
    valid_from`, supersedes-chain resolution, dangling bindings/fact-supports, ULID
    uniqueness across hot files and archive segments (byte-identical archive-archive
    duplicates from a sanctioned cross-branch `sidegraph-compact` merge are exempt), archive
    segment parsing, and filename/id agreement — 10 pinned violation codes. The
    **transition layer** (`sidegraph-verify --against <git-ref>`, CLI-only — git plumbing
    isn't exposed through MCP) classifies every store file changed vs a git ref against the
    store's OWN write-path rules (derived from `store.py`, not invented): a real
    supersede/ratify/sync/compact stays legal, a hand-edit or history rewrite doesn't.
    `verify_store` is snapshot-only in v1; its docstring points CI users wanting the
    transition layer at the CLI. Exit contract: `0` clean, `1` operational error (unreadable
    store, bad git ref, not a git repo), `2` violations found.
  - **`add_anchors` MCP tool**: append bindings to an *existing* decision or fact —
    generalizes the fact-anchoring resolve-or-orphan ladder to either record kind. This is
    the missing half of triage: "code moved, decision still valid" now heals in place
    (bindings-only — the record file itself is never touched, so it stays legal under
    `sidegraph-verify`'s transition rules) instead of forcing a content-free
    `supersede_decision`/`supersede_fact` that pollutes history with a successor saying
    nothing new. Tool count: 22 → 24.
  - **`heal-anchors` skill gains a triage decision tree**: after `sync_anchors`, walk every
    stale/orphaned finding through (a) code moved, decision still valid →
    `find_entity`/`query_structure` to locate the new home → `add_anchors`; (b) content
    genuinely outdated → `propose_decisions` with `supersedes` (still `status=proposed` — a
    human ratifies); (c) subject genuinely gone → recommend a drop in the summary, never
    perform it. Includes a headless CI prompt example
    (`claude -p --mcp-config ... --allowedTools "mcp__sidegraph__*" ...`).
  - **New guide, [`docs/guides/ci-cd-maintenance.md`](docs/guides/ci-cd-maintenance.md)**:
    three GitHub Actions recipes — an anchor-health required check
    (`graphify update .` + `sidegraph-sync --json --check`), a store lint on PR
    (`sidegraph-verify --against <merge-base> --json` — diffed against the PR's merge base,
    not the base branch's moving tip, to avoid false positives on a branch that's behind),
    and a scheduled triage job (headless Claude + the `heal-anchors` playbook, proposals
    only). States two hard rules plainly: CI never ratifies; CI never auto-pushes canonical
    files to a branch nobody reviewed (the scheduled recipe opens a PR with whatever it
    proposed instead).
  - **Live-experiment refinement: `orphaned`/`ambiguous` no longer fail `--check`.** A live
    GitHub Actions run showed the anchor-health check staying red forever after a
    legitimate rename+heal — triage adds a live anchor to the decision, but the
    renamed-away entity's own leaf has no retirement path in an append-only store, so it
    stays orphaned for good. `sync.report_has_findings`'s failing classes are now exactly
    `error` outcomes, `stale_decisions`, and `slug_conflicts`; `orphaned`/`ambiguous`
    outcomes are informational only (still listed in `outcomes` and the PR comment) — when
    one actually costs reachability, the decision goes stale and `stale_decisions` already
    fires, so the signal isn't lost, just no longer duplicated as a permanent red flag.
- **`sidegraph-viz`**: a read-only CLI that renders the owned decision/fact store as an
  interactive graph — a maintainer's diagnostic view of what is anchored where. Nodes are
  decisions (colored by kind: mistakes warm, ADRs blue), facts (diamonds), and the entities
  they anchor to (by tier); edges are anchor bindings colored by status
  (live / degraded / orphaned), supersede chains, and fact→decision (`supports`) links. A
  footer counts the things you inspect for — orphaned and degraded bindings, and *dangling*
  records (memory with no anchor binding at all). Output is a **self-contained, offline HTML
  file** with the vis-network library vendored inline (no CDN, opens with a double-click),
  plus a machine-readable `{nodes, edges, stats}` JSON sibling (`--json` prints it to stdout).
  `--only-problems` narrows to the degraded/orphaned/dangling subgraph; `--no-superseded`
  hides history (shown dimmed by default); `--max-nodes` caps with reported (never silent)
  truncation; `--open` launches a browser. Read-only and store-only: it never writes a
  record, never touches `graph.json`, and adds no schema fields — it lives entirely in the
  portable core with no engine reader. A `demo` branch, shipping with a later release, will
  carry a rendered graph of Sidegraph's own decision memory, regenerated from `.sidegraph`
  on each release of that branch.
- **Imported `status: rejected` docs land `rejected`**, not `accepted`: a document the
  team turned down was being imported as a decision the team had adopted. It is not
  labelled `proposed` either — that would push a settled no into the ratification queue —
  and not skipped, because a rejected proposal with its reasons is exactly the
  "tried before, abandoned because…" the store exists to keep. `sidegraph-import` reports
  the count (`N landed rejected (source status: rejected)`).
- **`sidegraph-ratify` resolves an accepted domain's membership immediately**, like the
  MCP `ratify` tool already did — the same accept through two doors no longer leaves
  different state (`communities: []` until the next sync). New `--graph` flag; a relative
  path resolves against the store's own project root, and any failure falls back to
  scheduling the heal rather than failing the accept.
- **`sidegraph-doctor`** — one-stop store health: verify's strict checks + advisory
  curation lint (dangling records, decayed bindings, stale proposals, unreferenced
  entities, expired-but-open validity); `--check` escalates advisory findings for CI.
- **Drift→supersede affordance** — doctor's `code-drift` signal (a live, commit-stamped
  decision anchored to files that changed since its capture commit) now surfaces where an
  agent actually acts, instead of only in `sidegraph-doctor` output: a `[drifted]` tag on
  detailed-tier retrieval lines (`get_task_context`/`query_decisions`/`drill_down`, plus a
  one-line legend; `drill_down` returns it as a new optional `"legend"` key), a
  SessionStart map line ("N record(s) are anchored to code that changed after their
  capture…"), and a conditional Stop-nudge clause (inside the pinned 800-char bound).
  Freshness rides a store-meta cache (`code_drift_cache`) refreshed by both hooks via one
  deadline-bounded git scan with per-commit merge (a transient git failure neither erases
  real markers nor freezes the cache). `SIDEGRAPH_DRIFT_NUDGE=off` suppresses the two
  prose surfaces; the refresh and the markers stay on. Records superseded mid-session are
  live-filtered out at read time. See `docs/concepts/retrieval.md` (the `[drifted]`
  marker) and `docs/reference/hooks.md`.
- **Retrieval telemetry — telling dead memory from memory nobody has needed yet**: the read
  path now records what actually surfaced and what was asked about, in two gitignored
  `index.db` tables (`retrieval_shows`, `retrieval_seeds`) that, like `capture_sessions`,
  survive a `git pull`-triggered reload. A read still never produces a git diff. On top of
  it, `sidegraph-doctor` gains a `never-surfaced` curation finding that reports only the
  actionable case — a decision anchored where people keep working that has never once
  reached a render, "check its anchors or the ranking" — and stays silent on
  `0 shows / 0 queries`, which is an absence of occasion, not dead memory. A store nobody
  has read yet is `SKIPPED`, never flagged. `query_structure` records nothing: it returns
  no decision memory, so it never offers an opportunity for one to surface, and counting it
  would inflate the denominator. The data never leaves the machine, and
  `SIDEGRAPH_TELEMETRY=off` disables recording entirely — same convention as the nudge
  knobs.
- **`sidegraph-export-okf`** — one-way projection of the store into an Open Knowledge
  Format (OKF v0.1) bundle: every ratified decision/fact with full supersession history,
  domains, and anchored entities as cross-linked markdown concepts. Unratified `proposed`
  drafts are never published (superseded/rejected/deprecated history is kept). Deterministic
  (byte-identical re-export), safe out-dir handling, no new runtime dependencies.
- **Cross-process store opens no longer destroy each other's state**: two real defects behind
  `tests/test_store_concurrent_open.py`'s ~1-in-5 flakiness, both reproduced rather than
  reasoned about. (1) The index rebuild (`_reload_index_from_canonical`) used to `DROP` and
  recreate the six record tables with bare, autocommitting DDL — a concurrent reader, a
  long-lived MCP server included, could catch the gap and see `OperationalError: no such
  table: domains` (2/1600 opens measured). The rebuild now runs as one explicit transaction
  (`BEGIN IMMEDIATE` … `COMMIT`): a reader sees the pre-rebuild rows for the entire rebuild
  and the new ones only once it commits, and a failure anywhere in the body rolls back instead
  of leaving the index half-dropped. (2) The open-time tmp-debris sweep couldn't tell crash
  debris from another process's in-flight write and deleted live buffers faster than
  `_atomic_write_text_race_tolerant`'s 3-attempt retry could absorb above 3 concurrent openers
  (`FileNotFoundError` on `os.replace`, 1/1000 opens measured). The sweep is now age-gated —
  it only removes a `*.tmp` file older than 60 seconds, old enough that it can never be a live
  buffer — and every atomic write, not just the format marker, gets a per-write-unique tmp
  name, closing the same shared-inode corruption class for the store's own canonical records
  that the marker write was already protected from.
- **Every store write now commits or rolls back**: 16 of 17 committing methods in `store.py`
  had no rollback guard, so a failed write returned control with the SQLite connection still
  holding an uncommitted transaction — a second process then got `OperationalError: database
  is locked (after 2.1s wait)`. Every public write now runs through a shared
  `Store._mutation()` helper (reentrant, so nested writes like `ratify_domains`'s entity mint
  still work) that commits on success and rolls back on any failure, including a failing
  commit itself; `ratify_domains` commits per accept/drop item instead of once for the whole
  batch, so one bad id still can't undo the rest. `sidegraph-doctor` also stopped reporting a
  standalone fact reachable only through a `supports` link to a live decision as dangling —
  the write path has always accepted that shape, and all 9 `dangling-record` findings on this
  repo's own store were exactly this false positive — and the fact write gate (`add_fact`,
  `supersede_fact`, `propose_facts`) now requires an anchor or a `supports` id resolving to a
  LIVE decision, so the product stops minting records that check would go on to flag.
- **Entity get-or-create is now atomic across processes**: `get_or_create_abstract_entity`
  guarded its check-then-create with `self._lock` — a per-instance `RLock`, so an MCP server,
  a hook, and a CLI each holding their own `Store` could race the same lookup, all see
  nothing, and each mint a different id for the same logical entity (latent: 0 duplicates
  across this repo's own entity files, which is why it was worth fixing carefully rather than
  fast). The same shape existed for concrete entities via `find_entity` + `upsert_entity`
  written out longhand at two call sites. Both now run their lookup and their mint inside one
  `BEGIN IMMEDIATE` transaction (`Store._mutation(immediate=True)`, gated on whether a
  transaction is already open — not on nesting depth, since an outer scope that has only read
  holds no lock at all to gate on), collapsed onto one new `Store.get_or_create_entity`. A
  **UNIQUE index on logical identity was considered and rejected**: file-per-record exists so
  two branches merge without a git conflict, and two branches that each mint the same name
  produce two ULIDs — two files — that merge cleanly and leave the canonical store legally
  holding a duplicate; a UNIQUE index's rebuild (inside `Store.__init__`) would then raise
  `UNIQUE constraint failed` on exactly that merge, and the store could never be opened again.
  Lookups (`find_entity`, `find_abstract_entity`, and the get-or-create's own inline check)
  instead resolve any duplicate deterministically — the lowest `entity_id` wins, stable across
  processes and reopens — and `sidegraph-doctor` gains a `duplicate-entity` finding that names
  every id in a group and each one's binding count, so a human can decide which should absorb
  the others.
- **The freshness digest now only certifies what the index actually loaded**: `_touch_digest`
  used to hash the FILESYSTEM — every canonical file it could see, not the ones THIS process
  actually indexed — so a writer that crashed right after publishing a canonical file (before
  its own index write) could have that orphan silently certified as indexed by a different,
  already-open process's next unrelated write. `stored_digest == compute_digest()` then held
  while the record was missing from the index, permanently: unlike ordinary crash debris, a
  matching digest means the next open takes the fast path and never reloads, so nothing ever
  healed it — the only one of four external-review findings whose damage is silent *and*
  permanent. A new derived, gitignored `canonical_stat(subdir, stem, size, mtime_ns)` table
  (in `index.db`, never the canonical store) records every canonical writer's own file stat —
  captured from the tmp file *before* `os.replace`, never after, so a later stat can never pick
  up a DIFFERENT writer's replace — beside its canonical write, in the same transaction, for
  all seven canonical writers (the six that publish via tmp + `os.replace`, plus the archive
  segment writer, which has no `os.replace` at all and publishes via exclusive `os.link`).
  `_touch_digest` now compares its own digest walk against this table and refuses to stamp —
  and CLEARS the existing stamp, rather than merely leaving it in place — on the first file
  with no matching row or a different one: an id-based check was tried first and rejected,
  because it only catches an ABSENT record, not a REWRITTEN one (a ratify status flip, a
  supersede, an entity rename can all die pre-commit after mutating an existing canonical file,
  and an id check would happily certify the stale original). Clearing rather than withholding
  closed a gap found during implementation: two writers rewriting the SAME record with no crash
  at all can invert `os.replace` order against commit order, and if the loser's touch merely
  *withheld* a new stamp, the winner's already-valid (and still disk-matching) stamp would be
  left in place while the index quietly drifted under it — clearing forces the next open to
  reload unconditionally instead of trusting a value comparison that shape can defeat. The
  check stays one-directional (a `canonical_stat` row whose file is now gone — compacted away,
  or a derived `community:*` entity that never had a canonical file to begin with — is normal
  and never blocks a stamp); a cross-process writer lock was considered and rejected, since it
  would still need this same check (a crash while holding the lock reintroduces the identical
  defect) while this check needs no lock at all.
- **`sidegraph-bootstrap`**: a guided onboarding command that turns an existing ADR/spec corpus
  into reviewed, anchored Sidegraph memory in one run — scan, preview, interactive review, write
  only after the user reviews a redacted action summary and types the literal `confirm`, verify
  anchors and the selected host, and prove production retrieval by calling the same
  `get_task_context` path a live session uses. Preview and review share one immutable plan, so
  what gets reviewed is exactly what gets written. Supports six document profiles in v1 —
  `generic-adr`, `superpowers`, `genkovich-sdd`, `spec-kit`, `bmad`, `openspec` — auto-detected
  from the profile marker and input globs, or pinned with `--profile` (an explicit choice always
  wins; several specific-profile matches force an explicit choice instead of merging dialects).
  `--docs PATH` adds files/directories in the same dialect; permissive arbitrary-document
  extraction (matching no profile at all) is not supported in v1. A host support matrix (in the docs, not
  printed by the command) distinguishes what is actually verified, not just attempted: Claude
  Code gets the complete v1 flow (MCP, SessionStart, Stop, and the Read/Grep `PreToolUse` nudge
  all verified), and the terminal prints `INTEGRATION  Claude Code MCP + hooks verified`; Codex
  gets MCP/SessionStart/Stop verified when configured but has no `PreToolUse` equivalent, so the
  terminal prints `INTEGRATION  Codex best-effort` instead and never `fully supported` (the
  optional `--report` markdown does write `- fully supported: false` for Codex). Exit codes are
  a real contract: `0` covers full activation and safe, no-write diagnostics; `1` is a usage or
  operational error and is unreachable once anything has been durably written (a post-write I/O
  failure during completion rendering is `2`, never `1`, so a `1` never leaves partial memory
  behind for a `--resume` to reconcile); `2` covers `incomplete` (no durable candidate completed
  the plan, or an actionable prerequisite/check remains) and `partial-recoverable` (at least one
  canonical file is durable but a later write/index/reopen/verification step failed). `--resume`
  is a marker only — the underlying scan/review/reconcile flow is idempotent, so reissuing the
  same command without it behaves identically. See
  [`docs/getting-started/bootstrap.md`](docs/getting-started/bootstrap.md).
- **`SIDEGRAPH_RATIFY_POLICY` — auto-ratification policy, `manual` by default**
  (2026-09-13): lets a deployment with no human in the loop delegate the ratification gate
  to a deterministic, stamped policy. `manual` (the default; also unset, empty, or any
  unknown value — matched exactly after trimming, so a typo fails safe) changes nothing:
  canonical state, every rendered surface, and the three CLI batch summary lines stay
  byte-identical. `auto-low-risk` lets an eligible `gotcha`/`lesson` decision or standalone
  fact ratify itself at write time; `auto-all` also admits `adr`/`constraint` decisions and
  domains. Six write surfaces read it once per invocation: `propose_decisions` (decisions
  and standalone facts), `propose_domains`, `sidegraph-import` with `--propose` (rationale
  mode, and `--docs` writes that land as a new `proposed` record — status-derived drafts,
  `superseded` re-imports and `status: rejected` documents never auto-ratify), and
  `sidegraph-domains bootstrap` (a candidate whose derived `path_prefixes` is empty stays
  proposed); a dry run performs no transition. The gates are conjunctive and LLM-free: the
  policy admits the shape (under `auto-low-risk` a superseding draft never does), at least
  one live Tier-1/Tier-2 anchor binding (domains: a graph reader, a clean path-prefix lint,
  and a resolving seed anchor or non-empty prefixes), a clean non-dry-run write, and
  provenance. An attached fact never self-ratifies — it rides its decision's cascade, and
  one ineligible attached fact keeps the decision proposed (re-checked under the write
  lock). An auto-ratified record goes through the same ratify transition a human uses,
  is stamped `ratified_by="auto:<policy>"`, surfaces as ordinary accepted memory, and
  leaves the queue by the ordinary accept path; a superseding proposal written under an
  auto policy leaves its predecessor open until the successor is ratified — automatically,
  or later by a human. Additive
  fields: `ratified_by` and `auto_ratify_error` on every `propose_decisions` result
  (nested facts included) and `propose_domains` result — `null` under `manual`, so the key
  set grows even there — and `auto_ratified`/`auto_ratify_failures` on the import and
  bootstrap reports. Under a non-`manual` policy the three CLI summaries append
  `, auto-ratified N` before `(skipped: …)` and each failure prints
  `auto-ratify failure: <id>: <reason>` on stderr. `sidegraph-doctor`'s human output gains
  two informational lines once any `auto:` stamp exists (`auto share`, `auto supersede
  rate`, hot files plus archive) and `time-to-ratify` now excludes `auto:` stamps; `--json`,
  exit codes and finding codes are unchanged, and an `auto:`-stamped record never raises
  `unratified-accept`. Out of scope: `sidegraph-bootstrap`'s keep-proposed verdicts (a human
  verdict wins), manual domain adds (`add_domain`, `sidegraph-domains add`) and
  `supersede_domain` successors. Legacy `SIDEGRAPH_AUTO_ACCEPT=on` still wins when both are
  set and stays stamp-less. See
  [`docs/reference/configuration.md`](docs/reference/configuration.md).
- **Git-native provenance: commit trailers and `sidegraph-blame`.** A
  `prepare-commit-msg` git hook (`sidegraph-prepare-commit-msg`) comments candidate
  `Sidegraph-Decision:` trailers into the commit-message template (captured-this-session
  records, plus decisions anchored to staged files) for a human or agent to uncomment,
  never auto-appended. `sidegraph-blame` joins `git blame` hunks back to the
  decisions/facts each commit carries, via commit trailers and `provenance.commit`. Both
  are read-only over records and never block or stall a `git commit`. See
  [`docs/reference/git-bindings.md`](docs/reference/git-bindings.md).
- **Codex plugin support.** A marketplace manifest (`.agents/plugins/marketplace.json`)
  and per-host Codex manifests (`plugin/sidegraph/.codex-plugin/`,
  `plugin/sidegraph/codex/`) let the same plugin install into Codex CLI. Each skill ships
  a matching `agents/openai.yaml`, and Codex gets `SessionStart` and `Stop` hooks (no
  `PreToolUse` equivalent). See [`docs/integrations/codex.md`](docs/integrations/codex.md).
- **Community files.** A pull request template (`.github/PULL_REQUEST_TEMPLATE.md`),
  `.github/CODEOWNERS`, and a Contributor Covenant 2.1 code of conduct
  (`CODE_OF_CONDUCT.md`).
- **Public release runbook**
  ([`docs/reference/releasing.md`](docs/reference/releasing.md)): the step-by-step
  procedure for cutting the allowlist-only public snapshot and tagging a release.
- **`pyproject.toml` classifiers and keywords**: PyPI discovery metadata (development
  status, license, supported Python versions, and search keywords such as `mcp`,
  `decision-log`, and `team-memory`).
- **Lint gate additions** in `.pre-commit-config.yaml`: `gitleaks` (broad secret
  detection), `detect-private-key`, `zizmor` and `actionlint` (GitHub Actions workflow
  security and correctness), `check-toml`, and a `uv.lock`/`pyproject.toml` sync check.

### Changed

- **The engineering whitepaper is rewritten** ([`docs/whitepaper/index.md`](docs/whitepaper/index.md)).
  Its argument: engineers remember decisions, not code; agents read the same code but keep
  no decisions; Sidegraph is the missing link. It opens with the three ways teams cope and
  their ceilings, adds a related-work section with every neighbour linked, and walks one
  real decision chain from Sidegraph's own store. Every measured number and its boundary
  carries over from the previous edition. The paper is the only evidence document in this
  repository: the measurement harness and raw artifacts are not published, and the pilot
  kit describes the procedure and prompts (four runs per question, blinding done by hand).
- **Proposed-record quarantine — a retrieval-ordering change for existing stores**: a proposed
  decision or fact (not yet ratified) now ranks after every accepted record on the five
  production delivery surfaces — `get_task_context` and `query_decisions`
  (both via `rank_decisions`), `drill_down`, `SessionStart`/TOC, and the `PreToolUse` title
  nudge — instead of competing for mistakes-first placement the way an accepted gotcha does. It
  is still discoverable and still rendered `[unratified]`; it simply can no longer outrank a team's
  already-ratified memory on those five surfaces, so review debt now carries a visible retrieval
  cost. A store that already carries proposed records will see their retrieval position move to
  the back of the list on upgrade. `retrieve_decisions`, the raw MCP listing, is a **deliberate,
  unquarantined exception**: it keeps sorting by kind alone (gotcha, then lesson, then everything
  else), so a proposed gotcha or lesson can still rank ahead of an accepted ADR there — every row
  still renders its own `status`, so trust information is present even though ranking isn't.
- **The whitepaper is published as an engineering release candidate.** Every claim in it was
  audited against its sources. It publishes the bounded architecture, the measured mechanisms
  and negative results of the evidence program, and the cold-start bootstrap workflow. It does
  not claim that task-aware delivery causes better engineering outcomes or beats a baseline;
  that would need a controlled campaign that has not been run.

[Unreleased]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.41.0...HEAD
[0.41.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.40.0...v0.41.0
[0.40.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.39.0...v0.40.0
[0.39.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.38.0...v0.39.0
[0.38.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.37.0...v0.38.0
[0.37.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.36.1...v0.37.0
[0.36.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.36.0...v0.36.1
[0.36.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.35.0...v0.36.0
[0.35.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.34.0...v0.35.0
[0.34.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.30.0...v0.31.0
[0.30.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.29.0...v0.30.0
[0.29.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.25.1...v0.26.0
[0.25.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.25.0...v0.25.1
[0.25.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.21.1...v0.22.0
[0.21.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.21.0...v0.21.1
[0.21.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.17.3...v0.18.0
[0.17.3]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.17.2...v0.17.3
[0.17.2]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.17.1...v0.17.2
[0.17.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.17.0...v0.17.1
[0.17.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.11.1...v0.12.0
[0.11.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/SantyagoSeaman/sidegraph/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/SantyagoSeaman/sidegraph/releases/tag/v0.1.0
