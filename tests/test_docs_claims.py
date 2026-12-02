"""Guards for the numeric doc claims the 2026-08-02 docs sweep found stale, with no mirror
test to catch the next drift (design/testing/2026-08-02-bootstrap-docs-sweep.md §3, findings
1-2). Each test below derives its expected number/set from the actual source of truth
(pyproject.toml, doctor.py's own ``Finding(...)`` call sites, the guide's own headings, or
``os.environ.get``/``os.getenv`` call sites in ``src/``) and never hard-codes the count
itself -- a test that pins ``== 15`` would go stale exactly the way the prose it guards did.

Two already-guarded claim classes are the model this file extends (README's own
``test_console_script_count_in_cli_reference_matches_pyproject`` in test_bootstrap_cli.py,
and ``test_docs_bootstrap_guide_mirrors_every_consequence_sentence`` in
test_bootstrap_review.py). README's own test-count sentence (2,339 collected / 2,196 public)
is deliberately NOT guarded here: it changes on every commit that adds or removes a test, so
a guard would fight the suite rather than protect it -- see the sweep doc's §3 finding 4.
"""

from __future__ import annotations

import ast
import functools
import inspect
import re
from pathlib import Path

import pytest
import yaml

from sidegraph import doctor as doctor_module

_ROOT = Path(__file__).resolve().parent.parent

# Small vocabulary for the "N-case checklist" prose, which spells the count out as a word.
# Bounded generously past the current count (8) so a modest future growth in the checklist
# doesn't require touching this list; an out-of-range count fails loudly instead of silently
# mis-deriving a word.
_NUMBER_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "twenty-one",
    "twenty-two",
    "twenty-three",
    "twenty-four",
    "twenty-five",
    "twenty-six",
    "twenty-seven",
    "twenty-eight",
    "twenty-nine",
]


# ---------------------------------------------------------------------------
# 1. installation.md's entry-points table <-> pyproject.toml's [project.scripts]
# ---------------------------------------------------------------------------


def _pyproject_script_names() -> set[str]:
    """Every entry-point name in ``[project.scripts]``, whatever its own name looks like --
    not narrowed to a ``sidegraph-`` prefix. A prefix-scoped pattern only ever proves the
    namespace is right; it can't see a script the table is simply missing, which is the
    actual failure mode this guard exists for."""
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = text.split("[project.scripts]", 1)[1].split("\n[", 1)[0]
    return set(re.findall(r"^([\w-]+)\s*=", block, re.M))


_ENTRY_POINT_ROW_RE = re.compile(r"^\| `([\w-]+)` \|")


def _installation_doc_entry_point_names() -> set[str]:
    doc = _ROOT / "docs" / "getting-started" / "installation.md"
    lines = doc.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Command |"))
    names: set[str] = set()
    for line in lines[start + 2 :]:  # skip the header row and its `|---|---|` separator
        match = _ENTRY_POINT_ROW_RE.match(line)
        if match is None:
            break
        names.add(match.group(1))
    return names


def test_installation_entry_points_table_matches_pyproject_scripts_bidirectionally():
    """Red against unfixed docs: the entry-points table was missing sidegraph-doctor and
    sidegraph-export-okf (13 of 15) because the original sweep only checked
    doc-row-exists-in-pyproject, never the reverse -- a script silently dropped from the
    table would have passed that one-directional check forever. Asserts full set equality,
    both directions: neither a row missing from the table nor a stale row naming a script
    pyproject no longer registers survives. Both sides are also asserted non-empty first --
    an empty-vs-empty comparison from two independently broken parsers would pass this
    equality silently."""
    doc_names = _installation_doc_entry_point_names()
    script_names = _pyproject_script_names()
    assert doc_names, "parsed zero rows from installation.md's entry-points table"
    assert script_names, "parsed zero scripts from pyproject.toml's [project.scripts]"
    assert doc_names == script_names


# ---------------------------------------------------------------------------
# 2. cli.md's sidegraph-doctor finding-code table <-> the codes doctor.py actually emits
# ---------------------------------------------------------------------------


def _doctor_emitted_finding_codes() -> set[str]:
    """Every distinct code string a ``Finding(...)`` call in doctor.py can construct.

    Derived by walking the module's own AST rather than hand-listing the "pinned
    constants" comment block: that block only covers 8 of the 9 real codes (NEVER_SURFACED
    is declared separately, a few lines below it, for its own documented reason), which is
    exactly how the sweep's manual re-derivation under-counted and how code-drift went
    missing from the doc table in the first place. Two argument shapes are resolved: a
    direct ``Finding(SOME_CONSTANT, ...)`` call, and the one indirection doctor.py uses
    (``code = {"degraded": DEGRADED_BINDING, "orphaned": ORPHANED_BINDING}.get(status)``
    followed by ``Finding(code, ...)``) -- both branches of that dict are counted as
    reachable.
    """
    source = inspect.getsource(doctor_module)
    tree = ast.parse(source)

    # name -> every string value that name could hold, built from both direct string
    # assignments and the one dict-`.get()` indirection this module uses.
    name_values: dict[str, set[str]] = {}

    def record(name: str, value_node: ast.AST) -> None:
        if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
            name_values.setdefault(name, set()).add(value_node.value)
        elif isinstance(value_node, ast.Dict):
            for v in value_node.values:
                if isinstance(v, ast.Name) and v.id in name_values:
                    name_values.setdefault(name, set()).update(name_values[v.id])
        elif isinstance(value_node, ast.Call):
            func = value_node.func
            if isinstance(func, ast.Attribute) and func.attr == "get":
                obj = func.value
                if isinstance(obj, ast.Name) and obj.id in name_values:
                    name_values.setdefault(name, set()).update(name_values[obj.id])

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    record(target.id, node.value)

    codes: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Finding"
            and node.args
        ):
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                codes.add(first.value)
            elif isinstance(first, ast.Name):
                codes.update(name_values.get(first.id, set()))
    return codes


_FINDING_CODE_ROW_RE = re.compile(r"^\| `([a-z-]+)` \|")


def _cli_doc_finding_codes() -> set[str]:
    doc = _ROOT / "docs" / "reference" / "cli.md"
    lines = doc.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Code | Meaning |"))
    codes: set[str] = set()
    for line in lines[start + 2 :]:  # skip the header row and its `|---|---|` separator
        match = _FINDING_CODE_ROW_RE.match(line)
        if match is None:
            break
        codes.add(match.group(1))
    return codes


def test_doctor_finding_code_table_matches_doctor_py_emitted_codes():
    """Red against unfixed docs: the table was missing code-drift (8 of 9 real codes) --
    the original sweep's own re-derivation command matched dozens of unrelated quoted
    strings and never actually recomputed the 9. Asserts full set equality against codes
    derived from doctor.py's own Finding(...) call sites, not a hand-maintained list. Both
    sides are also asserted non-empty first -- an empty-vs-empty comparison from two
    independently broken parsers would pass this equality silently."""
    doc_codes = _cli_doc_finding_codes()
    emitted_codes = _doctor_emitted_finding_codes()
    assert doc_codes, "parsed zero rows from cli.md's finding-code table"
    assert emitted_codes, "parsed zero Finding(...) codes out of doctor.py"
    assert doc_codes == emitted_codes


# ---------------------------------------------------------------------------
# 3. "N-case checklist" (installation.md, docs/llms.txt) <-> verifying-your-setup.md's
#    actual `## Case` count
# ---------------------------------------------------------------------------


def _verifying_setup_case_count() -> int:
    doc = _ROOT / "docs" / "guides" / "verifying-your-setup.md"
    lines = doc.read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if re.match(r"^## Case \d+", line))


def test_case_count_claims_match_verifying_your_setup_guide():
    """Red against a stale count: installation.md and llms.txt both spell out the checklist
    length in prose ("an eight-case checklist" / "an eight-case post-install checklist").
    Derives the real count from verifying-your-setup.md's own `## Case N` headings and
    checks both citing docs spell out the matching word -- a guide that gains or loses a
    case without both citations being updated goes red here instead of drifting silently,
    which is exactly what the sweep found with installation.md's prior "seven-case" text."""
    actual = _verifying_setup_case_count()
    assert actual > 0
    assert actual < len(_NUMBER_WORDS), (
        f"{actual} cases exceeds the small number-word vocabulary this test knows; extend "
        "_NUMBER_WORDS"
    )
    word = _NUMBER_WORDS[actual]

    installation_doc = (_ROOT / "docs" / "getting-started" / "installation.md").read_text(
        encoding="utf-8"
    )
    llms_doc = (_ROOT / "docs" / "llms.txt").read_text(encoding="utf-8")

    assert f"{word}-case checklist" in installation_doc
    assert f"{word}-case post-install checklist" in llms_doc


# ---------------------------------------------------------------------------
# 4. configuration.md's environment-variable count/table <-> the SIDEGRAPH_* names src/
#    actually reads via os.environ.get(...) or os.getenv(...)
# ---------------------------------------------------------------------------

_ENV_READ_RE = re.compile(r"""os\.(?:environ\.get|getenv)\(\s*["'](SIDEGRAPH_[A-Z_]+)["']""")


def _src_env_var_names() -> set[str]:
    """Every ``SIDEGRAPH_*`` name actually read via ``os.environ.get(...)`` or
    ``os.getenv(...)`` under src/. Both accessors are covered -- a name that moved (or was
    newly introduced) under the other one must still be caught.

    Deliberately narrower than "every SIDEGRAPH_ substring in src/": that would also catch
    the two viz template placeholders (``__SIDEGRAPH_VIS_JS__``, ``__SIDEGRAPH_GRAPH_JSON__``
    in viz/render.py and viz/template.html), which are string-substitution markers, not
    environment variables, and are correctly excluded from configuration.md.
    The briefing flags are read through the registry rather than literals.
    """
    from sidegraph.host.briefing import FLAG_NAMES

    names: set[str] = set()
    for path in (_ROOT / "src" / "sidegraph").rglob("*.py"):
        names.update(_ENV_READ_RE.findall(path.read_text(encoding="utf-8")))
    return names | set(FLAG_NAMES)


