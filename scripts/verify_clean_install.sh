#!/usr/bin/env bash
#
# Clean-room verification: does drunken-guild work for someone who is not us?
#
# Every check here runs in a scratch HOME and a scratch DRUNKEN_HOME, with the
# environment wiped, from a directory unrelated to any project. That matters
# because every failure in MCP-ARCHITECTURE.md §1 was invisible on a developer
# machine — the config the servers needed happened to be lying around, so the
# code looked correct right up until someone else ran it.
#
# Nothing here touches your real ~/.drunken, your registry, or any project.
#
# Usage:  ./scripts/verify_clean_install.sh
#
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d)"
FAKE_HOME="$WORK/home"
STATE="$WORK/state"
PROJECT="$WORK/sample-project"
BIN=""
EXE=""          # ".exe" for a Windows venv, set once the venv exists (DG-585)
EXTRA_ENV=()    # what a wiped environment still needs on Windows (DG-585)

PASS=0
FAIL=0

cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

say()  { printf '\n\033[1m== %s\033[0m\n' "$1"; }
ok()   { PASS=$((PASS+1)); printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m  %s\n' "$1"; }

# Run a command in a wiped environment with scratch HOME/DRUNKEN_HOME.
clean_run() {
  env -i \
    HOME="$FAKE_HOME" \
    PATH="$BIN:/usr/bin:/bin:/usr/sbin:/sbin" \
    DRUNKEN_HOME="$STATE" \
    ${EXTRA_ENV[@]+"${EXTRA_ENV[@]}"} \
    "$@" 2>&1
}

check_contains() {  # description, needle, haystack
  if printf '%s' "$3" | grep -qF -- "$2"; then ok "$1"; else
    bad "$1"; printf '        expected to contain: %s\n' "$2"
  fi
}

check_absent() {
  if printf '%s' "$3" | grep -qF -- "$2"; then
    bad "$1"; printf '        should NOT contain: %s\n' "$2"
  else ok "$1"; fi
}

mkdir -p "$FAKE_HOME" "$PROJECT"

# ---------------------------------------------------------------------------
say "0. Install into a throwaway environment"
# ---------------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1; then
  echo "  uv is required: https://docs.astral.sh/uv/getting-started/installation/"
  exit 2
fi

VENV="$WORK/venv"
uv venv "$VENV" >/dev/null 2>&1

# DG-585: a Windows venv keeps its executables in Scripts/ with an .exe suffix,
# a POSIX one in bin/ with none. Hard-coding bin/ made every Windows run report
# "install failed" while the Linux CI job passed, so ask the venv what it made.
if [ -d "$VENV/Scripts" ] && [ ! -d "$VENV/bin" ]; then
  BIN="$VENV/Scripts"
  EXE=".exe"
  # `env -i` also wipes what a Windows process needs to start and to find a
  # home: Python reads USERPROFILE, not HOME, for `~`, and without SYSTEMROOT
  # or TEMP parts of the standard library fail. Point them at the scratch room.
  mkdir -p "$WORK/tmp"
  win_tmp="$(cygpath -w "$WORK/tmp")"
  EXTRA_ENV=(
    "SYSTEMROOT=${SYSTEMROOT:-${SystemRoot:-C:\\Windows}}"
    "USERPROFILE=$(cygpath -w "$FAKE_HOME")"
    "TEMP=$win_tmp"
    "TMP=$win_tmp"
  )
else
  BIN="$VENV/bin"
fi
echo "        bin directory: $BIN (executable suffix: '${EXE}')"

# Install from an export of HEAD, not from the working tree.
#
# DG-355 is why. `pyproject.toml` still listed `src/service` as a package after
# the directory was retired, and this script reported a clean install anyway --
# because the directory was still there on the developer's disk, empty apart
# from a `__pycache__` that `git rm` does not remove. setuptools found a package
# directory, the build succeeded, and the check that exists to catch exactly
# this said 20 passed. CI, checking out fresh, failed on the first install.
#
# A clean room cannot be the room you have been working in. The untracked
# leftovers are the whole point: what everyone else gets is HEAD.
SOURCE="$REPO"
SOURCE_NOTE="the working tree"
if HEAD_SHA="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null)"; then
  SOURCE="$WORK/export"
  mkdir -p "$SOURCE"
  if git -C "$REPO" archive HEAD | tar -x -C "$SOURCE" 2>/dev/null; then
    SOURCE_NOTE="HEAD ($HEAD_SHA), untracked files excluded"
  else
    SOURCE="$REPO"
    SOURCE_NOTE="the working tree (export failed)"
  fi
fi

install_log="$(VIRTUAL_ENV="$VENV" uv pip install -q "$SOURCE" 2>&1)"

# Every console script a later step runs, so a missing one fails here by name
# instead of as a confusing "command not found" three sections later.
missing=""
for script in drunken-doctor drunken-init drunken-install drunken-hook drunken-jira-mcp; do
  [ -x "$BIN/$script$EXE" ] || missing="$missing $script$EXE"
done
if [ -z "$missing" ]; then ok "installed from $SOURCE_NOTE"; else
  bad "install failed: missing in $BIN:$missing"
  printf '%s\n' "$install_log" | tail -n 12
  exit 1
fi

python_version="$("$BIN/python$EXE" -c 'import sys;print(".".join(map(str,sys.version_info[:2])))')"
echo "        python $python_version"

# ---------------------------------------------------------------------------
say "0b. The wheel ships only what it declares"
# ---------------------------------------------------------------------------
# DG-363. A stale, gitignored build/lib/ left over from before a module was
# retired gets copied wholesale into a wheel built with `--wheel`: that flag
# skips the sdist step and builds in place from the source tree, so
# setuptools' install_lib copies whatever is sitting in build/lib/ regardless
# of what is declared today.
#
# Plain `uv build` (sdist, then wheel built from a *fresh copy* of it) does
# NOT see this -- the sdist never contains the stale, gitignored build/lib/
# in the first place, so it reports a false "clean" on exactly the tree this
# step exists to catch. A review of this script's first version caught it
# doing exactly that; `--wheel` is required, not a preference.
#
# Built from a COPY under $WORK, never from $REPO directly -- `--wheel`
# writes build/lib/ and *.egg-info into whatever directory it runs in, and
# this step must leave the operator's real checkout untouched. The copy
# starts from $SOURCE (already a git-archive export of HEAD, built above)
# plus $REPO's own build/ directory if one exists, so a locally-stale
# build/lib/ is exactly what gets exercised.
if [ "$SOURCE" = "$REPO" ]; then
  # The git-archive export above failed, same as the install step's own
  # fallback. Building `--wheel` directly in $REPO would write build/lib/
  # and *.egg-info into the operator's real checkout, so this step is
  # skipped rather than risking that -- same choice section 0 already made.
  bad "skipped: no HEAD export to build the wheel from"
else
  wheel_source="$SOURCE"
  if [ -d "$REPO/build" ]; then
    cp -r "$REPO/build" "$wheel_source/build" 2>/dev/null
  fi

  wheel_dir="$WORK/wheel"
  mkdir -p "$wheel_dir"
  build_log="$(cd "$wheel_source" && uv build --wheel --out-dir "$wheel_dir" 2>&1)"
  wheel_file="$(ls "$wheel_dir"/*.whl 2>/dev/null | head -n1)"

  if [ -z "$wheel_file" ]; then
    bad "wheel build failed"
    printf '%s\n' "$build_log" | tail -n 12
  else
    contents_out="$("$BIN/python$EXE" "$REPO/scripts/check_wheel_contents.py" "$wheel_file" 2>&1)"
    if [ $? -eq 0 ]; then
      ok "wheel ships only its declared top-level modules"
    else
      bad "wheel ships an undeclared module"
      printf '%s\n' "$contents_out"
    fi
  fi
fi

# ---------------------------------------------------------------------------
say "1. Nothing configured — does it explain itself?"
# ---------------------------------------------------------------------------
out="$(clean_run "$BIN/drunken-doctor$EXE")"
status=$?

check_contains "reports the missing registry"        "No registry at" "$out"
check_contains "tells the user the exact fix"        "drunken-init"   "$out"
[ "$status" -ne 0 ] && ok "exits non-zero when something is broken" \
                    || bad "exited 0 despite a failure"

# The §1.3 regression: paths must not resolve inside the installed venv.
check_absent "no path resolves inside the venv"      "site-packages"  "$out"
check_contains "state directory comes from the env"  "DRUNKEN_HOME"   "$out"

# ---------------------------------------------------------------------------
say "2. Follow the printed instruction — does setup actually complete?"
# ---------------------------------------------------------------------------
out="$(clean_run "$BIN/drunken-init$EXE" --project sample --path "$PROJECT")"

check_contains "drunken-init registers the project"  "registered      : sample" "$out"
check_contains "writes a v2 registry"                "schema v2"                "$out"

if [ -f "$STATE/projects.json" ]; then ok "registry file created"; else bad "no registry written"; fi

if [ "$EXE" = ".exe" ]; then
  # DG-585: NTFS has no mode bits -- Git Bash's stat prints 755 for every
  # directory whatever its ACL says. Owner-only there means what
  # core.paths._secure_windows_path sets: inheritance removed, and no ACE for
  # anyone outside the owner. Read the ACL itself, independently of that code.
  acl="$(icacls "$(cygpath -w "$STATE")" 2>&1)"
  if [ $? -ne 0 ]; then
    bad "could not read the ACL of $STATE"; printf '%s\n' "$acl"
  elif printf '%s' "$acl" | grep -qF '(I)'; then
    bad "state directory still inherits ACL entries"; printf '%s\n' "$acl"
  elif printf '%s' "$acl" | grep -qiE 'Everyone|BUILTIN\\Users|Authenticated Users'; then
    bad "state directory is open to other users"; printf '%s\n' "$acl"
  else
    ok "state directory is owner-only (NTFS ACL, no inherited entries)"
  fi
else
  # GNU stat first, BSD second. The other order silently misreports on Linux:
  # `stat -f` there means "filesystem status", which succeeds and prints
  # something entirely different, so the `||` fallback never fires.
  perms="$(stat -c '%a' "$STATE" 2>/dev/null || stat -f '%Lp' "$STATE" 2>/dev/null)"
  case "$perms" in
    700)          ok  "state directory is owner-only (700)" ;;
    [0-7][0-7][0-7]) bad "state directory is $perms, expected 700" ;;
    *)            bad "could not read permissions of $STATE (stat returned: $perms)" ;;
  esac
