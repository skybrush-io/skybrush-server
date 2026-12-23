"""Tests for the MAVFTP implementation of the MAVLink extension."""

from base64 import b64encode
from collections.abc import Awaitable, Callable, Iterable
from contextlib import aclosing
from dataclasses import dataclass
from errno import EEXIST, ENOENT
from functools import partial
from itertools import cycle, islice
from types import SimpleNamespace
from unittest.mock import Mock

from flockwave.concurrency import FixedRetryPolicy, TCPRetransmissionTimeout
from pytest import fixture, mark, raises
from trio import CancelScope, TooSlowError, current_time, sleep, sleep_forever
from trio.lowlevel import checkpoint

from flockwave.server.errors import CommandInvocationError
from flockwave.server.ext.mavlink.driver import MAVLinkDriver, MAVLinkUAV
from flockwave.server.ext.mavlink.enums import MAVMessageType
from flockwave.server.ext.mavlink.extension import MAVLinkDronesExtension
from flockwave.server.ext.mavlink.file_upload import (
    DEFAULT_MAX_FILE_UPLOAD_SIZE,
    DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS,
)
from flockwave.server.ext.mavlink.ftp import (
    _MAVFTP_CLEANUP_TIMEOUT,
    _MAVFTP_RESET_TIMEOUT,
    MAVFTP,
    MAVFTPErrorCode,
    MAVFTPMessage,
    MAVFTPOpCode,
    OperationNotAcknowledgedError,
    create_mavftp_upload_window_for_uav,
)
from flockwave.server.ext.mavlink.rssi import RSSIMode
from flockwave.server.ext.mavlink.upload_window import FixedUploadWindow, UploadWindow
from flockwave.server.model.commands import Progress
from flockwave.server.show.utils import crc32_mavftp as crc32
from flockwave.server.utils import drain, nop


@dataclass
class FakeMAVLinkMessage:
    payload: bytes


class FakeMAVFTPServer:
    """Minimal in-memory MAVFTP server that mimics a real filesystem in the
    sense that files and directories can only be created if their parent
    directory exists.

    Like ArduPilot, the server refuses to create a file while another file is
    still open.

    With ``clobber_errno``, the server mimics the errno race condition of
    ArduPilot: every error that ArduPilot derives from errno is reported as
    FAIL_ERRNO with errno 0.
    """

    #: Maximum size of the entries in a single LIST_DIRECTORY reply
    MAX_LISTING_SIZE = 239

    def __init__(
        self, *, report_exists_as_errno: bool = False, clobber_errno: bool = False
    ):
        self.dirs: set[str] = {""}
        self.files: dict[str, bytearray] = {}
        self.requests: list[tuple[int, str]] = []
        self.opcodes: list[int] = []
        self.on_request: Callable[[MAVFTPMessage], None] | None = None
        self.drop_request: Callable[[MAVFTPMessage], bool] | None = None
        self.before_reply: Callable[[MAVFTPMessage], Awaitable[None]] | None = None
        self._sessions: dict[int, str] = {}
        self._next_session_id = 1
        self._report_exists_as_errno = report_exists_as_errno
        self._clobber_errno = clobber_errno

    async def __call__(
        self, packet, wait_for_response=None, target=None
    ) -> FakeMAVLinkMessage:
        _, kwds = packet
        payload = kwds["payload"]
        seq_no = payload[0] + (payload[1] << 8)
        request = MAVFTPMessage.decode(payload)

        # A real link yields to the event loop, and cancellation can strike here
        await checkpoint()
        if self.on_request:
            self.on_request(request)

        # A lost request never gets a reply
        if self.drop_request and self.drop_request(request):
            await sleep_forever()

        reply = self._handle(request)
        if self.before_reply:
            await self.before_reply(request)
        response = FakeMAVLinkMessage(payload=reply.encode((seq_no + 1) % 65536))
        if wait_for_response is not None:
            assert wait_for_response[1](response)
        return response

    @staticmethod
    def _normalize(path: bytes) -> str:
        path_str = path.decode("utf-8").strip("/")
        return "" if path_str == "." else path_str

    @staticmethod
    def _parent_of(path: str) -> str:
        return path.rpartition("/")[0]

    def _exists_error(self) -> MAVFTPMessage:
        if self._clobber_errno:
            return self._nak(MAVFTPErrorCode.FAIL_ERRNO, 0)
        if self._report_exists_as_errno:
            return self._nak(MAVFTPErrorCode.FAIL_ERRNO, EEXIST)
        else:
            return self._nak(MAVFTPErrorCode.FILE_EXISTS)

    def _not_found_error(self) -> MAVFTPMessage:
        if self._clobber_errno:
            return self._nak(MAVFTPErrorCode.FAIL_ERRNO, 0)
        return self._nak(MAVFTPErrorCode.FILE_NOT_FOUND)

    def _list(self, path: str, offset: int) -> MAVFTPMessage:
        if path not in self.dirs:
            return self._not_found_error()

        prefix = f"{path}/" if path else ""
        entries = sorted(
            [
                f"D{name[len(prefix) :]}"
                for name in self.dirs
                if name and self._parent_of(name) == path
            ]
            + [
                f"F{name[len(prefix) :]}\t{len(content)}"
                for name, content in self.files.items()
                if self._parent_of(name) == path
            ]
        )[offset:]
        if not entries:
            return self._nak(MAVFTPErrorCode.EOF)

        # Like ArduPilot, send only as many entries as fit in a single reply
        data = b""
        for entry in entries:
            encoded = entry.encode("utf-8") + b"\x00"
            if len(data) + len(encoded) > self.MAX_LISTING_SIZE:
                break
            data += encoded
        return self._ack(data=data, offset=offset)

    @staticmethod
    def _ack(**kwds) -> MAVFTPMessage:
        return MAVFTPMessage(MAVFTPOpCode.ACK, **kwds)

    @staticmethod
    def _nak(code: int, errno: int | None = None) -> MAVFTPMessage:
        data = bytes([code]) if errno is None else bytes([code, errno])
        return MAVFTPMessage(MAVFTPOpCode.NAK, data=data)

    def _handle(self, request: MAVFTPMessage) -> MAVFTPMessage:
        opcode = request.opcode
        path = (
            "" if opcode == MAVFTPOpCode.WRITE_FILE else self._normalize(request.data)
        )
        self.opcodes.append(opcode)

        if opcode in (MAVFTPOpCode.CREATE_DIRECTORY, MAVFTPOpCode.CREATE_FILE):
            self.requests.append((opcode, path))

        if opcode == MAVFTPOpCode.CREATE_DIRECTORY:
            if path in self.dirs or path in self.files:
                return self._exists_error()
            if self._parent_of(path) not in self.dirs:
                return self._nak(MAVFTPErrorCode.FAIL_ERRNO, ENOENT)
            self.dirs.add(path)
            return self._ack()

        elif opcode == MAVFTPOpCode.LIST_DIRECTORY:
            return self._list(path, request.offset)

        elif opcode == MAVFTPOpCode.CREATE_FILE:
            if self._sessions:
                return self._nak(MAVFTPErrorCode.FAIL)
            if path in self.dirs or self._parent_of(path) not in self.dirs:
                return self._nak(MAVFTPErrorCode.FAIL_ERRNO, ENOENT)
            self.files[path] = bytearray()
            session_id = self._next_session_id
            self._next_session_id += 1
            self._sessions[session_id] = path
            return self._ack(session_id=session_id)

        elif opcode == MAVFTPOpCode.WRITE_FILE:
            content = self.files[self._sessions[request.session_id]]
            if request.offset > len(content):
                content.extend(b"\x00" * (request.offset - len(content)))
            content[request.offset : request.offset + len(request.data)] = request.data
            return self._ack(session_id=request.session_id)

        elif opcode == MAVFTPOpCode.REMOVE_FILE:
            if path not in self.files:
                return self._not_found_error()
            del self.files[path]
            return self._ack()

        elif opcode == MAVFTPOpCode.CALC_FILE_CRC32:
            if path not in self.files:
                return self._nak(MAVFTPErrorCode.FILE_NOT_FOUND)
            return self._ack(data=crc32(bytes(self.files[path])).to_bytes(4, "little"))

        elif opcode == MAVFTPOpCode.TERMINATE_SESSION:
            self._sessions.pop(request.session_id, None)
            return self._ack()

        elif opcode == MAVFTPOpCode.RESET_SESSIONS:
            self._sessions.clear()
            return self._ack()

        else:
            return self._nak(MAVFTPErrorCode.UNKNOWN_COMMAND)