_ENV_VAR_ROW_RE = re.compile(r"^\| `(SIDEGRAPH_[A-Z_]+)` \|")


def _configuration_doc_env_var_names() -> set[str]:
    doc = _ROOT / "docs" / "reference" / "configuration.md"
    lines = doc.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Variable |"))
    names: set[str] = set()
    for line in lines[start + 2 :]:  # skip the header row and its `|---|---|---|` separator
        match = _ENV_VAR_ROW_RE.match(line)
        if match is None:
            break
        names.add(match.group(1))
    return names


def test_environment_variable_claims_match_source_bidirectionally():
    """Red against a stale count: the lead sentence said "eight environment variables" while
    the table itself already had all 9 correct rows, and nothing checked the sentence against
    either the table or the source. Derives the real set from every SIDEGRAPH_* name src/
    actually reads via os.environ.get(...) or os.getenv(...) and asserts full equality
    against the table, both directions, plus checks the lead sentence's word matches the
    table's own row count."""
    src_names = _src_env_var_names()
    doc_names = _configuration_doc_env_var_names()
    assert doc_names == src_names

    actual = len(doc_names)
    assert actual > 0
    assert actual < len(_NUMBER_WORDS), (
        f"{actual} environment variables exceeds the small number-word vocabulary this test "
        "knows; extend _NUMBER_WORDS"
    )
    word = _NUMBER_WORDS[actual]

    lead_sentence = f"Sidegraph has {word} environment variables."
    doc_text = (_ROOT / "docs" / "reference" / "configuration.md").read_text(encoding="utf-8")
    assert lead_sentence in doc_text


def test_portal_settings_are_documented() -> None:
    """The user-level settings reference covers every field of the Portal settings model."""
    from sidegraph.portal.contract import Settings

    doc = (_ROOT / "docs" / "reference" / "configuration.md").read_text(encoding="utf-8")
    heading = "## Portal settings"
    assert heading in doc
    section = doc.split(heading, 1)[1].split("\n## ", 1)[0]
    assert "`portal.json`" in section
    rows = set(re.findall(r"^\| `([a-z_]+)` \|", section, re.M))
    assert rows == set(Settings.model_fields)


# ---------------------------------------------------------------------------
# 5. cli.md's per-command sections <-> the option strings each entry point's parser defines
# ---------------------------------------------------------------------------


def _entry_point_targets() -> dict[str, tuple[str, str]]:
    """``sidegraph-x`` -> (module, function) from ``[project.scripts]``.

    Read from pyproject rather than hard-coded so a renamed or newly added entry point is
    picked up by this guard the same commit it lands, not the next time someone remembers.
    """
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = text.split("[project.scripts]", 1)[1].split("\n[", 1)[0]
    pairs = re.findall(r'^([\w-]+)\s*=\s*"([\w.]+):(\w+)"', block, re.M)
    return {name: (mod, func) for name, mod, func in pairs}


@functools.cache
def _module_tree(module: str) -> ast.Module:
    """The parsed source of ``module``; each entry point of one module shares a parse."""
    path = _ROOT.joinpath("src", *module.split(".")).with_suffix(".py")
    return ast.parse(path.read_text(encoding="utf-8"))


def _parser_option_strings(module: str, func: str) -> set[str]:
    """Every ``--flag`` literal the named entry point's parser defines.

    Scoped to the entry function's own body first. When that body defines none, it either
    (a) genuinely takes no flags (e.g. ``sidegraph.cli:prepare_commit_msg_main``, a git hook
    reading positional argv, not argparse) or (b) delegates to a helper elsewhere in the
    same module (``sidegraph.bootstrap.cli:main`` -> module-level ``build_parser()``).
    Those two shapes are indistinguishable from "scoped is empty" alone, so this traces ONE
    level of same-module function calls the entry function actually makes and scans only
    those -- never the whole module. A whole-module fallback (git-bindings design wave,
    round 2 fix) wrongly attributed every OTHER command's flags to a genuinely flag-less
    command sharing ``sidegraph.cli`` with a dozen others; scoping to actual callees keeps
    ``sidegraph-bootstrap``'s build_parser() delegation working while correctly reporting
    zero flags for one with none.
    """
    tree = _module_tree(module)

    def flags_under(node: ast.AST) -> set[str]:
        found: set[str] = set()
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            if not (isinstance(sub.func, ast.Attribute) and sub.func.attr == "add_argument"):
                continue
            for arg in sub.args:
                if isinstance(arg, ast.Constant) and str(arg.value).startswith("--"):
                    found.add(str(arg.value))
        return found

    def called_names(node: ast.AST) -> set[str]:
        return {
            sub.func.id
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        }

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func:
            scoped = flags_under(node)
            if scoped:
                return scoped
            called = called_names(node)
            delegated: set[str] = set()
            for other in ast.walk(tree):
                if isinstance(other, ast.FunctionDef) and other.name in called:
                    delegated |= flags_under(other)
            return delegated
    return flags_under(tree)


def _cli_doc_sections() -> dict[str, str]:
    """``sidegraph-x`` -> the text of its ``## `sidegraph-x``` section in cli.md."""
    lines = (_ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8").splitlines()
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        heading = re.match(r"^## `(sidegraph-[\w-]+)`", line)
        if heading is not None:
            current = sections.setdefault(heading.group(1), [])
        elif line.startswith("## "):
            current = None  # a non-command section ends the previous command's scope
        elif current is not None:
            current.append(line)
    return {name: "\n".join(body) for name, body in sections.items()}


def test_cli_reference_documents_every_option_each_parser_defines():
    """Red against unfixed docs: ``sidegraph-import --any-doc`` shipped undocumented -- the
    flag, and the ``outside-profile`` skip it controls, appeared nowhere in docs/, so a user
    whose explicit ``--docs`` path fell outside the profile's globs saw "0 imported" with no
    documented explanation. The pre-existing guard for this class
    (``test_resume_flag_is_documented_as_an_idempotent_marker``) only ever asserted against
    ``format_help()``, never against cli.md, which is exactly how cli.md's own ``--resume``
    row stayed stale describing a distinct mode after the help text was corrected.

    Derives the expected flags from each parser's own ``add_argument`` literals, so a flag
    added tomorrow fails this test until cli.md's section for that command mentions it.
    One-directional by design: a doc-only string that no parser defines is a different
    failure, and matching prose that merely *mentions* another command's flag would make a
    two-directional assertion fire constantly.

    Scope, stated so it isn't over-trusted: this asserts the flag appears **somewhere** in
    its command's section -- a usage synopsis or an example counts. Deleting a flag's row
    from the flag table while it survives in the synopsis does NOT go red (verified by
    mutation). It catches the flag documented nowhere, which is the defect it was written
    for; it does not police where in the section the mention lives."""
    sections = _cli_doc_sections()
    assert sections, "parsed zero command sections from cli.md"

    checked = 0
    for name, (module, func) in sorted(_entry_point_targets().items()):
        flags = _parser_option_strings(module, func)
        if not flags:
            continue  # sidegraph-mcp and the three hooks take no arguments
        assert name in sections, f"cli.md has no `## `{name}`` section"
        body = sections[name]
        missing = sorted(f for f in flags if not re.search(rf"{re.escape(f)}\b", body))
        assert not missing, f"{name}: cli.md's section documents none of {missing}"
        checked += 1
    assert checked >= 10, f"only {checked} commands had parser flags -- extraction likely broke"


# ---------------------------------------------------------------------------
# 6. every relative link and heading anchor inside docs/ resolves
# ---------------------------------------------------------------------------


def _heading_anchor(heading: str) -> str:
    """GitHub's slug for a heading: lowercase, drop everything outside word/space/hyphen,
    then replace each space with a hyphen. Runs of spaces are NOT collapsed -- ``Option D
    — from source`` yields ``option-d--from-source`` (two hyphens, the stripped em dash's
    surrounding spaces), and collapsing them would make this guard report working links as
    broken."""
    slug = re.sub(r"[^\w\s-]", "", heading.strip().lower())
    return slug.replace(" ", "-")


_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def test_every_relative_doc_link_and_anchor_resolves():
    """Red against unfixed docs: integrations/claude-code.md pointed at
    ``installation.md#option-c--from-source-contributors`` while "from source (contributors)"
    is Option **D** -- Option C is the uvx-from-git path. A wrong-but-plausible anchor lands
    the reader at the top of the page with no error, so nothing but a check like this finds
    it. Covers link targets outside docs/ too (the plugin skills), since those are the links
    most likely to rot when a skill is renamed."""
    docs = sorted((_ROOT / "docs").rglob("*.md"))
    assert docs, "found no markdown under docs/"
    # The skills link into docs/ too (a skill's link to a heading that is later renamed lands on
    # the top of the page, as above), so they are link sources as well.
    docs += sorted((_ROOT / "plugin" / "sidegraph" / "skills").glob("*/SKILL.md"))
    # README links into docs/ by anchor too, and it is the first page a reader opens.
    docs.append(_ROOT / "README.md")

    @functools.cache
    def anchors_of(dest: Path) -> set[str]:
        # Read lazily: only the pages some link actually points into.
        headings = re.findall(r"^#{1,6}\s+(.*)$", dest.read_text(encoding="utf-8"), re.M)
        return {_heading_anchor(h) for h in headings}

    broken: list[str] = []
    for path in docs:
        text = path.read_text(encoding="utf-8")
        for match in _MD_LINK_RE.finditer(text):
            target = match.group(1)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            line = text[: match.start()].count("\n") + 1
            where = f"{path.relative_to(_ROOT)}:{line}"
            file_part, _, fragment = target.partition("#")
            dest = (path.parent / file_part).resolve() if file_part else path.resolve()
            # The release snapshot relocates the whitepaper draft (tools/check_shipped_links.py):
            # the private tree has only the draft, the snapshot only the published page.
            paper = (_ROOT / "docs" / "whitepaper" / "index.md").resolve()
            if dest == paper and not paper.exists():
                dest = (_ROOT / "design" / "whitepaper" / "draft.md").resolve()
            if not dest.exists():
                broken.append(f"{where}: missing file -> {target}")
            elif fragment and dest.suffix == ".md" and fragment not in anchors_of(dest):
                broken.append(f"{where}: missing anchor -> {target}")
    assert not broken, "broken links:\n" + "\n".join(broken)


# ---------------------------------------------------------------------------
# 7. stability.md's surface inventory <-> what those surfaces actually are
# ---------------------------------------------------------------------------


def _stability_doc() -> str:
    return (_ROOT / "docs" / "reference" / "stability.md").read_text(encoding="utf-8")


def test_stability_page_counts_match_the_surfaces_they_describe():
    """A stability contract with stale numbers is worse than none: it is read exactly when
    someone is deciding what to build on. Every count below is re-derived from the surface
    itself -- pyproject's scripts, each parser's own add_argument literals, server.py's
    ``@mcp.tool`` decorators, the SIDEGRAPH_* names src/ reads -- so the page fails the suite
    the day a surface grows, instead of quietly describing last month's product.

    This test is also the page's own rule applied to itself: a surface is only called
    Committed once something mechanical checks it.
    """
    doc = _stability_doc()

    entry_points = _entry_point_targets()
    flag_total = sum(len(_parser_option_strings(mod, fn)) for mod, fn in entry_points.values())
    assert f"{len(entry_points)} entry points, {flag_total} flags" in doc

    tools = _mcp_tool_names()
    assert f"({len(tools)} tools)" in doc

    env_names = _src_env_var_names()
    assert f"The {len(env_names)} in" in doc


def _tool_names_in(tree: ast.AST) -> set[str]:
    """Functions decorated ``@mcp.tool`` or ``@mcp.tool(...)``: the bare and the call form."""
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(target := d.func if isinstance(d, ast.Call) else d, ast.Attribute)
            and target.attr == "tool"
            for d in node.decorator_list
        )
    }