fi

# DG-584: doctor's other advice — `drunken-install hook --apply`, the step GETTING_STARTED.md
# lists — registers the PreToolUse deny floor; without it safety.floor_hook fails, as it should.
out="$(clean_run "$BIN/drunken-install$EXE" hook --apply)"
check_contains "hook --apply registers the deny floor" "PreToolUse hook" "$out"

out="$(clean_run "$BIN/drunken-doctor$EXE" --offline)"
status=$?
[ "$status" -eq 0 ] && ok "doctor is clean after following its own advice" \
                    || { bad "doctor still failing after setup"; printf '%s\n' "$out"; }

# ---------------------------------------------------------------------------
say "3. A token must not be able to enter the registry"
# ---------------------------------------------------------------------------
out="$(clean_run "$BIN/drunken-init$EXE" --project sample \
        --jira-url https://example.atlassian.net \
        --jira-email someone@example.com \
        --jira-project-key SAMPLE \
        --jira-credential 'ATATT3xFfGF0-EXAMPLE-NOT-A-REAL-TOKEN')"

check_contains "a bare token is rejected"       "no scheme"      "$out"
check_absent   "the rejection does not echo it" "ATATT3xFfGF0-EXAMPLE" "$out"
check_absent   "and it was not written to disk" "ATATT3xFfGF0" "$(cat "$STATE/projects.json")"

