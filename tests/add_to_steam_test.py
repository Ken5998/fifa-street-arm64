#!/usr/bin/env python3
"""Checks scripts/add-to-steam.py against a made-up Steam folder: the entry
is added next to the existing ones, a second run replaces it instead of
adding another (keeping launch options set in Steam), the artwork lands in
the grid folder under the shortcut's app id, and a run with nothing new to
write leaves Steam alone. Steam itself is never started or closed here:
a stand-in (a copy of sleep named steam) checks that closing waits for the
Steam that ran, not for no Steam at all (SteamOS's Game Mode starts a new
one right away). A stand-in for Steam's debugging port (as Decky opens it)
checks the entry added through Steam itself, with no restart.

    python3 tests/add_to_steam_test.py
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
repo = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("add_to_steam", repo / "scripts/add-to-steam.py")
steam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(steam)

failures = 0


def check(ok: bool, what: str) -> None:
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    home, dist, artwork = root / "home", root / "dist", root / "artwork"
    dist.mkdir()
    (dist / "fifastreet.sh").write_bytes(b"")
    artwork.mkdir()
    for name, _ in steam.GRID:
        (artwork / name).write_bytes(name.encode())
    config = home / ".local/share/Steam/userdata/123456/config"
    config.mkdir(parents=True)
    (home / ".local/share/Steam/userdata/0").mkdir()  # the anonymous account
    other = {"appid": -12345, "AppName": "Pinyon Shift", "Exe": '"/games/pinyon"', "StartDir": '"/games"',
             "IsHidden": 0, "tags": {"0": "favorite"}}
    (config / "shortcuts.vdf").write_bytes(steam.dump_vdf({"shortcuts": {"0": other}}))

    check(not steam.up_to_date(home, dist, artwork), "something to do before the first run")
    check(steam.add(home, dist, artwork) == 1, "one account updated, the anonymous one skipped")
    check(steam.add(home, dist, artwork) == 1, "and again")
    data = (config / "shortcuts.vdf").read_bytes()
    parsed, end = steam.parse_vdf(data)
    check(end == len(data), "shortcuts.vdf parses to its end")
    entries = list(parsed["shortcuts"].values())
    check(len(entries) == 2, "two entries after two runs: the other game and FIFA Street")
    check(entries[0] == other, "the other game is unchanged")
    entry = entries[1]
    exe = f'"{dist.resolve() / "fifastreet.sh"}"'
    check(entry["AppName"] == "FIFA Street" and entry["Exe"] == exe and entry["StartDir"] == f'"{dist.resolve()}"',
          "FIFA Street runs fifastreet.sh from its folder")
    expected = zlib.crc32((exe + "FIFA Street").encode()) | 0x80000000
    check(struct.pack("<i", entry["appid"]) == struct.pack("<I", expected), "app id is Steam's crc32 of exe and name")
    grid = config / "grid"
    check(all((grid / name.format(expected)).read_bytes() == source.encode() for source, name in steam.GRID),
          "the five images are in the grid folder under that id")
    check((config / "shortcuts.vdf.fifastreet-backup").read_bytes() ==
          steam.dump_vdf({"shortcuts": {"0": other}}), "the original shortcuts.vdf is backed up once")
    check(steam.dump_vdf(parsed) == data, "parse and dump round-trip")

    check(steam.up_to_date(home, dist, artwork), "nothing to do after a run, so Steam is not closed")
    parsed["shortcuts"]["1"]["LaunchOptions"] = "IR3_SHADER_DEBUG= %command%"
    parsed["shortcuts"]["1"]["LastPlayTime"] = 1760000000
    (config / "shortcuts.vdf").write_bytes(steam.dump_vdf(parsed))
    check(steam.up_to_date(home, dist, artwork), "launch options and play time set by Steam are not a change")
    (artwork / "hero.png").write_bytes(b"a new hero")
    check(not steam.up_to_date(home, dist, artwork), "a new image is")
    steam.add(home, dist, artwork)
    entries = list(steam.parse_vdf((config / "shortcuts.vdf").read_bytes())[0]["shortcuts"].values())
    check(len(entries) == 2 and entries[1]["LaunchOptions"] == "IR3_SHADER_DEBUG= %command%"
          and entries[1]["LastPlayTime"] == 1760000000, "replacing the entry keeps what Steam set on it")
    check((grid / f"{expected}_hero.png").read_bytes() == b"a new hero", "and writes the new image")
    check(steam.up_to_date(home, dist, artwork), "after which there is nothing to do again")

    # Through Steam's debugging port: a stand-in plays Steam's shared page.
    live: set[int] = set()
    calls: list[dict] = []

    def serve(connection: socket.socket) -> None:
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(65536)
            head, data = data.split(b"\r\n\r\n", 1)
            request = head.decode().split("\r\n")
            if request[0].startswith("GET /json "):
                body = json.dumps([
                    {"title": "Steam Big Picture Mode", "url": "https://steamloopback.host/index.html?bigpicture"},
                    {"title": "SharedJSContext", "url": "https://steamloopback.host/routes/library/home",
                     "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/SHARED"}]).encode()
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                   + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
                return
            key = next(line.split(":", 1)[1].strip() for line in request if line.lower().startswith("sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                               b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")

            def read(size: int) -> bytes:
                nonlocal data
                while len(data) < size:
                    data += connection.recv(65536)
                chunk, data = data[:size], data[size:]
                return chunk
            first, second = read(2)
            size = second & 0x7F
            size = struct.unpack(">H", read(2))[0] if size == 126 else struct.unpack(">Q", read(8))[0] if size == 127 else size
            mask = read(4)
            message = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(read(size))))
            expression = message["params"]["expression"]
            arguments = json.loads(expression[expression.rindex("})(") + 3:-1])
            calls.append(arguments)
            appid = next((i for i in arguments["ids"] if i in live), None)
            live.difference_update(i for i in arguments["ids"] if i != appid)
            added = appid is None
            if added:
                appid = 3123456789
                live.add(appid)
            value = {"appid": appid, "added": added}
            reply = json.dumps({"id": message["id"], "result": {"result": {"type": "object", "value": value}}}).encode()
            connection.sendall(bytes([0x81, 126]) + struct.pack(">H", len(reply)) + reply)

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]

    def accept_all() -> None:
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            serve(connection)
    threading.Thread(target=accept_all, daemon=True).start()
    steam.CEF = f"http://127.0.0.1:{port}"
    os.environ["HOME"] = str(home)
    live.add(expected)  # the entry written to shortcuts.vdf above is in Steam

    def run() -> str:
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            steam.main(["add-to-steam.py", str(dist), str(artwork)])
        return printed.getvalue()
    out = run()
    first_call = calls[-1] if calls else {}
    check("entry updated" in out and live == {expected},
          "with Decky's port the entry Steam has is updated in place (what was set on it stays)")
    check(first_call.get("exe") == str(dist.resolve() / "fifastreet.sh") and first_call.get("dir") == str(dist.resolve())
          and first_call.get("ids") == [expected] and first_call.get("newArt") is True
          and sorted(kind for _, kind in first_call.get("art", [])) == [0, 1, 2, 3],
          "with its folder and four images")
    check(json.loads((dist / ".steam-entry.json").read_text())["appid"] == expected, "its id is kept")
    out = run()
    check("entry updated" in out and calls[-1]["ids"][0] == expected and calls[-1]["newArt"] is False,
          "a second run finds it by that id, with no images to send again")
    live.clear()  # removed in Steam
    out = run()
    check("no restart needed" in out and live == {3123456789} and calls[-1]["options"] == "IR3_SHADER_DEBUG= %command%",
          "once removed in Steam, it is added again, with the launch options it had")
    check(json.loads((dist / ".steam-entry.json").read_text())["appid"] == 3123456789, "and the new id is kept")
    server.close()

# Game Mode: "steam -shutdown" ends the running Steam and the session starts
# a new one at once. Closing must return once the old one is gone.
with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    client = root / "Steam/ubuntu12_32/steam"
    client.parent.mkdir(parents=True)
    shutil.copy(shutil.which("sleep"), client)
    old = subprocess.Popen([str(client), "300"])
    newpid = root / "new.pid"
    (root / "bin").mkdir()
    (root / "bin/steam").write_text(f"""#!/bin/sh
[ "$1" = -shutdown ] || exit 2
kill {old.pid}
'{client}' 300 > /dev/null 2>&1 < /dev/null &
echo $! > '{newpid}'
""")
    (root / "bin/steam").chmod(0o755)
    os.environ["PATH"] = f"{root / 'bin'}:{os.environ['PATH']}"
    check(old.pid in steam.steam_pids(), "a client named steam counts as Steam")
    started = time.monotonic()
    closed = steam.close_steam()
    old.wait()
    check(closed and time.monotonic() - started < 10, "closing waits only for the Steam that ran")
    for _ in range(50):
        if newpid.exists() and newpid.read_text().strip():
            break
        time.sleep(0.1)
    new_steam = int(newpid.read_text())
    check(steam.steam_running(), "the Steam the session started again is seen (so it is not started twice)")
    os.kill(new_steam, 15)

print("all checks passed" if not failures else "SOME CHECKS FAILED")
sys.exit(1 if failures else 0)
