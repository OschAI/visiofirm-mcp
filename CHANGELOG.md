# Changelog

Any 2.0.x of this package works with any 2.0.x of VisioFirm.

## 2.0.0

For VisioFirm 2.0. Tools, commands, options and the configuration written for each agent are unchanged.

### Added

- A warning on stderr, once, when the first two numbers of this package and of the VisioFirm it is
  connected to differ, with what to install. `visiofirm-mcp doctor` says it too.

### Changed

- The version shares its first two numbers with VisioFirm (0.2 becomes 2.0) and comes from the git tag.
- The shared server forgets a client after a day without a request, and no longer lends its own token
  (`serve --http --api-key`) to a web page: a request with an `Origin` has to bring its own.
- `serve --http --no-session` is followed; it was ignored.

### Fixed

- `visiofirm-mcp bundle` works where Python has no pip, as in uv's environments, and the bundle runs on
  every Python from 3.11, not only the one that built it. On an older one it says so.
- Configuration files and messages are read as UTF-8 on Windows too.
- Two first calls made at once open one agent session, so `undo_my_session` covers both.
- An unknown agent, a missing program or an unreadable configuration file gives a message, not a traceback.
- `uninstall vscode` says how to remove the server instead of printing VS Code's version.

## 0.1.2 and before

See the [releases](https://github.com/OschAI/visiofirm-mcp/tags).
