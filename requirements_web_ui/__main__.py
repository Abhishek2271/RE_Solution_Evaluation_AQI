"""Start with python -m requirements_web_ui in gpu_enabled."""
from __future__ import annotations
import argparse
from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="Local requirements pipeline web interface")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    app = create_app()
    print(f"Requirements workspace: http://127.0.0.1:{args.port}", flush=True)
    try:
        app.run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False, threaded=True)
    finally:
        app.extensions["jobs"].close()


if __name__ == "__main__":
    main()
