"""Run the standalone service with ``python -m usdx_requests``."""

import argparse
import os
import uvicorn


def main():
    default_host = os.environ.get(
        "USDX_REQUESTS_HOST", os.environ.get("HOST", "127.0.0.1")
    )
    default_port = int(
        os.environ.get("USDX_REQUESTS_PORT", os.environ.get("PORT", "8000"))
    )

    parser = argparse.ArgumentParser(description="USDX song requests")
    parser.add_argument(
        "--host",
        default=default_host,
        help="HTTP listen address (env: USDX_REQUESTS_HOST or HOST)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help="HTTP listen port (env: USDX_REQUESTS_PORT or PORT)",
    )
    args = parser.parse_args()
    uvicorn.run(app="usdx_requests.app:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
