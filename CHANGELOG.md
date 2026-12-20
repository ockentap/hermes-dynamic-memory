# Changelog

## 1.15.6 — 2026-12-20

- **Guide sync never adopts a stranger.** A pre-existing `memories/` guide is
  recorded as plugin-owned only when its bytes equal the shipped guide; a file
  that differs (or a legacy `adopted` record from before this check) is recorded
  as user-owned and is never replaced, only reported when it diverges. The user's
  `archived memories/archived-memories.md` is never synced at all.
- **A replacement needs a successful backup.** `_sync_guides` and the index-header
  migration now check `backup_file()`'s return: if the backup copy could not be
  written the original is left untouched and the home gets a `backup-failed`
  notice; backup stamps no longer reuse an existing slot.
- **The index is recognised by structure, not by any arrow.** `upgrade.is_route_line`
  (also used by `verify_index_preserved`, `migrations._is_entry` and
  `plugin._is_dynmem_index`) requires the route-line shape — optional marker,
  5-20 keyword tokens without sentence punctuation, the arrow, a bare (or
  relative) `.md` target. A prose MEMORY.md that happens to contain an arrow is
  no longer mistaken for a dynmem index.
- **The `!!!` block is bounded in bytes, note included.** `always_read.max_bytes`
  now counts UTF-8 bytes for the header, files and the skipped-file note together,
  and the injected header states that the full text of the marked files is sent to
  the model as part of the first user message.
- **memlook injection is bounded and disclosed.** `CONTEXT_BUDGET = 24000`
  characters, `MAX_ENGRAMS = 6`, `MAX_QUEUE = 24`: over-budget engrams are omitted
  whole and named in a note (never truncated mid-fact) instead of injecting every
  picked file in full. README and `plugin.yaml` now disclose that each walk sends
  the user's question and the visited routing card (up to 6000 chars) to the
  configured `MEMLOOK_BASE_URL` endpoint (`opencode.ai/zen/go/v1` by default) and
  that the injected engram text goes to the main model provider via the host.

## 1.15.5 — 2026-12-15

- **memcheck accepts tiered stores.** Filenames were checked against index lines
  only, so every read that landed on a tier-3 engram (or a header-linked file
  with no index line) was rejected as `unknown_file` — in the token profile that
  was most legitimate reads, leaving ~5% of samples usable. A claim now counts
  as a memory file when the basename is in `MEMORY.md` **or** exists under
  `memories/`; files outside both (skills, docs, code) in `opened`/`rejected`
  are ignored as non-claims instead of discarding the sample; `wrong`/`right`
  still flag an unknown file. Bodies for known engram files are loaded, and
  `hook`/`fact` can resolve against the turn's `used_files`, so t2 no longer
  fails with `hook_without_file` when t1 carried the opened list.
- **`t` written as the conversation turn is read as the verdict tail.** The
  model sometimes emits `t="3"`/`t="14"` where the template says `t="2"`; those
  were counted as unknown kinds and dropped from the verdicts.
- **Schema type for the two nested settings is `dict`, not `bool`.** The plugin
  reads `memcheck.enabled` and `always_read.*` through the settings tree, but
  `plugin.yaml` declared both as bool, so every fresh CLI process logged
  "should be bool (got dict)" on load (~666 times overnight). The prompt text
  now also asks for memory files only, never skills/docs/code.
- **Engrams may quote a route line.** `_router_problem` treated any file
  containing a route-shaped line as a synapse, so an engram documenting the
  format (or `reports.md`) could not be written or patched — blocked as a
  malformed table. Only a file that was a **pure** routing table before the
  write must stay one; a mixed file is content and goes through the engram size
  gate.
- **`memory add` with header-shaped content is refused.** `_looks_like_keywords`
  let any content starting with `#` pass the prose guard, so a header line could
  be appended to MEMORY.md through the sanctioned `memory` tool. It now passes
  only under an approved wholesale rewrite.
- **`dynmem_home.resolve_home` uses Iskra's real getter.** It called
  `iskra_constants.get_hermes_home()`, which does not exist on Iskra (it is
  `get_iskra_home`); resolution only worked because the fork ships a
  `hermes_constants` shim. It now tries `get_iskra_home` first.
- **`always_read._yaml_load` reads `iskra_yaml`.** It only tried `hermes_yaml`,
  which Iskra does not ship, so the standalone-plugin dedupe check silently
  could not parse `config.yaml` and would double-inject if the old
  `memory-always-read` plugin were enabled.
- **The setup question names the right CLI** — `iskra config set` on the fork,
  `hermes config set` upstream.
- **`scripts/memwrite.py` normalise drops a colliding keyword instead of
  restoring it.** When removing a tier-wide repeat left a line under the
  5-keyword floor, the old fallback put the duplicate back, so the collision
  survived. The duplicate is now dropped and the line is topped up from the
  target name and title, as the test always expected.

## 1.15.4 — 2026-12-03

- **Both runtimes resolve again.** 1.15.3 dropped the Hermes path entirely. The
  rename explains why the module is missing on Iskra; it does not remove the
  need to run on upstream Hermes, where `iskra_constants` does not exist. The
  resolver now tries `iskra_constants` then `hermes_constants`, then
  `ISKRA_HOME` then `HERMES_HOME`, and defaults to `~/.iskra` when that
  directory exists, else `~/.hermes`.

