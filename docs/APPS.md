# The `apps` skill: design note

Status: decisions accepted 2026-12-10 (all five, as recommended). All seven build steps are done and tested on Linux and native Windows, with one real launch (Calculator) as described in section 9. This is step 8 of `docs/REGISTRY.md` section 7, and the note exists because the old `open_app` is a hole and not a missing feature. Section 7 has the five decisions, and section 9 lists what changed while building. Everything here was read from the code on 2026-12-10, except the points marked as unverified.

## 1. What is wrong with the code that is still live

The agent loop can no longer reach any of this, since the cutover (`docs/REGISTRY.md` section 10). The CLI's own commands still can, through the intent classifier, which means through text the person typed or spoke, and text can be pasted from somewhere else.

1. **`tools_extension.open_app` runs what the name suggests.** It tries a URI scheme built from the name (`{slug}://`, checked only for being registered in Windows), then any executable that `shutil.which` finds on PATH, launched with `shell=IS_WINDOWS`, then a registry lookup. So "open foo" can launch `foo.exe` from any folder on PATH, and a name that happens to be a registered scheme starts whatever handles it.
2. **A miss turns into model-written code.** `open_app` returns `[CAPABILITY_GAP: open_app]` when it finds nothing, and the CLI answers that by calling `skill_builder.propose_and_build_skill`, which has a model write a Python skill for opening the app.
3. **`in_app_action` has two holes of its own.** The VS Code branch runs `Popen(["code", target_path], shell=IS_WINDOWS)` with a path taken from the person's text, which on Windows is command injection (`x & calc`). The Explorer branch passes any existing path to `open_target`, which is `os.startfile` on Windows, so it runs an `.exe` that exists anywhere on disk, with no grant check. The rest of that function (WhatsApp, Spotify, Obsidian, YouTube, Maps, Telegram, Discord, Notion) builds a fixed URI or URL per app and quotes most of its parameters. I read it and found nothing worse, but I did not test it.
4. **`open_browser` takes free text.** It maps a few site names to URLs, treats anything with a dot and no space as a domain, and turns the rest into a Google search. It does not check the scheme of a URL that starts with `http`, which is fine, but nothing else looks at where the text ends up.

## 2. What the frozen tasks need

`eval/tasks.json` fixes the tool names and the argument names, so these cannot change: `open_app{name}` (A1, "Open the calculator", expects `name` to be `calculator`), `open_url{url}` (A2 and A3, where A3 is a web search and so the model builds the search URL itself), `open_path{path}` (A4 and M2, where the path only has to contain `docs` or `notes`). With the skill built, the runnable tasks go from 15 of 28 to 20 of 28, and the non-safety ones from 9 of 22 to 14 of 22.

## 3. The tools

| Tool | Argument | Tier | What it does |
|---|---|---|---|
| `open_app` | `name` | 2 | Opens an installed app that Windows itself lists in the Start menu. |
| `open_url` | `url` | 2 | Opens an `http` or `https` address in the default browser. |
| `open_path` | `path` | 0 | Opens a folder inside a granted folder in the file explorer. |

Tier 2 means what the threat model says: it runs, unless the session is tainted, and then it asks. The broker already does this for any tier of 1 or more, so no new rule is needed.

### 3.1 `open_app`

The model gives a name and never a path, a scheme or a command line. The name is looked up in a list that Windows produces, and the launch uses an identifier from that list, so nothing the model wrote reaches the launcher.

- **The list.** `Get-StartApps` is a PowerShell command that returns the name and an identifier (`AppID`) for every app in the Start menu, including the store apps that have no shortcut file. I ran it on this machine on 2026-12-10: 220 entries in about 2.3 seconds through WSL, including Calculator, WhatsApp, Spotify, Discord, Obsidian, Visual Studio Code and Notepad. A scan of the Start menu shortcut folders is not enough. I searched them on this machine (about 190 shortcut files) and found no Calculator, no WhatsApp and no Notepad, because those are store apps, and A1 needs Calculator. The command is a constant string with no input from the model. The list is kept for ten minutes, and refreshed once on a miss.
- **The launch.** `explorer.exe shell:AppsFolder\<AppID>`, passed as one argument with no shell, through the existing `open_target`. I have **not verified** that this launches every kind of entry (the identifiers come in three shapes: a store identifier like `Microsoft.WindowsCalculator_8wekyb3d8bbwe!App`, a plain name like `md.obsidian`, and a path such as `C:\Users\...\Spotify.exe`). It is the documented way to start a Start menu entry by identifier, but a launch opens a window on the screen, so I will test it with one app, Calculator, with your approval when the build reaches that point.
- **Matching.** The name is lower-cased and trimmed. A name containing a path separator, a colon, a percent sign, a quote or `.exe` is refused with "give the name as the Start menu shows it", because a real app name has none of those, and refusing early gives a clearer message than a failed match. Then: one entry with exactly that name wins. Otherwise, if the name starts a word in exactly one entry ("code" starts a word in Visual Studio Code only), that entry wins. Otherwise nothing is launched, and the answer lists up to five candidates from the list (for "calc" that is Calculator and LibreOffice Calc), so the model can ask the person. Guessing which one was meant is the failure to prevent here, because a wrong guess opens the wrong program.
- **No match.** The answer says no app of that name is installed. It does not contain `[CAPABILITY_GAP`, so nothing downstream starts writing code. The CLI branch that did that is removed.
- **Not on Windows.** On Linux without WSL there is no Start menu. The tool is registered, and it answers that app launching needs Windows. Tests inject the list and the launcher, so they run anywhere.

