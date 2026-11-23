"""Run the standalone service with ``python -m usdx_requests``."""

import argparse

import uvicorn


def main():
    parser = argparse.ArgumentParser(description="USDX song requests")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP listen address")
    parser.add_argument("--port", type=int, default=8000, help="HTTP listen port")
    args = parser.parse_args()
    uvicorn.run("usdx_requests.app:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
