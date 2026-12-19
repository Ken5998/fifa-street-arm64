#!/usr/bin/env bash
# Runs steamos/restreet-offline.sh against a made-up ReStreet release (a
# stand-in setup and Linux launcher served as file:// URLs), a stand-in Proton
# whose `proton` plays the setup's headless install, a fake disc and a made-up
# Steam folder, then checks the install, online off, the start script and
# the Steam entry. A second run checks the retry with drives R: and W: when
# the setup refuses Z: paths (Proton deletes S: and T: at every start).
#
#   tests/steamos_offline_test.sh
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL $*"; exit 1; }
ok() { echo "ok   $*"; }
[ "$(uname -m)" = x86_64 ] || { echo "skipped: the script is for x86_64"; exit 0; }

home="$work/home"
steam="$home/.local/share/Steam"
mkdir -p "$steam/steamapps/common" "$steam/userdata/7/config" "$work/release" "$work/discs"
# As on a Steam Deck: other tools and games beside Proton, and a library on an
# SD card that is not there now.
mkdir -p "$steam/steamapps/common/Steamworks Shared" "$steam/steamapps/common/SteamLinuxRuntime_sniper" \
    "$steam/compatibilitytools.d/not-a-proton"
cat > "$steam/steamapps/libraryfolders.vdf" <<VDF
"libraryfolders"
{
	"0"
	{
		"path"		"$steam"
	}
	"1"
	{
		"path"		"/run/media/mmcblk0p1"
	}
}
VDF
# Proton 11, Experimental and GE-Proton11 ask for Steam Linux Runtime 4.0,
# which ReStreet's launcher does not use: never run. Proton 10.0 asks for sniper.
manifest() { printf '"manifest"\n{\n  "version" "2"\n  "commandline" "/proton %%verb%%"\n  "require_tool_appid" "%s"\n}\n' "$1"; }
for tool in "$steam/steamapps/common/Proton - Experimental" "$steam/steamapps/common/Proton 11.0" \
        "$steam/compatibilitytools.d/GE-Proton11-16-x86_64"; do
    mkdir -p "$tool"
    manifest 4183110 > "$tool/toolmanifest.vdf"
    printf '#!/usr/bin/env bash\necho "%s must not run" >&2\nexit 99\n' "$(basename "$tool")" > "$tool/proton"
    chmod +x "$tool/proton"
done
# Proton: "proton waitforexitandrun SETUP --iso-install-test ISO DIR NAME" with Windows paths.
proton="$steam/steamapps/common/Proton 10.0"
mkdir -p "$proton"
manifest 1628350 > "$proton/toolmanifest.vdf"
cat > "$proton/proton" <<'PROTON'
#!/usr/bin/env bash
[ "$1" = waitforexitandrun ] || exit 2
shift
setup="$1"; shift
[ "$1" = --iso-install-test ] || exit 3
prefix="$STEAM_COMPAT_DATA_PATH"
mkdir -p "$prefix/dosdevices"
# As Proton does when no Steam game asks for them.
rm -f "$prefix/dosdevices/s:" "$prefix/dosdevices/t:"
echo "$@" >> "$prefix/setup-calls"
unix() {  # Z:\a\b -> /a/b; R:\x -> dosdevices/r:/x
    local p="${1//\\//}" letter
    letter="$(printf '%s' "${p:0:1}" | tr 'A-Z' 'a-z')"
    if [ "$letter" = z ]; then printf '%s' "${p:2}"; else printf '%s' "$(readlink -f "$prefix/dosdevices/$letter:")${p:2}"; fi
}
iso="$(unix "$2")" dir="$(unix "$3")"
log="$dir.iso-install-test.log"
if [ -n "${FAKE_REFUSE_Z:-}" ] && [ "${3:0:1}" = Z ]; then
    printf '[1%%] Checking\nERROR: Not enough free space on Z:\n' > "$log"; exit 1
fi
[ -f "$iso" ] || { echo "ERROR: no disc at $iso" > "$log"; exit 1; }
mkdir -p "$dir/Binaries" "$dir/Game"
printf '[10%%] Extracting the disc\n[100%%] Done\nOK\n' > "$log"
touch "$dir/Binaries/fifastreet.exe" "$dir/Game/default.xex"
printf '{"name": "%s", "server": "1.2.3.4", "key": ""}\n' "$4" | tee "$dir/online.json" > "$dir/Binaries/online.json"
PROTON
chmod +x "$proton/proton"

printf 'MZ fake setup\n' > "$work/release/ReStreet-2.1.5-Setup.exe"
sha256sum "$work/release/ReStreet-2.1.5-Setup.exe" | sed "s#$work/release/##" > "$work/release/ReStreet-2.1.5-Setup.exe.sha256"
mkdir -p "$work/stage/Linux"
printf '#!/usr/bin/env bash\necho "launcher $*"\n' > "$work/stage/Linux/restreet-launcher"
chmod +x "$work/stage/Linux/restreet-launcher"
tar -C "$work/stage" -czf "$work/release/ReStreet-Linux-launcher.tar.gz" Linux
cat > "$work/release.json" <<JSON
{"tag_name": "v2.1.5-online-beta", "assets": [
  {"name": "ReStreet-2.1.5-Setup.exe", "browser_download_url": "file://$work/release/ReStreet-2.1.5-Setup.exe"},
  {"name": "ReStreet-2.1.5-Setup.exe.sha256", "browser_download_url": "file://$work/release/ReStreet-2.1.5-Setup.exe.sha256"},
  {"name": "ReStreet-Linux-launcher.tar.gz", "browser_download_url": "file://$work/release/ReStreet-Linux-launcher.tar.gz"}]}
