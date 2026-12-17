"""Local sandbox entry point; production deployment and authenticated UI are not enabled."""
import argparse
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
    args = parser.parse_args()
    settings = load_settings(args.config)
    uvicorn.run(create_app(build_scheduler(settings, Store(settings.database))), host="127.0.0.1", port=args.port, workers=1)


if __name__ == "__main__":
    main()
