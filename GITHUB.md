# Building bacpro.exe with GitHub (no Python on your laptop)

This is the route to take on a locked-down work laptop. GitHub's free Windows runners do
the build; your machine only ever downloads a finished `.exe`.

**What you need:** a GitHub account and a web browser. Nothing else. No Python, no Visual
Studio, no admin rights.

**What you get:** `bacpro.exe` (portable, ~17 MB, double-click and run) and optionally
`bacpro-setup.exe` (a proper installer with Start Menu and desktop shortcuts).

**How long it takes:** about 4 minutes per build, once you've done the one-time setup.

---

## Step 1 — Get the source onto GitHub

You have two options. Use whichever suits you; they end up in the same place.

### Option A — Upload through the browser (no Git installed)

1. Go to <https://github.com/new>.
2. **Repository name:** `bacpro`. **Visibility:** Private is fine (see the note on minutes
   at the end). Do **not** tick "Add a README file" — you already have one.
3. Click **Create repository**.
4. On the empty-repo page click **uploading an existing file**.
5. Unzip `bacpro-source.zip` on your desktop, then drag **the contents** of the unzipped
   folder into the browser window — not the folder itself. You should see `server.py`,
   `run.py`, `static`, `bacnet`, `modbus`, `installer` and the rest at the top level.
6. In the commit box type `bacpro 1.0` and click **Commit changes**.

> **The one thing that trips people up:** GitHub's drag-and-drop does not always take
> folders with it. If `static/` or `bacnet/` is missing after the upload, the build will
> fail at the test step. The reliable fix is Option B, or use **Add file → Upload files**
> once per folder.

### Option B — Push with Git (recommended, handles folders correctly)

If Git is installed on any machine you can use:

```bash
cd path/to/bacpro
git init
git add .
git commit -m "bacpro 1.0"
git branch -M main
git remote add origin https://github.com/<your-username>/bacpro.git
git push -u origin main
```

The included `.gitignore` keeps the 17 MB binary, `__pycache__`, logs and screenshots out
of the repository, so the push is about 1.5 MB.

> **If you are on a corporate network** that inspects TLS, `git push` may fail with an SSL
> certificate error. Either use Option A, or ask IT for the proxy CA bundle and set
> `git config --global http.sslCAInfo <path-to-bundle>`.

---

## Step 2 — Check the workflow is there

In your repository, click the **Actions** tab. You should see **Windows - test, build and smoke test**
in the left-hand list.

If the tab is empty or says workflows are disabled:

* Make sure the file exists at exactly `.github/workflows/build-windows.yml`. The leading
  dot matters, and so does the folder name. GitHub ignores a workflow anywhere else.
* If you uploaded through the browser, a folder beginning with a dot is easy to lose.
  Use **Add file → Create new file**, type `.github/workflows/build-windows.yml` as the
  name, and paste the file's contents in.

---

## Step 3 — Run the build

1. **Actions** tab → **Windows - test, build and smoke test** in the left list.
2. On the right, click **Run workflow** → leave the branch as `main` → **Run workflow**.
3. Refresh the page after a few seconds. A run appears with a yellow dot; click it to watch.
4. The run goes through these steps, and each one is a checkpoint:

| Step | What it proves | Typical time |
|---|---|---|
| Check out source | The repo is complete | 5 s |
| Set up Python 3.11 | Runner is ready | 5 s |
| Install dependencies | Everything in `requirements.txt` resolves, including PyInstaller and the test references pymodbus and bacpypes3 | 20 s |
| Install test-only Node tools | Playwright with Chromium, and ESLint, for the browser tests | 40 s |
| Install tshark | The reference decoder the capture tests compare against | 30 s |
| Run every test | `python run_tests.py` passes: the protocol scripts and the pytest suite, with the reference stacks and the browser tests required | about 20 min |
| Generate icon | `assets/icon.ico` builds from code | 1 s |
| Build executable | PyInstaller produces `dist\bacpro.exe` | 15 s |
| Smoke test the executable | The exe actually starts and serves `/api/status` | 5 s |
| Functional smoke test of the executable | The exe runs a demo scan, load, write and relinquish | 5 s |
| Build installer | Inno Setup produces `bacpro-setup.exe` | 5 s |
| Smoke test the installer | It installs, starts and uninstalls | 10 s |
| Upload artifacts | Files are attached to the run | 5 s |

