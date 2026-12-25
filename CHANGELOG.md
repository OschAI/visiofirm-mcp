# Changelog

Any 2.0.x of this package works with any 2.0.x of VisioFirm.

## 2.0.0

For VisioFirm 2.0. Tools, commands, options and the configuration written for each agent are unchanged.

### Added

- A warning on stderr, once, when the first two numbers of this package and of the VisioFirm it is
  connected to differ, with what to install. `visiofirm-mcp doctor` says it too.

### Changed

- The version shares its first two numbers with VisioFirm (0.2 becomes 2.0) and comes from the git tag.
- The shared server checks a client's token with VisioFirm when it connects and answers 401 to a wrong one,
  keeps at most 1,000 sessions for each token, refuses messages over 64 MB, and asks for the token to end a
  session too.
- The shared server no longer lends its own token (`serve --http --api-key`) to a web page: a request with an
  `Origin` has to bring its own. It warns when it lends one on an address others can reach.
- A tool that VisioFirm's own assistant asks a person about first, such as one that changes a project's
  settings, is marked destructive (`destructiveHint`), and not only one that deletes or replaces. With a
  VisioFirm that does not say which those are, the marks are as before.
- `serve --http --no-session` is followed; it was ignored.
- The tools of the admin console are listed only when an administrator switched on **Agents may use admin
  tokens** in VisioFirm's admin console: an administrator's token alone does not bring them.

### Fixed

- `install --dry-run` and `clients --json` show `<API_KEY>` in place of your key, which they printed in full.
- `visiofirm-mcp bundle` works where Python has no pip, as in uv's environments, and the bundle runs on
  every Python from 3.11, not only the one that built it. On an older one it says so.
- A comma before a bracket inside a text, such as `"*.{js,}"`, is kept when a configuration file is edited.
- A tool name that is no address, or JSON nested too deep, gets an error instead of ending the server.
- An answer of VisioFirm that is cut off is said to be that, and that the call may have run, not that VisioFirm
  cannot be reached.
- The shared server's 401 says why, and a client that leaves during its answer puts no traceback in the log.
- Configuration files and messages are read as UTF-8 on Windows too.
- Two first calls made at once open one agent session, so `undo_my_session` covers both.
- An unknown agent, a missing program or an unreadable configuration file gives a message, not a traceback.
- `uninstall vscode` says how to remove the server instead of printing VS Code's version.

## 0.1.2 and before

See the [releases](https://github.com/OschAI/visiofirm-mcp/tags).
