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

MAX_BATCH_CASES = 64

WIRE_BATCH_WRAPPER = r'''
import base64, json, os, signal, struct, subprocess, sys, threading, time
launcher = sys.argv[1] if len(sys.argv) > 1 else '/usr/local/lib/codedna-sandbox.py'
exec_timeout = float(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else 4.0
io_timeout = float(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else 15.0
batch_budget = float(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else 60.0
marker = b'CodeDNA sandbox child started\n'
out_limit = 16 * 1024 + 1
err_limit = 16 * 1024 + len(marker) + 1
max_payload = 1024 * 1024 + 64 * 128 * 1024 + 4096

raw_chunks = []
read_err = []
def _read_all():
    total = 0
    try:
        while True:
            chunk = sys.stdin.buffer.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_payload:
                read_err.append('payload_limit')
                return
            raw_chunks.append(chunk)
    except Exception as exc:
        read_err.append(str(exc))

rt = threading.Thread(target=_read_all, daemon=True)
rt.start()
rt.join(timeout=max(1.0, io_timeout))
if rt.is_alive() or read_err:
    sys.stderr.buffer.write(base64.b64encode(b'batch stdin error'))
    sys.exit(124 if rt.is_alive() else 125)

payload = b''.join(raw_chunks)
if len(payload) < 8:
    sys.stderr.buffer.write(base64.b64encode(b'truncated batch header'))
    sys.exit(125)

art_len = struct.unpack('!I', payload[:4])[0]
pos = 4 + art_len
if art_len <= 0 or art_len > 1024 * 1024 or pos + 4 > len(payload):
    sys.stderr.buffer.write(base64.b64encode(b'invalid artifact length'))
    sys.exit(125)

artifact = payload[4:pos]
case_count = struct.unpack('!I', payload[pos:pos + 4])[0]
pos += 4
if case_count <= 0 or case_count > 64:
    sys.stderr.buffer.write(base64.b64encode(b'invalid batch case count'))
    sys.exit(125)

inputs = []
for _ in range(case_count):
    if pos + 4 > len(payload):
        sys.stderr.buffer.write(base64.b64encode(b'truncated case length'))
        sys.exit(125)
    inp_len = struct.unpack('!I', payload[pos:pos + 4])[0]
    pos += 4
    if inp_len > 128 * 1024 or pos + inp_len > len(payload):
        sys.stderr.buffer.write(base64.b64encode(b'invalid case input length'))
        sys.exit(125)
    inputs.append(payload[pos:pos + inp_len])
    pos += inp_len

art_prefix = struct.pack('!I', len(artifact)) + artifact
batch_deadline = time.monotonic() + max(0.5, batch_budget)
results = []

for inp in inputs:
    rem_batch = batch_deadline - time.monotonic()
    if rem_batch <= 0.05:
        results.append({
            'stdout': '',
            'stderr': base64.b64encode(marker + b'Batch execution deadline reached.').decode('ascii'),
            'returncode': 124,
            'timed_out': True,
            'overflow': False,
            'duration_ms': 0,
            'budget_exhausted': True,
        })
        continue

    case_started = time.monotonic()
    process = subprocess.Popen(
        [sys.executable, '-I', launcher, 'run'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=(os.name != 'nt'),
    )
    buffers = [bytearray(), bytearray()]
    overflow = threading.Event()
    started = threading.Event()

    def stop(proc=process):
        try:
            if os.name != 'nt':
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass

    def feed(proc=process, data=art_prefix + inp):
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    def drain(stream, idx, limit, bufs=buffers, ovf=overflow, st=started, stp=stop):
        output = bufs[idx]
        fd = stream.fileno()
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                take = max(0, limit - len(output))
                output.extend(chunk[:take])
                if idx == 1 and not st.is_set() and marker in output:
                    st.set()
                if len(chunk) > take:
                    ovf.set()
                    stp()
                    break
        finally:
            stream.close()

    ft = threading.Thread(target=feed, daemon=True)
    threads = [
        threading.Thread(target=drain, args=(process.stdout, 0, out_limit), daemon=True),
        threading.Thread(target=drain, args=(process.stderr, 1, err_limit), daemon=True),
    ]
    ft.start()
    for t in threads:
        t.start()

    timed_out = False
    case_limit = min(exec_timeout, max(0.05, batch_deadline - time.monotonic()))
    start_wait_deadline = time.monotonic() + min(5.0, max(0.2, batch_deadline - time.monotonic()))
    while not started.is_set() and process.poll() is None:
        rem_start = start_wait_deadline - time.monotonic()
        if rem_start <= 0:
            timed_out = True
            stop()
            break
        started.wait(timeout=min(0.02, rem_start))

    if not timed_out and process.poll() is None:
        run_limit = min(case_limit, max(0.05, batch_deadline - time.monotonic()))
        try:
            process.wait(timeout=run_limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            stop()
            process.wait()
    elif timed_out:
        process.wait()

    status = process.returncode
    join_deadline = time.monotonic() + 1.0
    for t in threads:
        t.join(max(0.0, join_deadline - time.monotonic()))
    ft.join(timeout=0.5)
    if any(t.is_alive() for t in threads):
        stop()
        status = 125

    duration_ms = round((time.monotonic() - case_started) * 1000)
    results.append({
        'stdout': base64.b64encode(bytes(buffers[0])).decode('ascii'),
        'stderr': base64.b64encode(bytes(buffers[1])).decode('ascii'),
        'returncode': status,
        'timed_out': timed_out,
        'overflow': overflow.is_set(),
        'duration_ms': duration_ms,
        'budget_exhausted': False,
    })

out_json = json.dumps(results, separators=(',', ':')).encode('utf-8')
sys.stdout.buffer.write(base64.b64encode(out_json))
sys.stderr.buffer.write(base64.b64encode(marker))
sys.exit(0)
'''

