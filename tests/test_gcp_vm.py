import asyncio
from aiohttp import web
import pytest

from gcp_vm import COMPUTE_SCOPE, GCPVMClient, GCPVMError


class FakeCredentials:
    def __init__(self, tokens: list[str], valid: bool = True):
        self._tokens = list(tokens)
        self.token = self._tokens.pop(0)
        self.valid = valid
        self.refresh_calls = 0

    def refresh(self, request):
        self.refresh_calls += 1
        self.token = self._tokens.pop(0)
        self.valid = True


async def _start_server(handler):
    app = web.Application()
    app.router.add_post(
        "/compute/v1/projects/{project}/zones/{zone}/instances/{instance}/start",
        handler,
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"project": "", "zone": "us-east1-b", "instance": "vm-1", "sa_key_path": "/tmp/key.json"},
        {"project": "proj-1", "zone": "   ", "instance": "vm-1", "sa_key_path": "/tmp/key.json"},
        {"project": "proj-1", "zone": "us-east1-b", "instance": "", "sa_key_path": "/tmp/key.json"},
        {"project": "proj-1", "zone": "us-east1-b", "instance": "vm-1", "sa_key_path": " "},
    ],
)
def test_rejects_empty_config(kwargs):
    with pytest.raises(ValueError):
        GCPVMClient(**kwargs)


def test_start_instance_posts_bearer_token_and_returns_operation(monkeypatch):
    seen = {}
    creds = FakeCredentials(["tok-initial"])
    load_calls = []

    def fake_from_file(path, scopes):
        load_calls.append((path, scopes))
        return creds

    monkeypatch.setattr(
        "gcp_vm.service_account.Credentials.from_service_account_file",
        fake_from_file,
    )

    async def run():
        async def handler(request: web.Request):
            seen["path"] = request.path
            seen["auth"] = request.headers.get("Authorization")
            return web.json_response({"status": "PENDING", "name": "op-123"})

        runner, base_url = await _start_server(handler)
        client = GCPVMClient(
            "demo-project",
            "us-east1-b",
            "restream-vm",
            "/etc/streambot/key.json",
            base_url=base_url,
        )
        try:
            operation = await client.start_instance()
        finally:
            await client.close()
            await runner.cleanup()

        assert operation == {"status": "PENDING", "name": "op-123"}

    asyncio.run(run())
    assert seen["path"] == "/compute/v1/projects/demo-project/zones/us-east1-b/instances/restream-vm/start"
    assert seen["auth"] == "Bearer tok-initial"
    assert load_calls == [("/etc/streambot/key.json", [COMPUTE_SCOPE])]


def test_reuses_valid_credentials_and_refreshes_when_invalid(monkeypatch):
    auth_headers = []
    creds = FakeCredentials(["tok-1", "tok-2"], valid=True)
    load_calls = 0

    def fake_from_file(path, scopes):
        nonlocal load_calls
        load_calls += 1
        return creds

    monkeypatch.setattr(
        "gcp_vm.service_account.Credentials.from_service_account_file",
        fake_from_file,
    )

    async def run():
        async def handler(request: web.Request):
            auth_headers.append(request.headers.get("Authorization"))
            return web.json_response({"status": "RUNNING"})

        runner, base_url = await _start_server(handler)
        client = GCPVMClient(
            "demo-project",
            "us-east1-b",
            "restream-vm",
            "/etc/streambot/key.json",
            base_url=base_url,
        )
        try:
            await client.start_instance()
            await client.start_instance()
            creds.valid = False
            await client.start_instance()
        finally:
            await client.close()
            await runner.cleanup()

    asyncio.run(run())
    assert load_calls == 1
    assert creds.refresh_calls == 1
    assert auth_headers == ["Bearer tok-1", "Bearer tok-1", "Bearer tok-2"]


def test_raises_gcp_vm_error_with_json_message(monkeypatch):
    creds = FakeCredentials(["tok-1"])
    monkeypatch.setattr(
        "gcp_vm.service_account.Credentials.from_service_account_file",
        lambda path, scopes: creds,
    )

    async def run():
        async def handler(request: web.Request):
            return web.json_response(
                {"error": {"message": "Permission denied for compute.instances.start"}},
                status=403,
            )

        runner, base_url = await _start_server(handler)
        client = GCPVMClient(
            "demo-project",
            "us-east1-b",
            "restream-vm",
            "/etc/streambot/key.json",
            base_url=base_url,
        )
        try:
            with pytest.raises(GCPVMError) as exc_info:
                await client.start_instance()
        finally:
            await client.close()
            await runner.cleanup()

        assert exc_info.value.status_code == 403
        assert str(exc_info.value) == "Permission denied for compute.instances.start"

    asyncio.run(run())


def test_raises_gcp_vm_error_with_plain_text_fallback(monkeypatch):
    creds = FakeCredentials(["tok-1"])
    monkeypatch.setattr(
        "gcp_vm.service_account.Credentials.from_service_account_file",
        lambda path, scopes: creds,
    )

    async def run():
        async def handler(request: web.Request):
            return web.Response(text="Backend temporarily unavailable", status=500)

        runner, base_url = await _start_server(handler)
        client = GCPVMClient(
            "demo-project",
            "us-east1-b",
            "restream-vm",
            "/etc/streambot/key.json",
            base_url=base_url,
        )
        try:
            with pytest.raises(GCPVMError) as exc_info:
                await client.start_instance()
        finally:
            await client.close()
            await runner.cleanup()

        assert exc_info.value.status_code == 500
        assert str(exc_info.value) == "Backend temporarily unavailable"

    asyncio.run(run())
