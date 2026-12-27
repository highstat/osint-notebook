# OSINT Notebook

A Claude Code plugin for checking public claims and keeping the sources behind them. It saves excerpts, checks file integrity and builds an interactive, offline relationship graph. A separate skill checks your own Telegram messages for accidental disclosures.

## Install in Claude Code

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and make sure it is on your PATH. To install from GitHub, run the following command in Claude Code 2.1.275 or later.

```text
/plugin install osint-notebook --marketplace highstat/osint-notebook
```

To install from a local copy, run `claude plugin install osint-notebook --marketplace "$PWD"` in a terminal from the repository root. Start a new Claude Code session to load the skills.

## Run from a clone

Use macOS or Linux with [Claude Code](https://code.claude.com/docs/en/quickstart) and [uv](https://docs.astral.sh/uv/getting-started/installation/). From the repository root, run

```sh
uv sync --locked
claude --plugin-dir "$PWD"
```

The plugin uses your current Claude Code account and model. The first sync downloads the pinned Python dependencies. The MCP server runs over stdio and requires Python 3.11–3.14, which uv can provision. For a separate workspace, pass the absolute path of the clone to `--plugin-dir`.

Try either command inside Claude Code.

```text
/osint-notebook:research Compare the license listed on GitHub for python/cpython with the official Python license page. Use case cpython-license. Cite both sources and flag any discrepancies.
/osint-notebook:telegram-audit Check my messages in /path/to/result.json for accidental disclosures. Show only categories and message positions.
```

Research can use Claude's WebSearch and WebFetch when available. The GitHub adapter uses the public repository API without a token and is subject to GitHub rate limits. Model and web tool availability and pricing depend on your provider.

## How research stays on topic

The research skill asks Claude to check the subject, date and claim before each lookup. Each lead needs a concrete link to the question and a way to change the answer. The skill asks Claude to test competing explanations, trace repeated claims to their original source and flag gaps when the evidence is inconclusive.

For example, a project's current license may differ from the license in an older release. For a question about that release, the relevant evidence is the license at the release tag. A similarly named project is insufficient evidence of a connection.

Use `github_project` with `preview_only=true` to inspect a candidate repository without writing to the case. Once you confirm the connection, run the tool with its default settings to fetch and save a fresh snapshot.

## What the report means

The MCP server exposes five tools.

| Tool | Result |
| --- | --- |
| `github_project` | Preview public repository metadata or save it as an `observed` record |
| `save_source` | A supplied title, HTTPS URL and excerpt, tagged `unverified`, plus optional local evidence images |
| `case_sources` | Check stored hashes and read five records at a time |
| `render_report` | Write `dossier.json` and an offline `graph.html` showing discovery paths |
| `telegram_audit` | Count candidate disclosures and show up to 50 matching positions |

A source hash covers the stored record, including its URL and excerpt. It can detect changed bytes. It cannot authenticate the publisher, establish the truth of a claim or prove who owns an account. Repeated identical records share one file. The report uses file modification times in UTC. Rebuilding checks for missing records from the previous report.

Cases live under `~/.local/share/claude-osint/<case>/`. Set `OSINT_DATA_DIR` to an absolute directory outside your checkout to override it. Reports include the source text. Review them before sharing. Each case ID starts with a letter or digit and accepts up to 80 ASCII letters, digits, underscores and hyphens.

## Offline use

These commands use only the Python 3.11+ standard library. They work without Claude, a model or an API key. Run this example to save a sample source and build a graph. The first command stores the source's SHA-256 receipt for the next example.

```sh
FIRST_SHA256=$(python3 evidence.py add demo https://example.org/ "Project overview" "Illustrative excerpt" \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["sha256"])')
python3 evidence.py report demo
```

Open the `graph.html` file listed in the output. Drag nodes or pan the canvas. Zoom with the wheel, pinch gesture or controls. Larger points have more links. Hollow points have no recorded connections. Hover over a node to see its immediate neighbors. Select a node to highlight all incoming discovery paths, show direction arrows and inspect the source. The panel lists every direct connection and the primary path. On dense graphs, search or zoom to reveal individual labels.

The graph adapts [Note Graph by astralyxdev](https://21st.dev/@astralyxdev/components/note-graph) and [Controls from AI Elements](https://21st.dev/@vercel-crawled/components/controls) for standalone HTML.

Evidence images passed to `save_source` are stored by SHA-256 in the case's `photos` folder. The source receipt includes their hashes, and the report rechecks each file before showing it. The HTML report embeds previews without EXIF metadata; the originals stay unchanged on disk. From the command line, repeat `--photo /absolute/path.jpg` with `python3 evidence.py add`.

For PNG and SVG snapshots, install [Graphviz](https://graphviz.org/download/) with `neato` on your PATH. On Debian or Ubuntu with Graphviz 14 or later, also install `libgvplugin-neato-layout8`. Run `python3 evidence.py report demo --images` or pass `images=true` to `render_report`. The snapshot places unlinked records in a separate grid. Open the HTML report for full titles, excerpts and interactive paths.

### Trace how a source was found

In the same terminal, use `$FIRST_SHA256` to record how a link in the project overview led to the release notes. Reopen the graph to see the connection.

```sh
python3 evidence.py add demo https://example.org/notes "Release notes" "Example release" \
  --parent "$FIRST_SHA256" --via "Link in the project overview"
python3 evidence.py report demo
```

Both MCP collection tools accept `parents` (a list of full SHA-256 receipts from this case) and `via` (a short description). On the CLI repeat `--parent` for additional sources. Every parent gets a solid edge. For separate relationships, pass `related` as a mapping from existing receipt hashes to labels or use `--related "$FIRST_SHA256" "cites"`. These dashed links go from the new record to the referenced one and do not change the discovery path. Discovery metadata is part of the hashed record, so recording the same excerpt along a different path preserves both receipts. Earlier records without a known parent remain independent.

The renderer groups repeated source URLs under a shared citation and draws a dashed link when an excerpt mentions the exact URL of one other saved record. These display links leave the receipts unchanged. They do not establish discovery order, agreement or ownership. The report returns counts for discovery links, other links and unlinked records.

### Verify a classic dossier

An existing dossier from the standalone profile can be checked in read-only mode.

```sh
python3 evidence.py verify-legacy /path/to/cases/example
```

This compares the old `dossier.json` evidence index with files under `evidence/`. It exits with an error for duplicates, changed, absent or unindexed files, or an empty index. It does not change the case or evaluate claims inside it.

### Check a Telegram export locally

In Telegram Desktop choose a JSON export. The full export includes the owner's ID. For a single chat, supply your own numeric ID as the sender.

```sh
python3 telegram_audit.py /path/to/full/result.json
python3 telegram_audit.py /path/to/chat/result.json --sender 123456
```

The scanner skips other senders, service messages and marked forwards. It flags email patterns, international phone numbers, common secret formats, contact cards and location attachments. Results contain category counts and one-based positions in the export. It reads the entire JSON file into memory and does not scan media contents. A match can be a false positive and zero matches can miss disclosures.

The CLI runs entirely locally. With the plugin, Claude receives the tool arguments and summary, including the path and any sender ID you supply. The audit tool keeps message contents and matched values out of its output. Use the CLI for a fully offline check.

## Development

```sh
uv run --locked python -m unittest discover -s tests -v
claude plugin validate . --profile directory --strict
```

Tests use temporary cases, synthetic messages, an HTTP fixture and a real stdio MCP session. The repository includes no provider configuration. Keep credentials, original exports, case data and model logs outside the clone.

Maintained by [@highstat](https://github.com/highstat) · [MIT license](LICENSE)
