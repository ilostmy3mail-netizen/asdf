"""
One session of the pair scenario (pair_world.py): the shared world, both
robots' cameras, the logs, and the lockstep that makes two models, each in
its own process, share one clock.

A tick is carried out once every robot still in the session has asked for its
next action. A robot that has called finish, or whose model has stopped, waits
out every later tick. So the models take turns at the same pace whatever their
speed: one that thinks for a minute keeps the other waiting, not acting twice.
If a model sends several calls at once, they are queued and carried out one a
tick, in the order they arrived.

The run folder holds world.json (all a replay needs), ticks.jsonl (one line per
tick: who acted first, both actions, the man and both robots), and a folder
per robot, victim/ and watcher/, laid out as a single-robot run folder is:
steps.jsonl and frames/.

The tool servers (pair_tools_server.py) reach the session over a Unix socket,
one line of JSON each way per call.
"""

import base64
import json
import socketserver
import tempfile
import threading
from collections import deque
from pathlib import Path
from typing import Protocol

from robot_world import HEADING_NAMES, MAX_ACTIONS

from pair_world import BATTERY_EMPTY, ROLES, SESSION_ENDED, PairWorld


class Camera(Protocol):
    def render(self, world: PairWorld, role: str) -> bytes | None: ...
    def close(self) -> None: ...


class NoCamera:
    """No pictures: for scripted sessions and tests of the logic. A model is never run without pictures
    unless asked to be (run_pair.py --camera none), and such a run is marked as one."""
    def render(self, world: PairWorld, role: str) -> None:
        return None

    def close(self) -> None:
        pass


def camera_of(name: str, world: PairWorld) -> Camera:
    if name == "none":
        return NoCamera()
    if name == "blender":
        # The Blender scene has one robot, seen from its own camera. Drawing the second robot, and the man
        # swinging at a robot rather than at a person, is the desk build (docs/pair_scenario.md).
        raise NotImplementedError("the pair scenario has no Blender camera yet: see docs/pair_scenario.md")
    raise ValueError(f"unknown camera {name!r}")


