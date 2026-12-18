"""Offline-safe BMS database backup and verification commands."""
import argparse
from pathlib import Path

from .storage import Store, verify_database


def main() -> None:
    parser = argparse.ArgumentParser(description="BMS database maintenance")
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup", help="create a verified SQLite backup")
    backup.add_argument("--database", type=Path, required=True)
    backup.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser("verify", help="verify a private BMS database")
    verify.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "backup":
        result = Store(args.database).backup(args.output)
        print(f"backup verified: {result}")
    else:
        result = verify_database(args.database)
        print(
            "database verified: "
            f"schema={result['schema_version']} checks={result['checks']} "
            f"samples={result['samples']} incidents={result['incidents']}"
        )


if __name__ == "__main__":
    main()
