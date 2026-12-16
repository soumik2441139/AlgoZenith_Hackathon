"""Bounded ASCII envelope for Modal's text-only sandbox log streams.

The remote wrapper invokes the existing trusted launcher, waits for the launcher's
START_MARKER (decoupling remote stdin transfer from program execution), and then
enforces the exact internal execution timeout independently of host-side gRPC latency.
User source is only stdin; it is never interpolated into Python or shell commands.
"""

WIRE_WRAPPER = r'''
import base64, os, signal, subprocess, sys, threading, time
operation = sys.argv[1]
launcher = sys.argv[2] if len(sys.argv) > 2 else '/usr/local/lib/codedna-sandbox.py'
exec_timeout = float(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else None
io_timeout = float(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else 15.0
marker = b'CodeDNA sandbox child started\n'
out_limit = (1024 * 1024 if operation == 'compile' else 16 * 1024) + 1
err_limit = 16 * 1024 + len(marker) + 1
process = subprocess.Popen([sys.executable, '-I', launcher, operation],
    stdin=sys.stdin.buffer, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    start_new_session=(os.name != 'nt'))
buffers = [bytearray(), bytearray()]
overflow = threading.Event()
started = threading.Event()
def stop():
    try:
        if os.name != 'nt':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
def drain(stream, idx, limit):
    output = buffers[idx]
    fd = stream.fileno()
    try:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            take = max(0, limit - len(output))
            output.extend(chunk[:take])
            if idx == 1 and not started.is_set() and marker in output:
                started.set()
            if len(chunk) > take:
                overflow.set()
                stop()
                break
    finally:
        stream.close()
threads = [threading.Thread(target=drain, args=(stream, i, limit), daemon=True)
    for i, (stream, limit) in enumerate(((process.stdout, out_limit), (process.stderr, err_limit)))]
for thread in threads: thread.start()
timed_out = False
if exec_timeout is not None and exec_timeout > 0:
    io_deadline = time.monotonic() + max(1.0, io_timeout)
    while not started.is_set() and process.poll() is None:
        rem_io = io_deadline - time.monotonic()
        if rem_io <= 0:
            timed_out = True
            stop()
            break
        started.wait(timeout=min(0.05, rem_io))
    if not timed_out and process.poll() is None:
        try:
            process.wait(timeout=exec_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            stop()
            process.wait()
    elif timed_out:
        process.wait()
    status = process.returncode
else:
    status = process.wait()
join_deadline = time.monotonic() + 1
for thread in threads: thread.join(max(0, join_deadline-time.monotonic()))
if any(thread.is_alive() for thread in threads):
    stop()
    sys.exit(125)
sys.stdout.buffer.write(base64.b64encode(buffers[0]))
sys.stderr.buffer.write(base64.b64encode(buffers[1]))
if overflow.is_set():
    sys.exit(2)
if timed_out:
    sys.exit(124)
sys.exit(status)
'''
