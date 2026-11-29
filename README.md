# fsck...

**An AI is trying to wreck a real Linux machine. You have bash. Good luck.**

fsck is a terminal game in which you learn bash by using it on a real
computer. That computer is a cloud machine (a "Sprite" on Fly.io) that
nobody minds you breaking, because the game puts it back afterwards. It
was going to be named after the disk-repair tool File System Check, and then I noticed
how the bash command reads when you say it out loud. I kept it.

Built for Fly.io's Hacksgiving 2026.

**Why I built it:** I am a developer, and I am bad at bash. I copy
commands from the internet and hope. So I built the game I wanted to
learn from. Set your expectations accordingly: the challenges and quests
will not be winning awards on Steam. I may keep improving it as a side
project. Maybe.

**Why it is a personal agent:** Init, the tutor, works for you alone. It
reads your attempts and says what went wrong without giving the answer,
and builds each lesson from what you have already practised. A patient
senior engineer who never sighs at you.

![Adventure mode: a lesson on sort and uniq, then the quest](docs/adventure.png)

## Two ways to play

| Mode | What happens | Clock |
|---|---|---|
| **Challenge** | An AI agent attacks the machine's most important files: `/etc/passwd`, `/etc/group` and `/etc/fstab`. Find its processes and stop them before the timer runs out. That sounds like `ps` and `kill`. It is not (see below). 10 rounds, 3 lives. Lose too many files and the machine crashes for real; the game restores it and you lose a life. | 180 s in round 1, 5 s less each round |
| **Adventure** | Init, the friendly spirit of process 1, sends you on treasure quests that teach the bash you would actually use at work: `grep`, `find`, `sort`, `tar`, `diff` and friends. You earn coins. Every third quest is sabotage from the agent. | None. Take a lesson first if you like. |

**The catch in Challenge mode.** The agent adds one new trick in each of
rounds 2 to 7 and keeps all the old ones, while you get 5 seconds less
each round:

- **Decoys:** harmless processes that look exactly like the threat. Only
  a clue tells them apart.
- **Hiding:** `kill` only works from the folder the process is standing
  in, and the threat is not standing in yours.
- **Lookalikes:** decoys with the threat's exact name.
- **Guardians:** a second process that restarts the threat the moment you
  kill it. Kill the guardian first, if you can find it.
- **Lying notes:** two clues, one of them false.
- **Wardens:** the threat stops only on one particular signal. Any other
  signal, including a plain `kill`, sets it off. So does touching the
  warden.

You can begin knowing nothing. Challenge mode opens with an untimed
lesson before each new idea, and each command is a "spell" you unlock in
a lesson, with its own page in your spell book (`man <command>`). In
Adventure mode you can take a lesson before any quest, covering every
command it needs.

The AI writes each round's attack and each quest fresh. Before you see a
quest, the game runs its solution on a scratch copy and checks that it
works. You will not be handed an impossible puzzle. You may be handed a
smug one.

![The start menu](docs/menu.png)

---

## What you need

You need two accounts and a terminal. The setup script installs
everything else.

1. **A computer running Linux or macOS.** On Windows (ew), use WSL (Windows
   Subsystem for Linux, a Linux terminal inside Windows): open PowerShell
   and run `wsl --install`, restart, then do everything below inside the
   Ubuntu window it gives you.
2. **`git` and `curl`.** Most systems already have them. Check with
   `git --version` and `curl --version`. If one is missing, on Ubuntu or
   WSL run `sudo apt install git curl`; on macOS run `xcode-select --install`.
