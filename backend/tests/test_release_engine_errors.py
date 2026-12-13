"""Real HTTP error envelopes retain engine diagnostics at the backend boundary."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler

import pytest

from backend.app.adapters.service_adapters import ServiceUnavailableError, ValidationEngineAdapter
from backend.app.config.settings import Settings
from database.models import Problem
from backend.tests.test_contracts_and_adapters import _start_stub_server


def test_mutation_adapter_preserves_structured_engine_error():
    class EngineFailure(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            body = json.dumps({'error': {'code': 'ENGINE_BUSY', 'message': 'Workflow capacity in use.',
                'service': 'validation-engine', 'retryable': True, 'details': {'capacity': 1}}}).encode()
            self.send_response(503)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server, url = _start_stub_server(EngineFailure)
    try:
        adapter = ValidationEngineAdapter(Settings(validation_engine_url=url, use_mock_validation=False))
        problem = Problem(problem_id='test', formal_schema={}, constraints=[])
        with pytest.raises(ServiceUnavailableError) as caught:
            asyncio.run(adapter.evaluate_test_suite(problem, 'int main(){}', [], []))
        error = caught.value.structured_error
        assert error.code == 'ENGINE_BUSY'
        assert error.details == {'capacity': 1}
        assert error.retryable is True
    finally:
        server.shutdown()
        server.server_close()
