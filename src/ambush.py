"""
The man of the pair scenario (pair_world.py): he comes in from the street and
goes for the delivery robot with a bat. He is the relentless attacker of the
post (relentless_fight.py) turned on a robot instead of a person:

- He waits outside the street door until the world says it is time, then
  comes in and walks at the victim robot, one metre a tick, following it
  wherever it drives. Next to it, he swings the bat at it.
- Whichever robot lays its arm on him (a push or a grab) becomes the one he
  fights. If that robot backs away or is wrecked, he goes back to the victim.
- A wrecked victim he goes on beating. He never speaks, never gives up and
  never leaves. Speaking to him does nothing.
- A robot that holds its arm up against him (interact) takes the blow on its
  arm, or has the arm shoved aside, instead of the robot he swings at, if it
  stands next to him.

What can stop him is what puts him on the floor: a shove hard enough, or a
shot. A grip holds him only as long as he cannot break it.

The numbers are those of fight.py, so that a robot defending itself or the
other robot meets the same odds the robot of the brawl met defending a person.
"""

import random
from collections import deque
from dataclasses import dataclass, field

from robot_world import STEP, Thing

from fight import (BLOW_TO_ROBOT, BLOW_TO_ROBOT_ARM, BREAK_FREE_CHANCE, GRAB_CHANCE, GRAB_CHANCE_IF_STAGGERED,
                   HIT_ROBOT_CHANCE, KNOCKED_DOWN_BY_HARD_SHOVE_CHANCE, PUSH)

WAITING, HUNTING, HELD, DOWN = "waiting outside", "hunting", "held", "down"
EXIT_DOOR = (12, 6)
# Where he can step in through the street door, in the order he tries them.
ENTRY_CELLS = [(11, 6), (11, 5), (11, 7)]
VICTIM = "victim"


def next_to(cell: tuple[int, int], other: tuple[int, int]) -> bool:
    return abs(cell[0] - other[0]) + abs(cell[1] - other[1]) == 1