## 1.15.3 — 2026-12-03

- **One name: Iskra.** The home resolver no longer falls back to
  `hermes_constants`, `HERMES_HOME` or `~/.hermes`. It reads the Iskra runtime
  (`iskra_constants`), then `ISKRA_HOME`, then `~/.iskra`. The legacy aliases
  existed only as a guess about the fork rename; there is one runtime to target.

## 1.15.2 — 2026-12-03

- **An older `Markers:` line is replaced, not treated as complete.** Some homes
  predate the `!!!` marker and carry `Markers: !! never edit … · ! never prune`.
  The migration used to skip any header with a `Markers:` line, so those homes
  kept a legend that never mentioned `!!!`. It now requires the `!!!` wording,
  replaces the old line in place, and leaves every route entry alone.

## 1.15.1 — 2026-12-03

- **The home resolver now works in the container image.** Every dynmem module
  imported `hermes_constants.get_hermes_home()`; the fork renamed that module to
  `iskra_constants`, and the image ships no shim, so the import failed and the
  fallback read `HERMES_HOME`/`~/.hermes`. In a container that resolved to
  `/opt/data/.hermes` — a directory with no index — so the guards, the path
  header, memcheck state and the upgrade pass all pointed at the wrong home.
  `dynmem_home.resolve_home()` tries `iskra_constants`, then `hermes_constants`,
  then `ISKRA_HOME`, then the legacy `HERMES_HOME`, then `~/.hermes`; the same
  order the runtime itself uses.

## 1.15.0 — 2026-12-03

- **`!!!` now does what the header promises.** The marker is folded into dynmem:
  on the first turn of a session the plugin injects the topic files whose index
  line starts with `!!!`. Settings live under `always_read.*` (`marker`,
  `max_bytes` 24000, `max_files` 12, `header`); the system prompt is never
  touched, subagent sessions are skipped, any error means no injection, and the
  hook stands down while the standalone `memory-always-read` plugin is still
  enabled so nothing is injected twice. Nothing is tagged by default — the cost
  is zero until a line is marked.
- **Existing homes get the marker legend.** Migration
  `index-header-marker-legend` gives any dynmem index that predates the legend
  the same canonical preamble a fresh home gets. Entries and user notes are
  preserved, the old preamble is merged rather than replaced, a backup is
  written under `state/dynmem/backups/`, and the index-preservation check must
  pass. A stock-store or prose `MEMORY.md` is never touched.
- Why this matters: the image seed only reaches a home with no index, so any
  instance created before 2026-12-02 — and every upgraded home — carried
  routable entries but no explanation of the `!!!` marker.

## 1.14.0 — 2026-12-02

- **Installed homes now receive plugin-owned changes without a model rewrite.**
  `plugin/dynmem/upgrade.py` ships the guides under `plugin/dynmem/guides/` into
  `<home>/memories/` only while the installed bytes still match the sha the plugin
  last wrote or adopted; a user-edited file is left untouched and reported. Guide
  updates run from `register()` (so a plugin update reload is enough) and surface
  notices through `pre_llm_call` once per session.
- **Deterministic migrations.** `plugin/dynmem/migrations.py` runs versioned code
  fixes once per home, with `backup_file()` before a rewrite and
  `verify_index_preserved()` available to abort rather than drop an index line.
  A failing migration is reported and retried on the next start.
- **No per-home model edits.** The local model is told what diverged and told to
  leave it alone unless the user asks; it is never the executor of a mechanical
  change. The same rule applies to the guides: a divergence is a decision for that
  home, not something an upgrade may overwrite.

## 1.13.1 — 2026-12-02

- **The refusal messages now match the format they enforce.** The validator has
  rejected comma-delimited keyword lists since 2026-11-08, but every malformed-line,
  verbose-content and write-lock message still demonstrated
  `keyword,keyword,keyword → file.md` and `kw1,kw2,kw3 → file.md`. Those messages
  now use the space-separated form; the literal structural template line stays
  comma-form because the parser anchors on it.
- **The seed template no longer ships dead examples.** `examples/MEMORY.template.md`
  now matches the current header (path line, `!!!` marker legend, no Related-edge
  block, no seven phantom routes). `examples/memories/MEMORY.md`, the guides and
  the `skill/` format docs use space-separated keywords.
- **Related edges are confined to synapses.** The docs still describe the optional
  `## Related memories` block, but now state that an engram must not carry it.

## 1.13.0 — 2026-11-21

- **Cross-line index invariants (plugin).** An index write that would give a file
  a second entry point is refused: a line whose target already has one
  (`DUPLICATE TARGET`), a line for a file already reachable through a synapse
  (`DOUBLE-HOMED`), and a synapse that would make a file its own parent are all
  rejected with the offending line quoted back.
- **`optimize.py` read the wrong database.** It opened `~/.hermes/state.db`
  (the default profile) instead of the profile's own `state.db`, so every gateway
  session looked empty: 443 idle runs, all `nothing new to remember`, watermark
  never advanced. `resolve_state_db(store)` now takes the store's sibling DB;
  `--state-db` overrides.
