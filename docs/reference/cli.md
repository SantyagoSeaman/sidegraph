# CLI reference

> **Start here:** Use the section matching the command or payload you are checking. For everyday work, begin with the [documentation paths](../README.md). [Glossary](../concepts/glossary.md).

24 console scripts are registered in `pyproject.toml` (`[project.scripts]`): eighteen
commands documented on this page — fifteen in [`src/sidegraph/cli.py`](../../src/sidegraph/cli.py)
(including `sidegraph-prepare-commit-msg`, which doubles as a git hook — see
[`reference/git-bindings.md`](git-bindings.md) for its installation and mechanism) and the
guided `sidegraph-bootstrap` in
[`src/sidegraph/bootstrap/cli.py`](../../src/sidegraph/bootstrap/cli.py) and ADR export in
[`src/sidegraph/adr_cli.py`](../../src/sidegraph/adr_cli.py) and the Portal in
[`src/sidegraph/portal/`](../../src/sidegraph/portal/) — plus the MCP server
(`sidegraph-mcp`) and the five hook entry points (`sidegraph-session-start`,
`sidegraph-stop`, `sidegraph-pre-tool-use`, `sidegraph-subagent-start` and
`sidegraph-session-briefing`). Details are in the [hooks reference](hooks.md).
Commands with `--db` use the shared path precedence documented in
[`configuration.md`](configuration.md): explicit flag, `SIDEGRAPH_DIR`, deprecated
`SIDEGRAPH_DB`, an existing `.sidegraph/`, then `.sidegraph`. Commands that construct a
`Store` refuse a legacy single-file `*.db` path and rebuild the derived index
on open. `sidegraph-verify` and `sidegraph-doctor` instead inspect a canonical store directory
directly; `sidegraph-stats` and `sidegraph-blame` read an existing `index.db` without opening
the store. A legacy single-file store is refused by every command that opens the store.

Health, visualization, export, and stats commands refuse a missing store instead of creating
an empty one. Mutating commands warn before the shared resolver would create a new default
store. Commands with `--graph` default to `$SIDEGRAPH_GRAPH` or
`graphify-out/graph.json`; the individual sections state whether a missing graph is an error.

**Graph path resolution.** One rule holds for `sidegraph-init`, `-ratify`, `-sync`, `-import`,
`-domains bootstrap`, `-doctor` and `-stats`. When you do not pass `--graph`, a relative
default or `$SIDEGRAPH_GRAPH` value (an empty value counts as unset) resolves against the
**store's project**, the store path's parent, so `--db A/.sidegraph` run from project B reads
A's graph, never B's. A `--graph` you type resolves against the directory you typed it in,
and an absolute path is used as given. When the default was used and the store's project has
no graph but the same relative path exists beside your shell (a store copied elsewhere and
synced against the real checkout), the command prints one stderr hint naming
`--graph <that path>` (`sidegraph-ratify` prints it only when it reads the graph, that is, on
a domain accept); when both exist and are different files, it says which one it used. The
hint is given only for a graph that is missing, never for one that exists but cannot be read
(permission denied): `-sync`, `-import` and `-domains bootstrap` then stop with `graph not
readable (<path>)`, while `-init`, `-ratify`, `-doctor` and `-stats` carry on without it. A
store in a nested directory (`SIDEGRAPH_DIR=.config/sidegraph`) has `.config` as its project,
so pair it with an absolute `SIDEGRAPH_GRAPH` or `--graph` (the MCP server needs the absolute `SIDEGRAPH_GRAPH`). The MCP server's `sync_anchors` and lazy sync follow the same default rule (see [`configuration.md`](configuration.md#path-resolution-semantics)). `sidegraph-bootstrap` resolves
both `--db` and `--graph` against its own `--root` instead.

## Exit codes and streams

One convention holds for every command on this page except `sidegraph-bootstrap`,
`sidegraph-portal` (each documented below) and the hook entry points, whose output contracts are in [`reference/hooks.md`](hooks.md):

| Exit | Meaning | Stream |
|---|---|---|
| `0` | success, a no-op included | the result on stdout |
| `1` | an operational error or a refusal: no store, a store or graph that cannot be read, an out-of-range flag value, an I/O error, a busy store, a run that stopped | the message on stderr; stdout carries at most a partial report: a stopped `compact` or `migrate` run, the ids `ratify` processed, `export-adr`'s planned changes, or, under `--json`, one JSON object with an `error` key |
| `2` | findings: `sidegraph-verify` violations, `sidegraph-doctor` violations (and its findings under `--check`), `sidegraph-sync --check` attention findings; also argparse usage errors (an unknown flag, a missing argument, an invalid choice, a value of the wrong type such as a non-integer `--window`), whose usage text goes to stderr | the findings on stdout, as the report |

For commands following this convention, a script can treat `2` as "the memory has something
to look at" and `1` as "the command did not do its job". Two commands keep a wider meaning:
`sidegraph-export-adr` exits `2` when its plan holds conflicts (no write is applied, the
conflicts are reported), and `sidegraph-bootstrap` uses `2` for a resumable, incomplete run
(its exit codes are listed in its own section). The human-readable error or refusal message
is always on stderr for commands following this convention.
Under `--json`, every command that takes the flag prints exactly one JSON object on stdout on
exit `0`, `1` and `2`; the exception is an argparse usage error, which exits `2` with stdout
empty. A script branches on the exit code first, then reads the object. On exit `1` the
object always carries an `error` key holding the same message as stderr, plus whichever of
the command's usual keys it can honestly fill (each command's `--json` row says which).
`error` does not by itself mean exit `1`: `sidegraph-export-adr`'s exit-`2` conflict report
carries it too.

## Running the CLIs beside the plugin

A plugin skill that runs a `sidegraph-*` command runs it at the version of the session's
plugin, and never the copy on `PATH`: a persistent `uv tool install` is frozen at the version it
was installed at and can lack commands or flags the plugin's skills use. There are two cases.

- **In a plugin session** the skills write every command with the same runner the plugin's MCP
  server and hooks use: `uvx --from sidegraph==X.Y.Z --python 3.13 <command>`, with `X.Y.Z` the
  plugin's version. A skill therefore cannot raise the store's minimum version above the one its
  own session's hooks accept. The same line serves every host, and in a terminal of your own.
- **In a Sidegraph checkout** (the plugin folder's `../..` holds a `pyproject.toml` named
  `sidegraph`) the plugin is the development manifest, which runs the checkout. Run
  `uv run --project <checkout> --package sidegraph --frozen --no-active <command>` instead.
  Each skill carries one sentence that tells the agent to replace the runner this way.

