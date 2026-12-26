import asyncio
from typing import Optional
import aiohttp
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account

COMPUTE_SCOPE = "https://www.googleapis.com/auth/compute"
COMPUTE_BASE_URL = "https://compute.googleapis.com"


class GCPVMError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class GCPVMClient:
    """Starts a single Compute Engine VM instance via the REST API."""

    def __init__(
        self,
        project: str,
        zone: str,
        instance: str,
        sa_key_path: str,
        *,
        base_url: str = COMPUTE_BASE_URL,
        timeout_seconds: float = 15.0,
    ):
        fields = {
            "project": project,
            "zone": zone,
            "instance": instance,
            "sa_key_path": sa_key_path,
        }
        for name, value in fields.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")

        self.project = project.strip()
        self.zone = zone.strip()
        self.instance = instance.strip()
        self.sa_key_path = sa_key_path.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._credentials = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._token_lock = asyncio.Lock()

    def _get_access_token(self) -> str:
        if self._credentials is None:
            self._credentials = service_account.Credentials.from_service_account_file(
                self.sa_key_path, scopes=[COMPUTE_SCOPE]
            )
        if not self._credentials.valid:
            self._credentials.refresh(GoogleAuthRequest())
        return self._credentials.token

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def start_instance(self) -> dict:
        async with self._token_lock:
            token = await asyncio.to_thread(self._get_access_token)

        url = (
            f"{self._base_url}/compute/v1/projects/{self.project}"
            f"/zones/{self.zone}/instances/{self.instance}/start"
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        session = await self._ensure_session()
        async with session.post(url, headers=headers, timeout=self._timeout) as resp:
            raw_text = ""
            try:
                payload = await resp.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                raw_text = (await resp.text()).strip()
                payload = {}

            if resp.status >= 400:
                message = ""
                if isinstance(payload, dict):
                    error_obj = payload.get("error")
                    if isinstance(error_obj, dict):
                        message = error_obj.get("message") or ""
                if not message:
                    message = raw_text or f"HTTP {resp.status}"
                raise GCPVMError(message, status_code=resp.status)

            return payload if isinstance(payload, dict) else {}

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