The **Smoke test** step is the important one: it launches the freshly built `.exe`, waits
for it to answer on a local port, and fails the build if it does not. A green run means you
have a binary that genuinely runs, not just one that compiled.

---

## Step 4 — Download your .exe

1. Open the finished (green tick) run.
2. Scroll to the bottom, to the **Artifacts** box.
3. Download **bacpro-windows** — that is a zip containing `bacpro.exe`.
4. Unzip it. Put `bacpro.exe` on your desktop.

If the installer step succeeded you will also see **bacpro-windows-installer**, containing
`bacpro-setup.exe`. That one installs per-user into `%LOCALAPPDATA%\Programs\bacpro` with a
Start Menu entry, a desktop shortcut and an uninstaller — and needs no admin rights, which
is usually the only way to install anything on a work laptop.

Artifacts expire after 90 days by default. For a permanent download link, do Step 5.

---

## Step 5 — Optional: a permanent release link

Tagging a commit makes GitHub attach the `.exe` to a Release, which gives you a stable URL
you can bookmark or send to a colleague.

Use the version from the `VERSION` file at the project root (the one place the version
is set; the app, its API and the installer all read it):

```bash
git tag v1.9.0
git push --tags
```

The workflow runs again and, at the end, publishes a Release named `v1.9.0` with both
`bacpro.exe` and `bacpro-setup.exe` attached. Find it under the **Releases** section of
your repo's front page.

---

## Step 6 — First run on the work laptop

1. Double-click `bacpro.exe`. A window opens with no console and no installer.
2. Windows will very likely show **"Windows protected your PC"** because the binary is not
   code-signed. Click **More info → Run anyway**. This is expected for an unsigned
   in-house tool; there is nothing wrong with the file.
3. Some corporate antivirus flags PyInstaller one-file executables heuristically. If yours
   quarantines it, ask IT to allow the file by hash, or use the installer version, or build
   in one-folder mode (see `BUILD.md`).

### Two-minute confidence check

Do this once on the laptop, before you take it to a site:

1. **Close the window.** Open Task Manager — no `bacpro.exe` should be left running. Run
   `netstat -ano | findstr 5001` in a command prompt; it should return nothing.
2. **Launch it again.** It should come straight back up.
3. **Check the log** at `%LOCALAPPDATA%\bacpro\logs\bacpro.log`. The end of the previous
   run should read `shutting down (window closed)`.
4. **Click Demo network → Scan.** AHU-1, VAV-2-14 and CH-1 should appear.
5. **Open a point, write a value at priority 8, then relinquish it.**
6. **Modbus rail button → Start the simulator → Connect to 127.0.0.1:5020 → Read.**
   Holding registers 0–19 should show 100, 107, 114, 121…
7. **Network rail button → BBMD address `127.0.0.1:47809` → Register → Read FDT.**
   Your own entry should appear with a TTL countdown.

If all seven pass, the build is good and the tool is ready for a site.

---

## Troubleshooting the build

| Symptom | Cause | Fix |
|---|---|---|
| No workflow in the Actions tab | File not at `.github/workflows/build-windows.yml` | Recreate it at that exact path |
| `ModuleNotFoundError: No module named 'bacnet'` | `bacnet/` folder missing from the repo | Re-upload the folder; check it appears in the repo file list |
| Tests fail on `Address already in use` | Rare on a clean runner; a leftover listener | Re-run the workflow |
| `pyinstaller: command not found` | `requirements.txt` missing or not installed | Confirm `requirements.txt` is in the repo root |
| Smoke test fails | The exe started but did not answer | Download the run log; the exe writes to `%LOCALAPPDATA%\bacpro\logs\` |
| Installer step warns and skips | Chocolatey could not install Inno Setup | Harmless — the portable exe is still built and uploaded |
| Workflow refuses to run on a private repo | Out of Actions minutes | Make the repo public, or wait for the monthly reset |

To see why any step failed, click it in the run view — the full log is there, and the test
step prints each individual check with `PASS`/`FAIL` so you can see exactly which one broke.

---

## A note on minutes and privacy

* **Public repository:** GitHub Actions is free and unlimited.
* **Private repository:** 2,000 free Windows minutes per month. A build takes about
  4 minutes, so that is roughly 500 builds — far more than you will ever need.
* **Your source stays private** if the repo is private. The `.exe` you download is yours;
  nothing is published anywhere unless you create a Release.

If your corporate network blocks GitHub entirely, the fallback is `build_windows.bat` on
any Windows machine that has Python — see `BUILD.md`, Option B.
