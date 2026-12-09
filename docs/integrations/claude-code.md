# Claude Code integration

> **Start here:** Install the host plugin, start a new session in your repository, then [verify it](../guides/verifying-your-setup.md). [Glossary](../concepts/glossary.md).

The deep dive on how Sidegraph wires into Claude Code. For the copy-paste happy path, see
[`getting-started/claude-code-setup.md`](../getting-started/claude-code-setup.md).

## Manual MCP registration

This is the non-plugin install: the plugin below registers the server for you. Add to the target
repo's `.mcp.json` (create it if absent):

The commands below run the latest release. For durable environments, name the version; see
[pinned releases](../getting-started/installation.md#mutable-development-references).

```json
{
  "mcpServers": {
    "sidegraph": {
      "command": "uvx",
      "args": ["--from", "sidegraph", "--python", "3.13", "sidegraph-mcp"],
      "env": { "SIDEGRAPH_DIR": ".sidegraph", "SIDEGRAPH_GRAPH": "graphify-out/graph.json" }
    }
  }
}
```

Or via the CLI — carry both env vars so this setup lands on the same store path as every
other setup path (manual, plugin, Codex):

```bash
claude mcp add sidegraph -s project --env SIDEGRAPH_DIR=.sidegraph --env SIDEGRAPH_GRAPH=graphify-out/graph.json -- uvx --from sidegraph --python 3.13 sidegraph-mcp
```

**From a source checkout** (contributors — see
[installation: from source](../getting-started/installation.md#option-d--from-source-contributors)),
replace the `uvx --from sidegraph --python 3.13` invocation in either form above with `uv run --project
/ABSOLUTE/PATH/TO/sidegraph sidegraph-mcp`.

To pin an exact version (see
[installation: pinned releases](../getting-started/installation.md#mutable-development-references)),
replace `X.Y.Z` with a release:

```bash
claude mcp add sidegraph -s project --env SIDEGRAPH_DIR=.sidegraph --env SIDEGRAPH_GRAPH=graphify-out/graph.json -- uvx --from 'sidegraph==X.Y.Z' --python 3.13 sidegraph-mcp
```

```json
{ "mcpServers": { "sidegraph": { "command": "uvx", "args": ["--from", "sidegraph==X.Y.Z", "--python", "3.13", "sidegraph-mcp"], "env": { "SIDEGRAPH_DIR": ".sidegraph", "SIDEGRAPH_GRAPH": "graphify-out/graph.json" } } } }
```

## Hooks in detail

The session starts with this introduction.

> Before you search or read files to answer a question about this project or to plan a
> change, call retrieve_decisions(query="…") with a few words that name the topic.
>
> Sidegraph is a plugin that keeps this project's decision graph: decisions, rejected
> alternatives and gotchas, anchored to the code and shared by sessions and agents. Use it to
> learn why things are the way they are before you change them, and to record what you learn.
>
> Read: For files or symbols you are about to change, call get_task_context(files=[…]) with
> repo-relative paths, or get_task_context(entities=[{"name": "…"}]) when you know a symbol's
> name and not its file; there is no need to search for the path first. Before a non-trivial
> change, run the sidegraph check-plan skill if it is available.
>
> Record: call propose_decisions for a choice you made, an approach you abandoned or a trap you
> found; call supersede_decision when a record became false.
>
> If a tool is listed only by name, load it first.

SessionStart gives the initial map. PreToolUse supplies records when a supported file read or edit runs. SubagentStart introduces the lookup tools. Stop reminds an agent to capture durable learning after substantial work. See [real output](../reference/examples.md).

See the [detailed contract](../reference/host-wiring.md#hooks-in-detail).

## Plugin install path

Sidegraph ships a Claude Code plugin + marketplace manifest **in the repo itself** — this is
the recommended install path:

```
/plugin marketplace add SantyagoSeaman/sidegraph
/plugin install sidegraph@sidegraph
```

The plugin supplies the MCP tools, skills and four hooks together. On native Windows, install Git for Windows so Claude Code can run the hook commands through Git Bash. See [launcher details](../reference/host-wiring.md#plugin-launchers).

### Updating the installed plugin

The marketplace and plugin retain the `sidegraph@sidegraph` identity, so existing installs
need no layout migration. Follow [Update an existing plugin](../getting-started/claude-code-setup.md#update-an-existing-plugin)
to refresh the marketplace, update the plugin at its installed scope, and start a new
session or use `/reload-plugins`. Review the host's update summary and approval prompts before continuing.

The plugin launches the published package at its own version, `uvx --from sidegraph==X.Y.Z
--python 3.13 <entry point>`, and that package pins every one of its dependencies exactly. The
Sidegraph version therefore changes only when the plugin does: a session start does not pick up a
newer release, so update the plugin to get one. When a newer version is already installed on the
machine, because another project or install scope was updated, SessionStart says so and names the update commands
([`version-skew`](../guides/troubleshooting.md#version-skew)). It cannot know of a release the
machine has not fetched. The first session after an update installs the new
version's dependencies, which downloads them once (and, on a machine without Python 3.13, a
uv-managed CPython 3.13); later starts need no network. The plugin needs uv 0.6.10 or newer, and
installs made before 0.25.0 keep launching from `main` until they are updated. A running session keeps the skills and manifests it loaded. Third-party
marketplace auto-update is off by default, so enable it deliberately or use the explicit update
commands. If a store was raised to a newer Sidegraph than your plugin, the hooks and the server
refuse it until you update the plugin. See
[troubleshooting](../guides/troubleshooting.md#the-plugins-first-start) for what a failed start
looks like.

## Environment variables

Claude Code can receive an experimental SessionStart briefing alongside the project map.
Its eight blocks are off by default and each has a `SIDEGRAPH_BRIEFING_*` flag that enables it
when set to exactly `on`. A small pilot before release did not establish a reliable benefit.
See the flag list, budgets, index gates and that result in the
[hooks reference](../reference/hooks.md#sidegraph-session-briefing).

| Variable | Default | Meaning |
|---|---|---|
| `SIDEGRAPH_DIR` | `.sidegraph` | Path to the decision store directory (per-record files and, once packed, shard files; git-committed). Point it at a path inside the target repo, e.g. `.sidegraph`, so it can be committed as the repo's memory. `SIDEGRAPH_DB` is honored for back-compat (deprecated) — see [`reference/configuration.md`](../reference/configuration.md#store-path-resolution). |
| `SIDEGRAPH_GRAPH` | `graphify-out/graph.json` | Path to Graphify's output graph, read-only. |
| `SIDEGRAPH_CAPTURE_NUDGE` | unset | Set to `off` to disable the `Stop` hook's block-to-distill nudge entirely (no other value has any effect). |
| `SIDEGRAPH_GREP_NUDGE` | unset | Set to `off` to turn off `PreToolUse` delivery of records at the point of reading, on every tool including Bash (no other value has any effect; touch recording is separate). It does not touch the records added to a subagent's brief on an `Agent` call: that is `SIDEGRAPH_AGENT_BRIEF`. |
| `SIDEGRAPH_RATIFY_NUDGE` | unset | Set to `off` to disable the `SessionStart` pending-ratification line entirely (no other value has any effect). |
| `SIDEGRAPH_SUBAGENT_BRIEF` | unset | Set to `off` to disable the `SubagentStart` memory brief entirely (no other value has any effect). |
| `SIDEGRAPH_AGENT_BRIEF` | unset | Set to `off` to stop the `PreToolUse` hook adding records to a subagent's brief on an `Agent` call (no other value has any effect; on by default). In Claude Code's auto mode (`permission_mode: auto`) the hook leaves the call unchanged whatever this says. |
| `SIDEGRAPH_MEMORY_HELPER` | unset | **Experimental.** Set to exactly `on` to have the agent start the [memory helper](#memory-helper) before it changes code. |
| `SIDEGRAPH_AUTO_ACCEPT` | unset | **Deprecated** (use `SIDEGRAPH_RATIFY_POLICY=auto-all`; SessionStart and `sidegraph-doctor` warn when it is set in their environment; `propose_decisions` results carry a `deprecation` note while it is `on`). Set to `on` to land agent-proposed decisions/facts as `accepted` immediately, bypassing the ratification queue (no other value has any effect; domains are always exempt). See [`guides/capturing-decisions.md#4-auto-accept-opt-in`](../guides/capturing-decisions.md#4-auto-accept-opt-in). |

A relative `SIDEGRAPH_DIR` is anchored to the **launch directory**: `CLAUDE_PROJECT_DIR` for the
hooks, the working directory of the process for the MCP server and the CLI. On the host surfaces
(the hooks and the MCP server), a relative store that does not exist there is then looked up in the
parent directories, up to the repository's `.git` boundary (see
[Launching in a subdirectory](#launching-in-a-subdirectory)); the CLI never does. A relative
`SIDEGRAPH_GRAPH` is resolved against the project of the store `SIDEGRAPH_DIR` names (the store's
parent directory) by the CLI, the MCP server and the hooks. The `SIDEGRAPH_DIR` half is the crux of
the cwd caveat below.

## Memory helper

**Experimental, off by default.** The plugin includes an agent, `sidegraph:memory-helper`, that
searches the decision graph for the main agent. It tries several queries, reads what it finds in
its own context and returns at most two rules for the task at hand.

To turn it on, set `SIDEGRAPH_MEMORY_HELPER` to `on` in the `env` block of the project's
`.claude/settings.json` or `.claude/settings.local.json`, and start a new session:

```json
{ "env": { "SIDEGRAPH_MEMORY_HELPER": "on" } }
```

The SessionStart text then asks the agent to start the helper once per task before it changes
code, except for a comment or formatting fix. This replaces calling `get_task_context` and the
check-plan skill itself. Expect each such task to take some seconds longer and to use more tokens:
the helper runs on Sonnet. It has no tool that edits files or records; as in any session,
`get_task_context` may refresh anchors after the code graph was rebuilt. Without the plugin's agent
the text falls back to `get_task_context`. Leave `SIDEGRAPH_BRIEFING_PROTOCOL` off with the helper:
that block asks the main agent to search as well.

## The cwd caveat

A relative `SIDEGRAPH_DIR` is anchored to the launch directory: `CLAUDE_PROJECT_DIR` for the hooks
(the directory Claude Code was started in, not necessarily the repository root), `os.getcwd()` for
the MCP server and the CLI. With the default `.sidegraph` in the project, `SIDEGRAPH_GRAPH`
therefore also lands in the project. Where the relative store does not exist at that anchor, the
hooks and the MCP server look for it in the parent directories, up to the repository's `.git`
boundary (see [Launching in a subdirectory](#launching-in-a-subdirectory)); the CLI never does.
Anchoring to the launch directory is fine when Claude Code launches the MCP server/hooks with the
project directory as cwd — the common case for the manual `.mcp.json`/`.claude/settings.json` setup
above. It is **not guaranteed** for a plugin-distributed MCP server or hook, where cwd can differ
from the project root.

Two mitigations, both config-level (no source change needed to use them):

- **MCP servers**: `.mcp.json` supports a `"cwd"` field per server, but it is **not** part of
  Claude Code's documented MCP server schema (documented fields are `command`/`args`/`env`
  and a couple of transport-specific ones), so the plugin does not rely on it. Instead the
  published `.mcp.json` (sourced from `plugin/sidegraph/.mcp.public.json`) starts `uvx` on the
  plugin's version of the package directly, with no shell, and ends its arguments with
  `--repo-root`:
  ```json
  {
    "command": "uvx",
    "args": ["--from", "sidegraph==X.Y.Z", "--python", "3.13", "sidegraph-mcp", "--repo-root"],
    "env": {"SIDEGRAPH_HOST": "claude"}
  }
  ```
  `--repo-root` anchors the server to the project: `sidegraph-mcp` moves to
  `CLAUDE_PROJECT_DIR` when it is set, else to the git top-level of its cwd, else stays in its
  cwd. Because it needs no `sh`, the same entry starts on native Windows.
- **Hooks**: hook command entries have no `cwd`/`env` fields, so the public command passes
  `--repo-root` to the entry point, which moves to `CLAUDE_PROJECT_DIR` (else the git top-level)
  before it reads anything: `SIDEGRAPH_HOST=claude uvx --from sidegraph==X.Y.Z --python 3.13
  sidegraph-session-start --repo-root`. This is the content of
  `plugin/sidegraph/hooks/hooks.public.json`; the release renames it to `hooks.json`. The command
  sets no `SIDEGRAPH_DIR` or `SIDEGRAPH_GRAPH`, so the defaults apply unless your shell exports
  them, and no `UV_*` variable, so uv's own settings apply. The development variant runs the
  checkout the plugin was loaded from: `UV_PROJECT_ENVIRONMENT=.venv uv run --project
  "${CLAUDE_PLUGIN_ROOT}/../.." --package sidegraph --frozen --no-active`, also with
  `--repo-root`. Installs older than 0.25.0 still use the
  [shared launch-commit file](../reference/hooks.md#the-launch-commit-file) and a `cd` prefix.
  Keep the [command guard](../reference/hooks.md#the-command-guard) when adapting a launcher.


Belt and braces: the hook entry points themselves also anchor a relative `SIDEGRAPH_DIR` to
`CLAUDE_PROJECT_DIR` when Claude Code exports it, so even a hook invoked without `--repo-root`
(or, in an older install, without the `cd` prefix) resolves the store correctly; the graph then
follows the store. The MCP server's portable core
does not do this env-anchoring itself (it stays host-agnostic): the host-seam entry point
`sidegraph-mcp` does it when the plugin passes `--repo-root`, as above.

### Launching in a subdirectory

`CLAUDE_PROJECT_DIR` is the directory Claude Code was launched in, not the repository root: a
launch in `repo/pkg` gives `repo/pkg`. The hooks and the MCP server therefore anchor the relative
`.sidegraph` to `repo/pkg`. Where it does not exist there, they look for it in the parent
directories, up to the repository root (the nearest directory with a `.git` entry), and use the
first one found, so a launch in `repo/pkg` uses `repo/.sidegraph` and does not create an empty
second store. A store that exists in the launch directory still wins, which keeps a per-package
store working. Touches are recorded relative to the directory the store was found in (`pkg/a.py`),
the same as every anchor.

This applies wherever a subdirectory launch reads the plugin. A launch in `repo/pkg` does not read
`repo/.claude/settings.json` (measured with Claude Code 2.1.287), so a plugin enabled only there is
not active for it: enable it at user scope, or in the subdirectory's own `.claude/settings.json`.

A session that an older Sidegraph started in a subdirectory may have left a `.sidegraph` there. An
empty one is named by `SessionStart` together with the repository's store; remove it to use the
repository's. One that holds any record (a single proposed decision from an old capture is enough)
is not reported and keeps hiding the repository's store: review it with
`sidegraph-ratify --db <subdirectory>/.sidegraph`, record what matters again in the repository's
store, then remove the subdirectory's directory. A `.git` entry at your home directory is not a
repository root for the lookup, and the CLI does not search at all: from a subdirectory, pass
`--db`.

### `SessionStart` — `sidegraph-session-start`

See [the detailed contract](../reference/host-wiring.md#sessionstart--sidegraph-session-start).

### `Stop` — `sidegraph-stop`

See [the detailed contract](../reference/host-wiring.md#stop--sidegraph-stop).

### `PreToolUse` — `sidegraph-pre-tool-use`

See [the detailed contract](../reference/host-wiring.md#pretooluse--sidegraph-pre-tool-use).

### `SubagentStart` — `sidegraph-subagent-start`

See [the detailed contract](../reference/host-wiring.md#subagentstart--sidegraph-subagent-start).

### Silent degradation

Hook failures keep the host session running. SessionStart reports a store that cannot be opened. Follow that notice or reproduce a failed launcher in a terminal to inspect the error.

See [the detailed contract](../reference/host-wiring.md#silent-degradation).