- **The write gate judged the backlog, not the plan.** `memwrite.py` validated the
  whole shadow store, so 57 pre-existing tier-1 keyword collisions refused every
  write with `shadow validation failed`. It now validates a normalised baseline
  and refuses only defects the plan introduces; `normalise()` keeps the 5-keyword
  floor and the `!!` / `!` marker prefixes (a `GOOD` regex requiring a `[a-z0-9]`
  start used to strip them on the first successful write).
- **Plans are repaired, not discarded.** `repair_plan()` normalises index and
  neuron lines, pads keywords to the 5-20 band while avoiding keywords the index
  already owns, and drops engrams whose file already exists.
- **The optimiser triages on the routing tree.** Candidates now walk two hops and
  carry `file — title (n KB)` for every engram they reach, so update-vs-new is
  decided on what a file covers instead of its name. The prompt says: update the
  engram whose title covers the fact, otherwise add a route line to the existing
  neuron, and only then create one. An update plan cannot mint a top-level index
  line for an engram (DOUBLE-HOMED).
- **New plugin `plugin/memnotify`.** Posts a short chat line per memory
  operation (`🧠 <file> read`, `🧠 Updating <file>`, `🧠 <file> created`,
  `🧠 memories searched`); see `docs/memnotify.md`.

## 1.12.1 — 2026-11-10

- **`parse_index` reads the live keyword format again.** It split keywords on
  commas, which parsed **0 of 123 lines** on a 1.11 store (keywords are
  space-delimited), so every `opened`/`wrong`/`right` claim was rejected as
  `unknown_file` and every `hook` as untraceable. Commas are still accepted on
  read so pre-1.11 stores keep validating. Coverage on the two live stores went
  0% → 99%; a regression test pins the space form and the mixed form.
- **The plugin's own tests are in the default suite.** `pytest.ini` listed only
  `tests/`, so `test_memcheck.py`, `test_billing.py` and `test_operations.py`
  never ran — which is how the comma regression survived. 55 → 105 tests.
- Scrub "research samples" from the memcheck comment: the samples exist to score
  keyword candidates for the optimizer, not to collect data for us.

## 1.12.0 — 2026-11-09

Review fixes for the catalog PR (`NousResearch/hermes-agent#149712`, review by
@teknium1 on 2026-11-08):

- **memcheck is opt-in.** Default OFF; enable it with
  `plugins.entries.dynmem.settings.memcheck.enabled: true` (own config, not an
  env var). `MEMCHECK_DISABLED` stays as a one-process kill switch.
- **`hold_stream=True`** when the transform hook is registered, so the `<mc …>`
  tag cannot stream to the user ahead of the rewrite; falls back to the plain
  registration on Hermes builds without the kwarg.
- **Bounded samples.** `samples.jsonl` rotates at 5 MiB (`samples.jsonl.1` keeps
  one previous window) and the docs say exactly what a record stores, including
  the first 400 characters of the user message.
- Plugin modules import package-relatively (`from . import memcheck_hooks`) with
  a path-based fallback, instead of putting the plugin dir on `sys.path`.
- `scripts/test_hook_cases.py` no longer fails on its own fixtures: the index
  path follows `$HERMES_HOME` and the fixture lines use the space-separated
  keyword format (commas have been rejected since 1.11.0). 0 failures.
- **The one-time shape question actually ships.** `_billing_hook` had been wired
  since 1.11 without its module, so it failed open and asked nothing.
  `billing.py` now asks on the first human turn after install: *fewer requests*
  (flat index, one read per recall, more resident tokens) or *fewer tokens*
  (tiered index, 2-3 reads, far fewer tokens). The answer goes in
  `plugins.entries.dynmem.settings.profile`, the question is asked once, and the
  chosen shape is restated once per session. 6 new tests.

## 1.11.0 — 2026-11-08

- Routers: every neuron is a table of route lines, `keyword keyword → child.md`;
  engrams carry no keywords and no related-links block.
- Keywords are space-delimited (commas removed), Unicode arrow only, 5–20 per
  line, unique inside one table.
- Write path: `scripts/memwrite.py` applies a plan to a shadow store, normalises
  every routing table, validates, backs up and only then writes. No index echo.
- Optimiser: `scripts/optimize.py` + the `memoptimizer` plugin — 15-minute idle
  hook (or a manual trigger file) that summarises new messages into engrams.
  Per-message watermark, IDF candidate prefilter instead of the full index.
- Write enforcement: the dynmem hook validates `write_file`/`patch` into the
  store — routers must be route lines only, targets must exist, keywords unique.
- Engram rules: one subject, 2–6 KB, 7 KB ceiling, split by aspect
  (`docs/engrams.md`); `verify_index --engrams` audits sizes.
- Tools: `split_engram.py`, `split_ranges.py`, `group_children.py`,
  `clean_routes.py`, `memwrite.py`, `optimize.py`, `bench_facts.py`.

## 1.10.0

- Neuron write enforcement and the lookup walk (previous release).