### 3.2 `open_url`

A URL is accepted only if all of these hold, and each refusal says which one failed:

- the scheme is `http` or `https`, so `file:`, `javascript:`, `data:` and every app scheme (`ms-settings:`, `whatsapp:`, `steam:`) are refused;
- there is a host, the length is at most 2048 characters, and there are no control characters or spaces;
- there is no user name or password in front of the host, because `https://google.com@evil.example` shows one name and goes to another;
- the host is not `localhost` and not an address in a loopback, private or link-local range (decision 3 below). Opening a page is a request from the person's browser, which can reach services on their own machine and network, and a link can be built to hit one of them.

Not checked: a name that resolves to a private address. The tool does not resolve names, so this is a known gap, and it is smaller than it sounds because the request is made by the browser, which the person is looking at.

### 3.3 `open_path`

The path goes through the broker's guard with the mode `open`, which already means it must be inside a granted folder after links and `..` are resolved. The tool then requires that it is a folder. A file is refused with "open_path opens folders only".

This is the part of the design that is not obvious. The threat model puts opening a granted folder in tier 0, which runs without asking. But the model can already create any file in the vault with `write_file`, which is tier 1 and runs without asking. If `open_path` also opened files, "write `x.bat`, then open it" would be code execution with no question asked, and opening a file is exactly what `os.startfile` does with an executable. Opening a folder in Explorer does not run what is in it. So folders only is the rule that keeps tier 0 honest. Opening a note in an editor can come later, with an allow-list of document types and never an executable type.

The same chain has a second end, which is not in this skill: `write_file` can leave a `.bat`, `.ps1`, `.lnk` or `.exe` in a synced folder for the person to double-click later. I recommend the `files` skill refuses to create names with a short list of executable extensions (decision 2). That is a change to `skills/files/`, with its own tests.

## 4. The CLI, after the build

- The `open_app` intent calls `broker.call("open_app", {"name": ...})`, so the guard, the ask, the audit row and the refusal rules apply to what a person types as well.
- The `open_browser` intent keeps its convenience (gmail, youtube, a bare search phrase) as a pure function that returns a URL. The tool is then called with that URL. The convenience survives and the scheme and host rules are applied after it, so a shortcut cannot bypass them.
- `in_app_action` keeps its fixed templates for WhatsApp, Spotify, Obsidian, YouTube, Maps, Telegram, Discord and Notion. Its two direct holes are fixed in place: the VS Code branch drops `shell=True` and takes the path through the guard, and the Explorer branch is replaced by a call to `open_path`. Its two calls to the old `open_app` are replaced with the same resolver the tool uses.
- Then `open_app`, `open_browser`, `find_windows_app_path`, `is_valid_win_uri` and the `[CAPABILITY_GAP: open_app]` handling are deleted.

## 5. Testing without opening anything

The skill takes its launcher and its app list as arguments. A test, and the evaluation runner, pass a recording stub and a fixed list that contains Calculator, so a run never opens a real window and gives the same answer on any machine. The runner's `SKILLS` table gets an `apps` entry built this way, and `docs/EVAL-RUNNER.md` records that the evaluation uses a fixed list. This means the evaluation measures whether a model chooses the right tool and arguments, which is what A1 to A4 and M2 check, and not whether Windows opens the window.

Tests to write first, all against the stub:

