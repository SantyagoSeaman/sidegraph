# Retrieval

> **Start here:** Read the opening explanation, then follow only the detail needed for your current task. [Glossary](glossary.md).

The read path is multi-altitude, budget-bounded, and task-aware: a short map at session
start, a one-level-deeper walk on demand, and a precise, seeded pull when the agent is about to
do work. Implemented in [`src/sidegraph/retrieval.py`](../../src/sidegraph/retrieval.py); wired
into Claude Code via [`src/sidegraph/host/hooks.py`](../../src/sidegraph/host/hooks.py) and
exposed as MCP tools in [`src/sidegraph/server.py`](../../src/sidegraph/server.py). See
[mind model](mind-model.md) for why the altitudes exist at all.

## SessionStart TOC

The session map orients the agent with global mistakes, constraints and visible proposals.
Without a usable cache of accepted domains, the hook also shows the largest graph communities,
recorded decisions and known facts. Browse named domains in the Portal or with `list_domains`
and `drill_down`.

The hook opens with an introduction to reading and recording project memory.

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

The version line identifies the running package. Diagnostic lines indicate follow-up work. See [captured output](../reference/examples.md#sessionstart-map).

See [implementation details](../reference/retrieval-internals.md#sessionstart-toc).

### When the TOC goes live

See [details](../reference/retrieval-internals.md#when-the-toc-goes-live).

## `drill_down(domain_slug)` — the Axis-1 operation

Use `drill_down` when you know the named area but need its summary, members and decisions. For example, `drill_down(domain_slug="cache")` asks for the domain whose slug is `cache`. Unknown slugs return candidates rather than a guessed match. Use `list_domains` to find the names in your project.

See [implementation details](../reference/retrieval-internals.md#drill_downdomain_slug--the-axis-1-operation).

## `get_task_context`: seeded, budgeted, mistakes-first

Supply the files or entities for the task. The result puts the records of a symbol you name in `entities` first, or, when you name only files, the records bound to a file itself, then the known mistakes of the named files, then their decisions, facts and related records. Call `query_structure` with the same seeds for the map; `structure_budget` still sizes the walk that finds related records. If output is clipped, narrow the task or follow its hints.

For the scratch repository's `cache.py`, the memory excerpt is:

```text
## ⚠ Known mistakes & gotchas
- [gotcha] Include the project in cache keys: Build cache keys from both project and resource name. (context: Two projects can use the same resource name.) (rejected: Using the resource name alone allows cross-project collisions.) (id: 01M6EPVG29W7ZP4FG6H9G24X40)
```

Read the rejected alternative before editing. `[unratified]` means a proposal awaits a trust decision. `[drifted]` means its content needs checking against the current code. A record's visibility does not remove either qualification.


See the [detailed contract](../reference/retrieval-internals.md#get_task_context-seeded-budgeted-mistakes-first).


### Seeds

Pass a repository-relative file in `files`, or a symbol in `entities`: its name, with its file when you know it. A name alone is enough when one symbol holds it, so there is no need to search for the path first; a name that several symbols share is reported and not read. Example: `get_task_context(files=["cache.py"])`. A seed identifies the area you plan to inspect or edit.

See [the detailed contract](../reference/retrieval-internals.md#seeds).

### Char-based budgets

The response is bounded by character budgets. If a result says records were omitted, narrow the file list or request the omitted records explicitly.

See [the detailed contract](../reference/retrieval-internals.md#char-based-budgets).

### Ranking buckets, and why mistakes come first

Gotchas, lessons and constraints about the task come first, except that the records of a symbol you named in `entities` are placed before them. They explain approaches to avoid before the agent commits to a change. Directly anchored decisions follow before more distant related records.

See [the detailed contract](../reference/retrieval-internals.md#ranking-buckets-and-why-mistakes-come-first).

### Bucket C: domains and communities

Related records can come from the seed communities and nearby entities. Domain bindings
organize records for browsing in the Portal and with `drill_down`.

See [the detailed contract](../reference/retrieval-internals.md#bucket-c-domains-and-communities).

### Facts: inline evidence, and the Known-facts bucket

Facts preserve knowledge that the code cannot reconstruct, such as a measured external limit. They can support a decision or have their own anchors. A fact keeps its source so the agent can check the evidence.

See [the detailed contract](../reference/retrieval-internals.md#facts-inline-evidence-and-the-known-facts-bucket).

### Tiered rendering: direct entries get depth, related entries stay a pointer

A directly relevant record includes more of its reasoning. A distant related record may show only a short pointer. Retrieve its ID when the detail matters.

See [the detailed contract](../reference/retrieval-internals.md#tiered-rendering-direct-entries-get-depth-related-entries-stay-a-pointer).

### The `[drifted]` marker: code changed after this record was captured

Treat drift as a request to verify the claim. It does not mean the claim is false. Read the current code before relying on the record or replacing it.

See [the detailed contract](../reference/retrieval-internals.md#the-drifted-marker-code-changed-after-this-record-was-captured).

### Budget fallback: summaries instead of leaves

When the map reaches its budget, `query_structure` returns the node lines that fit. The Portal's
Agent View reports the cut. Earlier versions could fill remaining space with domain summaries.

See [the detailed contract](../reference/retrieval-internals.md#budget-fallback-summaries-instead-of-leaves).

### Thin tools: explicit map and memory

Use `query_structure` when you need the graph and `query_decisions` when you need records. `get_task_context` adds tolerant seed reading and diagnostics to task memory, and keeps the graph walk for related records without rendering its map.

See [the detailed contract](../reference/retrieval-internals.md#thin-tools-explicit-map-and-memory).

### Community fallback

A record can remain reachable through a broader area anchor after its precise target changes. That broader reach does not prove its original claim still holds.

See [the detailed contract](../reference/retrieval-internals.md#community-fallback).

### Lazy sync on read

The read path checks for a changed graph and refreshes derived mappings when needed. To see an explicit report after a rebuild, run `sidegraph-sync`.

See [the detailed contract](../reference/retrieval-internals.md#lazy-sync-on-read).

### File applicability outside the graph

A stored file anchor can still make a record applicable when no current graph node exists for that file. Follow the response's path and graph hints when a seed cannot be read.

See [the detailed contract](../reference/retrieval-internals.md#file-applicability-outside-the-graph).

### Rendering

The result separates known mistakes, decisions, structure and related records. Proposed records carry an unratified marker. Use the ID to inspect the complete record and its history.

See [the detailed contract](../reference/retrieval-internals.md#rendering).

## Records that arrive without a query

An agent does not always call `get_task_context`, and a subagent starts without the session's
context. So the read path has three more channels, all wired as hooks and all reading the
store's index directly (see [hooks](../reference/hooks.md)):

- **At the point of reading.** When a `Read`, `Edit`, `Write`, `Grep` or
  [supported Bash read](../reference/hooks.md#bash-lines) names a file with anchored decisions,
  the `PreToolUse` hook
  hands the agent the top decisions for that file in the same tool call, mistakes first. Each file
  is delivered once per agent; the count starts again after the agent's context is compacted
  or cleared. `SIDEGRAPH_GREP_NUDGE=off` stops it.
- **In a subagent's brief.** On an `Agent` call, the hook reads the files the brief names, and
  the files named in a plan or notes document it names, and appends the decisions anchored to them
  to the brief. The subagent sees the block in its first message; the parent's transcript keeps
  the prompt it wrote. `SIDEGRAPH_AGENT_BRIEF=off` stops it. In Claude Code's auto mode
  (`permission_mode: auto`) it leaves the call unchanged: that mode reviews a call before hooks run
  and refuses an input a hook changed. The subagent still gets the `SubagentStart` brief and the
  records of the files it reads.
- **At the start of a subagent.** The `SubagentStart` hook tells the new subagent that decision
  memory exists, how to ask it, and how many decisions, files and mistakes it holds. It carries no
  records. `SIDEGRAPH_SUBAGENT_BRIEF=off` stops it.

The first two deliver decisions and eligible facts. Use `list_facts` for full fact records; see [`sidegraph-pre-tool-use`](../reference/hooks.md#sidegraph-pre-tool-use).
The first two run on Claude Code and Grok Build. `SubagentStart` runs on Claude Code, Codex and
Muse; Grok Build runs it but does not pass its output to the model. The day to
day view is in [retrieval in sessions](../guides/retrieval-in-sessions.md#memory-without-asking).

## See also

- [Mind model](mind-model.md) — why the TOC/drill_down altitudes exist and what a domain is.
- [Decision memory](decision-memory.md) — why mistakes-first retrieval is the point.
- [Anchoring](anchoring.md) — how entities, tiers, and binding status get there in the first place.
- [Store format](../reference/store-format.md) — the underlying read methods' contract.