out="$(clean_run "$BIN/drunken-init$EXE" --project sample \
        --jira-url https://example.atlassian.net \
        --jira-email someone@example.com \
        --jira-project-key SAMPLE \
        --jira-credential 'env://SAMPLE_JIRA_TOKEN')"
check_contains "a reference is accepted" "registered" "$out"
check_contains "and stored as a reference" "env://SAMPLE_JIRA_TOKEN" "$(cat "$STATE/projects.json")"

# ---------------------------------------------------------------------------
say "4. A bad credential must fail loudly, not look like an empty board"
# ---------------------------------------------------------------------------
# Points at a host that cannot answer, which is enough to prove the check runs
# and reports rather than silently returning nothing.
out="$(env -i HOME="$FAKE_HOME" PATH="$BIN:/usr/bin:/bin" DRUNKEN_HOME="$STATE" \
        ${EXTRA_ENV[@]+"${EXTRA_ENV[@]}"} \
        SAMPLE_JIRA_TOKEN="not-a-real-token" \
        "$BIN/drunken-doctor$EXE" --project sample 2>&1)"
status=$?

check_contains "the credential resolved from its reference" "env://SAMPLE_JIRA_TOKEN" "$out"
[ "$status" -ne 0 ] && ok "an unusable Jira credential is a failure" \
                    || bad "an unusable credential was reported as fine"
check_absent "the token itself never appears" "not-a-real-token" "$out"

# ---------------------------------------------------------------------------
say "5. The MCP servers start for a host that knows nothing about us"
# ---------------------------------------------------------------------------
# §1.1: they used to crash during import, so the host saw no tools at all and
# no error anywhere. Starting with zero config is the whole point — the agent
# needs to be able to call a tool and be *told* what is missing.
for server in drunken-jira-mcp; do
  # The server logs to its own stderr, which the client inherits, so only the
  # last line is ours.
  count="$(clean_run "$BIN/python$EXE" - "$BIN/$server$EXE" <<'PY' | tail -n1
import asyncio, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main() -> None:
    async with stdio_client(StdioServerParameters(command=sys.argv[1])) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            print(len((await session.list_tools()).tools))

try:
    asyncio.run(main())
except Exception as exc:
    print(f"ERROR {type(exc).__name__}: {exc}")
PY
)"
  case "$count" in
    ''|*[!0-9]*) bad "$server did not hand-shake ($count)" ;;
    *)           ok  "$server hand-shakes with zero config ($count tools)" ;;
  esac
done

# ---------------------------------------------------------------------------
say "Result"
# ---------------------------------------------------------------------------
printf '  %d passed, %d failed\n\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
