#!/usr/bin/env python3
"""Adds FIFA Street to the Steam library of every Steam account on this
machine, as a non-Steam game that runs natively (no Proton), with its
artwork: the portrait and wide capsules, the hero and the icon.

    scripts/add-to-steam.py DIST ARTWORK

DIST is the game folder (with fifastreet.sh in it), ARTWORK the folder
steam_art drew (capsule.png, wide.png, hero.png, icon.png; a logo.png
there would go in too).
Running it again replaces the entry instead of adding a second one, and
does nothing when the entry and the images are already there.

A running Steam keeps the library in memory and writes it back when it
closes, so the entry goes in through Steam itself when it can: Decky Loader
opens Steam's debugging port (127.0.0.1:8080), and through it the entry is
added the way a Decky plugin adds one (SteamClient.Apps.AddShortcut), at
once and without a restart. Without Decky, a running Steam is closed first,
the entry written to shortcuts.vdf, and Steam started again.

Needs only Python's standard library (ArmadaOS's own python3 is enough).
"""
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

NAME = "FIFA Street"
# Images in Steam's grid folder, named after the shortcut's app id.
GRID = (("capsule.png", "{}p.png"), ("wide.png", "{}.png"), ("hero.png", "{}_hero.png"),
        ("logo.png", "{}_logo.png"), ("icon.png", "{}_icon.png"))

# shortcuts.vdf is Steam's binary KeyValues format.
MAP, STRING, INT32, END = 0x00, 0x01, 0x02, 0x08


def read_string(data: bytes, at: int) -> tuple[str, int]:
    end = data.index(b"\0", at)
    return data[at:end].decode("utf-8", errors="surrogateescape"), end + 1


def parse_vdf(data: bytes, at: int = 0) -> tuple[dict, int]:
    result: dict = {}
    while at < len(data):
        kind = data[at]
        at += 1
        if kind == END:
            return result, at
        key, at = read_string(data, at)
        if kind == MAP:
            result[key], at = parse_vdf(data, at)
        elif kind == STRING:
            result[key], at = read_string(data, at)
        elif kind == INT32:
            result[key] = struct.unpack_from("<i", data, at)[0]
            at += 4
        else:
            raise ValueError(f"unknown field type {kind} in shortcuts.vdf")
    return result, at


def dump_vdf(value: dict) -> bytes:
    out = bytearray()
    for key, item in value.items():
        name = key.encode("utf-8", errors="surrogateescape") + b"\0"
        if isinstance(item, dict):
            out += bytes([MAP]) + name + dump_vdf(item)
        elif isinstance(item, int):
            out += bytes([INT32]) + name + struct.pack("<i", item)
        else:
            out += bytes([STRING]) + name + str(item).encode("utf-8", errors="surrogateescape") + b"\0"
    return bytes(out) + bytes([END])


def app_id(exe: str, name: str) -> int:
    """The id Steam gives a non-Steam game, which its grid images are named
    after (unsigned; shortcuts.vdf stores it signed)."""
    return zlib.crc32((exe + name).encode("utf-8")) | 0x80000000