class PendingWriteTracker:
    """Hook for ``FakeMAVFTPServer.before_reply`` that delays the replies to
    WRITE_FILE requests and tracks how many of them are pending at the same time.

    Requests with an opcode in ``idle_opcodes`` assert that no write is pending.
    """

    def __init__(self, delay: float, idle_opcodes: Iterable[int] = ()):
        self.delay = delay
        self.idle_opcodes = frozenset(idle_opcodes)
        self.pending = 0
        self.peak = 0

    async def __call__(self, request: MAVFTPMessage) -> None:
        if request.opcode == MAVFTPOpCode.WRITE_FILE:
            self.pending += 1
            self.peak = max(self.peak, self.pending)
            try:
                await sleep(self.delay)
            finally:
                self.pending -= 1
        elif request.opcode in self.idle_opcodes:
            assert self.pending == 0


class CancelOnFirstWrite:
    """Hook for ``FakeMAVFTPServer.on_request`` that cancels the given scope when
    the first WRITE_FILE request arrives.

    With ``kill_link``, the server drops every request from that point on.
    """

    cancelled_at: float | None = None
    """Time of the cancellation; ``None`` if no write has arrived yet."""

    def __init__(
        self, scope: CancelScope, server: FakeMAVFTPServer, *, kill_link: bool = False
    ):
        self.scope = scope
        self.server = server
        self.kill_link = kill_link

    def __call__(self, request: MAVFTPMessage) -> None:
        if request.opcode != MAVFTPOpCode.WRITE_FILE or self.cancelled_at is not None:
            return
        self.cancelled_at = current_time()
        self.scope.cancel()
        if self.kill_link:
            self.server.drop_request = lambda _: True


def create_ftp(server: FakeMAVFTPServer, window: int | UploadWindow = 1) -> MAVFTP:
    """Creates a MAVFTP connection to the given fake server.

    Args:
        server: the fake server that handles the requests
        window: the number of writes allowed in flight, or the window object that
            every upload uses
    """
    upload_window = FixedUploadWindow(window) if isinstance(window, int) else window
    return MAVFTP(server, upload_window_factory=lambda: upload_window)  # ty:ignore[invalid-argument-type]


def create_uav(
    max_pending_file_upload_operations: int, send_packet: object = None
) -> MAVLinkUAV:
    """Creates a UAV with a real MAVLink driver that allows the given number of
    pending MAVFTP writes.
    """
    driver = MAVLinkDriver()
    driver.max_pending_file_upload_operations = max_pending_file_upload_operations
    driver.send_packet = send_packet or Mock()  # ty:ignore[invalid-assignment]
    return MAVLinkUAV("42", driver)


def create_fake_driver_and_uav(
    server: FakeMAVFTPServer, *methods: str
) -> tuple[SimpleNamespace, SimpleNamespace]:
    """Creates a fake MAVLink driver and a fake UAV that talk to the given server.

    Args:
        server: the fake server that handles the requests
        methods: names of ``MAVLinkUAV`` methods to bind to the fake UAV
    """
    driver = SimpleNamespace(
        log=Mock(),
        max_file_upload_size=DEFAULT_MAX_FILE_UPLOAD_SIZE,
        max_pending_file_upload_operations=1,
        send_packet=server,
    )
    uav = SimpleNamespace(id="42", driver=driver, get_last_tx_buffer_report=nop)
    for name in methods:
        setattr(uav, name, partial(getattr(MAVLinkUAV, name), uav))
    return driver, uav


