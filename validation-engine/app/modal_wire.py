"""Bounded ASCII envelope for Modal's text-only sandbox log streams.

The remote wrapper invokes the existing trusted launcher. User source is only
stdin; it is never interpolated into Python or shell commands.
"""

WIRE_WRAPPER = r'''
import base64, os, signal, subprocess, sys, threading, time
operation = sys.argv[1]
launcher = sys.argv[2] if len(sys.argv) > 2 else '/usr/local/lib/codedna-sandbox.py'
out_limit = (1024 * 1024 if operation == 'compile' else 16 * 1024) + 1
err_limit = 16 * 1024 + len(b'CodeDNA sandbox child started\n') + 1
process = subprocess.Popen([sys.executable, '-I', launcher, operation],
    stdin=sys.stdin.buffer, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    start_new_session=(os.name != 'nt'))
buffers = [bytearray(), bytearray()]
overflow = threading.Event()
def stop():
    try:
        if os.name != 'nt':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
def drain(stream, output, limit):
    with stream:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            take = max(0, limit - len(output))
            output.extend(chunk[:take])
            if len(chunk) > take:
                overflow.set()
                stop()
                break
threads = [threading.Thread(target=drain, args=(stream, buffers[i], limit), daemon=True)
    for i, (stream, limit) in enumerate(((process.stdout, out_limit), (process.stderr, err_limit)))]
for thread in threads: thread.start()
status = process.wait()
join_deadline = time.monotonic() + 1
for thread in threads: thread.join(max(0, join_deadline-time.monotonic()))
if any(thread.is_alive() for thread in threads):
    stop()
    sys.exit(125)
sys.stdout.buffer.write(base64.b64encode(buffers[0]))
sys.stderr.buffer.write(base64.b64encode(buffers[1]))
sys.exit(2 if overflow.is_set() else status)
'''
