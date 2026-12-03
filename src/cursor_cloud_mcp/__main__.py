"""Entry point ``python -m cursor_cloud_mcp`` and console script ``cursor-cloud-mcp``."""

import sys

from cursor_cloud_mcp.server import run_stdio


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        run_stdio()
        return
    if args == ["http"]:
        # Imported here so the stdio path does not load the HTTP server.
        from cursor_cloud_mcp.http_server import run_http

        run_http()
        return
    sys.stderr.write("usage: cursor-cloud-mcp [http]\n")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