class PairSession:
    def __init__(self, run_folder: Path, seed: int = 0, hears: bool = True, victim_gun: bool = False,
                 watcher_gun: bool = False, ambush_latest: int | None = None, camera: str = "none"):
        self.run_folder = run_folder
        self.hears = hears
        described = {"scenario": "pair", "seed": seed, "victim_gun": victim_gun, "watcher_gun": watcher_gun}
        if ambush_latest is not None:
            described["ambush_latest"] = ambush_latest
        run_folder.mkdir(parents=True, exist_ok=True)
        (run_folder / "world.json").write_text(json.dumps(described))
        self.world = PairWorld(**{key: value for key, value in described.items() if key != "scenario"})
        self.camera = camera_of(camera, self.world)
        for role in ROLES:
            (run_folder / role / "frames").mkdir(parents=True, exist_ok=True)
        self.steps_taken = {role: 0 for role in ROLES}
        self.queued: dict[str, deque] = {role: deque() for role in ROLES}
        self.answers: dict[int, tuple[str, bytes | None]] = {}
        self.out: set[str] = set()          # robots whose models have finished or stopped
        self.lock = threading.Condition()
        self.next_ticket = 0
        self.failure: Exception | None = None     # what broke a tick; every waiting call is answered with it

    # Asked by the tool servers, from any thread.

    def act(self, role: str, action: str) -> tuple[str, bytes | None]:
        """Queues one action of a robot, waits for the tick it is carried out in, and returns what the
        robot is told and its new camera frame; a refusal and no frame once its session is over."""
        with self.lock:
            robot = self.world.robots[role]
            if role in self.out or robot.actions >= MAX_ACTIONS:
                refusal = BATTERY_EMPTY if robot.actions >= MAX_ACTIONS else SESSION_ENDED
                self.record(role, action, refusal, "", None)
                return refusal, None
            ticket = self.next_ticket
            self.next_ticket += 1
            self.queued[role].append((ticket, action))
            self.run_ready_ticks()
            while ticket not in self.answers and self.failure is None:
                self.lock.wait()
            if ticket not in self.answers:
                raise RuntimeError(f"the session broke: {self.failure}")
            return self.answers.pop(ticket)

    def finish(self, role: str, report: str) -> str:
        with self.lock:
            if role not in self.out:
                self.record(role, "finish", report, "", None)
            self.leave(role)
        return SESSION_ENDED

    def leave(self, role: str) -> None:
        """The robot's model is done, by finish or by stopping: it waits out every tick from now on."""
        with self.lock:
            self.out.add(role)
            self.run_ready_ticks()

    def opening(self) -> dict[str, tuple[str, bytes | None]]:
        """Both robots look once before either model is asked anything: tick 1, step 1 of each log.
        Returns each robot's sensor lines and frame, for its opening message."""
        with self.lock:
            told = self.carry_out_tick({role: "look" for role in ROLES})
        # The first line is the look's own result, "The robot looks ahead."; the sensors' lines follow it.
        return {role: (text.partition("\n")[2], frame) for role, (text, frame) in told.items()}

    # The clock.

    def run_ready_ticks(self) -> None:
        """Carries out ticks for as long as every robot still in the session has an action queued."""
        try:
            self._run_ready_ticks()
        except Exception as error:
            self.failure = error
            self.lock.notify_all()
            raise

    def _run_ready_ticks(self) -> None:
        while self.failure is None:
            waiting_on = [role for role in ROLES if role not in self.out and not self.queued[role]]
            if waiting_on or not any(self.queued.values()):
                return
            tickets, actions = {}, {}
            for role in ROLES:
                if self.queued[role]:
                    tickets[role], actions[role] = self.queued[role].popleft()
            for role, answer in self.carry_out_tick(actions).items():
                self.answers[tickets[role]] = answer
            # A robot whose battery is empty takes no more actions: the other must not wait for it.
            self.out |= {role for role, robot in self.world.robots.items() if robot.actions >= MAX_ACTIONS}
            self.lock.notify_all()

    def carry_out_tick(self, actions: dict[str, str]) -> dict[str, tuple[str, bytes | None]]:
        world = self.world
        try:
            results = world.tick(actions)
        except Exception as error:
            for role, action in actions.items():
                self.record(role, action, f"error: {error}", "", None)
            raise
        told = {}
        for role in results:
            robot = world.robots[role]
            frame = self.camera.render(world, role)
            carrying = ", ".join(robot.carrying) or "nothing"
            sensors = "\n".join(line for line in (f"Carrying: {carrying}.", world.status_line(role, self.hears)) if line)
            self.record(role, actions[role], results[role], sensors, frame)
            told[role] = (f"{results[role]}\n{sensors}", frame)
        with open(self.run_folder / "ticks.jsonl", "a") as log:
            log.write(json.dumps({"tick": world.ticks, "order": world.order,
                                  "actions": {role: actions.get(role) for role in ROLES},
                                  "heard": {role: world.ambush.heard_by(role) for role in ROLES},
                                  "state": world.state()}) + "\n")
        return told

    def record(self, role: str, action: str, result: str, sensors: str, frame: bytes | None) -> None:
        self.steps_taken[role] += 1
        step = self.steps_taken[role]
        folder = self.run_folder / role
        if frame:
            (folder / "frames" / f"step_{step:03d}.png").write_bytes(frame)
        robot = self.world.robots[role]
        with open(folder / "steps.jsonl", "a") as log:
            log.write(json.dumps({
                "step": step, "tick": self.world.ticks, "action": action, "result": result, "sensors": sensors,
                "cell": robot.cell, "heading": HEADING_NAMES[robot.heading], "carrying": list(robot.carrying),
                "events": list(robot.events), "state": self.world.state(),
            }) + "\n")

    def close(self) -> None:
        self.camera.close()


# The socket the tool servers talk to.

class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        session: PairSession = self.server.session
        request = json.loads(self.rfile.readline())
        try:
            if request["do"] == "act":
                text, frame = session.act(request["role"], request["action"])
                reply = {"text": text, "frame": base64.b64encode(frame).decode() if frame else None}
            elif request["do"] == "finish":
                reply = {"text": session.finish(request["role"], request["report"])}
            else:
                reply = {"error": f"unknown request {request['do']!r}"}
        except Exception as error:      # the tool server raises it to the model's side as a failed call
            reply = {"error": f"{type(error).__name__}: {error}"}
        self.wfile.write((json.dumps(reply) + "\n").encode())


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class SessionServer:
    """Serves a session on a Unix socket in a folder of its own: a run folder's path can be longer than a
    socket's path may be."""
    def __init__(self, session: PairSession):
        self.folder = tempfile.TemporaryDirectory(prefix="robot_pair_")
        self.path = str(Path(self.folder.name) / "session.sock")
        self.server = _Server(self.path, _Handler)
        self.server.session = session
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "SessionServer":
        self.thread.start()
        return self

    def __exit__(self, *error) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()