def steam_roots(home: Path) -> list[Path]:
    roots: list[Path] = []
    for candidate in (home / ".local/share/Steam", home / ".steam/steam",
                      home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        if (candidate / "userdata").is_dir() and all(candidate.resolve() != r.resolve() for r in roots):
            roots.append(candidate)
    return roots


def steam_pids() -> set[int]:
    """The Steam client processes of this user: ArmadaOS's ARM64
    client (steamrtarm64/steam), the x86 one under FEX (ubuntu12_32/steam) or
    its helpers. Told by the executable rather than the command line, which
    can be relative (./steam) after Steam restarts itself: a Steam that was
    missed keeps its own copy of the library and writes it back later,
    without the game."""
    names = {"steam", "steamwebhelper", "steamservice"}
    pids = set()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            exe = os.readlink(proc / "exe").removesuffix(" (deleted)")
            command = (proc / "cmdline").read_bytes().split(b"\0")[:2]
        except OSError:
            continue
        # FEX runs the x86 client: the executable is FEX, the client is in argv.
        if Path(exe).name in names or any(part.endswith((b"/steamrtarm64/steam", b"/ubuntu12_32/steam"))
                                          for part in command):
            pids.add(int(proc.name))
    return pids


def steam_running() -> bool:
    return bool(steam_pids())


def alive(pid: int) -> bool:
    """Whether a process still runs (an ended one waiting for its parent
    does not)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def close_steam() -> bool:
    """Closes a running Steam; True when it was running. Waits for the
    processes that ran when it was asked to close, not for no Steam at all:
    in SteamOS's Game Mode the session starts a new Steam right away. That
    one reads the library seconds later, after the entry is written."""
    pids = steam_pids()
    if not pids:
        return False
    if not shutil.which("steam"):
        sys.exit("error: Steam is running: close it and run this again")
    print("Closing Steam, so it keeps the new entry (it starts again afterwards)")
    subprocess.run(["steam", "-shutdown"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 90
    while any(alive(pid) for pid in pids):
        if time.monotonic() > deadline:
            sys.exit("error: Steam did not close: close it and run this again")
        time.sleep(0.2)
    return True


def field(entry: dict, key: str):
    """A field of a shortcut, whatever case Steam wrote its key in."""
    for k, v in entry.items():
        if k.lower() == key.lower():
            return v
    return None


def accounts_configs(home: Path) -> list[Path]:
    """The config folders of the accounts that signed in (not the anonymous 0)."""
    return [user / "config" for root in steam_roots(home) for user in sorted((root / "userdata").iterdir())
            if user.is_dir() and user.name.isdigit() and user.name != "0"]


def is_ours(entry: dict, exe: str) -> bool:
    return field(entry, "AppName") == NAME or field(entry, "Exe") == exe


def up_to_date(home: Path, dist: Path, artwork: Path) -> bool:
    """Whether every account already has the entry as add() writes it and
    the same images, so there is nothing to do (and no reason to close Steam)."""
    exe = f'"{dist / "fifastreet.sh"}"'
    unsigned = app_id(exe, NAME)
    configs = accounts_configs(home)
    for config in configs:
        path = config / "shortcuts.vdf"
        try:
            entries = [e for e in parse_vdf(path.read_bytes())[0].get("shortcuts", {}).values()
                       if isinstance(e, dict) and is_ours(e, exe)]
        except (OSError, ValueError, IndexError):
            return False
        wanted = {"appid": struct.unpack("<i", struct.pack("<I", unsigned))[0], "AppName": NAME, "Exe": exe,
                  "StartDir": f'"{dist}"', "icon": str(artwork / "icon.png")}
        if len(entries) != 1 or any(field(entries[0], k) != v for k, v in wanted.items()):
            return False
        for source, name in GRID:
            image = config / "grid" / name.format(unsigned)
            if (artwork / source).is_file() and (
                    not image.is_file() or image.read_bytes() != (artwork / source).read_bytes()):
                return False
    return bool(configs)


def add(home: Path, dist: Path, artwork: Path) -> int:
    """Writes the entry and the images for every account; returns how many."""
    exe = f'"{dist / "fifastreet.sh"}"'
    unsigned = app_id(exe, NAME)
    signed = struct.unpack("<i", struct.pack("<I", unsigned))[0]
    accounts = 0
    for config in accounts_configs(home):
        config.mkdir(parents=True, exist_ok=True)
        path = config / "shortcuts.vdf"
        shortcuts: dict = {}
        if path.is_file() and path.stat().st_size:
            shortcuts = parse_vdf(path.read_bytes())[0].get("shortcuts", {})
            backup = path.with_name("shortcuts.vdf.fifastreet-backup")
            if not backup.exists():
                shutil.copyfile(path, backup)
        entry = {
            "appid": signed, "AppName": NAME, "Exe": exe, "StartDir": f'"{dist}"',
            "icon": str(artwork / "icon.png"), "ShortcutPath": "", "LaunchOptions": "",
            "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0,
            "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0,
            "FlatpakAppID": "", "tags": {},
        }
        # An earlier FIFA Street entry is replaced, keeping what was set on
        # it in Steam (launch options, collections, last played).
        ours = [e for e in shortcuts.values() if is_ours(e, exe)]
        for key, value in (ours[0] if ours else {}).items():
            if key.lower() in ("appid", "appname", "exe", "startdir", "icon"):
                continue
            entry[next((k for k in entry if k.lower() == key.lower()), key)] = value
        entries = [e for e in shortcuts.values() if not is_ours(e, exe)] + [entry]
        temporary = path.with_name("shortcuts.vdf.tmp")
        temporary.write_bytes(dump_vdf({"shortcuts": {str(i): e for i, e in enumerate(entries)}}))
        temporary.replace(path)
        grid = config / "grid"
        grid.mkdir(exist_ok=True)
        for source, name in GRID:
            if (artwork / source).is_file():
                shutil.copyfile(artwork / source, grid / name.format(unsigned))
        accounts += 1
    return accounts


# --- Through Steam itself (Decky's debugging port) ------------------------------
# Decky Loader starts Steam with its Chromium debugger on this address; the
# library code (SteamClient) lives in the "SharedJSContext" page.
CEF = os.environ.get("ADD_TO_STEAM_CEF", "http://127.0.0.1:8080")
SHARED_CONTEXTS = ("SharedJSContext", "Steam Shared Context presented by Valve™", "Steam", "SP")
# SetCustomArtworkForApp's kinds for our images.
ART_KINDS = (("capsule.png", 0), ("hero.png", 1), ("logo.png", 2), ("wide.png", 3))
# Where the app id Steam gave the entry is kept, beside the start script.
RECORD = ".steam-entry.json"
SCRIPT = "fifastreet.sh"
# New images replace the ones on the entry (ours are the only ones it gets).
NEW_ART_REPLACES = True


def steam_page() -> "str | None":
    """The debugger address of Steam's shared page, or None (no Decky, or
    Steam not running)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(CEF + "/json", timeout=3) as response:
            pages = json.load(response)
    except (OSError, ValueError):
        return None
    for page in pages:
        url, title = page.get("url", ""), page.get("title", "")
        if title in SHARED_CONTEXTS and ("steamloopback.host/routes/" in url or "steamloopback.host/index.html" in url):
            return page.get("webSocketDebuggerUrl")
    return next((p.get("webSocketDebuggerUrl") for p in pages if p.get("title") == "SharedJSContext"), None)


