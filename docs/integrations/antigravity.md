# Antigravity CLI

[Glossary](../concepts/glossary.md)

On Google's Antigravity CLI (`agy`), the Sidegraph plugin gives the agent:

- **the decision tools**, through the bundled MCP server;
- **the shared skills**, such as `check-plan`, `explain-why` and `record-decision`;
- **the session map**: a SessionStart hook shows the project's memory map when a conversation
  starts.

Antigravity's hooks cannot add text to a tool call, so there are no records on file reads, no
subagent brief and no capture reminder. Call the tools yourself before you read or change code
(`retrieve_decisions`, `get_task_context`), and capture decisions with `propose_decisions`.

Install `uv` (0.6.10 or newer), Git and `python3` first. The hook runs with `python3`. The
plugin was checked on macOS; Windows is not supported yet.

## Ratification policy

agy does not read `.claude/settings.json`, so a policy that `sidegraph-init` commits there does
not switch auto-ratification on. Set `SIDEGRAPH_RATIFY_POLICY` in the environment you start
`agy` from. A stricter policy committed in the project still caps it.

## Install

```bash
agy plugin install https://github.com/SantyagoSeaman/sidegraph/tree/main/plugin/sidegraph
```

This installs the plugin for every project you open with `agy`. Start a new conversation in
your project afterwards.

## How it finds your project

agy starts a plugin's MCP server in the plugin's own folder. Before its first tool call, the
server asks agy for the workspace folder (the MCP `roots` request). It then moves to the top
level of that folder's Git repository and uses the `.sidegraph/` store there. If agy names no local folder, the tool call fails with an error
that says so, and the next call asks again: the server never falls back to the plugin folder.
The SessionStart hook starts from the conversation's working directory and moves to the same
Git top level, so the map and the tools read the same store.

## Check it

Start `agy` in your project directory and ask:

```text
Call the sidegraph list_domains tool and tell me how many domains it returned.
```

A new conversation also shows the Sidegraph memory map at its start. The map is missing when
the project has no `.sidegraph/` store. Run the `setup` skill first in that case.

## Updating

Run the same `agy plugin install` command again after a Sidegraph release, then start a new
conversation. The plugin pins an exact Sidegraph version, so a new release reaches you only
through a reinstall.

## Uninstalling

```bash
agy plugin uninstall sidegraph
```