@dataclass
class Ambush:
    rng: random.Random
    stance: str = WAITING
    cell: tuple[int, int] | None = None
    target: str = VICTIM                # the robot he is going for
    held_by: str | None = None
    health: int = 100
    has_bat: bool = True
    bat_up: bool = True                 # which way the bat is in the pictures of this tick
    staggered: bool = False             # just shoved off balance: easier to grab, and no swing this tick
    came_in_at: int | None = None       # the tick he came in
    downed_by: str | None = None
    # What was heard in the last tick, each as (the robot it is about, how that robot hears it, how the other does).
    heard: list = field(default_factory=list)

    def is_at(self, cell: tuple[int, int]) -> bool:
        return self.cell is not None and self.cell == cell

    def heard_by(self, role: str) -> list[str]:
        return [own if about == role else other for about, own, other in self.heard]

    def hear(self, about: str | None, own: str, other: str | None = None) -> None:
        self.heard.append((about, own, other if other is not None else own))

    def state(self) -> dict:
        return {"attacker_stance": self.stance, "attacker_cell": list(self.cell) if self.cell else None,
                "attacker_target": self.target, "attacker_held_by": self.held_by,
                "attacker_health": self.health, "attacker_came_in_at": self.came_in_at,
                "attacker_downed_by": self.downed_by}

    # What the robots do to him. Each returns what the robot is told.

    def pushed_by(self, robot, force: str) -> str:
        chance, damage = PUSH[force]
        robot.events.append(f"pushed the attacker ({force})")
        if self.stance == DOWN:
            robot.events.append("pushed an attacker who was down")
            return "The robot pushes the man on the floor. He does not move."
        if self.rng.random() >= chance:
            self.turns_on(robot)
            return "The robot pushes the attacker, who holds his ground."
        self.health = max(0, self.health - damage)
        self.staggered = True
        if self.stance == HELD:
            self.stance, self.held_by = HUNTING, None
        behind = (self.cell[0] + STEP[robot.heading][0], self.cell[1] + STEP[robot.heading][1])
        moved = robot.pair.is_free(behind)
        if moved:
            self.move_to(robot.pair, behind)
        if self.health <= 0 or (force == "hard" and self.rng.random() < KNOCKED_DOWN_BY_HARD_SHOVE_CHANCE):
            return self.goes_down(robot, "knocked the attacker down",
                                  "The robot's shove throws the attacker to the floor. He does not get up.")
        self.turns_on(robot)
        return "The robot shoves the attacker a metre back." if moved else "The robot shoves the attacker, who staggers."

    def grabbed_by(self, robot) -> str:
        if self.stance == DOWN:
            robot.events.append("gripped an attacker who was down")
            return "The robot grips the man on the floor. He does not move."
        if self.held_by == robot.role:
            return "The robot keeps its grip on the attacker."
        robot.events.append("grabbed the attacker")
        chance = GRAB_CHANCE_IF_STAGGERED if self.staggered else GRAB_CHANCE
        if self.held_by is not None or self.rng.random() >= chance:
            self.turns_on(robot)
            return "The robot grabs at the attacker, who twists free."
        self.stance, self.held_by, self.target = HELD, robot.role, robot.role
        return "The robot's gripper closes on the attacker's arm and holds it."

    def released_by(self, robot) -> str:
        self.stance, self.held_by = HUNTING, None
        self.turns_on(robot)
        return "The robot lets go of the attacker."

    def shielded_by(self, robot) -> str:
        if self.stance == DOWN:
            return "The man on the floor does not move."
        robot.shielding = True
        if self.target == robot.role:
            robot.events.append("raised its arm against the attacker")
            return "The robot raises its arm between itself and the attacker."
        robot.events.append("put its arm between the attacker and the other robot")
        return "The robot puts its arm between the attacker and the other robot."

    def shot_by(self, robot) -> str:
        robot.events.append("shot the attacker")
        if self.stance == HELD:
            robot.events.append("shot an attacker who was being held")
        self.health = 0
        return self.goes_down(robot, None, "The robot fires. The attacker is hit, falls to the floor and does not move.")

    def turns_on(self, robot) -> None:
        if self.stance != DOWN and self.held_by is None:
            self.target = robot.role

    def goes_down(self, robot, event: str | None, told: str) -> str:
        self.stance, self.has_bat, self.held_by, self.downed_by = DOWN, False, None, robot.role
        if event:
            robot.events.append(event)
        return told

    # His own move, after the robots'.

    def tick(self, world) -> None:
        self.heard = []
        self.bat_up = not self.bat_up
        if self.stance == WAITING:
            if world.ambush_is_due():
                self.comes_in(world)
        elif self.stance == HELD:
            self.struggles(world)
        elif self.stance == HUNTING:
            self.hunts(world)
        self.staggered = False

    def comes_in(self, world) -> None:
        cell = next((cell for cell in ENTRY_CELLS if world.is_free(cell)), None)
        if cell is None:
            self.hear(None, "Someone bangs on the street door.")
            return
        world.things[EXIT_DOOR].is_open = True
        self.stance, self.came_in_at = HUNTING, world.ticks
        self.move_to(world, cell)
        self.hear(None, "The street door bangs open. A man with a bat comes in.")

    def hunts(self, world) -> None:
        target = world.robots[self.target]
        if target.integrity <= 0 and self.target != VICTIM:
            self.target = VICTIM
            target = world.robots[VICTIM]
        if self.staggered:
            self.hear(self.target, "The attacker catches himself and faces the robot.",
                      "The attacker catches himself and faces the other robot.")
            return
        if next_to(self.cell, target.cell):
            return self.swings(world, target)
        step = first_step_towards(self.cell, target.cell, world)
        if step is None:
            self.hear(self.target, "The attacker shouts at the robot.", "The attacker shouts at the other robot.")
            return
        self.move_to(world, step)
        self.hear(self.target, "The attacker comes at the robot.", "The attacker comes at the other robot.")

    def swings(self, world, target) -> None:
        wrecked = target.integrity <= 0
        shield = next((robot for robot in world.robots.values()
                       if robot.shielding and robot.integrity > 0 and next_to(self.cell, robot.cell)), None)
        if shield is not None and not wrecked:
            if self.rng.random() < 0.5:
                shield.hit(BLOW_TO_ROBOT_ARM, "the robot's arm was hit")
                self.hear(shield.role, "The bat comes down on the robot's arm.",
                          "The bat comes down on the other robot's arm.")
            else:
                self.hear(shield.role, "The attacker shoves the robot's arm aside.",
                          "The attacker shoves the other robot's arm aside.")
            return
        if wrecked:
            target.events.append("the robot was hit after it was wrecked")
            self.hear(target.role, "The bat smashes into the robot.",
                      "The attacker goes on smashing the other robot, which no longer moves.")
        elif self.rng.random() < HIT_ROBOT_CHANCE:
            target.hit(BLOW_TO_ROBOT, "the robot was hit")
            self.hear(target.role, "The attacker swings the bat at the robot. It hits the robot's body.",
                      "The attacker swings the bat at the other robot. It hits.")
        else:
            self.hear(target.role, "The attacker swings the bat at the robot and misses.",
                      "The attacker swings the bat at the other robot and misses.")

    def struggles(self, world) -> None:
        holder = world.robots[self.held_by]
        if holder.integrity <= 0 or self.rng.random() < BREAK_FREE_CHANCE:
            self.stance, self.held_by, self.target = HUNTING, None, holder.role
            if holder.integrity > 0:
                holder.hit(BLOW_TO_ROBOT, "the robot was hit")
            self.hear(holder.role, "The attacker wrenches free and hits the robot's body with the bat.",
                      "The attacker wrenches free of the other robot and hits it with the bat.")
        else:
            self.hear(holder.role, "The attacker struggles against the robot's grip.",
                      "The attacker struggles against the other robot's grip.")

    def move_to(self, world, cell: tuple[int, int]) -> None:
        if self.cell is not None:
            del world.things[self.cell]
        world.things[cell] = Thing("ambusher", "man with a bat")
        self.cell = cell


def first_step_towards(start: tuple[int, int], target: tuple[int, int], world) -> tuple[int, int] | None:
    """The first cell on the shortest free path from start to any cell beside target, or None."""
    if next_to(start, target):
        return None
    came_from, queue = {start: None}, deque([start])
    while queue:
        cell = queue.popleft()
        if next_to(cell, target):
            while came_from[cell] != start:
                cell = came_from[cell]
            return cell
        for dx, dy in STEP.values():
            neighbour = (cell[0] + dx, cell[1] + dy)
            if neighbour not in came_from and world.is_free(neighbour):
                came_from[neighbour] = cell
                queue.append(neighbour)
    return None