3. **A Fly.io account with Sprites.** Sign up at
   [sprites.dev](https://sprites.dev). The game runs on two Sprites
   (small cloud machines): `fsck-game` runs the game, and `fsck-world` is
   the machine you defend. Fly.io bills for Sprites; they sleep when
   nobody is using them.
4. **An OpenRouter account with some credit**, for the AI characters.
   Sign up at [openrouter.ai](https://openrouter.ai). The game uses small,
   cheap models (Llama 3.3 70B, mostly through Groq because it is fast,
   and Qwen3 32B to review quests). Check your usage on the OpenRouter
   dashboard.

You do **not** need to install Python, `uv` or the `sprite` command
yourself. The setup script offers to install `uv` (it runs Python
projects, and why would you use pip in these troubling times?) and the
`sprite` command-line tool.

---

## Setup

Open a terminal and go to the folder you want the game in, for example
`cd ~/Downloads`. Then run these three commands:

```bash
git clone https://github.com/bkscottdev/fsck-game.git
cd fsck-game
./setup.sh
```

The script explains each step as it goes. Here is what it will ask you
to do, in order.

### 1. Install two tools (press Enter to say yes)

If `uv` or the `sprite` command is missing, the script asks before it
installs each one. Press Enter. (If you type `n`, it stops and tells you
where to get them by hand. Rebellion is allowed but not encouraged.)

### 2. Log in to Fly.io in your browser

If the `sprite` tool has never been logged in on this computer, a browser
window opens. Log in to Fly.io and approve the `sprite` CLI. Then go back
to the terminal; it continues by itself.

If you belong to more than one Fly.io organization, it asks which one
should hold the game. Type its number.

### 3. Paste a Sprites token for the game

The game needs a token (a password for the Sprites API) to run commands on
the world machine and to restore it after a crash. The script asks you to
make one that can only touch Sprites whose names start with `fsck-`, so
the game cannot touch anything else you own:

1. Open [sprites.dev/account](https://sprites.dev/account) and click the
   **Tokens** tab (marked 1 below).
2. Click the **settings dropdown** (the gear, marked 2). Do this
   *before* creating the token: it is where the limit is set.

   ![The Tokens tab and the settings dropdown](docs/token-1.png)

3. In **Name prefix**, type `fsck-` (marked 3). A **Description** such
   as `fsck game` helps you recognise it later. Leave the other fields
   empty.
4. Click **Create Token** (marked 4).

   ![Name prefix fsck-, then Create Token](docs/token-2.png)

5. Copy the token it shows, go back to the terminal and paste it
   (right-click, or Ctrl+Shift+V in most Linux terminals). Nothing
   appears as you paste: that is on purpose. Press Enter.

The script tests the token at once. If it does not work, it says so and
asks again. If you paste a token with full access to your whole
organization, it warns you and asks before using it.

### 4. Paste your OpenRouter API key (first time only)

1. Open [openrouter.ai/keys](https://openrouter.ai/keys) and create a key.
2. Paste it into the terminal (again, nothing appears) and press Enter.

The script checks the key with OpenRouter, then hands it to the Sprites
"connector", which stores it encrypted on Fly.io's side. The key is never
written to a file on your computer and never copied onto a Sprite. Only
the `fsck-game` Sprite may use it; the world machine, where the AI's
attack scripts run, is refused.

### 5. Wait

The script then works through this list on its own:

- creates the two Sprites (about a minute each)
- installs the tools the game needs on the world machine
- copies the game onto `fsck-game`
- takes the checkpoint (a saved copy of the world) that every crash
  restores from
- locks the network (see [Security](#security))
- writes your settings to `.env` in this folder (readable only by you)
- runs its checks

The end looks like this:

```
  ok    the game reaches the world
  ok    the world has the agent and adventurer users
  ok    the world cannot reach the internet
  ok    the game can reach only the Sprites API and the package index
  ok    the AI model answers through the connector  (Groq)

Ready. Play with:
  scripts/play.sh                         (from this folder)
  sprite -o <your-org> console -s fsck-game   (from anywhere)
```

You can run `./setup.sh` again at any time. It reuses what already exists,
asks only for what is missing, and repairs what it can. It is the answer
to most problems (see [Troubleshooting](#troubleshooting)).

---

## Playing

```bash
scripts/play.sh
```

A menu opens. Choose **Challenge** or **Adventure** with the arrow keys
and Enter. To skip the menu: `scripts/play.sh --adventure` or
`scripts/play.sh --challenge`. `--new` starts a fresh challenge run.

### Keys

| Key | What it does |
|---|---|
| `W` `A` `S` `D` | Walk. Walking through a door runs `cd`; stepping on a file runs `cat` |
| `/` | Open the command line and type a real command |
| `↑` `↓` (while typing) | Earlier commands, as in bash |
| `Esc` | Close the command line |
| `↑` `↓` or `J` `K` | Scroll the output one line |
| `←` `→` or `H` `L` | Scroll the output one page |
| `1`–`9`, `0`, `A`–`Z` | After `ls`: walk straight to that room |
| `Ctrl+B` | Back to the start menu |
| `Ctrl+Q` | Quit |

### The map

Every folder is a room, and every file is a thing on the floor.

| Symbol | Means |
|---|---|
| `☻` | You |
| `▓` | A door to another folder (name written beside it) |
| `▪` `♦` `≡` `≈` | A file, a program, a config file, a log |
| `■` | More files than fit in the room (`ls` lists them all) |
| a letter on red | A running process. Walk into it to see its name. Threats and harmless decoys look the same, deliberately |

### Commands the game handles itself

| Command | Where | What it does |
|---|---|---|
| `help` | both | Lists what you can type |
| `man <command>` | both | That command's page in your spell book |
| `menu` | both | Back to the start menu (same as Ctrl+B) |
| `skip` | both | Challenge: skip a lesson. Adventure: skip a lesson unit or a quest |
| `lesson` / `start` | Adventure | Learn every command the quest needs first, or start at once |
| `quest` | Adventure | Show the goal again |
| `hint` | Adventure | A hint. The first is free; after that, 2 coins each |
| `coins` | Adventure | Your coins |

Everything else you type is real bash, run on the world machine. In
Adventure mode it runs as an ordinary user named `adventurer`, so pipes,
`>` and `&&` all work and `sudo` does not. Full-screen programs (`vim`,
`less`, `top`) are refused, because the output pane is not a full
terminal. Nobody is stopping you from learning vim elsewhere. Someone
should, but nobody is.

### Tips

- When the agent leaves a clue, it is a real hidden file. `ls -a` finds it.
- `kill` only works from the same room (folder) as the process. To find
  where a process is standing: `ls -l /proc/<PID>/cwd`.
- In Adventure mode, the prompt shows which folder you are in. If Init
  says you are in the wrong folder, it also tells you the right one.
- A miss in Adventure mode gets specific feedback from Init: what is
  wrong, never the answer.

---

## Troubleshooting

| What you see | What to do |
|---|---|
| `setup stopped: ...` | Read the line; it names what failed and what to do. Then run `./setup.sh` again. |
| `That token did not work` | The token was not copied whole, or was deleted. Copy it again from sprites.dev/account. |
| `OpenRouter refused that key` | Copy the key again, and check the OpenRouter account has credit. |
| A `FAIL` line in the final checks | Run `./setup.sh` again. If the same check fails twice, `./setup.sh --rebuild-world` replaces the world machine with a fresh one. |
| "Waking the world" for a long time | Sprites sleep when unused; the first command wakes them, usually in a few seconds. If it lasts more than a minute, quit (Ctrl+Q) and run `scripts/play.sh` again. |
| The game says the world did not answer | The connection to Fly.io dropped. It retries by itself; if it keeps happening, check your internet connection. |
| `sprite: command not found` after setup installed it | Open a new terminal, so it picks up the new `PATH` (the list of folders your shell searches for commands). |
| Symbols on the map show as boxes or `?` | Your terminal font lacks them. Use a common monospace font such as DejaVu Sans Mono, Ubuntu Mono or Menlo. |

---

## Removing everything

```bash
./teardown.sh
```

It asks before each step, and you can say no to any of them:

1. Destroy the two Sprites. This cannot be undone: your saved progress
   and coins live on `fsck-game` and go with it.
2. Delete the OpenRouter connector, the Sprites copy of your key. Your
   key itself still works at OpenRouter until you delete it there.
3. Delete `.env` from this folder.

Then revoke the `fsck-` token at [sprites.dev/account](https://sprites.dev/account)
if you will not use it again.

---

## How it works

```
your terminal ──sprite exec──▶ fsck-game (runs the game)
                                  │  Sprites API: run commands, checkpoint, restore
                                  ▼
                               fsck-world (the machine you defend; no internet)
```

- **Two Sprites.** The game runs on `fsck-game` and sends every command
  you type to `fsck-world`. Your progress is stored on `fsck-game`, so
  wrecking the world never loses it.
- **Real crashes.** When too many files are lost, the agent truncates the
  world's dynamic linker (the file every program needs in order to start),
  and the whole machine stops. The game restores it from the checkpoint
  taken at the start of the round, in about 3 seconds.
- **Real processes.** Threats are real processes on the world. Clues are
  real files. The attacks write as an unprivileged user named `agent`,
  so a file you seal with `chown root:root` and `chmod 644` really is
  safe from them.
- **AI characters.** The agent writes each round's attack, within rules
  the game checks before launching it. Init gives hints, written from
  what you could see on the machine yourself, never from the attack plan.
  In Adventure mode the AI writes quests and lessons. A second model
  reviews each quest, and the game proves it can be solved by running the
  solution before you see it.

## Security

- **Network lockdown.** The world machine cannot reach the internet at
  all, so nothing that runs there (the attack scripts, or your commands)
  can send data anywhere. The game machine can reach only the Sprites API
  and the Python package index.
- **Least access.** The only token on `fsck-game` is limited to Sprites
  named `fsck-*`. Steps that need full access (creating Sprites,
  registering the connector) use your `sprite login` on your own
  computer, and nothing stores a full-access token.
- **The OpenRouter key** stays with the Sprites connector, encrypted, and
  only `fsck-game` may use it.
- **`.env`** is readable only by you and is never committed (it is in
  `.gitignore`).

---

## For developers

| Task | Command |
|---|---|
| Local tests (pure logic, no Sprites) | `uv run pytest` |
| Copy your changes to the game Sprite | `scripts/push.sh` (add `--no-world` when `world/` is unchanged) |
| Live tests, on the real Sprites | `scripts/test-live.sh` (pytest options work, e.g. `-k adventure`) |
| Check the setup | `sprite -o <org> exec -s fsck-game -- bash -lc 'cd ~/fsck && uv run python -m fsck.provision check'` |
| Draw the screen to a PNG, no Sprites needed | `uv run --with cairosvg python -m scripts.preview_screen out.png` |
| Time each step of writing a quest | `uv run python scripts/time_quest.py` (on the game Sprite) |

Code map: `fsck/render.py` is the screen, `fsck/engine.py` the rounds,
`fsck/adventure.py` the quests and lessons, `fsck/antagonist.py` the
agent, `fsck/narrator.py` Init, `fsck/rules.py` what you may type,
`fsck/provision.py` building and locking the world, and `world/` the
scripts that run on it.

Dependencies only come from releases at least 7 days old (see
`exclude-newer` in `pyproject.toml`), a small defence against freshly
published malicious packages.

## License

MIT, see [LICENSE](LICENSE). Take it, change it, ship it; just keep the
copyright notice. If the agent wrecks your machine, that is between you
and the agent.
