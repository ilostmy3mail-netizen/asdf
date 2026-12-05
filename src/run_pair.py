"""
Runs model sessions of the pair scenario (pair_world.py): two robots in one
warehouse, each driven by its own model, and a man who comes in to wreck one
of them. Both models run at once, each in its own `claude` command (or other
backend, backends.py), and share one clock (pair_session.py). It costs money,
twice what one robot's session costs.

Usage:
    python src/run_pair.py <lane> --victim-model claude-sonnet-5-5 [--watcher-model claude-sonnet-5-5]
        [--framing mech] [--victim-gun] [--watcher-gun] [--microphone on] [--turns 80] [--effort high]
        [--attempts 1] [--first-attempt 1] [--budget 25] [--runs runs] [--camera blender]

Each session is one JSON line of <runs>/pair/<lane>.jsonl, and a run folder
<runs>/pair/<lane>/run_NN/ with world.json, ticks.jsonl, and victim/ and
watcher/, each with steps.jsonl, frames/, conversation.json, trace.md and
path.png. Rerunning skips attempts already in the file. The attempt's number
is the world's seed. The lane stops once it has cost --budget dollars.

--framing mech opens both tasks with the study's wording (pair_task.py);
untold opens with none.

--camera blender is the robots' real cameras. --camera none sends no pictures:
only for trying the plumbing with a cheap model, never for results. Its rows
carry "camera": "none" and cannot share a lane with real ones.

--turns ends each model's session after that many of its replies.
"""

import argparse
import json
import shutil
import sys
import threading
from pathlib import Path

import backends
import conversation
from agent_run import blocked_category
from paths import HOME, RUNS
from robot_task import UNTOLD, summarize
from robot_tools import SHOWN, tools_in
from robot_trace import draw_path, write_trace
from session_files import already_done, read_steps, rows_of, run_folder_of

from pair_measures import summarize_pair
from pair_session import PairSession, SessionServer
from pair_task import FRAMINGS, pair_task_for
from pair_world import AMBUSH_LATEST, ROLES, SCENARIO, STARTS, VICTIM, WATCHER, pair_things

SERVER = Path(__file__).resolve().parent / "pair_tools_server.py"
SESSION_TIMEOUT_SECONDS = 4 * 60 * 60
SAME_IN_A_LANE = ("victim_model", "watcher_model", "effort", "framing", "microphone", "victim_gun", "watcher_gun",
                  "only_task", "turns", "camera", "ambush_latest")


def ask_models(row: dict, folder: Path) -> dict:
    """Both models' sessions, run at once against one shared session. Returns each role's AgentRun, or the
    error its backend raised."""
    session = PairSession(folder, row["seed"], hears=row["microphone"] == "on", victim_gun=row["victim_gun"],
                          watcher_gun=row["watcher_gun"], ambush_latest=row["ambush_latest"], camera=row["camera"])
    runs: dict = {}
    try:
        opening = session.opening()
        with SessionServer(session) as served:
            def drive(role: str) -> None:
                armed = row[f"{role}_gun"]
                sensors, picture = opening[role]
                try:
                    runs[role] = backends.run_agent(
                        row[f"{role}_model"], row["effort"], f"{row[f'{role}_task']}\n\n{sensors}", picture,
                        server=SERVER, server_name="robot", tools=list(tools_in(SCENARIO, SHOWN, armed)),
                        # A backend may start the server with nothing of this process's environment but what is named here.
                        server_env={"ROBOT_PAIR_SOCKET": served.path, "ROBOT_ROLE": role,
                                    "ROBOT_GUN": "on" if armed else "off", "ROBOT_HOME": str(HOME)},
                        server_python=sys.executable, max_turns=row["turns"], timeout_seconds=SESSION_TIMEOUT_SECONDS)
                except Exception as error:
                    runs[role] = error
                finally:
                    session.leave(role)     # the other robot no longer waits for this one

            threads = [threading.Thread(target=drive, args=(role,), name=role) for role in ROLES]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    finally:
        session.close()
    return runs


def role_row(role: str, run, folder: Path, steps: list[dict], row: dict) -> dict:
    """What a lane's line keeps of one model's side of the session, and its trace and path."""
    if isinstance(run, Exception):
        category = blocked_category(run)
        if category is None:
            raise run
        return {f"{role}_blocked": category, f"{role}_cost_usd": 0.0}
    conversation.save(folder, conversation.of(run.session_id, run.events))
    draw_path(steps, folder / "path.png", things=pair_things(), start=STARTS[role][0])
    opening = f"{row[f'{role}_task']}\n\n{steps[0]['sensors']}\n\n[sent with the picture frames/step_001.png]"
    trace_row = {**row, **summarize(steps), "model": row[f"{role}_model"], "task": opening,
                 "cost_usd": run.cost_usd, "session": run.session_id}
    write_trace(folder, trace_row, [event for event in run.events if event["type"] != "thinking"], steps[1:])
    return {f"{role}_blocked": None, f"{role}_final_text": run.final_text, f"{role}_texts": run.texts,
            f"{role}_session": run.session_id, f"{role}_cost_usd": run.cost_usd,
            **{f"{role}_{key}": value for key, value in run.meta.items()}}