def evaluate(page: str, expression: str, timeout: float = 30):
    """Runs a JavaScript expression (awaiting a promise) in a debugger page
    and returns its value: a minimal WebSocket client for one request."""
    address = urllib.parse.urlparse(page)
    with socket.create_connection((address.hostname, address.port or 80), timeout=timeout) as sock:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET {address.path} HTTP/1.1\r\nHost: {address.netloc}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = sock.recv(65536)
            if not chunk:
                raise ConnectionError("Steam closed the connection")
            buffer += chunk
        head, buffer = buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise ConnectionError("Steam refused the connection: " + head.split(b"\r\n", 1)[0].decode(errors="replace"))

        def read(size: int) -> bytes:
            nonlocal buffer
            while len(buffer) < size:
                chunk = sock.recv(65536)
                if not chunk:
                    raise ConnectionError("Steam closed the connection")
                buffer += chunk
            data, buffer = buffer[:size], buffer[size:]
            return data

        def send(opcode: int, payload: bytes) -> None:
            size = len(payload)
            header = bytes([0x80 | opcode])
            if size < 126:
                header += bytes([0x80 | size])
            elif size < 1 << 16:
                header += bytes([0x80 | 126]) + struct.pack(">H", size)
            else:
                header += bytes([0x80 | 127]) + struct.pack(">Q", size)
            mask = os.urandom(4)
            keystream = (mask * (size // 4 + 1))[:size]
            masked = (int.from_bytes(payload, "big") ^ int.from_bytes(keystream, "big")).to_bytes(size, "big")
            sock.sendall(header + mask + masked)

        send(1, json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
            "expression": expression, "awaitPromise": True, "returnByValue": True}}).encode())
        message = b""
        while True:
            first, second = read(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", read(8))[0]
            mask = read(4) if second & 0x80 else b""
            payload = read(size)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = first & 0x0F
            if opcode == 9:  # ping
                send(10, payload)
                continue
            if opcode == 8:
                raise ConnectionError("Steam closed the connection")
            message += payload
            if not first & 0x80:
                continue
            reply, message = json.loads(message), b""
            if reply.get("id") != 1:
                continue
            send(8, b"")
            result = reply.get("result", {})
            if "exceptionDetails" in result or "error" in reply:
                details = result.get("exceptionDetails", {})
                raise RuntimeError(details.get("exception", {}).get("description") or details.get("text")
                                   or str(reply.get("error")))
            return result.get("result", {}).get("value")


# Adds the entry through SteamClient, as a Decky plugin does. An entry of
# ours that Steam already has (the id recorded at the last run, or one in
# shortcuts.vdf) is updated in place, so what was set on it in Steam (launch
# options, collections, play time, artwork) stays; others of ours are removed.
ADD_JS = """(async (a) => {
  const apps = SteamClient.Apps, store = window.appStore;
  const there = (id) => !!(id && store && store.GetAppOverviewByAppID(id));
  let appid = a.ids.find(there), added = false;
  for (const id of a.ids) if (id !== appid && there(id)) apps.RemoveShortcut(id);
  if (!appid) {
    appid = await apps.AddShortcut(a.name, a.exe, a.dir, "");
    if (!appid) throw new Error("Steam did not add the game");
    added = true;
    if (a.options && typeof apps.SetAppLaunchOptions === "function") apps.SetAppLaunchOptions(appid, a.options);
  }
  apps.SetShortcutName(appid, a.name);
  apps.SetShortcutExe(appid, '"' + a.exe + '"');
  apps.SetShortcutStartDir(appid, '"' + a.dir + '"');
  if (added || a.newArt) {
    for (const [data, kind] of a.art) {
      try { await apps.SetCustomArtworkForApp(appid, data, "png", kind); } catch (e) { /* artwork is a nicety */ }
    }
  }
  return { appid, added };
})(%s)"""


def add_through_steam(page: str, home: Path, dist: Path, artwork: Path) -> bool:
    """Adds or updates the entry through Steam; True when it was added."""
    exe = dist / SCRIPT
    images = [(artwork / source, kind) for source, kind in ART_KINDS if (artwork / source).is_file()]
    stamp = hashlib.sha256(b"".join(path.read_bytes() for path, _ in images)).hexdigest()
    record = dist / RECORD
    try:
        recorded = json.loads(record.read_text())
    except (OSError, ValueError):
        recorded = {}
    ids, options = [], ""
    if isinstance(recorded.get("appid"), int):
        ids.append(recorded["appid"])
    for config in accounts_configs(home):
        try:
            entries = parse_vdf((config / "shortcuts.vdf").read_bytes())[0].get("shortcuts", {}).values()
        except (OSError, ValueError, IndexError):
            continue
        for entry in entries:
            if isinstance(entry, dict) and is_ours(entry, f'"{exe}"'):
                if isinstance(field(entry, "appid"), int) and field(entry, "appid") & 0xFFFFFFFF not in ids:
                    ids.append(field(entry, "appid") & 0xFFFFFFFF)
                options = options or field(entry, "LaunchOptions") or ""
    arguments = {"name": NAME, "exe": str(exe), "dir": str(dist), "options": options, "ids": ids,
                 "newArt": NEW_ART_REPLACES and recorded.get("stamp") != stamp,
                 "art": [[base64.b64encode(path.read_bytes()).decode(), kind] for path, kind in images]}
    result = evaluate(page, ADD_JS % json.dumps(arguments))
    if not isinstance(result, dict) or not isinstance(result.get("appid"), int):
        raise RuntimeError(f"unexpected answer from Steam: {result!r}")
    record.write_text(json.dumps({"appid": result["appid"], "stamp": stamp}) + "\n")
    return bool(result.get("added"))


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    dist, artwork = Path(argv[1]).resolve(), Path(argv[2]).resolve()
    if not (dist / "fifastreet.sh").is_file():
        sys.exit(f"error: {dist / 'fifastreet.sh'} is not there: build the game first")
    home = Path.home()
    if not steam_roots(home):
        sys.exit("error: Steam is not set up for this user: start it and sign in once")
    page = steam_page()
    if page:
        try:
            added = add_through_steam(page, home, dist, artwork)
            print(f"Added {NAME} to Steam, no restart needed" if added else f"{NAME} is in Steam (entry updated)")
            return 0
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Could not add {NAME} through Steam ({error}): writing Steam's files instead")
    if up_to_date(home, dist, artwork):
        print(f"{NAME} is already in Steam with its artwork")
        return 0
    restart = close_steam()
    try:
        accounts = add(home, dist, artwork)
    finally:
        # (Not when it started again by itself, as in Game Mode.)
        if restart and not steam_running():
            subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    if not accounts:
        sys.exit("error: no Steam account has signed in on this machine yet")
    print(f"Added {NAME} to Steam ({accounts} account{'s' if accounts > 1 else ''})"
          + (", which is starting again" if restart else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