JSON
iso="$work/discs/FIFA Street (USA).iso"
truncate -s 10M "$iso"
# (No Steam debugging port: the Steam entry is written to shortcuts.vdf.)
export HOME="$home" RESTREET_RELEASE_API="file://$work/release.json" ADD_TO_STEAM_CEF="http://127.0.0.1:9"

out="$(bash "$repo/steamos/restreet-offline.sh" "$iso" 2>&1)" || { echo "$out"; fail "the install"; }
dir="$home/Games/ReStreet"
prefix="$home/.local/share/restreet/prefix"
[ -f "$dir/Binaries/fifastreet.exe" ] && ok "the setup installs into ~/Games/ReStreet" || fail "no install: $out"
grep -qF -- "Z:${iso//\//\\} Z:${dir//\//\\} Player" "$prefix/setup-calls" && ok "the setup gets Z: paths and a name" ||
    fail "setup arguments: $(cat "$prefix/setup-calls")"
[ -L "$prefix/pfx" ] && ok "the prefix has pfx pointing at itself" || fail "pfx"
[ ! -e "$dir/online.json" ] && [ ! -e "$dir/Binaries/online.json" ] && [ -f "$dir/online.json.offline" ] &&
    ok "online.json moved aside" || fail "online.json: $(ls "$dir" "$dir/Binaries")"
python3 -c 'import json, sys; s = json.load(open(sys.argv[1])); assert s["toggles"]["onlineMode"] is False and s["proton"].endswith("Proton 10.0"), s' \
    "$dir/linux-settings.json" && ok "Play online saved off, with the Proton used" || fail "settings: $(cat "$dir/linux-settings.json")"
[ -x "$dir/Linux/restreet-launcher" ] && ok "the Linux launcher is in DIR/Linux" || fail "launcher"
[ "$("$dir/steam/fifastreet.sh" -x)" = "launcher --root $dir --play -x" ] && ok "the start script plays through the launcher" ||
    fail "start script: $("$dir/steam/fifastreet.sh")"
grep -qaF "$dir/steam/fifastreet.sh" "$steam/userdata/7/config/shortcuts.vdf" && ok "FIFA Street is in Steam" || fail "Steam entry"
grep -q '\[100%\] Done' <<< "$out" && ok "the setup's progress is shown" || fail "progress: $out"

# The setup refuses Z: paths: the folders become drives R: and W:.
other="$home/Other Games/ReStreet"
out="$(FAKE_REFUSE_Z=1 RESTREET_ADD_TO_STEAM=0 bash "$repo/steamos/restreet-offline.sh" "$iso" "$other" 2>&1)" ||
    { echo "$out"; fail "the retry"; }
[ -f "$other/Binaries/fifastreet.exe" ] && grep -qF 'R:\FIFA Street (USA).iso W:\ReStreet Player' "$prefix/setup-calls" &&
    [ "$(readlink "$prefix/dosdevices/w:")" = "$home/Other Games" ] && ok "Z: refused: installs through R: and W:" ||
    fail "retry: $out $(cat "$prefix/setup-calls")"
grep -q 'skipped: GE-Proton11-16-x86_64 (needs Steam Linux Runtime app 4183110' <<< "$out" &&
    ok "Protons for Steam Linux Runtime 4.0 are skipped and named" || fail "skipped Protons: $out"
[ "$(grep -c 'usable: Proton 10.0' <<< "$out")" = 1 ] && ok "each Steam library is looked at once" || fail "libraries: $out"

# Steam's entry cannot be written (Steam did not close, here shortcuts.vdf is
# not a file): the game is installed all the same, with how to add it by hand.
config="$steam/userdata/7/config"
mv "$config/shortcuts.vdf" "$work/shortcuts.vdf" && mkdir "$config/shortcuts.vdf"
out="$(bash "$repo/steamos/restreet-offline.sh" "$iso" "$other" 2>&1)" || { echo "$out"; fail "a failed Steam entry ended the script"; }
grep -q "Add a Non-Steam Game > Browse, pick $other/steam/fifastreet.sh" <<< "$out" && grep -q 'is ready, offline' <<< "$out" &&
    ok "no Steam entry: the install ends and says how to add it" || fail "Steam entry failure: $out"
rmdir "$config/shortcuts.vdf" && mv "$work/shortcuts.vdf" "$config/shortcuts.vdf"

# Only Protons for Steam Linux Runtime 4.0: asks for Proton 10.0.
mv "$proton" "$work/proton-10-away"
if out="$(bash "$repo/steamos/restreet-offline.sh" "$iso" "$home/Third" 2>&1)"; then fail "ran without a usable Proton"; fi
grep -q 'install "Proton 10.0"' <<< "$out" && ok "without a usable Proton it asks for Proton 10.0" || fail "no Proton: $out"
echo "all checks passed"
