# Whole-Mac scope

This file decides what the `mac` scope offers and how to report it. The steps, checks, and deletion rules of `SKILL.md`
apply unless a rule here changes them.

## Survey

```text
python3 scripts/local_data.py survey --scope mac [--min-size SIZE] [--large-min SIZE] [--protect PATH]... \
  --out <temporary folder>/survey.json
python3 scripts/local_data.py merge --survey <survey.json> --self-host <claude|codex> --out <temporary folder>/plan.json
```

- Use `--min-size 100M` unless the user names a size. The survey takes a few minutes, so run it in the background.
- Skip the second verdict: a rule decides each kind below.
- Never run another tool to look for space, such as `xcrun simctl`, `docker`, or a package manager. Even a list command
  of such a tool can clear caches or start a service.

| Kind | Offered when | Kept |
|---|---|---|
| Cargo build output | `target` carries Cargo's `CACHEDIR.TAG`, sits beside `Cargo.toml`, and Git ignores it and tracks nothing in it | `bundle` folders with packaged apps and `cargo-timings`, at any depth |
| Go module cache, npm download cache | the folder exists | npm's `_npx` |
| Rust toolchain | no rustup default or override names it, nor a toolchain file up to nine folders below home, outside `Library` and tool data folders such as `.local` | `stable`, and toolchains with a custom name |
| Older JetBrains IDE caches | a newer version of the same IDE has a cache folder | `LocalHistory`, AI history, settings, and every other subfolder |
| Large folder | never; it is report-only | everything |

## Report

- State what each offered kind costs to get back: a full rebuild, a new download, or a reindex. A
  project outside the searched folders that names a removed toolchain makes rustup install it again.
- List at most 20 large folders by size under their own heading, and say that `du` counts APFS clones more than once,
  so deleting one may free less. Group folders with the same purpose into one row.
- For a large folder, state what its name, dates, and files show, and what the user must confirm. Never call it safe
  because no process uses it: a folder without a process can hold the only copy of a result.
- Never delete a large folder by hand. When the user asks to delete one, first check what it holds, whether a process or
  an open ticket still uses it, and whether its content can be created again, and report that before asking.
- Point to the owning tool for Docker images, simulators, and the Trash, and let the user run it.
