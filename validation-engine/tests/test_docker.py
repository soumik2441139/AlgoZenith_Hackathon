import json
import os
import subprocess
import sys
import time

import pytest

from app.engine import Engine
from app.execution import START_MARKER, DockerRunner, _Attached, _attached_command
from app.models import ValidationRequest


def test_missing_docker_fails_closed(monkeypatch):
    monkeypatch.setattr('app.execution.shutil.which', lambda _: None)
    runner = DockerRunner()
    assert not runner.available()
    artifact, result = runner.compile('int main() {}', 2)
    assert artifact is None
    assert result.status == 'infrastructure_error'
    assert runner.run(b'no binary', '', 2).status == 'infrastructure_error'


def test_remote_docker_host_is_rejected_without_contact(monkeypatch):
    monkeypatch.setattr('app.execution.shutil.which', lambda _: 'docker')
    monkeypatch.delenv('DOCKER_CONTEXT', raising=False)
    monkeypatch.setenv('DOCKER_HOST', 'tcp://example.invalid:2375')
    runner = DockerRunner()
    assert not runner.available()


def test_binary_transport_and_output_capture_limit():
    payload = b'a\x00\r\n\xff' * 20000
    echo = [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())']
    result = _attached_command(echo, payload, time.monotonic() + 5, len(payload))
    assert result.returncode == 0
    assert result.forced_status is None
    assert result.stdout == payload

    clipped = _attached_command(echo, payload, time.monotonic() + 5, len(payload) - 1)
    assert clipped.forced_status == 'output_limit'
    assert clipped.stdout == payload[:-1]


def test_compile_container_is_created_from_only_fixed_isolation_settings(monkeypatch):
    runner = DockerRunner()
    immutable_image = 'sha256:' + 'a' * 64
    runner.docker = 'docker'
    runner._endpoint = 'unix:///var/run/docker.sock'
    monkeypatch.setattr(runner, '_resolve', lambda: immutable_image)
    calls = []

    def handle_control(*args, **_):
        calls.append(args)
        state = b'{"Status":"exited","ExitCode":0,"Error":"","OOMKilled":false}'
        return subprocess.CompletedProcess(args, 0, state, b'')

    def handle_attach(command, payload, *_args, **_kwargs):
        assert command[:6] == [
            'docker', '--host=unix:///var/run/docker.sock', 'container', 'start', '--attach', '--interactive'
        ]
        assert payload == b'int main() {}'
        return _Attached(b'\x7fELFfake', START_MARKER, returncode=0)

    monkeypatch.setattr(runner, '_control', handle_control)
    monkeypatch.setattr('app.execution._attached_command', handle_attach)
    artifact, result = runner.compile('int main() {}', 15)

    create, inspect, remove = calls
    assert {'--network=none', '--read-only', '--pull=never', '--user=65534:65534',
            '--cap-drop=ALL', '--security-opt=no-new-privileges=true', '--cpus=1',
            '--pids-limit=32', '--memory=512m', '--memory-swap=512m'} <= set(create)
    assert not any(argument.startswith(('--mount', '--volume', '--privileged')) for argument in create)
    assert create[-4:] == (immutable_image, '-I', '/usr/local/lib/codedna-sandbox.py', 'compile')
    assert inspect[:2] == ('container', 'inspect')
    assert remove[:3] == ('container', 'rm', '--force')
    assert artifact == b'\x7fELFfake'
    assert result.status == 'ok'


@pytest.mark.parametrize(('state', 'status', 'stderr', 'expected'), [
    ('running', None, b'', 'infrastructure_error'),
    ('running', 'timeout', b'', 'infrastructure_error'),
    ('running', 'timeout', START_MARKER, 'timeout'),
    ('exited', None, START_MARKER, 'infrastructure_error'),
])
def test_runtime_distinguishes_startup_timeout_and_launcher_failure(monkeypatch, state, status, stderr, expected):
    runner = DockerRunner()
    payload = json.dumps({'Status': state, 'ExitCode': 125, 'Error': '', 'OOMKilled': False}).encode()
    monkeypatch.setattr(runner, '_control', lambda *args: subprocess.CompletedProcess(args, 0, payload, b''))
    attached = _Attached(b'', stderr, forced_status=status, returncode=125)
    _, result = runner._result('test-container', attached, False, time.monotonic())
    assert result.status == expected


