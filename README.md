# Ollama Studio

A self-hosted workbench for local LLMs: manage **Ollama** and **llama.cpp** models, chat, use a coding agent
(**Codex**) that edits your repositories, and audit code with a multi-stage **Vulnerability Harness**. Everything
runs on your own hardware.

![Python](https://img.shields.io/badge/Python-3.8%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

Ollama Studio comes in **two variants**:

| Variant | File | Choose it when |
| --- | --- | --- |
| 🌐 **Web app** (full feature set) | `ollama_web.py` | Ollama runs on a **server** (e.g. a headless GPU box) and you want to use it from **another computer's browser**. |
| 🖥️ **Desktop app** (model manager) | `ollama_studio.py` | You only want to install and remove models on the **same machine**. Uses `tkinter`. |

The core needs **no external Python packages**; it uses only the standard library. Optional features use external
tools when they are installed: Soup for training, Docker for the sandbox, and Bandit, Semgrep and Gitleaks for the
harness.

---

## Contents

- [Features](#features)
- [🌐 Web app](#-web-app)
  - [Quick start](#quick-start)
  - [Run permanently (systemd)](#run-permanently-systemd)
  - [Configuration (environment variables)](#configuration-environment-variables)
  - [Security](#security)
- [🖥️ Desktop app](#️-desktop-app)
- [Installing Ollama](#installing-ollama)
- [Using the app](#using-the-app)
- [💻 Codex – the coding agent](#-codex--the-coding-agent)
- [🐙 GitHub & GitLab workspace](#-github--gitlab-workspace)
- [🛡️ Vulnerability Harness](#️-vulnerability-harness)
- [🔧 Issue Fixer & scheduled audits](#-issue-fixer--scheduled-audits)
- [🔌 Backends: Ollama, llama-server, Antigravity, OmniRoute](#-backends-ollama-llama-server-antigravity-omniroute)
- [🧩 MCP server](#-mcp-server)
- [🤗 Hugging Face models](#-hugging-face-models)
- [🎓 AI training (fine-tuning)](#-ai-training-fine-tuning)
- [Recommended models](#recommended-models)
- [Troubleshooting](#troubleshooting)
- [Agent skills (`.agents/`)](#agent-skills-agents)
- [How it works](#how-it-works)
- [Development & tests](#development--tests)
- [License](#license)

---

## Features

**Models**
- **My Models**: lists installed models with size, parameters, quantization and date, and removes them with one
  click. The model currently loaded in memory is marked **● Running**, with GPU or CPU placement, VRAM use and
  expiry time.
- **Discover / Install**: lists **every model in the [Ollama library](https://ollama.com/library)** – read live and
  cached for 6 hours, with the built-in list as an offline fallback – with all size variants, capabilities (tools,
  vision, thinking, embedding), cloud flag and pull count. The same search box also covers
  [Hugging Face](https://huggingface.co) GGUF models. Downloads stream live with a progress bar and can be cancelled.
- **Hardware filter**: each size variant is rated for your machine. With **Show only models that run optimally on
  this computer** ticked, only models with at least one variant that runs fully on your GPU (or comfortably in RAM
  without a GPU) are shown, and **↓ Install** picks the largest such variant.
- **Multi-GPU**: run one Ollama instance per GPU and choose the GPU per chat. A VRAM warning appears before you send.

**Chat**
- Streaming Markdown responses with copyable code blocks and tokens/s statistics.
- System prompt, temperature and context length can be set. Image attachments work with vision models.
- Named conversations are stored in SQLite.
- **Date & time awareness**: the model knows today's date. It does not answer current-event questions from stale
  training data.
- **Web search**: DuckDuckGo search with no API key. The app reads the top result pages and lists sources in the
  answer.
- **Shared long-term memory** through [Mem0](https://mem0.ai). It can be shared with other assistants that use the
  same user ID.

**Engineering & security**
- **Codex**: a coding agent that runs on your own models. It reads and edits files, runs tests, works with git and
  opens PRs or MRs. Three permission levels control how much it may do on its own. It can also run commands in an
  optional Docker sandbox.
- **Smart model router**: picks a model per task. Claude or Gemini (through Antigravity) handle hard fixes and
  large contexts; local Llama or Ollama models handle private and offline work.
- **GitHub view**: lists repositories, issues and PRs, and includes a file-tree explorer and file inspector.
  Selected issues can be fixed automatically.
- **Vulnerability Harness**: a six-phase audit.
  1. Reconnaissance with scanner seeding (Bandit, Semgrep, Gitleaks)
  2. Coverage ledger
  3. Hunting with taint tracking
  4. Candidate generation
  5. Adversarial validation
  6. Reports, with opt-in issues and e-mail

  Findings are scored with CVSS v3.1 and can be combined into exploit chains. The harness is grounded in 45 framework-based
  [SecuritySkills](https://github.com/UnitOneAI/SecuritySkills) playbooks, plus 24 specialist skills: 22 from
  [Anthropic-Cybersecurity-Skills](https://github.com/mukul975/Anthropic-Cybersecurity-Skills) and 2 from
  [Claude-Code-CyberSecurity-Skill](https://github.com/Masriyan/Claude-Code-CyberSecurity-Skill) by Riyan Pratama.
- **Scheduled audits**: recurring security and simplification reviews of GitHub or GitLab repositories. Each
  finding is filed as an issue labelled `ollama-studio`; optional auto-resolve opens a tested pull request per fix.
- **MCP server**: lets Claude Code, Cursor, Windsurf, Gemini CLI or other agents control Ollama Studio over
  the Model Context Protocol.

**Operations**
- **Top-bar telemetry**: active model, live throughput (tokens/s, including llama-server metrics), and VRAM, load
  and temperature for each GPU.
- **"Saved vs Anthropic" counter**: total tokens processed locally across chat, Codex, the harness and the fixer,
  with the estimated cost avoided.
- **Self-update**: **↻ Update** runs `git pull --ff-only`, then restarts the server only if `HEAD` moved and the new
  code still imports. It refuses to run while tracked files have uncommitted changes, rolls back with
  `git reset --keep` (never `--hard`), and only one update can run at a time.
- **🎓 AI training**: fine-tune a model on your own examples with [Soup](https://github.com/MakazhanAlpamys/Soup),
  then deploy it to Ollama. This tab is hidden by default.

---

## 🌐 Web app

Run `ollama_web.py` **on the server**. It serves the UI and talks to Ollama locally (`localhost:11434`). Only the
web app's port needs to be reachable, not Ollama itself. The web app does **not** need `tkinter`.

### Quick start

```bash
git clone https://github.com/anderssjoeberg75/ollamastudio.git /opt/ollamastudio
cd /opt/ollamastudio
OLLAMA_STUDIO_HOST=0.0.0.0 OLLAMA_STUDIO_ALLOWED_HOSTS=192.168.1.50 OLLAMA_STUDIO_TOKEN=my-secret python3 ollama_web.py
```

Open the printed address, e.g. `http://192.168.1.50:8080`, from another computer and enter the token.

> Started without `OLLAMA_STUDIO_HOST`, the app listens only on `127.0.0.1`. If you listen on the network
> without a token, the app generates one, prints it and replaces it on every restart.
> If the page does not load, open the port in the firewall, e.g. `sudo ufw allow 8080/tcp`.

### Run permanently (systemd)

```bash
sudo useradd --system --home-dir /opt/ollamastudio --shell /usr/sbin/nologin ollama-studio
sudo chown -R ollama-studio: /opt/ollamastudio
sudo cp /opt/ollamastudio/ollama-studio-web.service /etc/systemd/system/
sudo nano /etc/systemd/system/ollama-studio-web.service   # optional: path, port, host, token
sudo systemctl daemon-reload
sudo systemctl enable --now ollama-studio-web
journalctl -u ollama-studio-web -f
```

The unit assumes the code is in `/opt/ollamastudio` and uses port `8080`, listening on `127.0.0.1`. To expose
the app on the network, uncomment `OLLAMA_STUDIO_HOST=0.0.0.0` and `OLLAMA_STUDIO_TOKEN=…` in the unit, and set `OLLAMA_STUDIO_ALLOWED_HOSTS` to the LAN hostname or IP address clients use.

The unit runs as the unprivileged `ollama-studio` user with `NoNewPrivileges`, `PrivateTmp` and
`ProtectSystem=full`. That user must own the code directory and every workspace or training directory you
configure. To use the Docker sandbox, uncomment `SupplementaryGroups=docker`.

### Configuration (environment variables)

All variables are optional. Most of them can also be changed under **⚙ Settings** in the UI. Those values are
stored in a local SQLite database (`ollama_studio.db`; change the path with `OLLAMA_STUDIO_DB`) and **override**
environment variables, so no restart is needed. The database can contain tokens and is git-ignored.

**Server & access**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_STUDIO_HOST` | `127.0.0.1` | Listen address. `0.0.0.0` exposes the app on the network and then always requires a token. |
| `OLLAMA_STUDIO_PORT` | `8080` | Web app port. |
| `OLLAMA_STUDIO_ALLOWED_HOSTS` | *(loopback only)* | Comma-separated hostnames or IP addresses clients use to reach the app. Add LAN names or addresses when listening on the network. |
| `OLLAMA_STUDIO_TOKEN` | *(empty)* | Access token. One is generated automatically when the app listens on the network without one. |
| `OLLAMA_STUDIO_NO_AUTH` | *(off)* | `1` turns off the token check entirely. Use it only on a trusted, isolated network. |
| `OLLAMA_STUDIO_MAX_BODY` | `67108864` | Maximum request body size in bytes. |
| `OLLAMA_STUDIO_LOG_LEVEL` | `INFO` | Log level. `DEBUG` also logs errors that the app deliberately ignores. |
| `OLLAMA_STUDIO_DB` | `ollama_studio.db` | Settings and history database. |

**Model backends**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama endpoint. |
| `LLAMA_URL` | *(empty)* | A llama.cpp `llama-server` endpoint. If `OLLAMA_URL` is not set, it is used as the default backend. |
| `OLLAMA_STUDIO_BACKEND_TYPE` | `auto` | Backend type detection: `auto`, or force a specific type. |
| `OLLAMA_STUDIO_BACKENDS` | *(empty)* | Several instances in the format `label,url,gpu ; label,url,gpu`. See [multi-GPU](#choosing-the-gpu-per-model-one-instance-per-gpu). |
| `OMNIROUTE_URL` | `http://localhost:20128/v1` | OpenAI-compatible router used by the harness and the fixer (`auto/best-coding`, `auto/best-reasoning`) when OmniRoute is enabled under ⚙ Settings (URL and API key from there). If it is unreachable, the local backend is used. |
| `AGY_PATH` | *(PATH)* | Path to the `agy` CLI for the Antigravity bridge (Gemini or Claude through your subscription). |
| `OLLAMA_STUDIO_KEEP_ALIVE` | `30m` | How long models stay loaded between messages. `-1` keeps them until restart; empty uses Ollama's default. |
| `OLLAMA_FLASH_ATTENTION`, `OLLAMA_KV_CACHE_TYPE` | — | Set on the **Ollama service**, not on this app. See [tuned instance](#extra-instance-with-kv-cache-quantization). |

**Chat**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_STUDIO_CHAT_TIME` | `1` | Sends the server's date and time to the model. |
| `TZ` | system | Time zone used for that date and time, e.g. `Europe/Stockholm`. |
| `OLLAMA_STUDIO_WEBSEARCH` | `1` | Web search in chat. Needs internet access on the server. |
| `OLLAMA_STUDIO_WEBSEARCH_PAGES` | `3` | How many result pages are read into the prompt (0–5). |
| `OLLAMA_STUDIO_MEM0` | `0` | `1` turns on Mem0 memory. |
| `MEM0_API_KEY` | *(empty)* | Mem0 Cloud key. Leave empty for a self-hosted server without a key. |
| `MEM0_USER_ID` | `default_user` | Memory identity. Use the same value as another assistant to share memory with it. |
| `MEM0_BASE_URL` | `https://api.mem0.ai` | Set this to a self-hosted Mem0 URL. |
| `MEM0_API_VERSION`, `MEM0_AUTH_SCHEME`, `MEM0_ORG_ID`, `MEM0_PROJECT_ID` | `v1`, `Token`, —, — | Advanced Mem0 options. |

**Codex & repositories**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_STUDIO_CODE` | `1` | Shows Codex. The agent becomes fully functional once a workspace is selected. |
| `OLLAMA_STUDIO_WORKSPACE` | *(empty)* | Absolute path on the server that Codex may read and write. Not needed if you fetch a repository from the UI. |
| `OLLAMA_STUDIO_REPOS_DIR` | `~/ollama-studio-repos` | Where fetched repositories are cloned (`owner__name`). |
| `OLLAMA_STUDIO_CODE_PERMISSION` | `ask` | `ask`, `auto_edit` or `full`. See [permission levels](#permission-levels). |
| `OLLAMA_STUDIO_CODE_RUN` | `0` | Master switch for running commands. When it is off, Codex runs nothing, whatever the permission level. |
| `OLLAMA_STUDIO_CODE_ALLOWLIST` | pytest, ruff, npm test… | Commands that run without asking. Extra arguments are allowed only if they are known-safe flags for that tool or positional arguments that tool accepts (existing paths in the workspace for pytest/flake8/ruff, `ruff check`, `unittest discover` or workspace modules, `./` packages for `go test`, test names for `cargo test`); `make`, `npm` and other tools get no extra arguments, and `@argfiles` are refused. Anything else asks first. End an entry with ` *` (e.g. `pytest *`) to allow any arguments. |
| `OLLAMA_STUDIO_CODE_RUN_TIMEOUT` | `120` | Seconds per command (1–600). |
| `OLLAMA_STUDIO_AGENTS` | `4` | How many review and vulnerability-scan agents run at the same time (1–8). Also under ⚙ Settings → Codex. Local Ollama serves parallel requests one after another unless `OLLAMA_NUM_PARALLEL` is raised, so higher values mainly help fast or cloud backends. |
| `OLLAMA_STUDIO_CODE_STEPS` | `0` | Tool steps per run. `0` means unlimited; loop detection and **■ Stop** still apply. |
| `OLLAMA_STUDIO_CODE_CTX` | `8192` | `num_ctx` for Codex. Without it, Ollama often uses 2048 and the agent loses its instructions. |
| `OLLAMA_STUDIO_CODE_TEMP` | `0.2` | Temperature for Codex. |
| `OLLAMA_STUDIO_CODE_SANDBOX` | `0` | `1` runs commands in Docker with the workspace mounted at `/workspace` (its `.git` read-only), as your own uid instead of root, with `--cap-drop ALL`, `no-new-privileges`, 2 GB RAM and 2 CPUs. |
| `OLLAMA_STUDIO_CODE_SANDBOX_IMAGE` | `python:3.12-slim` | Sandbox image. |
| `OLLAMA_STUDIO_CODE_SANDBOX_NO_NET` | `0` | `1` adds `--network none` for untrusted code. |
| `GITHUB_TOKEN` | *(empty)* | Used to push, open PRs, create issues and use the GitHub view. |
| `OLLAMA_STUDIO_GITHUB_BASE` | `main` | Base branch for PRs. |
| `OLLAMA_STUDIO_GITLAB_URL` | *(empty)* | Your GitLab server, e.g. `https://gitlab.com`. Required for GitLab features. |
| `GITLAB_TOKEN` | *(empty)* | GitLab personal access token. It is only ever sent to the exact scheme, host and port of `OLLAMA_STUDIO_GITLAB_URL`. |
| `OLLAMA_STUDIO_GITLAB_BASE` | `main` | Base branch for merge requests. |
| `OLLAMA_STUDIO_MCP` | `0` | Set to `1` to enable the MCP endpoint (`/mcp`). |
| `OLLAMA_STUDIO_SEC_TARGET`, `OLLAMA_STUDIO_SEC_TOKEN`, `OLLAMA_STUDIO_SEC_MODE` | —, —, `safe` | Target and mode for authorized security testing. |
| `OLLAMA_STUDIO_PENTEST_ALLOW_PRIVATE` | `0` | `1` lets the external pentest scan private (RFC 1918, loopback) addresses. Metadata and link-local addresses stay blocked. |

**Harness reports & e-mail**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_STUDIO_REPORT_EMAIL` | *(empty)* | Recipient for harness reports. Nothing is sent unless a run also ticks **Send e-mail**. |
| `SMTP2GO_API_KEY`, `SMTP2GO_SENDER` | —, `Ollama Studio <ollama-studio@localhost>` | Send reports through SMTP2GO. |
| `OLLAMA_STUDIO_SMTP_HOST`, `_PORT`, `_USER`, `_PASS`, `_TLS`, `_FROM` | —, `25`, —, —, `0`, `ollama-studio@localhost` | Or send them through your own SMTP server. |

**Hugging Face & training**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_STUDIO_HF` | `1` | Hugging Face search, plus fallback to Hugging Face for unknown model names. |
| `OLLAMA_STUDIO_HF_AUTO` | `1` | Downloads the best Hugging Face match automatically. `0` shows the choices instead. |
| `HF_TOKEN` | *(empty)* | Used for search only, for higher quota and private repositories. |
| `OLLAMA_STUDIO_TRAIN` | `1` | Enables training. Requires `soup_train.py`. |
| `OLLAMA_STUDIO_TRAIN_MENU` | `0` | `1` shows **🎓 AI training** in the menu. |
| `OLLAMA_STUDIO_TRAIN_DIR` | `~/ollama-studio-training` | Training configuration, datasets and runs. |
| `OLLAMA_STUDIO_SOUP_BIN` | *(PATH)* | Path to `soup` if it is not on `PATH`. |

### Security

The web app can delete models, write files, run commands, train models and start security scans. To keep it safe:

- By default it listens only on **`127.0.0.1`**. Exposing it on the network always requires a token.
- Restrict the port with a firewall.
- **Never expose it directly to the internet.** Put it behind a reverse proxy (Nginx, Caddy) with HTTPS and
  authentication.
- Server-side fetches (web search pages, Hugging Face) are limited to http/https. Addresses are pinned against
  SSRF to private networks.
- Every state-changing request must come from the app's own origin: scheme, host **and port** are compared, and
  `Sec-Fetch-Site` must be `same-origin` (CSRF protection).
- Codex can never leave its workspace, and never reads or writes the settings database or the generated access
  token, even through a symlink. Commands also need `OLLAMA_STUDIO_CODE_RUN=1`, and you can isolate them in the
  Docker sandbox. A timeout kills the command's whole process tree.
- Search, repository analysis and the harness never follow symlinks out of the tree and never open FIFOs or device
  files.
- Git runs hardened against repositories you fetched: no hooks, no `fsmonitor`, no external diff or pager, no
  repository-configured filter/diff/merge drivers, no gpg signing, credential helper or custom SSH command, no
  `ext::` transport, no system config, and no parent repository above the workspace. Branch names that look like
  options are rejected, and an existing clone with a different `origin` is never reused. A `.git` that sandboxed
  code creates in a workspace without one is removed. Writes into `.git/` are refused in both server and
  local-folder mode, and Undo goes through the same check.
- The UI passes every value to inline handlers as escaped JSON, and the pop-out preview runs in a sandboxed
  iframe without access to the app's storage. Fonts and icons are served locally from `studio/web/assets/vendor`
  (Phosphor – MIT; Geist and JetBrains Mono – SIL OFL); no stylesheets are loaded from third parties.
- Saved secrets stay bound to their host: changing the GitLab, Mem0, security-target or OmniRoute URL – or the
  SMTP host, port or TLS setting – clears the stored token/password unless you enter a new one. STARTTLS
  verifies the mail server's certificate.
- The access log escapes control characters.
- The systemd unit runs as an unprivileged `ollama-studio` user with `NoNewPrivileges`, `PrivateTmp` and
  `ProtectSystem=full`.

---

## 🖥️ Desktop app

The desktop app is a lightweight `tkinter` model manager for installing, removing and inspecting models on the same
machine.

| Distribution | Install tkinter |
| --- | --- |
| Debian / Ubuntu / Mint / Pop!_OS | `sudo apt install python3 python3-tk` |
| Fedora | `sudo dnf install python3 python3-tkinter` |
| Arch / Manjaro | `sudo pacman -S python tk` |
| openSUSE | `sudo zypper install python3 python3-tk` |

On macOS and Windows, the installer from [python.org](https://www.python.org/downloads/) already includes tkinter.

```bash
git clone https://github.com/anderssjoeberg75/ollamastudio.git
cd ollamastudio
./run.sh                 # or: python3 ollama_studio.py   (Windows: run.bat)
./install-linux.sh       # optional: add a launcher to the Linux application menu
```

---

## Installing Ollama

```bash
curl -fsSL https://ollama.com/install.sh | sh        # Linux (macOS/Windows: installer from ollama.com)
sudo systemctl enable --now ollama                    # start at boot
curl http://localhost:11434/api/version               # check that it responds
```

Prefer llama.cpp? Point `LLAMA_URL` at a running `llama-server`. See
[Backends](#-backends-ollama-llama-server-antigravity-omniroute).

---

## Using the app

### Install, remove, inspect

1. **Discover / Install**: browse the whole Ollama library or search for a name such as `qwen` or `llama`. Click
   **↓ Install** (best variant for your hardware) or one of the size chips (`↓ 8b · ~5 GB`) to pick a variant. You
   can also type an exact name (`qwen2.5:7b`, `hf.co/owner/repo:Q4_K_M` or a Hugging Face URL) and click
   **↓ Download**. **refresh** under the filter re-reads the library.
2. **My Models**: **✕ Uninstall** deletes a model's files. The loaded model shows **● Running**. The list refreshes
   every 5 seconds.
3. **↻ Update** in the top right pulls the latest code and restarts if needed, then refreshes the view. Use it
   after running `ollama pull` in a terminal.

### Hardware filter

| Rating | Meaning | Shown with the filter on? |
| --- | --- | --- |
| ≈ runs fully on your GPU | The variant fits in VRAM. Fastest. | Yes |
| ≈ fits in RAM (no GPU) | No GPU, but the variant fits in 75 % of RAM. | Yes |
| ≈ runs partially on CPU | Only fits if part of it runs on the CPU. Works, but slowly. | No |
| ⚠ too large | Fits in neither VRAM nor RAM. | No |

A model is shown when at least one of its variants runs optimally; only those variants are listed on its card.
Sizes are estimated from the parameter count for the default 4-bit quantization (about 0.62 GB per billion
parameters, plus 15 % for context); MoE (`8x7b`) and "effective" sizes (`e2b`) are adjusted. Cloud-only models
never run locally and are hidden by the filter. A model whose size the library does not list is always shown.

### Choosing the GPU per model (one instance per GPU)

Ollama cannot pin a single request to one GPU, so the app runs **one Ollama instance per GPU**, each locked with
`CUDA_VISIBLE_DEVICES`:

```bash
sudo systemctl disable --now ollama
sudo cp /opt/ollamastudio/ollama-gpu@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ollama-gpu@0 ollama-gpu@1      # ports 11434, 11435, …
# In ollama-studio-web.service ([Service]); the quotes are required:
# Environment="OLLAMA_STUDIO_BACKENDS=GPU 0,http://127.0.0.1:11434,0 ; GPU 1,http://127.0.0.1:11435,1"
sudo systemctl daemon-reload && sudo systemctl restart ollama-studio-web
```

All instances share the same model store. When several backends are configured, chat shows a GPU picker and a
VRAM warning (green, yellow or red). The `gpu` field is a **label**: if an instance is not pinned with
`CUDA_VISIBLE_DEVICES`, the UI shows the GPU the model actually runs on and marks it with ⚠. Run `nvidia-smi -L` to
check the GPU indexes.

### Extra instance with KV-cache quantization

`OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` roughly halve the VRAM used by the KV cache, which allows
longer `num_ctx`. Both settings apply to the whole server process. Some model families, such as Gemma 3, lose speed
or quality with them, so they run in a **separate instance**, `ollama-gpu1-tuned.service` on port **11436**:

```bash
sudo cp /opt/ollamastudio/ollama-gpu1-tuned.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now ollama-gpu1-tuned
curl http://127.0.0.1:11436/api/version
# Add to the backends:  ; GPU 1 tuned,http://127.0.0.1:11436,1
```

> [!WARNING]
> `ollama-gpu@1` and `ollama-gpu1-tuned` share the same physical GPU. Keep only one model loaded at a time,
> otherwise layers spill silently to the CPU. Free VRAM with `ollama stop <model>`.

Compare speed with `ollama run --verbose` on port 11435 and on port 11436, and stop the model on the other port
between runs. In a reference run on an RTX 3060 12 GB, `qwen2.5:14b` reached about 34.6 tokens/s with the f16 KV
cache and about 33.9 tokens/s with FlashAttention plus q8_0: about the same speed, with much more room for
context.

### Chat

Pick a model and press **Enter** to send (**Shift+Enter** inserts a new line). Use 📎 to attach images for vision
models. Under **⚙ Settings** you can set:
- the system prompt, temperature and `num_ctx`
- keep-alive
- web search, and how many pages it reads
- date and time awareness
- Mem0 memory (**🧠 Show memory** lets you view and edit what it remembers)

Web search works like this:
1. The model writes a search query.
2. The server searches DuckDuckGo and fetches the top pages.
3. Only the paragraphs that match the query are passed to the model. Results are cached for 10 minutes.
4. The answer ends with *"found via a web search"* and a source list.

### Faster responses

| Symptom | Fix |
| --- | --- |
| First reply after a pause is slow | Increase **Keep model loaded** (default 30 min). |
| Model spills to CPU | Check the VRAM warning, then pick a smaller or more heavily quantized model. |
| Every reply is slow | Lower `num_ctx`. 4096 is enough for most chats. |
| Long thread | Start a **＋ New** conversation. |
| Web search answers are slow | Read fewer pages, or turn search off for questions that don't need current information. |

---

## 💻 Codex – the coding agent

Codex is a coding agent in the style of Claude Code, but it runs **on your own models**. It works in a loop: it
reads the project, edits files, runs tests and commits, until the task is done.

- **Tools**: `read_file`, which reads 400 lines at a time, so even files of hundreds of kB work. Also `search`
  (glob, regex, case-insensitive), `tree`, `list_dir`, `edit_file` (exact replacements), `write_file`,
  `run_command`, `git_status`, `git_diff`, `git_branch`, `git_commit`, `find_symbol` and `todo`, which shows a live
  checklist.
- **Repository analysis**: when you select a repository, Codex receives an overview (languages, key files,
  layout) and a symbol index.
- **Undo**: every write can be reverted (**↩ Undo** or **Undo last**). Undo restores the exact original bytes and
  only applies to the workspace the write was made in.
- **Safe edits**: the diff you approve is computed by the same function that writes the file. Files that are not
  UTF-8 text are never edited as text (that would corrupt them); overwrite them whole instead.
- **Without a workspace**: Codex works as a code chat. You can also open a **local folder in the browser**
  (Chrome or Edge, File System Access); Codex then edits files on *your* computer while the server runs elsewhere.
- **History pruning**: long sessions are trimmed automatically so they fit the model's context.
- **Agents & skills**: Codex can look up the skills, agents, workflows and rules in `.agents/`. See
  [below](#agent-skills-agents).

### Permission levels

| Level | Behaviour |
| --- | --- |
| 🔒 **Ask** (`ask`) | Every write, command and git action pauses with a diff: *Allow · Always allow · Deny*. |
| ✍ **Auto-edit** (`auto_edit`) | Writes files on its own, but asks before running commands or using git. |
| ⚡ **Full** (`full`) | Does everything without asking, including commands outside the allowlist. |

The allowlist is strict: an allowlisted tool may only receive flags known to be safe for that tool and paths inside
the workspace. Anything else (for example `pytest --rootdir=/` or `git -c …`) asks first, even in *Auto-edit*.

See [`docs/kodassistent.md`](docs/kodassistent.md) for the full architecture (written in Swedish).

---

## 🐙 GitHub & GitLab workspace

- **Fetch a repository**: pick one of your GitHub or GitLab repositories and click **⬇ Fetch & work here**. The
  repository is cloned to the server and becomes Codex's workspace. **New branch → Commit → Push → Create PR/MR**
  sends the work back. **🗑 Remove** deletes the clone; it first warns about uncommitted changes and
  unpushed commits.
- **GitHub view**: browse repositories, issues and pull requests. A **file-tree explorer and file inspector** let
  you read code without cloning. The sidebar shows the active repository and branch.
- **Bulk issue fixing**: tick issues and click **Fix Selected**. See
  [Issue Fixer](#-issue-fixer--scheduled-audits).

---

## 🛡️ Vulnerability Harness

The **Vuln Harness** view runs a code audit inspired by Cloudflare's and AWS's security-agent designs. A fast
*hunter* model finds candidates, and an independent *validator* model tries to prove each candidate wrong.

| Phase | What happens |
| --- | --- |
| 1. **Reconnaissance** | Collects source, infrastructure, CI and dependency files. Runs **Gitleaks**, **Bandit** and **Semgrep** if they are installed, to seed the hunt. |
| 2. **Coverage ledger** | Assigns each file an attack class and a priority: auth and session, injection, data access, configuration and secrets, container, CI/CD, IaC, dependencies. Scanner hits come first. |
| 3–4. **VDH hunting** | A squad of hunter agents (`auto/best-coding`) works **in parallel**: each file is reviewed by its own attack-class agent plus complementary specialists – injection & taint, access control & authentication, secrets/crypto/configuration, and business logic & robustness (Quick: 1 agent per file, Standard: 2, Deep: 4). They trace source-to-sink taint flow, guided by SecuritySkills playbooks, and emit candidates with CWE, framework controls, PoC and fix. Findings several agents report are merged and show which agents found them. |
| 5. **VVS validation** | Validator agents (`auto/best-reasoning`) check the candidates in parallel; in the Deep profile an independent **skeptic validator** must also confirm a finding. Each candidate is scored: confidence = 0.35·taint + 0.25·no-sanitization + 0.20·direct entry point + 0.20·exploitability. Only findings with ≥ 0.70 and a viable PoC are confirmed. **CVSS v3.1** scores are computed server-side and never trusted from the model. CWE IDs are normalized. A **7-question gate** (reading the validator's scores) and a **Never-Submit** filter (matched on title and CWE; never applied to CWE-79/89/78/22/918) drop non-exploitable findings. |
| 5a. **Exploit chains** | Confirmed findings are classified by CWE id (word-boundary text only as fallback) and combined into at most one chain per source finding and rule, e.g. open redirect → OAuth token theft. The chain's CVSS score is computed from its own vector. Findings that are only reportable as part of a chain (open redirect, missing headers) are rejected if no chain used them. |
| 5b. **External pentest** | If explicitly authorized, runs installed `nmap`, `nuclei` and `nikto` against the project's configured production server. Targets must be on the operator-configured allowlist; `safe` mode excludes intrusive templates and scripts. |
| 6. **Reporting** | Writes `REPORT.md`, `findings.json` and SecuritySkills-normalized JSON to `harness-artifacts/<project>-<hash>/` next to the settings database – never inside the audited repository. Opening GitHub issues and e-mailing the report are **opt-in** per run. External pentest findings are never published as issues, and duplicates are skipped. |

**Profiles**: *Quick* covers 8 units, *Standard* 18, and *Deep* 35 including general logic files, with larger skill
budgets. The target can be the active workspace or any GitHub or GitLab repository the saved tokens can reach –
**private repositories included** (🔒 in the picker). The repository is cloned with the token for its own
provider; if a private repository cannot be cloned, the log explains which token permission is missing
(GitHub: `repo` scope or fine-grained *Contents: read*; GitLab: `read_repository`).
The live card shows the stage, counters, applied skills and the log. Tokens are added to the "Saved vs Anthropic"
counter.

### External pentest (authorized servers only)

The harness can also pentest a server you own. The target is never taken from the prompt: it must be configured as
the project's production server under **Settings → Security** (or the global security target). Each run additionally
requires the **authorization** checkbox and a non-empty **Authorized by**. **Allow any URL** is off by default; turn it
on to scan a target override that is not one of the configured servers. Either way, metadata/link-local hosts,
embedded credentials, non-HTTP schemes and non-canonical IP spellings stay blocked. Host names are resolved first and
every resolved address is checked, so a name cannot point the scan at a blocked or (unless
`OLLAMA_STUDIO_PENTEST_ALLOW_PRIVATE=1`) private address. A pentest-only run needs no code workspace.

A saved production token is kept when you change the server URL or create a schedule; an empty token field means
"unchanged". Tick **Clear saved token** to remove it.

- **Tools**: `nmap` (top ports + version detection), `nuclei` (CVE/misconfiguration templates) and `nikto`, when
  installed. Nothing is installed automatically.
- **Safe mode** (default) uses `--version-light` and excludes the `intrusive,dos,fuzz` nuclei tags. **Full mode**
  enables nmap default scripts and intrusive nuclei templates.
- **Blocked targets**: metadata/link-local hosts (`169.254.169.254`, `metadata.google.internal`), URLs with embedded
  credentials and non-HTTP schemes are always rejected.
- **Auditability**: commands are argv lists (no shell) and are written to the run log. Findings appear in
  `REPORT.md` and `findings.json` under "External Pentest Scope".
- **Pentest only**: skip the code audit and run just the server scan.

API: `pentest_authorized`, `pentest_authorized_by`, `pentest_targets`, `pentest_mode` (`safe|full`), `pentest_only`,
`pentest_allow_any` (default `false`; bypasses the allowlist but not the hard target blocks), `create_issues` and
`send_email` (both default `false`).

### SecuritySkills playbooks

The harness ships with all 45 skills from [UnitOneAI/SecuritySkills](https://github.com/UnitOneAI/SecuritySkills)
(MIT), vendored in `studio/harness/security_skills/`. They are grounded in OWASP ASVS, OWASP API & LLM Top 10,
CWE Top 25, CIS Docker and Kubernetes, SLSA, NIST and more.

- **Automatic selection per file**: each file gets the playbooks that match it.

  | File | Playbooks |
  | --- | --- |
  | Route handlers | `secure-code-review` + `api-security` |
  | Code that calls LLMs or tools | `prompt-injection`, `agent-security`, `llm-top-10` |
  | Dockerfiles | `container-security` |
  | CI workflows | `pipeline-security` |
  | Terraform | `iac-security` |
  | Manifests | `dependency-scanning` |
  | Android (`AndroidManifest.xml`, Kotlin/Java) and iOS (`Info.plist`, Swift/ObjC) | mobile specialist skills |
  | Solidity (`.sol`) | `auditing-foundry-smart-contract-security` |
  | `serverless.yml`, Lambda handlers | `performing-serverless-function-security-review` |

- **All skills active by default**: all 69 skills are active on every run, with no manual selection. Each file gets
  its most relevant skills with full checklists, chosen by file type, attack class and code signals. On top of
  those, up to 1, 2 or 3 more skills (Quick, Standard, Deep) are rotated in by relevance from the pool of skills
  not yet used in the run:
  - Specialist skills rotate in only when their code signal is present.
  - Broad playbooks need at least two distinct term hits in the file.
  - Compliance, incident-response and SecOps playbooks need three hits.

  At the end, the report says how many skills were applied and lists the ones that matched no code in the
  audited files.
- **Strict budgets**: the skill text per file never exceeds about 2.5k, 5k or 9k characters (Quick, Standard,
  Deep), headers included, however many skills are active. A Deep prompt with 8k characters of code therefore
  stays at roughly 5k tokens, inside an 8k context window. Control tables, checklists and vulnerable patterns are
  kept; report templates, tool listings and reference lists are dropped.
- **Grounded output**: findings carry `framework_refs` such as `OWASP-ASVS V5.3.4`. The validator checks them and
  also receives the `scanner-tuning` false-positive playbook.
- **Normalized export**: `harness-artifacts/<project>-<hash>/securityskills/<skill>.json` validates against the upstream
  `finding.schema.json`. Each finding carries evidence, remediation, confidence, blast radius and a test strategy.
- **Forcing skills (API)**: `POST /api/harness/start` with `skills: [...]` forces up to 6 named skills onto every
  file instead of the relevance rotation, e.g. `pci-dss-review` or `hipaa-review` for a compliance-focused run. The
  live card shows how many skills were applied out of the total.

### Specialist skills (Anthropic-Cybersecurity-Skills)

The [Anthropic-Cybersecurity-Skills](https://github.com/mukul975/Anthropic-Cybersecurity-Skills) repository
(Apache-2.0) has 818 skills. Only the **22** that meet both conditions below are vendored in
`studio/harness/security_skills_acs/`:
- they can be checked from repository files
- they cover a vulnerability class the UnitOne playbooks miss

Skills that do the same job as an existing one under another name are left out (e.g. SSRF, XXE, CORS, BOLA,
typosquatting, Kubernetes hardening). So are near-identical variants within the repository itself (four JWT skills
became one). [`security_skills_acs/README.md`](studio/harness/security_skills_acs/README.md) has the full selection
and dedupe table.

| Area | Specialist skills |
| --- | --- |
| Web | prototype pollution (JS), type juggling (PHP), race conditions, host-header injection, open redirect, HTTP request smuggling, parameter pollution, web cache poisoning |
| API & auth | JWT, OAuth 2.0 flows, WebSocket, SOAP/WSDL |
| AI | MCP server tool poisoning |
| Cloud | serverless function review |
| Cryptography | application crypto audit, post-quantum migration |
| Mobile | Android static analysis, intents, deep links, insecure data storage, iOS assessment |
| Blockchain | Solidity / Foundry smart-contract audit |

Specialists are triggered by **concrete code signals**, never by file names alone. Examples:
- `_.merge(` in a JS file triggers the prototype-pollution skill.
- `import jwt` triggers the JWT skill.
- `@mcp.tool` triggers the MCP tool-poisoning skill.
- An open redirect needs both a `redirect(` call and a user-controlled `next`/`return_url` parameter.

A specialist takes the slot right after the primary playbook. Only the `SKILL.md` and reference checklists are
vendored, never the upstream scripts.

### Specialist skills (Claude-Code-CyberSecurity-Skill)

[Claude-Code-CyberSecurity-Skill](https://github.com/Masriyan/Claude-Code-CyberSecurity-Skill) is by Riyan Pratama
("Masriyan" / "sudo3rs") and licensed MIT with an attribution NOTICE. It has 22 broad skills, of which only **2**
cover something no other pack does. They are vendored in `studio/harness/security_skills_ccs/` together with its
`LICENSE` and `NOTICE`:

| Skill | Applied to |
| --- | --- |
| `15-blue-team-defense` | Host and service hardening: `sshd_config`, `sysctl.conf` / `sysctl.d/*.conf`, `audit.rules`, `login.defs` and systemd `*.service` units, plus code that writes these settings |
| `18-ot-ics-security` | OT/ICS code: Modbus, DNP3, S7, OPC-UA, BACnet and EtherNet/IP libraries (Purdue model, IEC 62443, NIST SP 800-82, MITRE ATT&CK for ICS) |

The other 20 are left out for one of two reasons:
- **Duplicates of existing skills:** vulnerability scanning, web, cloud, crypto, AI/LLM, mobile, GRC, supply chain.
- **Operational:** recon, exploit and binary work, malware, incident response, SOC, log analysis, red/purple team
  and threat intelligence. These need live systems or binaries, not source code.

[`security_skills_ccs/README.md`](studio/harness/security_skills_ccs/README.md) has the full table.

API:

```text
GET  /api/harness/skills                  → skill catalog
POST /api/harness/start                   {project, profile, create_issues, send_email, email_to, use_skills, skills, pentest_authorized, pentest_authorized_by, pentest_targets, pentest_mode, pentest_only, pentest_allow_any}
GET  /api/harness/runs | /api/harness/run/<id>
GET  /api/security/overview               → local security overview snapshot
```

Install the optional scanners to get the strongest seeding:

```bash
pip install bandit semgrep
```

Gitleaks is available from its release page or your package manager.

---

## 🔧 Issue Fixer & scheduled audits

- **Issue Fixer**: for each selected GitHub or GitLab issue, the fixer:
  1. Clones or syncs the repository.
  2. Asks a specialist model for a minimal patch.
  3. Verifies the patch with the project's test suite (pytest, npm test, cargo test, go test) plus Bandit,
     Semgrep, Gitleaks and a harness VDH/VVS pass on the patched code.
  4. Comments with the test evidence and keeps the issue open for human review. Tests that could not run are
     reported as *NOT RUN*, never as passed. The fixer never writes inside `.git/` or `.github/`.
- **Schedule Audits & Vulnerability Scans** (GitHub view → ⏰): recurring jobs for **one repository, a selection of
  repositories, or every repository** your GitHub and/or GitLab token can reach (private ones included; "all" is
  re-read at every run, so new repositories are picked up). Each schedule can run:
  - 🛡 **Security review** and ✂ **Ponytail review** (code review) – findings become issues labelled `ollama-studio`;
  - 🔍 **Vulnerability scan** – the full Vulnerability Harness with a chosen profile (Quick/Standard/Deep); opening
    issues for confirmed vulnerabilities is opt-in;
  - 🛠 **Auto-fix** (see below).

  Inside each repository the security and ponytail reviews run as a **team of agents**: the repository is split into
  balanced parts (one level down when one directory dominates), one agent reviews each part in parallel, and a shared
  issue writer makes sure the same finding – or one that is already an open issue – is filed only once.
  Repositories are audited one at a time, a failing repository does not stop the rest, and the status line shows
  how many repositories succeeded and how many vulnerabilities were confirmed. Production-server testing uses each
  repository's own saved target.
- **Auto-resolve** (optional per schedule): only picks up issues labelled `ollama-studio` that were opened by the
  token's own account. The work happens in a temporary `git worktree`, so your checkout and uncommitted changes are
  never touched. Each fix goes on its own `ollama-studio/fix-<issue>-<time>` branch, the test suite must pass
  before anything is pushed, and a pull/merge request is opened instead of closing the issue.

---

## 🔌 Backends: Ollama, llama-server, Antigravity, OmniRoute

| Backend | How |
| --- | --- |
| **Ollama** | Default. Set `OLLAMA_URL`, or `OLLAMA_STUDIO_BACKENDS` for several instances. |
| **llama.cpp `llama-server`** | Set `LLAMA_URL`. Uses `/v1/chat/completions` (streaming), `/v1/models`, `/props`, `/health`, and live throughput metrics. |
| **Google Antigravity** | Runs Gemini and Claude through your existing subscription via the `agy` CLI, with no API keys. Used by chat, Codex and the model router. The prompt goes over stdin, secrets are removed from its environment, and it only skips its own permission prompts when Codex is in **Full** mode and a person is watching (never in scheduled runs). |
| **OmniRoute** | OpenAI-compatible multi-model router (`OMNIROUTE_URL`) used by the harness and the fixer. Falls back to the local backend. |

The **smart model router** sends each task to the best fit:
- **Claude**: critical security fixes and deep refactors
- **Gemini**: quick fixes, tests and large contexts
- **Local models**: private and offline work, and authorized security testing (e.g. WhiteRabbitNeo on the tuned
  instance)

---

## 🧩 MCP server

Ollama Studio exposes an MCP endpoint (protocol version `2024-11-05`) at `/mcp`. `GET` lists the tools and `POST`
accepts JSON-RPC. The tools are:
- `ollama_list_models`, `ollama_chat`
- `codex_workspace_info`, `codex_read_file`, `codex_edit_file`, `codex_write_file`, `codex_run_command`,
  `codex_git_status`
- `gitlab_create_issue`

The endpoint is off by default. Enable it in settings or with `OLLAMA_STUDIO_MCP=1`. MCP file writes require `auto_edit` or `full` Codex permission; commands require `full` and remain subject to the command allowlist and sandbox.

---

## 🤗 Hugging Face models

Ollama can run any **GGUF** repository from Hugging Face:

1. **Just type a name.** If it is not in the Ollama library, the best GGUF match on Hugging Face is downloaded,
   using `Q4_K_M` when available. Set `OLLAMA_STUDIO_HF_AUTO=0` to choose manually instead.
2. **Search and choose a variant.** Hugging Face results appear next to Ollama's. Click **Variants** to choose
   the quantization:

   | Quantization | ~Size (7–8B) | Use when |
   | --- | --- | --- |
   | `Q4_K_M` | 4.5 GB | Default; good quality |
   | `Q5_K_M` | 5.5 GB | Slightly better quality |
   | `Q8_0` | 8 GB | Near-original quality |
   | `IQ3_XXS` / `Q3_K_M` | 3 GB | The model won't fit otherwise |

3. **Paste a URL or an `hf.co/owner/repo:QUANT` name.** A link to a `.gguf` file keeps its variant.

Only GGUF repositories work. Gated repositories are marked ⚠ and never downloaded automatically. `HF_TOKEN` is used
for search only. Set `OLLAMA_STUDIO_HF=0` to turn Hugging Face off.

---

## 🎓 AI training (fine-tuning)

Enable the tab with **⚙ Settings → AI training → Show in menu** (`OLLAMA_STUDIO_TRAIN_MENU=1`). Training is done by
[Soup](https://github.com/MakazhanAlpamys/Soup):

```bash
pip install "soup-cli[train]"    # Python 3.10–3.12; pulls in PyTorch (several GB)
```

| Step | What you do |
| --- | --- |
| **1. Data** | Write question and answer rows, point to a `.jsonl` file or paste JSONL. **✨ Create sample data** adds a demo set. The app validates the rows and estimates tokens. |
| **2. Model & method** | Pick a base model, a method (SFT, DPO or ORPO) and a hardware profile from *CPU only* to *24 GB+*. You can fine-tune the sliders and inspect the generated `soup.yaml`. The form is always validated before `soup.yaml` is written: control characters and Unicode line breaks are rejected, values are YAML-escaped, and the dataset path is always relative to the training folder. |
| **3. Train** | Live progress, loss curve and ETA. Training survives closing the tab. **■ Cancel** stops it. |
| **4. Use** | **📦 Add to Ollama** exports to GGUF and deploys the model as `soup-<name>`. |

Supported dataset formats are `alpaca`, `chatml`, `sharegpt` and `dpo`. Everything is stored in
`~/ollama-studio-training` (`soup.yaml`, `data/`, `runs/<name>/`). If the GPU runs out of memory, choose a smaller
model, a shorter context or a smaller-GPU profile.

---

## Recommended models

| Model | Name | Size | Good for |
| --- | --- | --- | --- |
| Llama 3.2 1B | `llama3.2:1b` | ~1.3 GB | Weak hardware, speed |
| Llama 3.2 3B | `llama3.2` | ~2.0 GB | Good all-round starter |
| Qwen 2.5 7B | `qwen2.5` | ~4.7 GB | Multilingual |
| Qwen 2.5 Coder 7B | `qwen2.5-coder` | ~4.7 GB | Codex and the harness on a single GPU |
| Gemma 2 2B | `gemma2:2b` | ~1.6 GB | Small and fast |
| DeepSeek-R1 7B | `deepseek-r1` | ~4.7 GB | Reasoning, math, code |
| LLaVA 7B | `llava` | ~4.7 GB | Images |

Rule of thumb: a model needs about its file size in free VRAM or RAM.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Page doesn't load from another computer | Check `systemctl status ollama-studio-web` and the firewall (`sudo ufw allow 8080/tcp`), and test `curl http://localhost:8080/` on the server. |
| "Ollama is not running" | Start it with `systemctl start ollama`, then check `curl http://localhost:11434/api/version`, or set `OLLAMA_URL` or `LLAMA_URL`. |
| Token prompt keeps appearing | Enter the same token that is set in the service. |
| Codex stops following instructions | Increase `OLLAMA_STUDIO_CODE_CTX`, or use a stronger coding model. |
| Codex won't run commands | Set `OLLAMA_STUDIO_CODE_RUN=1` and check the allowlist and permission level. |
| Harness finds nothing | Check the log for OmniRoute and local backend errors, install Bandit, Semgrep and Gitleaks, try the *Deep* profile. |
| Harness LLM calls time out | Prompts are larger when skills are on. Use a faster hunter model or the *Quick* profile, or turn off SecuritySkills. |
| Desktop: `no $DISPLAY` | You are on a headless machine. Use the web app. |
| Desktop: no `tkinter` | Install it (see [Desktop app](#️-desktop-app)). |
| Model pulled in a terminal is missing | Click **↻ Update**. |

---

## Agent skills (`.agents/`)

The repository contains a large library of [Agent Skills](https://agentskills.io) in `.agents/`. Codex and external agents such as Claude Code and Antigravity load them through
[`AGENTS.md`](AGENTS.md) and [`CODEX.md`](CODEX.md):
- specialised agents (`.agents/agents/`)
- skills (`.agents/skills/`)
- workflows (`.agents/workflows/`)
- rules (`.agents/rules/`)

A skill activates through a slash command (`/ponytail-audit`), trigger phrases ("run a security audit") or an
explicit request. Some highlights:

| Skill | Purpose |
| --- | --- |
| `ponytail` | "Lazy senior dev" mode: simplest solution, standard library first, smallest diff. |
| `ponytail-audit` / `ponytail-review` | Find over-engineering in the whole repository or in a diff. |
| `ponytail-debt` / `ponytail-gain` | Track deliberate shortcuts and measure savings. |
| `security-audit` | Guidance mode, or a full six-phase audit (recon, attack classes, verification, report). |

Project rules are in `.agents/rules/`. `ponytail.md` sets YAGNI and stdlib-first, `compile.md` covers the
environment and tests, `accounts.md` covers secrets, and `github.md` covers branches and PRs.

To add a skill, create `.agents/skills/<name>/SKILL.md` with `name` and `description` frontmatter.

---

## How it works

The web app is a small `http.server` application. At startup it bakes the UI (`studio/web/assets/`) into one page,
so the browser loads no external files except icon fonts. The server proxies calls to the model backends.

| Feature | Backend API |
| --- | --- |
| Status / models / running model | `GET /api/version`, `/api/tags`, `/api/ps` |
| Install / delete | `POST /api/pull` (streamed), `DELETE /api/delete` |
| Chat | `POST /api/chat` (Ollama) or `/v1/chat/completions` (llama-server, OmniRoute) |
| Model list | `ollama.com/library` (parsed HTML, cached 6 h) via `GET /api/library`, with `catalog.py` as fallback |
| Model search | the cached library + `ollama.com/search` + Hugging Face API |
| Unload / VRAM | `keep_alive: 0` on the instance that holds the model |
| GPU telemetry | `nvidia-smi`, `/proc`, llama-server metrics |

| Path | Purpose |
| --- | --- |
| `ollama_web.py` | Web app entry point |
| `ollama_studio.py` | Desktop app (tkinter) |
| `catalog.py`, `huggingface.py`, `soup_train.py` | Shared model catalog, Hugging Face helpers, training |
| `studio/config.py` | Settings registry (env + SQLite) |
| `studio/backends.py`, `runtime.py`, `sysinfo.py` | Backends, loaded models, system and GPU info |
| `studio/llama_bridge.py`, `antigravity_bridge.py`, `huggingface_bridge.py` | Backend bridges |
| `studio/websearch.py`, `memory.py`, `models.py`, `training.py`, `selfupdate.py`, `scheduler.py` | Chat services, training, updates, scheduled audits |
| `studio/codex/` | Agent: workspace, permissions, protocol, commands, sandbox, network policy, git, GitHub, GitLab, router, fixer, testing, skills |
| `studio/harness/` | Vulnerability Harness (`engine.py`), skill integration (`skills.py`, `security_skills/`, `security_skills_acs/`), CVSS v3.1, security overview |
| `studio/mcp/` | MCP server |
| `studio/web/` | Routing (`server.py`), `routes_*.py`, UI assets |
| `*.service` | systemd units: web app, one Ollama instance per GPU, tuned instance |

---

## Development & tests

This project is developed **test-first (TDD)**: every production change starts with a failing `unittest` test, bug
fixes start with a test that reproduces the bug, and untested code gets characterization tests (proven by mutation)
before it is changed. The full workflow is in [`.agents/rules/tdd.md`](.agents/rules/tdd.md).

```bash
python3 -m unittest discover -s tests                            # whole suite
python3 -m unittest tests.test_issue_fixer.SafeRepoPathTests     # one class while in the red/green loop
```

Coverage is measured with `coverage` (a dev-only tool; the app itself stays stdlib-only):

```bash
python3 -m pip install coverage
python3 -m coverage run -m unittest discover -s tests && python3 -m coverage report
```

CI runs the same suite (`.github/workflows/ci.yml`) and fails if total coverage drops below `fail_under` in
`.coveragerc`. That threshold is a ratchet: it only ever goes up. This repository also keeps a [graphify](CLAUDE.md) knowledge
graph; run `graphify update .` after code changes.

---

## License

MIT. See [LICENSE](LICENSE).

Third-party content:
- The SecuritySkills playbooks in `studio/harness/security_skills/` are © UnitOne.ai, MIT. See the
  [LICENSE](studio/harness/security_skills/LICENSE) file in that folder.
- The specialist skills in `studio/harness/security_skills_acs/` come from mukul975/Anthropic-Cybersecurity-Skills,
  Apache-2.0. See the [LICENSE](studio/harness/security_skills_acs/LICENSE) file in that folder.
- The skills in `studio/harness/security_skills_ccs/` come from
  [Claude-Code-CyberSecurity-Skill](https://github.com/Masriyan/Claude-Code-CyberSecurity-Skill), © 2025-2026 Riyan
  Pratama ("Masriyan" / "sudo3rs"), MIT. See the [LICENSE](studio/harness/security_skills_ccs/LICENSE) and
  [NOTICE](studio/harness/security_skills_ccs/NOTICE) files in that folder.
