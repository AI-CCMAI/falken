"""Music's player: plays the songs in queue.json one after another and takes the orders music_app.py leaves it.

It is the only part of an application that outlives a command (docs: what Music decided). It is started by
music_app.py (a systemd user unit, or a process of its own session) and ends by itself when the last song ends, on
"stop", or when a song after another cannot be played.

Its folder ($MUSIC_STATE) holds:
  queue.json   the songs to play: {"paths": [...]}           (written by the application)
  order.json   the last order: {"cmd": "next" | ...}          (written by the application, then SIGUSR1)
  status.json  what it is doing: {"pid", "queue", "pos", "paused"}   (written here)

A song is played with ffmpeg straight to the sound server (PulseAudio or PipeWire's pulse): ffmpeg reads MP3,
FLAC, Ogg, Opus and AAC in OSYR's image. MUSIC_PLAY_CMD (a JSON list, "{file}" where the song goes) replaces it.
"""
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import time

STATE = os.environ.get("MUSIC_STATE") or os.path.join(os.path.expanduser("~"), ".local", "state", "falken", "music")
MAX_FAILED = 5           # songs in a row that could not be played: the player gives up
TOO_SHORT = 1.0          # seconds: a song that ends this fast with an error was not played

woken = False


def read_json(name):
    fd = os.open(os.path.join(STATE, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        return json.loads(fh.read().decode("utf-8"))


def write_json(name, value):
    path = os.path.join(STATE, name)
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    os.replace(tmp, path)


def command(path):
    custom = os.environ.get("MUSIC_PLAY_CMD")
    if custom:
        return [path if part == "{file}" else part for part in json.loads(custom)]
    # "file:" so that a name is never read as another of ffmpeg's protocols or options
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", "file:" + path, "-vn",
            "-f", "pulse", "-name", "Falken", "Music"]


def load_queue():
    try:
        paths = read_json("queue.json").get("paths")
        return [p for p in paths if isinstance(p, str) and p.startswith("/")] if isinstance(paths, list) else []
    except (OSError, ValueError, AttributeError):
        return []


def take_order(seen):
    try:
        o = read_json("order.json")
    except (OSError, ValueError):
        return None, seen
    if not isinstance(o, dict) or o.get("at") == seen:
        return None, seen
    return o.get("cmd"), o.get("at")


def on_signal(signum, frame):
    global woken
    woken = True


class Player:
    def __init__(self):
        self.queue = load_queue()
        self.pos = 0
        self.paused = False
        self.child = None
        self.failed = 0
        self.seen = None
        try:
            self.seen = read_json("order.json").get("at")  # an order from before this player is not for it
        except (OSError, ValueError, AttributeError):
            pass

    def save(self):
        write_json("status.json", {"pid": os.getpid(), "queue": self.queue, "pos": self.pos,
                                   "paused": self.paused, "at": time.time()})

    def start(self):
        self.stop_child()
        self.paused = False
        if not 0 <= self.pos < len(self.queue):
            return False
        try:
            self.child = subprocess.Popen(command(self.queue[self.pos]), stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.child = None
        self.started = time.time()
        self.save()
        return True

    def stop_child(self):
        if self.child and self.child.poll() is None:
            try:
                self.child.send_signal(signal.SIGCONT)
                self.child.terminate()
                self.child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child = None

    def obey(self, cmd):
        """True while there is something to play."""
        if cmd == "stop":
            return False
        if cmd == "new":
            self.queue, self.pos, self.failed = load_queue(), 0, 0
            return self.start()
        if cmd == "next" and self.pos + 1 < len(self.queue):
            self.pos += 1
            return self.start()
        if cmd == "previous" and self.pos > 0:
            self.pos -= 1
            return self.start()
        if cmd == "pause" and not self.paused and self.child:
            self.child.send_signal(signal.SIGSTOP)
            self.paused = True
            self.save()
        elif cmd == "resume" and self.paused and self.child:
            self.child.send_signal(signal.SIGCONT)
            self.paused = False
            self.save()
        return True

    def run(self):
        global woken
        if not self.start():
            return
        while True:
            if woken:
                woken = False
                cmd, self.seen = take_order(self.seen)
                if cmd and not self.obey(cmd):
                    return
                continue
            if self.child is None or self.child.poll() is not None:
                bad = self.child is None or (self.child.returncode != 0 and time.time() - self.started < TOO_SHORT)
                self.failed = self.failed + 1 if bad else 0
                if self.failed >= MAX_FAILED or self.pos + 1 >= len(self.queue):
                    return
                self.pos += 1
                self.start()
                continue
            time.sleep(0.1)

    def end(self):
        self.stop_child()
        try:  # the status goes only if it is still this player's
            if read_json("status.json").get("pid") == os.getpid():
                os.remove(os.path.join(STATE, "status.json"))
        except (OSError, ValueError, AttributeError):
            pass


def main():
    signal.signal(signal.SIGUSR1, on_signal)
    signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    player = Player()
    try:
        player.run()
    finally:
        player.end()


if __name__ == "__main__":
    main()
