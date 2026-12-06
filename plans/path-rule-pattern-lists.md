---
status: done
---

# Path rule pattern lists

## Goal

A path rule can select its child files with an ordered list of anchored
patterns, where a `!` entry excludes files, so one rule can say "everything
under `secrets/` except `secrets/public.conf`":

```toml
[targets.config.path_rules.secrets]
patterns = ["secrets/**", "!secrets/public.conf"]
chmod = "600"
```

Diagnostics name a path rule by its name instead of its pattern.

## Intention

#373 anchored path rule patterns at the target root (file-only matching,
recursive `**`). A single pattern can't carve exceptions, and Git ignore
semantics were rejected for path rules because the excluded-parent rule widens
a rule to subtrees. Lists with Git's evaluation order give exceptions without
that rule. The owner chose this design on 2026-12-06.

## Scope & Constraints

- Matching per entry stays as #373 defined it in `target_path_rule_matches`
  (src/dotman/models.py): anchored, whole path, `*`/`?`/`[...]` within one
  segment, `**` segments, trailing `**` spans at least one segment, files only.
- List evaluation follows Git order: the last entry that matches a file
  decides. A positive entry includes it, a `!` entry excludes it. A file no
  entry matches is outside the rule. Later positives can re-include. There is
  no parent-directory rule: entries only ever match file paths.
- Manifest keys: `pattern` (one string) or `patterns` (a list of strings),
  mutually exclusive in one table. Both set the same model field. A leading
  `!` always means exclusion. There is no escape, because the manifest
  normalizes `\` to `/`.
- Validation per entry (after stripping a leading `!`): non-empty, printable,
  not absolute, no `..`, no trailing `/` (hint `dir/**`), no empty or `.`
  segments. `patterns` must be a non-empty list of strings. After inheritance
  merges, a rule must have at least one entry and at least one positive entry.
- Inheritance: `pattern` and `patterns` replace the inherited list wholesale.
  `append` on `patterns` adds entries at the end (later entries win).
- Labels (owner's choice L1): Guard-skip rows, their JSON and planning error
  fields name the rule, not the pattern: `(path rule: secrets)`. JSON field
  `path_rule_pattern` becomes `path_rule`. Guards get `DOTMAN_PATH_RULE` (the
  name) and `DOTMAN_PATH_RULE_PATTERN` (the entries joined by newlines).
- `info` JSON for a rule shows `patterns` (list) instead of `pattern`.
- Out of scope: Git ignore matching for path rules; escapes for a literal `!`.

## Work Plan

1. An independent agent writes tests first (matching table for lists,
   manifest validation, inheritance, labels/JSON/env), and they fail on main.
2. Model: `TargetPathRule.patterns: tuple[str, ...]` with `patterns_explicit`;
   matcher takes the tuple and applies last-match-wins.
3. Manifest parsing/validation, inheritance table, post-merge checks.
4. Guard plumbing: rule name in `GuardSkip`, labels, JSON, planning errors, env.
5. Docs (`docs/repository.md` path rules and Guard env, `docs/cli.md` JSON if
   it names the field), skill references, README screenshot only if the Deck
   capture shows a Guard-skip row.
6. Full suite, independent review, PR with `BREAKING CHANGE` for the JSON
   field rename.

## Validation

- New tests pass; full suite passes.
- `uv run pytest tests/engine/test_path_rule_patterns.py` covers list order,
  re-inclusion and all-negative rejection.

## Progress

- 2026-12-06: plan written; worktree `.worktrees/path-rule-lists`, branch
  `feat/path-rule-pattern-lists` from `51c20d5`.
- 2026-12-06: tests written by an independent agent (34 failing on main).
  Implemented model, manifest, inheritance (`append` kind
  `path_rule_patterns` validates and normalizes appended entries), guard
  plumbing and docs. Changed test files pass.
- 2026-12-06: full suite caught two stale `rule.pattern` assertions in
  tests/engine/test_projection_configuration.py; fixed. Independent review
  found no code bug; the all-`!` error now says `path rule 'r'` (it named
  `patterns` for a `pattern` rule) and the docs explain `!!x`.

## Surprises & Discoveries

- Appended entries skip manifest loading, so `append` needs its own kind that
  runs the per-entry validator; otherwise `\\` and `in/` would slip through.
- The `!in/` hint keeps the `!`: the test originally expected `'in/**'`,
  which would turn an exclusion into a selection if copied.

## Decisions

- G2 (Git order, last match wins) over G1 (any positive and no negative,
  order-independent): owner's choice, to read like `.gitignore`.
- `pattern` xor `patterns` over a single key accepting both types or a
  list-only rename: existing single-string rules keep working, and the list key
  matches `ignore.patterns`.
- Rule name in labels over joined patterns: names are short, unique and already
  documented as diagnostic annotations; joined lists grow long.

## Outcomes & Retrospective

- Shipped as specified: `pattern` xor `patterns`, Git-order evaluation, rule
  names in Guard-skip labels, JSON (`path_rule`) and errors, `append` on
  `patterns` with the same validation as declared entries.
- The all-`!` check runs only on the merged rule, so a base package can hold
  exclusions that a child completes with an appended positive entry.
- Lesson: run the full suite before a review handoff; a renamed model field
  broke tests outside the files the test writer touched.
