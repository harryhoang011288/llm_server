"""
Keeps the server's port open while an update replaces the server, so requests wait instead of failing.

The installer starts a small helper (`handover.py hold`). The running server gives it a copy of its
listening socket and stops accepting. New connections then queue in the operating system until the new
server takes the socket from the helper. The helper keeps its copy until the installer is done, so this
also works when an update fails and the old version comes back. If the helper ends early (the installer
was closed), a server that is still running accepts again. On Windows the helper also keeps the engines running
for the new server (takeover.py).

They meet through handover.json in the logs folder: the helper's address and a key only this user can read.
Standard library only: the installer runs this file by itself.
"""
import errno
import json
import math
import os
import secrets
import selectors
import socket
import subprocess
import sys
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener

FINISH_REPLIES = 12     # defer the update if work is still running, leaving room for a restart
OFFER_WITHIN = 5        # an older version, or none, never answers
HOLD_AT_MOST = 600
ERRORS = (OSError, EOFError, ValueError, KeyError)  # AuthenticationError isn't an OSError: see connect()


# ------------------------------------------------------------------ listening
def open_sockets(host: str, port: int) -> list:
    """Bound sockets for a host name or address. Raises OSError if the port is taken."""
    found = socket.getaddrinfo(host.strip("[]") or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    made = []
    for family, address in dict.fromkeys((f[0], f[4]) for f in found):
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if os.name != "nt":  # on Windows SO_REUSEADDR would let another program share the port
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if made and not port:
                address = (address[0], made[0].getsockname()[1], *address[2:])
            sock.bind(address)
        except OSError as e:
            sock.close()
            if made and e.errno == errno.EADDRNOTAVAIL:  # a name with an address this computer doesn't have
                continue
            for s in made:
                s.close()
            raise
        made.append(sock)
    return made


class Door:
    """Accepts connections in a thread and passes them to the event loop.

    Not asyncio's own server: Windows ties a listening socket for good to the first event loop that uses
    it, so the next server process could never accept from it."""

    def __init__(self, sockets, protocol, loop, paused=False):
        self.sockets, self.protocol, self.loop = sockets, protocol, loop
        self.thread, self.closed = None, False
        if not paused:
            self.open()

    def open(self):
        if self.closed:
            return
        for s in self.sockets:
            s.setblocking(False)
            s.listen(2048)
        self._wake, wake = socket.socketpair()
        self.thread = threading.Thread(target=self._accept, args=(wake,), daemon=True)
        self.thread.start()

    def _accept(self, wake):
        import asyncio
        with wake, selectors.DefaultSelector() as ready:
            for s in (*self.sockets, wake):
                ready.register(s, selectors.EVENT_READ)
            while True:
                found = [key.fileobj for key, _ in ready.select()]
                if wake in found:
                    return
                for s in found:
                    try:
                        conn = s.accept()[0]
                    except (BlockingIOError, ConnectionError):
                        continue  # another server took it, or the visitor left
                    except OSError:
                        time.sleep(0.05)  # e.g. too many open files
                        continue
                    conn.setblocking(False)
                    try:
                        # asyncio sets this only on sockets it made. Without it the end of a short reply waits 40 ms.
                        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        asyncio.run_coroutine_threadsafe(
                            self.loop.connect_accepted_socket(self.protocol, conn), self.loop).result()
                    except Exception:
                        conn.close()

    def pause(self):
        """Stops accepting. Every connection accepted before has reached the event loop when this returns."""
        if self.thread:
            self._wake.close()
            self.thread.join()
            self.thread = None

    def close(self):
        self.closed = True
        self.pause()
        for s in self.sockets:
            s.close()


# ------------------------------------------------------------------ messages
def path_of(logs):
    return os.path.join(logs, "handover.json")


def read(logs):
    try:
        with open(path_of(logs), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write(logs, note):
    fd, tmp = tempfile.mkstemp(dir=logs)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(note, f)
    for attempt in range(40):
        try:
            os.replace(tmp, path_of(logs))
            return
        except PermissionError:  # Windows: someone reads it this moment
            if attempt == 39:
                raise
            time.sleep(0.05)


def connect(note):
    from multiprocessing import AuthenticationError
    try:
        address = note["address"]
        return Client(tuple(address) if isinstance(address, list) else address, authkey=bytes.fromhex(note["key"]))
    except AuthenticationError as e:
        raise OSError(str(e)) from e


def say(conn, **message):
    conn.send_bytes(json.dumps(message).encode())


def hear(conn):
    return json.loads(conn.recv_bytes(100000))


def send_sockets(conn, sockets, pid):
    """`pid`: the receiving process. Windows makes a copy only that process can use."""
    for s in sockets:
        if os.name == "nt":
            conn.send_bytes(s.share(pid))
        else:
            from multiprocessing.reduction import send_handle
            send_handle(conn, s.fileno(), pid)


def receive_sockets(conn, count):
    if os.name == "nt":
        return [socket.fromshare(conn.recv_bytes(10000)) for _ in range(count)]
    from multiprocessing.reduction import recv_handle
    return [socket.socket(fileno=recv_handle(conn)) for _ in range(count)]


def give_handle(handle, pid):
    """Windows: a copy of the handle for process `pid`; the number is only valid there."""
    import _winapi
    target = _winapi.OpenProcess(0x40, False, pid)  # PROCESS_DUP_HANDLE
    try:
        return _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), handle, target, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
    finally:
        _winapi.CloseHandle(target)


# ------------------------------------------------------------------ the server's side
def offer(logs, door, idle, changed, engines=lambda pid: {}):
    """The running server, asked by the helper. `changed(True)` once the helper has the port, `changed(False)`
    if the helper is gone and this server accepts again. `engines(pid)`: what the helper, that process, gets to
    keep the engines (takeover.py). Runs in its own thread."""
    given = False
    step = "contact the installer"
    try:
        note = read(logs)
        if os.name == "nt" and note.get("launch"):
            step = "start the service's listener helper"
            note = service_listener(logs, note)
        with connect(note) as conn:
            step = "share the listening sockets"
            kept = {} if note.get("service") else engines(note["pid"])
            say(conn, verb="offer", count=len(door.sockets), drain=True, **kept)
            send_sockets(conn, door.sockets, note["pid"])
            step = "confirm the socket transfer"
            hear(conn)
            door.pause()
            given = True
            changed(True)
            end = time.monotonic() + note.get("seconds", FINISH_REPLIES)
            while not idle():
                if time.monotonic() >= end:
                    say(conn, idle=False)
                    return
                if conn.poll(0.1):  # installer cancelled during drain
                    return
            say(conn, idle=True)
            hear(conn)
    except (*ERRORS, subprocess.SubprocessError) as exc:
        if not given:
            # Never log the note or the authentication key.
            reason = getattr(exc, "winerror", None) or getattr(exc, "errno", None) or type(exc).__name__
            print(f"Update could not {step} ({reason}). Still serving requests.", file=sys.stderr, flush=True)
    finally:
        if given:
            changed(False)
            door.open()


def take(logs, host, ports):
    """The starting server: the port's sockets from the helper, or None if there are none for these addresses."""
    note = read(logs) if logs else {}
    if not note.get("held"):
        return None
    try:
        with connect(note) as conn:
            say(conn, verb="take", pid=os.getpid())
            sockets = receive_sockets(conn, hear(conn)["count"])
    except ERRORS:
        return None
    if matches(sockets, host, ports):
        return sockets
    for s in sockets:  # the update changed the address: free the old one
        s.close()
    release(logs)
    return None


def checked(note, ready):
    """The candidate reports over the private channel, while callers still wait."""
    with connect(note) as conn:
        say(conn, verb="checked", pid=os.getpid(), ready=ready)
        return hear(conn).get("ok")


def take_engines(logs):
    """The starting server: (handle of the engines' job, what is known about each), or (None, [])."""
    note = read(logs)
    if not note.get("engines"):
        return None, []
    try:
        with connect(note) as conn:
            say(conn, verb="engines", pid=os.getpid())
            got = hear(conn)
            say(conn, ok=True)
            return got["job"], got["engines"]
    except ERRORS:
        return None, []


def matches(sockets, host, ports):
    """Are these the sockets of host:port (and 127.0.0.1:proxy port)?"""
    try:
        wanted = {(a[4][0], ports[0]) for a in socket.getaddrinfo(host.strip("[]") or None, ports[0], type=socket.SOCK_STREAM,
                                                                  flags=socket.AI_PASSIVE)}
    except OSError:
        return False
    wanted |= {("127.0.0.1", p) for p in ports[1:]}
    have = {s.getsockname()[:2] for s in sockets}
    return bool(have) and have <= wanted and {p for _, p in have} == set(ports)


def listen(host, port):
    """open_sockets(), with a moment's patience for a helper that is letting go of the port."""
    for attempt in range(20):
        try:
            return open_sockets(host, port)
        except OSError as e:
            if e.errno != errno.EADDRINUSE or attempt == 19:
                raise
            time.sleep(0.1)


# ------------------------------------------------------------------ the installer's side
def timing():
    """Reserve time for replacing the process and for one full rollback."""
    timeout = float(os.environ.get("LLM_UPDATE_CLIENT_TIMEOUT", 60))
    restart = float(os.environ.get("LLM_UPDATE_START_SECONDS", 20))
    drain = float(os.environ.get("LLM_UPDATE_DRAIN_SECONDS", FINISH_REPLIES))
    if not (0 < timeout <= HOLD_AT_MOST and 0 < restart and 0 <= drain and math.isfinite(drain)):
        raise ValueError("Invalid update time limits")
    available = timeout - 2 * restart - 2
    if available <= 0:
        raise ValueError("Insufficient time for a restart and rollback within the client timeout")
    return min(available, drain), timeout, restart


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True
    import ctypes
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return k32.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 0
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


def service_listener(logs, note):
    """Have Windows create the socket holder under the service's own account.
    The service can share Winsock listeners with that account, but not with
    the installing administrator. The short launcher exits before service stop.
    """
    subprocess.run([sys.executable, "-I", os.path.abspath(__file__), "launch", logs, note["name"]],
                   check=True, timeout=OFFER_WITHIN, cwd=logs, creationflags=subprocess.CREATE_NO_WINDOW)
    end = time.monotonic() + OFFER_WITHIN
    while time.monotonic() < end:
        current = read(logs)
        if current.get("name") == note["name"] and not current.get("launch"):
            return current
        time.sleep(0.05)
    raise TimeoutError("No listener from the Windows service")


def service_keep(logs, name):
    """The installer watches its own PowerShell process. We watch that connection."""
    request = read(logs)
    if request.get("name") != name or not request.get("launch"):
        return
    with connect(request) as guard:
        say(guard, verb="guard")
        limits = hear(guard)["limits"]
        keep(logs, None, name, service=True, guard=guard, limits=limits)


def keep(logs, installer, name, service=False, guard=None, limits=None):
    """The helper process: holds the port until released, the installer is gone or the time is up."""
    sockets, lock, ends = [], threading.Lock(), [time.monotonic() + OFFER_WITHIN]
    kept = {"job": None, "engines": []}     # the engines go on as long as this process has their job
    key = secrets.token_bytes(32)
    # PrivateTmp hides the installer's /tmp from systemd. On Windows a service
    # account cannot open the installing administrator's default named pipe.
    address = None
    if service:
        if os.name == "nt":
            address = ("127.0.0.1", 0)
        else:
            if os.getuid() == 0:
                import pwd
                user = pwd.getpwnam("llmserver")
                os.setgroups([])
                os.setgid(user.pw_gid)
                os.setuid(user.pw_uid)
            address = "\0llmserver-" + name
    listener = Listener(address, authkey=key, backlog=8)
    seconds, timeout, restart = limits or timing()
    address = listener.address.decode() if isinstance(listener.address, bytes) else listener.address
    note = {"address": address, "key": key.hex(), "pid": os.getpid(), "name": name, "held": False,
            "service": service, "seconds": seconds, "idle": False}
    if service and os.name == "nt" and guard is None:
        # The administrator monitors cancellation. Only the service holds sockets.
        note["launch"] = True
    write(logs, note)

    def end():
        with lock:
            try:
                listener.close()
                if os.name != "nt" and not service:
                    os.rmdir(os.path.dirname(note["address"]))  # its temporary folder
            except OSError:
                pass
            try:
                if read(logs).get("name") == name:
                    os.remove(path_of(logs))
            except OSError:
                pass
            finally:
                os._exit(0)

    def watch():
        try:
            while time.monotonic() < ends[0] and (not guard.poll() if guard is not None else alive(installer)):
                time.sleep(0.5)
        finally:
            end()

    def talk(conn):
        offering = False
        try:
            ask = hear(conn)
            if note.get("launch"):
                if ask["verb"] != "guard":
                    return
                ends[0] = time.monotonic() + HOLD_AT_MOST + seconds + OFFER_WITHIN
                try:
                    say(conn, limits=[seconds, timeout, restart])
                    hear(conn)  # the service helper closes this connection when it exits
                finally:
                    end()
            if ask["verb"] == "offer":
                got = receive_sockets(conn, ask["count"])
                if not ask.get("drain"):
                    # Old servers reported idle even when their deadline expired.
                    for sock in got:
                        sock.close()
                    return
                with lock:
                    if sockets:
                        return
                    offering = True
                    sockets.extend(got)
                    ends[0] = time.monotonic() + seconds + 5
                    if not service:
                        kept.update(job=ask.get("job"), engines=ask.get("engines") or [])
                    note["held"], note["engines"] = True, [e["pid"] for e in kept["engines"]]
                    note["deadline"] = time.monotonic() + timeout
                    note["rollback_at"] = note["deadline"] - restart
                    write(logs, note)
                say(conn, ok=True)
                if hear(conn).get("idle") is not True:
                    return
                with lock:
                    ends[0] = time.monotonic() + HOLD_AT_MOST
                    note["idle"] = True
                    write(logs, note)
                hear(conn)  # keeps the connection until that server ends
            elif ask["verb"] == "take":
                with lock:
                    note.update(candidate=ask["pid"], probe="loading")
                    write(logs, note)
                say(conn, count=len(sockets))
                send_sockets(conn, sockets, ask["pid"])
                hear(conn)  # until it has them
            elif ask["verb"] == "checked":
                with lock:
                    if note.get("candidate") != ask["pid"]:
                        return
                    note["probe"] = "ready" if ask["ready"] else "failed"
                    write(logs, note)
                say(conn, ok=True)
            elif ask["verb"] == "engines" and not service:
                with lock:
                    job, engines = kept["job"], kept["engines"]
                    say(conn, job=give_handle(job, ask["pid"]) if job else None, engines=engines)
                    hear(conn)
                    kept.update(job=None, engines=[])   # theirs from here on
                    if job:
                        import _winapi
                        _winapi.CloseHandle(job)
            elif ask["verb"] == "release":
                end()
        except ERRORS:
            pass
        finally:
            conn.close()
            if offering and not note["idle"]:
                end()

    threading.Thread(target=watch, daemon=True).start()
    while True:
        try:
            conn = listener.accept()
        except Exception:  # a wrong key, or a caller that left
            time.sleep(0.05)
            continue
        threading.Thread(target=talk, args=(conn,), daemon=True).start()


def hold(logs, installer, service=False):
    """Starts the helper. True once it holds the port and running replies are done; False if the server can't
    hand it over (an older version, none running, or its model isn't working)."""
    try:
        timing()
    except ValueError as exc:
        print(f"    {exc}. Cannot switch a live installation.", flush=True)
        return False
    existing = read(logs)
    if existing.get("held") and existing.get("pid") and alive(existing["pid"]):
        return False
    group = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True})
    name = secrets.token_hex(8)
    helper = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "keep", logs, str(installer), name,
                               "service" if service else "desktop"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd=logs, **group)
    told, started, seen = False, time.monotonic(), False
    while helper.poll() is None:
        note = read(logs)
        if note.get("name") != name:
            time.sleep(0.1)
            continue
        seen = True
        if note.get("held"):
            if note.get("idle"):
                return True
            if not told and time.monotonic() - started > 2:
                print(f"    New requests wait. Letting running replies finish (up to {note['seconds']:g} seconds)...", flush=True)
                told = True
        time.sleep(0.1)
    if seen:
        print("    No confirmed drain. See server.err.log for listener transfer errors.", flush=True)
    elif helper.returncode:
        print("    Could not start the listener helper. Check access to the logs folder.", flush=True)
    return False


def release(logs):
    try:
        with connect(read(logs)) as conn:
            say(conn, verb="release")
            hear(conn)
    except ERRORS:
        pass


if __name__ == "__main__":
    action, folder = sys.argv[1], os.path.abspath(sys.argv[2])
    if action == "keep":
        keep(folder, int(sys.argv[3]), sys.argv[4], sys.argv[5] == "service")
    elif action == "launch":
        # Start a standalone helper with a fixed command under the same service
        # identity. It must outlive the old WinSW service during the switch.
        subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "service", folder, sys.argv[3]],
                         creationflags=subprocess.CREATE_NO_WINDOW, cwd=folder, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif action == "service":
        service_keep(folder, sys.argv[3])
    elif action == "hold":
        sys.exit(0 if hold(folder, int(sys.argv[3]), sys.argv[4:] == ["service"]) else 1)
    elif action == "release":
        release(folder)