def _mcp_tool_names() -> set[str]:
    """Every function in server.py carrying an ``@mcp.tool`` decorator, bare or called.

    AST rather than a ``grep -c "@mcp.tool"``: that also counts occurrences in prose,
    promising a surface that is not there. Every tool is decorated
    ``@mcp.tool(annotations=...)`` since the annotations landed, so the call form is the one
    that counts; a guard for the bare form alone counts 0.
    see design/superpowers/specs/2026-10-04-tool-annotations-and-argument-names-design.md (D1, T7)
    """
    return _tool_names_in(
        ast.parse((_ROOT / "src" / "sidegraph" / "server.py").read_text(encoding="utf-8"))
    )


def test_t7_the_tool_count_includes_both_decorator_forms():
    """Mutation M2 reverts the guard to the bare form: the count falls to 0."""
    source = (
        "@mcp.tool\ndef bare(): ...\n"
        "@mcp.tool(annotations=x)\ndef called(): ...\n"
        "@other.thing(1)\ndef other(): ...\n"
        "@tool\ndef plain_name(): ...\n"
    )

    assert _tool_names_in(ast.parse(source)) == {"bare", "called"}
    assert len(_mcp_tool_names()) == 27


def test_stability_page_schema_version_and_upgrade_sets_match_the_code():
    """The store row is the page's strongest promise -- "a future bump migrates or reloads,
    it never orphans a store" -- and it names the exact versions that do each. Derived from
    schema.SCHEMA_VERSION and store's own frozensets so the promise cannot outlive them."""
    from sidegraph.schema import SCHEMA_VERSION
    from sidegraph.store import _LEGACY_SINGLE_FILE_SCHEMA_VERSIONS, _RELOADABLE_SCHEMA_VERSIONS

    doc = _stability_doc()
    assert f"**{SCHEMA_VERSION}**" in doc
    for version in _LEGACY_SINGLE_FILE_SCHEMA_VERSIONS:
        assert f"`{version}`" in doc, f"migratable {version} missing from stability.md"
    for version in _RELOADABLE_SCHEMA_VERSIONS:
        assert f"`{version}`" in doc, f"reloadable {version} missing from stability.md"


_DEPRECATED_HEADING = re.compile(r"^## `([a-z_]+)` \(deprecated\)", re.M)


def test_deprecated_heading_parser_matches_a_synthetic_heading():
    """The deprecated-tool test below is vacuous while no tool is deprecated; this keeps its
    heading regex proven so a future deprecation cannot slip past an unmatched pattern."""
    assert set(_DEPRECATED_HEADING.findall("## `some_tool` (deprecated)\n\ntext\n")) == {
        "some_tool"
    }


def test_mcp_tools_page_lead_count_matches_registered_tools():
    """mcp-tools.md opens with "<Number word> tools"; derive it from the registered tools."""
    actual = len(_mcp_tool_names())
    assert actual < len(_NUMBER_WORDS), f"{actual} tools: extend _NUMBER_WORDS"
    word = _NUMBER_WORDS[actual].capitalize()
    doc_text = (_ROOT / "docs" / "reference" / "mcp-tools.md").read_text(encoding="utf-8")
    assert f"\n{word} tools, all defined in" in doc_text


def test_stability_page_lists_every_deprecated_mcp_tool():
    """A tool deprecated before 1.0 is the evidence that the MCP surface is Provisional. Any
    deprecation must appear on the stability page, or the page keeps arguing from a stale
    example. With no deprecated tool today the set is empty and the loop is vacuous."""
    doc_text = (_ROOT / "docs" / "reference" / "mcp-tools.md").read_text(encoding="utf-8")
    deprecated = set(_DEPRECATED_HEADING.findall(doc_text))
    stability = _stability_doc()
    for name in deprecated:
        assert f"`{name}`" in stability, f"{name} is deprecated but stability.md never says so"


# ---------------------------------------------------------------------------
# 8. "N supported ADR/spec profiles" (installation.md, stability.md) <-> len(PROFILES) in
#    src/sidegraph/profiles.py
# ---------------------------------------------------------------------------


def test_profile_count_claims_match_profiles_module():
    """Red against a stale count: both installation.md's entry-points table
    ("one of six supported ADR/spec profiles") and stability.md's Provisional row ("the six
    names and their ingest globs") spell the profile count out as a word. Derives the real
    count from `PROFILES` itself -- adding or dropping a profile without updating both docs
    fails here instead of drifting silently, the same class this file's other tests guard."""
    from sidegraph.profiles import PROFILES

    actual = len(PROFILES)
    assert actual > 0
    assert actual < len(_NUMBER_WORDS), (
        f"{actual} profiles exceeds the small number-word vocabulary this test knows; extend "
        "_NUMBER_WORDS"
    )
    word = _NUMBER_WORDS[actual]

    installation_doc = (_ROOT / "docs" / "getting-started" / "installation.md").read_text(
        encoding="utf-8"
    )
    stability_doc = _stability_doc()

    assert f"one of {word} supported ADR/spec profiles" in installation_doc
    assert f"the {word} names and their ingest globs" in stability_doc


# ---------------------------------------------------------------------------
# 9. data-model.md's field tables <-> the pydantic models in schema.py
# ---------------------------------------------------------------------------
#
# The docs sweep of 2026-08-04 found five schema fields (`ratified_by`/`ratified_at` on
# Decision, Fact and Domain; `seed_anchors` on Domain) live in the code and absent from
# the public data-model tables — one of them undocumented since the day it shipped. Every
# other guard in this file watches an ENUMERABLE set (entry points, env vars, finding
# codes); model fields are exactly that shape too, and were the one such set with no
# mirror. Prose still needs human review; a missing ROW no longer does.

_DATA_MODEL_DOCS = (
    _ROOT / "docs" / "concepts" / "data-model.md",
    _ROOT / "docs" / "reference" / "store-format.md",
)

# Models documented in prose rather than as a field table. `Provenance` is described
# inline under Decision ("`Provenance`: `source` (an open `str` …)"); `Descriptor` is a
# two-field shape spelled out wherever it appears (`{name, file_path?}`). Both are
# deliberate: a table for either would be longer than the sentence that explains it.
# Anything else missing a table is a gap, not a style choice — hence the assertion below.
_PROSE_DOCUMENTED_MODELS = {"Provenance", "Descriptor", "Retirement"}

_DOC_SECTION_RE = re.compile(r"^## `(\w+)`", re.M)
_DOC_FIELD_ROW_RE = re.compile(r"^\|\s*`([a-z_]+)`\s*\|", re.M)


def _schema_models() -> dict[str, type]:
    from pydantic import BaseModel

    from sidegraph import schema as schema_module

    return {
        name: obj
        for name, obj in vars(schema_module).items()
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel
    }


