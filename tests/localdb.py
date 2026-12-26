"""A real SQL Server for test_sql_server_real.py: the LocalDB that comes with Visual Studio on GitHub's Windows machines.

LocalDB only listens on a named pipe, which the driver can't open. So a relay on a local port hands the bytes over."""
import asyncio
import glob
import subprocess
import threading

TOOLS = r"C:\Program Files\Microsoft SQL Server"
NAME = "llmtest"
ADMIN, READER, WRITER = ("boss", "Boss-for-tests-1"), ("reader", "Reader-for-tests-1"), ("writer", "Writer-for-tests-1")


def tool():
    found = sorted(glob.glob(TOOLS + r"\*\Tools\Binn\SqlLocalDB.exe"))
    return found[-1] if found else None


class Side(asyncio.Protocol):
    """One end of the relay. What arrives here goes out at the other end."""

    def __init__(self):
        self.other, self.early = None, []

    def connection_made(self, transport):
        self.transport = transport

    def data_received(self, data):
        self.other.write(data) if self.other else self.early.append(data)

    def connection_lost(self, exc):
        if self.other:
            self.other.close()


def relay(pipe):
    """The port that leads to the named pipe."""
    ready, port = threading.Event(), []

    def run():
        loop = asyncio.ProactorEventLoop()

        class Front(Side):
            def connection_made(self, transport):
                super().connection_made(transport)
                self.task = loop.create_task(self.open())

            async def open(self):
                other, back = await loop.create_pipe_connection(Side, pipe)
                back.other, self.other = self.transport, other
                for data in self.early:
                    other.write(data)

        async def serve():
            server = await loop.create_server(Front, "127.0.0.1", 0)
            port.append(server.sockets[0].getsockname()[1])
            ready.set()
            await server.serve_forever()
        loop.run_until_complete(serve())
    threading.Thread(target=run, daemon=True).start()
    assert ready.wait(10)
    return port[0]


def start():
    """Starts a fresh instance with an administrator's login. Returns its port."""
    def call(*args):
        return subprocess.run(args, capture_output=True, text=True, errors="replace")
    exe = tool()
    call(exe, "stop", NAME, "-k")
    call(exe, "delete", NAME)
    made = call(exe, "create", NAME, "-s")
    assert made.returncode == 0, made.stdout + made.stderr
    pipe = next(line.split("np:", 1)[1].strip() for line in call(exe, "info", NAME).stdout.splitlines() if "np:" in line)
    port = relay(pipe)
    import pymssql
    # The Windows account that started it is its administrator.
    with pymssql.connect(server="127.0.0.1", port=str(port), autocommit=True, login_timeout=20) as db:
        user, password = ADMIN
        db.cursor().execute(f"CREATE LOGIN {user} WITH PASSWORD='{password}', CHECK_POLICY=OFF; ALTER SERVER ROLE sysadmin ADD MEMBER {user}")
    return port


def stop():
    subprocess.run([tool(), "stop", NAME, "-k"], capture_output=True)
    subprocess.run([tool(), "delete", NAME], capture_output=True)
