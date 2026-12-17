"""Trusted launcher copied into the sandbox image at build time."""

import ctypes
import os
import shutil
import struct
import subprocess
import sys
import threading
from pathlib import Path


BINARY = Path('/sandbox/submission')
SOURCE = Path('/sandbox/submission.cpp')
MAX_ARTIFACT = 1024 * 1024
MAX_SOURCE = 256 * 1024
ENV = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C', 'TMPDIR': '/tmp'}
START_MARKER = b'CodeDNA sandbox child started\n'


def read_exact(size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = os.read(0, min(size - len(data), 65536))
        if not chunk:
            raise ValueError('missing artifact bytes')
        data.extend(chunk)
    return bytes(data)


def protect_launcher() -> None:
    # Deny same-UID child access to the supervisor's procfs descriptors and memory.
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    if libc.prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def forward_stream(stream, destination: int) -> None:
    # Use an unbuffered descriptor so an orphaned child cannot hold a Python I/O lock.
    while chunk := os.read(stream.fileno(), 4096):
        pending = memoryview(chunk)
        while pending:
            pending = pending[os.write(destination, pending):]


def supervise(command: list[str], *, compiler: bool = False) -> int:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if compiler else subprocess.PIPE,
        env=ENV,
    )
    assert process.stdout is not None
    streams = [(process.stdout, 2 if compiler else 1)]
    if process.stderr is not None:
        streams.append((process.stderr, 2))
    # Forward user output only after the supervisor confirms the process launched.
    os.write(2, START_MARKER)
    readers = [threading.Thread(target=forward_stream, args=stream, daemon=True) for stream in streams]
    for reader in readers:
        reader.start()
    try:
        return process.wait(timeout=65)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    finally:
        for reader in readers:
            reader.join(timeout=1)


def compile_source() -> int:
    source = sys.stdin.buffer.read(MAX_SOURCE + 1)
    if len(source) > MAX_SOURCE:
        return 125
    SOURCE.write_bytes(source)
    exit_code = supervise(
        ['/usr/local/bin/g++', '-std=c++17', '-O2', '-pipe', str(SOURCE), '-o', str(BINARY)],
        compiler=True,
    )
    if exit_code:
        return 1
    if BINARY.stat().st_size > MAX_ARTIFACT:
        return 2
    with BINARY.open('rb') as executable:
        shutil.copyfileobj(executable, sys.stdout.buffer)
    return 0


def run_binary() -> int:
    size = struct.unpack('!I', read_exact(4))[0]
    if not 0 < size <= MAX_ARTIFACT:
        raise ValueError('invalid artifact size')
    try:
        BINARY.unlink()
    except FileNotFoundError:
        pass
    BINARY.write_bytes(read_exact(size))
    BINARY.chmod(0o500)
    # A launcher deadline is a cleanup backstop if the host loses contact with Docker.
    # Exiting container PID 1 also terminates processes the submission left behind.
    exit_code = supervise([str(BINARY)])
    if exit_code == 125:
        return 124  # Reserve 125 for the trusted launcher reporting an infrastructure failure.
    return exit_code if exit_code >= 0 else 128 - exit_code


if __name__ == '__main__':
    try:
        protect_launcher()
        if sys.argv[1:] == ['compile']:
            raise SystemExit(compile_source())
        if sys.argv[1:] == ['run']:
            raise SystemExit(run_binary())
        raise ValueError('unsupported launcher operation')
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f'sandbox launcher: {error}', file=sys.stderr)
        raise SystemExit(125) from None
