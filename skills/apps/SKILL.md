# apps

Open an installed app, a web address, or a folder. Nothing here runs a command.

| Tool | Tier | What it does |
|---|---|---|
| `open_app` | 2 | Open an app by the name the Windows Start menu shows |
| `open_url` | 2 | Open an `http` or `https` address in the default browser |
| `open_path` | 0 | Open a folder inside a granted folder in the file explorer |

Requires: Windows (or WSL with Windows PowerShell) for `open_app`.

Risk: see `docs/APPS.md`. The model gives a name, an address or a folder, and never a command, a scheme or
an executable path. An app is found in the list Windows reports and launched by that list's identifier.
An address with another scheme, a hidden host, or a target on this machine or network is refused. A file is
never opened, because opening one runs it and `write_file` can create one. A tier 2 tool asks first once the
session has read content from outside the user's own typing.

The answer says the open was requested, not that it happened: the desktop does not report whether a window
appeared.
