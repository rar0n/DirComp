# New projects: how we work, and git

Written 2026-12-05 for Claude, at the start of a new project with Ragnar
(GitHub: `rar0n`, author tag "raron"). Companion docs:
`New-project-GUI-conventions.md` and `Qt-perf-and-pitfalls-notes.md`.

## 1. How we work

- **Discuss before coding.** New features start as a feasibility discussion:
  Claude reads the relevant source, then asks the open questions (edge cases,
  narrow-window behavior, what's saved, defaults). Code comes when Ragnar says
  so. When he says "don't write anything yet", only ask and comment.
- **Batches.** He sends several requests at once. Do them all on one branch,
  then report per item what changed and what to test.
- **Read the real source first**, every session; memory and notes may be out
  of date. Never guess a function's behavior from its name.
- **Root causes, not symptom patches.** When something misbehaves, find why
  and say why. If a fix only moves a problem (a crash shows up somewhere else),
  say so.
- **His bug reports are precise observations** ("one side switches before the
  other", "lags one toggle behind"). Take them literally and reproduce them
  headless where possible.
- **Say when something is only a safety net.** If a change also covers a case
  that the normal path already handles (e.g. making settings tables ignore the
  wheel although they already show all their rows), say so in the report and
  in the code comment, and say why the normal path covers it. Otherwise it
  reads as if the normal path were broken, which raises doubt.
- **Ask when it's genuinely unclear**, and offer suggestions when asked for
  them (naming, layout options), but don't push extras he didn't ask for.
- **Don't push merging.** Never offer or prompt to merge a branch into `main`
  after a change. He asks for the merge when he's tested and ready.
- Keep `docs/` current: `File-structure.txt` (every file, one line each),
  `Roadmap.txt` (decided plans and their status), the pitfalls notes. For a
  design-only session, write a short handoff doc so the next session doesn't
  re-ask decided questions.
- Answer in plain words, short. Give **exact commands** whenever he has to run
  git or the app; he has used git little.

## 2. One-time setup on his PC (HTTPS, through `gh`)

He connects over HTTPS with the GitHub CLI doing the login; no SSH keys.

```bash
sudo apt install gh            # once
gh auth login                  # GitHub.com -> HTTPS -> "Login with a web browser"
gh auth setup-git              # lets plain git push/pull use that login
git config --global user.name  "raron"
git config --global user.email "<id>+rar0n@users.noreply.github.com"
```
The noreply address is under GitHub -> Settings -> Emails ("Keep my email
address private"). GitHub refuses pushes that would publish a private email,
which is why that address is used.

The Claude GitHub App is installed on his account with access to **all**
repositories, so a new repo needs no extra step before Claude can attach it.

## 3. Starting a new repo (Python project)

In the project folder:
```bash
git init -b main
# create .gitignore (below) first, so venv etc. never get committed
git add .
git commit -m "Initial commit"
gh repo create rar0n/<RepoName> --public --source=. --push
```
(`--private` instead of `--public` if wanted. `--source=. --push` creates the
GitHub repo, links it as `origin` and pushes `main`, all in one go.)

`.gitignore` for a Python/PySide6 project:
```
venv/
.venv/
__pycache__/
*.pyc
build/
dist/
*.egg-info/
# per-user files the program writes:
<app>_settings.json
Cache/
```
The user's settings file is ignored; a tracked `default_settings.json` holds the
shipped defaults instead (see the GUI conventions doc). Also add a `docs/`
folder, `requirements.txt` and a `run_<app>.sh` launcher.

## 4. Branches

- Claude never commits to `main` directly. Each batch gets its own branch off
  `main` with a descriptive name: `feature/sync-dialog-summary-table`,
  `fix/black-folder-backgrounds`, `docs/new-project-guides`.
- Claude pushes the branch, then tells Ragnar the branch name and what to test.
- When he says "merge", Claude fast-forwards (or merges) it into `main` and
  pushes `main`. No pull requests are needed for this workflow.

## 5. Ragnar's everyday commands

Run these in the project folder. This is the whole set he needs; everything
else in git can wait.

**See where you are**
```bash
git status                 # current branch, changed files, ahead/behind
git branch -a              # local branches, and remotes/origin/... ones
git log --oneline -5       # last 5 commits
```

**Test a branch Claude just pushed**
```bash
git fetch                  # download news from GitHub; changes no files
git switch <branch-name>   # change your files to that branch
./run_<app>.sh             # test
```
After Claude pushes more fixes to the same branch:
```bash
git pull                   # = fetch + bring this branch up to date
```

**Back to main (after Claude merged)**
```bash
git switch main
git pull
```

**You changed code yourself and want it on GitHub**
```bash
git switch -c fix/my-change       # new branch from where you are (-c = create)
git add -A                        # stage every change (or name files)
git commit -m "What I changed"
git push -u origin fix/my-change  # first push of a new branch; later just: git push
```
Then tell Claude the branch name. Before editing on a branch Claude also works
on, run `git pull` first, and tell Claude afterwards, so neither overwrites the
other.

**Git refuses to switch: "Your local changes would be overwritten"**
```bash
git stash          # put your edits aside
git switch <branch>
git stash pop      # bring them back (later, on the branch you want them on)
```
Or throw away an edit to one file: `git restore <file>`.

**Tidy up old branches (optional)**
```bash
git branch -d <branch>     # delete a local branch that's already merged
git fetch --prune          # forget remote branches deleted on GitHub
```

### Same thing, different spellings
Git has several commands for one job. Use the left column; recognize the right.

| Use this | Older or alternative spelling | What it does |
|---|---|---|
| `git switch <branch>` | `git checkout <branch>` | change to a branch |
| `git switch -c <new>` | `git checkout -b <new>` | create a branch and change to it |
| `git restore <file>` | `git checkout -- <file>` | undo uncommitted edits to a file |
| `git pull` | `git fetch` + `git merge origin/<branch>` | update the current branch from GitHub |
| `git fetch` | `git fetch origin`, `git remote update` | download news, change no files |

`checkout` does both switching and restoring, which is why it feels obtuse;
`switch` and `restore` split it in two.

### The odd ones you may meet
- `git fetch origin pull/1/head:pr-1` copies GitHub pull request #1 into a new
  local branch `pr-1`. Only needed for pull requests, which this workflow
  doesn't use. If one ever comes up, `gh pr checkout 1` does the same more
  simply.
- `git push -u origin <branch>`: `-u` ties the local branch to the GitHub one,
  so later plain `git push` / `git pull` know where to go.
- `git reset --hard ...` and `git push --force` throw work away. Don't use them
  unless Claude explains why, for that exact case.

## 6. Claude's side (in the cloud session)

- Attach the repo with `add_repo` (owner `rar0n`, access `push`), then
  `git clone --depth 1 https://github.com/rar0n/<repo> /home/claude/<repo>`
  with a long timeout (up to 10 min), then `register_repo_root`.
- `git switch -c <branch>` off `main`, commit with the session's attribution
  lines, push with
  `git -c push.negotiate=true push -u origin <branch>` (a shallow clone
  otherwise may re-upload everything and get rejected).
- If Ragnar pushed in between: `git fetch --depth=50 origin <branch>` and
  rebase only your own commits onto it, rather than a plain pull in a shallow
  clone.
- Headless tests: `pip install --break-system-packages PySide6-Essentials`,
  scripts kept outside the repo folder, run with
  `QT_QPA_PLATFORM=offscreen python3 -I script.py`.
- Bump `APP_VERSION` (`YYYY.MM.DD.N`) in each pushed batch, and update
  `docs/File-structure.txt` when files are added, split or renamed.
- At the end, report: branch name, the exact test commands (section 5), and per
  request what changed and what was only tested headless.
