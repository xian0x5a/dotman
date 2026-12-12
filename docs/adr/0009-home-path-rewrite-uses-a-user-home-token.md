# Home path rewrite uses a `__USER_HOME__` token

`dotman rewrite home collapse` writes the active home path as `__USER_HOME__` in the repository, and `expand` replaces that token with `$HOME`. The repository no longer spells home `~`.

A target uses the rewrite only because its app does not expand `~`. A `~/...` value therefore looked like a working path in exactly the files whose app would misread it: copying a raw repository value into the app made a literal `~` directory. `~` also meant two things. A bare `~` is null in YAML, so collapsing the exact home path needed an opt-in `--bare-tilde` flag, and a live file that wrote `~/...` itself was rewritten to an absolute path on every push.

`__USER_HOME__` has no meaning in any config format or shell, so a raw copy shows the placeholder, the exact home path collapses without a flag, and live `~` text passes through both commands. Expand becomes a plain replacement. Collapse refuses input that already holds the token, the one case where the round trip would not restore the input.

Rejected:

- Wrapping the path, as in `home_rewrite(~/x)`. Collapse would have to find where each path ends, which fails for paths with spaces or `)` inside a longer string such as command arguments, and the wrapper still holds a copyable `~/x`.
- `$HOME`, `${HOME}` or `$DOTMAN_HOME`. Shells and many config readers expand them, so a raw copy silently becomes another path, and live files legitimately contain them.
- `{{ HOME }}`. Dotman's own Jinja templates would render it.
- `<USER_HOME>`. XML attribute values cannot hold a raw `<`, and HTML-safe JSON encoders write it as `<`, which expand would miss.
