# MCP tools reference

> **Start here:** Use the section matching the command or payload you are checking. For everyday work, begin with the [documentation paths](../README.md). [Glossary](../concepts/glossary.md).

Twenty-seven tools, all defined in [`src/sidegraph/server.py`](../../src/sidegraph/server.py) and
exposed by the `sidegraph-mcp` stdio server (`FastMCP("sidegraph")`). The server holds one
process-wide `Store` (path resolved via `$SIDEGRAPH_DIR`, same precedence the CLI and hooks
use — see [`configuration.md`](configuration.md#store-path-resolution)) and a best-effort
`GraphifyReader` loaded fresh per call from `SIDEGRAPH_GRAPH` — see
[`configuration.md`](configuration.md) for both. See
[mind model](../concepts/mind-model.md) for what `Domain`/`drill_down`/the thin tools are for.
`sidegraph-mcp --help` (or `-h`) prints a short usage text and exits without starting the server. `sidegraph-mcp --repo-root`
anchors the server before it reads any relative path. On Claude Code (`SIDEGRAPH_HOST=claude`),
`CLAUDE_PROJECT_DIR` wins if its exact value is an absolute path to an existing directory.
Otherwise the server uses the git top-level when available and stays in the working directory
outside a repository. The plugins
pass the flag. A manual launch with absolute paths can omit it.
When a write omits `session_id`, the server fills `provenance.session_id` from the calling host
(else the one fresh stamp of the same host family, else null); see
[session attribution](hooks.md#session-attribution). `python -m sidegraph.server` runs the same
server without host identity: the session id stays null and retrievals are journaled as
`unattributed`.

## Transport and protocol compatibility

`sidegraph-mcp` defaults to a local **stdio** server started by an MCP client. Standard input
and standard output carry protocol messages; diagnostics go to standard error. FastMCP
transport settings can select HTTP, but Sidegraph supplies no separate HTTP authorization
configuration. These settings are read from the environment. A `.env` file in the working
directory is not loaded unless `FASTMCP_ENV_FILE` names it.
Configure the working directory and `SIDEGRAPH_DIR` for the repository the server should
use; see [configuration](configuration.md#path-resolution-semantics).

Git commands for provenance, initiative, ratification identity and graph checks receive
EOF on standard input, keeping subprocesses separate from the MCP protocol stream.

The development lockfile selects FastMCP 3.4.11 and MCP Python SDK 1.30.0, and the published
package pins exactly those versions (and the rest of the lock's runtime closure), so a PyPI
install runs the tested set. The source supports the ranges `fastmcp>=3.4.10,<4`, `mcp>=1.30,<2`
and `markdown-it-py>=4,<5` (it reads markdown structure for
[declared-section drift checks](#record_drift_check)), with runtime security floors
`certifi>=2026.10.19`, `opentelemetry-api>=1.45.1`, `authlib>=1.9.1` and `dnspython>=2.9.0`; CI
proves the ranges on the source repository, not on the pinned package. The locked stack
uses the `initialize` / `notifications/initialized` lifecycle and negotiates protocol
versions through **2025-11-25**. The server reports Sidegraph's package version in
`serverInfo.version`; that is separate from the negotiated protocol version.

The [2026-07-28 MCP specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)
also describes a newer discovery lifecycle. The locked stack does not implement
`server/discover`; the installed MCP 1.30.0 server returns JSON-RPC `-32602` (`Invalid request
parameters`) for that request. A client must support the legacy initialization flow to use this
release. A request for a newer version during `initialize` can receive `2025-11-25`;
the client must check that it supports the returned version.

Use `tools/list` to discover the live input schemas and annotations. Annotations are
hints to clients, not authorization controls. Tools that can adopt confirmed file moves
during lazy synchronization advertise write access, even when their primary purpose is
retrieval. Other reads may still create or rebuild the derived local index; do not use
an annotation as a promise that the filesystem stays untouched.

### Results, failures, and retries

Most tools return JSON data through FastMCP. `retrieve_decisions`, `list_facts`,
`get_entity_history`, `drill_down`, `list_domain_candidates`, `list_domains`, `find_entity`
and `verify_store` return their bounded JSON
object in one text block without a structured duplicate. `get_task_context`,
`query_structure`, `query_decisions`, and `list_proposed` also return text content only,
with no output schema or `structuredContent`. Tools with structured
results may include both `content` and `structuredContent`; clients should avoid
counting or rendering those as separate answers.

**Every listing tool is bounded.** The host replaces an answer over its limit with a notice
(Claude Code: a warning above 10,000 tokens, an "exceeds maximum allowed tokens" notice above
25,000 tokens by default, and a result saved to a file above 50,000 characters). So
`retrieve_decisions`, `list_facts`, `get_entity_history`, `drill_down`, `list_domain_candidates`,
`list_proposed`, `list_domains`, `find_entity` and `verify_store` are bounded and say what
they left out and how to narrow. All nine take `budget_chars` (default 24,000, maximum 40,000). `retrieve_decisions`,
`list_facts`, `get_entity_history`, `drill_down` and `list_domains` take `limit` (default 25,
maximum 100); `list_domain_candidates` keeps its own `limit`. `get_task_context`, `query_structure`,
`query_decisions` and `list_proposed` never return more than 40,000 characters: a cut names
the sections it removed in a closing note, and the advice at the end of the answer (how the
seeds were read, what is not in the graph, the supersede hint, the drift legend) is kept.
`sync_anchors` is a write tool and stays unbounded. In Codex
the host-side knob is `mcp_servers.<id>.tools.<tool>.output_token_limit` (its default is not
documented).

Check both the MCP `isError` flag and each tool's documented result. Complete failures
from `add_anchors` (unknown record) and `sync_anchors` (unavailable/unreadable graph)
set `isError=true` and retain their structured error payloads. Proposal and ratification
batches keep a successful envelope with per-item outcomes, including rejections;
absence of `isError` alone does not establish that every item succeeded.

### Invocation admission

Each server process has one token bucket for `tools/call`: up to 200 calls in an initial
burst, refilling at 100 calls per second, capped at 200. Concurrent requests share the
bucket. A refused call immediately returns `isError=true` with
`Tool call rate exceeded; wait briefly and retry.` before Store refresh or tool execution.
There is no queue or sleep. Initialization, ping, and tool discovery remain available.
This generous local policy bounds accidental invocation loops; it does not provide HTTP
authentication or isolate clients by identity.

A timeout, cancellation, or disconnected client does not establish that a write was
rolled back. Synchronous work dispatched to a worker thread may finish after the caller
stops waiting. Before retrying a write, inspect the store in a fresh call or session
using the returned record ID when available, `list_proposed`, or the record listings.
Blind retries can create another record. See [safe write diagnostics](#safe-write-diagnostics)
for recovery from an incomplete operation.

## Summary

| Tool | Purpose | Typically called |
|---|---|---|
| [`add_decision`](#add_decision) | Write one decision directly, `status=accepted` | Mid-session, when a human/agent asks to record something now |
| [`record_drift_check`](#record_drift_check) | Record an attributed inspection of an unchanged decision | After reading current code and confirming the claim still holds |
| [`supersede_decision`](#supersede_decision) | Write a decision's replacement; an agent's own waits for ratification | When a past decision is reversed |
| [`retire_decision`](#retire_decision) | Close an accepted decision with a reason, no replacement | A duplicate, or a decision whose subject is gone |
| [`add_fact`](#add_fact) | Write one non-derivable fact directly, `status=accepted` | Mid-session, when a human asks to record a benchmark/limit/trial-learned fact now |
| [`supersede_fact`](#supersede_fact) | Close an old fact, write its falsifying replacement | When a past fact is disproven or corrected |
| [`retrieve_decisions`](#retrieve_decisions) | Filter decisions by status, kind, file, text or id (bounded) | Ad hoc "what's in memory" queries, audits |
| [`list_facts`](#list_facts) | List facts, newest first (bounded, filterable) | Ad hoc "what facts do we have" queries, audits |
| [`find_entity`](#find_entity) | Bounded entity lookup by name (+ file_path), text only | Before `get_entity_history`, when you only have a name |
| [`get_entity_history`](#get_entity_history) | List every decision *and* fact anchored to one entity (bounded; the rest by short row or id) | Following the history of one specific component |
| [`get_task_context`](#get_task_context) | Budgeted, task-scoped memory | Before/while editing specific files or entities (the main read path) |
| [`query_structure`](#query_structure--query_decisions) | The code map around the given seeds | A cheap follow-up once you already have decision memory and just need the code map |
| [`query_decisions`](#query_structure--query_decisions) | Task-scoped memory with exact seeds | A cheap follow-up once you already have the structural map |
| [`drill_down`](#drill_down) | Walk one domain: summary, subdomains, members, decisions (bounded) | After finding its slug with `list_domains` |
| [`list_domain_candidates`](#list_domain_candidates) | Read-only, path-grouped naming candidates over unclaimed communities (bounded) | The machine half of the `name-domains` skill, before proposing any domain |
| [`list_domains`](#list_domains) | Full listing of every domain, any status, with lineage | "Show me all domains" — the `manage-domains` skill's general listing tool |
| [`propose_decisions`](#propose_decisions) | Deterministic write pipeline for distilled drafts, plus attached/standalone facts | End of session, from the `Stop`-hook nudge |
| [`propose_domains`](#propose_domains) | Deterministic write pipeline for domain drafts | End of session, when the agent recognized an unnamed area |
| [`add_domain`](#add_domain) | Manually author a Domain | Naming an area directly, human- or agent-initiated |
| [`supersede_domain`](#supersede_domain) | Close an old Domain, write its rename/re-scoped replacement | Renaming/re-scoping a domain, or freeing a mass-dropped community |
| [`list_proposed`](#list_proposed) | Human-readable listing of pending decisions, facts, *and* domains (bounded; the rest by id) | Before ratifying, in a session or in PR review |
| [`ratify`](#ratify) | Accept/drop pending proposals of any kind (decisions, facts, domains) | Ratifying from within a session (CLI equivalent: `sidegraph-ratify`) |
| [`open_portal`](#open_portal) | Open or reuse the local Sidegraph Portal and return its launch link | Opening the Portal from chat |
| [`advise_ratification`](#advise_ratification) | Save recommendations on pending proposals | Reviewing the Sidegraph Portal queue |
| [`sync_anchors`](#sync_anchors) | Re-anchor the store against the current graph and report what happened | The diagnostic/heal path, after a `graphify update`; the `heal-anchors` skill's MCP-first path |
| [`verify_store`](#verify_store) | Bounded integrity lint, text only, with counts by code | CI or ad hoc — checking the store hasn't been hand-corrupted |
| [`add_anchors`](#add_anchors) | Append bindings to an EXISTING decision or fact | The `heal-anchors` triage flow — "code moved, decision still valid" |

## Safe write diagnostics

Malformed proposal drafts and logical write arguments report schema fields, bounded
indices and fixed error codes without repeating input values or custom validator text.
The formatter shows at most 10 errors, 8 path components and 1,024 characters; unknown
fields/codes use fixed placeholders. Validation semantics and per-item draft isolation
are unchanged. A malformed outer signature still rejects the whole call.

Raw admission runs before signature coercion. All logical MCP writes, including
`ratify`, `advise_ratification`, `sync_anchors` and `add_anchors`, apply the finite input
shape, string and node policy described below. Unknown write parameter names are omitted
from errors while valid parameter help remains. Read-tool aliases/help are unchanged.
The server rejects unsupported tool registrations rather than executing an unguarded
write. The isolated FastMCP compatibility adapter requires the tested argument-only
core-schema shape (locked FastMCP 3.4.11 / Pydantic 2.13.4); it validates no function body.

An incomplete store operation can report `rejected` after canonical replacement. Follow
its may-have-written warning: do not repeat the proposal in the same session; reopen the
store and check `list_proposed` in the next session. Generic store exceptions, including
`ValueError`, use this conservative remedy even when a particular refusal preceded a write:
the error class alone cannot prove atomicity. Known controlled validation errors retain
safe field/code help. A failure after a successful record write keeps its write-action status and reports a controlled stage/recovery message.

A failed writer reservation reports that the Store is busy. An individual refused
mutation has not written, but an earlier step of the same tool call may have committed.
Inspect the store before retrying; busy is not a whole-call rollback guarantee.

Write exception guards prevent raw validation/generic causes in framework WARNING/ERROR
logs. FastMCP DEBUG argument tracing occurs before middleware and remains outside this
protection. Read/filesystem diagnostics, successful descriptors and paths, record IDs
and ratify result keys keep their usual semantics; historical logs/data are unchanged.
See [security internals](security-internals.md#write-diagnostics-and-logging).

## Capture and direct-write resource limits

`propose_decisions`, `propose_domains`, and direct add/supersede decision, fact and domain
writes check inputs before redaction, additional model validation, anchor validation or
canonical mutation. These fixed limits include tags, metadata, descriptors, mapping keys
and nested facts:

| Resource | Limit |
|---|---|
| Each string field | 256 KiB UTF-8 |
| Admitted strings in one agent or direct write request | 4 MiB UTF-8 |
| Agent decision/fact/domain drafts, including attached facts | 100 |
| Structure depth per draft | 32 |
| Visited structure nodes per draft | 4,096 |
| Admitted structure nodes in one agent or direct write request | 65,536 |

`propose_decisions(drafts=..., facts=...)` uses one shared preflight and budget for both
halves. An attached fact counts toward the draft limit and is inspected with its parent.
A field/structure violation anywhere in that decision rejects the whole decision before
its parent or facts write; valid top-level siblings retain normal behavior. Each invalid
item returns a static rejected result and consumes neither admitted-byte nor admitted-node
request budgets; rejected drafts still count toward the 100-draft ceiling. Cycles and
strings that cannot encode as UTF-8 are item violations too. A node is each scalar/container
visit, including mapping keys; root depth is zero and a leaf at depth 32 is allowed.
A request-wide draft, admitted-byte or admitted-node violation raises `InputLimitError`
before any canonical write. Direct-write violations likewise fail before a write; no input
is silently truncated and there is no disabling environment switch. Policy errors do not
echo input keys, values or secrets. Request metadata violations reject the whole request.

Raw Python inputs use strings, strict UTF-8 bytes/bytearray, `None`, booleans, `int`/`float`,
mappings, lists/tuples and stored Pydantic model fields. Draft batches and metadata
sequences must be lists/tuples. Other opaque values, including sets, deques, dict views,
iterators/generators and non-string Enum objects, are rejected without consuming them even
when Pydantic would otherwise coerce them. Only Enum subclasses of `str` retain their
measured base-string behavior; numeric and binary Enum subclasses are rejected before
conversion. Numeric enums can become strings in Pydantic string fields, unlike plain numbers. An unsupported nested value rejects its containing draft; unsupported
request metadata or batch shape rejects the whole request. These are data checks, not a
sandbox for caller-defined Python methods.

Python callers of `propose`, `propose_facts` and `propose_domains` receive the same checks
when calling each independently, including existing Pydantic models. The reusable `redact`
helper has no global field cap. Caller-side model construction may already have validated
or normalized fields before the entrypoint; MCP framing and transport allocation before
Python invocation are outside this application boundary.

Documents use an independent 8 MiB per-file limit; an import may exceed 4 MiB total or
produce more than 100 records. Operator tags and free-text import options are bounded
separately. See [document import](cli.md#importing-decision-shaped-markdown---docs) and
[security internals](security-internals.md#resource-limits-and-redaction-runtime) for file admission
and the practical scope of the four linear redaction recognizers.

## Commit hint

A store is committed with the repository, so a record follows the branch and the checkout it was
written on. When the store sits inside a git repository, the write tools add a `commit_hint` key
to a successful result:

- `add_decision`, `supersede_decision`, `retire_decision`, `add_fact`, `supersede_fact`,
  `add_anchors`, `add_domain` and `supersede_domain` return one dict, which gains the key.
- `propose_decisions` and `propose_domains` return a list, and only the elements that wrote a
  record gain it: `status` `"written"` for the first, `"proposed"` for the second. A `deduped`,
  `rejected` or `skipped` element has none, and neither does `add_anchors`' `{"error": ...}`.

The value is one sentence, naming the store's path relative to the repository root:
`Commit .sidegraph/ in the same change as the work that produced this record, so it reaches
other checkouts and teammates.` Outside a git repository the key is absent. `ratify` carries none, because its results are keyed by record id,
and `sync_anchors` writes a committed file only when a rung moves. The key is additive, like every field the tools'
results may still gain ([stability](stability.md)).

## Annotations

Every tool carries MCP annotations, so a host can tell what a call does before it makes one. A
host with an auto-reviewer (Codex's `approvals_reviewer = auto_review`) reviews a call to a tool
that has none, because the MCP defaults say "destructive" and "open-world". It skips the review
for a tool marked read-only, or marked non-destructive and closed-world. Two annotation sets
cover the 27 tools, defined once in `server.py`:

| Hint | Read-only tools | Every other tool |
|---|---|---|
| `readOnlyHint` | `true` | `false` |
| `destructiveHint` | `false` | `false` |
| `openWorldHint` | `false` | `false` |

- **`openWorldHint` is `false` everywhere.** No tool sends anything off the machine.
- **`destructiveHint` is `false` everywhere.** The store is append-only: a write adds a record or
  closes one with `valid_to`, and never deletes one.
- **`readOnlyHint` is `true` only for a tool that never changes a tracked file.** `idempotentHint`
  is not set.

| Set | Tools |
|---|---|
| Read-only | `list_facts`, `find_entity`, `get_entity_history`, `list_proposed`, `list_domains`, `list_domain_candidates`, `verify_store` |
| Not read-only: they run the lazy sync | `retrieve_decisions`, `get_task_context`, `query_structure`, `query_decisions`, `drill_down` |
| Not read-only: it can start a local process and open a browser | `open_portal` |
| Not read-only: they write records or advice | `record_drift_check`, `add_decision`, `supersede_decision`, `retire_decision`, `add_fact`, `supersede_fact`, `propose_decisions`, `ratify`, `advise_ratification`, `add_domain`, `supersede_domain`, `propose_domains`, `sync_anchors`, `add_anchors` |

Derived index maintenance and bookkeeping in the gitignored `.sidegraph/index.db` do not
count as tool writes. The advice journal also lives there, and changing the advice shown in
the Portal queue counts as a write. Opening the store is read-only for tool classification. The first
open in a process may create the store's `format` file, its `.gitignore` and its record
directories, whichever tool comes first.

The tools that run the lazy sync are not read-only. Its moved rung can adopt a moved symbol into
a tracked `entities/<id>.json` file, which is the one tracked write a sync makes (see
[`sync_anchors`](#sync_anchors)). A test holds the read-only set to this: it runs every
read-only tool on a store where a lazy sync would adopt a moved symbol, and fails if any of them
changes a tracked file.

### Argument names

`get_task_context`, `query_structure` and `query_decisions` also accept two names that agents
try:

- `paths` is `files`.
- `seeds` is a list, or one bare string. Each item that has no whitespace and either contains a
  `/` or ends in a known file extension (`.py`, `.swift`, `.toml`, `.md` and the like; the list
  is `_FILE_EXTENSIONS` in `server.py`, matched without regard to case) is a file path and goes
  to `files`. Any other item goes to `entities` as `{"name": item}`: a symbol (`RetryPolicy`,
  `Store.close`, whose `.close` is not a file extension), an issue id, free text. Routed values
  are appended to an explicit `files` or `entities`, order kept and duplicates dropped.
  A `paths` or `seeds` string that starts with `[` and parses as a JSON list of strings is
  read as that list; any other string, including a JSON list with an item that is not a
  string and text that is not valid JSON, stays one string.

An `entities` item whose `name` or `file_path` is not a string (`{"name": 5}`) is refused with
``entities[0].name` must be a string, got int.``, naming the item and the field; `null` is a
missing field and is accepted.

`task` is not accepted: there is no free-text query. `intent` is a label for statistics and never
affects the answer, so a query passed as `task` would become a call with no seeds that looks
successful. Pass `files` or `entities`.

Read tools answer an unknown argument with a tool error that names it and lists the
parameters, so one retry corrects it:

```text
Unknown argument `include_archived` for `get_task_context`. Its parameters are: files, entities, structure_budget, memory_budget, intent.
```

Logical writes list valid parameters without repeating an unknown argument name.

For `task` on a seed tool, the error adds a line: `There is no free-text query: pass files or
entities. intent is only a label for statistics.` Nothing is dropped silently.

## `add_decision`

```python
add_decision(
    title: str,
    kind: str,                        # "adr" | "lesson" | "constraint" | "gotcha"
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    author: str | None = None,
    session_id: str | None = None,
    anchors: list[dict] | None = None,  # [{"name": str, "file_path": str | None, "relation": str | None}, ...]
    initiative: str | None = None,
    tags: list[str] | str | None = None, # free text; redacted + slugified into tag:<slug> entities
    layer: str | None = None,           # "business" | "technical"
) -> dict
```

Appends a `Decision` with `status="accepted"` and `provenance.source="human"` (graph_version
stamped from the current reader, if any). Every text field (`title`/`context`/`choice`/
`rejected`/`consequences`, tag text before slugification, and `initiative`) is **redacted first** — the
same secret patterns as the propose/import pipelines; the scrubbed text is the only text
that reaches the repo-committed store, and the result's `redactions` counts the
replacements. Pattern coverage is measured, not assumed: against a seeded 14-class corpus
(`tests/test_redaction_seeded.py`) redaction catches 12 classes — private-key PEM blocks,
AWS `AKIA`, GitHub `ghp_`/PATs, Slack `xox`, `Bearer` tokens, `key = value` assignments,
JWTs, credentials embedded in URLs, Google `AIza`, `sk-` style keys, and card numbers
(16-digit candidates verified with Luhn, so invoice numbers and ULIDs are left alone). Two
classes are **deliberately** out of scope and pinned by test: e-mail addresses (PII, not
necessarily secret — blanket redaction would destroy legitimate provenance) and bare hex
tokens (they collide with commit SHAs and digests that records legitimately quote). This is
a defense, not a data-loss-prevention proof; run your own secret scanner over the store path
in CI as defense in depth. A quoted secret value is redacted whole (`password: "one two"`,
`{"token": "…"}`, or a backtick-quoted value), not only up to its first space. An escaped quote inside a quoted
value does not end it, and a quoted JSON key does not consume the next field. An all-secret
`initiative` is dropped and binds nothing, as an all-secret tag does. An all-secret tag redacts to `[REDACTED]` and is skipped, never minted as a
`tag:redacted` entity — same rule as `propose_decisions`. Each `anchors` entry is resolved against the
current graph and multi-anchored (leaf + domain/community) via `resolve_and_bind` —
best-effort: with no graph present the decision still writes, and each requested code anchor
binds as an orphaned leaf, reported in `anchors_orphaned` with reason `no-graph`, that the next
sync heals once a graph holds the name. The initiative Tier-0 binding, when
`initiative` is given, is decision-level: it is made whether or not a graph or any anchor is
present, and never takes an anchor's `relation`. An anchor's optional `relation` (one of
`creates`/`modifies`/`affects`/`deprecates`/`considered`, default `"affects"`) overrides the
default on that anchor's leaf + Tier-1 bindings only. The anchor list is validated *before
any write happens*: an invalid `relation`, a `name` or `file_path` that is not a string, or
a non-empty list in which no anchor has a `name` fails the whole call atomically rather
than leaving a half-anchored decision behind. In a list with at least one named anchor, an
anchor without a `name` is skipped.

`tags` are free-form labels, slugified (lowercase, spaces→`-`, `[a-z0-9-]` only) into durable
`tag:<slug>` abstract entities (tier-0, many-to-many — a decision can carry several, and
`get_entity_history` finds it via any of them, same as an initiative). A bare comma-separated
string is accepted too (`tags="perf, hot-path"` is equivalent to `tags=["perf", "hot-path"]`)
— agents routinely pass one, so both shapes work. `layer` optionally marks
the decision `"business"` or `"technical"` — a filter axis for mixed corpora. See
[data model](../concepts/data-model.md#tags) and
[mind model](../concepts/mind-model.md#tags-vs-domains-vs-initiatives).

**Returns:** `{"id": str, "status": str, "bindings": int, "entities": list[dict], "anchors_skipped":
list[dict], "anchors_orphaned": list[dict], "redactions": int}` — `status` is always `"accepted"` for this tool; `bindings` is the count of
`AnchorBinding` rows created (leaf/domain-or-community/initiative/tags, all counted together);
`entities` is one `{"entity_id": str, "canonical_name": str, "tier": int}` per binding, so a
caller can chain straight into [`find_entity`](#find_entity) or
[`get_entity_history`](#get_entity_history) without touching the store. `anchors_skipped` is
`[{"name": str, "reason": "ambiguous", "candidates": list[str]}, ...]` — the anchors whose name
matched more than one graph node (`candidates` capped at 5), so no precise Tier-2 leaf was
created for them; empty when every anchor resolved cleanly or no graph reader is present. Identical path-less external stubs (the per-file stubs newer Graphify emits for an imported name such as `BaseModel`) count as one match. Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

**`anchors_orphaned` is the one to act on.** It carries an entity summary plus a `reason`
(`{"entity_id", "canonical_name", "tier": 2, "reason": str}`) for every anchor that resolved
to **nothing**.
The leaf is still written — orphaned, never dropped. Graph-bound retrieval, `drill_down`
and the PreToolUse records block skip that binding, and no Tier-1 community fallback is
created. An exact file request can still return eligible memory as `[file-bound]` when an
available graph lacks the declared file; this does not verify or heal its symbol anchors.
`reason` says which fix applies — the causes are not interchangeable:

| `reason` | What happened | Fix |
|---|---|---|
| `file-not-in-graph` | the graph carries no node for that `file_path` at all | usually a **stale graph**: run `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set, then re-anchor. Also a typo'd path, or a file type the engine doesn't index |
| `name-not-in-file` | the graph has that file; it has no such name | fix the **name** — `find_entity`/`query_structure` will say what is really there |
| `no-file-path` | a bare name that resolved to nothing | pass `file_path` |
| `no-graph` | no graph reader present at all | expected in a graph-less run; the anchor heals on the next sync once a graph exists |

Repair an already-written record with [`add_anchors`](#add_anchors) — bindings-only, no
duplicate record and no content-free supersession — rather than leaving memory that can never
be surfaced.

> Before this field existed, that case came back as `bindings: 1`, a normal-looking entity
> summary and an empty `anchors_skipped` — indistinguishable from success. On one measured
> corpus 29% of Tier-2 bindings were orphaned at birth and 11 of 35 decisions were
> unreachable through any live concrete binding, against 0–4% elsewhere. **9 of those 15
> orphans were `file-not-in-graph`** — the graph was a day older than the files the anchors
> named, and the names were fine, which is exactly why `reason` exists.

`add_decision` and [`propose_decisions`](#propose_decisions) write decisions with the model
default, `scope="repo"`. [`supersede_decision`](#supersede_decision) inherits the predecessor's
scope. The `global` bucket in [`get_task_context`](#get_task_context) and the `SessionStart` map's
"global mistakes" can therefore include successors of decisions originally written with
`scope="global"` through direct store access.

## `supersede_decision`

```python
supersede_decision(
    old_decision_id: str,
    title: str,
    kind: str,
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    anchors: list[dict] | None = None,  # [{"name": str, "file_path": str | None}, ...]
    session_id: str | None = None,
    author: str | None = None,
    source: str = "agent",
) -> dict
```

Writes a replacement `Decision` with `supersedes=old_decision_id` and keeps the predecessor's
`layer` and `scope`. `source` decides how it lands:

- **Omitted, or any value except `"human"`** (the default is `"agent"`): the replacement
  lands `status="proposed"`. The predecessor stays `accepted` and current. The replacement
  waits in [`list_proposed`](#list_proposed) for [`ratify`](#ratify): accepting it closes
  the predecessor (`valid_to` set, `status` flipped to `superseded`) at that moment, and
  dropping it leaves the predecessor untouched.
- **`source="human"`**: the owner asked for this reversal in the conversation and dictated
  or approved the replacement's text. The replacement lands `status="accepted"` and, under
  one serialized store mutation, the predecessor is closed in the same call.

The tool cannot check who asked: `source` is the caller's statement, stamped into
`provenance.source`. The predecessor must be accepted with `valid_to` unset and have no
pending successor. A second replacement of the same record is refused with `<id> already
has a pending successor <id>; it waits for the owner's verdict. …`: tell the owner, and do
not drop a pending successor you did not write in this session. For proposals or closed
history, follow
[status-sensitive recovery](../guides/surviving-refactors.md#reading-and-healing-stale-decisions-warnings).
The predecessor is never deleted. `session_id` and `author` are stamped into the
successor's provenance.

**The ratification policy applies to a replacement that landed `proposed`.** Under
`SIDEGRAPH_RATIFY_POLICY=auto-all`, a replacement with at least one live Tier-1 or Tier-2
anchor is accepted at write time and stamped `ratified_by="auto:auto-all"`, as a
superseding `propose_decisions` draft is, and the predecessor closes in that call. Without
a live anchor (no graph, or only orphaned bindings inherited) it stays `proposed`, and so it
does while the index is waiting for a sync, live anchor or not (see the
`SIDEGRAPH_RATIFY_POLICY` row of [configuration](configuration.md)). Under
`manual` and `auto-low-risk` it always stays `proposed`. The deprecated
`SIDEGRAPH_AUTO_ACCEPT` is not read by this tool.

Anchoring: pass `anchors` (same shape as `add_decision`'s) to `resolve_and_bind` the
replacement to ONLY those refs, exactly like `add_decision`. Omit `anchors` (the default) and
the replacement instead **inherits the predecessor's bindings verbatim** — same
`entity_id`/`tier`/`status`, copied via `Store.add_binding` — since a reversal concerns the
same entities the original decision did; task-seeded retrieval finds the successor everywhere
it found the predecessor. The two paths are exclusive: a non-empty `anchors` list replaces
inheritance, it never adds to it. Omitted, `null` or `[]` all inherit, so `[]` cannot clear the
inherited bindings; a successor can still end with none (the predecessor had none, or no graph
resolved the explicit list), so read the result. Explicit `anchors` are validated exactly like `add_decision`'s, before the
successor is written or the predecessor closed. Inheriting from a predecessor whose bindings file
the store could not read (it is left out of the index, see [`store-format.md`](store-format.md))
is refused before anything is written: there would be nothing to copy, and the successor
would silently start with no anchors. MCP omits the raw cause/file name; use `sidegraph-doctor` to identify the binding file to repair. Passing
`anchors` still works.

**Returns:** `{"id": str, "status": str, "ratified_by": str | None,
"auto_ratify_error": str | None, "supersedes": str, "bindings": int, "entities": list[dict],
"anchors_skipped": list[dict], "anchors_orphaned": list[dict], "redactions": int}` — `status` is
`"proposed"` or `"accepted"`. `ratified_by` and `auto_ratify_error` have the same meaning
as in a `propose_decisions` result. Same `bindings`/`entities`/
`anchors_skipped`/`anchors_orphaned`/`redactions` shapes as `add_decision`'s, reflecting whichever path
(explicit or inherited) produced the replacement's bindings (`anchors_skipped` is always
`[]` on the inherited path — inheritance never resolves against the graph). Text fields are
redacted exactly like `add_decision`'s. Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `retire_decision`

```python
retire_decision(
    id: str,
    reason: str,
    duplicate_of: str | None = None,  # the accepted decision that stays
) -> dict
```

Closes an `accepted` decision that has nothing to be replaced with. Use it for:

- **a duplicate**: two accepted records say the same thing. Pass `duplicate_of`, the id of the
  one that stays.
- **a decision whose subject is gone**: the code, module or practice it governed no longer
  exists, so no successor would say anything new.

When the decision was wrong or has changed, call [`supersede_decision`](#supersede_decision)
instead: its successor carries the new rule. A pending proposal is dropped with
[`ratify`](#ratify)`(drop=[...])`.

The record moves to `status="deprecated"`, its `valid_to` is set to now unless it is
already set, and it gains `retired: {"reason", "duplicate_of"}`. `reason` is redacted like
every other text field. For a duplicate, the kept record first gains a binding to every entity
the duplicate reaches through a `live` or `degraded` binding it does not already have (an
orphaned or weaker binding of its own to that entity is replaced by the duplicate's), so the
rule keeps surfacing for the duplicate's files; `anchors_added` lists them. An `orphaned`
binding of the duplicate's is copied as orphaned to an entity the kept record does not bind at
all, and heals on the next sync once its entity is in the graph. With no graph, every anchor is
written as orphaned (as by [`add_anchors`](#add_anchors)) and every one is copied, reason
`no-graph`. With a graph, only an orphaned anchor whose entity resolves there is copied, reason
`awaiting-sync`, and so is one naming an existing file the graph does not index, reason
`file-not-in-graph` (exact-file retrieval still serves it as `[file-bound]`); a dead one stays
behind with the duplicate. `anchors_orphaned` lists the copies. An accepted, open fact that
supports the duplicate and has no other way into retrieval gains the same anchors, so it still
surfaces for those files, or the kept record's anchors when the duplicate has none to give.
`facts_anchored` lists those fact ids. A fact has another way in when it has a `live` anchor
of its own to a code entity, a `degraded` anchor with a file, or an orphaned one naming an
existing file the graph does not index (served as
`[file-bound]`), or when another accepted, open decision among its `supports` is global or has
such an anchor. A binding to a community, domain or tag alone does not count: those surface
decisions, never a fact. A proposal does not count either, since it can leave the proposal
window or be dropped. The fact record itself is unchanged. A retirement without `duplicate_of` anchors no fact. The
record is never deleted. Default retrieval, `get_task_context`, `query_decisions`,
`drill_down` and the hooks stop serving it, and sync stops reporting it as possibly stale.
[`get_entity_history`](#get_entity_history) and `retrieve_decisions(status="deprecated")` (or
`include_superseded=True`) still show it, with its `retired` object.

Refused, with nothing written, when:

- the store requires less than 0.24.0, the release that added `retired`. The message names the
  store's current requirement and says to run `sidegraph-require --sidegraph 0.24.0` and commit
  `.sidegraph/format` before retiring (see [mixed versions](stability.md#mixed-versions)); a
  store created by 0.24.0 or later already requires it;
- the id names no decision (`id names no decision`), or `duplicate_of` names none
  (`duplicate_of names no decision`); an id that names no record is never echoed;
- the decision is not `accepted`, or `reason` is blank;
- `duplicate_of` is the same id, or not another accepted, open decision;
- a proposed successor of the decision is pending, or a proposed fact supports it: it waits
  for the owner's verdict, so tell the owner; do not drop it yourself;
- for a duplicate, a fact that only the duplicate keeps reachable would be left with no way in,
  because neither the duplicate nor the kept record has an anchor to give it: the message names
  the fact; anchor it with [`add_anchors`](#add_anchors) (or anchor the kept record) first.

**Returns:** `{"id": str, "status": "deprecated", "valid_to": str, "duplicate_of": str | null,
"anchors_added": list[dict], "anchors_orphaned": list[dict], "facts_anchored": list[str],
"redactions": int}`; `anchors_added` holds `{"entity_id", "canonical_name", "tier"}` per live or
degraded binding added to the kept record, `anchors_orphaned` the same plus `reason`
(`no-graph`, `awaiting-sync` or `file-not-in-graph`) per orphaned one, and
`facts_anchored` the ids of the facts that gained anchors; all three are `[]` without
`duplicate_of`.
Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `add_fact`

```python
add_fact(
    statement: str,
    source: str,
    supports: list[str] | None = None,   # decision ids this fact informed; each must exist
    anchors: list[dict] | None = None,   # [{"name": str, "file_path": str | None, "relation": str | None}, ...]
    author: str | None = None,
    session_id: str | None = None,
) -> dict
```

Appends a `Fact` with `status="accepted"` and `provenance.source="human"` (graph_version
stamped from the current reader, if any) — the human-asked path, landing immediately with no
ratify hop, the same rationale `add_decision` uses. Only facts the code graph cannot derive
belong here: empirics (benchmarks, observed behavior), external constraints (API limits,
library capabilities), trial-learned knowledge — never 'the code does X'.

`statement` is the fact itself (1-2 sentences, hard-compact); `source` is the epistemics — how
it's known ("benchmark run 2026-07-09", "httpx docs"). `supports` is a list of decision ids
this fact informed; every id must already reference an existing `Decision` or the write is
refused before anything is committed. An unknown id is refused with
`Write refused: supports[N]: unknown_decision` (`N` is the 0-based position in `supports`);
nothing is written and the corrected write can be retried at once. Other store failures retain
the conservative inspection remedy above. An anchorless fact additionally needs at least one
supported decision that is still live (`proposed` or `accepted`); terminal-only support is
rejected as unreachable. `anchors` is the same `{"name", "file_path", "relation"?}` ref shape
`add_decision` takes, resolved against the current Graphify graph and multi-anchored (leaf +
community, best-effort) when a reader is present. **With no graph present, an anchor still gets
an ORPHANED Tier-2 leaf** — as `add_decision` does — so a fact never writes unreachable; the
binding heals once a graph exists.
`anchors` are validated exactly like `add_decision`'s, before anything is written.

Every text field (`statement`/`source`) is redacted first, same secret patterns as
`add_decision`'s.

**Returns:** `{"id": str, "statement": str, "status": str, "redactions": int, "entities":
list[dict], "anchors_skipped": list[dict], "anchors_orphaned": list[dict]}` — `status` is always `"accepted"` for this tool;
`entities` is one `{"entity_id": str, "canonical_name": str, "tier": int}` per binding
created; `anchors_skipped` is `[{"name": str, "reason": "ambiguous", "candidates":
list[str]}, ...]` (candidates capped at 5) — populated only when a graph is present and an
anchor's name matched more than one node, since there's nothing to be ambiguous against
otherwise. Identical path-less external stubs (the per-file stubs newer Graphify emits for an imported name such as `BaseModel`) count as one match.
`anchors_orphaned` is `[{"entity_id", "canonical_name", "tier": 2, "reason"}, ...]` when a graph
is present and the name resolved to nothing; with no graph every anchor lands there with
`reason` `no-graph`, and heals on the next sync.
Repair either with [`add_anchors`](#add_anchors). Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `supersede_fact`

```python
supersede_fact(
    old_fact_id: str,
    statement: str,
    source: str,
    supports: list[str] | None = None,   # defaults to the predecessor's own `supports`
    anchors: list[dict] | None = None,
    session_id: str | None = None,
    author: str | None = None,
) -> dict
```

Requires an accepted predecessor with `valid_to` unset. For proposals or closed history,
follow the [status-sensitive recovery](../guides/surviving-refactors.md#reading-and-healing-stale-decisions-warnings).

Falsifies a fact: closes the predecessor (`valid_to` set, `status` flipped to `superseded`)
and writes a replacement (`status="accepted"`, `provenance.source="human"`) with
`supersedes=old_fact_id`, under one serialized store mutation with the successor written
first — the predecessor is never deleted,
it stays retrievable as "believed before, corrected because…". An `old_fact_id` that does
not resolve to an existing fact refuses the write with controlled MCP diagnostics. Every text field is redacted exactly like
`add_fact`'s. `supports` defaults to the **predecessor's own** `supports` when omitted — a
superseding fact is assumed to inform the same decisions unless told otherwise. An unknown id
in `supports` is refused like `add_fact`'s; when `supports` is omitted, `N` is the position in
the list inherited from the predecessor.

Anchoring mirrors `supersede_decision`'s two exclusive paths: pass `anchors` to resolve and
bind the successor to ONLY those refs (same no-graph orphaned-leaf fallback `add_fact`
gives); omit `anchors` (the default) to **inherit the predecessor's bindings verbatim** —
same `entity_id`/`tier`/`weight`/`relation`/`status`, *including* any `orphaned` ones,
carried as-is. A non-empty `anchors` list replaces inheritance; it never adds to it. Omitted,
`null` or `[]` all inherit. Explicit
`anchors` are validated exactly like `add_decision`'s, before the successor is written or
the predecessor closed. Inheriting from a predecessor whose bindings file the store could not
read is refused the same way as in `supersede_decision`.

**Returns:** `{"id": str, "statement": str, "status": str, "redactions": int, "entities":
list[dict], "anchors_skipped": list[dict], "anchors_orphaned": list[dict], "supersedes": str}` — same shape as `add_fact`'s
plus `supersedes` (the predecessor's id), with the same `anchors_orphaned` shapes;
`anchors_skipped` is always `[]` on the inherited path. Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `retrieve_decisions`

```python
retrieve_decisions(
    include_superseded: bool = False,
    status: str | list[str] | None = None,   # proposed | accepted | superseded | rejected | deprecated
    kind: str | list[str] | None = None,     # adr | lesson | constraint | gotcha
    files: list[str] | None = None,          # repo-relative paths, read as get_task_context reads them
    query: str | None = None,                # every word in the record's text or its anchors' names and paths; else a partial answer
    ids: list[str] | None = None,            # exact record ids
    limit: int = 25,                         # clamped to 1..100
    budget_chars: int = 24000,               # clamped to 4000..40000
    include_provenance: bool = False,        # full records only
) -> ToolResult                              # one text block holding a JSON object
```

Lists decisions, bounded. The tool used to return a full dump of every decision in the store,
about 143,000 tokens on a store of 260 records, and agents that wanted a handful of records
filtered that dump themselves. The answer is now one JSON object, sent once as text with no
structured copy, so `budget_chars` is the real cost on every host. **The length of the
serialized answer never exceeds the clamped `budget_chars`.**

**With no narrowing filter, an overview.** The narrowing filters are `status`, `kind`, `files`,
`query` and `ids`; an empty value (`""`, a blank `query`, `[]`) counts as absent.
`include_superseded` is not one of them: it widens.

```json
{
  "overview": true,
  "total": 263,
  "counts": {"status": {"accepted": 226, "superseded": 28, "rejected": 8, "proposed": 1},
             "kind": {"gotcha": 126, "lesson": 33, "adr": 86, "constraint": 18}},
  "newest": [{"id": "01K…", "kind": "gotcha", "status": "accepted",
              "title": "…", "valid_from": "2026-10-04T06:13:51Z"}],
  "hint": "Full records come back only for a narrowed call: status=..., kind=..., files=[...], query=..., ids=[...]."
}
```

`total` and `counts` cover every record the proposal policy lets through, superseded,
rejected and expired ones included, whatever `include_superseded` says: they tell the caller
that history exists. `counts` are by stored status; when some of those records have expired,
`counts` also holds `"expired": <how many>` (the key is absent when none has). `newest`
holds up to `limit` compact rows (the five keys above, and `"expired": true` on an expired
row), newest `valid_from` first, of the records `include_superseded` admits: by default
everything except `superseded`, `rejected`, `deprecated` and expired records.

**Expired records.** A decision or fact is expired when its `valid_to` is set and has
passed, whatever its `status`; one whose `valid_to` is still ahead is live until that moment.
An expired record is history, the same as a superseded one: the default leaves it out, and
`include_superseded=True`, `ids` or a `status` that matches its stored status brings it back,
with `"expired": true` beside its `status` (so `accepted` is not read as current). The stored
status is never rewritten. The same rule holds in [`list_facts`](#list_facts),
[`get_entity_history`](#get_entity_history) and [`list_proposed`](#list_proposed).

**With a narrowing filter, full records or sent-earlier rows.**

Full record dicts are `Decision.model_dump(mode="json")` minus `provenance` by default;
all other fields are unchanged. Pass `include_provenance=True` for the full provenance
block. Provenance is removed before the budget cut, so budget-bound answers can fit more
records. The flag leaves the overview unchanged.

On Codex and Claude Code, when the calling agent is known exactly, an existing claim for a full
decision in this session and for that agent makes it a compact row with `id`, `kind`, `status`,
`title`, `valid_from` and `sent_earlier: true`. Legacy selection charges the full body's cost.
The hint explains and counts returned legacy pointers when their savings cover
the explanation. Listing reads mark full decisions as sent only if they have no live accepted
supporting facts. An ID lookup with `ids=[...]` and no `query` returns full bodies, even after
an earlier delivery. With a `query`, ranked rows can be pointers. Set
`include_provenance=True` on the ID lookup to include provenance. The flag alone keeps
sent-earlier rows compact.

#### A shortened id

`ids` takes full ids. An id that is not a whole record id is read as the start of one, in either
letter case, and the answer says what became of it: `id_lookup` has one entry per such id
(at most 10; `id_lookup_omitted` counts the rest), and `hint` repeats it in words.

| `status` | Meaning | Other keys |
|---|---|---|
| `resolved` | The id starts exactly one record, which is returned. | `id`: the full id |
| `ambiguous` | It starts several records. None is returned. Pass a full id. | `candidates`: up to 10 ids, sorted; `candidates_omitted` |
| `too_short` | Fewer than 8 characters: not resolved. | `min_length`: 8 |
| `unknown` | No id of the kind being read starts with it (said for an entry shorter than a whole id, 26 characters, also when the store has none of that kind). | none |

A whole id behaves as before and adds no entry. `list_facts(ids=[...])` resolves against fact
ids, and `list_domains(ids=[...])` against domain ids (all domains, whatever the `status` filter),
in the same way. The report never takes more than a quarter of `budget_chars`: at most 10 entries
and 20 candidates across them, then candidates and entries are left out from the end, counted
in `candidates_omitted` and `id_lookup_omitted`. In `retrieve_decisions` the hint says "records"
because a query also reads facts.
The normal limit, budget and proposal policy still apply. Overview rows
are unchanged. Claude, Grok and unidentified callers keep receiving full filtered records.

```json
{
  "overview": false,
  "matched": 36,
  "returned": 9,
  "omitted": 27,
  "decisions": [{"…": "Decision.model_dump(mode='json') minus provenance by default"}],
  "omitted_ids": ["<ids of omitted decisions, as many as fit>"],
  "unresolved_files": [],
  "unresolved_omitted": 0,
  "hint": "27 more matched; the character budget cut the list. Read them with retrieve_decisions(ids=[...]) (ids in omitted_ids). Narrow with files=[...] or query=..., or raise budget_chars (max 40000)."
}
```

When cut, `omitted_ids` lists the omitted record ids in pool order. Accepted and other admitted
statuses precede `proposed`. In a filtered call without `query`, each group puts gotchas first,
then lessons and constraints, then other kinds, with newest first within a rank. Read omitted
records with `retrieve_decisions(ids=[...])`. `omitted_ids_unlisted` counts ids that could not fit and
appears only when positive; neither key appears on an uncut answer.

**Facts that match a query.** A query also returns the facts that hold every word, in their
`statement` or `source` or through an anchor, under their own key:

```json
{
  "overview": false,
  "matched": 11, "returned": 11, "omitted": 0,
  "facts_matched": 3,
  "decisions": [{"…": "as above"}],
  "facts": [{"id": "01M…", "statement": "…", "source": "…", "supports": [], "ratified_by": null,
             "ratified_at": null, "status": "accepted", "valid_from": "…", "valid_to": null,
             "supersedes": null}],
  "omitted_fact_ids": ["<ids of matching facts that did not fit, as many as fit>"],
  "hint": "1 more fact matched; the character budget cut the list. Read them with list_facts(ids=[...]) (ids in omitted_fact_ids). Narrow with files=[...] or query=..., or raise budget_chars (max 40000)."
}
```

Facts are searched when `query` is given and `kind` is not: a fact has no kind, so `kind`
keeps them out. `status`, `include_superseded`, `ids` and `files` apply to facts as they do in
`list_facts`. `matched`, `returned`, `omitted` and `omitted_ids` count decisions only, so a
client that reads today's shape reads the same keys with the same meaning. `facts_matched`
counts the matching facts, and the new keys appear only when a fact matched. A query answer
with `matched: 0` can still hold facts: read `facts_matched`. Accepted records are placed
first, and a match with no room is still counted (see Order and bounds below). A fact
that holds every word is returned in full (in a partial answer it is a row, see below) and
is never a `sent_earlier` row. A fact whose `valid_to` has passed is expired, and history
here as in `list_facts`: it comes back with `include_superseded=True`, `status` or `ids`, and
says `"expired": true`. `omitted_fact_ids` are read with `list_facts(ids=[...])`;
`omitted_fact_ids_unlisted` counts ids that could not fit.

The filters combine with AND:

- **`status`** and **`kind`** take one value or a list, in any letter case. An unknown value is
  an error that names the valid ones. `status` replaces the default exclusion of `superseded`,
  `rejected`, `deprecated` (a [retired](#retire_decision) decision) and expired records;
  without it, those are left out unless `include_superseded=True`.
- **`files`** are read the way [`get_task_context`](#get_task_context) reads file seeds, so a
  basename, a path suffix, a letter-case slip, a `./` prefix, an absolute path inside the
  repository or any linked worktree and a directory all work: a path the code graph does not hold goes through the
  [seed ladder](#seeds-are-read-tolerantly), the seeds through the node mapping and the entity
  descriptors, and every entity whose stored `file_path` equals a path read is added, which
  reaches a file that has since left the graph. A record matches when any of its bindings, of
  any status (an orphaned one too), points at one of those entities: the question is where
  the record was anchored, not whether it is still delivered there. Without a code graph only
  the stored paths are compared.
- **`query`** is split on whitespace; a full match holds every word, in any letter case, in the
  record's `title`, `context`, `choice`, `rejected` or `consequences`, or in the name or the
  file path of an entity behind one of the record's live or degraded bindings, as the store
  holds them after the last sync. A binding the last sync found orphaned is not searched. Tag and
  initiative names are searched without their prefixes. Anchor matching skips domain bindings.
  The code graph is not read for a query, so the answer is the same without one. Such records come
  after every record whose own text holds the words, mistakes first among them. A record
  found this way starts with `matched_anchors`, the list of its anchors' names or paths that
  held a word its text does not hold, and a `sent_earlier` row keeps the key. `files=[...]`
  stays the way to list a file's records.
- **`ids`** returns those records by exact id, superseded, rejected, retired and expired ones too; the default
  exclusion does not apply to `ids` unless `status` is also given.

**A full match that was replaced.** When no live record holds every word of `query`, and
a record of the hidden history does, the answer follows that record's `supersedes` links to
the live record at the end of its chain and returns that record, a fact the same way through
`supersede_fact`. The record is returned in full, like any match, and starts with
`matched_history`: the ids of the history records that held every word and that it replaced.
`hint` says that no live record holds every word and that these are the records that replaced
the history ones; read a history record with `retrieve_decisions(ids=[...])` or
`list_facts(ids=[...])`. `kind`, `files`, `limit` and `budget_chars` apply to the live record
as to any other: a `files` call returns it only when it is itself anchored to a named file.
A record is live here until its `valid_to` passes: a successor that ends next month is
returned, one that has ended is not. `matched` counts every live decision that replaced a
match, those cut by `limit` or `budget_chars` included (`omitted` and `omitted_ids` say which
were left out); a replacing fact counts in `facts_matched`, not in `matched`. A history match that nothing replaced, or whose live
successor a filter excludes, leaves an empty legacy result with the history hint below.

**Partial answer.** When no decision and no fact holds every word of `query`, in its text or
through an anchor, and no record of the hidden history holds every word either, the answer
is a partial answer if some record's own text holds at least half of the distinct words,
rounded up, and at least two of them: 2 of 3, 2 of 4, 3 of 5. Words held only through an
anchor do not count towards it, and a query of one or two words has no partial form: one word
of two is an any-word match, so the legacy result stays empty and says why. It names a word only
when some word occurs in no searched record.
A partial legacy answer carries `"match": "partial"`. The legacy partial rows are compact
pointers.

```json
{
  "overview": false,
  "match": "partial",
  "matched": 1, "returned": 1, "omitted": 0,
  "facts_matched": 1,
  "decisions": [{"matched_words": ["cold", "index"], "id": "01M…", "kind": "gotcha",
                 "status": "accepted", "title": "…", "valid_from": "…"}],
  "facts": [{"matched_words": ["cold", "index"], "id": "01M…", "status": "accepted",
             "statement": "… clipped to 240 characters"}],
  "hint": "No record holds every word of the query. These hold at least 2 of its 4 words; matched_words on each says which. Read the ones that are about your question with retrieve_decisions(ids=[...]) or list_facts(ids=[...])."
}
```

A decision row is `matched_words`, `id`, `kind`, `status`, `title`, `valid_from`; a fact row is
`matched_words`, `id`, `status` and the `statement`, clipped to 240 characters. Rows come
in this order: records that are not proposed first; then the words held, most first; then
mistakes first, then newest first; a fact after the decisions that hold as many words. Read
a record in full by ID without `query`, using `retrieve_decisions(ids=[...])` or
`list_facts(ids=[...])`. A legacy partial row is a pointer. It is never a
`sent_earlier` row, it does not
make a later answer one, and it is not journaled as delivered. `limit` and `budget_chars`
cut the rows as they cut records, and the counts and `omitted_ids` follow the rules above.
Under `status`, `kind`, `files` or `ids` the first sentence of the hint reads `No record
these filters admit holds every word of the query.`

**Ranked fallback.** When legacy matching finds no full match, `retrieve_decisions` can append
up to six leads marked `"match": "ranked"` in the existing `decisions` and `facts` arrays,
within `limit` and `budget_chars`. An omitted full match still blocks ranking. Each ranked
suffix follows its legacy rows and puts proposals after other ranked rows. When the legacy
reply omits `facts`, ranked facts are skipped. Counts, omission IDs, the hint and top-level
`match` describe the legacy answer. Read both arrays, if present, even when `returned` is zero.
Ranked matching treats an explicit single-segment path such as `./main` as a path.
A version at the end of a path such as `refs/v1.2.3` supplies `1.2.3` and `1.2` as
literal keys. When a record's own text holds a literal key, its anchors are unnecessary
for that match.
Use each ranked row's `compact` flag to tell a pointer (`true`) from a full body. Read a pointer
in full by ID without `query`, with `retrieve_decisions` for a decision or `list_facts` for a
fact. Ranked decisions honor existing `sent_earlier` claims and become pointers when the rule
applies. Receiving a ranked body creates no claim, so a later ordinary query can deliver that
record in full.

**Order and bounds.** Accepted records have selection priority. Each array keeps proposals after
other rows within its legacy portion and within its ranked portion. The arrays have no shared
wire order. In a filtered call without `query`, each group puts `gotcha` first, then
`lesson` and `constraint` together, then everything else. Within a rank the newest `valid_from`
comes first, with descending `id` as the tie-break. Records are added while the answer stays within
`budget_chars` and the count within `limit`. A record is
never cut in the middle: the first one that does not fit ends the list, and if even the first
legacy record does not fit, the legacy portion of `decisions` is empty and the hint says so.
`limit` is clamped to 1..100 and `budget_chars` to 4,000..40,000, so no argument turns the
call back into a dump.

Legacy query placement starts with the decisions whose own text holds every word, then the
facts whose own text does, then the decisions that hold a word only through an anchor, then
the facts that do. Non-proposed records get first use of the budget in that order, followed
by proposals in the same order. Every legacy match is counted. Omitted matches are listed in `omitted_ids` or
`omitted_fact_ids` as far as the ids fit. When the returned records fill the budget to within
about a hundred characters, the last of them gives way to that account and is then the first
id listed.

**`unresolved_files` and `hint`.** When `files` was given, `unresolved_files` lists the entries
nothing could read, at most ten, and `unresolved_omitted` counts the rest. Each entry says why:

```json
{"path": "src/sidegraph", "reason": "directory-too-large",
 "candidates": ["src/sidegraph/host 7", "src/sidegraph/engine 3", "src/sidegraph/sync.py"]}
```

- `path` is the entry in its normalized spelling, as given for a directory or a basename;
- `reason` is `ambiguous` (several files match; `candidates` holds up to three of them),
  `directory-too-large` (the directory holds more files than a path can stand for;
  `candidates` holds up to three subdirectories, each followed by its file count, or files, to
  pass instead), `not-in-graph`, or
  `no-graph` when there is no code graph at all;
- a file the graph holds with no record anchored to it is not listed: it was read, and
  `matched` says it has no memory.

`hint` is `null` only when something matched, nothing was left out and every file was read.
Otherwise it says which case applies: nothing matched (with the filters as given, and for
`query` the reason; it also says that superseded and
rejected, retired and expired records need `status` or `include_superseded=True`, unless unreadable files already
explain the empty answer); that the answer is a partial answer; which bound cut the list, `limit` or the character budget, and how
to narrow or raise it (a bound already at its maximum is not offered); or that some files
could not be read, which it leaves to `unresolved_files` to name. Read it before concluding
that the store holds nothing.

The reason for an empty legacy answer to a `query` depends on its length. One word: `No searched
record holds that word, in its text or in the name or path of the code it is anchored to. Try
another word, a symbol or a file name.` No word of the query occurs in any searched record:
`None of its words occurs in any searched record. Try other words, a symbol or a file name.`
Two words: `No searched record holds both words.`, then `In no searched record: <words>.` when
a word occurs nowhere, then `Try fewer or other words.` Three words or more: `No searched
record holds every word, and none holds <need> of the <n> in its text.`, then the same two
sentences. Under `status`, `kind`, `files` or `ids` the text speaks of the `record these
filters admit` instead of the `searched record`, and ends `, or drop a filter.` When the
records that hold every word are hidden history, the hint says so (`1 record that holds every
word is history.`, `2 records that hold every word are history.`) and names `status` and
`include_superseded=True`; it offers no partial answer. When a live record replaced a history
record that holds every word, the answer is that live record instead: see **A full match that
was replaced** above.

When facts matched, the hint counts omitted decisions and omitted facts apart, as the keys do,
and names `list_facts` for the omitted facts. A cut hint has three sentences: what was left out
and which bound cut the list, how to read the omitted records, and how to narrow or raise the
bound. A query answer keeps only the first when the returned records leave no room for more.

Everything the caller's own text adds to the answer (the filters echoed in a hint, the paths
and candidates of `unresolved_files`) is clipped to 80 characters as JSON writes them. If the
answer still would not fit, the echo of the filters goes first, then entries of
`unresolved_files`, last first, and `unresolved_omitted` counts them.

**Proposal policy applies here too.** A `proposed` record
outside the surfacing window (`SIDEGRAPH_PROPOSAL_WINDOW_DAYS`, default 30) or any proposed
record in regulated mode (`SIDEGRAPH_UNRATIFIED=off`) is omitted from every shape and every
filter, `ids` included, and from `total` and `counts`. Accepted records are never affected.
This closes what a 2026-08-04 reviewer correctly identified as a documented bypass of an
advertised control — an agent could otherwise fetch through a raw tool precisely the content
regulated mode exists to withhold. Each record carries its `status`, so a `proposed` record
is distinguishable from an `accepted` one even though the tool doesn't tag it `[unratified]`
the way rendered text does.

## `list_facts`

```python
list_facts(
    include_superseded: bool = False,
    status: str | list[str] | None = None,   # proposed | accepted | superseded | rejected | deprecated
    files: list[str] | None = None,          # repo-relative paths, read as get_task_context reads them
    query: str | None = None,                # every word must occur in statement or source
    ids: list[str] | None = None,            # exact fact ids
    supports: list[str] | None = None,       # decision ids; facts attached to any of them
    limit: int = 25,                         # clamped to 1..100
    budget_chars: int = 24000,               # clamped to 4000..40000
) -> ToolResult                              # one text block holding a JSON object
```

The `retrieve_decisions` counterpart for the facts layer, bounded. A store with a few hundred
facts used to produce an answer of well over 100,000 characters that the host replaced with a
notice; the answer is now one JSON object:

```json
{"matched": 165, "returned": 25, "omitted": 140,
 "counts": {"status": {"accepted": 155, "proposed": 10}},
 "facts": ["<full Fact dicts, newest valid_from first, id descending>"],
 "omitted_ids": ["<ids of omitted facts, as many as fit>"],
 "hint": "140 more matched; limit=25 cut the list. Read them with list_facts(ids=[...]) (ids in omitted_ids). Narrow with files=[...] or query=..., or raise limit (max 100)."}
```

When cut, `omitted_ids` lists the omitted fact ids in pool order; read them with
`list_facts(ids=[...])`. `omitted_ids_unlisted` counts ids that could not fit and appears
only when positive. Neither key appears on an uncut answer.

Facts come back in full, newest first (facts carry no `kind`, so there is no mistakes-first
order), added while the count stays within `limit` and the text within `budget_chars`. A fact is
never cut in the middle. `hint` names the bound that cut the list, or says why it is empty.

`retrieve_decisions(query=…)` returns matching facts beside the decisions; `list_facts` stays
the tool that lists and filters facts alone.
`counts` covers every fact the proposal policy lets through, history included, whatever the
filters say. The default hides `superseded`, `rejected`, retired and expired facts (a fact
is expired when its `valid_to` has passed, whatever its `status`: it carries `"expired":
true`, and `counts` holds `"expired": <how many>` when any has); `include_superseded=True`
shows them, and so does `status`, which takes one value or a list and replaces the default
exclusion. Filters combine with AND; an empty one is ignored. `files` match facts anchored to
those paths (read the way `get_task_context` reads file seeds; the graph is read without a lazy
sync, so the tool stays read-only), and `unresolved_files` says, for each path nothing could
read, why. `query` words must all occur in `statement` or `source`. `ids` returns those facts.
`supports` takes decision ids and keeps the facts attached to (supporting) any of them; an
unknown id matches nothing, with no error. Facts are not re-pointed when a decision is
superseded, so pass the predecessor's id too to see its evidence. The proposal policy applies
as it does to `retrieve_decisions`: a proposed fact outside the surfacing window, or any
proposed fact in regulated mode, is omitted.

## `find_entity`

```python
find_entity(
    name: str, file_path: str | None = None, budget_chars: int = 24000,
) -> ToolResult
```

Looks up an `Entity.entity_id` by name — the tool that lets `get_entity_history` be reached
without reading the store directly. Tries an exact descriptor match (canonicalized `name` +
`file_path`) first; if that misses, falls back to a name-only scan across all entities.

- A single store match (exact or name-only) is returned as found. If the exact lookup
  misses and the sole name-only match names another file, `hint` says so.
- Multiple name-only matches (the same name reused across files, with no `file_path` given
  to disambiguate) are returned as `candidates`. Pass `file_path` to narrow by file.
- On a full miss with a non-blank name, the lookup tries the code graph if available.
  This lets `Type.member` with its `file_path` reach a method the graph names `.member()`.
  The tool returns a single named entity as found or offers the matching identities as
  candidates. Use `entity_id` to distinguish candidates in the same file.
- Spelling twins of one file (an entity named `src/sidegraph/store.py` beside one named
  `store.py` at that path) answer as one entity, the one named by the basename. Two files
  are never merged. [`get_entity_history`](#get_entity_history) lists the records bound to
  any twin.

**Returns**, on a match: `{"found": true, "entity_id": str, "canonical_name": str,
"descriptor": {"name": str, "file_path": str | None} | None, "last_seen_node_id": str |
None, "bindings": [{"record_id": str, "record_type": "decision" | "fact" | "unknown", "tier":
int, "status": str}, ...]}` — `record_id` is the id of whichever bound *record* the binding
belongs to (a `Decision` or a `Fact`; `AnchorBinding.record_id` was renamed from
`decision_id` when facts started sharing the same anchoring machinery), and `record_type`
tells you which one it resolved to, so a caller knows whether the id is a decision or a fact
without guessing (`retrieve_decisions(ids=[…])` returns a decision's full record; a fact is
listed by `list_facts`). The types of all the bindings come from one read of the index.
`"unknown"` means the record exists in neither table: a binding whose record file was
removed by hand or lost in a merge. Treat it as a dangling anchor, not as a decision to
fetch. On ambiguity:
`{"found": false, "candidates": [{"entity_id": str, "canonical_name": str, "file_path": str |
None}, ...]}`. On no match, the answer is `{"found": false, "hint": ...}`. The hint
distinguishes a graph match that reached no memory entity, no match for the name as given,
and a lookup with no graph available.

The answer is one JSON text block, with no output schema or structured copy (`.data` is
`None` for MCP clients). `budget_chars` is clamped to 4,000..40,000, default 24,000.
Bindings are whole rows. When cut, `omitted` counts the remaining bindings and `omitted_ids`
lists their record ids in binding order, as many as fit; `omitted_ids_unlisted` appears only
when some ids also do not fit. `hint` points to `get_entity_history(entity_id=...)`,
`retrieve_decisions(ids=[...])` and `list_facts(ids=[...])`. Ambiguous candidates are bounded
the same way, with `candidates_omitted` and entity ids in `omitted_ids`. The hint points to
`file_path` for narrowing by file and to `entity_id` when all candidates share the supplied
file. Oversized entity text (`canonical_name`, `descriptor.name`,
`descriptor.file_path`, `last_seen_node_id`; candidate `canonical_name` and `file_path`) is
clipped with an explicit hint. Entity and record ids are preserved. Ordinary uncut answers
keep their previous JSON shape and carry no remainder fields. A miss or a unique name-only
match in a different file carries a lookup hint. That hint comes before any omission or
clipping hint.

## `get_entity_history`

```python
get_entity_history(
    entity_id: str,
    status: str | list[str] | None = None,   # narrows the history
    limit: int = 25,                         # clamped to 1..100
    budget_chars: int = 24000,               # clamped to 4000..40000
) -> ToolResult                              # one text block holding a JSON object
```

`entity_id` is the durable `Entity.entity_id` (a ULID) — **not** a decision id and not an
entity's display name; get one from `add_decision`/`supersede_decision`'s `entities` field or
from [`find_entity`](#find_entity). Returns every decision **and** fact with any binding to
that entity, newest (`valid_from`) first, regardless of binding status or decision/fact
status (superseded and retired records are the "tried before" chain, so they are included;
a retired decision carries its `retired` object with the reason; a record whose `valid_to`
has passed carries `"expired": true`, in its short row too), except that
a `proposed` record obeys the proposal-surfacing policy like every other raw listing: it is
left out under `SIDEGRAPH_UNRATIFIED=off` or once it is older than the surfacing window.
`list_proposed` and `sidegraph-ratify` still show the whole review queue.

The tool resolves every binding's record type in one read of the index, then loads each
record with the getter its type names. A binding whose record exists in neither table stays
skipped (`find_entity` reports such a binding as `"unknown"`).

**Returns:** one JSON object, `{"entity_id", "matched", "returned", "omitted", "records",
"omitted_records", "omitted_ids", "omitted_ids_unlisted", "hint"}`. An entity can hold
hundreds of records, so the answer fills in this order:

1. `records`: full `Decision`/`Fact` dicts (`model_dump(mode="json")`, all fields, with
   `"record_type": "decision" | "fact"`), newest first, up to `limit` and up to half of
   `budget_chars`, and at least one when a full record fits the response budget; otherwise
   the newest appears only as a short row or an id.
2. `omitted_records`: every other record as a short row `{id, record_type, kind (null for a
   fact), status, valid_from, title}` (the title or statement clipped to 80 characters, about
   225 characters a row), as many rows as the rest of the budget holds.
3. `omitted_ids`: the ids of the records that did not fit even as rows, newest first;
   `omitted_ids_unlisted` counts ids the budget cut as well.

Nothing is dropped silently: a superseded record is at worst a short row or a bare id, and
only a proposal the surfacing policy withholds is left out. Read an
omitted decision locally with `Store.get_decision(id)` and an omitted fact with
`Store.get_fact(id)` on the configured store, or narrow with `status=[...]` (for example
`["superseded"]`). Explicit-id `retrieve_decisions`/`list_facts` calls still obey the
proposal-surfacing policy and may omit older or regulated-mode proposals.
`omitted_records` and `omitted_ids` appear only when something was left out.

## `get_task_context`

```python
get_task_context(
    files: list[str] | None = None,          # repo-relative paths
    entities: list[dict] | None = None,       # [{"name": str, "file_path": str | None}, ...]
    structure_budget: int = 4000,
    memory_budget: int = 6000,
    intent: str | None = None,               # optional label for what asked
) -> str
```

The main day-to-day read path. Runs a best-effort lazy `maybe_sync()` first (a sync failure
degrades to un-synced retrieval, never an error), resolves `files`/`entities` into seed nodes,
and returns a rendered Markdown string with up to five sections — accepted mistakes (with
accepted inline evidence facts), accepted decisions (with accepted inline evidence), accepted
known facts (standalone), related accepted memory, and unratified proposals —
under the given character budgets.

Inside the mistakes and decisions sections the records of a symbol named in `entities` come
first and take the budget first: the named symbol's mistakes, then its decisions, then the
mistakes and the decisions of the other symbols of the named files. A file's own graph node
stays outside the symbol group even when explicitly named in `entities`. A call that names only
files places first the records bound to a file itself and to none of the symbols the call
reaches, mistakes before decisions, then the mistakes and the decisions of the file's symbols. See
[retrieval: named symbols](retrieval-internals.md#named-symbols-what-you-named-comes-first).

Related memory reached by expansion shows at most 5 short
lines with ids, plus a count of the rest; see
[retrieval: two-tier rendering](../concepts/retrieval.md). See
[retrieval: facts](../concepts/retrieval.md#facts-inline-evidence-and-the-known-facts-bucket)
for the inline-vs-standalone split and the guarantee that facts never displace a mistake. The
fact lines in `get_task_context`, `query_decisions`, and the SessionStart map of a store with
no accepted domain show up to 700 characters of the statement (240 in the SessionStart map)
and 300 of the source, with `…` on a clipped part. If either part is clipped, exactly one
` (clipped; full: list_facts(ids=["<id>"]))` note names the call that returns the whole fact.
A fact line of `get_task_context` and `query_decisions` ends with ` (id: <id>)`, after the
clipped note when there is one: the id `supersede_fact` and `list_facts(ids=…)` take. The
SessionStart map shows the same line without the id.
The structural map is not included: call `query_structure` with the same seeds for it.
`structure_budget` sets how far the graph walk that finds related records reaches: it
takes the `structure_budget // 120` nodes outside your seeds that have the most edges
to them.
The related tier reads community bindings and neighbouring entities. The overflow note
points to `retrieve_decisions(query=...)`. See
[retrieval: bucket C](../concepts/retrieval.md#bucket-c-domains-and-communities). See
[`guides/retrieval-in-sessions.md`](../guides/retrieval-in-sessions.md) for how to read the
output, and [`configuration.md`](configuration.md) for what the two budgets mean and whether
they're configurable beyond these call-time defaults.

Sidegraph identifies Codex agents by thread id and Claude Code agents by a matching
PreToolUse caller row. A detailed, non-degraded accepted decision that this agent already
received in full from an MCP read can become an in-place pointer such as
`- [gotcha] [sent earlier] Title (id: ...)`, with its own kind and any drift/file-bound tags.
The memory budget charges the full body's cost, and budgeted supporting evidence stays in
the answer. When the pointers save enough space, a legend explains that
`retrieve_decisions(ids=[...])` reads the decision again in full.
Facts, related lines, degraded summaries and proposals do not
enter the sent set. This also applies to nearest-anchored records. Grok and callers
without an exact agent identity use no sent state. Compact and clear SessionStart events
reset the sent set of the agent the notice names. The session's own agent is the default when
the notice omits `agent_id`. Deleting the derived index also forgets the sent set.

`intent` is a label for what asked — a skill name, say. It is recorded for local statistics
only (see [`sidegraph-stats`](cli.md#sidegraph-stats)) and never affects what is returned.
The label `drill_down` is reserved for the server's own `drill_down` records and is not
recorded when passed here.

`structure_budget` and `memory_budget` are capped at 40,000 each (no floor), and the whole
text at 40,000 characters, which is under Claude Code's 50,000-character limit. A normal
call (4,000 and 6,000) is far below it. Over the cap, the nearest-anchored records are cut
first, then related memory and the records, the records placed last first, so what the
ranking put first (a named symbol's records, a file's own records) is cut last, always at a
line boundary; a closing note says how many characters were not shown and from which
sections, and the advice blocks (how the seeds were read, what is not in the graph, the
supersede hint, the drift legend when a kept line is `[drifted]`) are kept. Only the records
left in the text count as shown in the usage statistics: a record the cap cut is not
journaled and not counted. Should the advice blocks alone exceed the cap (a seed path of
tens of thousands of characters), they are cut from their front, the last lines of them are
kept, and the closing note says so; a seed path in those blocks is shown clipped to its head
and its file name.

**Returns:** a Markdown string. `"No context found."` starts an answer only when it holds no memory
and no record was found for what you named and refused by the budget (see
[when the memory budget refuses every record](#when-the-memory-budget-refuses-every-record)).
When a seed path (from `files`, or an entity's `file_path`) is not a file the code graph holds,
the string ends with a `## Not in the code graph` block that says what happened to each such
path instead of leaving a bare empty answer:

- a path that exists in the repository but is missing from a **stale** graph (built at a commit
  `HEAD` has moved past): the block gives the build commit and the gap, and says to rebuild
  from the repository root by running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set, then call again;
- the same from a graph that shows no committed change since the build: no commit explains the
  gap, so the file may be newer than the build and not committed yet (rebuild by
  running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set), sit under an excluded path, or be a file type Graphify skips;
- the same when the comparison could not be made: the reason, and the rebuild command if the
  files are new;
- a well-formed path that is a file in **another checkout** of the repository (a sibling linked
  worktree) but not in the one the server reads: the block names the worktree and its branch. Such a path is
  never guessed to be a same-named file of the graph. The advice says: "Rebuilding that graph
  cannot add the missing files: start the session in that checkout to read its graph and records.";
- a well-formed path that is a file in no checkout (it may be on a branch that is not checked out
  anywhere, be misspelled, or be a directory): check the branch and the spelling;
- a path that is not well-formed or points outside the repository (`../x`, `.`, an absolute path
  elsewhere, a drive-letter path no checkout holds): check the path. No rebuild would help, and no
  graph comparison is made for it;
- a path the filesystem itself refused as too long (`stat` answered `ENAMETOOLONG`; what is too
  long depends on the filesystem, and a long name of multibyte characters may be fine): it is
  named on its own line, never read as another file, and the other seeds of the call keep their
  advice.

The paths named are the ones [the seed ladder](#seeds-are-read-tolerantly) could not read, in
their normalised spelling: `./pkg/n.py`, `pkg//n.py` and an absolute path under the repository
root, or under another checkout of the repository, all name `pkg/n.py`, so a file that exists but is not in the graph gets the graph-state
advice above whichever way it was written (a path that is a file only in another checkout gets
the other-checkout sentence instead). The `N` of "N of M seed paths" stays the number of
distinct paths as you wrote them.

Nothing is added when the graph holds every seed, and then no git call is made. The block belongs
to `get_task_context` only; `query_structure` and `query_decisions` are unchanged.

In a **linked worktree** that has no graph of its own, the retrieval tools (`get_task_context`,
`retrieve_decisions`, `query_structure`, `query_decisions`, `drill_down`) open the main checkout's
graph (see [the Graphify integration](../integrations/graphify.md#linked-worktrees-read-the-main-checkouts-graph))
and sync it index-only (no tracked file is rewritten); `list_facts(files=…)` and
`list_domain_candidates` read only the worktree's own graph. The `## Not in the code graph` block is then worded for it:

- a seed that exists only in the worktree gets "This worktree reads the main checkout's graph,
  which does not hold files that exist only on this branch." with no freshness check, because the
  graph was never built from that file. It adds: "Rebuilding the main checkout's graph cannot
  add them: build a graph in this worktree by running `graphify update .` with the environment
  variable `GRAPHIFY_NO_AUTO_REFRESH=1` set from its root, and later calls read it.";
- a seed that also exists in the main checkout gets the stale or current verdict above, with the
  advice to rebuild in the main checkout (rebuild it in `<main>` by running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set).

When no graph could be opened and the call named at least one seed, the string ends with:

```
## No code graph
No code graph at <path>: memory anchored to code cannot be looked up. Build it from the
repository root by running `graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set.
```

`<path>` is the graph the server looked at: the store's own, or, in a linked worktree whose main
checkout has none either, the main checkout's, with "Build it in the main checkout `<main>` by running
`graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set." A graph that is there and cannot be read (permissions, a corrupt file) reads
"The code graph at `<path>` is not readable" instead of "No code graph at". A call that has a reader
is unchanged by this block.

### Seeds are read tolerantly

A seed the graph does not hold as written is read through a short ladder before it is given up
on. Each rewrite is a guess, and a `## How your seeds were read` block after the rendered text
(before the not-in-graph block) says so, one line per seed. Seeds that resolve as written are
never touched: a call whose seeds all resolve gets no block and costs nothing extra.

For a file path (`files`, or an entity's `file_path`):

1. **Normalised.** Surrounding whitespace, a trailing `:12` or `:12:3`, a leading `./`, doubled
   slashes, `a/../b` and an absolute path under the repository root all read as the repo-relative
   path (an absolute path or a `.worktrees/...` path under another checkout of the repository
   reads as the path inside that checkout): `` `./pkg/n.py` → read as `pkg/n.py` (normalised) ``. A file that is itself named like a
   location (`notes:12`) is tried as written before the location is stripped.
2. **A file on disk is never swapped for another.** A path that is a file in the repository (this
   checkout or any other checkout of it), with
   exactly that letter case, but not in the graph is not guessed to be a different file with the
   same name. It goes to the not-in-graph block.
   Letter case is compared exactly, even on a case-insensitive filesystem; a path that differs
   from a graph file only by case reads as that file, marked `guessed: different letter case`
   (two such files are ambiguous).
3. **Directory.** A path with files under it in the graph reads as a directory: up to 8 files,
   shallowest first. A directory of more than 24 files is listed, not read, with its five largest
   subdirectories and their file counts (with some of its top-level files when the subdirectories
   leave room), so you can pass a file or a smaller directory. A trailing slash means "a directory" and skips step 4;
   it does not hide a file the graph holds under that name: `pkg/m.py/` reads as `pkg/m.py` (step 1).
4. **The shortest tail that matches.** Each tail of the path, longest first, is matched against
   the graph's files, and the first tail that matches anything decides. One file: it is read,
   marked `guessed: the only file with that path ending` (or `with that name`, when only the file
   name matched). Several files: the seed is reported as ambiguous with up to five candidates and
   nothing is read. A path outside the repository (`../x`, `.`) is never matched.

For an entity `{"name", "file_path"}`: an entity that resolves as written is untouched. A
`file_path` the graph lacks goes through steps 1, 2 and 4, and the seed is rewritten only when the
entity is in the file that comes out. Failing that, the name alone is tried across the
repository, and a `Type.member` (also `Type::member`, `Type#member`) is found through the
graph's owner edge: one match is read, several are reported as ambiguous. A name with no file
that matches several symbols is **reported as ambiguous and not read**; it used to be expanded
to all of them, and the list counts distinct files, not nodes. A name that matches nothing gets
its own line: `` `Frobnicate` → matches no symbol in the code graph ``, and a name missing from
a file the graph holds says `` matches no symbol in `pkg/m.py` ``. An entity whose `file_path` is
in the graph, or is a file on disk that the graph lacks, is never moved to another file (the
latter gets the not-in-graph advice). A rewritten or ambiguous entity seed keeps the original as an
exact seed, so a record stored under the original file keeps the tier it always had.

A guessed seed ranks below the ones you got right. When at least one seed resolved as written
to a node of the graph, the records of the guessed ones appear in `## Related` and
`## Known facts`, after every record of the seeds you got right (their related records, their
superseded history, global decisions and facts) have had their budget; when none did,
the guessed seeds act as the seeds. The block lists at most ten seeds, then `… and N more seeds`. Telemetry records a rewritten path
under the path that was read, and a directory under its normalised key, not its files.

### An empty answer says why

Besides the not-in-graph block, a call that gave **no** `files` and no `entities`, and whose
answer is exactly `No context found.`, ends with:

```
## Why this is empty
No files or entities were given, so nothing could be matched. Pass files=[…] with the
repo-relative paths you are working on, or entities=[{"name": "…"}] when you know a symbol's
name and not its file.
```

A seed with neither a name nor a path (`files=[""]`,
`entities=[{}]`, blanks) counts as no seed. With no code graph the block also says to build it first
(`graphify update .` with the environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set). Every other empty answer already says why: a path the
graph lacks gets the not-in-graph block, a name that matches nothing gets its own line above, and
a missing graph gets the `## No code graph` block above. When an empty primary lookup gains
[the nearest anchored records](#the-nearest-anchored-records), the answer instead starts:
"No record is anchored to the files you named; the records of the nearest anchored files follow."
The sentence naming those files goes under `## Nearest anchored`.
When the files or symbols you named do have records of their own (bound to them, not to a graph
neighbour) and the memory budget refused them, that lead is not used: the answer starts with
`N record(s) found for what you named did not fit memory_budget=B: call again with a larger
memory_budget to get them.`, followed by "The records of the nearest anchored files follow."

### When the memory budget refuses every record

A call that names files or symbols, finds records bound to them and places none because the
`memory_budget` is smaller than the first one no longer answers `No context found.`. The whole
answer is the sentence `N record(s) found for what you named did not fit memory_budget=B: call
again with a larger memory_budget to get them.`, followed by the usual advice blocks. `N` counts
the refused records bound to the named files or symbols themselves: a refused graph neighbour's
record, or a global one, is not counted. `B` is the budget the call really had (at most 40,000).
At the largest budget there is nothing to raise, so the sentence reads `... did not fit
memory_budget=40000, the largest allowed: name fewer or narrower seeds, or read it with
retrieve_decisions(files=[...]).` A call that found nothing, a call whose only refused records
belong to neighbours or are global, and a call that named nothing, still answer `No context
found.`. `query_decisions` answers the same sentence with
`budget_chars`. `retrieve_decisions` already said it in `hint`: when `matched` is positive and
`returned` is 0 because of the budget, the hint reads "N matched, but the first one does not fit
in budget_chars=B."

### The nearest anchored records

When an available graph does not contain an explicitly requested file, the memory read
also checks exact durable descriptor paths. Eligible decisions and facts can then arrive as
`[file-bound]`: declared applicability to that file, with symbol anchors the graph cannot
verify. This reads no neighboring path as an exact match and changes no anchor or binding.
Ordinary verified seed routes take precedence over the marker. Named-entity requests,
ambiguous/directory guesses and graph-present orphan handling keep their existing rules;
with no graph reader at all, this fallback is unavailable. The file still appears in the
not-in-graph diagnostic, and proposal policy, history, mistakes-first and budgets still apply.

A file seed that no read could place, and one that resolved with no current record anchored to
it, is not a dead end: the files around it often carry the memory you wanted. For each such file
seed the reply says where the nearest memory is, in one sentence. A seed qualifies when it is
a file path read as given or as one other file, and it either names a file the graph lacks (a
path inside the repository) or names one with no current record of its own. A directory, an
ambiguous seed, an entity seed and a path outside the repository get none.

```
## Nearest anchored
No current record is anchored to `core/a.py`. Nearest anchored: `net/c.py` (linked in the code graph, 2 records), `core/b.py` (same directory, 3 records).
```

- **Anchored** means a live or degraded binding (the two through which a record is shown) from a
  current record (accepted, or proposed and inside the proposal window, and not past its
  `valid_to`) to an entity in a file the graph holds. An orphaned binding, a rejected or
  superseded record (a superseded one shows only as a "tried, reverted" line) and a record on a
  file the graph lacks do not make a file anchored. A seed path the graph does not hold that has
  open records bound to it (a binding of any status, for instance a file that exists only in a
  worktree) first reads eligible exact-file memory as described above. When records remain
  unshown, it says so instead of "No current record is anchored":
  `` `pkg/new.py` has 1 more record(s) bound to it through anchors the graph cannot resolve: retrieve_decisions(files=["pkg/new.py"]) lists decisions; list_facts(files=["pkg/new.py"]) lists facts.``
  followed by `Nearest anchored: …` when there are anchored files near it. Records the answer
  already shows (in the main answer or in the nearest anchored records) are not counted, and a
  path with none left gets no such line or contradictory nearest-only advice. Counts cover
  decisions and facts, not just decisions. When pre-cap main placements, or nearest-record
  placements, were subtracted for that path, the remaining count is conservatively "at least N":
  the final hard cap may still cut some of those placements. If every record was placed before
  the cap, a later cap removal may leave no remaining-record pointer, matching graph-present
  behavior; the cut notice and the full listing surfaces remain available.
- **Candidates**, in this order: the anchored files that hold a node next to a node of the seed in
  the graph, the two with the most records; then the anchored files under the nearest ancestor
  directory that has any (at any depth), the two with the most records. Ties go by path. An ancestor
  that holds more than a quarter of all anchored files, and more than four of them, is the
  repository's hub and is skipped, and the repository root is never used. The two lists are merged without repeats and cut to three
  files. A directory label is `same directory` or ``under `dir` ``.
- **One sentence per seed**, at most three, then `… and N more seeds with no anchored record`. A
  seed with nothing anchored near it and no records bound to it gets no sentence. The sentences
  go under `## Nearest anchored`, after the other blocks; if the primary lookup is empty and no
  nearest memory survives the hard cap, they go under `## Why this is empty` instead.

When the main answer has **no decision memory** (no mistake, decision, fact, related or
unratified line), the records of the files the sentences name
follow under `## Nearest anchored records (not anchored to your files)`, rendered like the main
answer with their headings one level lower and the supersede line once at the very end. The
block carries the memory guard line itself when the main answer has none (an empty answer). A
main answer that already has memory gets the sentence alone, so no record shows twice. Those
records count as shown in the local statistics (their render counters are added to the call's),
and the neighbour files are never recorded as seeds.
If the hard cap removes every nearest record, the answer omits that records block and its
supersede hint, and an empty primary lookup keeps its first line ("No context found.", or the
budget sentence when the budget refused the named file's records) and `## Why this is empty`.

## `query_structure` / `query_decisions`

```python
query_structure(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    budget_chars: int = 4000,
) -> str

query_decisions(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    budget_chars: int = 6000,
    intent: str | None = None,
) -> str
```

Explicit map and memory reads, for a cheap follow-up — same `files`/`entities` seed shape,
same lazy-sync behavior, same underlying ranking code (neither duplicates `get_task_context`'s
logic).

- `query_structure` renders only the `## Structural map` block. It omits pathless engine
  artifacts and returns the node lines that fit the walk and character budgets. Portal Agent
  View reports when node lines were cut. An empty map returns `"No structural context found."`.
  Without a graph reader the tool returns `"No graph reader available; structural map omitted."`.
- `query_decisions` renders `## ⚠ Known mistakes & gotchas`, `## Decisions` (with inline
  `evidence:` lines), `## Known facts` (standalone facts), `## Related`, and
  `## Unratified proposals` (proposed records inside the surfacing window, last), with no structural
  map. The graph walk supplies neighbouring entities to bucket C along with the seeds'
  community bindings. It degrades like `get_task_context`:
  named-seed resolution needs a reader, but `scope: global` decisions still surface without
  one.
  Over its 40,000-character cap it cuts the records placed last first, as `get_task_context`
  does, so what the ranking put first (a named symbol's records) is cut last.

`query_decisions` uses the same per-agent `[sent earlier]` behavior as
`get_task_context`, including when the earlier full body came from `retrieve_decisions`.
A pointer keeps its position and the supersede hint; explicit-id listing calls read it in full.

`query_decisions` takes the same optional `intent` as `get_task_context`: a label for what
asked, recorded for local statistics only, never affecting what is returned.

**Neither tool has the seed ladder.** They match the seeds exactly as written. A path spelled
`./pkg/mod.py` or `mod.py`, which [`get_task_context` reads](#seeds-are-read-tolerantly) as
`pkg/mod.py`, finds nothing here, and `query_decisions` answers `No context found.` with none of
the blocks that explain why: no `## How your seeds were read`, no `## Not in the code graph`, no
`## Nearest anchored`. When a path might be spelled loosely, call `get_task_context` first.

`query_structure` and `query_decisions` take `budget_chars` (capped at 40,000, no floor) and share the
40,000-character cap on the whole text; a cut says so in a closing note that names the
section and the hint to lower `budget_chars`.

**Returns:** a Markdown string (or the tool-specific "nothing found" message above).

## `drill_down`

```python
drill_down(
    domain_slug: str,
    limit: int = 25,                         # clamped to 1..100
    budget_chars: int = 24000,               # clamped to 4000..40000
) -> ToolResult                              # one text block holding a JSON object
```

Walk one [`Domain`](../concepts/mind-model.md): its WHY-IT-EXISTS summary, its accepted
subdomains (title + one-liner), a capped member sample (the domain's members in the membership index each sync keeps,
up to 20, deduplicated; path-prefix matches ranked first), and the decisions about it (mistakes
first). Find the slug with `list_domains`. The member sample is **pathful-only and ranked**: a member with no `source_file` (an engine artifact with nothing to point a human at)
is dropped outright, and survivors are ordered members matching `path_prefixes` first, then each
covered community's god node, then everything else in the reader's own node order — so a big
domain's sample favors its most informative members rather than whatever happens to sort first.

`decisions` is the **union** of (a) decisions tagged directly to the domain (Tier-1-bound to its
`domain:<slug>` entity), (b) decisions anchored to any code/doc entity whose current node is a member of the
domain, or, with no recorded node, whose last-seen community is one of the domain's
`communities` — a membership
join computed at call time, deduplicated by
decision id — and (c) decisions anchored to a whole **document** entity whose file_path is
covered by one of the domain's member nodes. This is what makes `drill_down` answer *"the
decisions about the code (or docs) in this area"*: imported (and most) decisions anchor to a
code/doc entity, not the domain abstraction, so without (b) a domain's own decisions never
surfaced under it. The join is bounded to the domain's own members and communities (a decision in a
different domain's never leaks in) and applies the same status/validity filters as
the tagged path (superseded/rejected/retired/expired decisions and orphaned bindings are excluded); it
is store-derived, so it needs no graph reader.

Branch (c) exists for **document corpora**: `sidegraph-import --docs` anchors an ADR/spec
decision to the document's *own* file-level node, but Graphify clusters every doc file-level
node into a single hub community — so that entity's community is essentially never among the
domain's `communities`, which come from the document's *heading* nodes (in per-document
communities) instead. Branch (b) alone therefore misses an imported ADR even when the domain
plainly covers that document via its headings. Branch (c) closes the gap by matching on
file_path instead of community: a decision anchored to a whole-document entity surfaces when
that document's file_path is one the domain already covers (i.e. the domain has at least one
member node — typically a heading — drawn from that same file). It is scoped to *whole-document*
anchors only, never a bare "the file is in a domain-covered path": a code entity's node is
never a document node regardless of which file it's in, so on a code corpus (where a single
file can span many communities) a decision anchored to an unrelated function in that file still
cannot surface just because the file is touched. Branch (c) needs a live graph reader (it
computes the domain's covered file_paths and classifies the anchor from current node data); with
no reader it is skipped and (a)+(b) are unaffected.
Runs the same lazy `maybe_sync()` as the other retrieval tools first.

Works on a `proposed` (not yet ratified) domain too — `status` in the result is the resolved
domain's own status (`proposed`/`accepted`/`dropped`; `find_domain_by_slug` never resolves to a
`superseded` row), since a caller may drill into a domain someone just proposed this session.

**Returns**, on a match: `{"found": true, "domain": {"slug": str, "title": str, "summary": str,
"parent_slug": str | None, "status": str}, "subdomains": [{"slug": str, "title": str,
"summary": str}, ...], "members": [str, ...], "decisions": [str, ...]}` — `members` and
`decisions` are pre-rendered lines, mistakes-first for `decisions`. `members` is `[]` with a
`"note"` key when no graph reader is present; everything else is store-derived and unaffected.

**Bounded.** A large domain holds well over a hundred decision lines, so `decisions` is cut at
`limit` or, with the rest of the answer counted first, `budget_chars`. The rest (`domain`,
`subdomains`, `members` (at most 20), `note`) is kept whole while it takes up to half of
`budget_chars`, measured as serialized JSON; a larger one is bounded: slug, title and member and
subdomain text are clipped to 200 characters and the summary to the room that is left, each with a
marker that counts the characters left out, and what still does not fit is listed from the front
(members first, then subdomains), with `members_omitted` / `subdomains_omitted` counts. The `hint`
says what was bounded, says so when the domain itself (its slug, title or summary) was shown
truncated, and points to `list_domains` for the subdomains left out. A last check drops the
summary, then members and subdomains, if the answer is still over `budget_chars`.
When decisions are left out the result adds
`decisions_total`, `decisions_omitted`, `omitted_ids` (read them with
`retrieve_decisions(ids=[...])`; cut at the budget too, in which case `omitted_ids_unlisted`
counts the ids that did not fit) and a `hint`. The `legend` key is kept only when a shown line
carries `[drifted]`. The usage statistics count only the decisions shown.

**Unknown `domain_slug`:** `{"found": false, "candidates": [str, ...]}`, plus `"closest"` and
`"hint"` when the store has accepted domains. `candidates` holds up to 10 currently-accepted
slugs to retry with (never a guess). The slugs close to the one asked for come first, the closest
first, and `closest` lists them (a domain is as close as the better of its slug and its title
written as a slug; the key is absent when none is close). The other candidates follow in
alphabetical order, and `hint` names the closest three, or says that none is close and, when
accepted domains are left out, how many. A store with no accepted domain answers
`{"found": false, "candidates": []}` and nothing else.

## `list_domain_candidates`

```python
list_domain_candidates(
    min_members: int = 5,
    paths: list[str] | None = None,
    limit: int = 100,                        # 0 = no count limit
    budget_chars: int = 24000,               # clamped to 4000..40000
) -> ToolResult                              # one text block holding a JSON object
```

Read-only projection of the bootstrap candidate machinery — the machine half of the
[`sidegraph:name-domains`](../../plugin/sidegraph/skills/name-domains/SKILL.md) skill (see
[mind model](../concepts/mind-model.md#domain-lifecycle)). **Writes nothing, ever**; safe to
call repeatedly. Built on the same `collect_domain_candidates` selection
`sidegraph-domains bootstrap` writes from, with every one of bootstrap's guards already applied
(label-mismatch rejection, shared-dir/breadth veto on `path_prefixes`, claim skip, within-run
slug dedup, redact-before-slugify) — this tool always shows exactly what the CLI would propose.

Every not-yet-claimed community at or above `min_members` is a naming candidate, pre-grouped by
shared top-level path (a structure hint the agent is free to regroup, merge, or rename).
`min_members`/`paths` mirror `sidegraph-domains bootstrap`'s own knobs; the `name-domains`
skill's default call omits both and lets the agent narrow in conversation instead.

**`limit` defaults to 100** — the top 100 significant communities, in deterministic
community-id order (same order `sidegraph-domains bootstrap --limit` applies its own cap in).
On a monorepo-scale corpus the unbounded list is a ~276K-token dump (a real cross-project
finding: Apache Airflow returns 2,578 candidates at default settings). Pass an explicit
`limit=N` for another count, or `limit=0` to lift the count limit — the **"all" convention**,
mirroring `sidegraph-domains bootstrap --limit 0`. `limit` keeps this meaning here (it is not
clamped to 100).

**`budget_chars` bounds the answer as well.** The candidates run by path (groups sorted by path,
then `ungrouped`); the largest prefix whose serialization fits the budget is kept and a
candidate is never cut. So the default call can show fewer than 100 candidates (about 58 of 747
on one real corpus), and `limit=0` lifts the count limit, not the budget. When either bound
cut anything, `truncated` is `true`, `omitted_by_budget` counts what the budget left out, and
`note` names every cause that applied and how to narrow: `paths=[...]` (later paths are the
ones left out), `min_members`, or a larger `budget_chars` (max 40,000). `total_candidates`
and each group's `member_total` count what is in the response; empty groups are dropped.

**Returns:** `{"graph_version": str | None, "total_candidates": int, "total_significant": int,
"truncated": bool, "already_claimed": int, "skipped": {"below_threshold": int, "filtered": int},
"groups": [{"path": str, "member_total": int, "candidates": [{"community": str,
"suggested_slug": str, "suggested_title": str, "members": int, "top_members": list[str] (<=3),
"top_file": str | None, "has_label": bool, "anchor": {"name": str, "file_path": str | None} |
None}, ...]}], "ungrouped": [...same candidate shape...]}`. `total_candidates` is how many
candidates THIS response actually includes (post-`limit`, post-`already_claimed`);
`total_significant` is the full significant-community count before `limit` truncated it AND
before the separate `already_claimed` skip — the two can differ even when `truncated` is
`false` (some of what `limit` let through was already claimed), but `truncated` specifically
means "the limit or the budget cut candidates you never even got to see," and a `"note"` key
spells out the narrowing options whenever that's the case. `anchor` is the community's god-node
resolved to a durable
name+file_path Descriptor — feed it back as a `Domain.seed_anchors` entry (via
`propose_domains`/`add_domain`) instead of the volatile `community` id, which does not
survive a fresh clone or graph rebuild. A candidate groups under its own derived
`path_prefixes` when it has one, else under a clear majority top-level directory among its
members — a candidate with neither lands in `ungrouped`, never silently dropped.
`already_claimed` counts communities excluded because a non-superseded domain (or a slug
collision) already claims them — never listed in `groups`/`ungrouped`. With no graph present,
returns the same all-empty shape (`truncated: false`, `total_significant: 0`) plus a `"note"`
key instead of erroring.

## `list_domains`

```python
list_domains(
    status: str | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
) -> ToolResult
```

The bounded, full-listing counterpart to `list_proposed` (proposed-only) and
`list_domain_candidates` (unclaimed-only). `status`, when given, filters to one of
`"proposed"`/`"accepted"`/`"dropped"`/`"superseded"`; omitted returns every status.
`ids` matches domain ids (`Domain.domain_id`, the row's `id`, never its slug); an id of 8 or more
characters may be shortened, and `id_lookup` and `hint` report what each shortened id became, as
for [`retrieve_decisions`](#a-shortened-id).
`query` is case-insensitive whitespace-separated AND terms searched across slug, title and
summary joined with newlines. Filters combine with AND; blank query and blank-only ids are
ignored. `limit` is clamped to 1..100 and `budget_chars` to 4,000..40,000. Read-only — writes
nothing, ever; safe to call repeatedly.

**Returns:** one text block containing compact JSON: `{"matched": int, "returned": int,
"omitted": int, "domains": [...], "hint": str | null}`. Counts are after filtering and
before bounds; no matches means all three counts are zero. `domains` is the largest fitting
initial prefix of complete rows, sorted by slug. Each row retains the existing fields:
`{"id", "slug", "title", "summary", "status", "member_count", "path_prefixes",
"seed_anchor_count", "parent_slug", "child_slugs"}`. `member_count` remains
`len(domain.communities)`. Parent/child lineage comes from the full store even when filters
exclude relatives. A cut adds `omitted_ids` in pool order, to read with
`list_domains(ids=[...])`, and `omitted_ids_unlisted` only when some ids do not fit. Neither
key appears on an uncut answer. `hint` identifies the bound and suggests filters. Only when
no domain row fits does it name a local Python fallback for the first omitted domain:
`Store.get_domain("<id>")` on the configured store. It returns the full model, including
`seed_anchors`, for both per-record and packed layouts. Open the configured store with
`with Store(store_path) as store:` and call `store.get_domain(id)`; a domain may no longer
have an individual `.json` file. If the id itself cannot fit the hint, use
`Store.iter_domains()`. This local Store access can rebuild the derived index; it is distinct
from the read-only MCP listing.
When `limit` cuts the list, the hint suggests filters and raising `limit` only below 100. Empty
stores say `No domains in the store.`; empty filtered matches name active filter keys without
echoing their values. This is the provisional MCP return shape and sends no output schema or
structured duplicate.

## `propose_decisions`

```python
propose_decisions(
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
    facts: list[dict] | None = None,   # STANDALONE fact drafts — see below
) -> list[dict]
```

Each `drafts` entry is a `DraftDecision`: `{"title", "kind": adr|lesson|constraint|gotcha,
"context", "choice", "rejected"?, "consequences"?, "anchors": [{"name", "file_path",
"relation"?}], "initiative"?, "supersedes"?, "tags"? ([str], free text), "layer"?
("business"|"technical"), "facts"? ([DraftFact], attached — see below)}`. Runs the
deterministic pipeline in `capture.propose`: redact secrets (title/context/choice/rejected/
consequences **and** tag and initiative text) → dedup (conservative, same kind+canonicalized
redacted title on a shared anchor entity) → validate → write with `status="proposed"` → anchor best-effort
(per-anchor `relation` carried through) → bind an initiative if named or derivable from the
current branch of the repository the store lives in → bind tags → write each of the draft's
own `facts` (attached — see below). Per-draft failures don't abort the batch: a step that
fails after the write leaves the result `written` with a `reason` naming the step; an error
in an incomplete pipeline makes that draft `rejected` with an `internal error` reason;
a store-operation failure can still have left a canonical record on disk.

**Returns:** a list of `ProposeResult` dicts, one per draft, in the same order:
`{"status": "written" | "deduped" | "rejected", "decision_id": str | None, "reason": str |
None, "redactions": int, "anchors_skipped": list[dict], "anchors_orphaned": list[dict],
"facts": list[dict], "neighbors": list[dict], "ratified_by": str | None,
"auto_ratify_error": str | None}`.
`anchors_skipped` is `[{"name": str, "reason": "ambiguous", "candidates": list[str]}, ...]` —
anchors whose name matched more than one graph node (`candidates` capped at 5), so no precise
Tier-2 leaf was created for them; empty when every anchor resolved cleanly, there were no
anchors, or no graph reader was present. Identical path-less external stubs (the per-file stubs newer Graphify emits for an imported name such as `BaseModel`) count as one match. `anchors_orphaned` is `[{"entity_id",
"canonical_name", "tier": 2, "reason": str}, ...]` for anchors that resolved to nothing —
the leaf is still written but skipped by graph-bound retrieval; exact missing-file
applicability remains available as described above. `facts` is one
`ProposeFactResult` dict per entry in that draft's own `facts` list (empty when the draft
had none) — see below for the shape.
`neighbors` lists up to 3 live decisions already reachable via the draft's own anchors, newest
first. `ratified_by` is the `auto:<policy>` stamp when an
[auto-ratification policy](../guides/capturing-decisions.md#5-auto-ratification-policy)
accepted the record at write time (`null` otherwise — always under the default `manual`);
`auto_ratify_error` is `null` unless an attempt failed. `status` keeps its write-action
meaning: an auto-ratified draft still reports `"written"`. A `written` result may carry a
`reason`: the record is on disk, but a step after the write (anchors, initiative, tags,
attached facts, auto-ratify) failed and the later steps did not run. For a proposed record
the remedy is to drop it with `ratify(drop=[...])` and propose the complete draft again; for
an accepted one (`SIDEGRAPH_AUTO_ACCEPT=on`), anchors can be added with `add_anchors`, while
initiative and tags cannot be added afterwards. A `rejected` result whose `reason` starts with
`internal error` may have left the record on disk unindexed until the store is reopened: do not
re-propose it in the same session, and check `list_proposed` in the next one. A `rejected` fact
whose `reason` starts with `invalid draft: supports[N]: unknown_decision` wrote nothing for that
fact: fix the id and propose it again in the same session. For a fact attached to a new decision,
that decision was written and the reason names it. Inside a git repository, each element that wrote a record also carries a `commit_hint` ([Commit hint](#commit-hint)).

**Auto-accept (deprecated; each `written` result then carries a `deprecation` key; `SIDEGRAPH_RATIFY_POLICY=auto-all` replaces it and still requires a live anchor):** when the `SIDEGRAPH_AUTO_ACCEPT` environment variable is `"on"` (read at
point of use in this tool shell; any other value, including unset, is off), every decision
draft, its attached facts, and every standalone fact land `status="accepted"` directly
instead of `"proposed"` — the pending-ratification queue is bypassed for this call.
`provenance.source` still stamps `"agent"` regardless, so history never lies about
authorship, only about whether a human reviewed it. **Domain drafts
(`propose_domains`) are never affected by this flag** — they always land `"proposed"` under
it. The stamped alternative is `SIDEGRAPH_RATIFY_POLICY` ([`configuration.md`](configuration.md));
when both are set, this flag wins. Opt-in, off by
default: this removes the store's only noise filter, so it's recommended for solo use, not
team stores — see
[`guides/capturing-decisions.md#4-auto-accept-opt-in`](../guides/capturing-decisions.md#4-auto-accept-opt-in)
and [`configuration.md`](configuration.md) for the env var itself.

### Facts: attached (`draft.facts`) vs standalone (the top-level `facts` param)

Two distinct ways a fact reaches `propose_decisions`, both running the same deterministic
`capture._propose_fact_one` pipeline (redact statement/source → reachability check → dedup
by canonicalized statement on a shared supported-decision or anchor entity → write
`status="proposed"` → anchor):

- **Attached** — a `DraftFact` inside `draft.facts` (i.e. nested in one of the `drafts`
  entries above), each `{"statement", "source", "anchors"? ([AnchorDraft]), "supports"?
  ([decision id, ...])}`. Runs immediately after that decision writes, inside `_propose_one`:
  `supports` always includes the decision just written (plus the draft's own `supports`),
  and a fact with no `anchors` of its own **inherits the decision's anchors** — but bindings
  are minted on the fact's own id, so it survives the decision independently. Its result
  lands in that draft's own `ProposeResult.facts` list, not the top-level list.
- **Standalone** — the top-level `facts` parameter, run through `capture.propose_facts`
  *after every decision draft has been processed*: `{"statement", "source", "anchors"?
  ([{"name", "file_path", "relation"?}]), "supports"? ([decision id, ...])}`. Neither
  `attached_to` nor inherited anchors apply here — a standalone draft must supply at least
  one `anchors` entry or one `supports` id itself, or it would be unreachable and is
  rejected with a reason (`status="rejected"`, no write). These results are appended to the
  overall returned list **after every decision draft's result**, in `facts` order — never
  interleaved with the decision results.

Either way, each result is a `ProposeFactResult`: `{"status": "written" | "deduped" |
"rejected", "fact_id": str | None, "reason": str | None, "redactions": int,
"anchors_skipped": list[dict], "anchors_orphaned": list[dict], "ratified_by": str | None,
"auto_ratify_error": str | None}` (same `anchors_skipped`/`anchors_orphaned` shape as
`ProposeResult`'s, same `ratified_by`/`auto_ratify_error` meaning). An attached fact accepted
through its decision's cascade carries the decision's own stamp.

## `propose_domains`

```python
propose_domains(
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
) -> list[dict]
```

Each `drafts` entry is a `DraftDomain`: `{"slug", "title", "summary", "parent_slug"?,
"path_prefixes"?, "seed_anchors"?}`. Mirrors `propose_decisions` for the domain side — the agent
in-session authoring path (path 2 of 3, see
[mind model](../concepts/mind-model.md#domain-lifecycle)). `seed_anchors`
(`[{"name", "file_path"?}, ...]`) is a durable entity-anchor seed (mirrors `add_domain`'s own
`seed_anchors` param) for an agent-curated merge that has no single clean shared path prefix to
rely on — may be given alongside `path_prefixes`, in place of it, or omitted (default `[]`,
inert until a rule is added later). Unlike a raw community-id seed, `seed_anchors` survives a
fresh clone or a graph rebuild: `ratify` (immediately) and every later `sidegraph-sync` pass
resolve each anchor via `reader.resolve(desc).community`, so a domain's membership follows its
anchored entities rather than a Leiden id that gets renumbered on every rebuild. Runs the
deterministic pipeline in `capture.propose_domains`: redact secrets from title/summary → dedup
by slug (skip, never overwrite, when a non-superseded domain — proposed, accepted, *or
dropped* — already claims that slug) → resolve `parent_slug` if given (hard error if it doesn't
resolve to any domain) → write as `status="proposed"`. A human ratifies later via
[`ratify`](#ratify)/`sidegraph-ratify` — unless `SIDEGRAPH_RATIFY_POLICY=auto-all` ratifies an
eligible draft at write time (stamp `auto:auto-all`) and resolves its membership immediately.
When that membership step hits a problem, the domain stays accepted anyway, and
`auto_ratify_error` opens with `activation:` followed by a controlled unresolved-membership or operation-failure
notice with a sync retry hint, or a `path rule too broad` notice, which means the
`path_prefixes` claim was rejected and only the `seed_anchors` that resolve, if any, are
still applied. Per-draft failures don't abort the batch: a step that fails after the write
leaves the result `proposed` with a `reason` telling you to review the domain's
`path_prefixes` and anchors before ratifying, and a failed TOC rebuild adds a `toc:` line to
the `warnings` of every auto-ratified result.

**Returns:** a list of `ProposeDomainResult` dicts, one per draft, in the same order:
`{"status": "proposed" | "skipped" | "rejected", "domain_id": str | None, "reason": str |
None, "redactions": int, "warnings": list[str], "ratified_by": str | None,
"auto_ratify_error": str | None}`. `status` keeps its write-action value even when
auto-ratified: an eligible domain still reports `"proposed"` here, never `"written"` —
`ratified_by` is what tells the two cases apart. Inside a git repository, each element that wrote a record also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `add_domain`

```python
add_domain(
    slug: str,
    title: str,
    summary: str,
    parent_slug: str | None = None,
    path_prefixes: list[str] | None = None,
    communities: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    author: str | None = "agent",
) -> dict
```

Manually author a `Domain` — the third of the three authoring paths (path 3). Always lands
`status="proposed"`: manual authoring is not an exception to the ratification gate —
`ratify`/`sidegraph-ratify` accepts it like any other draft.

`parent_slug`, when given, must resolve to an existing (non-superseded) domain via
`find_domain_by_slug`; anything else is a hard error (never guess a parent). `path_prefixes` and
`seed_anchors` (`[{"name", "file_path"?}, ...]`, durable entity anchors) seed the membership
rule the domain starts with — **only `communities`** is ever refreshed afterward, by `ratify`
(immediately) and `sidegraph-sync`, from those two rules; `path_prefixes`/`seed_anchors` are the
stabilizer inputs to that refresh and are never themselves rewritten (see
[configuration](configuration.md#domain-sync-and-the-toc-cache)). `communities` remains as a
separate, optional immediate seed for a caller that already knows current (volatile) community
ids and wants them visible before the next resolve pass.

`title` and `summary` are **redacted first**, with the same patterns as every other prose
field; the slug is an identifier and is not.

**Returns:** `{"domain_id": str, "status": str, "redactions": int}` (`status` is always
`"proposed"`; `redactions` counts the secret replacements made in the title and summary). Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `supersede_domain`

```python
supersede_domain(
    old_slug_or_id: str,
    new_slug: str,
    new_title: str,
    new_summary: str,
    path_prefixes: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    parent_slug: str | None = None,
    author: str | None = "agent",
) -> dict
```

The lineage-correct rename/re-scope path — wraps the existing `Store.supersede_domain`
primitive (previously reachable only via direct `Store` access, not any tool) as the fourth
domain-authoring surface. `old_slug_or_id` resolves either a `domain_id` or a `slug` (tries the
id lookup first, then `find_domain_by_slug`) — never a guess: one that resolves to nothing is a
hard error. `parent_slug`, when given, must resolve like `add_domain`'s. `path_prefixes`/
`seed_anchors` seed the SUCCESSOR's membership rule **from scratch** — no rule is inherited
from the predecessor; pass its values back explicitly to carry them over. With a
[domain snapshot](store-format.md#the-domain-snapshot), the predecessor's frozen membership
does carry over, to the successor once it is accepted; the successor's own rules apply only
after `sidegraph-domains snapshot --refresh --domain <slug>`.

An accepted domain can be superseded, and it takes one pending successor at a
time (a pending or closed target is refused with a message naming the next step); the one
exception is a *dropped* domain, kept for the mass-drop recovery below. See
[the supersession invariant](../concepts/data-model.md#the-supersession-invariant).

The successor always lands `status="proposed"` — same rule `add_domain` always follows (and
`propose_domains` under the default policy) — and the predecessor stays live until the owner's verdict
reaches `ratify(accept=[...], verdict=...)` for it, which flips an *accepted* predecessor to `superseded`
(append-only: the record stays, fully retrievable, never deleted) in the same operation.
Dropping the successor leaves it exactly as it was. A *dropped* predecessor holds no live
domain, so it is flipped to `superseded` at once (this is what frees its community in the
mass-drop recovery below). The new title and summary
are redacted first, and the result carries `"redactions": int` next to `domain_id`, `status`
and `supersedes`.

Raises (before anything is written) if: `old_slug_or_id` doesn't resolve to any domain;
`parent_slug` is given but doesn't resolve to any domain; or `new_slug` collides with some
OTHER still-live (proposed/accepted) domain (the predecessor itself is excluded from that
check, so the successor may reuse the same slug). This is also the direct fix for [recovering
from a mass-drop](../guides/naming-your-domains.md#recovering-from-a-mass-drop): supersede a
dropped domain with a successor that gets no matching `path_prefixes`/`seed_anchors`, and its
`communities` stays empty — freeing the community for a future `sidegraph-domains bootstrap`
pass to reconsider. With a domain snapshot, keep that placeholder `proposed`: an
accepted successor takes over its predecessor's frozen membership.

**Returns:** `{"domain_id": str, "status": str, "supersedes": str, "redactions": int}` — `status` is always
`"proposed"`, `domain_id` is the successor's, `supersedes` is the predecessor's resolved
`domain_id`. `snapshot_note` (str) is present when the predecessor's membership is frozen
in the domain snapshot. Inside a git repository the result also carries a `commit_hint` ([Commit hint](#commit-hint)).

## `list_proposed`

```python
list_proposed(budget_chars: int = 24000) -> str   # clamped to 4000..40000
```

Renders the `status="proposed"` decisions, facts, *and* domains human-readably, sectioned
"Decisions:", then "Facts:", then "Domains:" (each printed only when non-empty). A queue that
fits `budget_chars` is shown whole; a longer one is shown in part (see below):

- **"Decisions:"** — one block per decision via `format_proposal` (id, kind, title,
  what/why, rejected, learned, provenance) **plus one indented `  evidence: <statement>
  [<source>]  (<id>)` line per still-proposed fact that decision's `facts`/`supports`
  attaches** (`store.facts_for_decision`) — a preview of the ratify cascade: accepting or
  dropping this decision carries those facts with it (see [`ratify`](#ratify) below). A
  proposal whose `valid_to` has passed carries `[expired]` after its title (a fact's block
  too, and an expired `evidence:` line carries it after its statement): it stays in the queue,
  because it still needs a verdict.
- **"Facts:"** — standalone facts only, via `format_fact_proposal` (id, statement, source,
  `supports`, provenance): facts already nested under a decision above are excluded here,
  never double-listed.
- **"Domains:"** — a compact one-liner per domain: id, slug, title, first line of summary,
  **plus the domain's `path_prefixes`/`communities` membership rule** (`paths: ...;
  communities: ...`, each rendered as `(none)` rather than omitted when empty) — so an
  over-broad auto-derived rule is visible at this gate before it's accepted (records an
  auto-ratification policy accepted at write time never appear in this listing).

Returns the literal string `"No proposed decisions, facts, or domains pending
ratification."` if nothing is pending. Same renderer/sectioning the `sidegraph-ratify` CLI
uses with no flags.

**A long queue.** The text never exceeds `budget_chars`, and a block is never cut in the middle.
When the queue does not fit, the first line counts it (`Pending: 31 decisions, 4 facts, 2
domains. Showing 18 decisions, 0 facts, 2 domains.`), the sections fill in order with the
blocks that fit (a block that does not fit is skipped and the fill goes on), and the end lists
what is missing, in the order of the blocks, as `<id> <title head>` entries (then `and N more
ids`). Read every item before deciding its verdict. The hint explains that decision
or fact proposals may be hidden from `retrieve_decisions`/`list_facts` by the proposal
window or regulated mode;
explicit ids do not bypass that policy. Inspect omitted decisions locally with
`Store.get_decision(id)` and omitted facts with `Store.get_fact(id)` on the configured
store, or use `sidegraph-ratify` without flags for the full pending queue. Domains use
`list_domains(status="proposed")`. Ratify what is shown, then call again, or raise
`budget_chars`.

**Returns:** a plain-text string.

## `ratify`

```python
ratify(
    accept: list[str] | None = None,
    drop: list[str] | None = None,
    verdict: str | None = None,  # required to accept, and to drop a record that is not proposed
) -> dict[str, str]
```

Ratifies pending proposals of **any kind** — decisions, facts, and domains share one gate.
Each id in `accept`/`drop` is routed by lookup, decision first, then fact, then domain (never
guessed). `accept` always requires `proposed`, for any kind: a pending decision or fact flips
`proposed → accepted`; a pending domain flips `proposed → accepted` **and mints its paired
`domain:<slug>` abstract entity**.

**The owner's verdict.** `verdict` is the owner's own words that named these records in
the conversation. It is required to **accept** a record, and to **drop a record that is
not `proposed`** (an accepted domain). A call that needs it and lacks it (or carries a
blank one) is refused whole, before anything is written, with an error that says what to
do. A drop of `proposed` records needs no verdict: anyone may withdraw a draft. An
instruction given before the owner could see what would be accepted is not a verdict. The server cannot
verify who is speaking: `verdict` is the calling agent's statement, and its text is not
stored. What is stored is the path: every record accepted through this tool is stamped
`ratified_by="agent-relayed:<git user name>"` (`"agent-relayed"` when git gives no name).
`sidegraph-ratify` run by a person stamps the bare name, and a ratification policy stamps
`auto:<policy>`. A drop stamps nothing.

`drop` requires `proposed` for a **decision or fact** (`→ rejected`, append-only, `valid_to`
set) but accepts `proposed` **or accepted** for a **domain** (`→ dropped`, no entity minted —
an entity already minted by a prior accept is left as-is): decisions and facts are memory
records with a deliberately narrow lifecycle, but domains are the owned abstraction layer, and
retiring an already-accepted one (e.g. to resolve a [cross-branch slug
conflict](store-format.md#merge-semantics-git-resolves-it-not-the-store) — two branches each
independently accepted a domain with the same slug, which `supersede_domain` cannot resolve on
its own) is a legitimate, append-only-safe operation.

**Cascade (facts ride their decision):** accepting or dropping an id that routes to a
**decision** also flips every still-`proposed` `Fact` whose `supports` names that decision, in
the same store transaction — the same end state as ratifying/dropping the fact directly. Each
cascaded fact gets its **own** entry in the returned dict too, alongside the decision's own:
`f"accepted (evidence of {decision_id})"` on accept, `f"dropped (evidence of {decision_id})"`
on drop — so nothing this call actually touched goes unreported, even though the caller only
named the decision id. Dropping a decision cascades a fact only when **every** decision named
in that fact's `supports` now has status `rejected` (a decision drop's own resulting status —
"dropped" is domain vocabulary only); a fact still supporting a live decision, or with an
empty `supports`, is left alone. A fact given directly in `accept`/`drop` (its own id, not via
a decision) is ratified/dropped the same way any standalone fact is — no cascade to report for
it. Order-independence:
`accept=[decision_id, fact_id]` and `accept=[fact_id, decision_id]` produce identical results
— every decision id in `accept` is processed in a first pass (so its cascade always sweeps a
nested fact before that fact's own turn), then everything else.

**Supersession of a live predecessor:** accepting its proposed successor closes it.
Accepting a proposed decision (or domain) that supersedes a still-open record closes that
record in the same operation, at the ratification time; dropping the proposal never touches
it. Writes already guarantee a single pending successor of a live head (a dropped domain can
still be superseded, but it too takes one pending successor at a time), so the refusals that
remain are cross-branch merge cases: accepting a successor whose predecessor chain already has
another live head (`<id> is already superseded by <id>; supersede that one instead`),
accepting a decision whose evidence facts include two successors of the same fact (`decision
<id> cannot be ratified: its evidence facts <id> and <id> both supersede <id>; drop one of
them (in a separate call), then ratify <id> again`), or accepting a domain whose slug an
unrelated accepted domain already holds, returns a clear `"error: ..."` entry and changes
nothing. For the competing evidence facts, drop the unwanted fact in one `ratify` call and
accept the decision in the next: a single call processes `accept` before `drop`, so it would
refuse the decision and then drop the fact, leaving the decision proposed. See
[the supersession invariant](../concepts/data-model.md#the-supersession-invariant).

An id present in both lists is accepted; the drop result for it reads `"<accept-result> (drop
ignored)"`. An unknown id gets a fixed unknown-ID error; an unsuccessful transition
is answered as described below, or with a controlled ratification failure with reopen/inspect
guidance when the status does not explain it. Raw exception text
is omitted. The result's keys remain the caller's requested IDs. One bad id never aborts
the rest of the batch.

**Side effect:** whenever this call actually accepted or dropped at least one domain, it
immediately rebuilds the `SessionStart` TOC cache (`toc_cache` in store meta) — this is what
makes `bootstrap → ratify` turn the TOC on in the same session, without waiting for the next
`sidegraph-sync` pass. A decisions/facts-only call leaves the cache untouched.

**Returns:** `{id: "accepted" | "dropped" | "already accepted" | "already rejected" |
"already dropped" | "error: ..." | "<result> (drop ignored)" |
"accepted (evidence of <decision_id>)" | "dropped (evidence of <decision_id>)"}` — the last
two only ever appear for a fact id that rode a decision's cascade rather than being named
directly.

A record that is no longer pending is answered from its current status. Repeating the verdict
it already has is a no-op, not an error: `"already accepted"` (accepting an accepted record,
for example one the ratify policy accepted at write time), `"already rejected"` (dropping a
rejected decision or fact) or `"already dropped"` (dropping a dropped domain). The opposite
verdict is a refusal that says why, `"error: already rejected; it cannot be accepted"` (`dropped`
for a domain) or `"error: already accepted; it cannot be dropped"` (for a decision it goes on:
`; supersede it if it changed, or retire it with retire_decision if it is a duplicate or its
subject is gone`). Any other
non-pending status keeps `"error: <kind> is not proposed (status: ...); ratify cannot change
it"` (`"error: domain is not proposed or accepted (status: ...); ratify cannot change it"` for
a domain drop). Accepting a domain that is one of several live replacements of the same
domain (a split, which a merge of two branches can leave) succeeds, and its answer carries
`(split: <old> is now replaced by N live domains: <slug> (<id>), ...; each keeps its own
rules. If it should be a single replacement, drop the extra parts with `sidegraph-ratify
--drop <id>`)`. In one call the part accepted last names every part. A domain the snapshot
covers gets the snapshot's wording instead. The generic ratification failure is kept for failures the status does not
explain; a mutation that fails because another writer settled the record in between is
re-read and answered by its new status.

Decisions and facts can be accepted or dropped only while `proposed`; an accepted decision
cannot be retired through `drop`. Supersede an accepted, open head when its claim has changed, or call
[`retire_decision`](#retire_decision) when it is a duplicate or its subject is gone; never edit
canonical status fields. An accepted fact has no retire path: supersede its accepted, open
head when its claim changed. For closed history, follow the
[status-sensitive recovery](../guides/surviving-refactors.md#reading-and-healing-stale-decisions-warnings).
Domain drop has its separate accepted-domain exception.

## `open_portal`

```python
open_portal(open_browser: bool = True)
```

Open Sidegraph Portal for an existing store. The tool returns the loopback URL as text.
The agent should always show it as a clickable link, including the fragment. Set
`open_browser=False` to launch a new Portal without opening a browser. The browser
preference applies when starting a Portal.

Repeated calls reuse the same URL while the Portal is running. The Portal closes when
the MCP server exits or the idle timeout expires. The next call starts a new Portal if
the previous one stopped. When the store is missing, the tool returns setup instructions.
Use [`sidegraph-portal`](cli.md#sidegraph-portal) to launch it from a terminal.

If the queue contains pending proposals, review them and call
[`advise_ratification`](#advise_ratification) with your recommendations.

## `advise_ratification`

```python
advise_ratification(items=[{
    "id": "<proposal-id>",
    "verdict": "edit",  # "accept", "reject", or "edit"
    "reason": "Name the source of the measurement.",
}])
```

Save a recommendation for each pending decision, fact or domain in the Sidegraph Portal
queue. The store must already exist. Advice replaces any previous recommendation for the
same id and leaves the record's status unchanged. The person reviewing the queue applies
the verdict. Advice is stored locally, and SessionStart prunes advice older than 30 days.
Advice qualifies for display while the record is proposed and its canonical body matches
the version reviewed. Reasons follow the input limits above and are redacted before storage.

The response is a JSON object keyed by proposal id. Each value is `recorded` or a refusal
beginning with `error:`.

## `sync_anchors`

```python
sync_anchors(force: bool = False) -> dict
```

Re-anchors the decision store against the current graph and returns exactly what happened —
the diagnostic/heal MCP counterpart to `sidegraph-sync`, and the MCP-first path the
[`heal-anchors`](../../plugin/sidegraph/skills/heal-anchors/SKILL.md) skill leads with.

**WRITES — this is not read-only.** It runs the same rebind pass `sidegraph-sync`/the lazy
`maybe_sync` (used by every retrieval tool) runs: every tracked entity's Tier-2 leaf binding
transitions (`live`/`degraded`/`orphaned`) per the deterministic resolve ladder, Tier-1
community bindings get re-pointed when Leiden renumbered, and every ACCEPTED domain's
`communities` are refreshed from its `path_prefixes`/`seed_anchors`. An entity's own
canonical *descriptor* is rewritten only on a `"moved"` rung (a unique, same-suffix name-only
match after the exact match missed, with the old `file_path` confirmed gone from disk **and**
that same move independently confirmed by COMMITTED git history at `HEAD` — a dirty-tree
hit that isn't yet committed reports `"moved_uncommitted"` instead and touches nothing; see
`SIDEGRAPH_TRUST_DIRTY_TREE` in [`configuration.md`](configuration.md) for the off-by-default
escape hatch); its node-id mapping (`last_seen_node_id`/`last_seen_community`/
`last_seen_graph_version`) updates on that same `"moved"` rung **and** on an exact-match
`"rebound"` rung (same `name`+`file_path` descriptor match as last sync, but the resolved
node id CHANGED since — see the
[rebind ladder](../guides/surviving-refactors.md#the-rebind-ladder)) — never guessed on
`"ambiguous"` or `"orphaned"`.

Unlike the silent lazy sync every retrieval tool runs (a sync failure there just degrades to
un-synced retrieval — nothing is ever reported), this tool never swallows a sync failure
quietly: call it after a `graphify update` when you want to **see** the rebind ladder's
outcomes.

Gated on `graph_version` vs. the store's last-synced stamp, same as `sidegraph-sync` — but
also reruns on its own, even when the version already matches, the first time it's called
after a canonical reload (`git pull`, merge, branch switch) leaves the store's volatile
state cold; `force=True` still forces an unconditional rerun (e.g. after hand-editing a
domain's `path_prefixes`).

A move a previous pass left as `moved_uncommitted` is also re-verified once git `HEAD` has
moved, even when the graph was not rebuilt. That is a *narrow* pass: `synced` is `true`,
`from_version` equals `to_version`, `outcomes` covers only the re-verified entities,
`stale_decisions` and `slug_conflicts` are recomputed, and the domain fields
(`domains_refreshed`, `empty_domains`, `overbroad_domains`, `domain_failures`) stay empty
because domain membership was not recomputed. If the rename was reverted or stashed, the old
path is back on disk and the entity is left untouched and reported `unchanged`, and it stays
watched: it is re-checked after the next `HEAD` change, so a rename that comes back later is
still noticed. A new file that takes the old path before the move is committed and synced
hides it: the move surfaces as `orphaned` after the next graph rebuild.

**Returns:**

```python
{
    "synced": bool,                # False when the pass was skipped outright
    "from_version": str | None,
    "to_version": str,
    "counts": str,                 # report.counts() rendered as a string, e.g. "{'unchanged': 3}"; "" if nothing tracked
    "repointed": int,              # community bindings re-pointed, summed across all outcomes
    "outcomes": [{"status": str, "canonical_name": str, "detail": str}, ...],  # non-"unchanged"/"rebound" only
    "stale_decisions": [{"id": str, "title": str}, ...],
    "empty_domains": [{"slug": str, "title": str}, ...],
    "overbroad_domains": [{"slug": str, "title": str, "matched": int, "total": int}, ...],
    "slug_conflicts": [{"slug": str, "domain_ids": list[str]}, ...],
    "domains_refreshed": int,
    "domain_failures": [{"slug": str, "title": str, "error": str}, ...],
    "snapshot_splits": [{"slug": str, "domains": list[str]}, ...],
}
```

`synced` is `False` when the pass was skipped outright (`graph_version` unchanged, no
`force`, no cold-reload flag pending, no orphan written while no graph was present still
awaiting its rebind, no remembered `moved_uncommitted` entity to
re-verify after `HEAD` moved, and no remembered Tier-1 community reconcile whose retry
repaired the record or failed again (a retry that abstains reports nothing); with a
`moved_uncommitted` entity, the narrow pass runs and `synced` is `True` with
`outcomes` covering just those entities; an uncertified membership index whose refresh
failed, now or already for this identity, returns `synced: true` with domain fields) — when skipped, **every other field is an empty
default** (`outcomes: []`,
`counts: ""`, `repointed: 0`, `stale_decisions: []`, `empty_domains: []`,
`overbroad_domains: []`, `slug_conflicts: []`, `domains_refreshed: 0`, `domain_failures: []`,
`snapshot_splits: []`)
from a fresh, un-run report — never the prior (possibly stale) one. Don't read a skipped pass
as "everything's clean"; pass `force=True` (or re-call after a real graph rebuild) to get an
actual report.

`outcomes` carries only entities worth a human's attention —
`moved`/`moved_uncommitted`/`ambiguous`/`orphaned`/
`error` — never the `unchanged`/`rebound` majority, the same filter `sidegraph-sync`'s own
printer applies; each non-`ok` outcome means:

- **`moved`** — informational, not actionable: a unique same-name match in a same-suffix
  file after the exact match missed, with the entity's old `file_path` confirmed gone from
  disk AND that move confirmed by committed git history. The anchor followed the code;
  nothing to do. Also reported, with `detail` `tier-1 community reconcile retried` and a
  `canonical_name` of `community rows of record <id>`, when a remembered Tier-1 community
  reconcile that failed earlier has now been repaired. That is a record's bindings, not a
  file move, and needs no action.
- **`moved_uncommitted`** — informational, not actionable (yet): same disk-level evidence as
  `moved`, but git's `HEAD` doesn't yet back it up (an uncommitted delete/rename/stash).
  Nothing is touched. Commit the move (or set `SIDEGRAPH_TRUST_DIRTY_TREE=on`) and re-sync.
- **`ambiguous`** — the name now matches more than one graph node; the leaf is `degraded`,
  not lost. Identical path-less external stubs (the per-file stubs newer Graphify emits for an imported name such as `BaseModel`) count as one match. Needs a human judgment call — see the `heal-anchors` skill.
- **`orphaned`** — no match at all for this entity. Check `stale_decisions` for whether this
  orphan took a whole decision down with it (every one of its Tier-2 leaves orphaned).
- **`error`** — the entity raised during rebind; `detail` carries the exception text. One bad
  entity never aborts the rest of the pass. Also reported when a Tier-1 community reconcile
  (`community rows of record <id>`) failed; it stays remembered and is retried on the next
  sync.

`domain_failures` is the domain-refresh analog of an `error` outcome: one entry per accepted
domain whose refresh itself raised (a malformed `seed_anchors` descriptor, a domain that
vanished mid-pass, a lock-contended write), isolated per domain so one broken domain never
costs any other domain its heal. It counts as an attention finding for `--check`/
`report_has_findings`, same as an `error` outcome — unlike `empty_domains`/`overbroad_domains`,
which stay informational. Domain membership is not certified after a failed pass;
later syncs report it without recomputing until the graph, snapshot or domain status
changes, or `force=True` retries. A whole-pass rollback returns one entry with `slug: "*"`,
`title: "every accepted domain"` and `busy`. A busy writer changes nothing, is not a finding,
and the next pass retries. A non-busy whole failure is a finding and is recorded while its
reservation survives. In either case a pass rolled back during this sync, full or skipped,
reads nothing further: `stale_decisions` and `slug_conflicts` are empty because they were
not read, not because there are none.

`snapshot_splits` is a list of `{"slug", "domains"}`: a covered domain with multiple accepted
heirs. Neither holds its frozen membership until `sidegraph-domains snapshot --refresh`
names each part with `--domain`. Informational; never a finding.

`stale_decisions`/`empty_domains`/`overbroad_domains`/`slug_conflicts`/`domain_failures`/`snapshot_splits` mirror
`sidegraph-sync`'s own report fields exactly (see [`cli.md`](cli.md#sidegraph-sync) for each
one's precise meaning) — this tool is the same diagnostic, surfaced as data instead of
stdout text.

**With no Graphify graph present:** returns `{"synced": false, "error": "graph not readable
(<resolved path>)"}`, where the path is the store-anchored one; when the same relative value
exists beside the server's cwd the message adds `; <cwd path> exists beside the server's cwd --
set SIDEGRAPH_GRAPH to an absolute path to use it`, instead of crashing — explanatory, not silent, since this tool *is* the
diagnostic path (contrast every other tool's best-effort, no-graph-present degrade, which
never surfaces an error at all).

## `verify_store`

```python
verify_store(budget_chars: int = 24000) -> ToolResult
```

Lints the store's canonical files against the write-path invariants `store.py`'s write API
enforces at write time — the MCP counterpart to `sidegraph-verify` run *without*
`--against`. The snapshot checker itself only reads canonical files. The MCP wrapper first
opens the normal `Store`, so that open may create/rebuild `index.db`; it does not mutate valid canonical record content merely to perform the lint.

Checks (snapshot layer, always everything): every hot record file, and on a format-2 store
every line of every packed shard (see [`store-format.md`](store-format.md#format-2-packed-shards)),
parses against its schema;
`schema_version` is present and known; `valid_to >= valid_from`; a `superseded` record has a
successor (its `supersedes` chain resolves); every `supersedes` target exists; every binding
references an existing entity; every fact `supports` references an existing decision; every domain's `parent_id` names an existing domain and no
parent chain loops; ULIDs
are unique across hot files *and* archive segments (byte-identical archive-archive
duplicates from a sanctioned cross-branch `sidegraph-compact` merge are exempt — see
[`store-format.md#archive-segments-sidegraph-compact`](store-format.md#archive-segments-sidegraph-compact));
archive segments parse as JSONL; every hot record file is named `<its own internal id>.json`.

**Snapshot-only in v1** — this tool takes no git ref. A CI user who also wants the
transition layer (classify every store file changed vs a git ref against the store's own
write rules) runs `sidegraph-verify --against <git-ref>` on the command line instead — that
layer needs git plumbing this MCP surface deliberately doesn't carry. See
[`cli.md#sidegraph-verify`](cli.md#sidegraph-verify) for the full violation-code table this
tool shares with the CLI.

**Returns:** one JSON text block, with no output schema or structured copy (`.data` is
`None`): `{"clean": bool, "total": int, "counts": {"<code>": int}, "violations":
[{"code": str, "path": str, "detail": str}, ...]}`. `clean` and `total` cover the entire
store. `counts` is never cut and runs by count descending, then code. `violations` is the
first whole findings that fit `budget_chars` (default 24,000, clamped to 4,000..40,000), in
snapshot order. A single finding too large to fit has its `detail` and `path` clipped; if it
still cannot fit, it is omitted whole. When cut, `omitted` counts the remaining findings and
`hint` says: "N more violations not shown; counts lists all of them by code. Run
sidegraph-verify --json for the full list." A clean store returns exactly
`{"clean": true, "total": 0, "counts": {}, "violations": []}`.

## `add_anchors`

```python
add_anchors(
    record_id: str,
    anchors: list[dict],   # [{"name": str, "file_path": str | None, "relation": str | None}, ...]
) -> dict
```

Appends bindings to an **existing** decision or fact — in-place re-anchoring for the
`heal-anchors` triage flow. Use this when triage (after `sync_anchors`) finds "code moved,
decision still valid": it heals an orphaned/stale anchor in place instead of forcing a
content-free `supersede_decision`/`supersede_fact`, which would pollute history with a
successor that says nothing new. Reach for `supersede_decision`/`supersede_fact` instead
when the CONTENT actually changed (the `choice`/`rejected`/`consequences` text), not just
where the code that decision is about now lives.

`anchors` is the same `{"name", "file_path"?, "relation"?}` ref shape every other anchoring
tool here takes. **This is bindings-only:** the decision/fact's own record file is never
rewritten — only `bindings/<record_id>.json` (and any newly minted `entities/<id>.json`)
changes — so append-only history and `sidegraph-verify --against`'s transition rules stay
intact (a record's content fields otherwise being immutable outside real status/`valid_to`
transitions).

Routing tries `record_id` as a decision, then as a fact; an id resolving to neither writes
nothing and returns `{"error": "unknown record"}` (never a guess). Anchors are
validated *before* anything is written, exactly like `add_decision`/`add_fact`: an invalid
`relation`, a `name` or `file_path` that is not a string, or a non-empty list in which no
anchor has a `name` raises, and the whole call fails atomically rather than leaving a
half-anchored write behind. A record whose bindings file the store could not read (it is left out
of the index until restored or fixed, see [`store-format.md`](store-format.md)) is refused the
same way, before any entity is minted, and writes nothing. MCP omits the raw file name and
cause; use `sidegraph-doctor` to identify the binding file to repair. Generic errors retain
the conservative inspection remedy above.

With a reader, each anchor uses the same `resolve_and_bind` ladder as the other anchoring
tools. A resolved name lands a live Tier-2 leaf and a Tier-1 domain or community when one is
known. An ambiguous name is reported and can get a degraded leaf under the
[shared-community rule](../concepts/anchoring.md#graceful-degradation-ladder-resolved---ambiguous---orphaned).
With no reader, or a name that resolves to nothing, the anchor binds an orphaned Tier-2 leaf.

**Returns:** `{"record_id": str, "bound": list[dict], "orphaned": list[dict], "ambiguous":
list[dict]}` — `bound`/`orphaned` entries are `{"entity_id": str, "canonical_name": str,
"tier": 2}` entity summaries (same shape `add_decision`/`add_fact` return per binding):
`bound` for anchors that resolved to exactly one live graph node, `orphaned` for anchors
bound with no graph present or that resolved to nothing (never dropped either way).
`ambiguous` is `{"name": str, "reason": "ambiguous", "candidates": list[str]}` (capped at 5)
for anchor names that matched more than one graph node. These anchors create no live Tier-2
leaf and get the same feedback as `add_decision`'s `anchors_skipped`. Identical path-less
external stubs (the per-file stubs newer Graphify emits for an imported name such as
`BaseModel`) count as one match. On success, inside a git repository, the result also carries
a `commit_hint` ([Commit hint](#commit-hint)); the error dict has none.

## `record_drift_check`

```python
record_drift_check(
    decision_id: str,
    checked_commit: str,   # current full inspected Git HEAD
    files: list[str],     # all required anchor files plus inspected dependencies
    rationale: str,       # nonblank, redacted before validation; at most 4000 characters
    sections: list[dict] | None = None,  # optional: markdown sections you read
) -> dict
```

Append one immutable agent assertion that an open decision still holds. The decision needs a
comparison baseline: a capture commit, or a graph build commit in `provenance.graph_version` that
is an ancestor of the checked HEAD.
On a format-2 store `sidegraph-compact` later packs the check file into
`verifications/packed.shard` and drops it once it is dead; drift readers consult both.
This is a local write. Author and session are currently always unknown; this operation
does not infer identity from store-wide legacy metadata. It neither ratifies a proposal nor proves the claim true. Original decision
bytes and capture provenance remain unchanged. There is no companion CLI in this release.

Supply 1–256 unique, safe repository-relative paths (at most 1024 UTF-8 bytes per path,
16384 in total). Every inspected path must be a tracked regular file clean relative to
that exact HEAD; unrelated dirty files do not block the check. All current checkable
concrete anchor files are required; explicitly inspected dependencies may extend coverage.
Unknown binding status conservatively includes existing committed anchor paths. Abstract-only,
subjects with no baseline (no capture commit and no usable graph build commit in `HEAD`'s
history), skipped or terminal subjects, missing Git HEAD, incomplete scope and dirty
inspected files are refused without a new check. Missing required anchors return the
fixed code `missing_required_files`, distinct from `no_checkable_files` and `untracked_files`.
To inspect the scope locally without querying SQLite, open the configured Store, call
`store.bindings_for_record(decision_id)`, and resolve each `binding.entity_id` with
`store.get_entity(...)`; inspect the descriptors' file paths and current Git entries.
Include every current checkable concrete anchor, not just doctor's changed-file subset.
An unloadable required entity returns `unavailable_anchor_scope`; a failed initial Git
scope lookup returns `git_scope_unavailable`. Both refusals occur before check publication.
Write errors keep their bounded schema vocabulary and do not echo file names or raw causes.

**Declared sections.** For a markdown file in `files`, `sections` narrows the check to the
sections you read:

```python
sections=[{"file": "docs/spec.md",
           "headings": [["55.2 Rules"]],            # 1-32 declared, read at HEAD
           "also_watch": [["56. Echo", "56.4 Amendments"]]}]  # 0-32 siblings the claim depends on
```

Each chain is the trailing part of a heading chain, outermost first, 1-6 segments of 1-200
characters; a suffix matching two sections is `ambiguous_section`. At most 16 files, 32
sections per file and 64 per check; every `file` must be in `files` and end in `.md` or
`.markdown`. The writer resolves each chain against the HEAD blob and stores hashes only: no
heading text reaches the capsule. A section includes its subsections, up to the next heading
of the same or a higher level. Never declare a section you did not read. Afterwards the record
re-arms on that file only when a declared or also-watched section, or the file's link
reference definitions, change; other checked files compare as before. A file whose structure
cannot be bounded is compared whole, as are unknown schemes and roles. Section parsing uses
`markdown-it-py` (CommonMark block structure, no inline pass).

The writer refuses with these fixed codes, before anything is published:

| Code | When |
|---|---|
| `section_file_not_in_files` | a `sections` file is not in `files` |
| `section_file_not_markdown` | the extension is not `.md` or `.markdown` |
| `section_file_too_large` | one declared blob is over 2 MiB or 20,000 lines |
| `section_scope_too_large` | the distinct declared blobs together exceed 8 MiB or 20,000 lines |
| `section_text_unavailable` | the text is not UTF-8, could not be read (including any read in a partial clone on Git older than 2.45, which could fetch), or the 3 s budget ran out |
| `section_file_unsupported` | a heading sits inside a list item or quote, a footnote reference is in a declared span, or a parser cap was hit |
| `unknown_section` | no heading chain ends with the given segments |
| `ambiguous_section` | the suffix matches more than one section |
| `duplicate_section` | the same section twice, or in both lists |
| `duplicate_section_file` | a `file` appears twice |
| `too_many_sections` | over 32 sections in a file or 64 in a check |

The result names `id`, `decision_id`, `checked_commit`, `required_files`, `checked_files`,
`provenance`, `cache_cleared` and `redactions`. With `sections` it also carries
`declared_sections`: per file `{path, scheme, total_lines, sections: [{heading, role,
first_line, lines}]}`, the readable chain you declared with its 1-based first line and length.
Check it: a section spanning most of the file gains nothing, and a `first_line` that is not
where the heading sits in your viewer means the parser disagrees with your renderer, so make a
whole-file check. The echo is never stored. `cache_cleared` only says whether an existing
valid derived cache contained and removed this decision; other cached ids stay intact.
When additional anchor paths lie outside inspected coverage, pruning is deferred to the
normal refresh so a check cannot hide their capture warning.
No full drift scan runs inside the writer. A later normal refresh recomputes coverage.
A failed response after publication can leave durable evidence: inspect history before
retrying; SQLite rollback does not remove an already published immutable file.

A matching check compares current decision/leaf identity, exact required-file coverage,
and stored file blob ids plus modes. Changed checked dependencies, deletion, mode or
subject/scope changes re-arm review even if capture's original files match again. For a
file with declared sections, only a change to a declared or also-watched section or to the
file's link reference definitions re-arms it; the reasons are `declared section changed`,
`declared section not found`, `also-watched section changed` and `referenced link definition
changed`, and `section scope unavailable; whole file compared` when the sections cannot be
bounded (the whole file then re-arms on any change, as before).
Unrelated commits and identical bytes after squash/revert do not re-arm. The original
checked commit remains provenance and need not exist locally after a squash/clone.
Git/FS edits outside Sidegraph can race the final cleanliness/HEAD check and publication;
this is an attributed inspection, not an atomic certificate of the external worktree.
See [store format](store-format.md#scoped-drift-checks) for history and compatibility.
