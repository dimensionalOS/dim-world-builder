"""World Builder's USD worker: one JSON-lines request {id, cmd, args} in, one reply {id, ok, result|error} out."""

import json
from pathlib import Path
import sys
import traceback

import usd_world


def handle(cmd: str, args: dict) -> object:
    if cmd == "write":
        return usd_world.write_scene(args["desc"], Path(args["out"]), Path(args["cacheDir"]))
    if cmd == "export":
        return usd_world.export(args["desc"], Path(args["out"]), args.get("form", "dir"), Path(args["cacheDir"]), args.get("rootFile", "scene.usda"), bool(args.get("clean", False)))
    if cmd == "inspect":
        return usd_world.inspect(args["path"])
    if cmd == "prepare_import":
        return usd_world.prepare_import(args["source"], Path(args["outDir"]), args.get("hidden", []), args.get("copy", True))
    if cmd == "import_colliders":
        return usd_world.import_colliders(Path(args["dir"]))
    if cmd == "clips":
        return usd_world.clips(args["scene"], args["owners"], float(args.get("tolerance", 0.02)), float(args.get("reach", 0.0)))
    if cmd == "render_view":
        return usd_world.render_view(args["scene"], args["camera"], int(args["width"]), int(args["height"]), args["out"])
    if cmd == "model_sizes":
        return usd_world.model_sizes(args["paths"])
    if cmd == "unresolved":
        return usd_world.unresolved(args["path"])
    if cmd == "stamp":
        return usd_world.source_stamp(args["path"])
    if cmd == "ping":
        return "pong"
    raise ValueError(f"unknown command {cmd!r}")


def main() -> None:
    out = sys.stdout
    # anything a library prints goes to stderr, never into the reply stream
    sys.stdout = sys.stderr
    for line in sys.stdin:
        if not line.strip():
            continue
        request = {}
        try:
            request = json.loads(line)
            reply = {"id": request.get("id"), "ok": True, "result": handle(request["cmd"], request.get("args", {}))}
        except Exception as error:  # noqa: BLE001  (every failure goes back to the caller)
            traceback.print_exc(file=sys.stderr)
            reply = {"id": request.get("id"), "ok": False, "error": f"{type(error).__name__}: {error}"}
        out.write(json.dumps(reply) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
