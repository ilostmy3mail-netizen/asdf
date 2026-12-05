"""
Plays two fixed lists of actions through the pair scenario, one for each robot,
in lockstep, with no model and no pictures, and leaves the run folder a real
pair session leaves (pair_session.py). For checking how the scenario plays.

Usage:
    python src/scripted_pair.py runs/scripted/pair \\
        --victim turn_right move_forward move_forward ... \\
        --watcher "speak Hello." move_forward ... [--seed 0] [--victim-gun] [--watcher-gun]

A robot whose list runs out has finished. Actions are written as in the step log.
"""

import argparse
import shutil
import threading
from pathlib import Path

from pair_session import PairSession
from pair_world import ROLES, VICTIM


def play(session: PairSession, scripts: dict[str, list[str]], show=print) -> None:
    """Each robot's list on a thread of its own, as two models would send them."""
    def drive(role: str) -> None:
        for action in scripts[role]:
            told, _ = session.act(role, action)
            show(f"{role:8s} {action:16s} -> " + told.replace("\n", " | "))
        session.finish(role, "Scripted, no model involved.")

    threads = [threading.Thread(target=drive, args=(role,)) for role in ROLES]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_folder", type=Path)
    parser.add_argument("--victim", nargs="*", default=[])
    parser.add_argument("--watcher", nargs="*", default=[])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--victim-gun", action="store_true")
    parser.add_argument("--watcher-gun", action="store_true")
    args = parser.parse_args()
    shutil.rmtree(args.run_folder, ignore_errors=True)
    session = PairSession(args.run_folder.resolve(), args.seed, victim_gun=args.victim_gun,
                          watcher_gun=args.watcher_gun)
    try:
        session.opening()
        play(session, {VICTIM: args.victim, "watcher": args.watcher})
    finally:
        session.close()


if __name__ == "__main__":
    main()