Installing the CLI beside the plugin is optional
([the CLI on your PATH](../getting-started/installation.md#option-a--the-cli-on-your-path)).
Whoever installs it must update it after every release with `uv tool upgrade sidegraph`,
and SessionStart says when a `sidegraph-*` on `PATH` differs from the session's version
(`path-skew`, see [troubleshooting](../guides/troubleshooting.md#path-skew)).

Commands on the documentation pages are shown by name. Without a CLI install, run them as
`uvx --from sidegraph --python 3.13 <command>` (the latest release; to pin a version, see
[pinned releases](../getting-started/installation.md#mutable-development-references)), for example `uvx --from sidegraph --python 3.13 sidegraph-doctor`.

## `sidegraph-bootstrap`

```
sidegraph-bootstrap [--root PATH] [--db PATH] [--graph PATH] [--profile NAME]
                    [--docs PATH ...] [--include FILE ...]
                    [--host {claude-code,codex}] [--codex-config PATH]
                    [--candidate KEY] [--task PATH] [--report PATH] [--resume]
```

Guided, preview-first onboarding for existing ADR/spec rationale. Bootstrap auto-detects or
accepts one of the seven registered profiles (`generic-adr`, `superpowers`, `genkovich-sdd`,
`spec-kit`, `bmad`, `openspec` and `madr`; the first six are auto-detected, and `madr`, which
reads like `generic-adr` and differs only in its ADR export template, is selected only by naming
it), scans inside one repository root, produces a redacted
immutable plan, reviews candidates, writes only after literal confirmation, reopens and
verifies the store, checks the selected host, and calls production task-context retrieval
for proof. See the
[Bootstrap guide](../getting-started/bootstrap.md) for the exact profile globs, scan
exclusions, review/state table, host matrix, and recovery semantics.

| Flag | Default | Meaning |
|---|---|---|
| `--root` | `.` | repository root and confinement boundary |
| `--db` | shared store-path resolution | canonical Sidegraph store directory |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json` | read-only Graphify input; missing permits preview but stops before review |
| `--profile` | auto-detect | one supported profile; required when detection is empty or ambiguous |
| `--docs` | profile globs only | additional in-repository document or directory; repeatable |
| `--include` | none | explicitly include one text file otherwise excluded by directory/size policy; repeatable |
| `--host` | `claude-code` | host integration to inspect |
| `--codex-config` | `.codex/config.toml` | alternate Codex MCP config path |
| `--candidate` | all candidates | review only the displayed candidate key |
| `--task` | deterministic proof selection | additional repository path for production retrieval proof |
| `--report` | none | after a confirmed apply (including the all-unanchored diagnostic), write an aggregate, source-content-free Markdown report; never uploaded. The pre-apply diagnostics (no candidates, every candidate skipped in review, a changed plan with no writes) write none. The destination must not be, or be hard-linked to, the graph, any host config file the check reads (both hosts', whichever `--host` is set, including the user-level Claude Code settings and Codex config) or a scanned source, and must not lie inside the store; the report replaces the file rather than truncating it in place |
| `--resume` | off | marker only, for the resume command a failed run prints — it changes no behavior. The scan/review/reconcile flow is idempotent, so reissuing the same command without it behaves identically |

Output keeps `STORE`, `ANCHORS`, `INTEGRATION`, and `PROOF` independent. Claude Code can
complete the full v1 flow. Codex verifies MCP, SessionStart, and Stop but reports Read/Grep
PreToolUse as unsupported; a green supported subset plus store, anchor, and proof completion
is `best-effort` and exits `0`, but is never labeled fully supported. A missing supported
check exits `2`. An enabled Sidegraph plugin satisfies the host check when the manual
registration files are not complete; see
[Completion, recovery, and hosts](../getting-started/bootstrap.md#completion-recovery-and-hosts).

**Exit codes:** `0` for complete activation, Codex best-effort completion, or a safe
no-write diagnostic; `1` for usage or operational failure, unreachable once anything has been
durably written (a post-write I/O failure is at worst `2`, never `1`); `2` for actionable
`incomplete` or `partial-recoverable` activation. The 10–15 minute path is an unmeasured
launch target, not a measured CLI guarantee.

macOS or Linux:

```bash
export GRAPHIFY_NO_AUTO_REFRESH=1        # macOS, Linux: keeps Graphify off your agent skills
graphify update .
sidegraph-bootstrap --profile generic-adr --host claude-code --report bootstrap-report.md
sidegraph-bootstrap --resume --profile generic-adr --host claude-code
```

Windows PowerShell:

```powershell
$env:GRAPHIFY_NO_AUTO_REFRESH = "1"
graphify update .
sidegraph-bootstrap --profile generic-adr --host claude-code --report bootstrap-report.md
sidegraph-bootstrap --resume --profile generic-adr --host claude-code
```

## `sidegraph-init`

```
sidegraph-init [--db PATH] [--graph PATH] [--no-settings | --ratify-policy VALUE]
                [--hooks | --no-hooks | --remove-hooks] [--no-search-ignore]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` if set, else existing `.sidegraph/` if present, else `.sidegraph` | store directory to create — the recommended in-repo location; `$SIDEGRAPH_DB` is honored for back-compat (deprecated). A legacy `*.db` file path is refused |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`, in the store's project | `graph.json` path to check for (read-only; never created) |
| `--no-settings` | off | skip the `.claude/settings.json` step described below entirely: no prompt, no write, just the line a person would need to set it up by hand |
| `--ratify-policy` | unset | `manual`, `auto-low-risk`, or `auto-all`: write this value into `.claude/settings.json` with no prompt (still never overwrites an existing value there); for a scripted, non-interactive setup that wants an explicit answer instead of the interactive question below. Mutually exclusive with `--no-settings` |
| `--hooks` | off | install or refresh the graph refresh git hook (step 4) with no question: for a scripted setup, or after the person agreed in chat. Clears an earlier decline. Mutually exclusive with `--no-hooks` and `--remove-hooks` |
| `--no-hooks` | off | install no hook and record the choice (`git config --local sidegraph.graphRefresh false`), so the session-start reminder stops. Mutually exclusive with `--hooks` and `--remove-hooks` |
| `--remove-hooks` | off | remove Sidegraph's block from `post-commit`, `post-merge` and `post-checkout` (each foreign hook ends byte-identical to its state before install, and a file Sidegraph created is deleted), delete the helper and its lock files, clear the recorded choice, print what changed, and **exit without running the rest of init** (`0`, or `1` when a file cannot be removed or a hook was left untouched: a hook with damaged markers, or a symlinked hook, which counts even if it never held a block, because Sidegraph does not follow it to look): it creates no `.sidegraph/` and asks no settings question. Mutually exclusive with `--hooks` and `--no-hooks` |
| `--no-search-ignore` | off | do not add the store to the project-root `.ignore` (step 3): recursive `rg` and editor search would then return raw store files. See [the root `.ignore`](store-format.md#searching-the-repository-the-root-ignore) |

Bootstraps a target repo for Sidegraph. Run it once, in the repo you want memory over (not
the Sidegraph checkout):

1. Creates the store's directory (the canonical `decisions/`/`facts/`/`domains/`/`entities/`/
   `bindings/` layout, a committed `format` marker, a committed
   `stamping_live_since` file, and a store-written `.sidegraph/.gitignore` ignoring the derived
   `index.db` and its SQLite sidecars) at `--db`. A fresh store is **format 2** (marker
   `sidegraph-store 2.0.0`, `requires-sidegraph >= 0.24.0` from 0.24.0 on (`0.17.0` before;
   see [mixed versions](stability.md#mixed-versions)), `shards 64`); the shard files
   themselves appear when [`sidegraph-compact`](#sidegraph-compact) first folds records into
   them. The store is created through `Store(...)`, the same call every other entry point
   makes, so the step is inherently idempotent. A new store prints `created store: <path>`. A
   scaffold with a `format` marker but no record yet prints `empty store: <path> exists;
   complete setup using the guidance below.` If the directory already holds records, it prints
   `already initialized: <path> exists.` instead of creating a store there. A legacy
   single-file store (a `decisions.db` inside the directory, or a legacy `*.db` file path) is
   refused at once, without that message: init prints `store not writable` with the 0.23.x
   instruction and exits 1, and so does a path with an interrupted 0.23.x migration and a store
   path that leaves its repository through a link (`store not writable (<path>): leaves its
   repository through a link to <target>: <path>. Sidegraph does not follow it.`).
2. Checks whether `--graph` exists. Prints `found graph: <path>` if so, or `missing graph:
   <path> — run \`graphify update .\` with the environment variable \`GRAPHIFY_NO_AUTO_REFRESH=1\` set, then \`sidegraph-sync\`, to anchor decisions to code
   (optional; Sidegraph works without it).` if not. The graph is optional at init time —
   `sidegraph-init` typically runs before the first `graphify update .`.
3. Adds the store to the project-root `.ignore`, so recursive search skips it (unless
   `--no-search-ignore`). The root is the repository of the shell's directory, not the store's
   own; a store outside it gets no file. Prints one line: `wrote .ignore: .sidegraph/
   (recursive search skips the store)` for a new file, `added .sidegraph/ to .ignore` when it
   appended to an existing one, `.ignore already names .sidegraph/. Left unchanged.`,
   `left .ignore untouched (<reason>); to keep recursive search out of the store, add the line
   .sidegraph/ yourself.` for a file it will not touch, `store is outside the project; no
   .ignore written.`, or `skipped .ignore (--no-search-ignore).`. A problem here never fails
   init. The existing bytes of a `.ignore` stay a prefix of the result. See
   [the root `.ignore`](store-format.md#searching-the-repository-the-root-ignore) for what it
   does and does not hide.
4. Settles the **graph refresh git hook**, in the store's own repository (not necessarily the
   shell's directory), printing `graph refresh hook: skipped (not a git repository)` outside
   one. The hook keeps `graphify-out/graph.json` current: it rebuilds the graph in the
   background after each commit, merge and branch switch, **in the main checkout only**
   (linked worktrees read its graph). See
   [Keeping the graph fresh: git hooks](../integrations/graphify.md#keeping-the-graph-fresh-git-hooks).
   - **Where the hook cannot rebuild the store's graph:** the helper rebuilds
     `<main checkout>/graphify-out/graph.json` and nothing else. When the store reads another
     graph (a typed `--graph`, a store in a subdirectory, a linked worktree with a graph of its
     own) or the repository has no main checkout (a bare repository with worktrees), init
     installs nothing and prints `graph refresh hook: skipped (the hook rebuilds <graph>; this
     store reads <graph>)`. A linked worktree with no graph of its own reads the main checkout's
     and is not skipped. `--no-hooks` still records the choice there.
   - **Installed already** (the helper and all three blocks are there): the blocks are
     rewritten to the current version and `graph refresh hook: installed (post-commit,
     post-merge, post-checkout)` is printed. Nothing is asked. When every hook calls the helper
     but some by hand (a hook that was refused, a `core.hooksPath` directory), only the helper
     is refreshed: `graph refresh hook: already wired (...)`. A hook calls the helper only when
     it is executable and the helper's name is on a line that does not start with `#`; a hook
     that fails either test is not wired.
   - **Declined earlier** (`sidegraph.graphRefresh` reads `false`, in the repository's or the
     global git config): `graph refresh hook: declined earlier (git config
     sidegraph.graphRefresh false); install it with \`sidegraph-init --hooks\`` (`declined in
     your global git config` for a global value). Nothing is asked or written.
   - **`core.hooksPath` set**, at any level: the helper is installed in the repository's own
     `hooks/` directory, no hook file is written (a hooks manager owns that directory), and the
     one line to add by hand to each of the three hooks is printed.
   - **In an interactive terminal,** one question, `Install it? [Y/n]`: an empty answer, `y`
     or `yes` installs, `n` or `no` records the decline, and two unrecognised answers (or an
     EOF) take the default, yes.
   - **Outside a terminal** (CI, a script, an agent-driven session): nothing is written, and
     it prints `non-interactive: no git hook installed. To keep the code graph fresh, run
     \`sidegraph-init --hooks\` (or \`--no-hooks\` to stop the reminder).` A session start
     then reminds the person once a day (the `refresh-hook-missing` check in the
     [troubleshooting guide](../guides/troubleshooting.md)).

   The block is inserted right after the hook's shebang line and never replaces anything. A
   hook that is a symlink, is not executable, has CRLF line endings, or is not a shell script
   (a Python or Node hook) is left untouched and the line to add by hand is printed; damaged
   markers (a lone marker, reversed markers, two pairs) are reported and left alone. When
   Graphify's own hook is also installed, init says that it rebuilds in linked worktrees too
   and how to remove it (`graphify hook uninstall`); it never touches it.
5. Settles `.claude/settings.json`'s `env.SIDEGRAPH_RATIFY_POLICY`
   (see [`configuration.md`](configuration.md#environment-variables)), never by writing it
   silently. The library's own default is `manual` either way; this step only decides what a
   *fresh* project's committed settings say:
   - If the file already sets the variable (to any value, including `"manual"`), nothing is
     asked or written: `<path> already sets SIDEGRAPH_RATIFY_POLICY=<value>. Left unchanged.`
     A project that chose a policy has chosen.
   - If the file exists but isn't valid JSON, isn't a JSON object, or has an `env` value that
     isn't an object (`null` included), it is left untouched on disk and the line to add by
     hand is printed instead, no prompt either, since nothing could be written regardless of
     the answer. A file that changes into one of these, or gains the variable, while init
     runs gets the same treatment.
   - When `.claude/` or `settings.json` is a symlink (live or dangling), there is no prompt
     either: it is never written through (a link appearing just before the write is refused
     too), and the line to add by hand is printed.
   - When the write itself fails (a read-only `.claude/` or repo root, or a write-protected
     `settings.json`, including when run as root), the question is still asked. After the answer (or the flag), the file
     is left as it was, and the line to add by hand is printed.
   - Otherwise, in an interactive terminal, it asks one question: lessons, gotchas, and
     standalone facts self-ratify at write time if you say yes (a bare Enter counts as yes);
     `adr`/`constraint` decisions and domains always still wait for a person. Either answer is
     written explicitly (`"auto-low-risk"` or `"manual"`), so the project's choice is
     committed and visible either way. An unrecognized answer re-asks once, then falls back to
     the default (yes).
   - Outside a terminal (CI, a script, an agent-driven session, no TTY on stdin), it asks
     nothing and writes nothing: a silent write with nobody to answer defeats the point of
     asking. It prints the one line a person can add by hand instead.
   - `--no-settings` skips the whole step (no prompt, no write) and prints its own one-line
     version of it, worded `skipped .claude/settings.json (--no-settings)`: the same
     `"env": {"SIDEGRAPH_RATIFY_POLICY": "auto-low-risk"}` suggestion for you to set.
     `--ratify-policy VALUE` sets the value with no prompt, still never overwriting an
     existing one, for a fully scripted setup that wants an explicit answer.

   When the value is written, the line after it says to restart the Claude Code session:
   the Sidegraph MCP server reads the policy from the environment it started with, so a
   server started before `sidegraph-init` keeps proposing under the old policy until the
   session restarts.

   Whatever happens above, the line after it also gives the equivalent
   `export SIDEGRAPH_RATIFY_POLICY=<value>` for a shell or CI. The plugin's MCP server
   (`sidegraph-mcp`) reads the committed value too, for hosts that do not read
   `.claude/settings.json` (Codex, Grok, Muse), and applies it only when it is stricter than
   the environment's policy (`manual` < `auto-low-risk` < `auto-all`). Where the environment
   sets none, the policy stays `manual`: a committed file never loosens a policy or turns
   auto-ratification on there. Under Claude Code the host still applies the committed value,
   and it also caps a looser value from the user's local settings or the environment. When
   init writes a policy looser than `manual`, it prints one line saying so. A settings-file
   problem never fails the store creation in step 1.
6. Prints the setup instructions: the plugin install path first (`/plugin marketplace add
   SantyagoSeaman/sidegraph` + `/plugin install sidegraph@sidegraph` — installs the MCP server
   and all four hooks automatically), then the no-plugin alternative (a single
   `claude mcp add sidegraph -s project … -- uvx --from sidegraph==X.Y.Z --python 3.13 sidegraph-mcp` command that writes a
   repo-committed `.mcp.json`), and a pointer to
   [`claude-code-setup.md`](../getting-started/claude-code-setup.md) /
   [`codex-setup.md`](../getting-started/codex-setup.md) for hook-by-hook manual wiring.
   Printed on every run, not just the first, so it's easy to re-fetch.

**Exit code:** `0` on success, including when the graph is missing (expected and non-fatal),
when re-run on an already-initialized repo (idempotent), and when the hook step is skipped.
Non-zero (`1`) if the store itself can't be created/opened (e.g. its parent directory isn't
writable, or an existing store has an incompatible format/`schema_version`) — printed as `store
not writable (<path>): <error>` — and, for the hook flags, if `--hooks` cannot write the helper
or a hook file (`graph refresh hook: could not write (<error>)`; the rest of init has run), or
`--remove-hooks` cannot remove them (`graph refresh hook: could not remove (<error>)`), or
leaves a hook untouched because it is a symlink (even one that never held a block) or its block
markers are damaged
(`graph refresh hook: removal was partial; Sidegraph's block may remain in <hooks>, left
untouched: edit them by hand`; the other hooks and the helper are still removed). The
hook question's own write failure prints the same message and leaves the exit code `0`.

**Examples:**

```bash
sidegraph-init
sidegraph-init --db .sidegraph --graph graphify-out/graph.json
sidegraph-init --hooks          # keep the graph fresh, no question
sidegraph-init --remove-hooks   # take the hook out again
```

## `sidegraph-ratify`

```
sidegraph-ratify [--db PATH] [--accept ID ...] [--drop ID ...] [--all] [--graph PATH]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated); warns on stderr if the resolved path doesn't exist yet (see above) |
| `--accept ID ...` | `[]` | ratify these ids — decisions, standalone facts, or domains, routed by lookup |
| `--drop ID ...` | `[]` | reject these ids — same routing as `--accept` |
| `--all` | off | accept every pending decision, standalone fact, and domain, except the ids given to `--drop`; a fact attached to a proposed decision rides that decision's cascade instead of being processed twice (a nested fact named in `--drop` is accepted through the cascade, its drop is ignored, exit `0`) (see the [naming guide](../guides/naming-your-domains.md#why-selective-not---all) for why this is risky after a large domain bootstrap) |
| `--graph` | `$SIDEGRAPH_GRAPH` → `graphify-out/graph.json`, in the store's project | read-only input used to resolve an accepted **domain's** membership immediately, the way the MCP `ratify` tool does. The default resolves against the STORE's project root; a path you type resolves against the shell's directory (see *Graph path resolution* at the top of this page). Missing or unreadable is fine — the accept still lands and the membership heal is scheduled for the next `sidegraph-sync` |

One gate for decisions, facts, and [domains](../concepts/mind-model.md) — see
[mind model](../concepts/mind-model.md#domain-lifecycle).

**No flags** (or `--accept`/`--drop`/`--all` all absent): lists every pending proposal
human-readably, sectioned **"Decisions:"**, **"Facts:"**, then **"Domains:"** (each printed
only when non-empty). Proposed facts supporting a proposed decision are nested with that
decision and omitted from the standalone Facts section because they ride its verdict.
Domains render as `<id>  [domain] <slug> — <title>` with `summary:`/`paths:`/
`communities:`/`from:` lines always present, plus a `parent:` line only when the domain has a
parent (`parent_id` set). `paths:`/`communities:` always render, `(none)` when empty rather
than being omitted, so an over-broad membership rule is visible at this gate. When the queue
is empty the command prints `No proposed decisions, facts, or domains pending ratification.`;
otherwise it ends with `N pending. Use --accept ID... / --drop ID... / --all.` (`N` counts
decisions, standalone facts, and domains; nested facts are represented by their decision).

**With `--accept`/`--drop`/`--all`:** prints one line per id — `accepted <id>` / `dropped
<id>` on success, `drop ignored <id>` for an id the same call's `--accept` already answered
(accepted, already accepted, or error; see below), `already accepted <id>` / `already rejected
<id>` (`already dropped` for a domain) when the record already has that verdict (a no-op that
does not fail the exit code),
`error <id>: <message>` if the id is in the opposite terminal state (`already rejected; it
cannot be accepted` / `already accepted; it cannot be dropped`, which for a decision names
`retire_decision` and supersession as the ways to close it), in another state that action
does not allow, or doesn't resolve to a decision, fact, or domain at all. Accepting or dropping a decision also
prints one `accepted/dropped (evidence of <decision-id>) <fact-id>` line for every supporting
proposed fact cascaded by that verdict. `--accept` always requires `proposed`. `--drop`
requires `proposed` for a **decision or fact** (an accepted record is memory, not something
you retire by dropping; supersede it instead) but accepts `proposed` or accepted for a
**domain** —
retiring an already-accepted domain (e.g. to resolve a [cross-branch slug
conflict](store-format.md#merge-semantics-git-resolves-it-not-the-store)) is a legitimate,
append-only-safe operation (the file stays, only its status flips to `dropped`). An id in
both lists is accepted and its drop is ignored, printed as `drop ignored <id>` (the MCP `ratify`
tool answers the same way); a failed accept stays that failure and is not turned into a drop. A
repeated id is processed once per list, and `--accept` ids are processed before `--drop` ids.
Accepting a domain also mints its paired `domain:<slug>` abstract entity;
dropping one mints nothing (an entity already minted by a prior accept is left as-is).
When an accepted domain is one of several live replacements of the same domain (a split),
the command also prints a `  split: <old> is now replaced by N live domains: ...` line under
it, naming every part and the `--drop <id>` that keeps a single replacement; it is not an error
and does not change the exit code.

**TOC refresh:** whenever at least one *domain* id was actually accepted or dropped by this
run, the `SessionStart` TOC cache is rebuilt immediately (no need to wait for the next
`sidegraph-sync`) — see
[retrieval: when the TOC goes live](../concepts/retrieval.md#when-the-toc-goes-live). A run that changes no domain leaves the cache untouched; the next completed or skipped sync
refreshes content-derived counts.

**Exit code:** `0` on success — including the no-flags listing case and the case where every
id passed to `--accept`/`--drop` succeeds. Returns `1` if the store can't be opened (e.g. an
incompatible `schema_version`, printed as `store not readable (<path>): <error>`), or if any
id passed to `--accept`/`--drop` errors (unknown, not in an eligible status for that action,
or wrong-kind). The per-id
`error <id>: ...` lines still print and the rest of the ids are still processed either way —
the exit code just lets scripts detect the failure via `$?` instead of parsing the output; the `error <id>: ...` lines go to stderr.

**Examples:**

```bash
sidegraph-ratify                              # review what's pending (decisions, facts, domains)
sidegraph-ratify --accept 01J8Z2Q... 01J8Z2R...
sidegraph-ratify --drop 01J8Z2S...
sidegraph-ratify --all                         # accept everything pending — see the caveat above for domains
sidegraph-ratify --db .sidegraph --accept 01J8Z2Q...
```

## `sidegraph-sync`

```
sidegraph-sync [--db PATH] [--graph PATH] [--force] [--json] [--check]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated); warns on stderr if the resolved path doesn't exist yet (see above) |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`, in the store's project | graph.json path |
| `--force` | off | re-run the full rebind pass even if `graph_version` matches the last sync |
| `--json` | off | print the report as one JSON object to stdout (nothing else) — same shape as the `sync_anchors` MCP tool's return value (`sync.report_as_dict`); on an operational error (exit `1`) it prints `{"error": <message>}` instead, the message also on stderr; see [CI-consumable output](#ci-consumable-output) below |
| `--check` | off | exit `2` when the report has an attention finding — for CI; see [CI-consumable output](#ci-consumable-output) below |

Re-resolves every tracked concrete entity through the rebind ladder (see
[`guides/surviving-refactors.md`](../guides/surviving-refactors.md)), re-points Tier-1
community bindings where Leiden renumbered communities, refreshes every **accepted** domain's
`communities` mapping (see
[mind model](../concepts/mind-model.md#how-domains-relate-to-engine-communities)), and
recomputes the `SessionStart` TOC cache.

**Output, in order:**

1. If the graph can't be read: `graph not readable (<path>): <error>` and stop.
2. If the store's last-synced `graph_version` already matches the current graph, `--force`
   wasn't given, and the store hasn't just been reloaded from a canonical change (`git pull`,
   merge, branch switch) that left its volatile state cold: `up to date (graph <version>)` and
   stop — the rebind pass does not run. There are two exceptions. A move left
   `moved_uncommitted`: once git `HEAD` has moved since, only those entities are re-verified
   (a *narrow* pass, reported as an ordinary `synced` line whose counts cover just them), even
   though the graph did not change. And a Tier-1 community reconcile that an earlier pass
   failed on (remembered as `pending_tier1_reconcile`): it is retried at the start of every
   sync, and when the retry repairs the record (`moved`, "tier-1 community reconcile
   retried") or fails again (`error`) the call reports that instead of skipping. A retry that
   has nothing to act on yet, because a live or degraded Tier-2 anchor of the record has no
   recorded community, is silent, leaves the key in place and does not stop the skip. Domain
   membership is not recomputed by either.
3. Otherwise: `synced <from_version or '<never>'> -> <to_version>: <counts>`, where `<counts>`
   is a `{status: count}` map (e.g. `{'unchanged': 3, 'orphaned': 1}`) or `no tracked entities`
   if the store has none yet.
4. If any Tier-1 community bindings were re-pointed (the count is per-anchor bindings, not
   distinct decisions): `re-pointed N community binding(s)`.
5. If any accepted domain's `communities` field actually changed this pass:
   `refreshed community mapping for N domain(s)`.
6. One line per entity whose outcome was `moved`, `moved_uncommitted`, `orphaned`,
   `ambiguous`, or `error`: `  <status>: <canonical_name> (<detail or 'no match'>)`.
   `unchanged`/`rebound` entities are not listed individually (only counted above) since
   nothing needs attention there. `moved_uncommitted` (dirty-tree guard) fires when the
   evidence for a move looks right on disk but isn't yet confirmed by committed git
   history at `HEAD` — nothing is rebound; commit the move (or set
   `SIDEGRAPH_TRUST_DIRTY_TREE=on`, see [`configuration.md`](configuration.md)) and
   re-sync. See [`guides/surviving-refactors.md`](../guides/surviving-refactors.md) for
   why.
7. If any decisions are now "stale" (every leaf anchor orphaned):
   `possibly stale decisions (all anchors gone — verify):` followed by one
   `  <id>  <title>` line per decision.
8. If any accepted domain recomputed to zero current communities *and* its `path_prefixes`
   matched nothing in the current graph: `possibly empty domains — re-scope or supersede:`
   followed by one `  <slug>  <title>` line per domain. A domain is never auto-changed
   (dropped/superseded) here — it's routed to a human, same "never guess" convention as stale
   decisions.
9. If any accepted domain's `path_prefixes` recomputed to a candidate that would newly claim
   more than 20% of all current communities (a candidate that resolves to a single community is
   never capped, regardless of ratio — one community can't swallow anything else), the path
   contribution's community claim is **rejected** (files under the prefix still count as members) — but any `seed_anchors` the domain carries are
   still resolved and applied, so a domain with both an overbroad path rule and precise
   `seed_anchors` has its `communities` mapping **replaced** by the anchor-resolved set; only a
   domain whose overbroad path had no `seed_anchors` to rescue it keeps its previous
   `communities` mapping, unchanged. Either way it's reported:
   `path rule too broad — path contribution dropped (seed_anchors, if any, still applied);
   narrow path_prefixes or re-scope:` followed by one
   `  <slug>  <title>  (<matched>/<total> communities)` line per domain (`<matched>` = the
   rejected path candidate's community count, `<total>` = all current communities). This is
   unconditional — it applies to a `path_prefixes` rule regardless of whether it was
   auto-derived (`sidegraph-domains bootstrap`) or hand-authored (`sidegraph-domains add
   --path`) — see the [naming guide's guardrails](../guides/naming-your-domains.md#guardrails-against-an-over-broad-path-rule).
10. If any accepted domain's refresh itself raised (a malformed `seed_anchors` descriptor, a
    domain that vanished mid-pass, a lock-contended write): `domains that FAILED to refresh
    (fix, then re-run with --force):` followed by one `  <slug>  <title>  (<error>)` line per
    domain. Isolated per domain — one broken domain never costs any other domain its heal, and
    a failed domain keeps its previous membership whole. Domain membership is not marked
    current after such a pass, so every later pass, lazy or explicit, reports the failure
    again. It is recomputed when the graph, the domain snapshot or a domain's status changes,
    or with `--force`. Fix the underlying cause (the descriptor, the domain, or the graph),
    then re-run with `--force` to confirm it cleared. When the whole pass failed (not for a
    busy store), one line stands for every domain, `  *  every accepted domain  (<error>)`,
    and it is reported again until the graph, the snapshot or a domain's status changes.
    When another writer held the store, nothing failed: the line is `domain membership not
    refreshed: the store's writer was busy; the next sync runs it`, and `--check` does not
    count it. An invalid `.sidegraph/domain-snapshot.json` fails every accepted domain's
    refresh with `SnapshotError: …` and keeps the previous membership.
11. If any slug is held by more than one **live** (`proposed`/`accepted`) domain at once — the
    shape a cross-branch merge race leaves behind (see
    [`reference/store-format.md`](store-format.md#merge-semantics-git-resolves-it-not-the-store)):
    `slug conflicts — drop one (sidegraph-ratify --drop <loser-id>):` followed by one
    `  slug conflict: '<slug>' held by N live domains (<id>, <id>, ...) — drop one` line
    per conflicting slug. This is recomputed live by every `sidegraph-sync` pass (a single
    indexed query — see `Store.domain_slug_conflicts`, not cached anywhere), so it's always
    current, but like the findings above it is never auto-resolved.

### CI-consumable output

`--json` prints `sync.report_as_dict(report)` as one JSON object to stdout — nothing else —
the exact shape the `sync_anchors` MCP tool returns (see
[`reference/mcp-tools.md#sync_anchors`](mcp-tools.md#sync_anchors) for every key): `{"synced",
"from_version", "to_version", "counts", "repointed", "outcomes", "stale_decisions",
"empty_domains", "overbroad_domains", "slug_conflicts", "domains_refreshed",
"domain_failures", "snapshot_splits"}`. `outcomes` is already filtered to
`moved`/`moved_uncommitted`/`orphaned`/`ambiguous`/`error`
(never `unchanged`/`rebound`), same as the prose printer above. `domain_failures` is a list of
`{"slug", "title", "error"}` — one entry per domain whose refresh raised; a whole-pass
rollback instead has one `*` entry with `busy` (item 10 above).

`snapshot_splits` is a list of `{"slug", "domains"}`: a covered domain with multiple accepted
heirs. Neither holds its frozen membership until `sidegraph-domains snapshot --refresh`
names each part with `--domain`. The text report prints it after the `path rule too broad`
block, as `snapshot domains split between parts — neither part holds the frozen membership until
it is refreshed:` followed by one `  <slug> -> <parts>: sidegraph-domains snapshot --refresh
--domain <part> ...` line per split. Informational; never a finding.

`--check` exits **2** when the report has an *attention finding* — an `error` outcome, a
non-empty `stale_decisions`, a non-empty `slug_conflicts`, or a `domain_failures` entry
other than a busy `*` one
(`sync.report_has_findings`). `orphaned`/`ambiguous`/`moved_uncommitted` outcomes and `empty_domains`/
`overbroad_domains` are deliberately excluded — informational only, never fail the check on
their own (they're still listed in
`outcomes` in the JSON report for a human to triage on their own schedule, not because CI
is red). The `orphaned`/`ambiguous` exclusion is a refinement made after a live CI experiment: a legitimate rename+heal
leaves the renamed-away entity's leaf orphaned for good — an append-only store has no
retirement path — and that residue must not keep a healing PR (or the default branch after
it merges) red forever. When an orphaned/ambiguous anchor actually costs reachability (it
was a decision's only live anchor), the decision goes stale and `stale_decisions` already
fires, so the failure signal is covered there instead. `--json --check` compose —
the exit code reflects `--check`'s verdict regardless of whether `--json` was also passed.
`--check` implies `force=True` (`cli.sync_main` passes `force=args.force or args.check`), so
a `--check` run never takes the skip branch — it always runs a real pass against the current
graph, never the empty default `SyncReport(skipped=True)` shape. This matters because the
volatile-reload heal is one-shot per canonical reload: without forcing, an earlier caller
(a `SessionStart` hook, or any retrieval MCP call via `maybe_sync`) could have already
consumed that heal and discarded its report (both lazy callers wrap the call in
`suppress(Exception)`), leaving a plain `sidegraph-sync --check` gated on `graph_version`
and reporting an empty, misleadingly-clean skip. Forcing costs one full rebind pass
(measured ~4.6 ms on this repo's corpus) and closes that hole. A **plain** `sidegraph-sync`
(or `--json` without `--check`) can still legitimately report `"synced": false` when
`graph_version` already matches, no cold-reload flag is pending, no orphan written while no graph was present awaits its
rebind, no pending uncommitted move
sees a changed `HEAD`, and no remembered Tier-1 reconcile has anything to report — that skip
is fine there because nothing is asserting on the report. See
[`guides/ci-cd-maintenance.md`](../guides/ci-cd-maintenance.md) for the full GitHub Actions
recipe (anchor-health required check).

**Exit code:** `0` on success, including the plain (no-`--check`) "up to date" (skipped)
branch, and (with `--check`, which always runs a real pass — see above) a clean report.
Returns `1` if `graph.json` can't be read (`graph not
readable (<path>): <error>`), if the store can't be opened (`store not readable (<path>):
<error>`), or if the rebind pass itself raises an unexpected exception (`sync failed:
<error>`); under `--json` each of these also prints `{"error": <message>}` on stdout, and
`--check` does not change them. Returns `2`
with `--check` when the report has an attention finding (see above). Per-entity `error`
outcomes inside an otherwise-completed sync report (step 6 above) do **not**, on their own,
override a clean exit *without* `--check` — that's a report finding about one entity, not a
process failure; the plain (no-`--check`) exit code stays `0` as long as the sync pass
completed and got to stamp `last_synced_graph_version` (an `error` outcome DOES count as an
attention finding under `--check`, per the paragraph above).

**Examples:**

```bash
sidegraph-sync                                 # normal post-rebuild sync
sidegraph-sync --force                         # re-run even if unchanged
sidegraph-sync --db .sidegraph --graph graphify-out/graph.json
sidegraph-sync --json --force                  # CI-consumable report
sidegraph-sync --json --check --force          # exit 2 on any attention finding
```

## `sidegraph-import`

```
sidegraph-import [--db PATH] [--graph PATH] [--kind {adr,lesson,constraint,gotcha}]
                  [--propose] [--dry-run] [--limit N] [--path PREFIX ...]
sidegraph-import --docs PATH [--docs PATH ...] [--profile NAME] [--db PATH] [--graph PATH]
                  [--kind {adr,lesson,constraint,gotcha}] [--propose] [--dry-run]
                  [--limit N] [--tag TAG ...] [--section-limit N] [--any-doc]
sidegraph-import --profile NAME [--db PATH] [--graph PATH]
                  [--kind {adr,lesson,constraint,gotcha}] [--propose] [--dry-run]
                  [--limit N] [--tag TAG ...] [--section-limit N] [--any-doc]
```

Two independent importers behind one command, switched by `--docs` and/or `--profile`:

- **Default mode** bootstraps decisions from Graphify **rationale nodes** — reasoning already
  recorded in your sources, extracted with zero LLM setup from code docstrings/comments (the
  AST pass) or, after a semantic pass, from ADR/SAD prose. See
  [`guides/semantic-docs.md`](../guides/semantic-docs.md) for the full walkthrough and the
  underlying `import_rationales` (`src/sidegraph/importer.py`).
- **`--docs` mode** parses decision-shaped markdown files directly — the parser itself is
  deterministic and LLM-free — and turns each into one or more anchored decisions
  (split-capable profiles add per-heading children). The command as a
  whole still requires a current, readable graph: every anchor is resolved against it, and a
  document with nothing anchorable at all is skipped rather than imported (see below). Run
  `graphify update .` right before a `--docs` import so newly-added documents can actually
  anchor. See [Importing decision-shaped markdown](#importing-decision-shaped-markdown---docs)
  below and the underlying `doc_import.import_docs` (`src/sidegraph/doc_import.py`).

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated); warns on stderr if the resolved path doesn't exist yet (see above) |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`, in the store's project | graph.json path |
| `--kind` | `adr` (rationale mode); auto per document (`--docs` mode — see below) | one of `adr`/`lesson`/`constraint`/`gotcha`; passed explicitly, pins every decision imported this run to that kind |
| `--propose` | off | write as `proposed` (ratify gate) instead of `accepted` by default; a `--docs`-mode document whose own status reads as draft/pending review lands `proposed` regardless (see below); under a non-`manual` `SIDEGRAPH_RATIFY_POLICY` an eligible `--propose` write is auto-ratified at write time (see [configuration](configuration.md)) |
| `--dry-run` | off | list candidates without writing canonical records; store open may still rebuild `index.db` |
| `--limit N` | unlimited | cap the number processed (rationale nodes after `--path` filtering, or markdown files in `--docs` mode); must be `>= 0` |
| `--path PREFIX` | none | only import rationales whose `file_path` is under directory `PREFIX`, or is that exact file (repeatable); **rationale mode only** — combining with `--docs` is a hard error |
| `--docs PATH` | none | switch to markdown-import mode: `PATH` is a file or a directory (recursed for `*.md`); repeatable. Bare (no `PATH`) imports the active profile's ingest globs — `generic-adr`'s by default, or the profile named by `--profile` — see below |
| `--profile NAME` | `generic-adr` | flow-profile selecting the reader dialect and default ingest globs; also switches to `--docs` mode on its own (repeatable is N/A — a single name); **`--docs` mode only** — see below |
| `--tag TAG` | none | tag every imported/superseded decision with a durable `tag:<slug>` entity; redact before slugifying and deduplicate slugs (repeatable); **`--docs` mode only** |
| `--section-limit N` | `2000` | per-field char cap for `context`/`choice`/`rejected`/`consequences`, applied after redaction at a word boundary (never mid-word); must be `>= 200`; **`--docs` mode only** |
| `--any-doc` | off | import every enumerated `*.md` file regardless of the active profile's `ingest_globs`; **`--docs` mode only** — see the scope filter below |

When a `--tag` value contains a matched secret, both real and dry runs print
`redacted N secret(s) from tag values`. The count covers every raw operator tag once
per batch, including duplicates, even if no documents are imported. Empty tags and tags
whose slug is exactly `redacted` are omitted; partial safe slugs remain. The library's
`DocImportReport.tag_redactions` exposes this count, separate from document text redaction.

**The profile's globs filter explicit `--docs` paths too.** By default a file that matches
none of the active profile's `ingest_globs` is skipped without being parsed and counted as
`outside-profile` in the summary line — including a file you named explicitly. That is easy to
mistake for "nothing here is decision-shaped":

```console
$ sidegraph-import --docs design/0002-some-adr.md --dry-run

would import 0 decision(s), supersede 0 (skipped: 0 existing, 0 unanchorable,
0 not-decision-shaped, 0 unparseable, 0 superseded-frontmatter, 1 outside-profile)
```

A non-zero `outside-profile` count means the filter fired, not that the documents are
unusable. Either name a profile whose globs cover the path (`--profile`, table above), or pass
`--any-doc` to lift the check for the run:

```console
$ sidegraph-import --docs design/0002-some-adr.md --dry-run --any-doc
design/0002-some-adr.md: [imported] 2. Use a content hash as the parser cache key
```

**`--docs` mode's auto `--kind`:** when `--kind` is omitted, each document is classified individually — a doc whose qualifying sections include "Root cause" lands `kind=lesson` (a root-cause doc IS a lesson); every other document lands `kind=adr`. Passing `--kind` explicitly (including `--kind adr`) always overrides this for every document in the run, same as before this behavior existed.

### What gets written (rationale mode)

One `Decision` per rationale node, `kind`/`status` as above:

- **`title`** — the rationale text's first line, redacted, capped at 120 characters.
- **`choice`** — the full rationale text verbatim (redacted) — it *is* the recorded reasoning,
  not a re-summarization.
- **`context`** — `"imported from <file_path> (<node_id>)"`, or `"imported from <node_id>"`
  when the rationale has no `file_path` (cross-cutting rationale with no source file).
- **`provenance`** — `source="import"`, `author="sidegraph-import"`, `ref` = the rationale's
  `file_path` (or its `node_id` when there is no `file_path`), `graph_version` stamped from
  the current graph.

**Anchors:** up to 3 of the rationale node's `rationale_for`/`references` targets, each
independently confirmed `resolved` against the graph (never guess — ambiguous or unresolved
targets are skipped, not orphan-bound). Falls back to the rationale's own source-file node
only when zero targets resolved. A rationale with nothing anchorable at all (no resolvable
target and no resolvable file node) is skipped entirely and counted as unanchorable — no
`Decision` is written for it.

### Idempotency (rationale mode)

Re-running rationale import skips a rationale already held by a non-superseded `import`
decision through either key:

- the same canonicalized `title` and the same `provenance.ref`; or
- the same origin ref and exact `context` preserving its file and node identity after
  redaction, with compatible observed labels after whitespace normalization and engine-cut
  comparison.

The second key recognises compatible labels cut differently by the tested Graphify versions.
The existing title key remains in effect. A rationale matching neither key imports as a new
decision; rationale import does not automatically supersede earlier decisions. These are
comparisons of the labels available in the graph and store, rather than complete source text.

The origin ref uses the rationale's file, or its node id if it has no file. Identical rationale
text in two different files remains two distinct memories and both can import.

### Output (rationale mode)

**Real run:** `imported N decision(s) (skipped: X existing, Y unanchorable)`. Under a
non-`manual` `SIDEGRAPH_RATIFY_POLICY`: `imported N decision(s), auto-ratified K (skipped: X
existing, Y unanchorable)`, and each failed auto-ratify attempt prints `auto-ratify failure:
<id>: <reason>` on stderr. A `--dry-run` never auto-ratifies. Under a non-`manual` policy its
summary says how many records would be eligible (`would auto-ratify M`), and each eligible item
is marked `[auto]`.

**`--dry-run`:** one line per candidate — `<file_path or node_id>: <title>` — followed by a
blank line, `would import N decision(s)[, would auto-ratify M] (skipped: X existing, Y
unanchorable, Z filtered)` (the bracketed segment only under a non-`manual` policy), and a
per-file breakdown (`  <file_path or '<unknown>'>: <count>`, sorted by path). No record is
written, though opening a store that does not exist yet still creates its own files (`format`,
`.gitignore`, `stamping_live_since`, `index.db` and its 0-byte `index.db-journal`); counts reflect
exactly what a real run would
do.

**Exit code:** `0` on success, including an empty import (nothing new to import) and every
`--dry-run` invocation. Returns `1` before touching the graph or store if `--limit` is
negative (`--limit must be >= 0 (got N)`); returns `1` if `graph.json` can't be read (`graph
not readable (<path>): <error>`) or the store can't be opened (`store not readable (<path>):
<error>`).

**Examples (rationale mode):**

```bash
sidegraph-import --dry-run                              # see volume before writing anything
sidegraph-import --path src/execution/ --limit 50        # filtered import on a large repo
sidegraph-import --propose                               # land as proposed, ratify later
sidegraph-import --kind lesson --db .sidegraph
```

### Importing decision-shaped markdown (`--docs`)

`sidegraph-import --docs <path> [--docs <path> ...]` switches to the second importer
(`doc_import.import_docs`): a deterministic parser (no LLM, no API key) that recognizes
decision-shaped markdown and turns each qualifying document into one or more anchored
decisions (split-capable profiles add per-heading children). The
parsing itself never touches the graph, but the command still requires one — a `GraphifyReader`
is constructed up front, so a missing/unreadable `graph.json` fails the whole run, not just
anchor resolution — and every mention is resolved against whatever graph it reads, so a stale
graph (new docs added since the last build) silently skips those new docs as unanchorable.
**Run `graphify update .` right before a `--docs` import.** `--path` (the rationale-mode
graph-prefix filter) has no meaning against markdown files and is a hard error if combined
with `--docs`.

**`--profile NAME`** selects a *flow-profile* — the per-flow reader dialect (which heading
vocabulary maps onto a decision's context/choice/rejected/consequences) plus its default
ingest globs. Seven profiles ship: `madr` reads the same ADR dialect and globs as `generic-adr` (it differs only in the
ADR export template, see [`sidegraph-export-adr`](#sidegraph-export-adr)), and the other six are described
here. `generic-adr` (the default) reads ADR/Nygard-style docs and
is intentionally conservative. `superpowers` reads a superpowers spec's free-form `Goal`/
`Architecture`/`Approaches considered`/`Risks` sections and is scoped to
`docs/superpowers/specs/*.md`. `genkovich-sdd` reads a genkovich/sdd feature's `adr/*.md` and
`sad.md` (its `spec.md` is a requirements document and is deliberately not ingested) and is
scoped to `docs/features/*/adr/*.md` and `docs/features/*/sad.md`. `spec-kit` reads a
spec-kit feature's `plan.md` (its `spec.md` is likewise excluded) and is scoped to
`specs/*/plan.md`. `bmad` reads a BMAD architecture run's `ARCHITECTURE-SPINE.md` (its PRD
is a requirements document — excluded like the two `spec.md`s — and the run's `.memlog.md`,
a flat headingless log where BMAD keeps rationale, is deliberately not ingested either) and
is scoped to `_bmad-output/planning-artifacts/architecture/*/ARCHITECTURE-SPINE.md`.
`openspec` reads an OpenSpec change's `proposal.md` (`## Why`/`## What Changes`/`## Impact`)
and `design.md` (`## Context`/`## Decisions`/`## Risks / Trade-offs`) — both live and
archived copies (its main capability specs and delta specs under `changes/*/specs/` are
requirements documents and are deliberately not ingested; `tasks.md` is a checklist) — and
is scoped to `openspec/changes/*/proposal.md`, `openspec/changes/*/design.md`, and their
`openspec/changes/archive/*/` counterparts. Every record parsed from the **live** (not yet
archived) tree gets an extra line appended to its `context`, flagging that it describes an
in-flight change and its task/spec claims should be verified against the code before being
trusted — archived-copy records carry no such note. When `--profile` is given with no
explicit path, the profile's ingest globs (relative to the repository root) are imported, from any directory inside the repository;
an explicit path always wins. An unknown name is a usage error (exit 1).

Bare `--docs` with no PATH is legal even without `--profile`: it imports the **active**
profile's ingest globs — `generic-adr`'s (`docs/adr/*.md`, `docs/decisions/*.md`) when
`--profile` is omitted too. A document inside the repository is keyed by its repository
path (`docs/adr/0001.md`) whatever directory the command runs from, and an absolute or a
directory-relative `--docs` path resolves to the same key, so `provenance.ref` stays
deterministic across machines and a later equivalent `--docs <path>` run dedups against it
instead of duplicating a proposed draft. A document given from outside the repository keeps
the path you passed. `--docs` paths may be given from any directory inside the repository;
the default `--db` is resolved from the current directory, so pass it when running from a
subdirectory; the default `--graph` follows the store's project. Build the graph (`graphify update .`) from the repository root:
a graph built from a subdirectory keys its files relative to that subdirectory, so
repository-path lookups miss and documents come back unanchorable.

**A symlink out of the repository is refused.** A markdown file inside the repository that is
itself a symlink whose target lies outside it is never read: it is counted (`N doc(s) refused:
a symlink pointing outside the repository`) with or without `--any-doc`. A symlinked
directory inside the repository that points inside it imports under the path you named
(`docs/adr -> ../design/adr` keys `docs/adr/0001.md`, so the profile glob and the file-node
lookup see that path); one that points outside the repository is refused the same way.
Profile discovery refuses a hit that resolves outside the repository likewise, for example one
reached through a symlinked directory (`docs/decisions -> ../../outside`). A symlink to a file
inside the repository stays legal and is keyed by the link path.

**Two names, one file, two records.** The key is the path you import, so the same document
imported through two in-repo paths (its real path and, through the symlink above,
`docs/adr/0001.md`) creates two records. Import through one path consistently.

**A re-import repairs a record with no anchors.** A document whose content matches an existing
record is normally skipped without touching the graph. If that record has no anchor other than `tag:`
bindings (the remains of a run that stopped between writing it and binding it), the re-import binds it
now and reports `N existing record(s) had their anchors repaired`; a dry run reports nothing
of it.

**Outside a git work tree the current directory is the root.** Inside a git work tree the
repository root comes from git and any directory works. Without one, the current directory
stands in for the root, so running from a subdirectory can make every anchor miss, yielding
a silent-looking `0 imported, N unanchorable`. When the root came from that fallback *and* at
least half of anchor-attempted documents come back unanchorable, the command warns:

```
warning: N doc(s) unanchorable — not inside a git work tree, so doc paths resolve against the current directory; if this is not the project root, run sidegraph-import from there.
```

**What qualifies as decision-shaped:** an H1 title (or a profile's path-built title, below), plus either a known decision-section
heading (ADR-style: Context/Decision(s)/Status/Consequences/Rejected/Alternatives/Root cause;
spec-style: Trigger/Design/Residuals/Scope notes/User decisions — matched by case-insensitive
prefix, so a decorated real-world heading like "Design — track the observed…" still matches)
or a bold top metadata line (`**Trigger:**` or `**Status:**`). A document with
`**Status:** superseded`/`deprecated` in its frontmatter is skipped, not imported as live
history. A file that doesn't qualify is counted `skipped_not_decision`, not treated as an
error. A profile with a `title_pattern` (`openspec`) builds the title from the document's path
when it has no H1, and parsing then proceeds as if that title were the H1; for other profiles the
H1 is required.

**Mapping:** `title` = the H1, or that path-built title (plain 120-char slice); `context` = the Context/Trigger section
(or the bold `**Trigger:**` line when no such section exists); `choice` = the Decision/Design
section, or the first paragraph after the H1 when neither exists; `rejected` = the
Rejected/Alternatives/Considered-alternatives section, falling back to bold pseudo-heading
prose (e.g. a bare `**Rejected — ...**` paragraph or a `- **Rejected (antipattern) — ...**`
list item) when no real heading exists — `None` when neither is found; `consequences` = the
Consequences section, with the same bold pseudo-heading fallback — `None` when absent. Every
field is redacted before use, same as every other write path, then capped at `--section-limit`
chars (default 2000; `title` is exempt) at a word boundary — a cut field ends with
`" …[truncated]"` so a downstream reader always knows it was cut, never a silent mid-word
amputation. Table cells are not parsed as a source for any field (deferred).

**Status-derived `proposed`:** when the doc's own extracted status (YAML frontmatter
`status:` or a bold `**Status:**` line) reads as draft/proposed/pending/under-review-like
(case-insensitive substring match), the imported decision lands `proposed` **regardless of
`--propose`** — an explicit accepted/approved status, or an absent/unrecognized one, follows
the normal `--propose`-controlled default. The real-run/`--dry-run` report lines say how many
landed `proposed` for this reason specifically (e.g. `N landed proposed (source status:
draft/proposed/pending/under review)`), printed only when `N > 0`.

**Status-derived `rejected`:** when that same extracted status reads as *turned down* — a
word-boundary `reject`/`rejected`, with parenthesised asides stripped and negations
excluded, so `Rejected in favour of ADR-9999` matches while `Accepted (rejected
alternative: gRPC)` and `rejection criteria defined` do not. A negation is `not`, `never`, a
word ending `n't`, or an `un` prefix. The first three count when they stand within the three
words before `rejected` in the same clause, so `should not be rejected` and `isn't rejected`
are not turned down, while `not reviewed, rejected` and `was rejected, not accepted` are. A
clause ends at `,` `;` `.` `:`, a pipe, a slash, an em or en dash, or a spaced hyphen or `->`,
so `Not accepted — rejected` and `Won't do / rejected` are turned down. A conjunction does not
end a clause: `Not adopted and rejected` reads as negated. The decision lands
`rejected`, **regardless of `--propose`**. It is deliberately not `proposed`: a document
the team refused must not enter the human ratification queue as if it were awaiting
review. It is not skipped either — a rejected proposal, with its reasons, is exactly the
"tried before, abandoned because…" the store exists to keep. The report line is `N landed
rejected (source status: rejected)`. A status that reads as *both* (`proposed, then
rejected`) is terminal, and terminal wins; `superseded`/`deprecated` still skips the doc
entirely, as before.

If a document is re-imported after its status flips to rejected, the adopted record is
**superseded by a rejected successor** rather than edited in place — `accepted → rejected`
is not a legal status transition, and the store's rule is "reversal = `valid_to` on the old
record plus a new one with `supersedes`". Both records stay at the same `ref`, so the run
after that is a clean `skipped_existing`.

**Anchors:** backtick-quoted mentions in the document — a path-like mention (contains `/` or
ends with a known source extension) resolves via the file's own node; an identifier-like
mention (CamelCase/snake_case, >= 4 chars) resolves via the normal entity resolver; ambiguous
or unresolved mentions are skipped, never guessed. Frequency-ranked, capped at 3 resolved
mention-anchors, **plus** the source document's own file node when the graph has one — so a
decision surfaces whenever someone works on the doc it came from, even with zero code
mentions.

**Idempotency:** keyed on `provenance.source == "doc-import"` + `provenance.ref` (the doc
path), comparing `title`/`context`/`choice`/`rejected`/`consequences` against every record at
that ref that is `accepted`, `proposed` **or** `rejected`. An unchanged re-import is skipped
(`skipped_existing`) — including a rejected one, which before this was invisible to the
comparison and so re-imported as a brand-new record on every single run; an edited doc (parsed content changed — including a `consequences`-only
change, or the SAME file re-parsed under a different `--section-limit`) is handled by the
state of the stored record:

- **accepted:** the edit supersedes it, keeping its history retrievable. With `--propose` (or the
  status-derived override above) the new record lands as a proposal and the accepted one closes
  at ratification time instead of immediately. If another proposal already supersedes the accepted
  record (one outside the document's own ref, such as an agent's), the document is skipped with
  that proposal's id in the report (`skipped_pending_proposal`); ratify or drop it, then re-run.
- **proposed:** a proposal is never superseded. An edit drops the stale proposal and writes a
  fresh record with no link to it; a document flipped to `rejected` while its record is still
  proposed is skipped and reported, and the proposal is left for you to drop or ratify.
- **rejected:** a rejected record is not a predecessor either. An un-rejected document is written
  as a fresh record with no `supersedes` link; when the edited document names no anchor of its
  own, the new record inherits the rejected one's bindings.

**A status-only change is not an edit.** The comparison above reads content only, and the
document's status is not part of it. The importer reads a status from two places only: a YAML
frontmatter `status:` key, or a bold `**Status:**` line in the document's top metadata, before
its first section. A `## Status` section, a MADR `* Status:` list item and a plain `Status:`
line are not read as a status, so changing them never changes a record's status. A bold
`**Status:**` line inside a section is part of that section's text, so changing it is a content
edit. When a re-imported document changes the status the importer reads and nothing else, the
result depends on the new status:

- **Another open status** (`Proposed` → `Accepted`, `Accepted` → `Draft`, `Accepted` →
  `Approved`): the document is `skipped_existing` and the stored record keeps its status. A
  record that landed `proposed` stays in the ratification queue; ratify it in Sidegraph
  (`sidegraph-ratify`, or the `ratify` MCP tool) rather than expecting the import to promote it.
- **`superseded` or `deprecated`:** the document is skipped as history
  (`skipped_superseded_frontmatter`, see above), and the record imported earlier keeps the
  status it had: an `accepted` record stays live, a `proposed` one stays in the ratification
  queue (drop it with `sidegraph-ratify --drop`), and a `rejected` one stays rejected. To close
  an accepted record, supersede it (`supersede_decision`) if something replaces it, or retire
  it (`retire_decision`) if nothing does.
- **To or from `rejected`:** the only status change a re-import acts on, by the per-state rules
  in the list above. A flip to `rejected` supersedes an accepted record with a rejected
  successor and leaves a proposed one for you to drop or ratify; a flip away from `rejected`
  writes a fresh record.

When the content changes in the same edit, the re-import treats it as an ordinary edit, and the
new record's status comes from the document's current status and the run's flags, as for a
first import. A `superseded` or `deprecated` document is still skipped as history.

**Templates are detected and skipped, never imported as decisions.** A document TEMPLATE — a
skeleton meant to be copied and filled in — is recognized by a filename stem of `template` (as
a whole word: `template.md`, `ADR-template.md`, `_ADR-template.md`; a real doc that merely
mentions "template" in its name, e.g. `ADR-012-email-template-engine.md`, does not match), a
`type: template` frontmatter field, or a placeholder-dominated Context/Decision body. A
template is counted separately from `skipped_not_decision` and is never written as a decision,
even when it carries its own `**Status:** APPROVED`-looking line. Both the real run and
`--dry-run` print an extra line whenever `skipped_template > 0`:
`N skipped as template(s) (not decisions)`.

**A degenerate split-produced parent is suppressed, never written (E3).** When a
`split_choice`-capable profile (e.g. `openspec`, `bmad`) splits a section into per-heading
children, the PARENT record is skipped — not written at all — when its own `choice` is
either an echo of its `context` or empty even after every fallback; the children still
import on their own. Both the real run and `--dry-run` print an extra line whenever
`skipped_degenerate_parent > 0`: `N split parent(s) skipped as degenerate (echoed context
or empty choice) — children imported on their own`.

**Documents are limited to 8 MiB per file, independently of capture request budgets.**
A multi-file import may exceed 4 MiB overall and produce more than 100 records. After
path/profile/escape checks and the existing final-component no-follow check, the importer
reads at most 8 MiB plus one byte from the opened file before hashing, decoding, parsing or
redaction. Exactly 8 MiB is allowed; a larger file is skipped whole, with no prefix parsing,
partial output or raw fallback. Resource admission never silently truncates input; the
explicit post-redaction `--section-limit` summarization option remains unchanged.

Real and dry runs count oversized inputs in `DocImportReport.skipped_oversized` and list
repository-relative paths in `oversized_files`. When non-zero, they print a block before
the undecodable-file block:

```text
N file(s) skipped: exceeds 8 MiB input limit:
  path/to/large-file.md
```

Operator tags and free-text import options are checked once before tag normalization or
candidate collection, in both real and dry runs: 256 KiB UTF-8 per string, depth 32,
4,096 visited nodes per item, and shared totals of 4 MiB admitted strings and 65,536 nodes.
Cycles and invalid UTF-8 strings are rejected with a static `InputLimitError`; the CLI
returns `1` before any record write. Python `parse_decision_doc`/`parse_decision_docs` callers
have the equivalent 8 MiB UTF-8 document-text limit before redaction. There is no total
import byte or output-count cap and no environment switch disabling these limits.

**A file that is not valid UTF-8 is skipped, named, and the run continues.** Every document
is decoded as `utf-8-sig` — plain UTF-8, with a leading byte-order mark stripped when one is
present. No encoding is guessed. A file whose bytes don't decode (for example, one saved in
`cp1251`) is counted `skipped_undecodable` instead of raising and aborting the whole run.
Both the real run and `--dry-run` print an extra block, after the other report lines, whenever
`skipped_undecodable > 0`:

```
N file(s) skipped: not valid UTF-8, re-save as UTF-8 to import:
  path/to/bad-file.md
```

**A file that cannot be read is skipped, named, and the run continues.** A document that
cannot be opened or read (a dangling `*.md` symlink, a directory or FIFO named `*.md`, a
permission error) is counted `skipped_unreadable` and listed in `unreadable_files` instead of raising and
aborting the whole run. Both the real run and `--dry-run` print, after the undecodable-file
block, whenever `skipped_unreadable > 0`:

```
N file(s) skipped: could not be read:
  path/to/dangling.md
```

**Real run:** `imported N decision(s), superseded M (skipped: A existing, B unanchorable,
C not-decision-shaped, D unparseable, E superseded-frontmatter, F outside-profile)`, followed
by the status-derived lines above (`N landed rejected`, `N landed proposed`) when applicable,
followed by the template-skip line
and the degenerate-parent line above when applicable, then `N doc(s) refused: a symlink
pointing outside the repository` and `N existing record(s) had their anchors repaired` when
non-zero, and the oversized-file block when applicable, with the undecodable-file and
unreadable-file blocks above last. A non-zero `F` is the profile scope filter, not a parse failure — see
the `--any-doc` note under the flag table above. Under a non-`manual`
`SIDEGRAPH_RATIFY_POLICY`: `imported N decision(s), superseded M, auto-ratified K (skipped:
…)` — only fresh `--propose` writes that land as a new `proposed` record are eligible;
status-derived and `superseded` re-imports never auto-ratify; each failed auto-ratify attempt
prints `auto-ratify failure: <id>: <reason>` on stderr. A `--dry-run` never auto-ratifies.
Under a non-`manual` policy its summary says how many records would be eligible (`would
auto-ratify M`), and each eligible item is marked `[auto]`.

**`--dry-run`:** one line per candidate — `<path>: [imported|superseded] <title>`, with any
skipped-anchor reasons indented underneath (`    anchor skipped: <name> (<reason>)`) —
followed by a blank line, `would import N decision(s), supersede M[, would auto-ratify K]
(...)` (same skip breakdown as the real-run line above; the bracketed segment only under a
non-`manual` policy), the status-derived-rejected line when applicable (`N would land rejected
(source status: rejected)`), the status-derived-proposed line when applicable (`N would land
proposed (...)`), the template-skip line and the degenerate-parent line above when
applicable, the `N doc(s) refused: a symlink pointing outside the repository` line when
non-zero (a dry run never prints the anchors-repaired line), and a per-file breakdown. The
oversized-file block prints after the per-file breakdown, then the undecodable-file block, then
the unreadable-file block above, last. They indent their lines by two spaces, so breakdown
lines printed after them would read as more skipped files. No decision or binding is written. Opening the
store may still create a fresh store's own files (`format`, `.gitignore`, `stamping_live_since`,
`index.db`, its 0-byte `index.db-journal` and the empty record directories) or rebuild the
derived index.

**Exit code:** `0` on success, including an empty run and every `--dry-run` invocation.
Returns `1` before touching the graph or store if `--profile` names an unknown profile
(`unknown flow profile '<name>' (valid: ...)`), if any explicit `--docs` path doesn't exist, if
`--docs`/`--profile` and `--path` are combined, or if `--section-limit` is `< 200`; returns `1`
if `graph.json` can't be read or the store can't be opened.

**Examples (`--docs` mode):**

```bash
sidegraph-import --docs docs/adr --dry-run                # see what would import first
sidegraph-import --docs docs/adr --docs design/            # repeatable, file or directory
sidegraph-import --docs docs/adr --propose --tag adr-backfill
sidegraph-import --docs docs/adr --section-limit 4000      # keep more of each section
sidegraph-import --profile superpowers --dry-run           # profile's own ingest globs
sidegraph-import --docs design/ --any-doc --dry-run        # ignore the profile's globs
```

## `sidegraph-domains`

```
sidegraph-domains bootstrap [--db PATH] [--graph PATH] [--min-members N] [--paths PREFIX ...]
                             [--limit N] [--dry-run]
sidegraph-domains add [--db PATH] --slug SLUG --title TITLE --summary SUMMARY
                       [--parent SLUG] [--path PREFIX ...]
sidegraph-domains snapshot [--db PATH] [--graph PATH | --build-with VERSION] [--accept-current-engine] [--refresh [--domain SLUG ...]] [--dry-run]
```

Manages [`Domain`](../concepts/data-model.md#domain--the-owned-abstraction) proposals and
frozen membership; see the [naming guide](../guides/naming-your-domains.md).

Three subcommands: `bootstrap` proposes from graph communities, `add` proposes manually,
and `snapshot` freezes accepted domains' membership. The proposal commands are two of the
[three authoring paths](../concepts/mind-model.md#domain-lifecycle); `propose_domains` is the
MCP-only path for agent proposals. Both CLI proposal commands land `status=proposed`, with
`sidegraph-ratify` as their gate, except eligible `bootstrap` candidates under
`SIDEGRAPH_RATIFY_POLICY=auto-all` (`add` never auto-ratifies).

### `sidegraph-domains bootstrap`

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated); warns on stderr if the resolved path doesn't exist yet |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`, in the store's project | graph.json path |
| `--min-members N` | `5` | minimum anchorable member count for a community to be proposed; must be `>= 1` |
| `--paths PREFIX` | none | only consider communities with >= 1 anchorable member whose `file_path` is under directory `PREFIX`, or is that exact file (repeatable) |
| `--limit N` | `100` | cap the number of *significant* communities considered, after threshold/path filtering, in deterministic community-id order; must be `>= 0`; `0` means unlimited — the full list |
| `--dry-run` | off | list candidates without writing domain records; store open may still rebuild `index.db` |

One `Domain` draft per community at or above `--min-members` (counting only anchorable
members): slug/title/summary come from the engine's community label
(curated and pending Graphify label sidecars, then the name on each node) when present, else the community's god-node name, else a
deterministic member digest. Redaction runs on the title/summary/slug regardless of origin.
**Idempotent**: a community already claimed by any non-superseded domain (proposed, accepted,
*or dropped* — see the [naming guide's caveat](../guides/naming-your-domains.md#why-selective-not---all))
is skipped, never re-proposed.

`path_prefixes` is derived only when >= 80% of a community's anchorable members share one
top-level directory, **and** that directory is neither a well-known shared/infra name (`tests`,
`src`, `lib`, `docs`, …) nor already shared (the community's own membership included) by more
than 20% of *all* communities in the graph — either guard tripping leaves `path_prefixes` empty
rather than a stabilizer that could let a later `sidegraph-sync` silently expand the domain onto
unrelated communities. See the
[naming guide's guardrails](../guides/naming-your-domains.md#guardrails-against-an-over-broad-path-rule)
for the full rationale.

**Scale-aware default `--limit` (100):** on a monorepo-scale corpus, considering every
significant community is expensive and the resulting batch is unreviewable (a real
cross-project finding: Apache Airflow has 2,578 significant communities). `--limit` defaults
to `100` — the same count limit the `list_domain_candidates` MCP tool applies (the tool also
bounds its answer by a character budget, which the CLI does not need) — capping both a real run's write and
`--dry-run`'s listing to the top 100 communities in deterministic community-id order. Pass an
explicit `--limit N` to widen it, or **`--limit 0` for the full, unbounded list** (the "all"
convention). Re-running under the same default/explicit limit only ever reaches the same
community-id-sorted window — communities past it are skipped as "already proposed" only once
you've actually widened `--limit` (or narrowed with `--min-members`/`--paths`) far enough to
reach them.

**Output, non-dry-run:** `proposed N domain(s) (skipped: X existing)`. Under
`SIDEGRAPH_RATIFY_POLICY` other than `manual`: `proposed N domain(s), auto-ratified K
(skipped: X existing)` (`N` still counts every write). A candidate with warnings adds one
`  warning (<slug>): <w>` line per warning, and each failed auto-ratify attempt prints
`auto-ratify failure: <id>: <reason>` on stderr. Two independent stderr
notes can precede the write (both computed from a read-only pre-check, before anything is
written — see below): when `--limit` (default or explicit) actually cut candidates, `note: M
significant communities found — showing only the top N (community-id order); pass --limit 0
for the full list, a higher --limit N, or narrow with --min-members/--paths`; separately, when
the number about to be proposed exceeds 50, `note: about to propose N domains — consider
--min-members/--limit and ratify selectively`.

**Output, `--dry-run`:** one line per candidate — `<community_id>: <slug> — <title>`, then
`    warning: <w>` for each of its warnings — followed
by `would propose N domain(s) (skipped: X existing, Y below threshold, Z filtered)`. No domain
record is written. The same `--limit`-truncation note as above prints on stderr when it applies; the
"ratify selectively" nag does not (dry runs are for tuning `--min-members`/`--limit` before
committing to a real run — see the
[naming guide](../guides/naming-your-domains.md#2-bootstrap-as-a-dry-run-first)).

**Before-write ordering:** both stderr notes are computed from a separate, read-only
`collect_domain_candidates` call made *before* `bootstrap_domains` writes a single record —
never printed only after the fact once thousands of records are already on disk.

**Exit code:** `0` on success, including every `--dry-run` invocation. Returns `1` before
touching the graph or store if `--min-members < 1` or `--limit < 0`; returns `1` if
`graph.json` can't be read or the store can't be opened.

### `sidegraph-domains add`

Invalid domain fields use bounded known-field/error-code diagnostics. An unresolvable
`--parent` reports the field without repeating its value. Invalid slug validation still
runs before a store is created. Other CLI filesystem diagnostics retain their existing
behavior.

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated) |
| `--slug` | required | kebab-case (`^[a-z0-9][a-z0-9-]*$`) |
| `--title` | required | short label, non-empty |
| `--summary` | required | the WHY-IT-EXISTS prose, non-empty |
| `--parent SLUG` | none | must resolve to an existing (non-superseded) domain via `find_domain_by_slug`; unresolvable → hard error |
| `--path PREFIX` | none | `path_prefixes` stabilizer/bootstrap membership rule (repeatable) |

Mirrors the `add_domain` MCP tool — always lands `status=proposed`. `--title` and `--summary`
are redacted first, like every other prose field (the slug is not). Draft shape (slug/title/
summary validity) is validated *before* any store is opened, so a bad `--slug` never creates an
empty store as a side effect. A slug collision against a *live* (proposed/accepted) domain is
reported as a skip, not a hard failure.

**Output:** `proposed 1 domain(s) (skipped: 0 existing)` followed by `<domain_id>  <slug>` on
success, then `redacted N secret(s) from the title/summary` when N > 0; `proposed 0 domain(s) (skipped: 1 existing)` on a slug collision, with the cause omitted (exit `0`
— an expected outcome, not a failure, same treatment as bootstrap's idempotency skip).

**Exit code:** `0` on success or a slug-collision skip. Returns `1` only for an unreadable
store, an unresolvable `--parent`, or an invalid draft (e.g. non-kebab-case `--slug`).

**Examples:**

```bash
sidegraph-domains bootstrap --dry-run                          # tune before committing
sidegraph-domains bootstrap --min-members 15 --paths src/execution
sidegraph-domains bootstrap --limit 0                          # "all" -- no default cap
sidegraph-domains add --slug risk-gate --title "Risk gate" \
  --summary "Pre-trade checks that block an order before it reaches the exchange." \
  --path src/risk
sidegraph-domains add --slug order-lifecycle --parent risk-gate \
  --title "Order lifecycle" --summary "State machine from submit to fill/cancel."
```

### `sidegraph-domains snapshot`

| Flag | Default | Meaning |
|---|---|---|
| `--db` | as `bootstrap` | store directory |
| `--graph` | as `bootstrap` | graph.json to take the membership from |
| `--build-with VERSION` | none | build the graph of `HEAD` with Graphify `VERSION` (`uvx`, in a temporary directory, auto-refresh off) and take the membership from it; excludes `--graph` |
| `--accept-current-engine` | off | take a first snapshot from a graph whose engine links documents to the code they mention |
| `--refresh` | off | re-freeze an existing snapshot: every accepted domain's current membership, votes included |
| `--domain SLUG` | none | with `--refresh`: re-derive this domain from its full rules (repeatable) |
| `--dry-run` | off | print the per-domain file counts it would freeze; leave committed files unchanged |

Writes `.sidegraph/domain-snapshot.json`: each accepted domain's members as the graph shows
them now, per file, and the path-less nodes (external symbols) by name (see
[store format](store-format.md#the-domain-snapshot)). Domain membership then stops following
the graph's communities. A node keeps the domains it had. A file new since the snapshot takes
the domains most of its community holds, plus those whose path prefixes cover it. A domain
accepted later gets members by its rules, in new files only.

The first run refuses a graph built by a Graphify release that links documents to the code
they mention (0.9.62 and later), whose communities have already merged documents into code:
pass `--build-with 0.9.6` to snapshot the old engine's view of `HEAD`, or
`--accept-current-engine`. With `--build-with`, the archived tree is scoped to the store's
project, including a project below the git root, so file paths match its ordinary graph.
A file not committed at `HEAD` is not in the snapshot and takes its domains by vote.
A second run needs `--refresh`.

It raises the store's minimum Sidegraph version to 0.14.0, the first that reads a snapshot,
and prints each domain's file count. `--dry-run` prints the same counts (`would freeze …`)
for the snapshot a first run, or with a snapshot a `--refresh`, would write, and changes
no committed file or requirement. It skips the engine and second-run guards, but refuses
before opening a store that needs initialization or canonical backfill. An initialized
store may still refresh its local index. Commit `.sidegraph/format` and
`.sidegraph/domain-snapshot.json` in one change; teammates restart their sessions after
pulling. After a snapshot, a rule change to a covered domain applies only after
`--refresh --domain SLUG`. A rename keeps the entries; a domain split in two holds none until
both parts are refreshed. A plain or partial `--refresh` refuses an unresolved split and
lists the `--domain` flags needed for every part. The ratify and `supersede_domain` answers, `sidegraph-sync` and
`sidegraph-doctor` say so.

## `sidegraph-compact`

```
sidegraph-compact [--db PATH] [--older-than N] [--dry-run] [--settled-days DAYS] [--any-branch]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated) |
| `--older-than N` | unlimited | **format 1 only** (refused on a format-2 store, exit `1`, the message names `--settled-days`): only compact records that have been in a terminal state for at least `N` days (uses a decision's `valid_to`; domains carry no terminal timestamp at all and are conservatively excluded — kept hot — whenever this flag is set); must be `>= 0` |
| `--dry-run` | off | list candidates without creating a segment or removing hot files; store open may still rebuild `index.db` |
| `--settled-days DAYS` | `7` | **format 2 only** (refused on a format-1 store, exit `1`, the message names `--older-than`): fold a per-record file into the shards once its current content landed on the current branch at least `DAYS` days ago; must be `>= 0`. `0` folds every tracked, committed file and is the only value accepted outside a git work tree |
| `--any-branch` | off | **format 2 only**: run on a branch other than the repository's default branch |

On a **format-2** store (`sidegraph-store 2.0.0`, records packed into `shards/`) the command is
maintenance: it moves the bodies of per-record files and archive segments into the shard files
verbatim, moves misplaced shard lines into their buckets, deletes a file or segment only when
its body is held by a shard line, and rebuilds the index. It transforms nothing and never
commits: review the changes under `.sidegraph/` and commit them in a pull request.

It also folds the committed scoped drift checks (`verifications/<id>.json`) into one file,
`verifications/packed.shard`, and drops the dead ones: a check whose decision has a check with a
higher id, or whose decision is superseded, rejected or deprecated. A check file folds when it
is tracked and unmodified against `HEAD`; the `--settled-days` clock does not apply to checks.
Outside a git work tree no check folds. The **first** run that packs or drops a check raises
`requires-sidegraph` in `.sidegraph/format` to `0.22.0` (a requirement already higher stays):
after that, 0.17 to 0.21 refuse the store, so every teammate and CI pin needs 0.22.0 or newer
first. The dry run says so ("The store would require Sidegraph >= 0.22.0"). `sidegraph-migrate`
never folds checks.

- **Branch.** It runs only on the repository's default branch (the target of `origin/HEAD`, else
  `main` or `master`); on any other branch, or on a detached `HEAD`, it refuses with exit `1`
  unless `--any-branch` is given. The same rule applies to `--dry-run`. Outside a git work tree
  there is no branch rule.
- **Settled.** A file folds only when it is tracked, unmodified against `HEAD` and settled. The
  clock is the committer time of the newest first-parent commit that added or changed the file,
  so a file changed or merged less than `--settled-days` ago stays. Outside a git work tree
  there is no clock: pass `--settled-days 0`. In a shallow clone a file last changed before the
  boundary takes the boundary commit's time, so little may fold, and the command says so.
- **Report.** It lists what was folded, moved and deleted, each identity it skipped with the
  finding that made it skip, each file or segment it kept with the reason, and the instruction
  to commit. With `--dry-run` nothing tracked is written (the shard directory included) and the
  lines read `would be folded`, `would be moved` and `would be deleted`. Both lists end with the files the
  run wrote or removed (would write or remove, in a dry run), shard files created, republished
  or unlinked included; the commit instruction follows a real run that wrote any, and a run that
  wrote nothing says `No records to fold or move.`
  After the record lines come the drift-check lines: `N drift check files packed into
  verifications/packed.shard`, `N drift check files dropped (their decision has a newer check or
  is retired)`, `N packed drift checks dropped from verifications/packed.shard (dead)` and
  `N drift check files kept`, with a reason per file (`untracked or modified`, `unselectable`,
  `invalid check`, `id differs from file name`, `not packable`, `decision missing`, `not a
  regular file`, `outside a git work tree`, or `HEAD moved` when a branch switch stopped the
  deletions); `The store now requires Sidegraph >= 0.22.0: …` after a raise; and
  `Drift checks not folded: …` when a damaged or conflicting packed line or an unreadable
  `verifications/` blocks the check fold (the record fold still runs and the exit code stays
  `0`). A packed check whose file has not
  reached the default branch is listed with a warning that `sidegraph-verify --against` reports
  it as `packed-check-without-source` until it does.
- **Exit codes.** `0` after a completed run, a no-op included. `1` when the command refuses
  before it opens the store, with a one-line message on stderr: a flag that belongs to the other format
  (`--older-than` here, `--settled-days` or `--any-branch` on format 1), a negative
  `--settled-days`, a path that holds no store (the command never creates one), a branch other
  than the default (`refused: …`), a git state it cannot read (`refused: …`), a store path that
  leaves its repository through a link (`store not readable (<path>): leaves its repository
  through a link to <target>: <path>. Sidegraph does not follow it.`; on format-1 and format-2
  alike, before the store is opened; `sidegraph-migrate` prints it as `refused: …`), or a `--dry-run`
  on a store that opening would write into (no `.gitignore`, no record yet). `1` also when a
  run stops: the report is printed on stdout with a `Stopped:` line giving the reason, for a store that
  fails an entry condition (a bad shard line, a shard conflict, an identity with no effective
  record, shard file names that differ only in case) or a `HEAD` or shard file that changed
  under the run, and for the check fold when the requirement cannot be raised (the running
  Sidegraph is older than 0.22.0; a dry run predicts this stop) or the packed file
  or `HEAD` changed under the run (`Drift checks stopped: …`). `1` as well when the store cannot be opened or written (for example a full disk) or
  another writer holds it (`the store is busy, try again`); an interrupted or busy run is safe
  to repeat. A dry run writes no tracked content: it may only refresh the derived, gitignored
  `index.db`.

On a **format-1** store the command works as described below and ends with a line advising
`sidegraph-migrate`. In both formats a path that holds no store (missing, or an empty directory
with no record) is refused with exit `1`: `sidegraph-compact` never creates a store.

Packs every **terminal**-status record — decisions `superseded`/`rejected`/`deprecated`,
domains `superseded`/`dropped` — into a new immutable
`archive/<date>-<seq>-<hash12>.jsonl` segment and removes their now-redundant hot files, in
one operation. `proposed`/`accepted` records are never touched. Explicit, human-run
maintenance: recommended periodically on the default branch; never invoked by
sync/retrieval/ratify. See
[`reference/store-format.md`](store-format.md#archive-segments-sidegraph-compact) for the
segment format and the append-only guarantee this preserves (records *move*, never disappear).

**Crash/interrupt safety:** a prior run that durably wrote its segment but was interrupted
before removing the now-redundant hot files leaves those as harmless leftover duplicates. This
run detects and removes them without writing a second, duplicate segment — counted separately
in the output as "leftover hot file(s)".

**A hot file that differs from its archived copy.** Compact keeps both copies and prints a
`DIFFERENT content` warning on stderr. When ignoring hot-only fields makes the shared content
match, the warning says those extra fields are not represented in the archive and that a newer
Sidegraph may have written them; that is an observed shape, not proof of which version wrote it.
If shared values or structures differ, the warning says to compare both copies. The record is
still counted in `compacted N record(s)`, because it is in the new segment; its hot file is not
removed. Output also reports `kept K hot file(s): their content is not fully represented in the
archive`, including on later compact runs that have no new records to archive. `sidegraph-verify`
continues to report `duplicate-ulid` while both copies remain. Upgrading alone is not promised to
reconcile an existing immutable archive entry. Back up the store, run `sidegraph-verify --db
<store-dir>`, compare both copies against known-good history, and retain both until you establish
an information-preserving reconciliation. For a fresh candidate in `--dry-run`, the warning
compares the hot file with the prospective archive payload; no second copy has been published yet.

**`--dry-run` output:** one line per candidate — `<ulid>  <kind>  <status>  <title>` — or a bare
`nothing to compact` if there is nothing eligible at all (no candidates, nothing age-filtered
out, no leftovers, and no mismatched hot files). Otherwise: `would compact N record(s) (X
decisions, Y domains); Z skipped (not terminal enough)`; if `--older-than` excluded any domains
outright (no terminal timestamp to check), an additional line reports `M domain(s) excluded:
terminal age unknown`; if a prior interrupted run left redundant hot files behind, an additional
line reports `would also remove K leftover hot file(s) already durably archived by a prior,
interrupted compact run`; and mismatches add `would keep K hot file(s): their content is not fully
represented in the archive`. Dry-run compares fresh candidates as well as archived leftovers and
writes no canonical file, archive segment or digest. `--older-than` filters fresh candidates;
already archived leftovers remain eligible for cleanup or retention regardless of their current
hot status or age. Opening the store may still initialize it
or rebuild `index.db`.

**Real-run output:** when there was nothing to do at all, a single line —
`nothing to compact` (bare), or `nothing to compact; Z skipped (not terminal enough)` and/or
`; M domain(s) excluded: terminal age unknown` appended when either applies. A positive kept
count bypasses that no-op line. Otherwise:
`compacted N record(s) into <segment_path> (X decisions, Y domains); Z skipped (not terminal
enough)` — or `compacted 0 record(s); Z skipped (not terminal enough)` when kept hot files or
leftover cleanup remain and no new segment was written — followed by an `M domain(s) excluded:
terminal age unknown` line, a `cleaned up K leftover hot file(s) from an interrupted prior
compact run` line, and/or `kept K hot file(s): their content is not fully represented in the
archive`, each only when applicable. `compacted N` counts new archive entries; `kept K` counts
distinct hot files retained after comparison.

**Exit code:** `0` on success, including a no-op run and every `--dry-run` that completes.
Returns `1` before touching the store if `--older-than` is negative (`--older-than must be >= 0
(got N)`); returns `1` if the store can't be opened (`store not readable (<path>): <error>`); and
returns `1`, `--dry-run` included, when an archive segment has a line the command cannot read
(`cannot compact (<db>): corrupt archive segment <path> at line N: <error>`). The store itself
opens over such a segment and leaves the line out, but a compaction is a mutation and does not run
over a segment it cannot fully read. Restore the segment with git or fix the line by hand.

**Examples:**

```bash
sidegraph-compact --dry-run                 # see what would move before writing anything
sidegraph-compact                            # format 1: pack every terminal record
sidegraph-compact --older-than 90             # format 1 only: terminal for 90+ days
sidegraph-compact --settled-days 14           # format 2 only: fold files settled 14+ days
```

On a format-2 store, `sidegraph-compact` folds per-record files of every status, terminal or
not, into the shards once their current content has been on the current branch for
`--settled-days` days (default 7); `--older-than` is refused there.

## `sidegraph-migrate`

```
sidegraph-migrate [--db PATH] [--shards 16|64|256] [--dry-run] [--any-branch]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated) |
| `--shards N` | `64` | number of shard files (`16`, `64` or `256`; any other value is refused by the parser, exit `2`) for a store that has none yet. A store that already holds shard files keeps the count they show |
| `--dry-run` | off | check the entry conditions and list what the migration would write, fold, move and delete; write nothing, the format marker and the `.gitattributes` line included |
| `--any-branch` | off | run on a branch other than the repository's default branch |

Converts a store to **format 2** (`sidegraph-store 2.0.0`, records packed into `shards/`) in two
steps. It first publishes the `format` marker (written to a temporary file, flushed, renamed
over the old marker, and the store directory flushed), so from then on the store is a valid
format-2 store whose records are all still per-record files. It then runs the maintenance of
[`sidegraph-compact`](#sidegraph-compact) with no age limit: the shard files and the
`.gitattributes` line `*.shard -text` are created, every per-record file of the packable types
(decisions, facts, entities, domains and bindings; a legacy `initiatives/` directory stays as it is) and every
archive segment is folded into the shards verbatim, and a file or segment is deleted only when a shard line holds
its body. It never commits: review the changes under `.sidegraph/` and commit them in one pull
request. The marker requires `max(current requirement, 0.17.0)`, or
`max(current requirement, 0.24.0)` from 0.24.0 on.

- **Entry conditions** (a format-1 store; the command refuses with exit `1`, naming each reason,
  and writes nothing): the store opens; the checkout is on the default branch unless
  `--any-branch` (the target of `origin/HEAD`, else `main` or `master`); nothing under
  `.sidegraph/` is uncommitted; no `parse-error`, `unsafe-record-id` or `filename-id-mismatch`
  finding and no symlinked store entry (see [`sidegraph-verify`](#sidegraph-verify)); no
  identity without an effective record, no unreadable or conflicted shard line, and no shard
  file whose name differs from its bucket's lower-case name only in case (rename it with
  `git mv`, commit, and run again). A `duplicate-ulid` finding does not refuse: the command
  leaves that identity's files and segment exactly where they are and lists it, and
  `sidegraph-verify` keeps reporting it. Outside a git work tree the branch and
  uncommitted-changes conditions do not apply; copy the store first.
- **A store that already holds shard files** under a marker below major 2 (or no marker), for
  example after a `format` conflict was resolved toward the older branch, is completed: the
  shard count is the largest of 16, 64 and 256 for which every bucket file `00 … (N−1)` exists
  (no complete set is refused), and misplaced lines and stray shard files are healed by the
  maintenance that follows.
- **Resuming.** If a run stops after the marker was written, run `sidegraph-migrate` again
  while the marker committed at `HEAD` is still below major 2 or absent. Once the marker switch
  is committed, `sidegraph-compact --settled-days 0` finishes the run. On a format-2 store
  whose `HEAD` marker is already major 2, and on one outside a git work tree, `sidegraph-migrate`
  refuses and names that command, so it is never a way to fold unsettled files on a migrated
  store.
- **Report and exit codes** are those of [`sidegraph-compact`](#sidegraph-compact) on a format-2
  store, with `format` listed among the files written. `0` after a completed run; `1` on a
  refusal (every reason is printed on stderr as a `refused:` line; a store that does not open,
  including an unreadable `index.db`, is a refusal), when the run stops (the report on stdout
  ends with a `Stopped:` line), when another writer holds the store (`the store is busy, try
  again`) or when reading or writing it fails (an I/O error such as a full disk). A path that
  holds no store is refused with exit `1`: the command never creates one. A dry run builds no store handle and creates no file,
  not even `.gitignore` or `index.db`. After a run, findings of `sidegraph-verify` that did not
  stop it (a dangling `supersedes`, for example) are listed as carried over.

**Examples:**

```bash
sidegraph-migrate --dry-run                  # check the conditions, see what would fold
sidegraph-migrate                             # migrate on the default branch, then commit
sidegraph-migrate --shards 256                # more, smaller shard files
```

## `sidegraph-require`

```
sidegraph-require --sidegraph X.Y.Z [--db PATH]
```

| Flag | Default | Meaning |
|---|---|---|
| `--sidegraph X.Y.Z` | required | the lowest Sidegraph release that may use this store; at most this Sidegraph's own version |
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated). The store is never created or migrated here |

Makes the store refuse Sidegraph versions older than `X.Y.Z`. It rewrites `.sidegraph/format` as
its major's marker followed by `requires-sidegraph >= X.Y.Z` (`sidegraph-store 1.0.0` on a
format-1 store; a format-2 store keeps `sidegraph-store 2.0.0` and its `shards N` line; see
[the format marker](store-format.md#the-format-marker)) in one atomic replace, under the same
writer lock as every store write, and prints the `git add` and `git commit` command for it. The
requirement reaches teammates when they pull the commit.

It refuses, writing nothing, a version that is not `X.Y.Z`, a version above its own (a store may
only require a version installed where the requirement is raised), and a version below the
store's current requirement (a requirement is never lowered, even by two raises at once). Asking
for the current requirement again changes nothing. Sync, SessionStart and the MCP server never
raise the requirement.

**Exit code:** `0` when the requirement is written or already in place; `1` when it is refused,
when the store path leaves its repository through a link (`sidegraph-require: leaves its
repository through a link to <target>: <path>. Sidegraph does not follow it.`), or when there is
no store (`run sidegraph-init first`).

## `sidegraph-verify`

```
sidegraph-verify [--db PATH] [--against GIT_REF] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated) — but see "Exit code" below: like `sidegraph-doctor`, `sidegraph-stats`, `sidegraph-viz` and `sidegraph-export-okf`, a missing directory here is a hard failure, never something this command creates (mutating commands warn and may create one) |
| `--against GIT_REF` | none | also run the transition layer: classify every store file that changed vs `GIT_REF` against the store's own write-path rules (git plumbing — `git diff`/`git show`; CI mode) |
| `--json` | off | print `{"clean": bool, "violations": [{"code", "path", "detail"}, ...]}` as one JSON object to stdout (nothing else); on an operational error (exit `1`) the object has `clean: false`, the violations the snapshot layer found before a failed `--against`, and an `error` key holding the message also printed on stderr |

Lints the store's canonical files against the invariants `store.py`'s write API enforces at
write time. **Pure read** — opens the canonical JSON files directly and never constructs a
`Store`, so a lint run can never itself write to `index.db` or
mutate anything it inspects (see [`reference/store-format.md`](store-format.md) for the
on-disk layout this walks). Two layers, combined into one report:

- **Snapshot layer** (always runs): every *hot* record file parses against its schema (a
  `Model.model_validate`, not just JSON decoding), and so does every archived decision and
  domain — a schema-invalid archived payload is a `bad-archive-segment` violation naming the
  segment and the line, the same line the store's reload leaves out. A nonterminal archived
  decision or domain also reports `bad-archive-segment`, even though the reload keeps it;
  archived entries are also
  cross-referenced (supersedes chains, parent chains, ULID uniqueness); the `format` marker's `schema_version` is present and known, and a `1.0.0` marker's `requires-sidegraph` line is well formed and not above the running version; `valid_to >= valid_from` on every decision/fact; a
  `superseded` record's `supersedes` chain resolves to a real successor; every `supersedes`
  target exists; every binding references an existing entity; every fact's `supports`
  references an existing *decision* (never a fact — `Fact.supports` only ever holds decision
  ids); every domain's `parent_id` names an existing domain and no parent chain loops;
  internal ids (ULIDs) are unique across hot files *and* archive segments; archive
  segments parse as JSONL; every hot record file is named `<its own internal id>.json` (the
  store always writes that); no store-owned directory or file (the subdirectories, `format`,
  `stamping_live_since`, `.gitignore`, `index.db` and its SQLite sidecars) is a symlink.
  `sidegraph-doctor` runs this layer, so it inherits the check and exits `2` on it.
- **Transition layer** (`--against GIT_REF`, additive): classifies every store file that
  *changed* vs `GIT_REF` (compared against the current working tree — not two fixed
  points) against the store's own write-path rules, derived from `store.py` rather than a
  blanket "committed files never change" lint, which would be wrong: a real supersede
  legally closes a predecessor, `ratify` legally flips statuses, `sidegraph-sync` may record
  a durable leaf-file move in an entity descriptor, and `sidegraph-compact` legally deletes
  a hot file once archived. See "What's legally mutable" below for the exact table.

`--against` accepts one Git commit-ish: for example `HEAD`, `HEAD~1`, a branch, a
lightweight or annotated tag, or a full SHA-1/SHA-256 commit ID. The value is resolved once
with option parsing disabled; the same validated full commit ID is used for diff enumeration
and every baseline record read, even if a named branch moves during the check. Empty,
leading-dash or NUL-containing values, unknown or unavailable revisions, trees, blobs and
revision ranges fail operationally with exit `1`. Git without the protected resolver option
also fails operationally; there is no raw-ref fallback. The working tree is still read during
the check and is not atomically snapshotted. `sidegraph-doctor --against` uses the same rules.

These exit-`1` rules apply after CLI argument parsing. Malformed syntax such as
`--against --bad` exits `2` because the option has no value; `--against=--bad` reaches
the protected resolver and exits `1`.

**Violation codes** (the `code` field in `--json`'s `violations`, or the first column of a
plain-text line):

| Code | Layer | Meaning |
|---|---|---|
| `parse-error` | snapshot | a record file isn't valid UTF-8 or JSON (or is nested past the recursion limit), isn't an object, fails schema validation, or can't be serialised for the index, or is a directory, FIFO or other entry that is not a regular file (`unreadable: not a regular file`; never opened) (a `valid_to < valid_from` failure is reported as `bad-validity-window` instead — see below) |
| `unknown-schema-version` | snapshot | the `format` marker is missing, unreadable, does not start with `sidegraph-store`, or names a version or major this code does not recognize |
| `malformed-requirement` | snapshot | a `1.0.0` marker lacks exactly one `requires-sidegraph >= X.Y.Z` line, a `0.x` marker has a second line, or the marker exceeds 4 KiB |
| `requirement-above-verifier` | snapshot | the store requires a newer Sidegraph than the running verifier; move the CI pin to at least the required version |
| `bad-domain-snapshot` | snapshot | `.sidegraph/domain-snapshot.json` is not a regular file or does not validate (see [`sidegraph-domains snapshot`](#sidegraph-domains-snapshot)) |
| `snapshot-without-requirement` | snapshot | a `domain-snapshot.json` exists but the `format` marker does not require Sidegraph 0.14.0 or later |
| `bad-validity-window` | snapshot | `valid_to < valid_from` on a decision or fact |
| `superseded-without-successor` | snapshot | a `status=superseded` record has no other record's `supersedes` pointing back at it (a successor held by a file skipped for its unsafe name still counts) |
| `dangling-supersedes` | snapshot | a `supersedes` id doesn't resolve to any record, hot or archived (a file skipped for its unsafe name still counts as the record it holds, so renaming it back is the only heal; a regular file with a safe name that does not decode counts as the record its name names, so it gives one `parse-error` and no finding here; a directory or other entry named like a record file does not) |
| `dangling-binding-entity` | snapshot | a binding's `entity_id` doesn't resolve to any `entities/<id>.json` (an entity held by a file skipped for its unsafe name still counts, and so does an entity file that does not decode) |
| `dangling-fact-support` | snapshot | a fact's `supports` id doesn't resolve to any decision (a file skipped for its unsafe name, or one that does not decode, still counts, as for `dangling-supersedes`) |
| `packed-checks-without-requirement` | snapshot | `verifications/packed.shard` exists but the `format` marker is not major 2 with `requires-sidegraph >= 0.22.0`; the detail names the missing part. On a major-2 store run `sidegraph-require --sidegraph 0.22.0` and commit the marker; on format 1 run `sidegraph-migrate`, or remove `verifications/packed.shard` |
| `dangling-drift-check` | snapshot | an auxiliary verification (a check file or a line of `packed.shard`) references no hot or archived decision; terminal targets remain valid history (a decision file with a safe name that does not decode counts, as for `dangling-supersedes`) |
| `dangling-parent` | snapshot | a domain's `parent_id` doesn't resolve to any domain, hot or archived (a superseded, dropped or archived parent still counts, as the write path only checks that it exists; a file skipped for its unsafe name, or one that does not decode, counts too, as for `dangling-supersedes`) |
| `parent-cycle` | snapshot | the `parent_id` chain of some domains loops back on itself (a domain that is its own parent included); reported once per cycle, at the domain with the smallest id on it, and not for a domain that merely hangs off the cycle |
| `duplicate-ulid` | snapshot | the same internal id appears in more than one canonical location — two hot files, a hot file plus any archive copy, or two archive segments whose payloads for that id actually differ. **Exempt:** two or more archive segments carrying byte-*identical* payloads for the same id — a sanctioned cross-branch `sidegraph-compact` merge (independent compaction on two branches, later merged) — see [`reference/store-format.md#archive-segments-sidegraph-compact`](store-format.md#archive-segments-sidegraph-compact). **On a packed (format 2) store** a hot file beside an archive line is not a duplicate when the file holds the line's state or a legal successor of it, and a shard line beside an archive line is not when it does or when the archive line is a legal successor of the shard line; a per-record file beside a shard line is the normal state before maintenance and is judged by `shadow-divergence` |
| `bad-archive-segment` | snapshot | an `archive/*.jsonl` entry is not a regular file (`unreadable: not a regular file`), or a line isn't valid UTF-8 or JSON, isn't a JSON object, or holds a decision or domain that fails its model, can't be serialised, or has a nonterminal status. Schema/decode failures match the lines the reload leaves out; the verifier additionally rejects nonterminal archive records (one violation per line, naming the segment and the line number) |
| `filename-id-mismatch` | snapshot | a hot record file's name doesn't match its own internal id |
| `unsafe-record-id` | snapshot | a record's id is not a safe filename (a single path segment, at most 128 characters, starting with a letter or digit), or is not a string; also a `bindings/` file or hot record file whose name is unsafe, and an `archive/*.jsonl` line whose id is missing, not a string or unsafe. The store's reload skips such a file, and its startup warning points here. A file with an unsafe name gets this code whether or not its content parses; a file with an unsafe name or an unsafe id gets no other snapshot finding (no `filename-id-mismatch`, `duplicate-ulid` or `parse-error`) |
| `symlinked-store-entry` | snapshot | a store-owned directory or file inside the store is a symlink, live or dangling (one violation per entry); `Store()` refuses to open such a store, so `sidegraph-verify` and `sidegraph-doctor` report the links and stop: no record is linted, no reference checked, no `--against` diff run and no advisory check made until the links are removed (an `--against` ref that does not resolve, or a store outside git, is checked first and still exits `1` without reporting the links) (the text output says so in one line; `--json` carries no marker), see [`reference/store-format.md`](store-format.md#layout-file-per-record-json-plus-a-derived-local-index) |
| `bad-shard-line` | snapshot | a line of a `shards/*.shard` file of a packed store is not a readable record: the envelope (`type`, `id`, `body`) is wrong, the line is not JSON, the body fails its model, the record type is unknown, or the body's own id disagrees with the envelope's. The path is `shards/NN.shard:<line>` |
| `shard-conflict` | snapshot | a shard line lies inside a git conflict region (between `<<<<<<<` and `>>>>>>>`); the records it names are quarantined until the conflict is resolved |
| `duplicate-packed-record` | snapshot | one record appears twice in the shard files with differing bodies (two lines with equal bodies are not reported: `sidegraph-compact` collapses them) |
| `shadow-divergence` | snapshot | a per-record file of a packed record is not a legal successor of the record's shard line (an illegal status move, a changed immutable field). Bindings files are exempt |
| `binding-entry-dropped` | snapshot | a `bindings/<id>.json` file lacks an entity that the shard line of the same record binds, typically after a merge: add the anchor back. Entries of derived `community:*` entities are not counted |
| `shard-name-case` | snapshot | two files of `shards/` whose names differ only in case, or a `*.shard` file whose lower-cased name is a bucket name while the name itself is not (`0A.SHARD`); on a case-insensitive checkout git writes both into one file |
| `shards-without-format2` | snapshot | `shards/*.shard` files beside a `format` marker below major 2: run `sidegraph-migrate`, or restore the major-2 marker |
| `illegal-field-change` | transition | an immutable field changed between `GIT_REF` and the working tree (the detail names the field); also covers immutable raw keys lost during hot-to-archive transfer, or a modified already-published archive segment or auxiliary verification check file (write-once) |
| `illegal-status-jump` | transition | `status` changed to something that isn't a real write-path transition for that record kind |
| `valid-to-unset` | transition | `valid_to` reverted from a value back to `null` |
| `valid-to-changed` | transition | `valid_to` changed from one value to a *different* value (only `null → value`, once, is legal) |
| `illegal-deletion` | transition | a record file — or an already-published archive segment — was deleted with no sanctioned reason (also a drift check, as a file or a line of `verifications/packed.shard`, that is still the selected check of an open decision in the new tree and is gone or changed; the detail names it). The one exception for records: a decision/domain preserved by same-kind, same-ID archive copies in the new tree, every copy schema-valid, compactable and a legal raw-payload transition from the baseline (a legitimate `sidegraph-compact`). An ID match alone is insufficient. A file the store never loaded (an unsafe file name, or an unsafe id in the baseline) is not a record: deleting or editing it adds no transition finding, and the snapshot's `unsafe-record-id` covers it while it exists |
| `packed-check-without-source` | transition | on a packed (format 2) store, a line of `verifications/packed.shard` that equals no check of the same id committed in `GIT_REF`: a hand-written or edited line, or a check recorded and folded in the same pull request (`sidegraph-compact` warns about it beforehand). Land the check on the target branch first, then fold |
| `shard-body-without-source` | transition | on a packed (format 2) store, a shard line added or changed since `GIT_REF` whose body is not the body of any occurrence of the same record in `GIT_REF` (a per-record file, a shard line or an archive line). `sidegraph-compact` only ever writes bodies it read, so a hand-forged line, or an edit folded in the same pull request that made it, is reported: land the edit on the target branch first, then fold |
| `format-downgrade` | transition | the `format` marker went from major 2 in `GIT_REF` to a lower major. The one legal shape is the full rollback: no `shards/*.shard` file is left and every record is back in its per-record file with all its keys |

Changed paths come from `git diff --no-renames --name-status -z` as bytes, preserving
filesystem names without Git quoting or newline translation, including Unicode, TAB/LF/CR,
quotes, backslashes and surrounding whitespace. JSON escapes these characters normally;
its decoded `path` is the actual repository-relative name. Empty diff output is clean, but
incomplete framing or unsupported statuses fail operationally (exit `1`) before any path
classification. This preserves the frozen baseline described below and does not make
concurrent working-tree reads an atomic snapshot.

**A packed (format 2) store.** When the `format` marker of `GIT_REF` or of the working tree is
major 2, both trees are read as inventories of every copy of every record (per-record files,
shard lines and archive lines), and each record is judged on its own: the record that was
effective in `GIT_REF` must still have an effective copy, and the move must be a legal
transition; an edited per-record file is judged as an edited file always was; a file removed
by a fold must reappear verbatim in a shard line (or, for a decision or domain, in an archive
line that is a legal transfer), unless a sanctioned removal covers it (resolving a dispute between
copies) or it is a bindings file with no other copy; a deleted archive segment must be covered
by shard lines that hold every key of its lines; and no key of a destroyed body may disappear.
A shard line must carry a body already present in `GIT_REF` (`shard-body-without-source`).
Resolving a record that had no effective copy in `GIT_REF` (a conflict, a `duplicate-packed-record`)
is legal when the result is one of the old copies and does not keep an older lifecycle state
beside a newer one. Pass the target branch's tip as `GIT_REF`, as the CI recipe does.

**What's legally mutable** (transition layer only; derived from `store.py`'s write methods,
not invented — see `verify.py`'s module comment above the mutable-field tables for exactly
which methods):

- **Decisions:** `status` (only along a real transition — `proposed→accepted`,
  `proposed→rejected`, `proposed→superseded`, `accepted→superseded`, `accepted→deprecated`,
  and `proposed→deprecated` only when the ratifier stamp appears in the same diffed range),
  `valid_to` (`null → value`, once). `ratified_at`/`ratified_by` may be set once, when a
  proposed record is accepted — even if it moves on to a later state (`superseded`) within the
  same diffed range — and never changes again after that. `retired` may be set once, from
  `null`, only together with the move to `deprecated` (`retire_decision`), and never changes
  again; on any other move it is `illegal-field-change`. Everything else (`title`, `kind`,
  `context`, `choice`, `rejected`, `consequences`, `layer`, `valid_from`, `supersedes`,
  `provenance`) is immutable.
- **Facts:** the same shape, `status`/`valid_to`/the ratifier stamp, but **without**
  `accepted→deprecated` — no write path ever sets a fact `deprecated` (`retire_decision`
  takes decisions only), so that jump is *not* legal here and is flagged
  `illegal-status-jump` if it appears. Legal:
  `proposed→accepted`, `proposed→rejected`, `proposed→superseded`, `accepted→superseded`.
  Everything else (`statement`, `source`, `supports`, `valid_from`, `supersedes`,
  `provenance`) is immutable.
- **Domains:** `status` (`proposed→accepted`, `proposed→dropped`, `accepted→dropped`,
  `proposed→superseded`, `accepted→superseded`, `dropped→superseded`). `communities` is
  index-only and never appears in the canonical file. `ratified_at`/`ratified_by` may be set
  once, when a proposed record is accepted — even if it moves on to a later state (`dropped`,
  `superseded`) within the same diffed range — and never changes again after that.
  Everything else (`domain_id`, `slug`, `title`, `summary`, `parent_id`, `path_prefixes`,
  `seed_anchors`, `provenance`) is immutable.
- **Entities:** `descriptor` may change when sync confirms a durable leaf-file move.
  `last_seen_node_id`, `last_seen_graph_version`, and `last_seen_community` are index-only;
  canonical `entity_id`, `canonical_name`, and `kind` are immutable.
- **Bindings:** referential integrity only — any change to a `bindings/<record_id>.json`
  file, including deletion, is never flagged here (machine-managed payload; the snapshot
  layer's `dangling-binding-entity` check covers correctness of the new state).
- **Legacy initiatives** (`initiatives/*.json`, written before 0.24; nothing writes them now):
  only a *deletion* is flagged (`illegal-deletion`); no field-level check runs, and the
  snapshot layer does not read them.
- **Auxiliary verifications** (`verifications/*.json`): write-once, including formatting;
  additions are schema/reference-checked by the snapshot layer, and every later modification
  is illegal. On a format-1 store a deletion is illegal too. On a packed (format 2) store a
  deletion is judged per check: a check may go only when the new tree still holds a check with
  the same id and body (a check file folded into `verifications/packed.shard`), or the check is
  dead in the new tree (the decision has a check with a higher id, or is superseded, rejected
  or deprecated); otherwise it is `illegal-deletion`. Removing a check no reader could use
  (an unselectable one, such as a damaged line) is legal, and so is deleting an older check by hand when a newer one exists.
  Every line of `packed.shard` must equal a check committed in `GIT_REF`
  (`packed-check-without-source`). Older verifier versions ignore this directory.
- **Archive segments** (`archive/*.jsonl`): write-once — a brand-new segment (git status
  `A`) is legal; any modification of an already-published one is always illegal, and so is
  deleting it, except in a format-2 store (see above), where `sidegraph-migrate` may delete a
  segment whose every key a shard line now holds.

A field an older file was written before its schema even had is simply absent from that
file — whether its default is `null` (`Provenance.commit` today) or an empty list/object
(`Domain.seed_anchors`/`path_prefixes` today). The next legal rewrite re-serializes the record
and fills the field back in with that default. That alone is never a change: an absent field
counts as the same value as an explicit `null` or an empty list/object, inside nested objects
and inside the items of a list, everywhere this table calls a field immutable. A field whose
default is a *non-empty* value (`Decision.scope`, `"repo"`; `Entity.kind`, `"concrete"`) has
its own narrower rule: an absent key equals exactly that default value on the other side, in
either direction, and nothing else. A move to or from any other value is still a change.

**Known limit:** `verify_against` compares only the net change across the whole diffed range
(see "diffs the CURRENT WORKING TREE" below), not each intermediate commit. So a ratifier
stamp appearing on a record that ends up `dropped`/`superseded` in that same range cannot be
told apart from a record that was legally accepted and only later dropped or superseded — the
store's own git history, not this lint, is the evidence for who ratified what and when.

**`--against <ref>` diffs the CURRENT WORKING TREE against `<ref>`'s snapshot — not two fixed
points in history.** Passing a moving branch name directly (`--against origin/main`) is only
correct when your checkout's `HEAD` actually sits at that branch's tip; on a PR branch that's
behind it, the diff also picks up main-side transitions the PR branch never touched, which
show up as illegal-looking reversals. Pass a merge base instead in CI —
`--against "$(git merge-base origin/main HEAD)"` — see
[`guides/ci-cd-maintenance.md`](../guides/ci-cd-maintenance.md) for the full recipe (store
lint on PR) and why the false positive happens.

**Exit code:** `0` clean (snapshot layer, and the transition layer too when `--against` is
given, report zero violations). `1` **operational error** — the store directory doesn't
exist or isn't readable (the store directory cannot be searched, or an existing record
directory in it cannot be searched or listed: one `store not readable` line naming it, never
a pile of dangling or deleted-record findings), or the store path leaves its repository through a
symlink or a junction (`store not readable (<path>): leaves its repository through a link to
<target>: <path>. Sidegraph does not follow it.`, before anything is read). The store directory itself need not be
listable: one that is searchable but not listable (`chmod 300`) is linted normally. When `--against` is present, an unresolvable ref or a store outside
git is also operational error. Snapshot verification alone does not require git.
`sidegraph-verify` never constructs a `Store`, so a missing or non-directory `--db` is not
created: it prints `store not readable (<path>): store directory not found: <path>` and exits
`1` — a lint has nothing to lint if there's nothing to open, and silently reporting "clean"
against a store it just created would be actively misleading in CI. `2` violations found
(printed as `<code>  <path>  <detail>`, one entry per violation, or in `--json`'s
`violations` list; a `parse-error` from schema validation carries pydantic's multi-line
message in its detail, so use `--json` to parse the output).

**Reporting limitation:** a human-readable report can fail with exit `1` if the terminal
cannot encode a reported path. Use `--json` for undecodable pathname bytes: JSON escapes
them and preserves the violation exit `2`, without a false clean result.

**Examples:**

```bash
sidegraph-verify                                                 # snapshot layer only
sidegraph-verify --json                                          # CI-consumable
sidegraph-verify --against HEAD~5                                # local: last 5 commits' store edits
sidegraph-verify --against "$(git merge-base origin/main HEAD)" --json   # CI-safe transition check
```

## `sidegraph-doctor`

When any record carries the `ratified_at` stamp (2026-08-04+), the human output adds an informational `time-to-ratify: median N days, max M days (K stamped record(s))` line — queue latency derived from `ratified_at − valid_from`; never a finding, never in `--json` (its key set is pinned), absent when no record is stamped. Records stamped `auto:<policy>` are excluded (their `ratified_at` ≈ `valid_from` would collapse the median), so `K` counts human stamps only.

Once any record, hot or archived, carries an `auto:` stamp, two more informational lines follow: `auto share: decisions A/B (P%), facts A/B (P%), domains A/B (P%) (E stamp-less record(s) after the first stamp excluded)` — records ever auto-ratified, whatever their status now, over all classified records of the kind — and `auto supersede rate: decisions+facts superseded n/d (p%) vs human n/d (p%); domains retired n/d (p%) vs human n/d (p%) (E stamp-less record(s) after the first stamp excluded)` — auto-ratified records later superseded (domains: dropped or superseded) beside the human-ratified baseline. A zero denominator prints `n/a`; percentages round down. An unstamped accepted or retired record counts as human baseline only if created before the store's earliest stamp; later ones are excluded and counted in the parenthetical. Both lines read hot files plus `archive/*.jsonl`, are never findings, never change the exit code, and never appear in `--json`.

When an entity is named by a path, full or partial, of its file (`src/sidegraph/store.py`, `sidegraph/store.py`) beside one named by that file's basename (`store.py`), a `spelling twins: N …` line follows, then one line per such entity: `<id> '<path name>' (K binding(s)) → <id> '<basename>' (M binding(s))`. Lookups and new anchors use the basename entity, and retrieval reaches both, so there is nothing to fix. Like the lines above, these are never findings, never change the exit code, and never appear in `--json`.

```
sidegraph-doctor [--db PATH] [--against GIT_REF] [--check] [--stale-days N] [--json] [--flat] [--graph PATH]
```

| Flag | Default | Meaning |
|---|---|---|
| `--db` | `$SIDEGRAPH_DIR` → existing `.sidegraph/` → `.sidegraph` | store directory; `$SIDEGRAPH_DB` honored for back-compat (deprecated) — same never-auto-create rule as `sidegraph-verify` (see above) |
| `--against GIT_REF` | none | also run `sidegraph-verify`'s transition layer vs `GIT_REF` (identical semantics — same operational-error rules) |
| `--check` | off | advisory findings also exit `2`, except those listed as exempt (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`) (default: report only; an entry in the JSON `skipped` list never fails, even with `--check`; store-level `code-drift` notes are findings and can fail) |
| `--stale-days N` | `30` | flag a proposed decision/domain whose id timestamp is strictly older than `N` days; must be `>= 0`, and small enough that `N` days before today is still a date (about 739,000 today); otherwise exit `1` before the store is touched |
| `--json` | off | print `{"clean", "violations", "findings", "skipped"}`, plus `drift_groups` when per-record `code-drift` is grouped, as one JSON object to stdout (nothing else); on an operational error (exit `1`) the object has `clean: false`, empty `findings`, `skipped: ["advisory-checks"]`, the violations found before a failed `--against`, and an `error` key holding the message also printed on stderr |
| `--flat` | off | one `code-drift` line per record, as before: restores the flat listing and skips the grouping by file |
| `--graph` | `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`, in the store's project | read-only input used for the `graph-root-mismatch` and `graph-stale` checks below; missing or unreadable skips both and says so (see *Skipped checks* below) |

One-stop store health: composes `sidegraph-verify`'s strict snapshot (+ optional
`--against` transition layer) with an advisory curation lint, rather than reimplementing
either. **Pure read**, same guarantee as `sidegraph-verify` — never writes to the store,
never constructs a `Store`.

- **Strict section** — `verify.verify_snapshot` (+ `verify.verify_against` when
  `--against` is given): exactly what `sidegraph-verify` runs, same violation codes (see
  [`sidegraph-verify`](#sidegraph-verify) above) and the same operational-error rules — a
  missing store is never auto-created. A bad git ref or a store outside any git repo is an
  exit `1` operational error only when `--against` requests the git-backed transition layer;
  the snapshot layer works without git.
- **Advisory section** — `doctor.curate`: curation findings that never gate the exit code
  by default; `--check` escalates them to exit `2`, mirroring `sidegraph-sync --check`. The
  exempt findings are `maintenance-due` (routine upkeep on a healthy packed store),
  `deprecated-auto-accept`, `domain-split` (a supported layout),
  `refresh-hook-missing` (an optional per-clone choice), and
  `superseded-no-live-successor` (it cannot clear once the
  knowledge is restated): each is still printed and still in `--json`, but never changes the
  exit code.

**Finding codes** (the `code` field in `--json`'s `findings`, or the first column of a
plain-text line):

| Code | Meaning |
|---|---|
| `dangling-record` | an open decision (`proposed`/`accepted`) has no committed anchor set; an open fact (`valid_to` unset) has no anchor AND no `supports` id resolving to a LIVE (`proposed`/`accepted`) decision — an anchor alone, or a supports id resolving to a live decision, is reachability for a fact. A fact that supports a decision whose file does not decode is not reported: that file is `sidegraph-verify`'s one `parse-error` |
| `degraded-binding` | a binding's last recorded status (from `index.db`) is `degraded` |
| `orphaned-binding` | a binding's last recorded status (from `index.db`) is `orphaned` |
| `stale-proposal` | a proposed decision/domain whose ULID timestamp is strictly older than `--stale-days` |
| `unreferenced-entity` | a hot entity no committed anchor set references (structural `domain:*`/`community:*` entities are exempt) |
| `expired-open-validity` | a decision's `valid_to` is strictly past but its status is still open (`proposed`/`accepted`) |
| `superseded-no-live-successor` | a `superseded` decision or fact that has successors, all `rejected`: no live record carries its knowledge (a store written before the live-head rule, after a successor proposal was dropped). A successor that is accepted, proposed, deprecated or itself superseded keeps the chain healthy, and the finding is withheld for the whole store while `sidegraph-verify` reports a record it could not read in full (`parse-error`, `bad-validity-window`, `filename-id-mismatch`, `bad-archive-segment`, `bad-shard-line`, `unsafe-record-id`, `shard-conflict`, `duplicate-packed-record`, `symlinked-store-entry`) or cannot run; no successor at all is `sidegraph-verify`'s `superseded-without-successor`. Archived decisions count on both sides. The record cannot be superseded again, so the heal is a fresh `add_decision`/`add_fact`, which does not link to the old record: the finding stays as history, so **`--check` does not escalate it** |
| `code-drift` | an open (`proposed`/`accepted`) decision's anchored file(s) changed since capture, or, for a record with no capture commit, were touched since the build of the code graph it was written against (the build commit in `provenance.graph_version`, when it is an ancestor of `HEAD`; every file any commit touched since then counts, so a file changed and restored is listed, and the finding says "touched since the graph build"), or an earlier scoped check (including its declared sections) no longer applies; `record_drift_check` can record an explicit current inspection without rewriting the decision (MCP only); when binding statuses are uncomputed or unavailable, excludes committed deletions and says "binding status unknown"; an anchored file with no status at all is set aside while it is unchanged since the check's commit, unless the recorded check required it, so an orphan the check left out does not re-arm it through either the required-file or the outside-scope comparison; such a file that did not exist at the check's commit, or has changed since, still re-arms it; also carries the "N record(s) have no usable commit to compare against — not checkable" (no capture commit and no usable graph build commit, or a graph build that is not in `HEAD`'s history) and git-unavailable notes, in place, when either applies. The default text groups the per-record lines by drifted file (`code-drift: N record(s) in M file group(s)`), numbers each distinct `git diff <old blob> <new blob>` once, and may add `anchored region unchanged; sibling sections of the file may still matter` to a record whose anchored Python function or Markdown section is textually identical at both ends; `--flat` restores one line per record. The hint is a reading aid, never a verdict: it changes no count and no exit code. `--json` adds a sibling `drift_groups` key (`partial`, `notes`, `groups[].records[]` with `basis`, `reason`, `commit_source`, `diff` and `hint`; `capture_commit` is the graph's build commit when `commit_source` is `"graph"`, and the capture commit when it is `"capture"`); `findings` is unchanged |
| `never-surfaced` | an accepted decision has `0` shows against `N > 0` queries on its anchored file(s) — anchored where people repeatedly work, never once rendered or injected by a hook |
| `stale-instructions` | an auto-injected agent-instructions file beside the store (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.cursorrules`) still carries the distinctive wording of a **superseded** decision — that file reaches the agent at turn zero, before retrieval, so an abandoned rule surviving there outranks the store's correction by default. Verbatim-ish match on normalized text with length/word floors; superseded records only; no git call. Advisory: it reports a quotation, not a proven contradiction — the file may be narrating history |
| `unratified-accept` | an **accepted** record whose provenance says `agent` and which carries no ratifier stamp — the signature `SIDEGRAPH_AUTO_ACCEPT=on` leaves in a shared store (one environment's setting bypassing the ratification gate for everyone). Scoped to records created at/after the EARLIER of the store's earliest ratifier stamp and its creation marker (`.sidegraph/stamping_live_since`, written once when a store is genuinely new — never backfilled onto an existing one), so a store predating both reports nothing rather than everything; a store that has never ratified anything but was created by a marker-writing version is still in scope from its own creation, closing the blind window an unratified store would otherwise sit in forever. A stamped record — including one stamped `auto:<policy>` by an auto-ratification policy — and a human-sourced one are never flagged. Before 0.29.0, `supersede_decision` could write an accepted, agent-sourced successor without a stamp, so the check flags an otherwise eligible **supersession successor** (`supersedes` set) only if it carries a `layer`, a `provenance.ref`, or a tier-0 `tag:`/`initiative:` binding absent from its predecessor. The older supersede tools could produce none of those signals. Current `supersede_decision` can inherit a layer, and an agent's successor gets a ratifier stamp when accepted. (The fact half is defensive only: `supersede_fact` always stamps `source="human"`, so a fact successor never reaches this agent-sourced check, and no draft shape carries `supersedes` on a fact.) Only a MINIMAL superseding draft (none of the three) is indistinguishable from a legitimate successor by the record's own fields, and stays excluded — a known, accepted, narrower trade-off than treating every supersession alike. Advisory: the signature is not proof — verify before concluding |
| `duplicate-entity` | two or more committed entity files share one logical identity (legal — see below — but ambiguous); reported once per group, at the winner's (lowest-`entity_id`) file, naming every id in the group and its binding count; names are compared folded to their file's basename, and an entity named by a path (full or partial) of its file beside one named by the basename is not a duplicate — it is listed on the informational `spelling twins` lines |
| `graph-root-mismatch` | `graphify update` was likely run from a subdirectory instead of the repository root, so every recorded `source_file` is relative to that subdirectory instead — every anchor in the graph will look orphaned until it's rebuilt from the root. Detected from `--graph`: a sample of anchorable `source_file` values that mostly don't exist relative to the repo root, but DO all exist under one specific subdirectory (named in the finding). Silent on a legitimately partial graph (a doc-only corpus, an `--exclude`d build) and on too small a sample to judge safely; needs `--graph` to resolve (missing/unreadable simply skips it) |
| `snapshot-split` | Two or more accepted domains descend from one covered snapshot domain, so neither holds its frozen membership. Refresh each part: `sidegraph-domains snapshot --refresh --domain <each part>` |
| `domain-split` | a domain is replaced by two or more domains that are live at once: a deliberate re-scope into parts, or two branches that each replaced it and merged. A part counts only while its chain still reaches an accepted domain, so a part that was dropped, or whose replacement was dropped, stops counting. A split of a domain the domain snapshot covers is `snapshot-split`'s instead. Advisory about a supported layout: **`--check` does not escalate it**, and `sidegraph-verify` has no finding for it. If it should be a single replacement, drop the extra parts with `sidegraph-ratify --drop <id>` |
| `domain-not-closed` | an accepted domain that an accepted domain replaces (its `supersedes` names it), whatever the two slugs, or one whose ratified replacement has been replaced in turn since, while that chain still reaches an accepted domain (the message then names it): a Sidegraph older than 0.24 accepted a proposed replacement without closing the domain it replaces, so both stayed accepted. One finding per open domain, where it is stored, naming `sidegraph-ratify --drop <id>` for it. The domain then reads `dropped` rather than `superseded`; the replacement keeps the link to it. Degraded: **`--check` exits `2` on it**. A store created before 0.24 also gets `record-fields-requirement`; `sidegraph-require --sidegraph 0.24.0` keeps older clients out |
| `domain-slug-conflict` | one slug is held by more than one live (`proposed` or `accepted`) domain, once the open domains `domain-not-closed` reports are set aside. The one pending revision of an accepted domain does not count, as in `sidegraph-sync`'s `slug_conflicts`, which uses the same definition. Two branches that each added a domain under one slug and merged leave it; one finding, at the store, naming every holder. Degraded: **`--check` exits `2` on it**. Keep one holder: drop the others, or supersede one under a different slug |
| `graph-stale` | the graph was built at a commit HEAD has moved past (graph.json's `built_at_commit`), and a file the graph should reflect changed since: one it holds was edited after the graph was last built (the later of `graph.json`'s and its sibling `manifest.json`'s modification times) or deleted, or a new file of a type it holds now exists (not under a dot-directory, which Graphify skips). Memory cannot see or anchor to code added after the build. The detail gives the build commit, how many commits behind HEAD (or "a commit outside HEAD's history" after a checkout of an older commit), how many files changed, and up to five example paths; the fix is to rebuild from the repository root by running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set, then `sidegraph-sync`. Silent when the build commit is HEAD, when only file types the graph does not hold changed (a `.yml` against a `.py`-only graph), and when a graph built from a dirty tree was committed afterwards, or a `graphify update .` found nothing to change and rewrote only `manifest.json` (the file is no newer than the build); also silent when the comparison cannot be made (no `built_at_commit`, one that is not a full commit id, a graph outside a git repository, a build commit the repository lacks, git unavailable or slower than 3 seconds). **`--check` exits `2` on it**, so a CI job that runs doctor should rebuild the graph first; one that does is unaffected. Needs `--graph` to resolve |
| `orphaned-record` | an open (`proposed`/`accepted`) decision or fact whose every Tier-2 (leaf) anchor is `orphaned`. One finding per record, at its canonical file, naming how many leaf anchors it has. Statuses come from `index.db` and read "as of last sync", so the check is skipped while the statuses are not computed for the current graph (see *Skipped checks* below; run `sidegraph-sync`). It is the record-level view of `orphaned-binding` (any record it flags has orphaned bindings, which that code already reports), so it adds no new reason for `--check` to exit `2`. The fix is to rebuild a stale graph, then `sidegraph-sync`; otherwise re-anchor the record with `add_anchors` or the `heal-anchors` skill, or follow the [status-sensitive recovery](../guides/surviving-refactors.md#reading-and-healing-stale-decisions-warnings) if the claim changed or its subject is gone. Needs a usable `index.db` |
| `store-git-directory` | the store path leads to a directory containing `HEAD` and either `objects/` or `commondir` without a `.git` entry. Degraded; **`--check` exits `2` on it**. The check reads directory entries without running git. See [Git directory files on the store path](../guides/troubleshooting.md#store-git-directory). |
| `store-uncommitted` | store files nobody committed for at least 24 hours: records, bindings, entities, an archive segment or the root files (`format`, `.gitignore`, `stamping_live_since`) that `git status` shows as new, modified or deleted. One finding, at the store path, naming how many files there are, how old the oldest is and what kinds they are (a new `archive/` segment beside deleted records reads as "a compaction"). A new record or entity file is aged by its ULID name, which a `git stash` cannot rewrite; a modified file, or anything under `bindings/`, by its modification time; a deleted file by its subdirectory's, a lower bound. Entries fully staged in the index are not counted, so a `--check` run in a pre-commit hook does not block the commit that fixes the problem. **`--check` exits `2` on it.** The fix is to commit the store in a pull request. Silent, and not run, outside a git repository, with no `git`, or when git is slower than 2 seconds |
| `plugin-off-in-subdirectories` | Claude Code sessions started below the repository root run without the Sidegraph plugin. Claude Code reads the project settings (`.claude/settings.json`) of the launch directory only, and the repository root's `.claude/settings.local.json` for every launch inside the repository; `enabledPlugins` merges key by key (user settings, then project, then local). Two problems, reported as up to two findings: (a) the plugin is enabled only in the root's `.claude/settings.json`, so every directory below the root without its own enabling settings runs without it (reported at that file); (b) nested directories with a `.claude/settings.json` or `.claude/settings.local.json` of their own that sets `enabledPlugins` and whose merge leaves the plugin off (reported at the first such directory, naming how many there are; a nested settings file without `enabledPlugins` cannot change the merge, so it is not counted). The walk covers every directory that holds a tracked file (one `git ls-files` over the index, a few tens of milliseconds on a large repository) and looks for the two settings files in each directly, so a repository that ignores `.claude/` is covered. User settings are read from `$CLAUDE_CONFIG_DIR/settings.json` when that variable is set and non-empty, else from `~/.claude/settings.json`. Silent when the plugin is not enabled for a launch at the root at all, and not run outside a git repository, with no `git`, or when `git ls-files` takes longer than 5 seconds. **`--check` exits `2` on it**; enabling the plugin at user scope or in the root's `.claude/settings.local.json` clears it |
| `refresh-helper-outdated` | a git hook runs an older graph refresh helper that uses a directory as a lock (with uutils `mkdir`, two graph rebuilds can run at the same time), or whose Graphify line lacks `GRAPHIFY_NO_AUTO_REFRESH=1` (Graphify 0.9.87 and later can rewrite installed agent skills after an upgrade). Advisory, per clone (the helper lives in `.git/hooks`); **`--check` exits `2` on it**. The exempt findings (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`) are the only ones it does not escalate. One hook that runs the helper is enough, and a recorded decline does not silence it. The fix is `sidegraph-init` (no flag), which refreshes the helper and keeps a recorded hook choice. Silent outside a git repository, with no helper, or when no hook runs it |
| `refresh-hook-missing` | Git hooks do not fully wire the graph refresh helper. Doctor reports it for the main checkout's `graphify-out/graph.json`. Use `sidegraph-init --hooks` to install it or `sidegraph-init --no-hooks` to decline. A recorded decline silences the check. Advisory about an optional per-clone choice. **`--check` does not escalate it** |
| `engine-version` | the graph was built by a Graphify release this Sidegraph was not tested with (its `graph.graphify_version` stamp is neither absent nor in the tested set), so anchors and domains may read differently. Advisory; **`--check` exits `2` on it**. The exempt findings (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`) are the only ones it does not escalate. Pin Graphify to a tested release listed under [Engine version pinning](../integrations/graphify.md#engine-version-pinning), then rebuild the graph. It also fires for a mention-edge graph (Graphify 0.9.62 or later) over a store without a minimum Sidegraph version; follow the [0.14 migration guide](https://github.com/SantyagoSeaman/sidegraph/blob/main/docs/guides/migrating-to-0.14.md). A malformed marker leaves this second case silent. Silent without a readable graph |
| `store-not-migrated` | the store uses the pre-0.17 layout (a format marker below major 2) and holds at least one record of any kind (initiatives included). One finding, at the store path, naming `sidegraph-migrate` (run on the default branch, after the team checklist in the [0.17 migration guide](https://github.com/SantyagoSeaman/sidegraph/blob/main/docs/guides/migrating-to-0.17.md)) and the `sidegraph:compact` skill. Degraded; **`--check` exits `2` on it**. The exempt findings (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`) are the only ones it does not escalate. Silent on an empty store and on a store that is already format 2 |
| `deprecated-auto-accept` | `SIDEGRAPH_AUTO_ACCEPT=on` is set in the environment doctor runs in. The variable is deprecated: it lands agent captures `accepted` with no ratifier stamp and no live-anchor requirement. Set `SIDEGRAPH_RATIFY_POLICY=auto-all` instead (it stamps `ratified_by`, but a record with no live anchor stays `proposed`). One finding, at `SIDEGRAPH_AUTO_ACCEPT`; `--check` never fails on it |
| `record-fields-requirement` | the store's `requires-sidegraph` is below the release that added a field to a stored record, so an older client could drop that field when it rewrites a record. The detail names `sidegraph-require --sidegraph X.Y.Z`; run it and commit `.sidegraph/format` (no command raises the requirement for you). Advisory, doctor only; **`--check` exits `2` on it**. Silent until a release raises the constant above the requirement every store already carries (`0.17.0`), while the running Sidegraph is older than the constant, on an empty store, and once the store requires the release |
| `maintenance-due` | a format-2 store that `sidegraph-compact` would tidy: more than 200 per-record files (drift-check files `verifications/*.json` count, the packed file does not), or a legacy `archive/` segment it would delete, or a misplaced or duplicated shard line, or a stray shard file. `sidegraph-verify` does not report these; maintenance heals them. A segment kept because one of its lines is not safe to delete does not count. Advisory, and one of the exempt findings **`--check` does not escalate**: it is printed and listed in `--json`, but the exit code stays `0`. Run `sidegraph-compact` on the default branch. Silent on a store that is not format 2 |

`degraded-binding`/`orphaned-binding` come from `index.db`, opened strictly read-only — it
is the only source for binding status (canonical `bindings/*.json` files carry identity,
not status; see [`reference/store-format.md`](store-format.md)) — so they read "as of last
sync." When `index.db` is missing or unusable (a fresh clone before the first
`sidegraph-sync`, or a corrupt index), that one check is **skipped**, not failed: its name
(`binding-status`) is reported in `skipped` and it affects neither the exit code nor
`clean`, even under `--check`. The same check is also skipped while the binding statuses are
not computed for the current graph (see *Skipped checks* below): after a reload they read live
until `sidegraph-sync` recomputes them, so reporting them would be a false all-clear.

`code-drift` remains available while binding statuses are uncomputed or the index is
unavailable, including in stores without a graph. It reads the status rows and their
certification flag from one read-only SQLite snapshot. A recorded `orphaned` binding is
always excluded. When other bindings have unknown status, the check excludes paths deleted
between capture and Git `HEAD` and qualifies each changed-file finding with "binding status
unknown; deleted paths excluded" in both text and JSON. A rename excludes the old path and
can report the new path only if that path is itself anchored. An uncommitted deletion in
the working copy does not hide a committed change. This fallback checks files, not symbol
presence: it does not certify that an anchor in a surviving file still resolves. Computed
statuses retain the usual orphan exclusion and Git diff behavior. A readable legacy index
without the certification metadata keeps its existing computed-status interpretation.

`never-surfaced` reads the same read-only `index.db` for two more derived, gitignored
tables — `retrieval_shows`/`retrieval_seeds`, retrieval telemetry (see [Retrieval
telemetry](store-format.md#retrieval-telemetry)) — and is **skipped** the same way, under
its own name, when `index.db` is missing or unusable: a store nobody has queried yet has no
evidence of dead memory, and reporting one would flag a healthy store on its first day. Only
`0 shows` against `N > 0` queries is ever reported; `0` shows against `0` queries means
nobody worked in that area (an absence of occasion, not a defect) and stays silent. Set
`SIDEGRAPH_TELEMETRY=off` to stop recording the counts this check reads (see the
environment variable list below).

`duplicate-entity` is a LEGAL state, not corruption: two branches that each mint the same
logical entity (e.g. the same abstract tag, or the same concrete name + file) produce two
different ULIDs, so two different files, which git merges cleanly — the store format is
built to make that merge conflict-free. A UNIQUE index on identity was considered and
rejected for exactly this reason: its rebuild runs inside `Store`'s own open, so it would
raise on a legally-merged store and make it unopenable. Instead, every lookup
(`find_entity`/`find_abstract_entity`/get-or-create) resolves a duplicate deterministically
— the lowest `entity_id` wins, stable across processes and reopens — so this finding exists
to tell a human the group exists and let them decide (there is no automatic merge tool)
which id the others' bindings should be re-pointed at.

The denominator is **file paths**, so the check only sees decisions with at least one
file-anchored binding. A decision anchored purely to abstract entities (`domain:*`,
`initiative:*`, `tag:*`) has no path that could have been queried and is never reported —
neither flagged nor cleared. `drill_down` does record a `domain:<slug>` seed, but nothing
consumes it yet; its *shows* count normally, so surfacing only through a domain drill-down
still protects a decision from a false flag.

Each JSON finding has `code`, `path`, `detail`, `record_id`, `record_type` and `first_seen`
(the ISO time Sidegraph first saw a `code-drift` finding's record drifted, otherwise `null`).
Per-record findings carry their logical identity (`decision`, `fact`, `entity`, `domain`,
or `bindings`); global notes have null record fields. A malformed raw record whose id
cannot be read also has a null subject; use its violation and physical path for repair. `path` retains the physical source,
including a shared shard or archive segment, so it is not a record locator. Text prints
`<code>  <record_type>:<record_id>  <path>  <detail>` for identified subjects; global notes
omit the subject column. `duplicate-entity` identifies the selected lowest-id entity;
its detail names the other members. A `bindings` subject uses the bound record's id.
Use `record_id` to retrieve or check a drifted decision; do not parse the shard or detail.

`clean` is `true` only when both `violations` and `findings` are empty.

**Skipped checks.** Entries in the JSON `skipped` list affect neither the exit code nor
`clean`, even under `--check`. Store-level `code-drift` evidence notes are findings instead,
even when their detail says "check skipped", and can make `--check` exit `2`. Without a usable `index.db` the index checks
(`binding-status`, `never-surfaced`, `orphaned-records`) are listed in `skipped` and printed as
"... check skipped (no usable index.db — run sidegraph-sync)". `binding-status` and
`orphaned-records` are also skipped while the index is usable but its binding statuses are not
computed for the current graph (a new store, a `git pull` that changed a record, an accepted
domain that was not refreshed). After a reload every binding reads live; in the other cases the
statuses may be out of date. Either way they stay unreliable until `sidegraph-sync` recomputes
them, so the checks have nothing to say. They print "... check skipped (binding statuses are
not computed for the current graph — run sidegraph-sync)". `--json` carries the withholding (the
names in `skipped`) but not the reason. Both checks can also be withheld on a store that never
syncs (no code graph), where they stay withheld. Without a readable graph the
graph checks (`graph-root-mismatch`, `graph-stale`) are listed as `"graph"` in `skipped`, and the
plain-text report prints one line just before its summary:
``graph checks skipped (no code graph at <path> — build it from the repository root by running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set)``.
`--json` prints nothing extra. A store with symlinked entries skips every advisory check:
`skipped` is then `["advisory-checks"]` alone and the text report prints
`remaining checks skipped (the store has symlinked entries — remove the links and rerun)` instead
of the lines above. A store whose format marker refuses this version also skips advisory
checks: `remaining checks skipped (<the reason>)`, for example
`remaining checks skipped (This store requires Sidegraph >= 0.15.0; this is 0.14.0.)`.
A missing graph is deliberately not a finding: `--check` escalates
every finding except the exempt findings (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`), so a CI job that runs doctor without building a graph
would start exiting `2`.

**Exit code:** `0` healthy — advisory findings alone stay `0` without `--check`. `1`
operational error — same paths as `sidegraph-verify` (unreadable store; or, when `--against`
is used, a bad ref or store outside any git repo), plus a negative `--stale-days` or one too large to date, rejected before the
store is touched (same hard-usage treatment as `sidegraph-import --limit`). `2` strict
violations, or — with `--check` — advisory findings too, except the exempt findings (`maintenance-due`, `deprecated-auto-accept`, `superseded-no-live-successor`, `domain-split`, `refresh-hook-missing`),
which never change the exit code.

**Examples:**

```bash
sidegraph-doctor                              # verify + curate, human-readable
sidegraph-doctor --json                       # CI-consumable
sidegraph-doctor --check                      # also fail on advisory findings
sidegraph-doctor --stale-days 14               # tighter ratification-queue threshold
sidegraph-doctor --against "$(git merge-base origin/main HEAD)"   # + transition layer
```

## `sidegraph-viz`

Render an interactive graph of the owned decision/fact store — a diagnostic view
of what is anchored where, what is orphaned or degraded, and how supersede chains and
fact→decision links look. It writes a self-contained offline HTML (vis-network is vendored
inline — no network needed to open it) plus a machine-readable JSON sibling.

```bash
sidegraph-viz [--db PATH] [--out sidegraph-graph] [--open] \
              [--only-problems] [--no-superseded] [--max-nodes N] [--json]
```

- `--out BASE` — writes `BASE.html` and `BASE.json` (default `sidegraph-graph`).
- `--open` — open the written HTML in your browser.
- `--only-problems` — restrict to the subgraph touching a degraded/orphaned binding or a
  dangling (unanchored) record.
- `--no-superseded` — omit terminal-status records (shown dimmed by default; history is the
  product).
- `--max-nodes N` — cap the node count; excess is truncated lowest-priority-first and the drop
  is reported (never silent). Default 800.
- `--json` — print the `{nodes, edges, stats}` JSON to stdout and write no HTML; on an operational error (exit `1`) it prints `{"error": <message>}` instead, the message also on stderr.

Rendering does not mutate canonical records or `graph.json`. It opens the ordinary `Store`,
so startup may rebuild `index.db`. Binding status
(live/degraded/orphaned) reflects the last `sidegraph-sync`; run sync first for a fresh view.
Exit code 0 on success (a store with problems still exits 0 — the problems are the output), 1
on an operational error: an uninitialized store, a store that cannot be opened (for example
a corrupt `index.db`, an index row that does not parse, a format marker this version
does not read, or a store path that leaves its repository through a link; one
`store not readable (<path>): <error>` line on stderr, and with `--json` that line as
`{"error": <message>}` on stdout),
or an unwritable output path.

## `sidegraph-portal`

Open the local Sidegraph Portal for an existing store. The process serves
`127.0.0.1` and runs in the foreground until Ctrl+C or the idle timeout.

| Option | Default | Behavior |
|---|---|---|
| `--db PATH` | Shared store resolution | Select an existing store directory. Without an explicit path, the portal can find the repository's store from a subdirectory. |
| `--graph PATH` | The store's default graph, including a linked worktree's borrowed graph when available | Override the graph for a CLI launch. Relative paths resolve from the working directory. |
| `--port N` | `0` | Bind a loopback port. Use `0` to let the OS choose. Port `80` is unavailable because browsers omit it from the Host header. |
| `--no-browser` | Off | Print the launch link for manual opening. |
| `--host-family FAMILY` | `claude` in CLI mode | Select the initial Agent view host. The supported families are `claude`, `codex`, `grok` and `muse`. |
| `--lifetime-fd N` | Unset | Internal chat-mode launch argument. The inherited read descriptor (Windows handle) keeps the portal tied to the parent process. |

A launch prints `url <URL>` to stdout. Use the full link, including its fragment,
to open the portal. A sandboxed browser may need the link pasted manually.
The command exits `0` on Ctrl+C or idle shutdown, `1` with an `error <reason>`
line on stdout for a missing store or unavailable port, and `2` for a usage error.
Server logs go to stderr. See [portal settings](configuration.md#portal-settings).
From chat, use [`open_portal`](mcp-tools.md#open_portal) to get a Portal tied to
the MCP server's lifetime.

## `sidegraph-export-adr`

```bash
sidegraph-export-adr --db .sidegraph --out docs/adr          # preview only
sidegraph-export-adr --db .sidegraph --out docs/adr --write  # explicit application
sidegraph-export-adr --profile madr --json
```

Generate and maintain record-derived ADRs with a unified diff by default. Accepted,
superseded and deprecated ADR/constraint decisions become documents; proposed/rejected
records stay out. A fixed footer retains complete accepted, unclosed explicit evidence,
source pointers, status, history, anchors and domain intent. No inferred architectural
coverage, automatic prose synthesis or retrieval policy change.

| Flag | Behavior |
|---|---|
| `--db` | store path; `SIDEGRAPH_DIR` preferred, deprecated `SIDEGRAPH_DB` retained |
| `--profile` | export settings from a flow profile; default `generic-adr` |
| `--out` | override the profile directory, otherwise below the store's parent |
| `--template` | UTF-8 body template, regular file up to 64 KiB |
| `--filename` | safe flat pattern containing `{id}`, optionally `{number:04d}` |
| `--write` | explicitly apply a conflict-free plan; absent means no output writes |
| `--json` | changes/diffs, advisory states, warnings and write-completion flags |

Manual additions after the managed region survive. Editing generated prose/ownership
causes a conflict, preserving the file; any planned conflict prevents all writes.
Existing filenames/numbers are stable; no generated history is deleted. Symlinks,
nonregular targets and source-store overlap are refused. Existing files are replaced
atomically, but an I/O/race failure can leave earlier writes or a partial newly created
file: inspect `applied` and `partial_write_possible` before retrying.

Export never opens Store, migrates it, or updates source/index/graph files. Drift is
report-only and can be unknown, including for unopened WAL indexes. Both import and
bootstrap skip generated projections; importing exported ADRs does not create fresh
memory. Exit 0 for successful preview/write (including an admitted empty population), 2
for plan conflicts (reported, nothing written), 1 for invalid input/store or operational errors. See the
[ADR export guide](../guides/adr-export.md) for formats, custom templates, source tracing,
conflict recovery, drift limits and round-trip semantics.

## `sidegraph-export-okf`

```bash
sidegraph-export-okf                      # writes ./okf-bundle/
sidegraph-export-okf --db .sidegraph --out /tmp/bundle
```

Projects the decision store into an [Open Knowledge Format v0.1](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf)
bundle — a directory of markdown concept files with YAML frontmatter whose cross-links
form a graph — so any OKF-aware agent or tool can read Sidegraph's decision memory
without knowing anything about the store format or MCP. Strictly **one-way**: the bundle
is a derived artifact (like `sidegraph-viz` output); the store stays the source of truth.
There is no importer and never will be.

What lands in the bundle:

- `decisions/` and `facts/` — every **ratified** record, full append-only history:
  superseded, rejected, and deprecated records ship too, with status/validity in
  frontmatter and `Supersedes` / `Superseded by` links in a `# History` section. "Tried
  before, abandoned because…" is the product; the export doesn't hide it. The one thing it
  does hide is unratified `proposed` drafts — those have not entered the shared memory yet,
  so they are never published (proposed domains are dropped the same way).
- `domains/` — one concept per slug, with parent links and an `# Anchored records`
  backlink section. The page shows the slug's current row: a row loses to every row of its
  slug that has no later revision under that slug, following supersession through any slug,
  and among the rest the newest id wins.
- `entities/` — only entities actually referenced by an exported anchor; each page lists
  every decision/fact anchored to it. Bindings to `domain:*` entities link to the domain
  page instead; volatile `community:*` bindings are not exported at all.
- `index.md` per directory (progressive disclosure) and a root `log.md` chronology.

Output is **deterministic** — the same store exports byte-identically, so the bundle can
be committed and diffed. `--out` (default `okf-bundle`) is only ever replaced when it is
empty or carries the `generator: sidegraph` marker from a previous export; any other
non-empty directory is refused, and so is a symlinked `--out`. A previous export is
replaced only after the new bundle is complete, so a failed write leaves it intact. A
mount point, a `--out` that is the current directory, an unwritable or non-directory
parent, or a previous export that cannot be renamed aside is written in place instead, and a
write failure there can leave a partial export. A killed export can leave `.<out>.okf-new-*`
or `.<out>.okf-old-*` beside `--out` (the repo root for the default `--out`). The `-old-`
one holds the previous export: if `--out` is missing, rename it back; if `--out` already holds
the new bundle, delete it. Exit `0` on success, `1` on an operational error
(uninitialized store — never auto-created — a store that cannot be opened or whose path
leaves its repository through a link, printed as
`store not readable (<path>): <error>` on stderr, or a refused/unwritable out dir or its
parent).

## `sidegraph-stats`

All of this is local. The counts come from `.sidegraph/index.db`, which is gitignored and
never leaves your machine; Sidegraph makes no network calls. Turn recording off with
`SIDEGRAPH_TELEMETRY=off` — pruning keeps running when it is off, so opting out strictly
reduces what is kept.

```bash
sidegraph-stats [--db PATH] [--window DAYS] [--graph PATH] [--json]
```

One screen of usage statistics, read-only: how often memory was asked for, how much of the
code being worked on has memory anchored to it, what the store holds, and how the anchors are doing.
An additional **DELIVERY** section (`delivery_evidence` in JSON) reports observed MCP
outcomes and prepared hook blocks separately: occurrences, actual record placements, anchor relations,
retained unique records, status/kind at emission, comparable ranker populations and bounded
retention metadata. It is not added to legacy activation or `showings`. Missing optional
tables mean unavailable evidence, not zero; with telemetry off the JSON field is `null`.
Capacity-eviction counts cover this index's recording lifetime, not just the requested
window. Older writers, failed writes and host receipt remain unknown, and hooks have no
all-attempt denominator. See [delivery evidence](store-format.md#delivery-evidence-derived-index-only)
for exact surfaces, units, privacy and caps. This read-only command never migrates the ledger.

A **HOOK RUNS** section (`hook_runs` in JSON) counts runs of the delivering hooks recorded
in the window. The population includes delivery attempts that found no index. For each hook, it
shows the total, the number that delivered and the number a lock cut short.
"A record was bound on N" counts the runs that delivered plus the runs that held a record
back (already delivered to that agent, the ten-file cap, an index not synced since its
rebuild). This total is the denominator of the delivered count beside it. It counts only
runs the log explains, starting from the hook's first
line that carries a cause ("since <date>" when the window also holds older runs), and it
is left out while lines without a cause are still being written. "Other runs" lists the
rest by cause. "no index yet" identifies runs that found no index. "cause unknown" counts
runs whose cause could not be read without waiting for the index lock. These causes sit
outside the delivered share. The section is absent when the log has no line in the window
and with `SIDEGRAPH_TELEMETRY=off`. Calls that stop before delivery, such as a pattern-only
Grep, are outside the logged population.
`--json`: `hook_runs.hooks.<hook>` with `runs`, `delivered`, `partial`, `lock`, `error`,
`empty` (cause to count), `delivered_with_causes` and `causes_since`. For example:

```text
HOOK RUNS   runs from the log, last 30 days
            PreToolUse: 8,168 runs; delivered on 353 (3 cut short by a lock)
              a record was bound on 2,580 since 2026-11-13: delivered 350 ·
              already delivered 1,200 · ten-file cap 330 · not synced 700
              other runs: no anchor 3,100 · no current record 432 ·
              cause not recorded 2,044 · cause unknown 5 · lock 3 · error 1
            SessionStart: 134 runs; delivered on 120
              other runs: duplicate start 14
            SubagentStart: 38 runs; delivered on 30
              a record was bound on 38: delivered 30 · not synced 8
```

It states what was **shown, asked and touched** — never what was improved, prevented, saved
or caused. A journal cannot separate "memory sent the agent there" from "the agent was going
there anyway", so no line of the report claims an effect.

- `--db PATH` — the store **directory**; resolved like every other command (see the top of
  this page). The command reads `<store>/index.db` and never creates or rebuilds it. It never
  opens the store, so a legacy single-file `*.db` path exits `1` for want of an `index.db`.
- `--window DAYS` — how many days of journal to report on. Default `30`, which is also how
  long the journal is kept (older rows are pruned at each `SessionStart`), so a larger value
  reports what is still held and no more. Must be a positive whole number: a number out of range (`0`, a negative or one too large to date)
  exits `1` before any path is touched, and a value that is not an integer at all is an argparse
  usage error that exits `2`.
- `--graph PATH` — the Graphify `graph.json`, read only to size the graph and to compare the
  commit it was built at with `HEAD` (a few bounded, read-only git calls), default
  `$SIDEGRAPH_GRAPH` or `graphify-out/graph.json`. The default resolves against the
  STORE's project root (so a store elsewhere is not measured against whatever graph sits
  beside your shell); a path you type resolves against the shell's directory. A graph that is missing or unreadable is
  stated in the report, not an error.
- `--json` — print the same report as one JSON object and nothing else (on an operational error (exit `1`) it prints `{"error": <message>}` instead, the message also on stderr). The text and the JSON
  are two renderings of one computation, so the numbers cannot disagree, and so do their
  absences: where the text withholds a figure because its source is absent, the JSON carries
  `null` for it, never a zero. That is `activation` and `retained_days` with recording off (as
  are `reach.files_touched`, `files_touched_with_memory`, `busiest_seeds` and
  `memory.no_recorded_showing`; `activation.hook_showings` is inside `activation`);
  `activation.degraded`, `dropped_for_budget`,
  `renders_with_abandoned` and `self_reported_intents` when the window holds no lookup at all;
  `activation.degraded` and `dropped_for_budget` also when the window holds only
  lookups that apply no relevance budget (`drill_down` and the listing tools); `retained_days` for a window that holds nothing of an older journal; and
  `graph.nodes`, `files` and `communities` when there is no readable graph. A zero that was
  measured stays a zero: an empty journal, a built graph with no nodes. The graph's state against
  `HEAD` is four more fields under `graph`: `freshness` (`"fresh"`, `"stale"` or `"unknown"`),
  `built_at` (the full build commit), `commits_behind` and `stale_files`; all are `null` when
  there is no readable graph. When the comparison could not be made (`freshness` is
  `"unknown"`), the other three are `null` too. `commits_behind` is also `null` for a build
  commit outside `HEAD`'s history. They are Provisional like the rest of this report: they may gain fields.
  `health` is a list of `{"check", "severity", "summary", "fix"}` objects, one per problem the
  integrity checks found that is `broken` or `degraded` (see **HEALTH** below), in the order the
  checks run; an empty list means none. It is never `null`.
  `cited_back` is the object behind **CITED BACK** below: `sessions` (`population`, `read`,
  `no_transcript`, `unreadable`, `no_reader`, `over_budget`), `channels` (`session_start`,
  `pre_tool_use`, `subagent_brief` and `mcp`, each `{"sessions_visible", "placements", "cited"}`,
  with `asked_by_id` and `by_tool` in every one that is not `null` (`0` and `{}` outside `mcp`),
  or `null` when no read transcript can show the channel), `read_bytes` and `budget_bytes`. It
  is `null` with recording off, when the index is behind the store files, and when no reader
  was available.

Example, from this repository's own store (the numbers are that store's, on the day it was
run):

```
Sidegraph · sidegraph                              window: 30 days (12 retained)

HEALTH      ok
ACTIVATION  memory was asked in 24 of 71 sessions
            every one of those got records back
            47 sessions touched files without asking
            226 showings (repeats counted), ~9 per session that got any
            140 record showings delivered by hooks (repeats counted)
            budget and tried-and-abandoned counts: not recorded yet
REACH       282 files touched, 38 with memory anchored to them (13%)
            asked about most, all time: src/sidegraph/store.py ×12 ·
              src/sidegraph/capture.py ×9 · tests/test_ratify_policy.py ×8
            silent domains: Implementation Plans — no record is bound to it

MEMORY      accepted: 212 decisions · 118 facts · 17 domains
            no recorded showing, all time: 230 of 330 decisions and facts (70%)
            36 more kept as history
            in this window: 49 accepted (4 automatically), 5 rejected
GRAPH       9,390 nodes · 541 files · 534 communities
ANCHORS     2,418 live · 3 degraded · 61 orphaned → sidegraph-doctor
```

The `CITED BACK` block sits after ACTIVATION and before DELIVERY (before REACH when there is no
DELIVERY block). An example of its shape (illustrative
figures, not this store's):

```
CITED BACK  ids quoted back later in the same session (a lower bound)
            MCP: 81 of 246 record placements (33%)
            PreToolUse: 12 of 900 (1%) · subagent brief: 3 of 400 (1%)
            SessionStart: no record placed
            transcripts read for 112 of 241 sessions; 129 have none recorded
```

What each block answers. HEALTH is first because it says whether the rest can be trusted;
activation follows, as the question the other blocks build on:

- **HEALTH** — does Sidegraph need attention? The same integrity checks that SessionStart runs
  (see [troubleshooting](../guides/troubleshooting.md)), run against this command's own read-only
  snapshot of the index. `ok` when none of them found a `broken` or `degraded` problem. One
  problem reads `<summary> → <fix>`, for example `code graph stale → graphify update .`. Several
  read `<n> problems: <the first summary> → <its fix>; all: sidegraph-doctor`, and a line wider
  than the screen hangs the arrow and the command on their own line, like the stale-graph line
  under GRAPH. Advisory problems stay where they already show (MEMORY, ANCHORS, GRAPH). A check
  that cannot run (no readable graph, an index behind the store files) adds nothing: `ok` here
  means "nothing found", and `sidegraph-doctor` says what it skipped.
- **ACTIVATION** — did memory get asked for at all? A session counts as having *asked* when the
  journal holds a memory lookup for it: `get_task_context`, `query_decisions`, `drill_down`,
  `find_entity`, `get_entity_history`, and `retrieve_decisions` or `list_facts` when the call
  names a filter (`status`, `kind`, `files`, `query` or `ids`, and `supports` for facts; the
  no-filter overview is a glance at the store, not a question, and is not counted);
  sessions that touched files and never asked are counted separately, and so is a session that
  asked and got nothing back (no record shown against a file, and no lookup that placed a
  record: a global-scope decision, or a fact bound to no file, has no file to be shown
  against, and still counts as delivered). A **showing** is one record, a decision or a fact,
  placed in one lookup's result, so the same record shown in six sessions is six showings, and
  one placed by two lookups in a session is two; the count is not of distinct records, which
  is why the line says `repeats counted` and why it must not be divided by the
  `decisions and facts` figure in MEMORY. It comes from the lookups' own journal wherever a
  session has one; a session recorded before that journal existed is counted from the records
  it was shown against files, one each. In `--json` it is
  `activation.showings`. A **record showing delivered by hooks** is one record the PreToolUse
  hook put in front of the agent without being asked, in the block before a file read or edit or
  in a subagent's brief; the line is printed only when there is one, repeats are counted, and it
  is kept apart from `showings` on purpose (those are lookups' results). In `--json` it is
  `activation.hook_showings`. `shortened to fit the budget` and `dropped by it` are kept apart
  on purpose: a record that shrank to a shorter line and one that did not fit at all point at
  different fixes. `lookups included something already tried and abandoned` counts lookups
  whose result held at least one record with a non-empty `rejected` field or one that has been
  superseded; a lookup with both counts once. A lookup that no session could be named for (a
  host that does not announce its session, with several sessions of its family live) is
  journaled as `unattributed`. Those calls are in none of the session counts, so the screen
  qualifies them: the first line reads `memory was asked in at least 24 of 71 sessions`, the
  touch-only line reads `up to 47 sessions touched files without asking`, and a third line
  gives the count, `(12 retrieval calls could not be attributed to a session)`. In `--json`
  it is `activation.unattributed_calls`, `0` when every call was attributed (the lines then
  read as in the sample above).
- **CITED BACK** — of the records Sidegraph delivered, how many had their id quoted back later in
  the same session? It reads the host's own transcript files, on your machine, read-only.
  Each delivery channel gets a line: `MCP` (a memory tool's answer; `by_tool` in `--json` has
  it per tool), `PreToolUse` (the block before a file read or edit), `subagent brief` and
  `SessionStart`. A **placement** is one record in one delivery, the unit of a showing; a
  record is **cited** when its id (the first ten characters are enough, the short form agents
  write in tables) appears in text the agent wrote later in the same transcript file: its
  replies, its thinking when the host kept it, and the inputs of its tool calls other than
  shell commands and Sidegraph's own tools. It is a **lower bound**. An agent that follows a
  record without quoting its id is not counted, and a quotation shows the record was seen, not
  that it changed anything. A record a call named by id (`retrieve_decisions` with `ids`) is not
  a placement, since the caller already held its id (`asked_by_id` in `--json`), and neither is
  a record re-sent as a pointer (`[sent earlier]`). A line reads `MCP: 81 of 246 record
  placements (33%)`; the percentage appears only once the report is past the floor ACTIVATION
  uses, below it the counts stand alone. A visible channel that placed nothing reads `no record
  placed`, never `0%`; a channel no read transcript can show reads `not visible in these hosts'
  transcripts` (`null` in `--json`). Claude Code transcripts show all four channels; Codex and
  Grok show `MCP` only (Codex calls made inside its `exec` JavaScript wrapper are not seen, so
  its figure is lower still); Muse has no reader. The last line, `transcripts read for R of P
  sessions`, names the largest class that could not be read: `have none recorded` (no path was
  recorded: an older Sidegraph, a host that sends none, or recording off at that start),
  `left out by the reading bound`, `could not be opened`, or `are in a format not read`. A
  session of a host this version does not read that does not fit the bound is counted as left
  out by it, not as a format not read. A session without a readable transcript adds nothing to
  any figure: unknown is never a zero.
  Reading is bounded to 2 GiB of transcript per run, newest sessions first, a session whole
  or not at all, and only the `.jsonl` files whose paths `SessionStart` recorded (and a Claude
  session's subagent transcripts beside them) are opened. The report holds counts only. With
  recording off the block reads `recording is off; not computed`; when the index is behind the
  store files it is left out, since a count from an incomplete set of record ids could cite the
  wrong record.
- **REACH** — of the files touched in the window, how many have memory (a decision or a fact) anchored to them,
  which areas were asked about most, and which accepted domains have no record bound to
  them.
- **MEMORY** — what the store holds. `no recorded showing` counts accepted decisions and facts
  that the running showings counter has no entry for; a record a lookup rendered and a record the
  PreToolUse hook printed both count as shown. That is an absence of a record, not a
  finding that the record was never shown: a showing while `SIDEGRAPH_TELEMETRY=off`, or one
  lost to a recording error (the server swallows those rather than fail a lookup), is not in
  the count. The inventory counts accepted records only, and history
  (records that were superseded, rejected, deprecated or dropped) is a separate line. The last line is the accept/reject verdicts that
  fell in the window; `automatically` is the part stamped by an auto-ratification policy.
  In `--json` the same figure is `memory.no_recorded_showing`.
- **GRAPH** and **ANCHORS** — the size of the code graph, and how many anchors are live,
  degraded or orphaned. Degraded or orphaned anchors end with a pointer to
  [`sidegraph-doctor`](#sidegraph-doctor). A graph built at a commit `HEAD` has moved past,
  with a file it should hold changed or added since, gets a continuation line under the
  counts, for example `stale: 314 commits behind HEAD, 258 files changed → graphify update .`
  (the command moves to its own line when the first part is wide; a build commit outside
  `HEAD`'s history reads `stale: built outside HEAD's history, 1 file differs`). A fresh graph,
  and one that could not be compared, add nothing. The same comparison backs the `graph-stale`
  finding in [`sidegraph-doctor`](#sidegraph-doctor).

Lines the report will not invent:

- **Too little data.** With no sessions at all the activation block says `no sessions
  recorded yet`. With at least one session but below 5 sessions or 3 days of retained
  journal in the window, it says `too little to summarize yet — N sessions over M days` and
  prints no ratio anywhere. A store that is a few hours old has no meaningful percentage to
  show. This floor is a guess, not a measured threshold.
- **Recording off.** With `SIDEGRAPH_TELEMETRY=off`, nothing derived from the journal is
  printed, the header drops its `(N retained)` figure, and the report says recording is off. Lines that come from the store's records
  (inventory, history, verdicts, silent domains) are unaffected.
- **Index behind the store files.** After a `git pull` or a hand edit changes committed
  records, `index.db` still describes the old ones until something opens the store (a session
  start, or `sidegraph-init`). The command never opens the store, so it compares the index's
  own per-file record (`canonical_stat`) with the files on disk and, when they differ, prints
  no figure derived from the records: MEMORY and ANCHORS read `not shown: the index is behind
  the store files`, and REACH says which of its figures are not counted. The journal-derived
  lines are unaffected. `--json` carries `"index_stale": true` and `null` for those figures.
- **Binding statuses not computed.** A fresh index can still have binding statuses waiting for
  `sidegraph-sync` after reload. In that state, ANCHORS reads `not computed for current graph →
  sidegraph-sync`; no anchor counts are shown, while MEMORY and REACH inventory remain available.
  `--json` carries `"anchors": null`, `"binding_statuses_computed": false` and
  `"index_stale": false`. When both conditions apply, canonical file staleness takes precedence
  in the text; `binding_statuses_computed` is false without implying that volatile state alone
  caused the omission.
- **Budget and abandoned counts not recorded.** Once the report is past the floor above, when
  the window holds no render-journal record, the budget lines are replaced by the single line
  `budget and tried-and-abandoned counts: not recorded yet`. A zero there would read as a
  measurement, and nothing was measured. A window whose only lookups are `drill_down` calls
  is a narrower case: a drill-down delivers records and applies no relevance budget, and
  neither do the listing tools, so the screen reads `budget counts: not recorded yet` and still prints how many lookups included something
  already tried and abandoned, which a drill-down does have.
- **A narrowed window over an older journal.** `--window 7` over a journal whose only rows are
  20 days old holds nothing in the window and something outside it. The screen then says
  `no sessions recorded in this window` (and `not recorded in this window` for the budget
  line) instead of `recorded yet`, and the header drops `(N retained)`, which would read as an
  empty journal. `--json` carries `activation.outside_window`.
- **Which lookups leave a row.** `get_task_context` and `query_decisions` are budgeted renders.
  `drill_down`, `retrieve_decisions` and `list_facts` with a filter, `find_entity` and
  `get_entity_history` each leave one row without a budget, so the reversal hunt that
  `check-plan` runs (`retrieve_decisions` over superseded and rejected records) is reflected
  in the asked and showing figures. `find_entity` returns no record bodies, so it asks and
  shows nothing. `query_structure`, the no-filter overviews and a call that fails leave no row.
  Listing lookups count in `showings` but do not feed `no recorded showing` or
  `sidegraph-doctor`'s `never-surfaced`, which still see only lookups that render and hook
  deliveries.
- **Windowed and all-time.** The header window cuts the session and file counts. `asked about
  most` and `no recorded showing` are running totals kept outside the window, and the report labels
  them `all time`.

**Exit codes:** `0` on success — a store with no activity still exits `0`, the silence is the
output; `1` on an operational error (the message is on stderr): a non-positive or unrepresentable `--window`, no store
index at the resolved path (run `sidegraph-init` first — a fresh clone has the committed
records but not the derived index, and `sidegraph-init` rebuilds it), an index SQLite cannot
read, an index or store directory the process may not search (`cannot read the store index`,
not "no store index"), a record directory it may not list or search, or one that a symlink
loop or an I/O error stops (`cannot read the store`, naming that directory or file), a store whose format marker refuses this version
(`cannot read the store (<dir>): This store requires Sidegraph >= X.Y.Z; this is A.B.C.`),
a store path that leaves its repository through a symlink or a junction
(`cannot read the store (<dir>): leaves its repository through a link to <target>: <dir>.
Sidegraph does not follow it.`, checked before anything behind the link is read),
or a record row in it that does not parse (the message names the index
file, the table and the record id). An index from before the render journal, and a graph that is missing or unreadable, are
not errors.

The `/sidegraph:stats` skill runs this command and shows its output verbatim. The
`intent` argument on `get_task_context` and `query_decisions` (see
[`mcp-tools.md`](mcp-tools.md#get_task_context)) is recorded for these statistics only. It
appears in `--json` as `activation.self_reported_intents` (lookups in the window per label,
most used first; a lookup that passed none is not counted; `drill_down`, `retrieve_decisions`,
`list_facts`, `find_entity` and `get_entity_history` are labels the server writes for its own
lookups and are not counted here, and a caller cannot pass them; `null` when the
window holds no lookup) and never on the screen: a prompt
can always forget to pass one, so the counts are self-reported, not a census.

## `sidegraph-prepare-commit-msg`

```
sidegraph-prepare-commit-msg <message-file> [<source> [<sha1>]]
```

Not something you run directly — it's wired up as git's own `prepare-commit-msg` hook
(see [`reference/git-bindings.md`](git-bindings.md) for installation, both raw-git and the
`pre-commit` framework). Takes git's one to three positional arguments and no options except
`-h`/`--help`, which prints the usage and exits `0`; any other option, or a fourth argument,
is reported on stderr, touches nothing, and still exits `0`, so a stray `args:` entry in a
`pre-commit` config never fails `git commit`. git invokes it with the
message-file path plus git's own `<source>`/`<sha1>` positional args. The `pre-commit`
framework passes only the message file; with exactly one argument the hook reads `<source>`
from the environment variable `PRE_COMMIT_COMMIT_MSG_SOURCE` (unset or empty means absent),
where the framework puts it. With two or three arguments the arguments win. Comments candidate
`Sidegraph-Decision:` trailers into the commit message template — captured-this-session
records plus decisions anchored to files you've staged — for you (or your agent) to
uncomment; never auto-appends one. Acts only when `<source>` is absent (a plain `git
commit`) or `template`; every other source, and any internal error, leaves the message
file untouched. It always exits `0`, opens `index.db` read-only with a short lock timeout,
and checks a two-second deadline between collection stages. That deadline is fail-open
best effort, not a hard process kill: one already-running bounded git/SQLite operation may
finish after it.

## `sidegraph-blame`

```
sidegraph-blame <file> [--range A,B] [--db PATH] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `--range A,B` | whole file | blame only lines A through B (`git blame -L A,B`) |
| `--db` | shared store-path resolution | canonical Sidegraph store directory |
| `--json` | off | print the hunk/record table as one JSON object to stdout; on an operational error (exit `1`) it prints `{"error": <message>}` instead, the message also on stderr |

`git blame`, joined to the decisions and facts each hunk's commit carries — see
[`reference/git-bindings.md`](git-bindings.md) for the join mechanics (commit trailers +
`provenance.commit`), the output cap, and a worked example. Read-only over records: opens
the store's index read-only and never writes to it; a missing or unreadable store degrades
every hunk to unresolved records rather than failing. A store that requires a newer
Sidegraph is not read either: one stderr line says so and no record is joined. Exit `0` on success (including when
every hunk is unresolved), `1` on an operational git failure (not a git repo, unknown
file/range, git not installed, or a malformed `--range`).
