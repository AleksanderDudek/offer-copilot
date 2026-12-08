"""Where the legacy ATS drops its nightly CSV export: an SFTP server (compose profile ``legacy``) or a local
directory (tests, demos without containers).

Paths come from an agent, so they are confined: relative, no ``..``, ``.csv`` only, size-capped. The source
URL decides the implementation: ``file:///abs/dir`` or ``sftp://user@host:port/dir``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import unquote, urlsplit

import asyncssh

from mcp_servers.legacy_ats.resilience import TransientError

MAX_EXPORT_BYTES = 5_000_000


class ExportPathError(ValueError):
    """The requested export path is not allowed or does not exist."""


class ExportConfigError(ValueError):
    """The export server refused us (host key, login): a configuration problem, not worth retrying."""


class ExportSource(Protocol):
    def describe(self) -> str: ...

    async def read(self, path: str) -> bytes: ...


def safe_relative(path: str) -> PurePosixPath:
    p = PurePosixPath(path.strip())
    if not path.strip() or p.is_absolute() or ".." in p.parts or "\\" in path:
        raise ExportPathError(f"export path must be relative to the export directory, got {path!r}")
    if p.suffix.lower() != ".csv":
        raise ExportPathError(f"only .csv exports can be imported, got {path!r}")
    return p


class LocalExportSource:
    def __init__(self, root: Path, max_bytes: int = MAX_EXPORT_BYTES) -> None:
        self.root = root.resolve()
        self.max_bytes = max_bytes

    def describe(self) -> str:
        return f"file://{self.root}"

    async def read(self, path: str) -> bytes:
        rel = safe_relative(path)
        return await asyncio.to_thread(self._read, rel, path)  # resolve/stat/read are blocking calls

    def _read(self, rel: PurePosixPath, path: str) -> bytes:
        target = (self.root / rel).resolve()
        if not target.is_relative_to(self.root):  # a symlink pointing out of the export directory
            raise ExportPathError(f"{path!r} is outside the export directory")
        if not target.is_file():
            raise ExportPathError(f"no export file {path!r}")
        with target.open("rb") as fh:
            data = fh.read(self.max_bytes + 1)  # bounded even if the file grows while we read
        if len(data) > self.max_bytes:
            raise ExportPathError(f"{path!r} is larger than {self.max_bytes} bytes")
        return data


class SftpExportSource:
    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        root: str,
        *,
        password: str | None = None,
        known_hosts: str | None = None,
        verify_host_key: bool = True,
        timeout_s: float = 15.0,
        max_bytes: int = MAX_EXPORT_BYTES,
    ) -> None:
        self.host, self.port, self.username = host, port, username
        self.root = PurePosixPath(root or "/")
        self.password = password
        self.known_hosts = known_hosts
        self.verify_host_key = verify_host_key
        self.timeout_s = timeout_s
        self.max_bytes = max_bytes

    def describe(self) -> str:
        return f"sftp://{self.username}@{self.host}:{self.port}{self.root}"

    async def read(self, path: str) -> bytes:
        remote = str(self.root / safe_relative(path))
        # Host keys: LEGACY_ATS_SFTP_KNOWN_HOSTS, else asyncssh's default (~/.ssh/known_hosts); None turns the
        # check off — acceptable for the local mock only (see .env.example).
        host_keys: dict[str, object] = {}
        if not self.verify_host_key:
            host_keys["known_hosts"] = None
        elif self.known_hosts:
            host_keys["known_hosts"] = self.known_hosts
        try:
            async with asyncio.timeout(self.timeout_s):
                async with (
                    asyncssh.connect(
                        self.host, self.port, username=self.username, password=self.password, **host_keys
                    ) as conn,
                    conn.start_sftp_client() as sftp,
                ):
                    # The server resolves symlinks: confine the *resolved* path, like the local source does.
                    root = PurePosixPath(_name(await sftp.realpath(str(self.root))))
                    real = PurePosixPath(_name(await sftp.realpath(remote)))
                    if not real.is_relative_to(root):
                        raise ExportPathError(f"{path!r} is outside the export directory")
                    async with sftp.open(str(real), "rb") as fh:
                        data = await fh.read(self.max_bytes + 1)
        except asyncssh.SFTPNoSuchFile as exc:
            raise ExportPathError(f"no export file {path!r}") from exc
        except asyncssh.HostKeyNotVerifiable as exc:
            raise ExportConfigError(
                f"the SFTP host key of {self.host} is not trusted: add it to LEGACY_ATS_SFTP_KNOWN_HOSTS"
            ) from exc
        except asyncssh.PermissionDenied as exc:
            raise ExportConfigError(
                f"the SFTP server refused the login of {self.username!r}: check LEGACY_ATS_SFTP_PASSWORD"
            ) from exc
        except (TimeoutError, OSError, asyncssh.Error) as exc:
            raise TransientError(f"SFTP export server unreachable: {type(exc).__name__}") from exc
        out = data.encode() if isinstance(data, str) else bytes(data)  # 'rb' yields bytes at runtime
        if len(out) > self.max_bytes:
            raise ExportPathError(f"{path!r} is larger than {self.max_bytes} bytes")
        return out


def _name(value: object) -> str:
    """``SFTPClient.realpath`` returns str, bytes or an ``SFTPName`` depending on the input type."""
    if isinstance(value, bytes):
        return value.decode()
    return str(getattr(value, "filename", value))


def export_source(
    url: str, *, password: str | None, known_hosts: str | None, timeout_s: float
) -> ExportSource:
    """``file:///abs/dir`` → :class:`LocalExportSource`; ``sftp://user@host[:port]/dir`` → :class:`SftpExportSource`.
    ``known_hosts="none"`` disables host key verification (the compose mock regenerates its key)."""
    parts = urlsplit(url)
    if parts.scheme == "file":
        return LocalExportSource(Path(unquote(parts.path)))
    if parts.scheme == "sftp":
        if not parts.hostname or not parts.username:
            raise ValueError("LEGACY_ATS_EXPORT_URL needs sftp://user@host[:port]/dir")
        insecure = (known_hosts or "").strip().lower() == "none"
        return SftpExportSource(
            parts.hostname,
            parts.port or 22,
            unquote(parts.username),
            unquote(parts.path) or "/",
            password=password,
            known_hosts=None if insecure else known_hosts,
            verify_host_key=not insecure,
            timeout_s=timeout_s,
        )
    raise ValueError(f"unsupported LEGACY_ATS_EXPORT_URL scheme {parts.scheme!r} (file:// or sftp://)")
