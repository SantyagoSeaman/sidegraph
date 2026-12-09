# Configuration reference

> **Start here:** Use the section matching the command or payload you are checking. For everyday work, begin with the [documentation paths](../README.md). [Glossary](../concepts/glossary.md).

Sidegraph has twenty-five environment variables. Everything else that varies (retrieval budgets) is
a per-call parameter, not an environment/config setting.

## Environment variables

| Variable | Default | Read by |
|---|---|---|
| `SIDEGRAPH_DIR` | unset | The primary store knob. `server.py`, `host/hooks.py`, every `cli.py` subcommand, and `sidegraph-bootstrap` resolve the store path through the shared `config.resolve_store_path` (see [path resolution](#store-path-resolution) below); when `SIDEGRAPH_DIR` is set, it wins over everything except an explicit `--db`. |
| `SIDEGRAPH_DB` | — | **Deprecated.** Kept for back-compat only — honored when `SIDEGRAPH_DIR` is unset; see [SIDEGRAPH_DB (deprecated)](#sidegraph_db-deprecated) below for the exact dispatch rules. |
| `SIDEGRAPH_GRAPH` | `graphify-out/graph.json` | `config.py` (`default_graph_path`, the one place the default is resolved for both the CLI and the MCP server), `server.py` (`_load_reader`, through it), `cli.py` (the `--graph` default of `init_main`, `ratify_main`, `sync_main`, `import_main`, `sidegraph-domains bootstrap`, `doctor_main` and `stats_main`; a relative value resolves against the store's project, see [path resolution](#path-resolution-semantics)), `bootstrap/cli.py` (`sidegraph-bootstrap`'s `--graph` default), and `host/hooks.py` (`session_start` only — it builds a `GraphifyReader` from this path; `stop` and `pre_tool_use` do not read it, neither ever touches the graph) |
| `SIDEGRAPH_GREP_NUDGE` | unset | `host/hooks.py` (`pre_tool_use` only). Set to `off` to turn off all `PreToolUse` delivery of records at the point of reading — `Read`, `Grep`, `Edit`, `Write` and the Bash read commands alike (the name predates the behaviour) — no other value has any effect. It does not stop the hook from launching on a Bash call, does not stop touch recording (`SIDEGRAPH_TELEMETRY`), and does not touch the records added to a subagent's brief on an `Agent` call (`SIDEGRAPH_AGENT_BRIEF`). See [`reference/hooks.md`](hooks.md#sidegraph-pre-tool-use). |
| `SIDEGRAPH_AGENT_BRIEF` | unset | `host/hooks.py` (`pre_tool_use`, on an `Agent` or `Task` call only). Set to `off` to stop the hook from appending the records for the files a subagent's brief names to that brief — no other value has any effect. It is on by default, and it does not touch the `Read`, `Grep`, `Edit`, `Write` and Bash delivery (`SIDEGRAPH_GREP_NUDGE`) or touch recording (`SIDEGRAPH_TELEMETRY`). See [`reference/hooks.md`](hooks.md#subagent-briefs). |
| `SIDEGRAPH_CAPTURE_NUDGE` | unset | `host/hooks.py` (`stop` only). Set to `off` to disable the `Stop` block-to-distill nudge entirely — no other value has any effect. See [`reference/hooks.md`](hooks.md#sidegraph-stop). |
| `SIDEGRAPH_RATIFY_NUDGE` | unset | `host/hooks.py` (`session_start` only). Set to `off` to disable the pending-ratification line entirely — no other value has any effect. See [`reference/hooks.md`](hooks.md#sidegraph-session-start). |
| `SIDEGRAPH_SUBAGENT_BRIEF` | unset | `host/subagent.py` (`subagent_start` only). Set to `off` to stop the `SubagentStart` hook from giving each subagent the memory brief — no other value has any effect. See [`reference/hooks.md`](hooks.md#sidegraph-subagent-start). |
| `SIDEGRAPH_MEMORY_HELPER` | unset | `host/hooks.py` (`session_start` only, on Claude Code). **Experimental.** Only the exact value `on` makes the SessionStart text ask the agent to start the `sidegraph:memory-helper` agent before it changes code. See [the memory helper](../integrations/claude-code.md#memory-helper). |
| `SIDEGRAPH_BRIEFING_PROTOCOL` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the protocol block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_FRAMING` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the framing block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_WORKING_SET` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the working-set memory block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_ABANDONED` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the tried and abandoned block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_CONSTRAINTS` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the constraints in force block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_CHANGES` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the what changed block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_THREADS` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the open threads block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_BRIEFING_VOCABULARY` | unset | `host/briefing/core.py` (`sidegraph-session-briefing` only). **Experimental.** Only the exact value `on` adds the project vocabulary block to the SessionStart briefing on Claude Code and Codex. See [`reference/hooks.md`](hooks.md#sidegraph-session-briefing). |
| `SIDEGRAPH_DRIFT_NUDGE` | unset | `host/hooks.py` (`session_start` and `stop`). Set to `off` to suppress the two drift PROSE surfaces — the SessionStart "N record(s) need content review" line (its recency clause included) and the Stop-nudge drift clause. **The code-drift cache refresh still runs either way** (it is what keeps the `[drifted]` retrieval markers fresh — gating it would freeze markers at their last pre-`off` state), and the `[drifted]` tags in `get_task_context`/`query_decisions`/`drill_down` output are retrieval content, not gated by this switch. No other value has any effect. See [`reference/hooks.md`](hooks.md#sidegraph-session-start). |
| `SIDEGRAPH_AUTO_ACCEPT` | unset | **Deprecated** — use `SIDEGRAPH_RATIFY_POLICY=auto-all`, which also stamps `ratified_by` but, unlike this switch, requires a live anchor on each record. It keeps working, with exactly its old behavior, until it is removed in a later release, announced in the CHANGELOG; while it is `on`, SessionStart and `sidegraph-doctor` (the `deprecated-auto-accept` finding) say so when it is set in their own environment, and every `written` `propose_decisions` result carries a `deprecation` note. `server.py` (`propose_decisions`'s tool shell, read at point of use via `_capture_policy()`, which resolves it into an internal policy value that wins over `SIDEGRAPH_RATIFY_POLICY`). Set to `on` to land agent-proposed decisions and facts as `status="accepted"` directly, bypassing the ratification queue — no other value has any effect, and `propose_domains` is never affected by this flag (domains always land `proposed` under it; only `SIDEGRAPH_RATIFY_POLICY=auto-all` can ratify an eligible domain, with a stamp). Detectable after the fact: `sidegraph-doctor`'s `unratified-accept` finding reports accepted agent-sourced records carrying no ratifier stamp, so a shared store can assert the gate in CI rather than trust it. See [`guides/capturing-decisions.md#4-auto-accept-opt-in`](../guides/capturing-decisions.md#4-auto-accept-opt-in). |
| `SIDEGRAPH_RATIFY_POLICY` | unset (`"manual"`) | `server.py` (`_ratify_policy()`, read at point of use inside the `propose_decisions`, `propose_domains` and `supersede_decision` tool shells) and `cli.py` (each of the doc-import, rationale-import, and domain-bootstrap commands, read once immediately before its batch call). Parsed by the pure `capture.parse_ratify_policy`, which never reads the environment itself — every reader above resolves the raw value and threads the parsed policy down as a keyword, so one batch samples a single value throughout. `manual` (default) introduces no new transition and leaves every existing write path's semantics exactly as they are — it does not mean every write lands `proposed`; some paths already land `accepted` under their own pre-existing flags (e.g. `importer.py`'s `propose=False`), unaffected by this knob. `auto-low-risk` lets eligible `lesson`/`gotcha` decisions and standalone facts self-ratify at write time (never `adr`/`constraint` decisions or domains). `auto-all` additionally admits `adr`/`constraint` decisions and domains. Eligibility is deterministic and conjunctive: the policy admits the shape (under `auto-low-risk` a draft that `supersedes` another is never eligible); the record has at least one live Tier-1/Tier-2 anchor binding (a domain instead needs a graph reader, a clean `path_prefixes` lint, and a resolving seed anchor or non-empty prefixes); the write was clean and not a dry run; provenance is present. An attached fact never ratifies itself — it rides its decision's cascade, and one ineligible attached fact keeps the decision proposed. Scope: `propose_decisions` (decisions and standalone facts), `propose_domains` (`auto-all` only), `supersede_decision` when the call does not pass `source="human"` (`auto-all` only: a record that supersedes another is never eligible under `auto-low-risk`), `sidegraph-import` rationale mode only with `--propose`, `sidegraph-import --docs` only for `--propose` writes that land as a new `proposed` record (status-derived drafts, `superseded` re-imports and `status: rejected` documents never auto-ratify), and `sidegraph-domains bootstrap` (`auto-all` only; a candidate whose derived `path_prefixes` is empty stays proposed); `--dry-run` never transitions, and `add_domain`, `sidegraph-domains add`, `supersede_domain` successors and `sidegraph-bootstrap` are never affected. While the index is waiting for a sync, a `supersede_decision` successor stays `proposed` even under `auto-all` and with a live anchor: after the index is built (a pull that changed a record file, a fresh clone, a deleted index, a new store before its first sync) the binding statuses are placeholders until the sync, and after a domain is accepted whose membership the next sync settles the tool simply waits. A completed sync (`sidegraph-sync`, or the one a session start runs) ends the wait, but the policy does not look at the successor again: it stays `proposed` until a person ratifies it. Under every policy, `manual` included, a superseding proposal's predecessor stays open until the successor is ratified — automatically, or later by a human. Outcomes are always reported: `ratified_by`/`auto_ratify_error` on each propose result; under a non-`manual` policy the three CLI batch summaries append `, auto-ratified N` and print each failure on stderr as `auto-ratify failure: <id>: <reason>`; `sidegraph-doctor` adds two informational lines (see [`cli.md`](cli.md#sidegraph-doctor)). Matching is exact after trimming surrounding whitespace — `AUTO-ALL` falls back to `manual`. `sidegraph-init` never writes this value silently: in an interactive terminal it asks one question, defaulting to `auto-low-risk` on a bare Enter, and writes whichever answer the person gave (`auto-low-risk` or `manual`) into the project's `.claude/settings.json` `env` block explicitly; outside a terminal (CI, a script, an agent-driven session) it asks nothing and writes nothing, printing the line to add by hand instead; either way it never overwrites an existing value there. `--ratify-policy VALUE` sets it with no prompt, and `--no-settings` skips the whole step (see [`cli.md`](cli.md#sidegraph-init)). `manual` remains the library's own default when the variable is unset, and is also what a freshly initialized project gets unless a person answers yes to the prompt (or passes `--ratify-policy auto-low-risk`/`auto-all`); `adr`/`constraint` decisions and domains still wait for a human under both `manual` and `auto-low-risk`. For a committed, CI-checkable setting, pin it in the repository's `.claude/settings.json` `env` block. Claude Code applies that block to the MCP server, and `sidegraph-mcp` then also caps a looser value that reached the environment from the user's own local settings; under any other host the `sidegraph-mcp` entry point reads the committed value from the selected store's project and applies it only when it is stricter than the environment's policy (`manual` < `auto-low-risk` < `auto-all`): a committed file can tighten a policy, never loosen it, and never turns auto-ratification on where the environment sets none, so under Codex, Grok and Muse a looser policy is set in the host's own environment. Any unknown or empty value falls back to `manual` — fail-safe, never fail-open, the `SIDEGRAPH_PROPOSAL_WINDOW_DAYS` precedent. Auto-ratified records are stamped `ratified_by="auto:<policy>"`, distinguishing them from human review. When both knobs are set, the deprecated `SIDEGRAPH_AUTO_ACCEPT=on` wins over this policy (it is folded into an internal policy value that no setting of this variable can select) — its direct-`ACCEPTED`, stamp-less write lands before any auto-ratify block runs, and `sidegraph-doctor`'s `unratified-accept` finding keeps flagging it regardless. |
| `SIDEGRAPH_UNRATIFIED` | unset (`"on"`) | `store_layout.py` (`proposal_surfaces`, read at point of use — the single proposal-surfacing policy every render surface funnels through: `retrieval.py` delegates to it, and so does the PreToolUse hook's index reader). Set to `off` for **regulated mode**: `proposed` records never surface as content — not in `get_task_context`, drill-down, the SessionStart TOC's unratified block, the PreToolUse records block, the records appended to a subagent's brief on an `Agent` call, or the raw MCP listings (`retrieve_decisions`, `list_facts`, `get_entity_history`, the neighbors a `propose_decisions` result names) — regardless of age; `list_proposed` and `sidegraph-ratify` still show the review queue. The `SubagentStart` brief's counts then include accepted decisions only. The SessionStart pending-ratification **counter stays** (it is queue metadata, not record content). No other value has any effect. For a committed, CI-checkable setting, pin it in the repository's `.claude/settings.json` `env` block. See [`hooks.md`](hooks.md#sidegraph-session-start). |
| `SIDEGRAPH_PROPOSAL_WINDOW_DAYS` | unset (`30`) | `store_layout.py` (`proposal_surfaces`, read at point of use; `retrieval.py` and the PreToolUse hook's index reader both apply it, and so do the records of an `Agent` brief and the `SubagentStart` counts). The proposal **surfacing window**: a `proposed` record older than N days (by `valid_from`) stops surfacing as content while remaining in the store, in `sidegraph-ratify`, in the queue counter, and fully ratifiable later — expiry is derived at read time, nothing is written. `0` disables the window (pre-2026-08-04 behavior). A malformed value falls back to the default 30 — fail-safe, never fail-open. Matches `sidegraph-doctor --stale-days`'s default. |
| `SIDEGRAPH_TELEMETRY` | unset (`"on"`) | `server.py` (every retrieval-facing tool impl, read at point of use via `_telemetry_enabled()`) and `host/hooks.py` (`pre_tool_use`'s `_record_touch_event` and its injection journal, and `session_start`'s prune call, via the shared `config.telemetry_enabled()`). Set to `off` to stop recording retrieval telemetry (`index.db`'s `retrieval_shows`/`retrieval_seeds` — see [store-format.md#retrieval-telemetry](store-format.md#retrieval-telemetry)) entirely — no other value has any effect, and the retrieval itself is unaffected either way. Feeds `sidegraph-doctor`'s `never-surfaced` check; see [`reference/cli.md`](cli.md#sidegraph-doctor). A showing made while it is off is in no counter, so `sidegraph-stats` counts that record under `no recorded showing`; see [`reference/cli.md`](cli.md#sidegraph-stats). Also stops new optional delivery-evidence occurrences, placements and relations (no task or response text/hash is stored there), and silences touch-event recording in the PreToolUse hook, and the journal of the records that hook prints (its `inject` and `inject_brief` rows and its `retrieval_shows` bumps); what the hook delivers is unchanged. The flag removes the recording, not the hook invocation itself. Retention is **not** affected: the 30-day prune of `retrieval_events` runs at `SessionStart` regardless of this flag, so opting out strictly reduces what is retained — it stops new rows arriving while existing ones keep ageing out. (Until 2026-08-04 the same check gated both, which meant opting out froze retention; a practitioner review caught that inversion.) Also stops the hook run log's lines ([`hooks.md`](hooks.md#the-hook-run-log)), the `SessionStart` write of the session's transcript path (`session_transcripts`, which `sidegraph-stats` reads for `CITED BACK`; see [store-format.md](store-format.md#session_transcripts-derived-index-only)), and, in `sidegraph-stats`, the reading of transcripts itself. |
| `SIDEGRAPH_HOST` | unset (`unknown`) | `host/hooks.py` (`session_start`, and `stop` on Grok). The host family a hook belongs to: `claude`, `codex`, `muse` or `grok`; any other value or none counts as `unknown`. Set on every launch in the Claude Code and Grok hook manifests, in the SessionStart command of the Codex hooks and manual recipes, and by the Muse hook adapter. On Grok the Stop hook reads it to skip headless runs and the turns Grok starts itself. It also tags the per-session stamp (`telemetry:session:<id>` in `index.db`) so the MCP server can tell which host wrote it when the host does not announce its own session id; an `unknown` stamp never matches any client. See [`reference/hooks.md`](hooks.md#session-attribution). |
| `SIDEGRAPH_TRUST_DIRTY_TREE` | unset | `sync.py` (`_trust_dirty_tree()`, read at point of use inside `rebind_entity`'s "moved" rung). Set to `on` to make the moved rung trust WORKING-TREE evidence alone again (unique same-suffix name-only hit + old path gone from disk) instead of also requiring that same move to be confirmed by committed `HEAD` history — the dirty-tree guard's off-by-default escape hatch, for someone who has verified their own tree and doesn't want to wait for a commit before syncing. It overrides only that committed-evidence check: the name must still be the same symbol, and the new path must still be new — with the flag on and the old path still in `HEAD` (an uncommitted move), the new path must be absent from `HEAD`, so a move onto a file that already exists is refused. No other value has any effect. See [`guides/surviving-refactors.md`](../guides/surviving-refactors.md#why-moved-checks-the-disk). |

The `sidegraph-mcp` policy fallback follows the selected store. It reads
`.claude/settings.json` at the Git repository root containing the store, or, outside Git,
in the directory holding it. If the server starts in project A and an absolute
`SIDEGRAPH_DIR` selects a store in repository B, it reads B's settings; missing or unusable
settings in B leave the default `manual`.
A symlinked store belongs to the project holding the link, and the link's target must be inside
the repository. Any nonblank environment value
still wins, including a policy Claude Code already exported from its launch settings.
This lookup does not open or create a store.

Bootstrap adds no environment variable. Its repository, profile, host, explicit source,
candidate, task, report, and recovery choices are command flags; see
[`sidegraph-bootstrap`](cli.md#sidegraph-bootstrap). The optional Markdown report is local,
contains aggregate onboarding facts rather than source content, and is never uploaded.
`SIDEGRAPH_TELEMETRY=off` remains the single opt-out for local production retrieval,
touch and hook-delivery diagnostics during the later agent-session maintenance loop.

`SIDEGRAPH_GRAPH` is read once at the point of use; an empty value counts as unset.
The MCP server re-reads `graph.json` when the file is replaced or its modification time changes.
`SIDEGRAPH_GREP_NUDGE`, `SIDEGRAPH_CAPTURE_NUDGE`, `SIDEGRAPH_RATIFY_NUDGE`,
`SIDEGRAPH_SUBAGENT_BRIEF` and `SIDEGRAPH_AGENT_BRIEF` disable only on the literal string `"off"`. `SIDEGRAPH_TELEMETRY` is more forgiving: it trims whitespace
and compares case-insensitively, so `OFF` also disables recording.
The eight `SIDEGRAPH_BRIEFING_*` flags and `SIDEGRAPH_MEMORY_HELPER` are opt-ins and are on only for exactly `on`.
`SIDEGRAPH_AUTO_ACCEPT` (deprecated) is the inverse convention — off unless it's exactly `"on"` — since an
opt-in that removes a safety gate should default closed, not open. `SIDEGRAPH_RATIFY_POLICY` is
neither: a three-value knob matched exactly (after trimming), failing safe to `manual`.

## Portal settings

Both CLI and chat launches read the user-level `portal.json` from
`${XDG_CONFIG_HOME:-~/.config}/sidegraph/`. Missing or unreadable settings use
the defaults. Changing the theme in the browser saves the file atomically and
preserves existing values for other keys. If the file cannot be parsed as a JSON object,
the Portal refuses to save the theme. The other settings take effect at launch.

| Setting | Default | Behavior |
|---|---|---|
| `theme` | `dark` | Use `dark` or `light`. The first page renders with the saved theme. |
| `poll_seconds` | `5` | Seconds between live update checks, clamped to 2–60. |
| `editor_url` | `vscode://file/{path}:{line}` | Editor link template with the file path and line number. |
| `idle_minutes` | `30` | Shut down after this many minutes without a user-initiated request. The minimum is `0.05` minutes. |

## Store path resolution

`SIDEGRAPH_DIR` and `SIDEGRAPH_DB` both feed one shared resolver
(`config.resolve_store_location`, whose `.path` is `config.resolve_store_path`;
[`src/sidegraph/config.py`](../../src/sidegraph/config.py)) —
`server.py`, the five hook programs (`host/hooks.py`, `host/subagent.py` and `host/briefing/core.py`), and every `cli.py` subcommand (`sidegraph-ratify`,
`sidegraph-sync`, `sidegraph-import`, `sidegraph-domains`, `sidegraph-compact`, and
`sidegraph-init`) all call it, so they agree on precedence exactly:

```
explicit --db  >  $SIDEGRAPH_DIR  >  $SIDEGRAPH_DB (deprecated)  >  existing .sidegraph/  >  default .sidegraph
```

An explicit `--db` flag wins outright — nothing below it is even consulted. Absent that,
`$SIDEGRAPH_DIR` (when set to a non-empty value) wins next. Only when *both* are absent does
`$SIDEGRAPH_DB` come into play at all; when nothing resolves, an existing `.sidegraph/`
directory is preferred over creating a new one, and a brand-new `.sidegraph` is the final
fallback (with a one-line stderr warning about a new store). Callers with their own setup
guidance, including `sidegraph-init` and the host entry points, suppress that warning.

The hooks and the MCP server add one step, and only for a **relative** `$SIDEGRAPH_DIR` or the
default `.sidegraph`: when that path does not exist where it is anchored, they look for it in
the parent directories, nearest first, up to the repository root (the nearest directory holding
a `.git` entry, a directory or a file), and use the first one found. A `.git` entry at your home
directory, or above it, is not a repository root for this purpose: a dotfiles repository at `~`
would otherwise make every project beneath it share `~/.sidegraph`. This is what makes a
session started in a subdirectory of the repository use the repository's store instead of
creating an empty second one there. A store that exists at the anchor still wins (a
per-package store keeps working), the lookup never leaves the repository, and it does not run
for `--db`, an absolute `SIDEGRAPH_DIR`, `$SIDEGRAPH_DB`, a value with a `..` part, or an
anchor that is a symlink (even a dangling one). A symlink in a parent directory counts as the
store, as given, live or not. The CLI does not search at all: from a subdirectory, pass `--db`.

A store path that leaves its repository through a symlink or a junction is refused, whatever
named it. To share one store between projects, set `SIDEGRAPH_DIR` to the shared directory
itself. The shipped plugin wirings (Claude, Codex, Grok, Muse) set `SIDEGRAPH_DIR=.sidegraph` in
their own commands, so a plugin install cannot reach a store outside its repository; a hand-written wiring can.

If no existing store is found, the host lookup anchors a relative/default value at the
repository root. SessionStart only reports how to initialize it; Stop stays silent.
Neither hook creates a store. MCP can create a missing store only directly in a Git
repository's root. Missing nested or non-Git destinations
require explicit `sidegraph-init --db` setup first, including absolute environment selections.
Legacy `SIDEGRAPH_DB` paths keep their existing path rules and are never silently relocated.
After explicit initialization, retry the MCP call; no server restart is needed. Existing non-Git stores and
explicit CLI initialization outside Git remain supported.

### `SIDEGRAPH_DB` (deprecated)

Your old `SIDEGRAPH_DB=.sidegraph/decisions.db` config keeps working — it resolves to
`.sidegraph/`. The exact dispatch rule, applied only when `SIDEGRAPH_DIR` is unset (this is
also the moment a one-line deprecation notice prints to stderr, at most once per process):

- **An existing legacy `*.db` FILE** (e.g. a legacy `decisions.db` from before schema 0.4.0) → passed through
  unchanged; `Store` refuses it on open (see
  [`reference/store-format.md`](store-format.md#legacy-single-file-stores)).
- **An existing DIRECTORY** (canonical layout or not) → used directly.
- **A nonexistent path whose leaf ends in `.db`** (case-insensitive, and inside a directory;
  e.g. the classic `SIDEGRAPH_DB=.sidegraph/decisions.db` from before this wave) → rescued to
  its **parent** directory, so this old snippet keeps pointing at `.sidegraph/` rather than trying to create a
  fresh canonical layout literally named `decisions.db`.
- **A nonexistent bare filename with no directory component** (e.g. the historic default
  `SIDEGRAPH_DB=sidegraph.db`) → falls through to the default `.sidegraph` instead of being
  "rescued" to the current directory, which would make the entire repo root the store. A
  bare `SIDEGRAPH_DB=mystore` therefore also resolves to `.sidegraph`.
- **Any other nonexistent path** (`SIDEGRAPH_DB=/proj/.sidegraph` before it is created, or a
  dangling symlink) → used **as given**, never rescued to its parent, which would scaffold a
  store into `/proj`. A dangling link makes the store fail to open and creates nothing.

`sidegraph-init`'s `--db` resolves through the exact same precedence as every other command now
(it used to default unconditionally to `.sidegraph/decisions.db`) — see
[`reference/cli.md`](cli.md#sidegraph-init).

## Path-resolution semantics

The store default (`.sidegraph`) and any store path read from the env vars are relative paths
resolved against the process's **current working directory at the moment it starts** — plain
`pathlib.Path` behavior, nothing Sidegraph-specific. The graph path follows its own rule, given
further down this section. The CLI does no repo-root detection or upward search. The
hooks and the MCP server are the exception: both look a missing relative store up inside the
repository, as described above. When `SIDEGRAPH_HOST=claude`, hooks also anchor a relative
result to `CLAUDE_PROJECT_DIR` when its exact value is an absolute path to an existing directory.

This matters because the MCP server and the five hook programs are typically launched as subprocesses
by Claude Code, and different launch mechanisms handle cwd differently:

- **`uv run --project /path/to/sidegraph <script>`** runs the script using the Sidegraph
  project's dependencies/venv, but does **not** change the process's working directory: a
  relative `SIDEGRAPH_DIR` still resolves against wherever the command was invoked from
  (normally the corpus/project root Claude Code was started in), and a relative
  `SIDEGRAPH_GRAPH` against that store's project. This is the form to use.
- **`uv run --directory /path/to/sidegraph <script>`** does change the cwd to that directory
  first — this silently breaks relative `SIDEGRAPH_DIR`/`SIDEGRAPH_GRAPH` paths meant to point
  at the corpus repo, since they'd now resolve inside the Sidegraph checkout instead. Avoid
  it for this reason; always prefer `--project`.

If a hook or MCP server ever appears to be reading/writing an unexpected `.sidegraph/` or
missing an expected `graphify-out/graph.json`, check the launching command's cwd handling
first — this is the most common cause. When in doubt, set both env vars to absolute paths.
The plugin's MCP launcher passes `--repo-root`, which anchors the server before it reads the
relative paths. The Claude Code launcher uses the same absolute-directory rule as the hooks.
Otherwise the server uses the working directory's git top-level when available.

The CLI commands that take a store and a `--graph` (`sidegraph-init`, `-ratify`, `-sync`,
`-import`, `-domains bootstrap`, `-doctor`, `-stats`) and the MCP server treat the graph differently from the
description above. A relative default or `SIDEGRAPH_GRAPH` value (an empty value counts as
unset) resolves against the **store's project**, the store path's parent, so a store in
another directory is paired with its own project's graph. A `--graph` you type on the command
line still resolves against the directory you typed it in. A store in a nested directory
(`SIDEGRAPH_DIR=.config/sidegraph`) has `.config` as its project, so a relative
`SIDEGRAPH_GRAPH` is looked up there. A command that needs the graph (`-sync`, `-import`,
`-domains bootstrap`) fails with a hint, and one for which the graph is optional
(`-init`, `-ratify`, `-doctor`, and `-stats`, whose graph metrics are unavailable) continues
and prints the hint: set an absolute
`SIDEGRAPH_GRAPH` or pass `--graph`. The MCP server applies the same rule to the store it
serves: the default and `SIDEGRAPH_GRAPH` resolve against that store's project, never the
server's cwd (there is no typed `--graph`). For a nested store its `sync_anchors` tool reports
`graph not readable (<path>)` and names the graph beside the cwd; the lazy sync behind the
retrieval tools degrades silently. The hooks resolve the graph the same way: a relative
default or `SIDEGRAPH_GRAPH` is looked up in the store's project, not under
`$CLAUDE_PROJECT_DIR`. A store or graph path that cannot be read
(permission denied) counts as missing and never raises a traceback. `-sync`, `-import` and
`-domains bootstrap`, which need the graph, stop with `graph not readable (<path>)`; `-init`,
`-ratify`, `-doctor` and `-stats` carry on without it and exit 0. The cwd hint is given only
when the store's graph is genuinely missing, never when it exists but cannot be read. See
[Graph path resolution in `cli.md`](cli.md) for the hints the CLI prints.

## Retrieval budget defaults

`retrieval.RetrievalBudget` (a plain dataclass, not env-configured):

```python
structure_chars: int = 4000    # sizes the graph walk that finds related records
memory_chars: int = 6000       # cap on mistakes + decisions + related, combined
```

These are **not** environment variables — there is no `SIDEGRAPH_STRUCTURE_BUDGET` or
similar. The only way to override them is per call, via the `get_task_context` MCP tool's
`structure_budget`/`memory_budget` parameters (same defaults, 4000/6000), which construct the
`RetrievalBudget` for that one call. `get_task_context` omits the map; `query_structure`
returns it, with `budget_chars` controlling its walk and rendered map budget.
`sidegraph-session-start`'s `top_tier_map()` render has no budget parameter at all — it caps global mistakes to the 10 most recent instead of a
character budget.

`memory_chars` was raised 2000 -> 6000 alongside the tiered decision-line render (see
[retrieval: tiered rendering](../concepts/retrieval.md#tiered-rendering-direct-entries-get-depth-related-entries-stay-a-pointer)):
a decision bound directly to a task's own seed now renders `context`/`choice` up to ~1200
characters each and `rejected`/`consequences` up to ~400 each, and a single real-world,
ADR-scale decision at those caps can run ~2400-2900 characters on its own — comfortably more
than the old 2000-char total, which was dropping that decision whole rather than showing it.

Budgets are char-based (`len(text)` against `*_chars`), not token-based — no tokenizer
dependency; a rough rule of thumb used elsewhere in the project is ~4 characters per token.

## Graph version semantics

`GraphifyReader.graph_version()` (in `engine/reader.py`) is what `sync` gates on and what
gets stamped into `Decision.provenance.graph_version`:

- If `graph.json` has a `built_at_commit` field (Graphify stamps this when the corpus is a
  git repo), the version is `f"{built_at_commit}:{sha256(text)[:12]}"` — the commit with a
  12-character hex content-hash suffix always folded in, computed at load time.
- If `built_at_commit` is absent or falsy, it falls back to `f"content:{sha256(text)[:12]}"`
  — the same 12-character hash, prefixed `content:` instead of a commit.

The content hash is folded into *both* forms, not just the fallback: Graphify rewrites
`graph.json` without bumping `built_at_commit` whenever the working tree is dirty (e.g. an
uncommitted rename triggers a rebuild), so a bare commit would make sync report "up to date"
while serving stale anchors. Folding in the hash means any byte-level change to `graph.json`
trips the version-change gate on every rebuild, git repo or not.

Upgrade note: a store written before this change stamped `last_synced_graph_version` in the
old bare-commit format, so the first sync after upgrading always sees a differing version
string and reruns once — self-healing, and intended, not a bug.

Either form is an opaque string as far as the rest of Sidegraph is concerned — nothing
parses or compares it beyond string equality (`to_version == from_version`).

`graph.json` serialization is not byte-deterministic across rebuilds (e.g. NetworkX
node/link ordering can vary run to run with no content change), so the content-hash suffix
can occasionally change even when nothing meaningful did. That costs one harmless extra
sync pass — it self-heals on the next read, same as any other version bump.

## Domain sync and the TOC cache

`store.meta` (the local `index.db` key/value table `schema_version` and
`last_synced_graph_version` live in — see
[store format](store-format.md#committed-vs-derived); it's derived, never committed) also
carries `toc_cache`, the JSON-serialized `build_toc()` output. A usable non-empty `domains`
list selects the global sections. Otherwise the hook uses the community fallback
(`top_tier_map`). The cache is written by every
completed `sidegraph-sync` pass; by a *skipped* (graph-unchanged) `sidegraph-sync` pass too,
whenever at least one accepted domain exists and the store changed since the cache was built
(a content-only change never moves `graph_version`, so the cache would otherwise only heal on
the next real graph rebuild; the cache records the store's canonical digest for that
comparison); and
immediately by `ratify`/`sidegraph-ratify` whenever that call actually accepted or dropped >= 1
domain. There is no environment variable for it — like the retrieval budgets, it's not
something you configure, only something written and read.
See the [SessionStart map](../concepts/retrieval.md#sessionstart-toc).

**Only `Domain.communities` is ever refreshed by sync — `Domain.path_prefixes` is not.**
`sidegraph-sync` recomputes each accepted domain's `communities` field from the current graph
(using `path_prefixes` as one of the inputs to that computation, when present — see
[mind model](../concepts/mind-model.md#how-domains-relate-to-engine-communities)), but
`path_prefixes` itself is set once at authoring time (`add_domain`/`sidegraph-domains add`
`--path`, or `propose_domains`'s draft field) and never rewritten afterward by any code path.
If your `path_prefixes` stabilizer rule goes stale (a directory gets renamed, say), sync will
silently stop finding anything under it — it won't drift on its own, but it also won't heal
without a human editing it via a new authoring call (there is no CLI/MCP "update
path_prefixes" operation short of superseding the domain via `supersede_domain` — see the
[naming guide](../guides/naming-your-domains.md#recovering-from-a-mass-drop) for that same
mechanism used toward a different end).