def _documented_model_fields() -> dict[str, set[str]]:
    """``{model name: {field names}}`` from the concept and reference field tables."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in _DATA_MODEL_DOCS)
    out: dict[str, set[str]] = {}
    for section in re.split(r"^## ", text, flags=re.M)[1:]:
        name_match = re.match(r"`(\w+)`", section)
        if not name_match:
            continue
        fields = set(_DOC_FIELD_ROW_RE.findall(section))
        if fields:
            out[name_match.group(1)] = fields
    return out


def test_data_model_tables_match_schema_fields_bidirectionally():
    """Red against the 2026-08-04 state: Fact and Domain each carried schema fields with no
    documented row (`ratified_by`/`ratified_at`, plus Domain's `seed_anchors`). Derives both
    sides — never hard-codes a field list — so adding a field to schema.py without a doc row,
    or leaving a row behind after removing one, fails here."""
    models = _schema_models()
    documented = _documented_model_fields()

    unknown = set(documented) - set(models)
    assert not unknown, f"data-model.md documents non-existent model(s): {sorted(unknown)}"

    for name, doc_fields in sorted(documented.items()):
        real_fields = set(models[name].model_fields)
        missing = real_fields - doc_fields
        stale = doc_fields - real_fields
        assert not missing, f"{name}: schema fields with no row in data-model.md: {sorted(missing)}"
        assert not stale, f"{name}: data-model.md documents removed field(s): {sorted(stale)}"


def test_every_schema_model_is_documented_somewhere():
    """A new record type must not reach the store with no public description at all. Models
    documented in prose instead of a table are named explicitly, so the exception is a
    decision on the record rather than a silent omission."""
    undocumented = (
        set(_schema_models()) - set(_documented_model_fields()) - _PROSE_DOCUMENTED_MODELS
    )
    assert not undocumented, (
        f"schema model(s) with neither a data-model.md table nor a prose-documented "
        f"exception: {sorted(undocumented)}"
    )


# ---------------------------------------------------------------------------
# 10. no document may describe a policy-exempt read surface
# ---------------------------------------------------------------------------


def test_no_doc_claims_the_raw_listings_are_exempt_from_the_proposal_policy():
    """Red against the 2026-08-04 state a cross-family reviewer found: the code applied the
    surfacing window and regulated mode to `retrieve_decisions`/`list_facts`, while
    `stability.md` and `mcp-tools.md` still told a reader those tools "return everything".
    A security control that the shipped documentation describes as bypassable is not a
    control — the reviewer's blocker, and he was right about the docs even though the code
    was already fixed.

    Derives the surface list from the code: any impl that consults `proposal_surfaces`
    must not be described as returning everything regardless of status.
    """
    server_src = (_ROOT / "src" / "sidegraph" / "server.py").read_text(encoding="utf-8")
    assert "proposal_surfaces" in server_src, (
        "the raw-listing policy application vanished from server.py; if that is deliberate, "
        "this guard and the docs it protects must change together"
    )
    banned = (
        "they return everything with its `status`",
        "return everything regardless",
    )
    for rel in ("docs/reference/stability.md", "docs/reference/mcp-tools.md"):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        for phrase in banned:
            assert phrase not in text, f"{rel} still describes a policy-exempt read surface"


def test_telemetry_retention_described_consistently_across_docs():
    """Red against the same review's minor finding: configuration.md said pruning continues
    when telemetry is off (correct, post-fix) while store-format.md still said the opt-out
    freezes retained events. "A control I cannot determine from shipped documentation is not
    auditable." Both pages now describe the same behaviour as the code."""
    hooks_src = (_ROOT / "src" / "sidegraph" / "host" / "hooks.py").read_text(encoding="utf-8")
    prune_line = next(ln for ln in hooks_src.splitlines() if "prune_telemetry_events()" in ln)
    assert not prune_line.strip().startswith("if "), (
        "pruning is gated again; update the docs and this guard together"
    )
    # Assert the POSITIVE claim rather than banning a word: "freezes" appears legitimately
    # elsewhere (the drift-marker cache), and a word-ban guard would fail on prose that is
    # correct — the same over-broad-matching mistake this review round found in a shipped
    # script.
    for rel in ("docs/reference/configuration.md", "docs/reference/store-format.md"):
        text = (_ROOT / rel).read_text(encoding="utf-8").lower()
        assert "retention is **not** affected" in text or "unconditionally" in text, (
            f"{rel} no longer states that expiry runs regardless of the telemetry opt-out"
        )
        assert "disables\nrecording and this prune together" not in text, (
            f"{rel} still describes the opt-out as freezing retention"
        )


def test_every_doc_showing_a_mutable_install_ref_warns_about_it():
    """Every page that exposes ``@main`` must either carry the canonical warning or link it.

    The warning used to be copied in full across setup pages, which made it noisy and easy
    for wording to drift. Installation now owns the explanation; other pages may give a
    local one-line warning or link directly to that heading.
    """
    canonical = (_ROOT / "docs/getting-started/installation.md").read_text(encoding="utf-8")
    assert "## Mutable development references" in canonical
    assert "track a mutable branch" in canonical

    roots = [_ROOT / "docs", _ROOT / "README.md"]
    offenders = []
    for root in roots:
        files = [root] if root.is_file() else sorted(root.rglob("*.md"))
        for f in files:
            text = f.read_text(encoding="utf-8")
            if "@main" not in text:
                continue
            has_local_warning = "mutable ref" in text or "mutable branch" in text
            links_canonical = "mutable-development-references" in text
            if not (has_local_warning or links_canonical):
                offenders.append(str(f.relative_to(_ROOT)))
    assert not offenders, (
        f"these docs show a mutable `@main` install ref with no pinning caveat: {offenders}"
    )


def test_graphify_install_pins_are_consistent_across_docs():
    """Keep every copyable Graphify install command on the verified engine version."""
    pins: dict[str, set[str]] = {}
    for path in sorted((_ROOT / "docs").rglob("*.md")):
        versions = set(
            re.findall(
                r"graphifyy(?:\[[^]]+\])?==([0-9.]+)",
                path.read_text(encoding="utf-8"),
            )
        )
        if versions:
            pins[str(path.relative_to(_ROOT))] = versions

    all_versions = set().union(*pins.values())
    assert len(all_versions) == 1, f"Graphify install pins disagree across docs: {pins}"

    install_lines = []
    for path in [*sorted((_ROOT / "docs").rglob("*.md")), _ROOT / "README.md"]:
        install_lines.extend(
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if "uv tool install" in line and "graphifyy" in line
        )
    unpinned = [line for line in install_lines if "==" not in line]
    assert not unpinned, f"copyable Graphify installs must pin a version: {unpinned}"


def test_ci_recipe_actions_use_reviewable_immutable_pins():
    """Copyable workflow actions stay on exact commits with a readable release label."""
    guide = (_ROOT / "docs/guides/ci-cd-maintenance.md").read_text(encoding="utf-8")
    uses_lines = [line.strip() for line in guide.splitlines() if "uses:" in line]
    assert uses_lines
    offenders = [line for line in uses_lines if not re.search(r"@[0-9a-f]{40}\s+# v\d", line)]
    assert not offenders, f"CI recipe actions are not pinned to immutable commits: {offenders}"


def test_codex_hook_path_matches_the_bootstrap_verifier() -> None:
    """The supported Codex path is project-root ``.codex/hooks.json``.

    Bootstrap keeps a legacy nested-path fallback for existing installations, but public
    setup docs must not keep teaching that old layout.
    """
    pages = (
        "docs/getting-started/codex-setup.md",
        "docs/integrations/codex.md",
    )
    for rel in pages:
        text = (_ROOT / rel).read_text(encoding="utf-8")
        assert ".codex/hooks.json" in text
        assert ".codex/hooks/hooks.json" not in text

    source = (_ROOT / "src/sidegraph/bootstrap/integrations.py").read_text(encoding="utf-8")
    assert 'root / ".codex" / "hooks.json"' in source
    assert 'root / ".codex" / "hooks" / "hooks.json"' in source


def test_removed_stale_claims_do_not_return() -> None:
    """Guard the exact high-impact inaccuracies corrected in the 2026-09-19 audit."""
    corpus = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [
            *sorted((_ROOT / "docs").rglob("*.md")),
            *sorted((_ROOT / "plugin").rglob("*.md")),
            _ROOT / "README.md",
        ]
    )
    normalized = re.sub(r"\s+", " ", corpus.replace(">", " ")).lower()
    banned = (
        ".codex/hooks/hooks.json",
        "once sidegraph publishes to pypi",
        "rm -rf graphify-out",
        # The SessionStart instruction once taught this call; the tool has no `seeds`
        # parameter (it takes `files` and `entities`), so an agent following it failed
        # validation.
        "get_task_context(seeds)",
        # The order of get_task_context changed: the records of a symbol the caller names
        # come before the mistakes of the other symbols of the named files.
        "rank ahead of direct adrs and related/global memory",
        # A call that names only files no longer keeps the pre-0.29.0 order: the records
        # bound to a file itself come first.
        "a call that names no symbol is ranked as before",
        "a call that names no symbol places every direct mistake before every direct decision",
        # The walk for related records no longer reads the peripheral entities off the
        # structural subgraph: it takes the neighbours with the most edges to the seeds.
        "walks the structural subgraph to resolve peripheral entities",
        # The standing instruction orders memory before the search for a question or a plan,
        # not "before any grep or file search" with a call that needs paths (retrieve_decisions
        # takes a query, get_task_context the files about to change).
        "before any grep or file search",
        "when you need to find or understand code in this project",
    )
    for phrase in banned:
        assert phrase not in normalized


def test_check_plan_asks_retrieve_decisions_with_a_query_first() -> None:
    """The check-plan skill pulls memory for a plan with a query before anything else: a plan
    is a question to memory before it is a list of files, as the standing instruction says.
    The first tool call its "Pull the memory" step names is `retrieve_decisions(query=`."""
    skill = (_ROOT / "plugin/sidegraph/skills/check-plan/SKILL.md").read_text(encoding="utf-8")
    step = skill.split("## 2.", 1)[1].split("\n## ", 1)[0]
    first_call = re.search(r"`(\w+)\(", step)
    assert first_call is not None
    assert first_call.group(1) == "retrieve_decisions"
    assert "retrieve_decisions(query=" in step.split("get_task_context", 1)[0]