@pytest.fixture(scope='module')
def docker_runner():
    if os.environ.get('CODEDNA_DOCKER_TESTS') != '1':
        pytest.skip('set CODEDNA_DOCKER_TESTS=1 to run live Docker tests')
    runner = DockerRunner()
    if runner.docker is None:
        pytest.skip('Docker CLI is missing from PATH')
    if not runner.available():
        pytest.fail('Docker CLI is present, but the local Linux daemon, required controls, or sandbox image is unavailable')
    return runner


def compile_program(runner, source):
    artifact, result = runner.compile(source, 15)
    assert result.status == 'ok', result
    assert artifact
    return artifact


def test_cpp17_compiles_and_receives_stdin(docker_runner):
    artifact = compile_program(docker_runner, '''
#include <iostream>
int main() { int n; std::cin >> n; std::cout << n * 2 << '\\n'; }
''')
    result = docker_runner.run(artifact, '7\n', 5)
    assert result.status == 'ok', result
    assert result.stdout == '14\n'


def test_compile_error_is_distinct_from_infrastructure_failure(docker_runner):
    artifact, result = docker_runner.compile('int main() { invalid_cpp(); }', 15)
    assert artifact is None
    assert result.status == 'compile_error'
    assert 'invalid_cpp' in result.stderr


@pytest.mark.parametrize(('source', 'status'), [
    ('int main() { return 125; }', 'runtime_error'),
    ('int main() { volatile unsigned counter = 0; for (;;) ++counter; }', 'timeout'),
    ('#include <iostream>\nint main() { for (;;) std::cout << "aaaaaaaa"; }', 'output_limit'),
])
def test_execution_failure_categories(docker_runner, source, status):
    artifact = compile_program(docker_runner, source)
    result = docker_runner.run(artifact, '', 3)
    assert result.status == status, result


def test_runtime_has_no_host_file_or_external_network_interface(docker_runner, tmp_path):
    sentinel = tmp_path / 'codedna-host-sentinel'
    sentinel.write_text('host-only', encoding='utf-8')
    test_paths = [sentinel.as_posix()]
    if os.name == 'nt':
        desktop_host_path = '/run/desktop/mnt/host/' + sentinel.drive[0].lower() + sentinel.as_posix()[2:]
        test_paths.append(desktop_host_path)
    open_sentinels = ' || '.join(f'std::ifstream({json.dumps(path)}).good()' for path in test_paths)
    artifact = compile_program(docker_runner, f'''
#include <fstream>
#include <iostream>
#include <string>
#include <unistd.h>
int main() {{
    bool sees_host = {open_sentinels};
    std::ifstream interfaces("/proc/net/dev");
    if (!interfaces.is_open()) return 2;
    std::string line;
    bool external = false;
    while (std::getline(interfaces, line)) {{
        auto split = line.find(':');
        auto first = line.find_first_not_of(' ');
        if (split != std::string::npos && line.substr(first, split - first) != "lo") {{
            external = true;
        }}
    }}
    std::cout << sees_host << ' ' << external << ' ' << getuid() << '\\n';
}}
''')
    result = docker_runner.run(artifact, '', 5)
    assert result.status == 'ok', result
    assert result.stdout.split() == ['0', '0', '65534']


