# Dev setup (fresh macOS)

Everything a frontend dev needs on a clean Mac, beyond the ricing in `Brewfile`.
Nothing here needs a backup — it all comes from installers or `gh auth login`.

## Step by step (fresh Mac)

Do these in order. Each step depends on the previous one.

**1. Finish macOS setup** — create the single user account, sign in to iCloud, and set up your password
manager (you'll need it for `gh auth login` and the GPG key backup).

**2. Xcode Command Line Tools** — this is what installs `git`, `clang`, and `make`. Open Terminal.app and run:

```bash
xcode-select --install
```

A dialog pops up → click **Install** and wait for it to finish (a few minutes). Verify with:

```bash
git --version        # should print "git version 2.x (Apple Git-...)"
xcode-select -p      # should print /Library/Developer/CommandLineTools
```

**3. Clone the dotfiles and run the ricing setup** — installs Homebrew, then everything in `Brewfile`
(AeroSpace, SketchyBar, JankyBorders, Orca, iTerm2, Raycast, Spotify, fonts), and links `~/.zshrc` + `~/.config/*`:

```bash
git clone https://github.com/0xFrann/dotfiles.git ~/dotfiles && cd ~/dotfiles && ./setup.sh
```

Close Terminal.app and open **iTerm2** from here on (new shell → linked `.zshrc` is active, `brew` is on PATH).

**4. Dev tooling** — paste the [one-liner](#the-one-liner) below. It ends with `gh auth login`: pick
*GitHub.com → HTTPS → Login with a web browser*, account `0xFrann`.

**5. New terminal** — quit and reopen iTerm2 so `nvm`, `bun`, and `opencode` are on PATH. Check:

```bash
node -v && pnpm -v && bun -v && gh auth status
```

**6. Open Docker Desktop once** from `/Applications` to finish installing the `docker` CLI.

**7. Optional: GPG commit signing** — follow the [GPG section](#gpg-commit-signing) below.

**8. Get your repos back:**

```bash
mkdir -p ~/dev && gh repo clone 0xFrann/cv ~/Documents/cv
```

**9. Sign in to Raycast, Orca, Claude Code (`claude`)** and pick a theme with `scripts/switch-theme.sh`.

## Programs

### Core (daily drivers)

| Package | Install | Why |
|---|---|---|
| git | Xcode CLT (`xcode-select --install`) | already on macOS once CLT is installed |
| zsh + oh-my-zsh | macOS default + curl installer | shell; config lives in `zsh/.zshrc` |
| `gh` | brew | GitHub auth; also acts as git credential helper |
| `nvm` + Node 24 | brew + `nvm install 24` | node version manager |
| `pnpm` | brew | package manager |
| `corepack` / yarn | ships with Node, `corepack enable` | yarn 1.x when a repo needs it |
| `bun` | curl installer | fast runtime / package manager |
| `uv` | brew | Python + tools, replaces pyenv |
| `jq`, `yq` | brew | JSON / YAML in the terminal |
| `mkcert` | brew | local HTTPS certs for dev servers |
| `typst` | brew | build the CV (`0xFrann/cv`) |
| `gnupg` + `pinentry-mac` | brew | commit signing (see GPG section) |
| Orca | cask (already in `Brewfile`) | IDE for coding agents |
| Visual Studio Code | cask `visual-studio-code` | second editor |
| iTerm2 | cask (already in `Brewfile`) | terminal |
| Docker Desktop | cask `docker-desktop` | containers (`docker`, `docker compose`, `kubectl`) |
| Google Chrome, Firefox | casks | testing browsers |
| Figma | cask `figma` | design handoff |
| Claude Code | cask `claude-code` | `claude` CLI |
| OpenCode | curl installer | `opencode` CLI |

### Optional (on demand)

| Package | Install | When |
|---|---|---|
| `watchman` | brew | React Native / Metro / Jest watch mode |
| `microsoft-openjdk` | cask | Android builds (React Native) |
| `ffmpeg` | brew | convert screen recordings / video |
| `pandoc` | brew | markdown ↔ docx/pdf |
| `act` | brew | run GitHub Actions locally |
| `ncdu` | brew | find what's eating the disk |
| `fastfetch` | brew | system info banner |
| Foundry (`forge`, `anvil`, `cast`) | `curl -L https://foundry.paradigm.xyz \| bash && foundryup` | web3 work |
| Rust (`rustup`, `cargo`) | `curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \| sh` | web3 / native tooling |
| AWS CLI | `brew install awscli` | if a job needs it |
| Ollama | `brew install --cask ollama` | local LLMs |
| Xcode | App Store | iOS Simulator, full toolchain (CLT alone is enough for web) |

Not brought back (one-off leftovers): aria2, cabextract, cdrtools, chntpw, wimlib, cmatrix, sl, gource, gradle,
guile, gobject-introspection, jpeg, librsvg, poppler, llama.cpp, openssl@1.1, pyenv + python@3.9/3.11, cleardisk, Warp.

## The one-liner

Installs **core + optional** (everything above except Foundry / Rust / AWS / Ollama / Xcode — those are on-demand).
Run it after `./setup.sh`, then open a new terminal.

```bash
brew install gh nvm pnpm uv jq yq mkcert typst gnupg pinentry-mac watchman ffmpeg pandoc act ncdu fastfetch && brew install --cask visual-studio-code docker-desktop google-chrome firefox figma claude-code microsoft-openjdk && sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" "" --unattended --keep-zshrc && curl -fsSL https://bun.sh/install | bash && curl -fsSL https://opencode.ai/install | bash && source /opt/homebrew/opt/nvm/nvm.sh && nvm install 24 && nvm alias default 24 && corepack enable && gh auth login
```

Core only (skip the optionals):

```bash
brew install gh nvm pnpm uv jq yq mkcert typst gnupg pinentry-mac && brew install --cask visual-studio-code docker-desktop google-chrome firefox figma claude-code && sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" "" --unattended --keep-zshrc && curl -fsSL https://bun.sh/install | bash && curl -fsSL https://opencode.ai/install | bash && source /opt/homebrew/opt/nvm/nvm.sh && nvm install 24 && nvm alias default 24 && corepack enable && gh auth login
```

Notes:
- `--keep-zshrc` stops oh-my-zsh from overwriting the linked `~/.zshrc`.
- The bun / opencode installers try to append to `~/.zshrc`; the linked zshrc already has their PATH lines, so delete any duplicate they add.
- Docker Desktop needs to be opened once from `/Applications` to finish installing its CLI symlinks.

## Git identity

`git/config` is linked to `~/.config/git/config`, which git reads natively (no `~/.gitconfig` needed).
It sets `user.name = 0xFrann`, `user.email = francomdalmasso@gmail.com`, `init.defaultBranch = main`.
`gh auth login` adds the credential helper on top.

## GPG commit signing

`zsh/.zshrc` already exports `GPG_TTY=$(tty)` — that's the line that lets gpg-agent open the passphrase prompt
in the right terminal. Everything else:

```bash
# 1. Generate a key (pick: (9) ECC sign+encrypt → Curve 25519 → expiry 2y → name 0xFrann, email francomdalmasso@gmail.com)
gpg --full-generate-key

# 2. Grab the key id (the part after "ed25519/" on the "sec" line)
gpg --list-secret-keys --keyid-format long

# 3. Register the key globally, but leave signing OFF by default
git config --global user.signingkey <KEYID>
git config --global commit.gpgsign false
git config --global tag.gpgsign false

# ...then opt in per project, inside repos that actually warrant a signature:
#   git config commit.gpgsign true

# 4. Use the macOS pinentry, and do NOT cache the passphrase (see note below)
cat > ~/.gnupg/gpg-agent.conf <<'EOF'
pinentry-program /opt/homebrew/bin/pinentry-mac
default-cache-ttl 0
max-cache-ttl 0
EOF
gpgconf --kill gpg-agent

# 5. Add the public key to GitHub → Settings → SSH and GPG keys → New GPG key
gpg --armor --export <KEYID> | pbcopy

# 6. Verify
echo test | gpg --clearsign            # should prompt once, then succeed
git commit --allow-empty -m "test signing" && git log --show-signature -1
```

If a commit ever fails with `gpg failed to sign the data`, it's almost always a missing `GPG_TTY` (open a new
terminal) or a dead agent (`gpgconf --kill gpg-agent`).

**Why the passphrase is not cached, and not in the Keychain.** pinentry-mac offers a "Save in Keychain"
checkbox, and gpg-agent offers a cache TTL. Either one means gpg-agent will hand the passphrase over
silently to *any* process running as your user — a script, a CI runner, an AI agent, a malicious
`postinstall` — so commits can be signed as you with no involvement on your part. With `cache-ttl 0` and
no Keychain entry, every signature has to be approved at a GUI prompt, which is the point: a signature
should mean a human agreed to it. Verify nothing is stored with:

```bash
security find-generic-password -s "GnuPG"     # should report: could not be found
gpg-connect-agent 'keyinfo --list' /bye       # the field after the 3rd '-' should be '-', not '1'
```

### Backing up the key

Losing the secret key means losing the ability to sign as this identity, and with a non-expiring key the
revocation certificate is the only way to retire it. So keep an encrypted copy off this machine.

**Where that copy lives is deliberately not recorded here — this repo is public, and naming the location
would tell an attacker where to aim.** Keep that detail in your own encrypted notes.

Export the three pieces:

```bash
gpg --armor --export-secret-keys <KEYID> > secret-key.asc        # already passphrase-protected
gpg --armor --export <KEYID>             > public-key.asc
cp ~/.gnupg/openpgp-revocs.d/<FINGERPRINT>.rev revocation-cert.rev
```

Then:

- Put them inside an encrypted container — e.g. `hdiutil create -encryption AES-256 -stdinpass
  -srcfolder <dir> backup.dmg` — never as bare files in cloud storage.
- **Prove the container is actually encrypted** before trusting it: an empty password must be rejected
  (`printf '' | hdiutil attach -stdinpass -nomount -readonly backup.dmg` should fail). A tool that
  silently accepts an empty password produces a backup that looks fine and protects nothing.
- **Prove it restores**, in a scratch keyring that can't touch your real one, and check the fingerprint:

  ```bash
  GNUPGHOME=$(mktemp -d) gpg --import secret-key.asc
  ```

- Keep the container's password somewhere other than the container.
- Keep `revocation-cert.rev` separate from `secret-key.asc` — one retires the key, the other is the key.

Restore later with:

```bash
gpg --import secret-key.asc && gpg --edit-key <KEYID> trust   # → 5 → quit
```
