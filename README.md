# Docker Stack Manager

A desktop GUI for managing and updating Linux hosts and Docker Compose stacks over SSH.

![Python](https://img.shields.io/badge/python-3.12+-blue) ![Platform](https://img.shields.io/badge/platform-Windows-lightgrey) ![License](https://img.shields.io/badge/license-MIT-green) [![tests](https://github.com/fozzy1144/DockerStackManager/actions/workflows/tests.yml/badge.svg)](https://github.com/fozzy1144/DockerStackManager/actions/workflows/tests.yml)

---

## Features

- **Multi-host management** — add as many Linux hosts as you need; switch between them with one click, or double-click to connect
- **Device groups** — file hosts under named, collapsible groups and drag hosts and groups into the order you want
- **A look of its own for each host and group** — give a host or a group an icon and a colour; hosts take their group's colour unless they have their own, and the colour also marks a host's lines in a bulk run's log
- **Import from your SSH config** — pulls in the same hosts VS Code Remote-SSH uses, including key paths, so a machine you already reach from the editor is one click from being managed here
- **Secure credentials** — passwords stored in the OS credential manager (Windows Credential Manager); never written to disk in plaintext
- **SSH key support** — connect with a private key file instead of (or alongside) a password
- **Host key verification** — a host's key is remembered the first time you connect, and a later *change* is reported instead of silently accepted
- **OS detection** — identifies the distribution on connect, falling back to `ID_LIKE` so derivatives work too; colour-coded badge per distro
- **Docker stack discovery** — combines what Docker itself reports with a pruned filesystem scan, so it finds both running projects and stacks that have never been started
- **Selective stack updates** — checkboxes let you pick exactly which stacks to pull and recreate
- **System package upgrades** — runs the right package manager (`apt`, `dnf`, `pacman`, `apk`, `zypper`) for the detected OS
- **Works as root or not** — detects passwordless `sudo` and whether your user can reach the Docker socket, and escalates only when it has to
- **Bulk operations** — check for updates or run a full system update across every host at once, several hosts in parallel; a switch on each host decides whether it takes part; each host's output is colour-coded in the activity log, matching a marker on its card
- **Live log output** — stack pulls and package upgrades stream line by line as they happen, and can be saved to a file
- **Compose editor** — edit a stack's compose file in place with YAML highlighting, live checks, an example library, a diff before saving, host-side validation, and an automatic timestamped backup
- **Files and terminal** — a workspace on the connected host, laid out like an editor: a file explorer, tabbed editing with save over SFTP, and real terminals underneath, all on the session you already have
- **Per-stack control** — container list with health and published ports, lifecycle buttons (up, restart, stop, pull, recreate, down), and log following per service
- **Image update checks** — asks each image's registry whether a newer version exists, without downloading layers, and says "unknown" rather than guessing when it cannot tell
- **Rollback** — every update records the image versions it replaced, so a bad pull can be undone
- **Disk housekeeping** — `docker system df` at a glance, with selective pruning of images, containers, build cache, and volumes
- **Fast failure when a host is down** — an unreachable host is reported in seconds with the reason, and the window stays usable while a connection is pending

## Screenshots

Hosts, stacks and live activity in one window, part-way through a fleet-wide update check: each host's lines carry its own colour in the activity log, the same colour as the dot on its card, which pulses while that host is still working. Each stack has **Manage** and an edit (pencil) button; the sidebar shows pending OS updates per host, including a host that could not be reached.

![Main window](docs/Screenshot.png)

The compose editor: YAML highlighting, the documented example library on the left, find and replace, and the checks panel calling out an unpinned tag and a missing restart policy.

![Compose editor](docs/Screenshot-editor.png)

The **Files & terminal** view on a connected host: the explorer on the left, a file open in a tab, and a terminal on the same SSH session below.

![Files and terminal](docs/Screenshot-workspace.png)

> Hosts, addresses and stacks shown above are fictional; the addresses come from the IANA documentation ranges reserved for exactly this purpose.

## Requirements

- Python 3.12+
- A Linux host reachable over SSH

## Installation

```bash
git clone https://github.com/fozzy1144/DockerStackManager.git
cd DockerStackManager
pip install -r requirements.txt
```

Or install it as a package, which also puts a `docker-stack-manager` launcher on
your PATH:

```bash
pip install .
```

## Running

**Windows:** double-click `run.pyw`, or from a terminal:

```bat
run.bat
```

Both start the app without a console window; if it cannot start, the reason is
shown in a dialog. Use `python main.py` when you want the console.

**Any platform:**

```bash
python main.py
```

## Usage

### Importing the hosts you already have

Click **Import…** at the bottom of the sidebar. This reads your OpenSSH config — which is exactly where **VS Code Remote-SSH** gets its host list from, so anything you connect to in the editor shows up here.

Read from `~/.ssh/config`, or from `remote.SSH.configFile` if you have set it in VS Code. `Include` directives are followed, and OpenSSH's rules are honoured: a `Host` line may carry several patterns, and the *first* value obtained for a keyword wins (which is why `Host *` defaults belong at the bottom of the file). `Match` blocks are skipped, because their conditions depend on the connection being attempted.

Each row says what importing it would do:

| | Meaning |
| --- | --- |
| **add** | Not configured here yet — a new host, labelled with its SSH alias. |
| **attach key** | Already configured, but without the `IdentityFile` your SSH config names. |
| **no change** | Already configured, or no `User` in the config to import. |

Nothing is written until you press Import, and passwords are never read from the SSH config — key files are referenced by path, not copied.

Attaching a key does not disable password authentication: both are offered, so a host that only accepts a password keeps working. If a host needs a password for `sudo` as well as a key to log in, set the password in **Edit** — see [Privileges](#privileges).

1. Click **Add host** (or `+` beside *Hosts*) and enter the hostname/IP, port, username, and either a password or an SSH key file.
2. Select the host from the sidebar and click **Connect** — or just double-click the host.
3. Click **Scan stacks** to discover all Docker Compose projects on the host.
4. Check or uncheck stacks, then click **Update *N* stacks** to pull new images and recreate containers.
5. Optionally click **System update** to run a full OS package upgrade.

Or skip straight to **Check for updates** / **Update all hosts** in the sidebar to work across every host at once. The switch on each host card decides whether it takes part — turn one off to leave, say, a production box out of a blanket upgrade. The choice is saved, and the sidebar shows how many hosts are included.

To organise the sidebar, click the folder button beside **Hosts** (or right-click the list) to create a group, then drag hosts onto it. Drag a host between two others to reorder it, onto a group's header to file it there, or to the very top of the list to take it out of its group; drag a group by its header to move it with everything in it. Click a header to collapse or expand the group, and right-click it to edit or delete it — **Edit group** changes its name, icon and colour, and deleting a group keeps its hosts, ungrouped. Hosts in a coloured group wear that colour unless they have been given one of their own. **Move to group** in a host's right-click menu does the same without dragging, and `Esc` abandons a drag. The order of the sidebar is also the order fleet-wide runs work through.

Press `Ctrl+K` (or click the search field) for the command palette: type part of a host, stack or action — `upd med`, `clean` — and press Enter.

Shortcuts: `Ctrl+K` command palette, `Ctrl+N` add host, `Ctrl+I` import, `F5` scan stacks, `Ctrl+L` clear the activity log. Right-click a host to connect, edit, remove, or leave it out of fleet-wide updates. The activity log's **All / Issues / Errors** filter hides routine lines without discarding them; a saved log always contains everything.

The window reopens at its last size and position, on the host you had selected.

### Managing one stack

Each discovered stack has two buttons: **Manage**, and a pencil that opens its compose file.

**Manage** opens a window with the stack's containers — service name, state, health, image, and published ports — plus lifecycle actions and log following:

| Action | Command | Notes |
| --- | --- | --- |
| Up | `up -d` | Creates or updates containers to match the file. |
| Restart | `restart` | Restarts in place; does not re-read the compose file. |
| Stop | `stop` | Containers stay defined and can be started again. |
| Pull | `pull` | Fetches images without touching what is running. |
| Recreate | `up -d --force-recreate` | Rebuilds containers even if nothing changed. |
| Down | `down` | Removes containers and the network. **Named volumes are kept.** |

Logs stream with a tail length, an optional service filter, and follow on or off; **Logs** on a container row jumps straight to that service. **Stop** terminates the remote `logs -f` rather than abandoning it.

**Check images** asks each image's registry whether a newer version exists. Only manifests are fetched — no layers are downloaded — by comparing the digest the registry serves for a tag against the digest the local copy is stored under. `docker buildx imagetools` is preferred because it reports the *index* digest, which is what a multi-architecture image is recorded under locally; `docker manifest inspect` is the fallback.

When it cannot tell, it says **unknown** and why. That is deliberate: a false "up to date" hides a security update, and a false "update available" trains you to ignore the indicator. The honest unknown cases are a registry it cannot reach, an image not present locally, and a multi-arch image on a host without buildx.

**Roll back** restores the image versions recorded before the last update. Every update through this application snapshots each image's ID first — IDs, not tags, because a pull moves the tag and leaves the previous image on disk untagged, identifiable only by ID. Rollback re-tags those IDs and forces a recreate. Rollback points are stored per stack directory and carried across stack rescans, so they outlive both the rescan that follows an update and the session itself.

It refuses, without changing anything, if any recorded image has since been removed from the host: a partial rollback would leave the stack matching neither version. `docker image prune` deletes untagged images, so pruning discards your rollback points — worth knowing before using **Cleanup**.

The **pencil** (or **Edit compose** inside the Manage window) opens the compose editor — see below.

### Editing a compose file

The editor reads the file over SFTP (falling back to `sudo cat` for root-owned files), and on save writes it back through a temp file copied over the original, so the destination keeps its owner and permissions. A timestamped backup is left beside it as `docker-compose.yml.bak.20260725-143000`.

Three things happen before anything is written:

1. **Live checks** as you type — offline, instant. They flag the mistakes that only surface after a restart: an unpinned tag, a missing restart policy, a volume referenced but never declared, two services fighting over one host port, a password sitting in plaintext. Click a finding to jump to the line.
2. **`docker compose config` on the host**, which resolves `.env` interpolation, override files, and anchors exactly as the deploy will. It runs against the real stack directory, so what it validates is what will run.
3. **Diff** shows precisely what will change.

Neither check blocks a save you insist on — each asks first.

**Examples** on the left holds documented service configurations. Pick one to read what it does and what to customise, then insert it at the cursor with the right indentation. The same material is in [docs/compose-reference.md](docs/compose-reference.md), generated from the identical source so the two cannot drift.

Shortcuts: `Ctrl+S` save, `Ctrl+F` find/replace, `F5` validate, `Tab`/`Shift+Tab` indent or outdent the selection, `Ctrl+Z`/`Ctrl+Y` undo and redo.

### What an update actually does

Per selected stack, from the stack's own directory:

```bash
docker compose pull      # if this fails, the stack is left alone
docker compose up -d
```

A failed pull deliberately aborts before `up`, because recreating containers against half-fetched images is how a routine update becomes an outage. Stack statuses are re-scanned when the run finishes.

## Where things are stored

| What | Where |
| --- | --- |
| Passwords and key passphrases | OS credential manager, under the service `DockerStackManager` |
| SSH host aliases and key paths | Read from `~/.ssh/config` on import; never written to |
| Hosts, ports, key paths, each host's group, discovered stacks | `~/.docker_stack_manager/hosts.json` |
| Accepted SSH host keys | `~/.docker_stack_manager/known_hosts` |
| Window size, position, last selected host, the groups' order and which are collapsed | `~/.docker_stack_manager/ui.json` (safe to delete — groups are rebuilt from the hosts, in a default order) |

No credentials are ever written to `hosts.json` or to the project directory. The config file is written atomically — an interrupted save leaves the previous version intact rather than a truncated file — and a single malformed record is skipped at startup instead of stopping the app.

## Supported Linux distributions

| Distro family | Package manager |
| --- | --- |
| Debian, Ubuntu, Mint, Pop!\_OS, Raspbian, Kali, Devuan, elementary | `apt-get` |
| Fedora, RHEL, CentOS, Rocky, AlmaLinux, Oracle, Amazon Linux | `dnf` / `yum` |
| Arch, Manjaro, EndeavourOS, Garuda | `pacman` |
| Alpine | `apk` |
| openSUSE, SLES | `zypper` |

Anything else falls back to its `ID_LIKE` family, and finally to `apt-get`. Unrecognised distros are called out in the log so the guess is visible rather than silent.

## Privileges

System updates need root. The app works this out per host, in order:

1. Logged in as `root` — commands run directly.
2. Passwordless `sudo` available — uses `sudo -n`, and your stored password never goes over the wire.
3. Otherwise — the stored password is fed to `sudo -S` on stdin.

Docker commands follow the same idea: if your user cannot reach the Docker socket (not in the `docker` group), stack operations are escalated automatically.

> **Key-only hosts:** if a host authenticates with an SSH key and has no stored password, there is nothing to give `sudo`. Either configure passwordless `sudo` for that user or log in as `root`. The log says so explicitly rather than hanging on an invisible prompt.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| *"the host appears to be offline"* | No TCP answer within the probe budget. The device is off, asleep, or firewalled. |
| *"refused the connection"* | The host is up but nothing is listening on that port — check `sshd` and the port number. |
| *"Cannot resolve …"* | DNS, or a typo in the hostname. Try the IP address. |
| *"Host key … has changed"* | The server was rebuilt, or the connection is being intercepted. Verify, then remove the stale line from `~/.docker_stack_manager/known_hosts`. |
| *"Authentication failed"* | Wrong password, or a key whose passphrase is not the stored one. |
| System update fails immediately | No route to root — see [Privileges](#privileges). |
| No stacks found | Compose files live outside the scanned roots (`/opt`, `/srv`, `/home`, `/root`, `/docker`, `/stacks`, `/data`). A full-tree scan runs automatically if the first pass finds nothing. |
| Update count looks stale | Counts come from the package lists already on the host; refreshing them needs root. Run a system update to resynchronise. |
| Editor cannot save | The compose file needs root and passwordless `sudo` is not configured — see [Privileges](#privileges). The backup and the write happen together, so a failure changes nothing. |
| Log viewer shows nothing | The stack's logging driver is not `json-file` or `local`; `docker compose logs` cannot read `syslog` or `journald`. |
| Image check says *unknown* | The registry was unreachable, the image is not pulled yet, or it is multi-arch and the host has no `docker buildx`. It never guesses. |
| Rollback refuses | A recorded image is gone from the host — usually because `docker image prune` removed it, since a superseded image is untagged. |
| Import found nothing | VS Code Remote-SSH reads `~/.ssh/config`; if your hosts live elsewhere, point `remote.SSH.configFile` at that file. |

### Files and a terminal on the host

Once connected, the **Stacks | Files & terminal** switch under the header swaps the stack list for a workspace on that host. Nothing logs in again: terminals are extra channels on the SSH session you already have, and files travel over its SFTP channel.

- **Explorer** — starts in your home directory. Click a folder to open it, a file to edit it; type a path into the field above the tree (`~` works) to go elsewhere, or use the arrow to go up. The buttons above create a file or folder, upload from this computer, and refresh. Right-click for **Download**, **Rename**, **Delete**, **Copy path** and **Open terminal here**; `F2` renames and `Delete` deletes the selected item, and the arrow keys walk the tree.
- **Editor** — files open in tabs; a dot marks one with unsaved changes. `Ctrl+S` saves, `Ctrl+F` finds and replaces, `Ctrl+W` closes the tab. A file keeps its line endings, owner and permissions, and a root-owned file is read and written with `sudo` the same way compose files are. Binary files and anything over 2 MB are offered as a download rather than opened. Disconnecting, switching hosts or quitting asks first if anything is unsaved.
- **Terminal** — a full terminal (256 colours, `vim`, `htop`, `nano` and friends work) with scrollback. ``Ctrl+` `` jumps to it from anywhere; **+** opens another in its own tab. Select text to copy it — `Ctrl+C` copies while there is a selection and interrupts otherwise — and paste with `Ctrl+V`, `Shift+Insert` or a right-click. `Shift+PageUp`/`PageDown` scroll back. A tab closes itself when its shell exits.

Creating, renaming and deleting retry with `sudo` when the host refuses for lack of permission. Deleting asks first, cannot be undone, and refuses outright to remove `/` or a top-level system directory.

## Architecture

```text
DockerStackManager/
├── main.py                  # Entry point
├── run.bat                  # Windows launcher (no console window)
├── run.pyw                  # The same, for double-clicking
├── requirements.txt
├── pyproject.toml           # Package metadata and dependency bounds
├── docker-stack-manager.spec  # PyInstaller build for the Windows executable
├── models/
│   ├── host.py              # Host, DockerStack, Container
│   └── groups.py            # Device groups: ordering, moving, renaming
├── core/
│   ├── distro.py            # Per-distro package-manager commands and badge colours
│   ├── credentials.py       # Keyring secrets + atomic/deferred config persistence
│   ├── compose.py           # Compose parsing, linting, diffing (no network)
│   ├── snippets.py          # Documented example configurations
│   ├── ssh_config.py        # OpenSSH config parser + import planning
│   ├── remote_files.py      # Remote paths, directory entries, file kinds (pure)
│   ├── terminal.py          # Terminal emulator: the screen a shell's output paints
│   └── ssh_client.py        # SSH transport: connect, probe, run, stream, transfer, shell, files
├── gui/
│   ├── app.py               # Main window and action coordination
│   ├── theme.py             # Design system: palette, type, widget recipes, window chrome
│   ├── assets/              # App icon and sidebar logo
│   ├── dialogs.py           # Themed confirm/alert dialogs and toasts
│   ├── palette.py           # Ctrl+K command palette and its fuzzy matcher
│   ├── settings.py          # Remembered window state
│   ├── host_list.py         # Sidebar host cards and bulk-update switches, drawn on one canvas
│   ├── host_dialog.py       # Add/Edit host dialog
│   ├── group_dialog.py      # New/Edit group dialog: name, icon and colour
│   ├── look_picker.py       # Icon and colour pickers shared by both dialogs
│   ├── import_dialog.py     # Pick hosts to import from the SSH config
│   ├── log_panel.py         # Batched, thread-safe output log with level filter
│   ├── code_editor.py       # YAML editor widget: gutter, highlighting, find
│   ├── compose_editor.py    # Editor window: examples, checks, diff, save
│   ├── stack_window.py      # Containers, actions, images, rollback, logs
│   ├── maintenance.py       # Disk usage and pruning
│   ├── tab_strip.py         # Editor and terminal tabs, drawn on a canvas
│   ├── workspace.py         # Files & terminal view: explorer, editor tabs, terminals
│   ├── file_tree.py         # Lazily loaded remote file tree, drawn on a canvas
│   └── terminal_view.py     # Terminal widget over an SSH shell channel
├── tools/
│   └── gen_compose_docs.py  # Regenerates docs/compose-reference.md
└── tests/                   # stdlib unittest; no extra dependencies required
```

Run the tests with either runner:

```bash
python -m pytest
python -m unittest discover -s tests -t .
```

They need no host and no network. One module, `tests/test_host_list_widget.py`,
builds the sidebar's host list for real — it is drawn and hit-tested by hand on
a single canvas, so that is the only honest way to test it — in a window parked
off-screen; without a display it is skipped. Three others are guards on
things that drift silently rather than on behaviour:
`tests/test_gen_compose_docs.py` fails if `docs/compose-reference.md` no longer
matches the snippet library, and `tests/test_packaging.py` fails if
`requirements.txt` and `pyproject.toml` disagree or the PyInstaller spec loses a
hidden import it needs.

[GitHub Actions](.github/workflows/tests.yml) runs the suite on Windows against
Python 3.12 and 3.13, re-runs the compose tests with PyYAML *uninstalled* to
keep the degraded path honest, imports every GUI module, and freezes the
executable.

For a coverage report:

```bash
pip install -e ".[dev]"
python -m pytest --cov=core --cov=gui --cov=models --cov-report=term-missing
```

CI enforces a floor so the figure can only go up. Where the gaps are, and why:
`core/` is well covered because none of it needs a display, and `core/compose.py`
and `models/host.py` are effectively complete. The remainder is concentrated in
two places — the parts of `core/ssh_client.py` that only run against a live host,
and widget construction in `gui/`, where — the host list aside — the tests
deliberately cover the pure helpers and the lookup tables that have to agree
with `core/` rather than instantiating windows.

## Building a Windows executable

```bash
pip install -e ".[dev]"
pyinstaller docker-stack-manager.spec
```

The result is a single `dist/DockerStackManager.exe` that needs no Python on the
target machine. Two things in the spec are not automatic: CustomTkinter's themes
have to be collected as data files, and keyring's Windows backend has to be
named as a hidden import because it is found through entry points. CI builds
this on every run and attaches the executable as an artifact.

Four conventions hold the layers apart and are worth preserving:

**Distro knowledge lives only in `core/distro.py`.** `ssh_client` knows how to *run* a command, never *which* command; it is handed a `PackageManager` and executes its strings. Supporting a new distro is a one-line table entry, not a new branch in an `if`/`elif` chain.

**`core/` never imports from `gui/`.** Everything in `core/` is testable without a display, which is why the compose linter, the snippet library, the output pump, and the reachability probe all have real tests.

**Nothing blocks the UI thread.** Every network call runs on a worker thread and returns via `after()`. The one exception is logging: `LogPanel.log` is safe to call from any thread because it only enqueues, and a single timer drains the queue with one batched widget insert per tick — which is what keeps the window responsive while `apt` streams thousands of lines.

**Config writes never block the window.** `save_hosts_async` serialises on the calling thread — so the snapshot cannot tear — and defers only the disk write, coalescing bursts into one. A bulk check finishing on nine hosts at once costs a single write. On shutdown the deferred writer is flushed *first* and the final save then made synchronously, because a deferred write must neither die with the process nor land after — and overwrite — the last save.

**A pending connection must not lock the window.** Connecting deliberately does *not* set the busy flag, and the attempt is tracked by a token so switching hosts mid-connect abandons it. An apparently frozen window while a dead host timed out was a real bug; the reachability probe and this token are the two halves of the fix.

## Documentation

- [docs/compose-reference.md](docs/compose-reference.md) — every example configuration with customization notes, plus the full list of checks the editor runs. Generated from `core/snippets.py`; run `python tools/gen_compose_docs.py` after editing the library.

## License

MIT
