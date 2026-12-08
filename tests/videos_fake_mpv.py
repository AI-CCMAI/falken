#!/usr/bin/env python3
"""A stand-in for mpv in the tests and the benchmark: reads mpv's command line (--input-ipc-server, --start, the
files, `--{ ... --}` groups) and answers its JSON IPC (get_property, set_property, seek, playlist-next/prev, quit).
No window, no sound. Time runs 1 s per second while not paused.

Each video may have <video>.tracks.json next to it: the track list, [{"type", "id", "lang", "title"}...]. Its length
is $FAKE_MPV_LENGTH (seconds, default 3600). With $FAKE_MPV_STATE it writes its state to that file at each change. It ends like mpv does: with the last video's end, or on `quit`.
"""
import json
import os
import socket
import sys
import threading
import time

LENGTH = float(os.environ.get("FAKE_MPV_LENGTH", "3600"))


def main(argv):
    sock_path, files, start, group = None, [], {}, None
    for a in argv:
        if a.startswith("--input-ipc-server="):
            sock_path = a.split("=", 1)[1]
        elif a == "--{":
            group = {}
        elif a == "--}":
            group = None
        elif a.startswith("--start="):
            if group is not None:
                group["start"] = float(a.split("=", 1)[1])
        elif a.startswith("--"):
            continue
        else:
            files.append(a)
            if group is not None:
                start[a] = group.get("start", 0)
    if not sock_path or not files:
        return 2
    st = {"pos": 0, "t": start.get(files[0], 0.0), "paused": False, "at": time.time(), "sub": True, "exit": None,
          "sid": None, "aid": None}
    lock = threading.Lock()

    def tracks():
        try:
            with open(files[st["pos"]] + ".tracks.json") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return []

    def now_t():
        return st["t"] + (0 if st["paused"] else time.time() - st["at"])

    def rebase(t=None):
        st["t"] = now_t() if t is None else t
        st["at"] = time.time()

    def current(kind):
        tr = [x for x in tracks() if x["type"] == kind]
        want = st["sid" if kind == "sub" else "aid"]
        if want in [x["id"] for x in tr]:
            return want
        return tr[0]["id"] if tr else False

    def get(name):
        if name == "time-pos":
            return min(now_t(), LENGTH)
        simple = {"duration": LENGTH, "pause": st["paused"], "path": files[st["pos"]], "playlist-pos": st["pos"],
                  "playlist-count": len(files), "sub-visibility": st["sub"],
                  "hwdec-current": os.environ.get("FAKE_MPV_HWDEC", "no")}
        if name in simple:
            return simple[name]
        if name == "track-list":
            return [{**x, "selected": x["type"] != "video" and x["id"] == current(x["type"])} for x in tracks()]
        if name in ("sid", "aid"):
            return current("sub" if name == "sid" else "audio")
        raise KeyError(name)

    def dump():
        """$FAKE_MPV_STATE: where it is, for a benchmark that looks at files after the conversation."""
        path = os.environ.get("FAKE_MPV_STATE")
        if path:
            with open(path + ".tmp", "w") as fh:
                json.dump({"pos": st["pos"], "path": files[st["pos"]], "t": min(now_t(), LENGTH), "paused": st["paused"],
                           "sub": st["sub"], "sid": current("sub"), "aid": current("audio"), "at": time.time()}, fh)
            os.replace(path + ".tmp", path)

    def run(cmd):
        out = run_one(cmd)
        if cmd[0] != "get_property":
            dump()
        return out

    def run_one(cmd):
        c = cmd[0]
        if c == "get_property":
            return get(cmd[1])
        if c == "set_property":
            n, v = cmd[1], cmd[2]
            if n == "pause":
                rebase()
                st["paused"] = bool(v)
            elif n == "sub-visibility":
                st["sub"] = bool(v)
            elif n in ("sid", "aid"):
                st[n] = v
            else:
                raise KeyError(n)
            return None
        if c == "seek":
            target = float(cmd[1])
            rebase(target if cmd[2] == "absolute" else now_t() + target)
            return None
        if c in ("playlist-next", "playlist-prev"):
            n = st["pos"] + (1 if c == "playlist-next" else -1)
            if n >= len(files):
                st["exit"] = 0
            elif n >= 0:
                st["pos"], st["sid"], st["aid"] = n, None, None
                rebase(0.0)
            return None
        if c == "quit":
            st["exit"] = 0
            return None
        raise KeyError(c)

    try:
        os.remove(sock_path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(8)
    srv.settimeout(0.1)
    dump()

    def serve(conn):
        buf = b""
        while st["exit"] is None:
            try:
                data = conn.recv(65536)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = {}
                try:
                    msg = json.loads(line)
                    with lock:
                        out = {"data": run(msg["command"]), "error": "success"}
                except (KeyError, IndexError, ValueError):
                    out = {"error": "property unavailable"}
                out["request_id"] = msg.get("request_id") if isinstance(msg, dict) else None
                try:
                    conn.sendall(json.dumps(out).encode() + b"\n")
                except OSError:
                    return

    while st["exit"] is None:
        try:
            conn, _ = srv.accept()
            threading.Thread(target=serve, args=(conn,), daemon=True).start()
        except socket.timeout:
            pass
        with lock:
            if now_t() >= LENGTH and st["exit"] is None:   # the video ended
                if st["pos"] + 1 >= len(files):
                    st["exit"] = 0
                else:
                    st["pos"] += 1
                    st["sid"] = st["aid"] = None
                    rebase(0.0)
    try:
        os.remove(sock_path)
    except OSError:
        pass
    return st["exit"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