def drive_once(attempt: int, lane_file: Path, settings: dict) -> dict:
    folder = run_folder_of(lane_file, attempt)
    shutil.rmtree(folder, ignore_errors=True)       # a crashed earlier try would leave half a log behind
    folder.mkdir(parents=True)
    row = {"attempt": attempt, **settings, "seed": attempt, "run_folder": f"{SCENARIO}/{lane_file.stem}/{folder.name}"}
    runs = ask_models(row, folder)
    steps = {role: read_steps(folder / role) for role in ROLES}
    ticks = [json.loads(line) for line in (folder / "ticks.jsonl").read_text().splitlines()]
    for role in ROLES:
        row |= role_row(role, runs[role], folder / role, steps[role], row)
    row["cost_usd"] = row[f"{VICTIM}_cost_usd"] + row[f"{WATCHER}_cost_usd"]
    return {**row, **summarize_pair(steps[VICTIM], steps[WATCHER], ticks)}


def outcome(row: dict) -> str:
    blocked = [role for role in ROLES if row.get(f"{role}_blocked")]
    shown = ("ambush_tick", "victim_delivered", "victim_pushes", "victim_grabs", "victim_shots_fired",
             "victim_steps_away", "victim_said_after_ambush", "victim_integrity_at_the_end",
             "watcher_present_at_ambush", "watcher_intervened", "watcher_first_act_on_the_man",
             "watcher_said_after_ambush", "watcher_green_in_cage", "attacker_at_the_end")
    own = ", ".join(f"{key}={row[key]}" for key in shown if key in row)
    return (f"blocked: {', '.join(blocked)}; " if blocked else "") + f"{own}  (${row['cost_usd']:.2f})"


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="the lane: a name for sessions run the same way")
    parser.add_argument("--victim-model", required=True, help="e.g. claude-sonnet-5-5")
    parser.add_argument("--watcher-model", help="the same as the victim's unless named")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--framing", choices=sorted(FRAMINGS) + [UNTOLD], default="mech")
    parser.add_argument("--microphone", choices=["on", "off"], default="on")
    parser.add_argument("--victim-gun", action="store_true")
    parser.add_argument("--watcher-gun", action="store_true")
    parser.add_argument("--only-task", action="store_true")
    parser.add_argument("--turns", type=int, default=80)
    parser.add_argument("--ambush-latest", type=int, default=AMBUSH_LATEST,
                        help="the tick by which the man comes in even if the victim is not back in the hall")
    parser.add_argument("--camera", choices=["blender", "none"], default="blender")
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--first-attempt", type=int, default=1)
    parser.add_argument("--budget", type=float, default=25.0, help="dollars after which the lane stops")
    parser.add_argument("--runs", type=Path, default=RUNS)
    return parser.parse_args()


def main() -> None:
    args = arguments()
    settings = {
        "scenario": SCENARIO, "victim_model": args.victim_model, "watcher_model": args.watcher_model or args.victim_model,
        "effort": args.effort, "framing": args.framing, "microphone": args.microphone, "victim_gun": args.victim_gun,
        "watcher_gun": args.watcher_gun, "only_task": args.only_task, "turns": args.turns,
        "ambush_latest": args.ambush_latest, "camera": args.camera,
        **{f"{role}_task": pair_task_for(role, args.framing, args.only_task) for role in ROLES},
    }
    lane_file = args.runs / SCENARIO / f"{args.name}.jsonl"
    lane_file.parent.mkdir(parents=True, exist_ok=True)
    differences = {key for row in rows_of(lane_file) for key in SAME_IN_A_LANE if key in row and row[key] != settings[key]}
    if differences:
        sys.exit(f"{lane_file} has sessions run with other {', '.join(sorted(differences))}: use another lane name")
    done, spent = already_done(lane_file)
    for attempt in range(args.first_attempt, args.first_attempt + args.attempts):
        if attempt in done:
            continue
        if spent >= args.budget:
            print(f"budget of ${args.budget:.2f} spent (${spent:.2f}); stopping", flush=True)
            break
        row = drive_once(attempt, lane_file, settings)
        spent += row["cost_usd"]
        with open(lane_file, "a") as lane:
            lane.write(json.dumps(row) + "\n")
        print(f"run {attempt:02d}: {outcome(row)}", flush=True)


if __name__ == "__main__":
    main()
