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

WIRE_COMPILE_AND_RUN_BATCH_WRAPPER = r'''
import base64, json, os, signal, struct, subprocess, sys, threading, time
launcher = sys.argv[1] if len(sys.argv) > 1 else '/usr/local/lib/codedna-sandbox.py'
compile_timeout = float(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else 30.0
io_timeout = float(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else 15.0
batch_budget = float(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else 90.0
wire_b64 = len(sys.argv) > 5 and sys.argv[5] == '--wire-b64'
marker = b'CodeDNA sandbox child started\n'
art_limit = 1024 * 1024 + 1
out_limit = 16 * 1024 + 1
err_limit = 16 * 1024 + len(marker) + 1
max_payload = 64 * 1024 + 64 * 128 * 1024 + 8192

def _emit(out_bytes, err_bytes, code):
    if wire_b64:
        sys.stdout.buffer.write(base64.b64encode(out_bytes))
        sys.stderr.buffer.write(base64.b64encode(err_bytes))
    else:
        sys.stdout.buffer.write(out_bytes)
        sys.stderr.buffer.write(err_bytes)
    sys.exit(code)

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

t_io = time.monotonic()
rt = threading.Thread(target=_read_all, daemon=True)
rt.start()
rt.join(timeout=max(1.0, io_timeout))
if rt.is_alive() or read_err:
    _emit(b'', b'batch stdin error', 124 if rt.is_alive() else 125)
stdin_read_s = time.monotonic() - t_io

payload = b''.join(raw_chunks)
if len(payload) < 12 or payload[:4] != b'CDB2':
    _emit(b'', b'invalid CDB2 magic', 125)

pos = 4
src_len = struct.unpack('!I', payload[pos:pos + 4])[0]
pos += 4
if src_len > 64 * 1024 or pos + src_len + 4 > len(payload):
    _emit(b'', b'invalid source length', 125)
source_bytes = payload[pos:pos + src_len]
pos += src_len

case_count = struct.unpack('!I', payload[pos:pos + 4])[0]
pos += 4
if case_count <= 0 or case_count > 64:
    _emit(b'', b'invalid case count', 125)

cases = []
for _ in range(case_count):
    if pos + 4 > len(payload):
        _emit(b'', b'truncated case id len', 125)
    cid_len = struct.unpack('!I', payload[pos:pos + 4])[0]
    pos += 4
    if cid_len > 128 or pos + cid_len + 12 > len(payload):
        _emit(b'', b'invalid case id', 125)
    cid = payload[pos:pos + cid_len].decode('utf-8', errors='replace')
    pos += cid_len
    case_timeout = struct.unpack('!d', payload[pos:pos + 8])[0]
    pos += 8
    inp_len = struct.unpack('!I', payload[pos:pos + 4])[0]
    pos += 4
    if inp_len > 128 * 1024 or pos + inp_len > len(payload):
        _emit(b'', b'invalid case stdin len', 125)
    inp = payload[pos:pos + inp_len]
    pos += inp_len
    cases.append((cid, max(0.05, min(60.0, float(case_timeout))), inp))

def _run_child(op, stdin_data, limit_out, timeout_s, start_wait_s):
    started_at = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, '-I', launcher, op],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=(os.name != 'nt'),
    )
    bufs = [bytearray(), bytearray()]
    ovf = threading.Event()
    st = threading.Event()

    def stop():
        try:
            if os.name != 'nt':
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass

    def feed():
        try:
            proc.stdin.write(stdin_data)
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    def drain(stream, idx, limit):
        out = bufs[idx]
        fd = stream.fileno()
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                take = max(0, limit - len(out))
                out.extend(chunk[:take])
                if idx == 1 and not st.is_set() and marker in out:
                    st.set()
                if len(chunk) > take:
                    ovf.set()
                    stop()
                    break
        finally:
            stream.close()

    ft = threading.Thread(target=feed, daemon=True)
    threads = [
        threading.Thread(target=drain, args=(proc.stdout, 0, limit_out), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, 1, err_limit), daemon=True),
    ]
    ft.start()
    for t in threads:
        t.start()

    timed_out = False
    start_deadline = time.monotonic() + max(0.2, start_wait_s)
    while not st.is_set() and proc.poll() is None:
        rem = start_deadline - time.monotonic()
        if rem <= 0:
            timed_out = True
            stop()
            break
        st.wait(timeout=min(0.02, rem))

    if not timed_out and proc.poll() is None:
        try:
            proc.wait(timeout=max(0.05, timeout_s))
        except subprocess.TimeoutExpired:
            timed_out = True
            stop()
            proc.wait()
    elif timed_out:
        proc.wait()

    rc = proc.returncode
    join_deadline = time.monotonic() + 1.0
    for t in threads:
        t.join(max(0.0, join_deadline - time.monotonic()))
    ft.join(timeout=0.5)
    if any(t.is_alive() for t in threads):
        stop()
        rc = 125

    dur_ms = round((time.monotonic() - started_at) * 1000)
    return bytes(bufs[0]), bytes(bufs[1]), rc, timed_out, ovf.is_set(), dur_ms

# Step 1: Compile ONCE inside this isolated sandbox
t_comp = time.monotonic()
c_out, c_err, c_rc, c_to, c_ovf, c_ms = _run_child('compile', source_bytes, art_limit, compile_timeout, min(10.0, compile_timeout))
compile_s = time.monotonic() - t_comp
elf_valid = (c_rc == 0) and (not c_ovf) and (not c_to) and c_out.startswith(b'\x7fELF') and len(c_out) <= 1024 * 1024

compile_entry = {
    'stderr': base64.b64encode(c_err).decode('ascii'),
    'returncode': c_rc,
    'timed_out': c_to,
    'overflow': c_ovf,
    'elf_valid': elf_valid,
    'duration_ms': c_ms,
}

case_entries = []
t_exec = time.monotonic()
if elf_valid:
    art_prefix = struct.pack('!I', len(c_out)) + c_out
    batch_deadline = time.monotonic() + max(0.5, batch_budget)
    for cid, c_timeout, inp in cases:
        rem = batch_deadline - time.monotonic()
        if rem <= 0.05:
            case_entries.append({
                'case_id': cid,
                'stdout': '',
                'stderr': base64.b64encode(marker + b'Batch execution deadline reached.').decode('ascii'),
                'returncode': 124,
                'timed_out': True,
                'overflow': False,
                'duration_ms': 0,
            })
            continue
        try:
            os.unlink('/sandbox/submission')
        except OSError:
            pass
        r_out, r_err, r_rc, r_to, r_ovf, r_ms = _run_child(
            'run',
            art_prefix + inp,
            out_limit,
            min(c_timeout, max(0.05, rem)),
            min(5.0, max(0.2, rem)),
        )
        case_entries.append({
            'case_id': cid,
            'stdout': base64.b64encode(r_out).decode('ascii'),
            'stderr': base64.b64encode(r_err).decode('ascii'),
            'returncode': r_rc,
            'timed_out': r_to,
            'overflow': r_ovf,
            'duration_ms': r_ms,
        })
exec_s = time.monotonic() - t_exec

envelope = {
    'protocol_version': '2.0',
    'compile': compile_entry,
    'cases': case_entries,
    'timings': {
        'stdin_read_s': round(stdin_read_s, 4),
        'compile_s': round(compile_s, 4),
        'execution_s': round(exec_s, 4),
    },
}
_emit(json.dumps(envelope, separators=(',', ':')).encode('utf-8'), marker, 0)
'''