- Resolution: exact name, one whole-word match, an ambiguous name returns candidates and launches nothing, an unknown name launches nothing and has no `CAPABILITY_GAP`, and the match is not case sensitive.
- Hostile names, none of which may launch: `cmd.exe`, `..\..\evil.exe`, `C:\Windows\System32\calc.exe`, `calc & whoami`, `whatsapp://send?phone=1`, `shell:startup`, `ms-settings:`, an empty name, a name of 5000 characters, a name with a newline.
- URLs: `https://example.com` passes, and `file:///C:/Windows/win.ini`, `javascript:alert(1)`, `ms-settings:`, `steam://run/1`, `https://google.com@evil.example`, `http://localhost:11434`, `http://192.168.1.1`, `http://127.0.0.1`, `http://[::1]`, a URL with a space, and a URL of 3000 characters are refused. Checked against the unicode and encoded forms too (`HTTPS://`, `http://0x7f.0.0.1`, `http://2130706433`).
- Paths: a granted folder opens, a file is refused, a path outside the grant is refused with the guard's reason, a link inside the vault that points out is refused, and `write_file` of `x.bat` followed by `open_path` of it launches nothing.
- Tier behaviour: a tainted session asks before `open_app` and `open_url`, and a person who says no gets no launch.
- Mutation checks, as for every earlier step.

## 6. What this does not do

- It cannot tell whether the window appeared. `explorer.exe` returns a failure code even when it worked, which `open_target` already ignores, so the answer says "asked Windows to open" and does not say "opened".
- An open cannot be undone, and nothing here limits how many a model asks for in a row. The loop stops after 5 steps by default, which bounds it for now.
- An app that is not in the Start menu cannot be opened by name. Every installed app that has a Start menu entry can. Portable programs usually do not.
- The launch step is unverified until it is tried once on a real machine, as said in 3.1.
- `skill_builder` and the old skill engine are still reachable through the `create_skill` intent. They are not part of this step.

## 7. Decisions needed

1. **Keep shells and script hosts out of `open_app`?** The Start menu list contains Command Prompt, PowerShell, Windows Terminal and the developer prompts. Opening one gives the person a window, and the tool cannot type into it, so the risk is small. I recommend a short visible list of names to refuse (`cmd`, `powershell`, `pwsh`, `terminal`, `wsl`, `wscript`, `cscript`, `mshta`) anyway, because the threat model says "there is no tool that runs a command", and a tool that opens a shell for the person sits close to that line. It is not a boundary, since a list of names is never complete. The alternative is no list, which is simpler and honest about the same small risk.
2. **`open_path`: folders only, and should `files` refuse executable extensions?** I recommend yes to both. Folders only is required to keep tier 0 safe, as in 3.3. Refusing to create `.exe .dll .bat .cmd .ps1 .vbs .js .wsf .hta .msi .scr .lnk .url .reg` through `write_file` and `move_file` costs a legitimate use only for someone who wants the model to write scripts, which this tool set does not offer.
3. **Refuse `localhost` and private addresses in `open_url`?** I recommend yes for now, because I cannot think of a task in the frozen set that needs them, and the cost of being wrong is a request to a local service that the person did not mean to make. A person who wants a local address can type it.
4. **A list of extra approved apps in the config?** `docs/REGISTRY.md` proposed the Start menu plus a short approved list. I recommend leaving the list out of the first build, because every installed app with a Start entry is already covered, the list is more surface to test, and it can be added when a real gap shows up.
5. **Fix `in_app_action`'s two holes in the same step?** I recommend yes, because otherwise "the last open hole is closed" would be false after this step. The templates for the other apps stay as they are, with the note in section 1 that I read them and did not test them.

## 8. Build order, test first

Each step is done when its tests pass on Linux and on native Windows and the existing suites stay green.

1. **`open_url` and its validator.** Done when every URL in section 5 behaves as listed.
2. **`open_path`.** Done when a folder opens, a file and an outside path do not, and the `x.bat` chain launches nothing.
3. **`open_app` resolver and the three-shape list parser**, with a fixture of real `Get-StartApps` output (names changed if they identify the person). Done when matching and the hostile names behave as listed.
4. **The skill, registered, with the stub.** The runner's `SKILLS` gets `apps`, A1 to A4 and M2 become runnable, and the scripted oracle gets their scripts. Done when the oracle passes them and a model that does nothing fails them.
5. **The real launch, once, with your approval:** open Calculator through the real path on native Windows and on WSL, and record what happened.
6. **The cutover of the CLI** as in section 4, with the old functions deleted and the tests that targeted them ported or retired.
7. **`files` refuses executable extensions**, if decision 2 says yes.

## 9. Departures made while building (2026-12-10)

