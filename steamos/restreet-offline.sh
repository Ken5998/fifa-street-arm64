#!/usr/bin/env bash
# Installs ReStreet, the PC port of FIFA Street (2012) by SamuelitoDaVila
# (https://github.com/samuelit0davila/fifa-street-pc-port), on an x86_64
# Linux handheld such as the ROG Ally or the Steam Deck with SteamOS, for
# offline play only, without opening ReStreet's own launcher window:
#
#   1. downloads the latest release's setup (checked against its .sha256) and
#      runs its headless install (--iso-install-test) through the Proton that
#      Steam already has, in ReStreet's own Wine prefix
#      (~/.local/share/restreet/prefix), as ReStreet's Linux launcher does;
#   2. puts ReStreet's Linux launcher in DIR/Linux (the game starts through it:
#      `restreet-launcher --play` starts the game without any window);
#   3. turns online play off: online.json (the online name, key and server) is
#      moved aside and the launcher's "Play online" switch is saved off, so the
#      game starts with no server, friends or rooms;
#   4. adds "FIFA Street" to Steam (Game Mode included), without artwork.
#
#   bash steamos/restreet-offline.sh ISO [DIR]
#
# ISO  your Xbox 360 disc image of FIFA Street (2012)
# DIR  where ReStreet goes (default ~/Games/ReStreet; about 12 GB)
#
# Environment:
#   RESTREET_PROTON=DIR    a Proton folder (with its `proton` script) instead of
#                          the one picked from Steam's
#   RESTREET_NAME=NAME     the name the setup asks for (3-15 letters); offline
#                          it is never sent anywhere (default Player)
#   RESTREET_ADD_TO_STEAM=0   skip the Steam entry
#
# Needs Proton 10.0 (or a GE-Proton10) installed in Steam: see "Proton" below.
# Run it in Desktop Mode, from Konsole. Running it again repairs or updates the
# install with the newest setup; saves and settings are kept by the setup.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/.." && pwd)"
iso="${1:?usage: restreet-offline.sh ISO [DIR]}"
dir="${2:-$HOME/Games/ReStreet}"
name="${RESTREET_NAME:-Player}"
# (RESTREET_RELEASE_API: another address for the release's JSON, for the tests)
RELEASE_API="${RESTREET_RELEASE_API:-https://api.github.com/repos/samuelit0davila/fifa-street-pc-port/releases/latest}"

step() { echo "==> $*"; }
fail() { echo "error: $*" >&2; exit 1; }
# A command that fails where nothing checks it ends the script: say where.
trap 'status=$?; echo "error: stopped at line $LINENO (exit status $status): $BASH_COMMAND" >&2' ERR

[ "$(uname -m)" = x86_64 ] || fail "ReStreet is a Windows x86_64 game run through Proton: this is for x86_64 handhelds (on ARM64 use this repository's native port)"
[ -f "$iso" ] || fail "$iso is not a file"
iso="$(cd "$(dirname "$iso")" && pwd)/$(basename "$iso")"
[[ "$name" =~ ^[A-Za-z0-9\ _-]{3,15}$ ]] || fail "RESTREET_NAME must be 3 to 15 letters, numbers, spaces, _ or -"
mkdir -p "$dir"
dir="$(cd "$dir" && pwd)"
case "$dir" in *[!A-Za-z0-9/._\ -]*) fail "choose a folder whose path has only plain letters, numbers, spaces, . _ and - ($dir)" ;; esac
free="$(df -PB1 "$dir" | awk 'NR == 2 { print $4 }')"
if [ -n "$free" ] && [ "$free" -lt $((12 * 1024 * 1024 * 1024)) ] && [ ! -f "$dir/Binaries/fifastreet.exe" ]; then
    fail "ReStreet needs about 12 GB free in $dir, there are $((free / 1024 / 1024 / 1024)) GB"
fi

# --- Proton ------------------------------------------------------------------
step "Finding Steam and Proton"
steam=""
for candidate in "$HOME/.local/share/Steam" "$HOME/.steam/steam" "$HOME/.steam/root"; do
    if [ -d "$candidate/steamapps" ]; then steam="$(cd "$candidate" && pwd -P)"; break; fi
