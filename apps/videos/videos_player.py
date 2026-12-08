"""Videos' player: starts mpv full screen with the videos in queue.json and keeps where each one was left.

It is the only part of the application that outlives a command (like Music's). It is started by videos_app.py (a
systemd user unit, or a process of its own session) and ends when mpv ends: the last video ended, "stop", or the
user closed the window. The application talks to mpv itself, through its IPC socket; this process only looks at mpv
now and then, to remember the place of the video being watched (positions.json) and to leave the trace.

Its folder ($VIDEOS_STATE) holds:
  queue.json   {"paths": [...], "start": seconds for the first one}     (written by the application)
  final.json   {"path", "t", "d"}: the exact place, left by a stop (written by the application)
  status.json  {"pid", "queue", "sock", "at"}                           (written here)
  mpv-<hex>.sock   mpv's IPC socket (each player has its own name, and removes only that)

mpv is the program in the image (BR2_PACKAGE_MPV): VIDEOS_MPV (a JSON list, the command and its first arguments)
replaces it. Hardware decoding is asked for as "auto-safe" (VA-API where the machine has it, else software). No
streaming and no downloads: only the files in the queue, and mpv reads nothing from any configuration.
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import videos_common as common  # noqa: E402

POLL = 0.5               # seconds between looks at mpv
SAVE_EVERY = 5.0         # seconds between writes of the place


def mpv_argv(queue, start, sock):
    prefix = json.loads(os.environ["VIDEOS_MPV"]) if os.environ.get("VIDEOS_MPV") else ["mpv"]
    argv = prefix + ["--no-config", "--fullscreen", "--force-window=yes", "--hwdec=auto-safe", "--no-terminal",
                     "--ytdl=no", "--load-scripts=no", "--access-references=no", "--keep-open=no",
                     "--audio-display=no", "--sub-auto=exact", "--demuxer-max-bytes=64MiB",
                     "--audio-client-name=Falken", "--wayland-app-id=falken-videos", "--title=Falken Videos",
                     f"--input-ipc-server={sock}"]
    if start and queue:   # the place is the first video's only
        argv += ["--{", f"--start={int(start)}", queue[0], "--}"] + queue[1:]
    else:
        argv += queue
    return argv


def load_queue():
    try:
        q = common.read_json("queue.json")
        paths = [p for p in q.get("paths", []) if isinstance(p, str) and p.startswith("/")]
        start = q.get("start") if isinstance(q.get("start"), int) else 0
        return paths, max(0, start)
    except (OSError, ValueError, AttributeError):
        return [], 0


class Watch:
    """What is known of the video being watched, and the moment to write it down."""

    def __init__(self, queue):
        self.queue = queue
        self.path = None
        self.t = 0.0
        self.d = 0.0
        self.saved = 0.0
        self.announced = None

    def look(self, ipc):
        pos = ipc.get("playlist-pos")
        path = ipc.get("path")
        # mpv gives the path as it was passed; take the queue's own word for which one it is
        if isinstance(pos, int) and 0 <= pos < len(self.queue):
            path = self.queue[pos]
        if path != self.path:
            self.settle()
            self.path, self.t, self.d, self.saved = path, 0.0, 0.0, 0.0
        t, d = ipc.get("time-pos"), ipc.get("duration")
        if isinstance(t, (int, float)):
            self.t = float(t)
        if isinstance(d, (int, float)):
            self.d = float(d)
        if self.path and self.t > 0 and self.announced != self.path:
            self.announced = self.path
            hw = ipc.get("hwdec-current")
            common.trace("started", "OK", 0, hw="yes" if isinstance(hw, str) and hw not in ("", "no") else "no")
        if self.path and time.time() - self.saved >= SAVE_EVERY and not ipc.get("pause"):
            common.remember(self.path, self.t, self.d)
            self.saved = time.time()

    def settle(self):
        """The video being left: remembered where it was, or forgotten if it was watched to the end."""
        try:   # a stop leaves the exact place (the last look may be a moment old, or never have happened)
            final = common.read_json("final.json")
            os.remove(os.path.join(common.state_dir(), "final.json"))
            if isinstance(final.get("path"), str) and final["path"] in self.queue:
                self.path, self.t, self.d = final["path"], float(final["t"]), float(final.get("d") or self.d)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if self.path:
            common.remember(self.path, self.t, self.d)
            common.trace("ended", "OK", 0, secs=int(self.t), at=int(self.d))


def main():
    queue, start = load_queue()
    if not queue:
        return 1
    state = common.state_dir()
    sock = os.path.join(state, f"mpv-{secrets.token_hex(4)}.sock")   # its own: another player may overlap
    stopping = []
    signal.signal(signal.SIGTERM, lambda s, f: stopping.append(1))
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        child = subprocess.Popen(mpv_argv(queue, start, sock), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except OSError as e:
        common.trace("started", "NO_PLAYER", 0, error=type(e).__name__)
        return 1
    common.write_json("status.json", {"pid": os.getpid(), "queue": queue, "sock": sock, "at": time.time()})
    watch, ipc = Watch(queue), None
    try:
        while child.poll() is None and not stopping:
            if ipc is None:
                try:
                    ipc = common.Ipc(sock)
                except common.IpcError:
                    ipc = None
            if ipc is not None:
                try:
                    watch.look(ipc)
                except common.IpcError:
                    ipc.close()
                    ipc = None
            time.sleep(POLL)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        watch.settle()
        common.trace("ended", "EXIT", 0, rc=child.returncode if isinstance(child.returncode, int) else -1)
        try:  # the status goes only if it is still this player's
            if common.read_json("status.json").get("pid") == os.getpid():
                os.remove(os.path.join(state, "status.json"))
        except (OSError, ValueError, AttributeError):
            pass
        try:
            os.remove(sock)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
