"""Connections to Agent Substrate from inside the cluster.

Two endpoints, two kinds of credential:

  - control plane (ate-api-server, gRPC): manages an actor's lifecycle.
    Authenticated with the pod's projected ServiceAccount token.
  - ingress router (atenet-router, HTTPS): carries requests to an actor.
    Authenticated with the pod's certificate (mTLS).

The kubelet rotates the token, the certificate and the CA bundle on disk, so
each connection is opened fresh and reads the files at that moment.
"""

import contextlib
import os
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass

import grpc
import httpx

import ateapi_pb2_grpc  # generated at image build from proto/ateapi.proto


@dataclass(frozen=True)
class Config:
    api_endpoint: str
    router_url: str
    token_file: str
    credential_bundle: str  # PEM: private key followed by the certificate chain
    ca_file: str  # trust bundle that signs both serving certificates

    @classmethod
    def from_env(cls) -> "Config":
        creds = os.environ.get("ATE_CREDENTIALS_DIR", "/var/run/ate")
        return cls(
            api_endpoint=os.environ.get("ATE_API_ENDPOINT", "dns:///api.ate-system.svc:443"),
            router_url=os.environ.get("ATE_ROUTER_URL", "https://atenet-router.ate-system.svc"),
            token_file=f"{creds}/token",
            credential_bundle=f"{creds}/credential-bundle.pem",
            ca_file=f"{creds}/ca.crt",
        )


class _TokenAuth(grpc.AuthMetadataPlugin):
    """Attaches the ServiceAccount token to every call, rereading the file each time."""

    def __init__(self, path: str) -> None:
        self._path = path

    def __call__(self, context, callback) -> None:
        try:
            with open(self._path) as f:
                callback((("authorization", f"Bearer {f.read().strip()}"),), None)
        except OSError as err:
            callback(None, err)


@contextlib.asynccontextmanager
async def control(cfg: Config) -> AsyncIterator[ateapi_pb2_grpc.ControlStub]:
    """A stub for Substrate's control plane (service substrate.ateapi.v1.Control)."""
    with open(cfg.ca_file, "rb") as f:
        ca = f.read()
    creds = grpc.composite_channel_credentials(
        grpc.ssl_channel_credentials(root_certificates=ca),
        grpc.metadata_call_credentials(_TokenAuth(cfg.token_file)),
    )
    # The api Service is headless: spread calls across its replicas.
    options = [("grpc.lb_policy_name", "round_robin")]
    async with grpc.aio.secure_channel(cfg.api_endpoint, creds, options=options) as channel:
        yield ateapi_pb2_grpc.ControlStub(channel)


@contextlib.asynccontextmanager
async def router(cfg: Config, atespace: str, actor: str) -> AsyncIterator[httpx.AsyncClient]:
    """An HTTP client whose requests go to one actor.

    The router picks the actor from the ate-target-actor header, and resumes
    it first if it is suspended.
    """
    tls = ssl.create_default_context(cafile=cfg.ca_file)
    tls.load_cert_chain(cfg.credential_bundle)
    async with httpx.AsyncClient(
        base_url=cfg.router_url,
        verify=tls,
        http2=True,
        timeout=30,
        headers={"ate-target-actor": f"{atespace}/{actor}"},
    ) as client:
        yield client