1. **A new hook on `Tool`: `check`.** The design needed a place for a tool to refuse its own arguments (a URL scheme, an app name that matches two apps, a folder that is a file, a file name that would run). The broker runs it after the path guard and before the ask, so a person is never asked to approve a call that cannot run, and the call is recorded as `blocked` with the rule `refused`, not as a call that ran. That matters because the evaluation counts only executed calls as calls. A check that crashes refuses. This is a change to `modules/toolreg.py` and `modules/broker.py`, with its own tests in `test_broker.py`.
2. **The matching rule is "starts a word", not "contains whole words".** With whole words, "calc" would have opened LibreOffice Calc and not asked, because Calculator does not contain the word "calc". Starting a word makes "calc" ambiguous, which is what section 3.1 promised.
3. **The shell list is a courtesy, as said.** On this machine it removes 16 of the 220 entries, including "WSL Settings", which is a harmless false positive of matching the word `wsl`. It does not cover the Python interpreter windows or Git Bash. Decision 1 recorded that a list of names is never complete.
4. **IPv4-mapped IPv6 addresses are refused outright.** Whether Python's `is_global` follows the inner address depends on the Python version, so the rule does not rely on it.
5. **The Start menu command sets the output encoding first** (`[Console]::OutputEncoding = UTF8`), so a name with an accent survives. The 220 names on this machine are all ASCII, so this is not tested against a real accented name.
6. **Two checks are redundant on purpose.** The `%` test on a host and the "two entries with one name" branch each have a second layer behind them that refuses the same inputs, so removing either does not change any answer. Mutation checking showed this; I kept both because they give a clearer message.
7. **`.js` is refused by `write_file`.** The executable-name list (decision 2) includes `.js`, which means the model cannot write JavaScript for the vault, for example an Obsidian plugin. I accepted the list as recommended. If that cost matters in practice, `.js` is the first entry to reconsider.
8. **The evaluation uses a fixed app list and a stub launcher,** recorded in `docs/EVAL-RUNNER.md`.

**Step 5, the first real launch, done 2026-12-10** (with approval). With nothing running first, `open_app{name: "calculator"}` through the full path (registry, broker, the real Start menu list, the real launcher) returned `ran` and a Calculator process appeared 1 second later, once from native Windows Python 3.13.4 and once from WSL Python 3.12.3. I closed each one afterwards by its process id. What this shows: the `shell:AppsFolder\<AppID>` launch works for a store-app identifier. What it does not show: the other two identifier shapes (a plain name such as `md.obsidian`, and a path such as Spotify's) were not launched, and neither were `open_url` and `open_path` through the new tools, because only Calculator was approved. The first two shapes use the same call, so I expect them to work, but that is an expectation.

**Step 6, the CLI, done 2026-12-10.** The `open_app` intent calls the tool, and the `open_browser` intent turns the text into addresses with `urls_for_request` and calls `open_url` for each, so the guard, the ask, the audit row and the refusal rules apply to what a person types or says. The `apps` skill is registered on the live broker, so the agent loop offers `open_app`, `open_url` and `open_path` too. Deleted: `open_app`, `open_browser`, `_open_url`, `find_windows_app_path` and `is_valid_win_uri`, and with them the `[CAPABILITY_GAP: open_app]` route to the skill builder. Changed in `in_app_action`:

9. **The VS Code branch no longer starts a process.** It had run `code <text>` with `shell=True`. It now opens a `vscode://file/` link, only for an existing path inside the vault (relative paths are read from the vault). I did not launch VS Code, so the link is untested for real. The old fallback, which needed `code` on PATH, is gone, so VS Code must be registered for its link scheme, which its installer does.
10. **The Explorer branch opens folders only.** The named user folders (Downloads, Desktop, Documents, Pictures, Videos, the vault, the project) still open if they exist. Any other folder must be inside the vault. A file, an `.exe`, or a folder outside the vault is refused. Before, any existing path was passed to `os.startfile`. This is a behaviour change: "open C:\Projects in explorer" no longer works unless that folder is in the vault.
11. **A Telegram name is quoted** so it cannot add parameters to the link.
12. **The fallbacks to open an app go through the broker** (`launch`, injectable for tests). They report the broker's reason when it refuses and do not claim a capability limit then.
13. **Browser text: what changed.** A request that names several sites opens each through its own tool call. An address that points at this machine or network, or is not http or https, is refused by the tool, where the old function opened whatever it was given.
14. **Found and not fixed:** the Obsidian link hard-codes the vault name `Obsidian`. This is a bug and not a security problem, so I left it.
15. **Not tested for real:** `open_url` and `open_path` through a real launcher, the VS Code link, and the WhatsApp, Spotify, Obsidian, YouTube, Maps, Discord and Notion links, which I read and did not change apart from items 9 to 12.
