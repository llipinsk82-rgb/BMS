"""Local sandbox entry point; production deployment and authenticated UI are not enabled."""
import argparse
import ipaddress
from pathlib import Path
import uvicorn
from .config import load_settings
from .runtime import build_scheduler
from .storage import Store
from .web import create_app


def main():
    parser = argparse.ArgumentParser(description="BMS local sandbox health service")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    args = parser.parse_args()
    settings = load_settings(args.config)
    bind=ipaddress.ip_address(args.bind)
    if bool(args.tls_cert)!=bool(args.tls_key):
        parser.error("Both TLS certificate and key are required")
    if not bind.is_loopback and (settings.panel is None or not args.tls_cert):
        parser.error("Non-loopback access requires authenticated panel and TLS")
    uvicorn.run(create_app(build_scheduler(settings, Store(settings.database))), host=args.bind,
                port=args.port, workers=1, proxy_headers=False, access_log=False,
                ssl_certfile=str(args.tls_cert) if args.tls_cert else None,
                ssl_keyfile=str(args.tls_key) if args.tls_key else None)


if __name__ == "__main__":
    main()
