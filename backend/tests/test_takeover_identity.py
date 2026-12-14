import httpx
from backend.app.orchestration.modal_dispatcher import AzureContainerAppsJobTrigger


def test_modal_trigger_uses_container_apps_managed_identity(monkeypatch):
    monkeypatch.setenv('IDENTITY_ENDPOINT', 'http://identity.test/token')
    monkeypatch.setenv('IDENTITY_HEADER', 'local-identity-header')
    seen = []

    def transport(request):
        seen.append(request)
        if request.method == 'GET':
            assert str(request.url).startswith('http://identity.test/token?')
            assert request.headers['X-IDENTITY-HEADER'] == 'local-identity-header'
            assert request.url.params['api-version'] == '2019-08-01'
            return httpx.Response(200, json={'access_token': 'test-token'})
        assert request.headers['Authorization'] == 'Bearer test-token'
        return httpx.Response(200, json={'name': 'execution-test'})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        trigger = AzureContainerAppsJobTrigger(subscription_id='sub', resource_group='rg',
            job_name='consumer', http_client=client)
        assert trigger.trigger_consumer(job_id='job').triggered
    assert len(seen) == 2


def test_packaged_consumer_owns_engine_child_and_cleans_up(monkeypatch):
    from scripts import modal_job_consumer as consumer
    calls = []

    class Child:
        def poll(self): return None
        def terminate(self): calls.append('terminate')
        def wait(self, timeout): calls.append('wait')

    def spawn(argv, **kwargs):
        assert argv[-4:] == ['--host', '127.0.0.1', '--port', '8002']
        assert kwargs['env']['CODEDNA_EXECUTION_PROVIDER'] == 'modal'
        assert kwargs['env']['CODEDNA_PRODUCT_WALL_SECONDS'] == '120'
        calls.append('spawn')
        return Child()

    monkeypatch.setattr(consumer.subprocess, 'Popen', spawn)
    monkeypatch.setattr(consumer, 'verify_modal_engine_ready', lambda *args, **kwargs: True)
    with consumer.local_modal_engine() as url:
        assert url == 'http://127.0.0.1:8002'
    assert calls == ['spawn', 'terminate', 'wait']
