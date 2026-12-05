# Sidegraph documentation

[Glossary](concepts/glossary.md)

Sidegraph keeps the project's decision graph for AI coding agents: decisions, rejected
alternatives and gotchas, anchored to your code. Sessions, subagents and different tools share it,
and each learns at that code what was decided and why.

Start with the task you have now. [llms.txt](llms.txt) is the flat index for an agent.

## Install and prove it works

1. [Install Sidegraph and Graphify](getting-started/installation.md).
2. Follow the [end-to-end quickstart](getting-started/quickstart.md).
3. For desktop coding, use the [desktop guide](integrations/desktop-apps.md). Use the recommended host path for [Claude Code](getting-started/claude-code-setup.md),
   [Codex](getting-started/codex-setup.md) or [Grok Build](integrations/grok.md), or the narrower
   paths for [OpenCode V2](../.opencode/INSTALL.md) (MCP and skills) and
   [Muse](integrations/muse.md) (MCP, skills, the session map and a subagent brief),
   [Antigravity CLI](integrations/antigravity.md) (MCP, skills and the session map) and
   [Kimi Code](integrations/kimi.md) (skills, and MCP added by hand).
4. Run the [four-case verification checklist](guides/verifying-your-setup.md).

If the repository already has ADRs or specs, use the
[preview-first bootstrap](getting-started/bootstrap.md) after installation.

## Use it during normal work

- [Retrieve context before editing](guides/retrieval-in-sessions.md).
- [Capture decisions and supporting facts](guides/capturing-decisions.md).
- [Name domains to organize the project's areas](guides/naming-your-domains.md).
- [Share and review the store as a team](guides/team-workflow.md).
- [Review and browse the store in Sidegraph Portal](guides/portal.md).

## Operate and maintain it

- [Migrate an existing store to Sidegraph 0.14](guides/migrating-to-0.14.md).
- [Pack a store into shards (format 2) with Sidegraph 0.17](guides/migrating-to-0.17.md).
- [Update to Sidegraph 0.15](guides/using-0.15.md) and [to 0.16](guides/using-0.16.md).
- [Export decisions as Markdown ADRs](guides/adr-export.md).
- [Check a Sidegraph installation](guides/health-check.md).
- [Survive refactors and heal anchors](guides/surviving-refactors.md).
- [Read what Sidegraph tells you when it needs attention](guides/troubleshooting.md).
- [Run CI and scheduled maintenance](guides/ci-cd-maintenance.md).
- [Import decision-shaped documents](guides/semantic-docs.md).
- [See runtime cost and operational boundaries](reference/operations.md).
- [Cut a Sidegraph release](reference/releasing.md) (maintainers).

The [pilot kit](pilot-kit/README.md) is an evaluation protocol for teams deciding whether to
adopt Sidegraph. The engineering whitepaper is generated in the published snapshot at
[`docs/whitepaper/index.md`](https://github.com/SantyagoSeaman/sidegraph/blob/main/docs/whitepaper/index.md);
it is optional background on evidence, limits, and repository fit.

## Understand the model

- [Glossary](concepts/glossary.md) — the vocabulary used throughout these pages.
- [Captured outputs](reference/examples.md) — real map, retrieval, binding, sync and health examples.
- [Host feature support](integrations/support.md) — delivery paths and setup links.

- [Decision memory](concepts/decision-memory.md) — what belongs in the store.
- [Mind model](concepts/mind-model.md) — the opening map, domains and drill-down.
- [Data model](concepts/data-model.md) — persisted record shapes.
- [Anchoring](concepts/anchoring.md) — how records stay attached to code and docs.
- [Retrieval](concepts/retrieval.md) — ranking, trust quarantine, and budgets.

## Look up an exact contract

- [MCP tools](reference/mcp-tools.md)
- [CLI](reference/cli.md)
- [Hooks](reference/hooks.md)
- [Configuration](reference/configuration.md)
- [Store format](reference/store-format.md)
- [Stability levels](reference/stability.md)
- [Git bindings](reference/git-bindings.md)
- [Security internals](reference/security-internals.md)
- [Privacy](privacy.md)
- Integrations: [Desktop coding surfaces](integrations/desktop-apps.md), [Claude Code](integrations/claude-code.md),
  [Codex](integrations/codex.md), [OpenCode V2](integrations/opencode.md),
  [Muse](integrations/muse.md), [Antigravity CLI](integrations/antigravity.md), [Kimi Code](integrations/kimi.md), [Grok Build](integrations/grok.md), [Graphify](integrations/graphify.md)