def _flatten_quote(text: str) -> str:
    """``text`` as one line with the markdown a quote of it can carry (blockquote markers,
    code spans, italics, quotation marks) and its line wrapping removed."""
    return re.sub(r"\s+", " ", re.sub(r"[>`*\"]", " ", text)).strip()


def test_every_doc_quote_of_the_session_start_instruction_equals_the_constant() -> None:
    """Check the session introduction and the separate short brief in their quoted forms."""
    from sidegraph.host.hooks import SESSION_START_INSTRUCTION
    from sidegraph.host.subagent import SUBAGENT_SEARCH_INSTRUCTION

    constant = _flatten_quote(SESSION_START_INSTRUCTION)
    opener = _flatten_quote(SESSION_START_INSTRUCTION.split(":", 1)[0])
    quoting = {
        path.relative_to(_ROOT).as_posix(): _flatten_quote(path.read_text(encoding="utf-8"))
        for path in [*sorted((_ROOT / "docs").rglob("*.md")), _ROOT / "README.md"]
    }
    session_quotes = {name for name, text in quoting.items() if opener in text}
    assert session_quotes >= {
        "docs/concepts/retrieval.md",
        "docs/guides/retrieval-in-sessions.md",
        "docs/integrations/claude-code.md",
        "docs/reference/hooks.md",
        "docs/reference/host-wiring.md",
        "docs/reference/retrieval-internals.md",
    }, f"parsed the quote from {sorted(session_quotes)}"
    for name, text in quoting.items():
        assert text.count(constant) == text.count(opener), (
            f"{name} quotes the SessionStart instruction inexactly"
        )
        # The two instructions share the same ordering clause. Once the full introduction
        # is removed, every remaining quote beginning with that clause is the short brief.
        subagent_text = text.replace(constant, "")
        subagent_opener = _flatten_quote(SUBAGENT_SEARCH_INSTRUCTION.split(",", 1)[0])
        subagent_constant = _flatten_quote(SUBAGENT_SEARCH_INSTRUCTION)
        expected = int(name == "docs/reference/hooks.md")
        assert subagent_text.count(subagent_constant) == subagent_text.count(subagent_opener)
        assert subagent_text.count(subagent_constant) == expected, name


def _task_context_render_headings() -> list[str]:
    """Section headings, in source order, from ``TaskContext.render_parts`` itself (which
    writes them as ``{heading} Name``; the default marker is ``##``)."""
    source = (_ROOT / "src/sidegraph/retrieval.py").read_text(encoding="utf-8")
    start = source.index("    def render_parts(")
    end = source.index("        text = MEMORY_GUARD_LINE", start)
    names = re.findall(r'blocks\.append\(f"\{heading\} ([^"\n]+)\\n"', source[start:end])
    return [f"## {name}" for name in names if name != "Structural map"]


def test_retrieval_guide_block_table_matches_task_context_render() -> None:
    """The human-facing block table mirrors the renderer, including order and quarantine."""
    source_headings = _task_context_render_headings()
    assert source_headings, "parsed no section headings from TaskContext.render"

    guide = (_ROOT / "docs/guides/retrieval-in-sessions.md").read_text(encoding="utf-8")
    table_headings = re.findall(r"^\| `(## [^`]+)` \|", guide, re.M)
    assert table_headings == source_headings


def test_public_docs_never_send_a_reader_to_an_internal_design_note() -> None:
    """Red against the 2026-08-04 snapshot build, which shipped three of these.

    `design/` is not on the release allowlist, so a public page citing a file under it
    points its reader at something that does not exist where they are reading. One of the
    three was a markdown link and the snapshot's link checker caught it; the other two were
    bare `code-span` citations, which no link checker can see — that is why this test is
    mechanical over the text rather than over parsed links.

    The rule is narrow on purpose, in two ways. A `.md` under `design/` is a document you
    are telling someone to go open; a *directory* reference is orientation, not a pointer,
    and stays legal — `docs/pilot-kit/README.md` names the bundle's source-repo path
    precisely to explain that it lives in two places. And fenced blocks are skipped: an
    unscoped version of this test flagged three `sidegraph-import --docs design/0002-some-adr.md`
    console samples, where `design/` is the READER's directory and has nothing to do with ours.

    The whitepaper tree is exempt, and that exemption is the point of the distinction. It is a
    provenance document: the claim ledger's Sources column and the bundle's pre-registration
    notes name the internal artifact behind each number ON PURPOSE, and the paper's
    artifact-availability statement says plainly that some of them are not public. Naming an
    unpublishable source is honest disclosure; telling a reader to go open it is the defect.
    Only the snapshot has these files under docs/, so an unexempted version of this test
    passed here and failed the release build — which is where it was caught.

    The bundle's own README is the ONE exception to that exemption, because it is not
    provenance — it is reproduction instructions. It sent readers to an internal testing
    note for the pinned build the cells ran at, while the bundle already ships those pins
    in its pre-registrations. Found by running the shipped script, not by reading.
    """
    offenders: list[str] = []
    pages = [
        p
        for p in sorted((_ROOT / "docs").rglob("*.md"))
        if "whitepaper" not in p.relative_to(_ROOT).parts or p.parent.name == "artifact-bundle"
    ]
    for path in [*pages, _ROOT / "README.md"]:
        text = path.read_text(encoding="utf-8")
        fenced = False
        for line_no, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            if fenced:
                continue
            for hit in re.findall(r"design/[A-Za-z0-9._/-]+\.md", line):
                offenders.append(f"{path.relative_to(_ROOT)}:{line_no}: {hit}")
    assert not offenders, (
        "public docs cite internal design notes that never ship; cite the published "
        f"whitepaper section instead, or state the figure without a pointer: {offenders}"
    )


def test_readme_states_the_mechanism_and_promises_no_outcome():
    """A sentence of the form "X, so Y doesn't happen" is a prevention claim, and nothing the
    product records can show it (usage-stats spec D2: the journal separates "memory sent the
    agent there" from "the agent was going anyway" for no line of any report, so no sentence
    about the product may assert an effect either). Guarded on the promise's shapes, not on one
    sentence, so a rewording that keeps the promise is caught too."""
    text = (_ROOT / "README.md").read_text()
    promises = [
        r"\bdoesn'?t become\b",
        r"\bwon'?t become\b",
        r"\bdoes not become\b",
        r"\bnever (?:drifts?|regress\w*)\b",
        r"\bprevents?\b",
        r"\bguarantees?\b",
    ]
    hits = [m.group(0) for pat in promises for m in re.finditer(pat, text, re.IGNORECASE)]
    assert hits == [], f"README promises an outcome instead of describing the mechanism: {hits}"


# ---------------------------------------------------------------------------
# 8. the plugin's skills run the CLIs through the plugin's own runner (``uvx`` on the exact
#    release pin), never from PATH; the Quickstart does not
#    install a second Sidegraph beside the plugin
#    see design/superpowers/specs/2026-10-11-stale-path-sidegraph-design.md (D1-D3)
# ---------------------------------------------------------------------------

_SKILLS = sorted((_ROOT / "plugin" / "sidegraph" / "skills").glob("*/SKILL.md"))
_CLI_RULE_ANCHOR = "docs/reference/cli.md#running-the-clis-beside-the-plugin"
_PATH_FIRST_PHRASES = (
    re.compile(r"not on `?PATH`?,? run it", re.I),
    re.compile(r"CLI invocations (below )?use bare names", re.I),
    re.compile(r"with no command on `?PATH`?", re.I),
)


def _fenced_lines(text: str) -> list[str]:
    lines: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            inside = not inside
        elif inside:
            lines.append(line.strip())
    return lines


def test_plugin_skills_do_not_prefer_path():
    """A persistent ``uv tool install sidegraph`` is frozen at its install-time version and a
    skill that prefers ``PATH`` runs it beside the plugin's current one. Every skill that names
    a ``sidegraph-*`` command links the rule, none has the old fallback wording (checked on the
    whole text, wrapped lines included), and no fenced line starts with a bare ``sidegraph-``.
    ``setup/SKILL.md``'s Graphify ``uv tool`` PATH sentence is a different thing and stays."""
    assert len(_SKILLS) >= 10
    problems: list[str] = []
    for path in _SKILLS:
        text = path.read_text(encoding="utf-8")
        name = path.parent.name
        flat = " ".join(text.split())
        for phrase in _PATH_FIRST_PHRASES:
            if phrase.search(flat):
                problems.append(f"{name}: still says `{phrase.pattern}`")
        for line in _fenced_lines(text):
            if re.match(r"sidegraph-[a-z]", line):
                problems.append(f"{name}: fenced bare command `{line[:50]}`")
        for inline in re.findall(r"\brun\s+`(sidegraph-[^`]*)`", text, re.I):
            problems.append(f"{name}: inline bare run `{inline[:40]}`")
        names_a_command = re.search(r"`[^`\n]*sidegraph-[a-z]+", text) is not None
        if names_a_command and _CLI_RULE_ANCHOR not in text:
            problems.append(f"{name}: names a CLI but does not link {_CLI_RULE_ANCHOR}")
    assert not problems, "\n".join(problems)


