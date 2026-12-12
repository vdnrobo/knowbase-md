"""Run the local authoring workspace; the public site never imports this module."""
import argparse
from pathlib import Path
import threading
import webbrowser

from editor_app.server import make_server


def main():
    parser = argparse.ArgumentParser(description="Local knowbase editor")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    server = make_server(args.root, args.port, find_free=True)
    url = "http://127.0.0.1:" + str(server.server_port) + "/"
    print("Editor: " + url, flush=True)
    print("Project: " + str(args.root.resolve()), flush=True)
    if not args.no_open:
        threading.Timer(.3, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.app.close()
        server.server_close()


if __name__ == "__main__":
    main()
