"""Run all three group-chat implementations against the same benchmark proxy."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from time import monotonic

from gateway import ROUTE_CHANGED
from proxy import Proxy, SCENE_EXTRA, SCENE_TAIL
import run_dafeiyu
import run_dsh
import run_maibot

SCENES = Path(__file__).with_name("scenes.json")
SYSTEMS = {"dafeiyu": run_dafeiyu, "maibot": run_maibot, "dsh": run_dsh}


def run_one(system, number, scene, proxy, local):
    runner = SYSTEMS[system]
    scope = f"r{number}-{scene['id']}"
    endpoint = f"{local}/{system}/{scope}/v1"
    row = dict(system=system, version=runner.VERSION, model=proxy.label,
               scene=scene["id"], run=number, replies=[], calls=0, error=None,
               gateway=proxy.gateway_mode, waited_seconds=0.0)
    started = monotonic()

    def wait_tail(turns=()):
        waiting = monotonic()
        finished = proxy.wait_for_scene(system, scope, SCENE_TAIL, SCENE_EXTRA, turns)
        row["waited_seconds"] = round(monotonic() - waiting, 3)
        if not finished and not proxy.stopped.is_set():
            row["error"] = "scene still waiting on gateway at the deadline"

    if proxy.stopped.is_set():
        return dict(row, error=ROUTE_CHANGED)
    try:
        runner.run(scene, proxy.model, endpoint, row, wait_tail, proxy.stopped)
    except RuntimeError as exc:
        # Runners only raise fixed, benchmark-owned error messages.
        row["error"] = str(exc)
    except Exception as exc:
        row["error"] = f"runner failed ({type(exc).__name__})"
    stats = proxy.stats(system, scope)
    if proxy.stopped.is_set():
        row["error"] = ROUTE_CHANGED
    elif stats["error"] and not row["error"]:
        row["error"] = f"proxy HTTP {stats['error']}"
    row["calls"], row["embeddings"], row["models"] = (
        stats["calls"], stats["embeddings"], stats["models"]
    )
    if system == "dsh" and not row["error"] and row["calls"] < len(scene["lines"]):
        row["error"] = "dsh did not reach the model for every message"
    row["elapsed_seconds"] = round(monotonic() - started, 3)
    return row


def save(out, rows):
    path = out / "results.json"
    merged = {}
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(existing, list):
            raise ValueError("invalid existing results")
        for row in existing:
            if not isinstance(row, dict):
                raise ValueError("invalid existing results")
            row.setdefault("gateway", False)
            merged[row["system"], row["run"], row["scene"]] = row
    except FileNotFoundError:
        pass
    except (TypeError, KeyError):
        raise ValueError("invalid existing results") from None
    for row in rows:
        merged[row["system"], row["run"], row["scene"]] = row
    temporary = out / ".results.json.tmp"
    temporary.write_text(json.dumps(list(merged.values()), ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def selected(parser, flag, value, choices):
    if value is None:
        return list(choices)
    items = value.split(",")
    if any(item not in choices for item in items):
        parser.error(f"unknown selection for {flag}")
    return list(dict.fromkeys(items))


def scene_workers(system, parallel):
    return min(parallel, run_maibot.parallel_limit()) if system == "maibot" else parallel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--out", type=Path, default=Path("bench-results"))
    parser.add_argument("--cap", type=int, default=500)
    parser.add_argument("--parallel", type=int, default=12)
    parser.add_argument("--systems", help="comma-separated system names")
    parser.add_argument("--scenes", help="comma-separated scene IDs")
    args = parser.parse_args()
    if min(args.runs, args.cap, args.parallel) < 1:
        parser.error("--runs, --cap and --parallel must be positive")
    data = json.loads(SCENES.read_text(encoding="utf-8"))
    by_id = {scene["id"]: dict(scene, bot=data["bot"], number=index)
             for index, scene in enumerate(data["scenes"])}
    scenes = [by_id[key] for key in selected(parser, "--scenes", args.scenes, by_id)]
    systems = selected(parser, "--systems", args.systems, SYSTEMS)
    try:
        workers = {system: scene_workers(system, args.parallel) for system in systems}
    except ValueError as exc:
        parser.error(str(exc))
    failed = False
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        with (args.out / "proxy.jsonl").open("w", encoding="utf-8") as log:
            proxy = Proxy.from_env(args.cap, log)
            with proxy.start() as (local, _):
                for number in range(1, args.runs + 1):
                    for system in systems:
                        started = monotonic()
                        with ThreadPoolExecutor(max_workers=workers[system]) as pool:
                            jobs = [pool.submit(run_one, system, number, scene, proxy, local) for scene in scenes]
                            batch = [job.result() for job in jobs]
                        if proxy.stopped.is_set():
                            for row in batch:
                                row["error"] = ROUTE_CHANGED
                            save(args.out, batch)
                            parser.exit(1, ROUTE_CHANGED + "\n")
                        save(args.out, batch)
                        errors = sum(row["error"] is not None for row in batch)
                        failed |= bool(errors)
                        print(f"{system} run {number}: {len(batch)} scenes, "
                              f"{errors} errors, "
                              f"{monotonic() - started:.1f}s", flush=True)
            if proxy.gateway_mode:
                print(f"tokens: {proxy.spent['prompt_tokens']} in, {proxy.spent['completion_tokens']} out; "
                      f"rewrites: {dict(proxy.rewrites)}",
                      flush=True)
    except (ValueError, OSError):
        parser.exit(1, "Could not configure the benchmark proxy or write results.\n")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