@pytest.mark.parametrize(('reference_source', 'compilation_status'), [
    ('int main() { undefined_reference_function(); }', 'compile_error'),
    ('int main() { return 42; }', 'ok'),
])
def test_actual_reference_failure_is_inconclusive(docker_runner, reference_source, compilation_status):
    request = {
        'problem': {'id': 'reference-failure', 'fields': [{'kind': 'int', 'name': 'n', 'min': 0, 'max': 0}]},
        'reference': {'id': 'reference', 'source': reference_source},
        'candidate': {'id': 'candidate', 'source': 'int main() { return 0; }'},
        'count': 1,
        'limits': {'wall_seconds': 75, 'compile_seconds': 20, 'run_seconds': 8},
    }
    report = Engine(docker_runner).validate(ValidationRequest.model_validate(request))
    assert report.verdict == 'inconclusive'
    assert not report.complete
    assert report.error is not None and report.error.code == 'reference_failure'
    assert report.reference_compile is not None and report.reference_compile.status == compilation_status
    assert report.counterexample is None
    if compilation_status == 'compile_error':
        assert report.candidate_compile is None
        assert report.cases == []
    else:
        case, = report.cases
        assert case.outcome == 'reference_failure'
        assert case.reference.status == 'runtime_error'
        assert case.reference.exit_code == 42
        assert case.candidate is None


def test_runtime_does_not_inherit_host_credentials_and_uses_kernel_controls(docker_runner, monkeypatch):
    monkeypatch.setenv('CODEDNA_TEST_CREDENTIAL_SENTINEL', 'disposable-placeholder')
    runner = DockerRunner()
    assert runner.available()
    artifact = compile_program(runner, '''
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
int main() {
    if (std::getenv("CODEDNA_TEST_CREDENTIAL_SENTINEL")) return 2;
    std::ifstream status("/proc/self/status");
    std::string line;
    bool seccomp = false, no_new_privs = false, capabilities_dropped = false;
    while (std::getline(status, line)) {
        std::istringstream fields(line);
        std::string field, value;
        if (!(fields >> field >> value)) continue;
        if (field == "Seccomp:") seccomp = value == "2";
        if (field == "NoNewPrivs:") no_new_privs = value == "1";
        if (field == "CapEff:") capabilities_dropped = value.find_first_not_of('0') == std::string::npos;
    }
    return seccomp && no_new_privs && capabilities_dropped ? 0 : 3;
}
''')
    result = runner.run(artifact, '', 8)
    assert result.status == 'ok', result


def test_daemon_applies_limits_to_compilation_and_execution(docker_runner, monkeypatch):
    control = docker_runner._control
    containers = []

    def inspect_created(*args, **kwargs):
        result = control(*args, **kwargs)
        if args[:2] == ('container', 'create') and result.returncode == 0:
            name = next(value.split('=', 1)[1] for value in args if value.startswith('--name='))
            inspected = control('container', 'inspect', name)
            assert inspected.returncode == 0, inspected.stderr.decode(errors='replace')
            container, = json.loads(inspected.stdout)
            containers.append((name, container))
        return result

    monkeypatch.setattr(docker_runner, '_control', inspect_created)
    artifact = compile_program(docker_runner, 'int main() { return 0; }')
    result = docker_runner.run(artifact, '', 8)
    assert result.status == 'ok', result

    compile_container, execution_container = containers
    for (name, container), memory_mib in zip((compile_container, execution_container), (512, 128), strict=True):
        config = container['HostConfig']
        assert config['NetworkMode'] == 'none'
        assert config['ReadonlyRootfs'] and not config['Privileged']
        assert set(config['CapDrop']) == {'ALL'}
        assert config['Memory'] == config['MemorySwap'] == memory_mib * 1024 * 1024
        assert config['NanoCpus'] == 1_000_000_000
        assert config['PidsLimit'] == 32
        assert not config.get('Binds')
        assert all(mount['Type'] == 'tmpfs' for mount in container['Mounts'] or [])
        assert container['Config']['User'] == '65534:65534'
        removed = control('container', 'inspect', name)
        assert removed.returncode != 0 and b'No such' in removed.stderr