done
[ -n "$steam" ] || fail "Steam is not set up for this user: start it and sign in once"
libraries=("$steam")
if [ -f "$steam/steamapps/libraryfolders.vdf" ]; then
    # (Steam's own folder is listed there too: each library once.)
    while IFS= read -r library; do
        if [ -d "$library/steamapps" ]; then
            library="$(cd "$library" && pwd -P)"
            case " ${libraries[*]} " in *" $library "*) ;; *) libraries+=("$library") ;; esac
        fi
    done < <(sed -n 's/^[[:space:]]*"path"[[:space:]]*"\(.*\)"[[:space:]]*$/\1/p' "$steam/steamapps/libraryfolders.vdf")
fi
# The Proton builds installed. ReStreet's launcher, which starts the game,
# runs Proton inside Steam Linux Runtime 3.0 "sniper" (app 1628350), so only a
# Proton whose toolmanifest.vdf asks for that runtime works: Proton 10.0, a
# GE-Proton10 and older. Proton 11 and the current Experimental, and
# GE-Proton11, ask for Steam Linux Runtime 4.0 (app 4183110) and fail in sniper
# (GE-Proton11's protonfixes needs a newer Python than sniper has).
# (Each test is an if: a plain `test && print` failing on the last folder
# would fail the whole pipeline under pipefail, and end the script silently.)
SNIPER_APPID=1628350
installed_protons() {
    local tool base
    for tool in "$steam"/compatibilitytools.d/*/ /usr/share/steam/compatibilitytools.d/*/; do
        if [ -f "$tool/proton" ]; then printf '%s\n' "${tool%/}"; fi
    done
    for base in "${libraries[@]}"; do
        for tool in "$base"/steamapps/common/*/; do
            if [ -f "$tool/proton" ]; then printf '%s\n' "${tool%/}"; fi
        done
    done
    return 0
} 2>/dev/null
runtime_of() {  # the Steam Linux Runtime app a Proton asks for (empty: none named)
    sed -n 's/.*"require_tool_appid"[[:space:]]*"\([0-9]*\)".*/\1/p' "$1/toolmanifest.vdf" 2>/dev/null | head -1
    return 0
}
proton="${RESTREET_PROTON:-}"
if [ -z "$proton" ]; then
    compatible=()
    while IFS= read -r tool; do
        runtime="$(runtime_of "$tool")"
        if [ -z "$runtime" ] || [ "$runtime" = "$SNIPER_APPID" ]; then
            compatible+=("$tool")
            echo "  usable: $(basename "$tool")"
        else
            echo "  skipped: $(basename "$tool") (needs Steam Linux Runtime app $runtime, ReStreet's launcher uses sniper)"
        fi
    done < <(installed_protons)
    # Best first: Valve's Proton (Experimental while it is still a 10, then
    # the numbered ones), then GE, then the rest; newest first in each.
    if [ ${#compatible[@]} -gt 0 ]; then
        proton="$(printf '%s\n' "${compatible[@]}" | awk '{
            n = tolower($0); sub(/.*\//, "", n)
            rank = n ~ /experimental/ ? 0 : n ~ /^proton [0-9]/ ? 1 : n ~ /ge-proton|proton-ge/ ? 2 : 3
            print rank "\t" $0 }' | sort -t$'\t' -k1,1n -k2,2Vr | head -1 | cut -f2 || true)"
    fi
fi
[ -n "$proton" ] && [ -f "$proton/proton" ] ||
    fail "no Proton that works with ReStreet's launcher is installed: in Steam, open the Library, show Tools, install \"Proton 10.0\" and run this again (Proton 11, Experimental and GE-Proton11 need a newer runtime than the launcher uses)"
echo "Proton: $proton"
sniper=""
for base in "${libraries[@]}"; do
    if [ -f "$base/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point" ]; then
        sniper="$base/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point"; break
    fi
done
[ -z "$sniper" ] || echo "Steam Linux Runtime: $(dirname "$sniper")"

# ReStreet's own prefix, the one its launcher plays with.
prefix="$HOME/.local/share/restreet/prefix"
[ ! -d "$(dirname "$dir")/prefix-restreet" ] || prefix="$(dirname "$dir")/prefix-restreet"
mkdir -p "$prefix"
[ -e "$prefix/pfx" ] || ln -s . "$prefix/pfx"

# Runs a Windows program through Proton, as ReStreet's launcher does.
run_windows() {
    local exe="$1"; shift
    local runner=("$proton/proton" waitforexitandrun)
    [ -z "$sniper" ] || runner=("$sniper" --verb=waitforexitandrun -- "$proton/proton" waitforexitandrun)
    (cd "$(dirname "$exe")" && env STEAM_COMPAT_DATA_PATH="$prefix" STEAM_COMPAT_CLIENT_INSTALL_PATH="$steam" \
        SteamAppId=0 SteamGameId=0 WINEPREFIX="$prefix" "${runner[@]}" "$exe" "$@")
}

# --- The setup ---------------------------------------------------------------
step "Getting the latest ReStreet release"
cache="$HOME/.cache/restreet"
mkdir -p "$cache"
release="$(curl -fsSL --retry 3 -H 'Accept: application/vnd.github+json' -H 'User-Agent: restreet-offline' "$RELEASE_API")" ||
    fail "could not reach GitHub: connect to the internet and try again"
asset() {  # the download URL of the release's asset whose name ends with $1
    printf '%s' "$release" | python3 -c '
import json, sys
release = json.load(sys.stdin)
urls = [a["browser_download_url"] for a in release.get("assets", []) if a["name"].endswith(sys.argv[1])]
print(urls[0] if urls else "")' "$1"
}
tag="$(printf '%s' "$release" | python3 -c 'import json, sys; print(json.load(sys.stdin)["tag_name"])')"
setup_url="$(asset -Setup.exe)"
sha_url="$(asset -Setup.exe.sha256)"
linux_url="$(asset Linux-launcher.tar.gz)"
[ -n "$setup_url" ] && [ -n "$sha_url" ] || fail "ReStreet $tag has no setup in its release"
[ -n "$linux_url" ] || fail "ReStreet $tag has no Linux launcher in its release"
echo "ReStreet $tag"
setup="$cache/$(basename "$setup_url")"
expected="$(curl -fsSL --retry 3 "$sha_url" | awk '{ print tolower($1); exit }')"
if [ ! -f "$setup" ] || [ "$(sha256sum "$setup" | cut -d' ' -f1)" != "$expected" ]; then
    echo "Downloading $(basename "$setup")"
    curl -fL --retry 3 -o "$setup.part" "$setup_url"
    [ "$(sha256sum "$setup.part" | cut -d' ' -f1)" = "$expected" ] || { rm -f "$setup.part"; fail "the setup download is damaged: try again"; }
    mv "$setup.part" "$setup"
fi

# The headless install writes "[NN%] step" lines to <DIR>.iso-install-test.log
# and ends with OK or "ERROR: ...". It gets Windows paths: first Wine's Z:
# (the whole file system), as ReStreet's Linux launcher passes them. The setup
# checks the free space of the path's drive, and Z: is "/": on SteamOS that is
# the small system partition, so the check fails ("Not enough free space on
# that drive"). Then the disc's and the install's folders become drives of
# their own, R: and W:, whose free space is the home partition's. (Not S: or
# T:: Proton deletes those two at every start, unless a Steam game asks for
# them.)
log="$dir.iso-install-test.log"
install() {
    local iso_win="$1" dir_win="$2" pid status last
    rm -f "$log"
    echo "Disc: $iso_win"
    echo "Folder: $dir_win"
    run_windows "$setup" --iso-install-test "$iso_win" "$dir_win" "$name" > "$cache/setup-output.log" 2>&1 &
    pid=$!
    until [ -f "$log" ] || ! kill -0 "$pid" 2>/dev/null; do sleep 1; done
    if [ -f "$log" ]; then tail -n +1 -F --pid="$pid" "$log" 2>/dev/null; fi
    status=0
    wait "$pid" || status=$?
    last="$(grep -v '^[[:space:]]*$' "$log" 2>/dev/null | tail -1 | tr -d '\r' || true)"
    case "$last" in
        ERROR:*) echo "The setup stopped: ${last#ERROR:}"; return 1 ;;
    esac
    [ -f "$dir/Binaries/fifastreet.exe" ] && [ -f "$dir/Game/default.xex" -o -f "$dir/GameData/default.xex" ] && return 0
    [ -f "$log" ] || echo "The setup wrote no log: it did not find the folder $dir_win"
    echo "The setup ended without installing the game (exit status $status; Proton's output: $cache/setup-output.log)"
    return 1
}
windows_path() { printf '%s' "$1" | sed 's#/#\\#g'; }
step "Installing ReStreet from your disc with the setup (5 to 15 minutes)"
if ! install "Z:$(windows_path "$iso")" "Z:$(windows_path "$dir")"; then
    [ -d "$prefix/dosdevices" ] || fail "Proton did not start the setup: see $cache/setup-output.log"
    step "Trying again with the folders as drives R: and W:"
    ln -sfn "$(dirname "$iso")" "$prefix/dosdevices/r:"
    ln -sfn "$(dirname "$dir")" "$prefix/dosdevices/w:"
    install "R:\\$(basename "$iso")" "W:\\$(basename "$dir")" ||
        fail "the setup could not install ReStreet: see $log and $cache/setup-output.log"
fi

# --- The Linux launcher --------------------------------------------------------
step "Putting ReStreet's Linux launcher in $dir/Linux"
unpack="$(mktemp -d)"
trap 'rm -rf "$unpack"' EXIT
curl -fL --retry 3 -o "$unpack/linux.tar.gz" "$linux_url"
mkdir "$unpack/files"
tar -xzf "$unpack/linux.tar.gz" -C "$unpack/files"
launcher="$(find "$unpack/files" -type f -name restreet-launcher | head -1)"
[ -n "$launcher" ] || fail "the Linux launcher download has no restreet-launcher in it"
rm -rf "$dir/Linux.new"
cp -a "$(dirname "$launcher")" "$dir/Linux.new"
chmod +x "$dir/Linux.new/restreet-launcher"
rm -rf "$dir/Linux"
mv "$dir/Linux.new" "$dir/Linux"

# --- Offline only ---------------------------------------------------------------
step "Turning online play off"
for file in "$dir/online.json" "$dir/Binaries/online.json"; do
    if [ -f "$file" ]; then
        mv -f "$file" "$file.offline"
        echo "Moved aside: $file (rename it back to play online)"
    fi
done
python3 - "$dir/linux-settings.json" "$proton" "$prefix" <<'PY'
import json, sys
from pathlib import Path
path, proton, prefix = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
try:
    settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
except (OSError, ValueError):
    settings = {}
settings.setdefault("fields", {})
settings.setdefault("toggles", {})["onlineMode"] = False
settings["proton"] = proton
settings["prefix"] = prefix
path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
print(f"Launcher settings: online off, {Path(proton).name}, prefix {prefix}")
PY

# --- Start script and Steam ------------------------------------------------------
mkdir -p "$dir/steam"
cat > "$dir/steam/fifastreet.sh" <<SCRIPT
#!/usr/bin/env bash
# Starts FIFA Street (ReStreet $tag) offline through ReStreet's Linux launcher,
# without its window. Written by fifa-street-arm64's steamos/restreet-offline.sh.
exec '$dir/Linux/restreet-launcher' --root '$dir' --play "\$@"
SCRIPT
chmod +x "$dir/steam/fifastreet.sh"
echo "Start script: $dir/steam/fifastreet.sh"
if [ "${RESTREET_ADD_TO_STEAM:-1}" = 1 ]; then
    step "Adding FIFA Street to Steam"
    mkdir -p "$dir/steam/artwork"
    # Steam keeps its non-Steam games in memory and writes them back when it
    # closes, so the entry goes in with Steam closed. If Steam does not close,
    # the game is still installed: say how to add it by hand.
    python3 "$repo/scripts/add-to-steam.py" "$dir/steam" "$dir/steam/artwork" ||
        echo "FIFA Street was not added to Steam. Add it yourself: in Steam (Desktop Mode), Add a Game > Add a Non-Steam Game > Browse, pick $dir/steam/fifastreet.sh, and leave Proton off for it (the script runs Proton itself)."
fi
echo "FIFA Street (ReStreet $tag) is ready, offline. Play it from Steam; settings: $dir/Linux/restreet-launcher --root '$dir' (online stays off)."