def radio_status(txbuf: int) -> SimpleNamespace:
    """Creates a fake RADIO_STATUS message with the given free tx buffer space."""
    return SimpleNamespace(
        txbuf=txbuf, rssi=200, get_msgId=lambda: MAVMessageType.RADIO_STATUS
    )


def assert_complete_progress(percentages: list[int]) -> None:
    """Asserts that progress percentages start at 0, end at 100 and never
    decrease.
    """
    assert percentages[0] == 0
    assert percentages[-1] == 100
    assert percentages == sorted(percentages)


@fixture
def server() -> FakeMAVFTPServer:
    return FakeMAVFTPServer()


@fixture
def ftp(server: FakeMAVFTPServer) -> MAVFTP:
    return create_ftp(server)


@mark.parametrize(
    ("path", "expected"),
    [
        ("/APM/scripts/foo.lua", ["/APM", "/APM/scripts"]),
        ("APM/scripts/foo.lua", ["/APM", "/APM/scripts"]),
        ("/APM", []),
        ("/", []),
        ("/a/b/c/d", ["/a", "/a/b", "/a/b/c"]),
    ],
)
def test_parents_of_resolved_path(ftp: MAVFTP, path: str, expected: list[str]):
    """Resolves remote paths and lists their parent directories.

    Tests that `_parents_of()` returns every ancestor directory of a resolved path
    except the root, and that resolving a parent again gives the same path.
    """
    resolved = ftp._resolve(path)
    parents = list(ftp._parents_of(resolved))
    assert parents == expected

    # Parents must survive a second round of resolution unchanged
    assert [ftp._resolve(p) for p in parents] == [p[1:].encode() for p in expected]