def test_cli_reference_has_the_rule_as_a_heading():
    """A bold lead-in creates no anchor: the skills' links need a real heading."""
    cli = (_ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    assert re.search(r"^## Running the CLIs beside the plugin$", cli, re.M)


def test_quickstart_does_not_install_the_cli_for_plugin_users():
    """The plugin runs its own Sidegraph (``uvx`` on the release pin); a persistent
    ``uv tool install`` beside it is optional and updated by hand. The
    first-run pages show no bare ``sidegraph-`` command line
    (a plugin-first reader has none on PATH) and no ``uv tool install sidegraph`` (Graphify's
    ``graphifyy`` pin is a different package)."""
    pages = [
        _ROOT / "README.md",
        _ROOT / "docs" / "getting-started" / "quickstart.md",
        _ROOT / "docs" / "guides" / "verifying-your-setup.md",
        _ROOT / "docs" / "getting-started" / "bootstrap.md",
    ]
    problems: list[str] = []
    for page in pages:
        for line in _fenced_lines(page.read_text(encoding="utf-8")):
            if re.match(
                r"uv tool install (?:--python \S+ )?(sidegraph(?!y)|git\+https://github\.com/SantyagoSeaman/sidegraph)",
                line,
            ):
                problems.append(f"{page.name}: `{line}`")
            if re.match(r"sidegraph-[a-z]", line):
                problems.append(f"{page.name}: bare `{line}`")
    assert not problems, "\n".join(problems)
    installation = (_ROOT / "docs" / "getting-started" / "installation.md").read_text(
        encoding="utf-8"
    )
    assert "uv tool install --python 3.13 sidegraph\n" in installation
    assert "uv tool install git+" not in installation
    assert "uv tool upgrade sidegraph" in installation
    assert "### Option A — the CLI on your PATH\n" in installation
    assert "**Keep it updated. This step is part of the install.**" in installation


def test_pages_beside_the_plugin_offer_the_cli_with_its_update():
    """The CLI on PATH is optional beside the plugin and its update is part of the install:
    every page that mentions it beside the plugin links the install section and gives the
    update command, and none tells the reader to skip it."""
    pages = {
        "docs/getting-started/claude-code-setup.md": "installation.md",
        "docs/getting-started/codex-setup.md": "installation.md",
        "docs/reference/cli.md": "../getting-started/installation.md",
    }
    problems: list[str] = []
    for rel, prefix in pages.items():
        flat = " ".join((_ROOT / rel).read_text(encoding="utf-8").split())
        if f"({prefix}#option-a--the-cli-on-your-path)" not in flat:
            problems.append(f"{rel}: no link to the CLI install section")
        if "uv tool upgrade sidegraph" not in flat:
            problems.append(f"{rel}: no update command")
        for stale in ("You do not need `uv tool install sidegraph`", "With a plugin, skip it"):
            if stale in flat:
                problems.append(f"{rel}: still says `{stale}`")
    assert not problems, "\n".join(problems)


# -- Graphify must run with GRAPHIFY_NO_AUTO_REFRESH=1 (design spec 2026-10-14-graphify-upgrade, D7)

_VARIABLE = "GRAPHIFY_NO_AUTO_REFRESH"
# ``graphify`` as the command word: at the start of a line (after ``$ ``), after ``;`` ``&`` ``|``,
# after ``uvx [--from X]`` or after a YAML ``run:``. ``graphify-out`` and ``graphifyy`` are not it.
_GRAPHIFY_COMMAND = re.compile(
    r"(?:^\s*(?:\$\s+)?|[;&|(]\s*|\buvx\s+(?:--from\s+\S+\s+)?|\brun:\s*[|>]?\s*)graphify\s"
)
# An assignment on a line of its own that is not a comment: POSIX, PowerShell or cmd.
_ASSIGNMENT = re.compile(
    rf"^\s*(?:export\s+|set\s+)?{_VARIABLE}=1\s*(?:#.*)?$"
    rf"|^\s*\$env:{_VARIABLE}\s*=\s*[\"']1[\"']\s*(?:#.*)?$"
)


def _set_in_env(env: object) -> bool:
    return isinstance(env, dict) and str(env.get(_VARIABLE)) == "1"


def _unprotected_shell_lines(lines: list[str], *, env_set: bool = False) -> list[int]:
    """Indexes of the lines that run Graphify before the variable is set: by an assignment prefix
    on the same command, by an earlier assignment line, or by ``env_set`` (the step's env). A
    comment or prose that merely names the variable does not count."""
    armed, offenders = env_set, []
    for index, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        if _ASSIGNMENT.match(line):
            armed = True
            continue
        found = _GRAPHIFY_COMMAND.search(line)
        if found and not armed and f"{_VARIABLE}=1" not in line[: found.end()]:
            offenders.append(index)
    return offenders


def _unprotected_workflow_steps(text: str) -> list[str]:
    """The steps of a GitHub workflow that run Graphify without the variable in their effective
    env (workflow, job and step levels merged) or set earlier in their own script."""
    try:
        workflow = yaml.safe_load(text)
    except yaml.YAMLError:
        return ["(not parseable as YAML)"]
    if not isinstance(workflow, dict):
        return ["(not a workflow mapping)"]
    offenders = []
    jobs = workflow.get("jobs") or {}
    for job_name, job in jobs.items():
        for number, step in enumerate((job or {}).get("steps") or [], 1):
            script = step.get("run") if isinstance(step, dict) else None
            if not isinstance(script, str) or "graphify" not in script:
                continue
            env_set = any(_set_in_env(owner.get("env")) for owner in (workflow, job, step) if owner)
            if _unprotected_shell_lines(script.splitlines(), env_set=env_set):
                offenders.append(f"{job_name} step {number} ({step.get('name', 'unnamed')})")
    return offenders


def _fenced_blocks(path: Path):
    """``(language, first line number, lines)`` for each fenced block of a Markdown file."""
    block: tuple[str, int, list[str]] | None = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("```"):
            if block is None:
                block = (line.lstrip()[3:].strip().lower(), number + 1, [])
            else:
                yield block
                block = None
        elif block is not None:
            block[2].append(line)


def _copyable_markdown() -> list[Path]:
    plugin = sorted((_ROOT / "plugin").rglob("*.md"))
    named = [_ROOT / "README.md"]
    for stem in ("AGENTS", "CLAUDE"):
        twin = _ROOT / f"{stem}.public.md"
        named.append(twin if twin.exists() else _ROOT / f"{stem}.md")
    return [*sorted((_ROOT / "docs").rglob("*.md")), *named, *plugin]


def _unprotected_markdown_blocks(paths: list[Path]) -> list[str]:
    offenders = []
    for path in paths:
        for language, first, lines in _fenced_blocks(path):
            if not any(_GRAPHIFY_COMMAND.search(line) for line in lines):
                continue
            where = path.relative_to(_ROOT)
            if language in ("yaml", "yml"):
                offenders += [
                    f"{where}:{first} {step}"
                    for step in _unprotected_workflow_steps("\n".join(lines))
                ]
            else:
                offenders += [f"{where}:{first + i}" for i in _unprotected_shell_lines(lines)]
    return offenders


def test_every_copyable_graphify_run_sets_the_auto_refresh_variable():
    """Any Graphify CLI run (``update``, ``extract``, even ``--version``) refreshes the agent
    skills Graphify installed unless GRAPHIFY_NO_AUTO_REFRESH=1 is set, so a fenced block that
    runs ``graphify`` sets the variable first: an assignment prefix on the command, an
    assignment line earlier in the block, or, in a workflow, the variable in the step's, job's or
    workflow's ``env``. A comment or a sentence that names the variable does not count."""
    assert _unprotected_markdown_blocks(_copyable_markdown()) == []


def test_every_ci_step_that_runs_graphify_has_the_variable_in_its_env():
    workflows = sorted((_ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert workflows, "no workflow files found"
    offenders = [
        f"{path.name}: {step}"
        for path in workflows
        for step in _unprotected_workflow_steps(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    ci = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "graphify" in ci, "the guard would pass on a workflow that no longer runs Graphify"


def test_the_docs_guard_rejects_comments_and_bare_runs(tmp_path):
    """The guard bites: a comment that names the variable, a bare ``uvx ... graphify`` and a
    workflow step without the env are all offenders."""
    page = tmp_path / "page.md"
    page.write_text(
        "```bash\n# export GRAPHIFY_NO_AUTO_REFRESH=1\ngraphify update .\n```\n"
        "```bash\nuvx --from graphifyy==0.9.6 graphify update .\n```\n"
        "```bash\nexport GRAPHIFY_NO_AUTO_REFRESH=1\ngraphify update .\n```\n"
        "```bash\nGRAPHIFY_NO_AUTO_REFRESH=1 uvx --from graphifyy==0.9.6 graphify update .\n```\n"
    )
    flagged = []
    for _language, first, lines in _fenced_blocks(page):
        flagged += [first + i for i in _unprotected_shell_lines(lines)]
    assert flagged == [3, 6]
    bare = "jobs:\n  j:\n    steps:\n      - name: s\n        run: uvx graphify update .\n"
    assert _unprotected_workflow_steps(bare) == ["j step 1 (s)"]
    commented = bare.replace("run:", '# env: {GRAPHIFY_NO_AUTO_REFRESH: "1"}\n        run:')
    assert _unprotected_workflow_steps(commented) == ["j step 1 (s)"]
    job_env = bare.replace(
        "    steps:", '    env:\n      GRAPHIFY_NO_AUTO_REFRESH: "1"\n    steps:'
    )
    assert _unprotected_workflow_steps(job_env) == []


_INSTALLATION = _ROOT / "docs" / "getting-started" / "installation.md"
_HOST_RECIPES = (
    (
        "Claude Code",
        (
            "/plugin marketplace add SantyagoSeaman/sidegraph",
            "/plugin install sidegraph@sidegraph",
            "claude plugin marketplace update sidegraph",
            "claude plugin update sidegraph@sidegraph",
        ),
        ("approval", "new", "session"),
    ),
    (
        "Codex",
        (
            "codex plugin marketplace add SantyagoSeaman/sidegraph",
            "codex plugin add sidegraph@sidegraph",
            "codex plugin marketplace upgrade sidegraph",
        ),
        ("/hooks", "approve", "new", "session"),
    ),
    (
        "Muse",
        (
            "muse plugins marketplace add sidegraph https://github.com/SantyagoSeaman/sidegraph",
            "muse plugins install sidegraph@sidegraph",
            "muse plugins inspect sidegraph",
            "muse plugins approve sidegraph",
            "muse plugins marketplace update sidegraph",
            "muse plugins update sidegraph",
        ),
        ("Review", "restart", "project", "MCP"),
    ),
    (
        "OpenCode V2",
        (
            "opencode plugin add 'git+https://github.com/SantyagoSeaman/sidegraph.git#main'",
            "opencode plugin check 'git+https://github.com/SantyagoSeaman/sidegraph.git#main'",
            "opencode plugin update 'git+https://github.com/SantyagoSeaman/sidegraph.git#main'",
        ),
        ("permissions", "restart", "@sidegraph-setup"),
    ),
)


@pytest.mark.parametrize("host,commands,permission_tokens", _HOST_RECIPES)
def test_installation_has_scoped_host_install_update_and_permissions(
    host, commands, permission_tokens
):
    """The README keeps one install line per host and links here: the installation page
    holds each host's install, update and approval recipe."""
    text = _INSTALLATION.read_text(encoding="utf-8")
    section = re.search(rf"^### {re.escape(host)}\n(.*?)(?=^#{{1,3}} |\Z)", text, re.M | re.S)
    assert section and section[1].strip(), f"installation.md has no nonempty {host} section"
    body = section[1]
    fenced = _fenced_lines(body)
    assert all(command in fenced for command in commands), f"{host}: missing scoped command"
    assert all(token in body for token in permission_tokens), (
        f"{host}: missing approval/restart step"
    )
    assert not any("<" in line or ">" in line for line in fenced), (
        f"{host}: placeholder or redirect"
    )
    if host == "Codex":
        assert "codex plugin update sidegraph@sidegraph" not in body


@pytest.mark.parametrize(
    "path",
    [
        "CHANGELOG.md",
        "docs/getting-started/codex-setup.md",
        "docs/integrations/codex.md",
        "docs/reference/codex-wiring.md",
        "docs/reference/hooks.md",
        "docs/reference/host-wiring.md",
    ],
)
def test_codex_briefing_upgrade_guides_review_all_four_hooks(path):
    text = (_ROOT / path).read_text(encoding="utf-8")
    if path == "CHANGELOG.md":
        text = text.split("**Experimental SessionStart briefing for Claude Code and Codex.**", 1)[1]
        text = text.split("\n\n", 1)[0]
    assert any(
        "0.171.0" in paragraph and "all four" in " ".join(paragraph.split())
        for paragraph in text.split("\n\n")
    ), path


_MUSE_MARKETPLACE_COMMANDS = (
    "muse plugins marketplace add sidegraph https://github.com/SantyagoSeaman/sidegraph",
    "muse plugins install sidegraph@sidegraph",
    "muse plugins approve sidegraph",
    "muse plugins marketplace update sidegraph",
    "muse plugins update sidegraph",
)


@pytest.mark.parametrize(
    "path", ["docs/getting-started/installation.md", "docs/integrations/muse.md"]
)
def test_muse_installs_from_the_marketplace_not_a_local_checkout(path):
    """Muse installs from the public marketplace like Claude Code and Codex; the old route from a
    maintained local clone is gone from every page that gives the commands."""
    text = (_ROOT / path).read_text(encoding="utf-8")
    fenced = _fenced_lines(text)
    assert all(command in fenced for command in _MUSE_MARKETPLACE_COMMANDS), path
    assert "sidegraph-plugin" not in text, f"{path}: still installs from a local checkout"


def test_installation_warns_existing_stores_before_graphify_upgrade():
    text = _INSTALLATION.read_text(encoding="utf-8")
    assert text.index("guides/migrating-to-0.14.md") < text.index('uv tool install "graphifyy')


_HOOK_ENTRY_POINTS = frozenset(
    {
        "sidegraph-session-start",
        "sidegraph-stop",
        "sidegraph-pre-tool-use",
        "sidegraph-subagent-start",
        "sidegraph-session-briefing",
    }
)


def _readme_details_names(summary: str) -> list[str]:
    """The first-column names of the README table under one ``<details>`` summary."""
    text = (_ROOT / "README.md").read_text(encoding="utf-8")
    block = re.search(
        rf"<summary><strong>{re.escape(summary)}</strong></summary>(.*?)</details>", text, re.S
    )
    assert block, f"README has no <details> block titled {summary!r}"
    return re.findall(r"^\| `([^`]+)` \|", block[1], re.M)


def _counted_line() -> str:
    text = (_ROOT / "README.md").read_text(encoding="utf-8")
    line = re.search(r"^\*\*\d+ skills · .*\*\*$", text, re.M)
    assert line, "README has no counts line under 'What you can do'"
    return line[0]


def test_readme_lists_every_skill():
    """The README's skill list and its count follow the plugin's skills directory."""
    shipped = sorted(
        p.name
        for p in (_ROOT / "plugin" / "sidegraph" / "skills").iterdir()
        if (p / "SKILL.md").is_file()
    )
    listed = _readme_details_names(f"All {len(shipped)} skills")
    assert sorted(listed) == shipped
    assert f"**{len(shipped)} skills · " in _counted_line()


def test_readme_lists_every_mcp_tool():
    """The README's MCP tool list and its count follow the registered tools, the deprecated
    alias included: the reference and the stability policy count it too."""
    import asyncio

    from sidegraph import server

    async def names() -> list[str]:
        return sorted(t.name for t in await server.mcp.list_tools())

    registered = asyncio.run(names())
    listed = _readme_details_names(f"All {len(registered)} MCP tools")
    assert sorted(listed) == registered
    assert f" · {len(registered)} MCP tools · " in _counted_line()


def test_readme_lists_every_cli_command():
    """The README's CLI list follows ``[project.scripts]``, minus the hook entry points that
    only an agent host runs."""
    import tomllib

    scripts = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "scripts"
    ]
    commands = sorted(set(scripts) - _HOOK_ENTRY_POINTS)
    listed = _readme_details_names(f"All {len(commands)} CLI commands")
    assert sorted(listed) == commands
    assert f" · {len(commands)} CLI commands · " in _counted_line()


# ---------------------------------------------------------------------------
# 9. every host launches ``uvx --from sidegraph==X.Y.Z --python 3.13``; no page shows the
#    retired bundled runtime, the ``@main`` source launch or a bare ``uvx`` install command
#    see design/superpowers/specs/2026-11-04-pinned-pypi-launch-design.md §3, §9
# ---------------------------------------------------------------------------

# Launch forms that no longer exist. A sentence may still mention one when it says it is an
# older install's.
_RETIRED_LAUNCHES = (
    "uvx --from git+",
    "uv tool install git+",
    "uv tool install --python 3.13 git+",
    "sidegraph.git@main",
    "${CLAUDE_PLUGIN_ROOT}/runtime",
    "plugin/sidegraph/runtime",
    "runtime/.venv",
    "runtime/uv.lock",
    "bundled runtime",
    "plugin runtime",
    "runtime bundled",
)
_RETIRED_EXCUSES = ("older", "earlier", "before 0.25.0", "unreleased")

# Historical text keeps its commands: the migration guides describe the version they migrate to.
_HISTORICAL_PAGES = ("migrating-to-",)


def _doc_pages_with_readmes() -> list[Path]:
    pages = [
        p
        for p in sorted((_ROOT / "docs").rglob("*.md"))
        if not p.name.startswith(_HISTORICAL_PAGES)
    ]
    # The release snapshot renames CONTRIBUTING.public.md onto CONTRIBUTING.md before it runs
    # these tests, so the twin is scanned only where it still exists.
    twin = _ROOT / "CONTRIBUTING.public.md"
    return [
        *pages,
        _ROOT / "README.md",
        _ROOT / "SECURITY.md",
        _ROOT / "CONTRIBUTING.md",
        *([twin] if twin.exists() else []),
        _ROOT / "plugin" / "sidegraph" / "README.md",
        _ROOT / ".opencode" / "INSTALL.md",
    ]


def _sentences(paragraph: str) -> list[str]:
    sentences: list[str] = []
    for item in re.split(r"\n\s*[-*] ", paragraph):
        flat = " ".join(item.split())
        sentences.extend(re.split(r"(?<=[.!?:])\s+(?=[A-Z`*(\[])", flat))
    return sentences


def test_no_page_shows_a_retired_launch():
    """The bundled runtime and the ``git+...@main`` launch are gone from every host. A sentence
    that still names one must say it belongs to an older install; fenced commands never may."""
    problems: list[str] = []
    for page in _doc_pages_with_readmes():
        text = page.read_text(encoding="utf-8")
        rel = page.relative_to(_ROOT)
        for line in _fenced_lines(text):
            if any(marker in line for marker in _RETIRED_LAUNCHES):
                problems.append(f"{rel}: fenced `{line[:80]}`")
        for paragraph in re.split(r"\n\s*\n", text):
            for sentence in _sentences(paragraph):
                if not any(marker in sentence for marker in _RETIRED_LAUNCHES):
                    continue
                if any(excuse in sentence for excuse in _RETIRED_EXCUSES):
                    continue
                problems.append(f"{rel}: {sentence[:90]!r}")
    assert problems == []


_SIDEGRAPH_INSTALL = re.compile(
    r"uvx\s+--from\s+(?:sidegraph\b|\./|\S*\.whl)|uv\s+tool\s+install\s+(?:--\S+\s+\S+\s+)*sidegraph(?!y)\b"
)


def test_no_page_shows_a_bare_uvx_without_python():
    """A bare ``uvx --from sidegraph`` or ``uv tool install sidegraph`` lets uv pick the newest
    interpreter, and the pinned closure has no wheels for a Python released after the cut. Every
    Sidegraph install or ``uvx`` command in code names ``--python 3.13``."""
    problems: list[str] = []
    for page in _doc_pages_with_readmes():
        text = page.read_text(encoding="utf-8")
        rel = page.relative_to(_ROOT)
        code = [*_fenced_lines(text), *re.findall(r"`([^`\n]+)`", text)]
        for line in code:
            if _SIDEGRAPH_INSTALL.search(line) and "--python 3.13" not in line:
                problems.append(f"{rel}: `{line[:90]}`")
    assert problems == []


def test_the_python_flag_check_bites():
    """The check above sees the forms it exists for."""
    for line in (
        "uvx --from sidegraph sidegraph-init",
        "uvx --from sidegraph==0.24.1 sidegraph-doctor",
        "uv tool install sidegraph",
        "uvx --from ./dist/sidegraph-0.24.1-py3-none-any.whl sidegraph-doctor --help",
    ):
        assert _SIDEGRAPH_INSTALL.search(line) and "--python 3.13" not in line
    assert not _SIDEGRAPH_INSTALL.search("uvx --from graphifyy==0.9.6 graphify update .")
    assert not _SIDEGRAPH_INSTALL.search("uv tool install graphifyy")


def test_hooks_guard_text_is_echo():
    """The shipped command guard is ``|| echo '{}'``; the reference's guard section says so."""
    text = (_ROOT / "docs" / "reference" / "hooks.md").read_text(encoding="utf-8")
    section = text.split("## The command guard", 1)[1].split("\n## ", 1)[0]
    assert "echo '{}'" in section
    assert "printf" not in section


def test_installation_names_the_uv_floor():
    """The plugin launches need uv 0.6.10 or newer; the install page says so."""
    text = (_ROOT / "docs" / "getting-started" / "installation.md").read_text(encoding="utf-8")
    assert "0.6.10" in text


@pytest.mark.parametrize("page", ["docs/privacy.md", "SECURITY.md"])
def test_privacy_names_the_interpreter_download(page: str):
    """On a machine without Python 3.13 the first start fetches a managed CPython from
    python-build-standalone; the pages that list what the plugin fetches name it."""
    assert "python-build-standalone" in (_ROOT / page).read_text(encoding="utf-8")


def test_installation_names_the_pin_and_the_platforms():
    """The pinned package supports the four platforms of the wheel-coverage gate; Intel Macs are
    named as unsupported and the page says why a user constraint cannot help."""
    text = " ".join(
        (_ROOT / "docs" / "getting-started" / "installation.md").read_text(encoding="utf-8").split()
    )
    assert "sidegraph==X.Y.Z" in text
    assert "Intel Mac" in text
    assert "cryptography" in text


_RELEASING = _ROOT / "docs" / "reference" / "releasing.md"


def test_releasing_describes_the_branch_tag_publish_promote_order():
    """Release order: cut to ``release/vX.Y.Z``, branch CI, tag, PyPI, promote. Nothing pushes the
    public ``main`` before PyPI serves the version, and a failed publish no longer deletes a tag."""
    text = " ".join(_RELEASING.read_text(encoding="utf-8").split())
    for needle in (
        "release/vX.Y.Z",
        "tools/wait-branch-ci.sh",
        "tools/promote-release.sh vX.Y.Z",
        "SIDEGRAPH_PROMOTE_URL",
        "tools/pin_public_dependencies.py",
        "uv lock --upgrade",
        "pip-audit",
        "X.Y.Zrc1",
        "sidegraph-rc",
        "--compare",
        "py3-none-any",
        "never to the public `main`",
        "a release does not use it",
        "`aN` and `bN`",
        "`X.Y.Z-rc.1`",
        "moves only in the fourth",
    ):
        assert needle in text, f"releasing.md no longer mentions {needle!r}"
    for stale in (
        "plugin/sidegraph/runtime",
        "GROK_PUBLIC_FORM",
        "its tag deleted",
        'tools/release-public.sh "release: vX.Y.Z" --push`. This creates and pushes the public',
        "Release candidate validation",
        "Then validate the release candidate",
        "release the next candidate",
        "Validate on the scratch repository",
        "the candidate validation",
        "next release candidate",
        "portal",
    ):
        assert stale not in text, f"releasing.md still says {stale!r}"


def test_releasing_step_eight_does_not_wait_on_a_paused_reviewer():
    """Step 8 settles the Copilot review only when one is posted; a reviewer that does not run
    on the maintainer's account must not block the merge."""
    text = " ".join(_RELEASING.read_text(encoding="utf-8").split())
    assert "settle the Copilot review if one is posted" in text


def test_releasing_desktop_smoke_runs_on_the_released_version_after_the_promote():
    """The requested desktop smoke checks the released version after the promote, and nothing in
    it tells the maintainer to stop before the final cut or to release a candidate."""
    text = _RELEASING.read_text(encoding="utf-8")
    heading = "### Desktop smoke when requested"
    assert heading in text, "releasing.md lost the desktop smoke section"
    section = text.split(heading, 1)[1].split("\n### ", 1)[0]
    section = " ".join(section.split())
    assert "released version" in section
    assert "promote" in section
    assert "before the final cut" not in section
    assert "candidate" not in section
    assert "after the promote" in section
    assert "does not undo the release" in section
    assert "counts as passed only when all its applicable checks pass" in section
    assert "installed through the documented route from the public `main`" in section
    assert "Both must match the released version" in section
    assert "to the promoted commit of the public `main`" in section
    assert "ship the fix as the next version, then repeat the failed surface's smoke" in section


def test_releasing_keeps_the_live_checks_the_candidate_section_held():
    """Step 11 carries the two routes the ``--python 3.13`` smoke does not cover; the rest of the
    old live checks are an optional section run on the released version after the promote."""
    text = _RELEASING.read_text(encoding="utf-8")
    step = " ".join(text.split("\n11. ", 1)[1].split("\n\nOnly after", 1)[0].split())
    assert "sidegraph-doctor --help" in step
    assert "pip install sidegraph==X.Y.Z" in step
    assert "newest installed CPython" in step
    assert "uv python list --only-installed" in step
    assert 'uv python find --system --no-project --no-python-downloads "$newest"' in step
    assert 'uvx --from "sidegraph==$release" --python "$newest_python"' in step
    assert "--refresh-package sidegraph" in step
    assert "sys.version" in step and "sys.executable" in step
    assert "set -e -o pipefail" in step
    assert '2>&1 | tee "$smoke_log"' in step
    assert "Both must succeed" in step
    assert "A failure blocks the promote, and the fix ships as X.Y.(Z+1)" in step
    heading = "### Fresh-install checks when requested"
    assert heading in text, "releasing.md lost the fresh-install checks section"
    assert text.index(heading) < text.index("### Desktop smoke when requested")
    section = " ".join(text.split(heading, 1)[1].split("\n### ", 1)[0].split())
    assert "after the promote" in section
    assert "empty uv cache" in section
    assert "does not undo the release" in section
    assert "with Sidegraph installed from the public `main`" in section
    assert "ship the fix as the next version" in section
    assert "candidate" not in section
    assert "scratch" not in section
    assert "[Owner]" not in text
    flat = " ".join(text.split())
    assert "[fresh-install checks](#fresh-install-checks-when-requested) follow the promote" in flat


def test_releasing_release_notes_delimiters_match_the_tool():
    """The notes end at the next level-1 or level-2 heading or link definition outside a code
    fence, as ``tools/release_notes.py`` reads them."""
    text = " ".join(_RELEASING.read_text(encoding="utf-8").split())
    assert "next level-1 or level-2 heading or link definition outside a code fence" in text


def test_releasing_desktop_provenance_names_the_uv_archive():
    """The desktop smoke's provenance for any host's install is ``sidegraph-X.Y.Z.dist-info`` in
    the uv archive; a PyPI install has no ``direct_url.json`` to read."""
    text = " ".join(_RELEASING.read_text(encoding="utf-8").split())
    assert "sidegraph-X.Y.Z.dist-info" in text
    assert "archive_info" not in text


def test_security_does_not_call_the_committed_settings_file_wholly_the_hosts():
    """``sidegraph-mcp`` reads the ratification policy from the committed ``.claude/settings.json``
    when the environment sets none, so the file is not only the agent host's to gate."""
    text = " ".join((_ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
    assert "is your agent host's to gate." not in text
    assert "`SIDEGRAPH_RATIFY_POLICY`" in text and "`auto-all`" in text


def test_waiting_supersede_successor_is_named_in_the_policy_row_and_the_tool_description():
    """A ``supersede_decision`` successor stays ``proposed`` while the index waits for a sync, and
    the configuration row, the tool description and the tool reference say so (not one cause)."""
    import asyncio

    from sidegraph import server

    async def description() -> str:
        tools = {t.name: t for t in await server.mcp.list_tools()}
        return " ".join((tools["supersede_decision"].description or "").split())

    tool = asyncio.run(description())
    row = " ".join(
        next(
            line
            for line in (_ROOT / "docs/reference/configuration.md")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.startswith("| `SIDEGRAPH_RATIFY_POLICY`")
        ).split()
    )
    reference = " ".join(
        (_ROOT / "docs/reference/mcp-tools.md").read_text(encoding="utf-8").split()
    )
    for text in (row, tool, reference):
        assert "waiting for a sync" in text
    assert "exactly as a superseding" not in tool + reference
