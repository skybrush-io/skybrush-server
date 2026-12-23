"""Implementation of the MAVFTP protocol on top of a MAVLink connection."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Iterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from enum import Enum, IntEnum
from errno import EEXIST, ENOSPC
from functools import partial
from io import BytesIO
from itertools import cycle, islice
from pathlib import PurePosixPath
from random import randint
from struct import Struct
from typing import TYPE_CHECKING, Protocol

from flockwave.concurrency import (
    AdaptiveTimeout,
    ExponentialBackoffPolicy,
    RetryPolicy,
    TCPRetransmissionTimeout,
    run_with_retries,
)
from trio import (
    BrokenResourceError,
    Cancelled,
    CancelScope,
    TooSlowError,
    as_safe_channel,
    move_on_after,
    open_memory_channel,
    open_nursery,
    wrap_file,
)

from flockwave.server.model.commands import Progress
from flockwave.server.show.utils import crc32_mavftp as crc32

from .types import MAVLinkMessage, UAVBoundPacketSenderFn, spec
from .upload_window import AdaptiveUploadWindow, FixedUploadWindow, UploadWindow

if TYPE_CHECKING:
    from .driver import MAVLinkUAV

__all__ = ("MAVFTP",)


FTPPath = str | bytes
"""Type specification for FTP paths that are accepted by MAVFTP."""

_MAVFTP_CHUNK_SIZE = 239
"""Maximum number of bytes allowed in a single read/write operation."""

_MAVFTP_RETRY_POLICY = ExponentialBackoffPolicy(
    timeout=0.1, max_retries=600, max_timeout=3
)
"""Retry policy of MAVFTP messages. The timeout of the first attempt comes from the
adaptive timeout of the connection once it has learned the round-trip time.
"""

_MAVFTP_CLEANUP_TIMEOUT = 3
"""Number of seconds to wait for the UAV to acknowledge a message that closes
a session or resets all sessions when the transfer was cancelled.
"""

_MAVFTP_RESET_TIMEOUT = 10
"""Number of seconds to wait for the UAV to acknowledge a message that resets
all sessions when the connection is closed normally.
"""


class MAVFTPOpCode(IntEnum):
    """Opcodes for the MAVFTP sub-protocol of MAVLink."""

    NONE = 0
    TERMINATE_SESSION = 1
    RESET_SESSIONS = 2
    LIST_DIRECTORY = 3
    OPEN_FILE_RO = 4
    READ_FILE = 5
    CREATE_FILE = 6
    WRITE_FILE = 7
    REMOVE_FILE = 8
    CREATE_DIRECTORY = 9
    REMOVE_DIRECTORY = 10
    OPEN_FILE_WO = 11
    TRUNCATE_FILE = 12
    RENAME = 13
    CALC_FILE_CRC32 = 14
    BURST_READ_FILE = 15
    ACK = 128
    NAK = 129


_mavftp_error_codes = {
    0: "No error",
    1: "FTP operation failed",
    2: "FTP operation failed",
    3: "Invalid payload size",
    4: "Session is not open",
    5: "All available sessions are already in use",
    6: "End of file or directory listing",
    7: "Unknown command",
    8: "File or directory already exists",
    9: "File or directory is write protected",
    10: "File or directory not found",
}


class MAVFTPErrorCode(IntEnum):
    """Error codes used in NAK messages of the MAVFTP protocol."""

    NONE = 0
    FAIL = 1
    FAIL_ERRNO = 2
    INVALID_DATA_SIZE = 3
    INVALID_SESSION = 4
    NO_SESSIONS_AVAILABLE = 5
    EOF = 6
    UNKNOWN_COMMAND = 7
    FILE_EXISTS = 8
    FILE_PROTECTED = 9
    FILE_NOT_FOUND = 10

    @staticmethod
    def to_string(code: int, errno: int | None = None) -> str:
        result = _mavftp_error_codes.get(int(code)) or f"Unknown error code {int(code)}"
        if errno == ENOSPC and code in (
            MAVFTPErrorCode.FAIL,
            MAVFTPErrorCode.FAIL_ERRNO,
        ):
            result = "No space left on device"
        if errno is not None:
            result = f"{result} (errno = {errno})"
        return result


_MAVFTPMessageStruct = Struct("<HBBBBBxI")
"""Struct representing the format of the payload of a MAVFTP message."""


class ListingEntryType(Enum):
    """Enum representing the file listing entry types supported by the MAVFTP
    protocol.
    """

    FILE = "F"
    DIRECTORY = "D"
    SKIP = "S"


@dataclass
class ListingEntry:
    """Data class representing a single entry in a file listing returned by
    a MAVFTP listing command.
    """

    name: str
    type: ListingEntryType
    size: int

    @classmethod
    def decode(cls, data: bytes):
        if not data:
            raise ValueError("Data must not be empty")

        head, sep, tail = data.partition(b"\t")
        size = int(tail) if tail else 0

        return cls(
            type=ListingEntryType(chr(head[0])),
            name=head[1:].decode("utf-8"),
            size=size,
        )

    @property
    def hidden(self) -> bool:
        return not self.name or self.name.startswith(".")

    @property
    def is_dir(self) -> bool:
        return self.type == ListingEntryType.DIRECTORY


class MAVFTPError(RuntimeError):
    """Base class for MAVFTP-related errors."""

    pass


class OperationNotAcknowledgedError(MAVFTPError):
    def __init__(
        self,
        code: int,
        errno: int | None = None,
        operation: int | None = None,
    ):
        message = MAVFTPErrorCode.to_string(code, errno)
        if operation is not None:
            try:
                operation_str = MAVFTPOpCode(operation).name
            except ValueError:
                operation_str = str(operation)
            message = f"{message} (operation = {operation_str})"

        super().__init__(message)
        self.code = code
        self.errno = errno
        self.opcode = operation

    @property
    def is_file_exists_error(self) -> bool:
        """Returns whether the error means that the file or directory being
        created already exists.
        """
        return self.code == MAVFTPErrorCode.FILE_EXISTS or (
            self.code == MAVFTPErrorCode.FAIL_ERRNO and self.errno == EEXIST
        )


class SequenceNumberMismatch(MAVFTPError):
    """Exception raised by MAVFTPMessage.decode() if the sequence ID of the
    received packet does not match the one we expect.
    """

    pass


@dataclass
class MAVFTPMessage:
    """Specification of a single MAVFTP message."""

    opcode: int
    session_id: int = 0
    offset: int = 0
    data: bytes = b""
    size: int | None = None

    @classmethod
    def decode(cls, payload: bytes, expected_seq_no: int | None = None):
        """Constructs a MAVFTP message by decoding the payload of a MAVLink
        FILE_TRANSFER_PROTOCOL message.

        Parameters:
            payload: the payload to decode
            expected_seq_no: the sequence number to expect in the payload

        Raises:
            SequenceNumberMismatch: when the expected sequence number does not match the
                one in the decoded message
        """
        nbytes = _MAVFTPMessageStruct.size

        head, data = payload[:nbytes], payload[nbytes:]
        (
            seq_no,
            session_id,
            opcode,
            size,
            req_opcode,
            burst_complete,
            offset,
        ) = _MAVFTPMessageStruct.unpack(bytes(head))

        if expected_seq_no is None or seq_no == expected_seq_no:
            return cls(
                opcode,
                session_id=session_id,
                offset=offset,
                data=bytes(data[:size]),
                size=size,
            )
        else:
            raise SequenceNumberMismatch()

    @classmethod
    def matches_sequence_no(cls, seq_no: int, message: MAVLinkMessage) -> bool:
        """Returns whether the payload of the given raw MAVLink
        FILE_TRANSFER_PROTOCOL message contains the given sequence number.

        Parameters:
            seq_no: the sequence number to expect in the payload
            message: the message to decode

        Returns:
            whether the message is a MAVLink FILE_TRANSFER_PROTOCOL message with
            the given expected sequence number
        """
        payload = message.payload
        return len(payload) >= _MAVFTPMessageStruct.size and (
            payload[0] + (payload[1] << 8) == seq_no
        )

    def encode(self, seq_no: int) -> bytes:
        """Encodes the message in a format that is suitable to be sent over a
        MAVLink connection, given its MAVFTP sequence number.
        """
        if len(self.data) > 251:
            raise ValueError(
                f"data too long; max length is 251 bytes, got {len(self.data)}"
            )

        size = self.size if self.size is not None else len(self.data)
        return (
            _MAVFTPMessageStruct.pack(
                seq_no, self.session_id, self.opcode, size, 0, 0, self.offset
            )
            + self.data
        )

    @property
    def error_code(self) -> int:
        """Returns the error code encapsulated in this message if it is a NAK.

        Returns:
            the error code

        Raises:
            RuntimeError: if the message is not a NAK
        """
        if self.is_nak and self.data:
            return self.data[0]
        else:
            raise RuntimeError("Message is not a NAK")

    @property
    def is_ack(self) -> bool:
        """Returns whether the message is an ACK."""
        return self.opcode == MAVFTPOpCode.ACK

    @property
    def is_nak(self) -> bool:
        """Returns whether the message is a NAK."""
        return self.opcode == MAVFTPOpCode.NAK

    def raise_error(self, replies_to: MAVFTPMessage | None = None) -> None:
        if self.is_nak:
            errno = self.data[1] if len(self.data) >= 2 else None
            operation = replies_to.opcode if replies_to else None
            raise OperationNotAcknowledgedError(
                self.error_code,
                errno=errno,
                operation=operation,
            )
        else:
            raise ValueError("Message is not an error")


class MAVFTPMessageSender(Protocol):
    def __call__(self, message: MAVFTPMessage) -> Awaitable[MAVFTPMessage]: ...


class MAVFTPSession:
    """Class representing a single reading or writing session over a MAVFTP
    connection.

    Do not create instances of this class directly unless you know what you are
    doing; typically, the MAVFTP class uses this internally.
    """

    def __init__(self, session_id: int, sender: MAVFTPMessageSender):
        """Constructor.

        Parameters:
            session_id: the session ID to use
            sender: callable that can be called with a single MAVFTPMessage to
                send it and wait for the reply from the flight controller
        """
        self._closed = False
        self._closing = False

        self._session_id = session_id
        self._sender = sender

    async def aclose(self) -> None:
        """Closes the session. The session object should not be used after
        calling this method.
        """
        if self._closed or self._closing:
            return

        self._closing = True
        try:
            await self._aclose()
            self._closed = True
        finally:
            self._closing = False

    async def _aclose(self) -> None:
        message = MAVFTPMessage(
            MAVFTPOpCode.TERMINATE_SESSION,
            session_id=self._session_id,
        )
        try:
            await self._sender(message)
        except Cancelled:
            # The transfer was cancelled. Make a short, shielded attempt to
            # close the file handle on the UAV. The deadline keeps a dead link
            # from blocking the cancellation for long.
            with CancelScope(shield=True), move_on_after(_MAVFTP_CLEANUP_TIMEOUT):
                await self._sender(message)
            raise

    def _ensure_open(self) -> None:
        """Ensures that the session is open.

        Raises:
            RuntimeError: if the session is already closed
        """
        if self._closed:
            raise RuntimeError("Session is already closed")
        elif self._closing:
            raise RuntimeError("Session is already being closed")

    async def read(self, size: int = _MAVFTP_CHUNK_SIZE, offset: int = 0) -> bytes:
        """Reads some data from the session at the given offset.

        Parameters:
            size: maximum number of bytes to read
            offset: offset to read from

        Returns:
            the bytes that were read or an empty byte array if EOF was
            reached or if the incoming size was zero
        """
        if size < 0:
            raise ValueError("size must be non-negative")
        elif size == 0:
            return b""
        elif size > _MAVFTP_CHUNK_SIZE:
            raise ValueError(
                f"chunk size too large, maximum allowed is {_MAVFTP_CHUNK_SIZE} bytes"
            )

        self._ensure_open()
        message = MAVFTPMessage(
            MAVFTPOpCode.READ_FILE,
            session_id=self._session_id,
            offset=offset,
            size=size,
        )
        reply = await self._sender(message)
        return reply.data

    async def write(self, data: bytes, offset: int = 0) -> int:
        """Writes the given data to the session at the given offset.

        Parameters:
            data: the data to write
            offset: the byte offset to write the data at

        Returns:
            the number of bytes written; always equal to ``len(data)``
        """
        self._ensure_open()
        message = MAVFTPMessage(
            MAVFTPOpCode.WRITE_FILE,
            session_id=self._session_id,
            offset=offset,
            data=data,
        )
        await self._sender(message)
        return len(data)


def create_mavftp_upload_window_for_uav(uav: MAVLinkUAV) -> UploadWindow:
    """Creates a MAVFTP upload window for the given UAV at the start of a MAVFTP
    session, taking into account the driver settings.
    """
    max_ops = uav.driver.max_pending_file_upload_operations
    if max_ops > 1:
        return AdaptiveUploadWindow(
            max_ops, report_source=uav.get_last_tx_buffer_report
        )
    else:
        return FixedUploadWindow()


class MAVFTP:
    """A single MAVFTP connection to a flight controller over a MAVLink connection."""

    _closed: bool
    """Stores whether the MAVFTP connection is closed already."""

    _closing: bool
    """Stores whether the MAVFTP connection is being closed."""

    _retry_policy: RetryPolicy
    """The retry policy to use for sending MAVFTP messages within the context of
    this connection.
    """

    _adaptive_timeout: AdaptiveTimeout
    """The adaptive timeout of the link to the UAV. It learns the round-trip time
    from every MAVFTP message of the connection.
    """

    _sender: UAVBoundPacketSenderFn
    """A function that can be called to send a MAVFTP message associated to
    this MAVFTP object.
    """

    _seq: Iterator[int]
    """An iterator yielding sequence numbers for the connection."""

    _upload_window_factory: Callable[[], UploadWindow]
    """Function that creates the window of a single upload that keeps track of the
    allowed number of in-flight MAVFTP requests.
    """

    @classmethod
    def for_uav(cls, uav: MAVLinkUAV):
        """Constructs a MAVFTP connection object to the given UAV."""
        sender: UAVBoundPacketSenderFn = partial(uav.driver.send_packet, target=uav)  # ty:ignore[invalid-assignment]
        return cls(
            sender,
            upload_window_factory=partial(create_mavftp_upload_window_for_uav, uav),
        )

    def __init__(
        self,
        sender: UAVBoundPacketSenderFn,
        *,
        upload_window_factory: Callable[[], UploadWindow] = FixedUploadWindow,
    ):
        """Creates a connection with an optional dynamic upload window.

        Args:
            sender: Sends a packet and waits for its matching reply.
            upload_window_factory: Creates the window that limits the number of
                unacknowledged writes. Each upload calls it once and owns the
                returned window until the upload ends. Defaults to an upload window
                that allows one MAVFTP packet in flight at a time.
        """
        self._closed = False
        self._closing = False

        self._retry_policy = _MAVFTP_RETRY_POLICY
        self._adaptive_timeout = TCPRetransmissionTimeout(
            min_timeout=0.05, max_timeout=3
        )

        self._path = PurePosixPath("/")
        self._seq = islice(cycle(range(65536)), randint(0, 65535), None)
        self._sender = sender
        self._upload_window_factory = upload_window_factory

    async def aclose(self) -> None:
        """Closes the MAVFTP connection and instructs the flight controller to
        close all open file handles.

        The connection object should not be used after this operation.
        """
        if self._closed or self._closing:
            return

        self._closing = True
        try:
            await self._aclose()
            self._closed = True
        except BrokenResourceError:
            # This is okay, this happens if we shut down the app while an upload
            # is in progress because the outbound packet queue gets closed.
            pass
        finally:
            self._closing = False

    async def _aclose(self) -> None:
        message = MAVFTPMessage(MAVFTPOpCode.RESET_SESSIONS)
        try:
            with move_on_after(_MAVFTP_RESET_TIMEOUT):
                await self._send_and_wait(message)
        except Cancelled:
            # Shielded for the same reason as in MAVFTPSession._aclose()
            with CancelScope(shield=True), move_on_after(_MAVFTP_CLEANUP_TIMEOUT):
                await self._send_and_wait(message)
            raise

    async def crc32(self, path: FTPPath) -> int:
        """Calculates the unsigned CRC32 checksum of a file on the UAV."""
        posix_path = self._resolve(path)
        message = MAVFTPMessage(MAVFTPOpCode.CALC_FILE_CRC32, data=posix_path)
        reply = await self._send_and_wait(message)
        return int.from_bytes(reply.data, byteorder="little")

    async def get(self, remote_path: FTPPath, fp=None) -> bytes | None:
        """Downloads a file at a given remote path.

        Parameters:
            path: remote path where the file is located
            fp: optional async file-like object to write the downloaded file to.
                When it is None, the file will be downloaded into memory and
                returned

        Returns:
            the contents of the downloaded file if `fp` was not `None`, `None`
            otherwise
        """
        remote_path = self._resolve(remote_path)

        if fp is None:
            buffer = BytesIO()
            await self.get(remote_path, wrap_file(buffer))
            return buffer.getvalue()

        message = MAVFTPMessage(MAVFTPOpCode.OPEN_FILE_RO, data=remote_path)
        reply = await self._send_and_wait(message)

        async with self._open_session(reply.session_id) as session:
            offset = 0
            got_eof = False
            while not got_eof:
                bytes_requested = _MAVFTP_CHUNK_SIZE
                try:
                    chunk = await session.read(offset=offset, size=bytes_requested)
                except OperationNotAcknowledgedError as ex:
                    if ex.code == MAVFTPErrorCode.EOF:
                        chunk = b""
                    else:
                        raise

                if chunk:
                    await fp.write(chunk)
                    offset += len(chunk)
                else:
                    got_eof = True

                if len(chunk) < bytes_requested:
                    got_eof = True

    @as_safe_channel
    async def ls(self, path: FTPPath = ".") -> AsyncGenerator[ListingEntry, None]:
        """Lists the contents of a directory on the flight controller.

        Yields:
            ListingEntryType: one entry for each file or directory in the given
                path
        """
        path = self._resolve(path)
        offset = 0

        while True:
            message = MAVFTPMessage(
                MAVFTPOpCode.LIST_DIRECTORY, data=path, offset=offset
            )
            reply = await self._send_and_wait(message, allow_nak=True)
            if reply.is_ack:
                for part in reply.data.split(b"\x00"):
                    if part:
                        yield ListingEntry.decode(part)
                        offset += 1
            elif reply.error_code == MAVFTPErrorCode.EOF:
                break
            else:
                reply.raise_error(replies_to=message)

    async def is_directory(self, path: FTPPath) -> bool:
        """Returns whether the given path is an existing directory on the
        flight controller.

        Returns:
            ``True`` if the path is an existing directory, ``False`` if it does
            not exist, is not a directory or cannot be listed
        """
        message = MAVFTPMessage(
            MAVFTPOpCode.LIST_DIRECTORY,
            data=self._to_directory_request_path(self._resolve(path)),
            offset=0,
        )
        reply = await self._send_and_wait(message, allow_nak=True)

        # An empty directory has no entries at offset 0; the FC replies
        # with an EOF NAK in this case
        return reply.is_ack or reply.error_code == MAVFTPErrorCode.EOF

    async def mkdir(self, path: FTPPath, parents: bool = False, exist_ok: bool = False):
        """Creates a directory on the UAV over a MAVLink connection."""
        path = self._resolve(path)

        if parents:
            exist_ok = True
            for parent in self._parents_of(path):
                await self.mkdir(parent, parents=False, exist_ok=True)

        message = MAVFTPMessage(
            MAVFTPOpCode.CREATE_DIRECTORY, data=self._to_directory_request_path(path)
        )
        try:
            await self._send_and_wait(message)
        except OperationNotAcknowledgedError as ex:
            if not exist_ok:
                raise
            if ex.is_file_exists_error:
                return

            # Workaround for a race condition in ArduPilot, found in
            # ArduCopter 4.6.3 and still present in upstream master as of
            # 2026-10-11 (GCS_FTP::error() in GCS_FTP.cpp, see the "errno's
            # are not thread-local" FIXME there). When the directory exists,
            # mkdir() fails with EEXIST, and the FTP thread reads errno to
            # pick the error code of the NAK. errno is a single global
            # variable on ChibiOS, and other threads that access the SD card
            # (e.g., the logger) reset it to 0 in the meanwhile. The NAK
            # becomes FAIL_ERRNO with errno 0 instead of FILE_EXISTS, and an
            # upload that creates its parent directories fails randomly.
            # Revisit this when ArduPilot makes errno thread-local or stops
            # relying on it in its FTP error replies.
            if ex.code in (
                MAVFTPErrorCode.FAIL,
                MAVFTPErrorCode.FAIL_ERRNO,
            ) and await self.is_directory(path):
                return

            raise

    async def put(
        self,
        data: bytes,
        remote_path: FTPPath,
        *,
        parents: bool = False,
        skip_crc_check: bool = False,
    ) -> None:
        """Uploads a file at a local path to the given remote path.

        Parameters:
            fp: async file-like object containing the data to be uploaded, or a
                raw bytes object
            remote_path: remote folder where the file should be uploaded
            parents: whether to create any parent directories automatically
            skip_crc_check: whether to skip the CRC check at the end of the upload.
                This is useful when uploading "virtual files" like ArduPilot's
                `@PARAM/param.pck` where the content of the file after the
                upload is not expected to match the uploaded content.
        """
        async with self.put_gen(
            data, remote_path, parents=parents, skip_crc_check=skip_crc_check
        ) as progress:
            # This is a generator, so we need to consume it to actually
            # upload the file
            async for _ in progress:
                pass

    @as_safe_channel
    async def put_gen(
        self,
        data: bytes,
        remote_path: FTPPath,
        *,
        parents: bool = False,
        skip_crc_check: bool = False,
    ) -> AsyncGenerator[Progress[None], None]:
        """Uploads a file at a local path to the given remote path.

        Due to how Python's async generator cleanup works, this method has to
        be used as a context manager first before iterating over the progress
        updates.

        Parameters:
            fp: async file-like object containing the data to be uploaded, or a
                raw bytes object
            remote_path: remote folder where the file should be uploaded
            parents: whether to create any parent directories automatically
            skip_crc_check: whether to skip the CRC check at the end of the upload.
                This is useful when uploading "virtual files" like ArduPilot's
                `@PARAM/param.pck` where the content of the file after the
                upload is not expected to match the uploaded content.

        Yields:
            progress updates about the state of the upload process
        """
        fp = BytesIO(data)
        total_length = len(data)

        remote_path = self._resolve(remote_path)
        if parents:
            # Resolved paths are relative to the root, without a leading slash
            parent = (PurePosixPath("/") / remote_path.decode("utf-8")).parent
            if parent != PurePosixPath("/"):
                await self.mkdir(str(parent), parents=True)

        message = MAVFTPMessage(MAVFTPOpCode.CREATE_FILE, data=remote_path)
        reply = await self._send_and_wait(message)

        expected_crc = 0
        offset = 0
        acknowledged = 0

        yield Progress(percentage=0)
        previous_progress = 0

        async with self._open_session(reply.session_id) as session:
            completed_tx, completed_rx = open_memory_channel[int | Exception](0)
            error: Exception | None = None
            upload_window = self._upload_window_factory()
            with completed_tx, completed_rx:
                async with open_nursery() as nursery:

                    async def write_chunk(chunk: bytes, chunk_offset: int) -> None:
                        result: int | Exception
                        try:
                            result = await session.write(chunk, offset=chunk_offset)
                        except Exception as ex:
                            result = ex
                        await completed_tx.send(result)

                    in_flight = 0
                    while offset < total_length or in_flight:
                        # Recheck the window before each new write. If it shrinks,
                        # drain outstanding writes before sending any more.
                        while offset < total_length and in_flight < max(
                            1, upload_window.poll()
                        ):
                            chunk = fp.read(_MAVFTP_CHUNK_SIZE)
                            nursery.start_soon(write_chunk, chunk, offset)
                            offset += len(chunk)
                            expected_crc = crc32(chunk, expected_crc)
                            in_flight += 1

                        result = await completed_rx.receive()
                        if isinstance(result, Exception):
                            error = result
                            nursery.cancel_scope.cancel()
                            break

                        in_flight -= 1
                        acknowledged += result
                        progress = acknowledged * 100 // total_length
                        if progress > previous_progress:
                            yield Progress(percentage=progress)
                            previous_progress = progress

            # Raise outside the nursery to preserve the existing exception API.
            if error is not None:
                raise error

        if not skip_crc_check:
            observed_crc = await self.crc32(remote_path)
            if observed_crc != expected_crc:
                raise RuntimeError(
                    "CRC mismatch, expected {0:08X}, got {1:08X}".format(
                        expected_crc, observed_crc
                    )
                )

        yield Progress(percentage=100)

    async def rm(self, path: FTPPath) -> None:
        """Removes a file at the given path in the MAVFTP session."""
        path = self._resolve(path)
        message = MAVFTPMessage(MAVFTPOpCode.REMOVE_FILE, data=path)
        await self._send_and_wait(message)

    @asynccontextmanager
    async def _open_session(
        self, session_id: int
    ) -> AsyncGenerator[MAVFTPSession, None]:
        """Context manager that creates a new MAVFTP session for file uploads or
        downloads and closes the session when the context is exited.
        """
        session = MAVFTPSession(session_id, self._send_and_wait)
        async with aclosing(session):
            yield session

    def _parents_of(self, path: FTPPath) -> Iterable[str]:
        """Returns the parent directories of a _resolved_ path, i.e. a path
        returned from `_resolve()`, from the topmost one downwards.

        The root directory is not included. The returned paths are absolute so
        they can safely be passed back to `_resolve()` again.
        """
        if isinstance(path, str):
            path_as_str = path
        elif isinstance(path, memoryview):
            path_as_str = path.tobytes().decode("utf-8")
        else:
            path_as_str = path.decode("utf-8")

        # Resolved paths are relative to the root, without a leading slash
        root = PurePosixPath("/")
        for parent_path in reversed((root / path_as_str).parents):
            if parent_path != root:
                yield str(parent_path)

    @staticmethod
    def _to_directory_request_path(path: bytes) -> bytes:
        """Converts a _resolved_ path, i.e. a path returned from `_resolve()`,
        to the form sent in directory-related requests. Regular paths get a
        leading slash; virtual paths (starting with ``@``) are left as is.
        """
        return path if path.startswith(b"@") else b"/" + path

    def _resolve(self, name: FTPPath = ".") -> bytes:
        """Resolves a relative or absolute path name with the current path of
        this connection and returns an appropriate POSIX path object.
        """
        if isinstance(name, bytes):
            name = name.decode("utf-8")

        # This is tricky; if we let the path start with a slash, the MAVFTP
        # implementation of the ArduPilot SITL would let us "escape" the
        # directory the SITL simulator was started from, so we always strip the
        # leading slash
        assert isinstance(name, str)
        return self._to_ftp_path(self._path / name)

    async def _send_and_wait(
        self,
        message: MAVFTPMessage,
        *,
        allow_nak: bool = False,
    ) -> MAVFTPMessage:
        """Sends a raw FTP message over the connection and waits for the response
        from the flight controller.

        Parameters:
            message: the MAVFTP message to send
            allow_nak: whether we consider a NAK message a valid response

        Returns:
            the FTP message sent by the UAV in response

        Raises:
            TooSlowError: if the UAV failed to respond either with an ACK or a
                NAK in time.
        """
        encoded_message = message.encode(next(self._seq)).ljust(251, b"\x00")
        expected_seq_no = next(self._seq)
        sender = self._sender

        async def do_send():
            reply = await sender(
                spec.file_transfer_protocol(target_network=0, payload=encoded_message),
                wait_for_response=spec.file_transfer_protocol(
                    partial(MAVFTPMessage.matches_sequence_no, expected_seq_no)
                ),
            )
            assert reply is not None
            return reply

        while True:
            try:
                reply = await run_with_retries(
                    do_send,
                    self._retry_policy,
                    adaptive_timeout=self._adaptive_timeout,
                )
            except TimeoutError:
                raise TooSlowError(
                    "No response received for MAVFTP packet in time"
                ) from None

            reply = MAVFTPMessage.decode(reply.payload)
            if reply.is_ack:
                return reply
            elif reply.is_nak:
                if allow_nak:
                    return reply
                else:
                    reply.raise_error(replies_to=message)
            else:
                raise RuntimeError("Received reply that is neither ACK nor NAK")

    def _to_ftp_path(self, posix_path: PurePosixPath) -> bytes:
        return (str(posix_path)[1:] or ".").encode("utf-8")