async def test_mkdir_with_parents(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Creates a nested directory with `parents=True` twice.

    Tests that missing parent directories are created and that creating an existing
    directory with `parents=True` does not fail.
    """
    await ftp.mkdir("/APM/scripts", parents=True)
    assert {"APM", "APM/scripts"} <= server.dirs

    # Creating it again must not fail either
    await ftp.mkdir("/APM/scripts", parents=True)


async def test_mkdir_existing_without_exist_ok(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Creates the same directory twice without `exist_ok`.

    Tests that the second attempt raises `OperationNotAcknowledgedError`.
    """
    await ftp.mkdir("/APM")
    with raises(OperationNotAcknowledgedError):
        await ftp.mkdir("/APM")


async def test_mkdir_exist_ok_with_errno_style_error():
    """Creates a nested directory twice on a server that reports an existing directory
    as FAIL_ERRNO with EEXIST instead of FILE_EXISTS.

    Tests that the EEXIST error is treated as an existing directory.
    """
    server = FakeMAVFTPServer(report_exists_as_errno=True)
    ftp = create_ftp(server)

    await ftp.mkdir("/APM/scripts", parents=True)
    await ftp.mkdir("/APM/scripts", parents=True)
    assert {"APM", "APM/scripts"} <= server.dirs


async def test_is_directory(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Queries directories, a missing path and a file with `is_directory()`.

    Tests that only existing directories count as directories, including empty ones.
    """
    server.dirs |= {"APM", "APM/scripts", "APM/empty"}
    server.files["APM/scripts/foo.lua"] = bytearray(b"-- foo")

    assert await ftp.is_directory("/APM/scripts")
    assert await ftp.is_directory("/APM/empty")
    assert await ftp.is_directory("/APM")
    assert not await ftp.is_directory("/APM/missing")
    assert not await ftp.is_directory("/APM/scripts/foo.lua")


async def test_is_directory_sends_single_request_for_large_directory(
    ftp: MAVFTP, server: FakeMAVFTPServer
):
    """Lists a directory with 500 files, and checks afterwards whether it is a
    directory.

    Tests that `is_directory()` sends a single LIST_DIRECTORY request instead of
    listing the whole directory.
    """
    server.dirs.add("APM")
    for index in range(500):
        server.files[f"APM/file{index:03}.txt"] = bytearray()

    # The listing would take dozens of packets; the check needs one
    async with ftp.ls("/APM") as entries:
        assert len([entry async for entry in entries]) == 500
    assert server.opcodes.count(MAVFTPOpCode.LIST_DIRECTORY) > 20
    server.opcodes.clear()

    assert await ftp.is_directory("/APM")
    assert server.opcodes == [MAVFTPOpCode.LIST_DIRECTORY]


async def test_mkdir_exist_ok_with_clobbered_errno():
    """Creates a nested directory twice on a server that reports every errno-based
    error as FAIL_ERRNO with errno 0, like ArduPilot does in its errno race condition.

    Tests that a directory check still recognizes the existing directory and the
    second call succeeds.
    """
    server = FakeMAVFTPServer(clobber_errno=True)
    ftp = create_ftp(server)

    await ftp.mkdir("/APM/scripts", parents=True)
    await ftp.mkdir("/APM/scripts", parents=True)
    assert {"APM", "APM/scripts"} <= server.dirs


async def test_mkdir_exist_ok_with_clobbered_errno_on_file():
    """Tries to create a directory with `exist_ok=True` in place of an existing file,
    on a server with clobbered errno values.

    Tests that the error is still raised, with the FAIL_ERRNO code and errno 0 that
    the server sent.
    """
    server = FakeMAVFTPServer(clobber_errno=True)
    ftp = create_ftp(server)
    server.files["foo"] = bytearray()

    # A file in place of the directory is still an error
    with raises(OperationNotAcknowledgedError) as ex:
        await ftp.mkdir("/foo", exist_ok=True)
    assert ex.value.code == MAVFTPErrorCode.FAIL_ERRNO
    assert ex.value.errno == 0


async def test_mkdir_existing_with_clobbered_errno_without_exist_ok():
    """Creates an existing directory without `exist_ok` on a server with clobbered
    errno values.

    Tests that the error is raised without listing the directory first.
    """
    server = FakeMAVFTPServer(clobber_errno=True)
    ftp = create_ftp(server)
    server.dirs.add("APM")

    with raises(OperationNotAcknowledgedError):
        await ftp.mkdir("/APM")

    # No directory check is needed without exist_ok
    assert MAVFTPOpCode.LIST_DIRECTORY not in server.opcodes


async def test_put_with_parents_existing_dirs_with_clobbered_errno():
    """Uploads a file with `parents=True` into a directory tree where all parents but
    the last one exist, on a server with clobbered errno values.

    Tests that the existing parents are recognized, the missing one is created and
    the file arrives intact.
    """
    server = FakeMAVFTPServer(clobber_errno=True)
    ftp = create_ftp(server)
    server.dirs |= {"APM", "APM/scripts", "APM/scripts/modules"}

    await ftp.put(
        b"-- module", "/APM/scripts/modules/ubxflash/common.lua", parents=True
    )
    assert server.files["APM/scripts/modules/ubxflash/common.lua"] == b"-- module"


async def test_put_with_parents(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Uploads a file of several chunks with `parents=True` into a missing directory
    tree.

    Tests that the parent directories are created one by one before the file, and
    that the file arrives intact.
    """
    data = b"-- test script\n" * 100  # spans multiple chunks
    await ftp.put(data, "/APM/scripts/foo.lua", parents=True)

    assert server.files["APM/scripts/foo.lua"] == data
    assert "APM/scripts/foo.lua" not in server.dirs
    assert server.requests == [
        (MAVFTPOpCode.CREATE_DIRECTORY, "APM"),
        (MAVFTPOpCode.CREATE_DIRECTORY, "APM/scripts"),
        (MAVFTPOpCode.CREATE_FILE, "APM/scripts/foo.lua"),
    ]


async def test_put_with_parents_existing_dirs(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Uploads a file with `parents=True` into existing directories.

    Tests that the upload succeeds when every parent directory already exists.
    """
    server.dirs |= {"APM", "APM/scripts"}
    await ftp.put(b"print('hello')", "/APM/scripts/foo.lua", parents=True)
    assert server.files["APM/scripts/foo.lua"] == b"print('hello')"


async def test_put_with_parents_into_root(ftp: MAVFTP, server: FakeMAVFTPServer):
    """Uploads a file into the root directory with `parents=True`.

    Tests that no directory is created for the root.
    """
    await ftp.put(b"data", "/foo.txt", parents=True)
    assert server.files["foo.txt"] == b"data"
    assert server.requests == [(MAVFTPOpCode.CREATE_FILE, "foo.txt")]


async def test_put_without_parents_fails_on_missing_dir(ftp: MAVFTP):
    """Uploads a file into a missing directory without `parents=True`.

    Tests that the upload fails instead of creating the directories.
    """
    with raises(OperationNotAcknowledgedError):
        await ftp.put(b"data", "/APM/scripts/foo.lua")


@mark.parametrize("window", [1, 3, 11])
@mark.parametrize("size", [0, 100, 239 * 15, 239 * 15 + 17])
async def test_put_upload_window(
    server: FakeMAVFTPServer, autojump_clock, window: int, size: int
):
    """Uploads files of various sizes with fixed upload windows while the server
    delays each write reply.

    Tests that the number of writes in flight reaches the window size but never
    exceeds it, and that progress goes from 0 to 100 without decreasing. The file
    must arrive intact, and every write must finish before the session is closed or
    the CRC is checked.
    """
    data = bytes(index % 251 for index in range(size))
    tracker = PendingWriteTracker(
        0.01, (MAVFTPOpCode.TERMINATE_SESSION, MAVFTPOpCode.CALC_FILE_CRC32)
    )
    server.before_reply = tracker
    ftp = create_ftp(server, window)
    async with ftp.put_gen(data, "/foo.bin") as events:
        percentages = [event.percentage or 0 async for event in events]

    assert tracker.peak == min(window, (size + 238) // 239)
    assert_complete_progress(percentages)
    assert server.files["foo.bin"] == data
    assert not server._sessions


@mark.parametrize(("initial_window", "next_window"), [(3, 1), (1, 3)])
async def test_put_adapts_upload_window(
    server: FakeMAVFTPServer, autojump_clock, initial_window: int, next_window: int
):
    """Uploads a file while the window size changes after the first write reply,
    either shrinking from 3 to 1 or growing from 1 to 3.

    Tests that the upload follows the new size. After shrinking, every outstanding
    write must finish before the next one is sent. After growing, three writes must
    be in flight at the same time.
    """
    window = FixedUploadWindow(initial_window)
    pending = set()
    peak = 0
    initial_replies = set()

    async def delay_write_reply(request: MAVFTPMessage) -> None:
        nonlocal peak
        if request.opcode != MAVFTPOpCode.WRITE_FILE:
            return
        if request.offset >= initial_window * 239 and next_window == 1:
            # Shrinking the window must drain the whole initial batch first.
            assert len(initial_replies) == initial_window
            assert not pending
        pending.add(request.offset)
        peak = max(peak, len(pending))
        await sleep(0.001 * (request.offset // 239 + 1))
        pending.remove(request.offset)
        if request.offset < initial_window * 239:
            initial_replies.add(request.offset)
        window.size = next_window

    server.before_reply = delay_write_reply
    ftp = create_ftp(server, window)
    data = b"x" * (239 * 10)
    await ftp.put(data, "/foo.bin")
    assert peak == 3
    assert server.files["foo.bin"] == data


async def test_put_retries_lost_requests_and_replies_with_reordered_acks(
    server: FakeMAVFTPServer, autojump_clock
):
    """Uploads a file with three writes in flight. The first write request is lost,
    the reply to the second write is lost, and the third write is acknowledged
    first. The sequence numbers wrap around during the upload.

    Tests that only the two affected writes are retried and that the file arrives
    intact.
    """
    attempts: dict[int, int] = {}
    acknowledged_offsets = []

    def count_write(request: MAVFTPMessage) -> None:
        if request.opcode == MAVFTPOpCode.WRITE_FILE:
            attempts[request.offset] = attempts.get(request.offset, 0) + 1

    def drop_first_write(request: MAVFTPMessage) -> bool:
        return (
            request.opcode == MAVFTPOpCode.WRITE_FILE
            and request.offset == 0
            and attempts[0] == 1
        )

    async def delay_write_reply(request: MAVFTPMessage) -> None:
        if request.opcode != MAVFTPOpCode.WRITE_FILE:
            return
        if request.offset == 239 and attempts[239] == 1:
            await sleep_forever()  # Write succeeded, but its ACK was lost.
        await sleep(0.001)
        acknowledged_offsets.append(request.offset)

    server.on_request = count_write
    server.drop_request = drop_first_write
    server.before_reply = delay_write_reply
    ftp = create_ftp(server, 3)
    # Exercise sequence-number rollover while requests overlap.
    ftp._seq = islice(cycle(range(65536)), 65532, None)
    data = bytes(range(251)) * 10
    await ftp.put(data, "/foo.bin")

    assert attempts[0] == attempts[239] == 2
    assert all(count == 1 for offset, count in attempts.items() if offset > 239)
    assert acknowledged_offsets[0] == 478
    assert server.files["foo.bin"] == data


async def test_put_pipeline_timeout_cancels_other_writes(
    server: FakeMAVFTPServer, autojump_clock
):
    """Uploads a file with three writes in flight while the first write never gets a
    reply and the other writes keep succeeding.

    Tests that the first write times out within its own retry budget and that the
    timeout cancels the remaining writes. The session must be closed without a CRC
    check.
    """
    # Other writes continue succeeding while offset zero times out. They must
    # not reset its retry budget or extend its deadline.
    tracker = PendingWriteTracker(0.009, (MAVFTPOpCode.TERMINATE_SESSION,))
    server.drop_request = lambda request: (
        request.opcode == MAVFTPOpCode.WRITE_FILE and request.offset == 0
    )
    server.before_reply = tracker
    ftp = create_ftp(server, 3)
    ftp._retry_policy = FixedRetryPolicy(max_retries=1, timeout=0.01)
    ftp._adaptive_timeout = TCPRetransmissionTimeout(min_timeout=0.01, max_timeout=0.01)
    started_at = current_time()
    with raises(TooSlowError):
        await ftp.put(b"x" * 5000, "/foo.bin")
    assert current_time() - started_at < 0.021
    assert tracker.pending == 0
    assert not server._sessions
    assert server.opcodes[-1] == MAVFTPOpCode.TERMINATE_SESSION
    assert MAVFTPOpCode.CALC_FILE_CRC32 not in server.opcodes


@mark.parametrize("window", [1, 3])
async def test_put_keeps_backed_off_timeout_on_slow_link(
    server: FakeMAVFTPServer, autojump_clock, window: int
):
    """Uploads a file while every write reply takes longer than the timeout that
    the retry policy learned from the fast CREATE_FILE reply.

    Tests that only the writes of the first window time out. The backed-off
    timeout must carry over to the next writes, and every later write must be
    sent once.
    """
    attempts: dict[int, int] = {}

    def count_write(request: MAVFTPMessage) -> None:
        if request.opcode == MAVFTPOpCode.WRITE_FILE:
            attempts[request.offset] = attempts.get(request.offset, 0) + 1

    server.on_request = count_write
    server.before_reply = PendingWriteTracker(0.15)
    ftp = create_ftp(server, window)
    data = b"x" * (239 * 20)
    await ftp.put(data, "/foo.bin")

    assert server.files["foo.bin"] == data
    first_window = {239 * index for index in range(window)}
    assert all(attempts[offset] > 1 for offset in first_window)
    assert all(
        count == 1 for offset, count in attempts.items() if offset not in first_window
    )


async def test_put_pipeline_nak_preserves_exception_and_closes_session(
    server: FakeMAVFTPServer, autojump_clock
):
    """Uploads a file with three writes in flight to a server that rejects every
    write with FILE_PROTECTED.

    Tests that the original `OperationNotAcknowledgedError` reaches the caller and
    that the session is closed.
    """
    original_handle = server._handle

    def reject_write(request: MAVFTPMessage) -> MAVFTPMessage:
        if request.opcode == MAVFTPOpCode.WRITE_FILE:
            return server._nak(MAVFTPErrorCode.FILE_PROTECTED)
        return original_handle(request)

    server._handle = reject_write
    ftp = create_ftp(server, 3)
    with raises(OperationNotAcknowledgedError) as ex:
        await ftp.put(b"x" * 5000, "/foo.bin")
    assert ex.value.code == MAVFTPErrorCode.FILE_PROTECTED
    assert not server._sessions


async def test_put_pipeline_closes_session_when_progress_consumer_stops(
    server: FakeMAVFTPServer, autojump_clock
):
    """Starts an upload with three writes in flight and stops reading progress
    events at the first nonzero percentage.

    Tests that abandoning the progress generator closes the session on the server.
    """
    ftp = create_ftp(server, 3)
    async with ftp.put_gen(b"x" * 5000, "/foo.bin") as events:
        async for event in events:
            if event.percentage:
                break
    assert not server._sessions


@mark.parametrize("rssi_mode", list(RSSIMode))
@mark.parametrize(
    ("txbuf", "expected"),
    [(0, 1), (1, 1), (10, 1), (11, 5), (50, 5), (99, 5), (100, 5), (101, 1), (255, 1)],
)
def test_uav_mavftp_upload_window(txbuf: int, expected: int, rssi_mode: RSSIMode):
    """Feeds one RADIO_STATUS message to a UAV with pipelining enabled, in every
    RSSI mode, and creates an upload window for the UAV.

    Tests that the tx buffer report is stored regardless of the RSSI mode. A valid,
    non-critical report starts the window at the baseline of 5 packets. Zero,
    critical and out-of-range values keep it at a single packet.
    """
    uav = create_uav(20)
    uav._rssi_mode = rssi_mode
    uav.handle_message_radio_status(radio_status(txbuf))
    report = uav.get_last_tx_buffer_report()
    assert report is not None
    assert report.free_percentage == txbuf
    assert create_mavftp_upload_window_for_uav(uav).poll() == expected


def test_uav_mavftp_upload_window_missing_and_stale_reports():
    """Creates upload windows for a UAV before and after it receives a RADIO_STATUS
    message, and ages the stored report past the timeout.

    Tests that a missing report gives a single packet, a fresh report gives the
    baseline and a stale report falls back to a single packet.
    """
    uav = create_uav(20)
    assert uav.get_last_tx_buffer_report() is None
    assert create_mavftp_upload_window_for_uav(uav).poll() == 1
    uav.handle_message_radio_status(radio_status(100))
    window = create_mavftp_upload_window_for_uav(uav)
    assert window.poll() == 5
    uav._last_messages[MAVMessageType.RADIO_STATUS].timestamp -= 6
    assert window.poll() == 1


@mark.parametrize(("maximum", "expected"), [(1, 1), (5, 5), (21, 5)])
async def test_uav_mavftp_upload_uses_configured_window(
    server: FakeMAVFTPServer, maximum: int, expected: int
):
    """Configures the driver with various maximum window sizes, feeds a RADIO_STATUS
    message to the UAV and uploads a file through `MAVFTP.for_uav()`.

    Tests that the connection uses the configured maximum: 1 disables pipelining,
    and larger values allow the baseline of 5 packets. The upload must succeed in
    every case.
    """
    uav = create_uav(maximum, server)
    uav.handle_message_radio_status(radio_status(50))
    ftp = MAVFTP.for_uav(uav)
    assert ftp._upload_window_factory().poll() == expected
    await ftp.put(b"test", "/foo.bin")


@mark.parametrize(
    ("value", "expected"),
    [
        (None, DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS),
        (1, 1),
        (25, 25),
        (0, DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS),
        (-1, DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS),
        (65, DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS),
        ("invalid", DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS),
    ],
)
def test_max_pending_file_upload_operations_configuration(value, expected: int):
    """Configures the extension with valid, missing and invalid values of
    `max_pending_file_upload_operations`.

    Tests that valid values reach the driver, and that missing, out-of-range or
    non-numeric values fall back to the default.
    """
    extension = MAVLinkDronesExtension()
    extension.log = Mock()
    driver = MAVLinkDriver()
    extension.configure_driver(driver, {"max_pending_file_upload_operations": value})
    assert driver.max_pending_file_upload_operations == expected


@mark.parametrize("override", [None, "", "uav-{0}"])
def test_mavlink_network_id_format_from_web_form(override):
    """Builds network specifications with a missing, empty or explicit `id_format`
    override, as the web configuration form submits them.

    Tests that a missing or empty override falls back to the extension-wide format
    and drones still get unique IDs. Other configuration keys must stay intact.
    """
    extension = MAVLinkDronesExtension()
    extension.log = Mock()
    configuration = {
        "id_format": "{0:02}",
        "max_pending_file_upload_operations": 5,
        "networks": {"mav": {"connections": ["default"]}},
    }
    if override is not None:
        configuration["networks"]["mav"]["id_format"] = override
    specs = extension._get_network_specifications_from_configuration(configuration)
    expected_format = override or "{0:02}"
    assert specs["mav"].id_format == expected_format
    assert specs["mav"].id_format.format(1, "mav") != specs["mav"].id_format.format(
        2, "mav"
    )
    assert configuration["max_pending_file_upload_operations"] == 5


@mark.parametrize("window", [1, 11])
async def test_put_cancelled_mid_transfer_releases_file_handle(
    server: FakeMAVFTPServer,
    window: int,
):
    """Cancels an upload when the first write arrives, with the same setup as
    `MAVLinkDriver.upload_show()`, and uploads the file again.

    Tests that the cancelled upload resets the sessions on the drone to release the
    open file handle, and that the next upload succeeds.
    """
    data = b"-- test script\n" * 100  # spans multiple chunks

    with CancelScope() as scope:
        server.on_request = CancelOnFirstWrite(scope, server)

        # Same setup as in MAVLinkDriver.upload_show()
        async with aclosing(create_ftp(server, window)) as ftp:
            await ftp.put(data, "/foo.txt")

    assert scope.cancelled_caught
    server.on_request = None

    # The cancelled upload must still close its file handle on the drone
    assert MAVFTPOpCode.RESET_SESSIONS in server.opcodes

    # The drone must accept the next upload
    async with aclosing(create_ftp(server)) as ftp:
        await ftp.put(data, "/foo.txt")
    assert server.files["foo.txt"] == data


def drop_for(opcode: int, duration: float) -> Callable[[MAVFTPMessage], bool]:
    """Returns a packet filter for FakeMAVFTPServer that drops every request
    with the given opcode until the given number of seconds has passed since
    the first such request.
    """
    started_at: float | None = None

    def drop(request: MAVFTPMessage) -> bool:
        nonlocal started_at
        if request.opcode != opcode:
            return False
        if started_at is None:
            started_at = current_time()
        return current_time() - started_at < duration

    return drop


async def test_put_retries_terminate_beyond_cleanup_timeout(
    server: FakeMAVFTPServer, autojump_clock
):
    """Uploads a file while the server drops TERMINATE_SESSION requests for longer
    than the cleanup timeout of cancelled transfers.

    Tests that a normal upload keeps retrying TERMINATE_SESSION until it succeeds,
    without falling back to RESET_SESSIONS.
    """
    # A normal upload keeps retrying TERMINATE_SESSION for longer than the
    # short deadline that applies to cancelled transfers
    duration = 2 * _MAVFTP_RESET_TIMEOUT
    server.drop_request = drop_for(MAVFTPOpCode.TERMINATE_SESSION, duration)

    async with aclosing(create_ftp(server)) as ftp:
        await ftp.put(b"data", "/foo.txt")

        # The session must be closed by TERMINATE_SESSION, not RESET_SESSIONS
        assert not server._sessions
        assert MAVFTPOpCode.RESET_SESSIONS not in server.opcodes


async def test_close_retries_reset_beyond_cleanup_timeout(
    server: FakeMAVFTPServer, autojump_clock
):
    """Closes a connection while an earlier client left a session open and the server
    drops RESET_SESSIONS requests for a while.

    Tests that closing the connection keeps retrying RESET_SESSIONS beyond the
    cleanup timeout until the session is closed.
    """
    # Session left open on the drone by an earlier client
    server._sessions[42] = "foo.txt"

    duration = (_MAVFTP_CLEANUP_TIMEOUT + _MAVFTP_RESET_TIMEOUT) / 2
    server.drop_request = drop_for(MAVFTPOpCode.RESET_SESSIONS, duration)

    async with aclosing(create_ftp(server)):
        pass

    assert not server._sessions


@mark.parametrize("window", [1, 11])
async def test_put_cancelled_on_dead_link_finishes_quickly(
    server: FakeMAVFTPServer, autojump_clock, window: int
):
    """Cancels an upload when the first write arrives and drops every request from
    that point on, simulating a dead link.

    Tests that the cleanup gives up after one short attempt each for
    TERMINATE_SESSION and RESET_SESSIONS instead of retrying for a long time.
    """
    data = b"-- test script\n" * 100  # spans multiple chunks

    with CancelScope() as scope:
        # The link dies together with the cancellation
        hook = CancelOnFirstWrite(scope, server, kill_link=True)
        server.on_request = hook

        async with aclosing(create_ftp(server, window)) as ftp:
            await ftp.put(data, "/foo.txt")

    assert scope.cancelled_caught
    cancelled_at = hook.cancelled_at
    assert cancelled_at is not None

    # One short attempt for TERMINATE_SESSION and one for RESET_SESSIONS
    assert current_time() - cancelled_at <= 2 * _MAVFTP_CLEANUP_TIMEOUT + 0.1


async def test_uav_upload_file(server: FakeMAVFTPServer):
    """Uploads a script twice through `MAVLinkUAV.upload_file()`, with different
    content each time.

    Tests that every progress event has a percentage, that progress goes from 0 to
    100 without decreasing, and that the second upload overwrites the file.
    """
    _, uav = create_fake_driver_and_uav(server, "upload_file")
    data = b"-- test script\n" * 100

    events = [event async for event in uav.upload_file(data, "/APM/scripts/foo.lua")]

    assert server.files["APM/scripts/foo.lua"] == data
    percentages = [event.percentage for event in events]
    assert all(percentage is not None for percentage in percentages)
    assert_complete_progress([percentage or 0 for percentage in percentages])

    # Uploading again overwrites the file
    await drain(uav.upload_file(b"print('v2')", "/APM/scripts/foo.lua"))

    assert server.files["APM/scripts/foo.lua"] == b"print('v2')"


@fixture
def driver_and_uav(server: FakeMAVFTPServer):
    return create_fake_driver_and_uav(server, "upload_file")


async def test_file_upload_command(server: FakeMAVFTPServer, driver_and_uav):
    """Runs the `__file_upload` command with base64-encoded data.

    Tests that the file arrives intact and that the command yields progress events
    up to 100%, followed by a summary message.
    """
    driver, uav = driver_and_uav
    data = b"-- test script\n" * 100

    events = [
        event
        async for event in MAVLinkDriver.handle_command___file_upload(
            driver,
            uav,
            path="/APM/scripts/foo.lua",
            data=b64encode(data).decode("ascii"),
        )
    ]

    assert server.files["APM/scripts/foo.lua"] == data
    assert events[-1] == f"Uploaded {len(data)} bytes to /APM/scripts/foo.lua"
    progress = events[:-1]
    assert all(isinstance(event, Progress) for event in progress)
    last_progress = progress[-1]
    assert isinstance(last_progress, Progress)
    assert last_progress.percentage == 100


async def test_file_upload_command_invalid_args(
    server: FakeMAVFTPServer, driver_and_uav
):
    """Runs the `__file_upload` command with a path that contains `..`.

    Tests that the command is rejected before any file or directory is created on
    the drone.
    """
    driver, uav = driver_and_uav

    with raises(CommandInvocationError):
        await drain(
            MAVLinkDriver.handle_command___file_upload(
                driver,
                uav,
                path="/APM/../foo.lua",
                data="",
            )
        )

    assert server.requests == []


async def test_file_upload_command_too_large(server: FakeMAVFTPServer, driver_and_uav):
    """Runs the `__file_upload` command with data one byte over the configured size
    limit.

    Tests that the command is rejected before any file or directory is created on
    the drone.
    """
    driver, uav = driver_and_uav
    driver.max_file_upload_size = 16

    with raises(CommandInvocationError):
        await drain(
            MAVLinkDriver.handle_command___file_upload(
                driver,
                uav,
                path="/APM/scripts/foo.lua",
                data=b64encode(b"x" * 17).decode("ascii"),
            )
        )

    assert server.requests == []


async def test_file_upload_command_failure(server: FakeMAVFTPServer, driver_and_uav):
    """Runs the `__file_upload` command into a directory path that a file occupies on
    the drone.

    Tests that the MAVFTP error reaches the caller and is logged once with the ID of
    the UAV.
    """
    driver, uav = driver_and_uav

    # A file where a directory should be makes the upload fail
    server.files["APM"] = bytearray()

    with raises(OperationNotAcknowledgedError):
        await drain(
            MAVLinkDriver.handle_command___file_upload(
                driver,
                uav,
                path="/APM/scripts/foo.lua",
                data=b64encode(b"data").decode("ascii"),
            )
        )

    driver.log.error.assert_called_once()
    assert driver.log.error.call_args.kwargs["extra"] == {"id": "42"}


@fixture
def driver_and_uav_for_crc(server: FakeMAVFTPServer):
    return create_fake_driver_and_uav(server, "get_file_crc32")


async def test_file_crc_command(server: FakeMAVFTPServer, driver_and_uav_for_crc):
    """Runs the `__file_crc` command on an existing file.

    Tests that the command returns the CRC32 of the file as 8 hexadecimal digits,
    and that closing the connection resets the sessions on the drone.
    """
    driver, uav = driver_and_uav_for_crc
    data = b"-- test script\n" * 100
    server.dirs.add("collmot")
    server.files["collmot/show.skyb"] = bytearray(data)

    result = await MAVLinkDriver.handle_command___file_crc(
        driver, uav, path="/collmot/show.skyb"
    )

    assert result == f"{crc32(data):08x}"
    assert len(result) == 8
    assert MAVFTPOpCode.RESET_SESSIONS in server.opcodes


async def test_file_crc_command_pads_with_zeros(
    server: FakeMAVFTPServer, driver_and_uav_for_crc
):
    """Runs the `__file_crc` command on an empty file.

    Tests that a CRC with leading zeros is still formatted as 8 hexadecimal digits.
    """
    driver, uav = driver_and_uav_for_crc
    server.files["empty.txt"] = bytearray()

    result = await MAVLinkDriver.handle_command___file_crc(
        driver, uav, path="/empty.txt"
    )

    assert result == f"{crc32(b''):08x}"
    assert len(result) == 8


async def test_file_crc_command_invalid_args(
    server: FakeMAVFTPServer, driver_and_uav_for_crc
):
    """Runs the `__file_crc` command with a path that contains `..`.

    Tests that the command is rejected before any request reaches the drone.
    """
    driver, uav = driver_and_uav_for_crc

    with raises(CommandInvocationError):
        await MAVLinkDriver.handle_command___file_crc(
            driver, uav, path="/collmot/../show.skyb"
        )

    assert server.opcodes == []


async def test_file_crc_command_missing_file(
    server: FakeMAVFTPServer, driver_and_uav_for_crc
):
    """Runs the `__file_crc` command on a missing file.

    Tests that the FILE_NOT_FOUND error reaches the caller without being logged as
    an error.
    """
    driver, uav = driver_and_uav_for_crc

    with raises(OperationNotAcknowledgedError) as ex:
        await MAVLinkDriver.handle_command___file_crc(
            driver, uav, path="/collmot/show.skyb"
        )

    assert ex.value.code == MAVFTPErrorCode.FILE_NOT_FOUND

    # A missing file is an expected outcome and must not be logged as an error
    driver.log.error.assert_not_called()


@fixture
def driver_and_uav_for_remove(server: FakeMAVFTPServer):
    return create_fake_driver_and_uav(server, "remove_file")


async def test_file_remove_command(server: FakeMAVFTPServer, driver_and_uav_for_remove):
    """Runs the `__file_remove` command on one of two files in a directory.

    Tests that only the given file is removed and that nothing is logged as an
    error.
    """
    driver, uav = driver_and_uav_for_remove
    server.dirs |= {"APM", "APM/scripts"}
    server.files["APM/scripts/foo.lua"] = bytearray(b"-- foo")
    server.files["APM/scripts/bar.lua"] = bytearray(b"-- bar")

    result = await MAVLinkDriver.handle_command___file_remove(
        driver, uav, path="/APM/scripts/foo.lua"
    )

    assert result == "Removed /APM/scripts/foo.lua"
    assert "APM/scripts/foo.lua" not in server.files
    assert "APM/scripts/bar.lua" in server.files
    driver.log.error.assert_not_called()


async def test_file_remove_command_invalid_args(
    server: FakeMAVFTPServer, driver_and_uav_for_remove
):
    """Runs the `__file_remove` command with invalid paths: one with `..`, a relative
    path, a directory path and a virtual `@PARAM` file.

    Tests that each path is rejected before any request reaches the drone.
    """
    driver, uav = driver_and_uav_for_remove

    for path in ("/APM/../foo.lua", "APM/foo.lua", "/APM/scripts/", "/@PARAM/x"):
        with raises(CommandInvocationError):
            await MAVLinkDriver.handle_command___file_remove(driver, uav, path=path)

    assert server.opcodes == []


@mark.parametrize("clobber_errno", [False, True])
async def test_file_remove_command_missing_file(
    clobber_errno: bool, driver_and_uav_for_remove
):
    """Runs the `__file_remove` command on a missing file, with and without clobbered
    errno values on the server.

    Tests that the error reaches the caller with the code that the server sent,
    without being logged as an error.
    """
    driver, uav = driver_and_uav_for_remove
    uav.driver.send_packet = FakeMAVFTPServer(clobber_errno=clobber_errno)

    with raises(OperationNotAcknowledgedError) as ex:
        await MAVLinkDriver.handle_command___file_remove(
            driver, uav, path="/APM/scripts/foo.lua"
        )

    expected = (
        MAVFTPErrorCode.FAIL_ERRNO if clobber_errno else MAVFTPErrorCode.FILE_NOT_FOUND
    )
    assert ex.value.code == expected

    # A missing file is an expected outcome and must not be logged as an error
    driver.log.error.assert_not_called()


async def test_file_remove_command_failure_is_logged(
    server: FakeMAVFTPServer, driver_and_uav_for_remove
):
    """Runs the `__file_remove` command while every request fails with a link error.

    Tests that the error reaches the caller and is logged once with the ID of the
    UAV.
    """
    driver, uav = driver_and_uav_for_remove
    server.on_request = Mock(side_effect=RuntimeError("link lost"))

    with raises(RuntimeError):
        await MAVLinkDriver.handle_command___file_remove(
            driver, uav, path="/APM/scripts/foo.lua"
        )

    driver.log.error.assert_called_once()
    assert driver.log.error.call_args.kwargs["extra"] == {"id": "42"}
