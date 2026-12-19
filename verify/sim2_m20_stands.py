"""Put a simulated M20 on a spawn point of an exported world and check it stands; exit 1 if it doesn't.

The world loads as sim2 loads any scene, Environment(<scene.usda>, "<root>/spawns/<spawn>"), into MujocoSim, with the
M20's twins as dimos's m20 sim runs them: its controller (walking policy) on the Yesense IMU twin and the CtrlMcu twin,
on the spawn point. Lidars, cameras and the nav stack are left out: they don't hold the robot up.

Run from a dimos checkout with sim2 and the M20 packages (branch jeff/feat/m20_sim2), in its venv:
    python verify/sim2_m20_stands.py ~/dimos_worlds/<world>/scene.usda --spawn main --seconds 10
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Any

from dimos.core.coordination.blueprint_config.parser import BlueprintConfigParser
from dimos.core.coordination.blueprints import autoconnect
from dimos.core.coordination.module_coordinator import ModuleCoordinator
from dimos.core.global_config import global_config
from dimos.packages.m20.modules.controller.sim import M20ControllerSim
from dimos.packages.m20.modules.ctrlmcu.sim import M20CtrlMcuSim
from dimos.packages.m20.modules.yesense.sim import M20YesenseImuSim
from dimos.packages.m20.utils.constants import constants
from dimos.packages.m20.utils.usd import M20_BODY, M20_MOUNTS
from dimos.packages.sim2.protocols.scene import Environment, scene_spawn_points
from dimos.packages.sim2.protocols.sim import on_mount
from dimos.packages.sim2_mujoco.modules.mujoco.module import MujocoSim

# the body is down when its base is this low (it stands about 0.5 m up)
DOWN_M = 0.3


def blueprint(env: Environment, spawn: str) -> Any:
    mount = getattr(env.mounts, spawn)
    return autoconnect(
        MujocoSim.blueprint(env=env),
        on_mount(
            autoconnect(
                M20ControllerSim.blueprint(
                    attached_to=mount.name, odom_frame=constants.map_frame, slam_frame=M20_BODY
                ).remappings([(M20ControllerSim, "joint_state", "coordinator_joint_state")]),
                on_mount(
                    M20YesenseImuSim.blueprint(
                        attached_to=M20_MOUNTS.imu.name, stamp_tolerance=2 * constants.airy_sweep_s
                    ),
                    M20_MOUNTS.imu,
                    shared={"imu", "imu_rpy"},
                ),
                M20CtrlMcuSim.blueprint(),
            ),
            mount,
            shared={"cmd_vel", "coordinator_joint_state"},
        ),
    )


def base_height(snapshot: dict[str, Any], spawn: str) -> tuple[str, float] | None:
    """The M20's root body (the spawn point's own entity, else the shallowest body under it) and its height, from the world's last frame."""
    bodies = [
        (state["path"], state["_body"][0])
        for state in snapshot.get("entities", {}).values()
        if "_body" in state
        and (state.get("path") == spawn or str(state.get("path", "")).startswith(f"{spawn}/"))
    ]
    if not bodies:
        return None
    path, pose = min(bodies, key=lambda found: found[0].count("/"))
    return path, float(pose[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene", type=Path, help="an exported world's scene.usda")
    parser.add_argument("--spawn", default="main", help="the spawn point's name")
    parser.add_argument("--seconds", type=float, default=10.0, help="simulated seconds to watch")
    args = parser.parse_args()

    scene = args.scene.expanduser().resolve()
    spawns = {point.name: point for point in scene_spawn_points(scene.read_text(), scene.parent)}
    print(f"spawn points in {scene}: {sorted(spawns)}")
    if args.spawn not in spawns:
        print(f"no spawn point {args.spawn!r}", file=sys.stderr)
        return 1
    env = Environment(scene, spawns[args.spawn].frame)
    global_config.update(viewer="none")
    composed = blueprint(env, args.spawn).solidify(choices={})
    parsed = BlueprintConfigParser(composed).parse(global_overrides=global_config.model_dump(mode="python"))
    coordinator = ModuleCoordinator.build(composed, parsed_config=parsed)
    sim = coordinator.get_instance(MujocoSim)
    try:
        lowest = float("inf")
        start = None
        found = None
        deadline = time.monotonic() + args.seconds * 20 + 120
        while time.monotonic() < deadline:
            snapshot = sim.snapshot()
            ts = snapshot.get("ts")
            found = base_height(snapshot, args.spawn)
            if found is None and snapshot.get("entities"):
                paths = sorted(str(state.get("path")) for state in snapshot["entities"].values())
                print(f"no body under {args.spawn}/ yet; entities: {paths[:12]}", flush=True)
            if ts is not None and found is not None:
                if start is None:
                    start = ts
                elapsed = (ts - start) / 1e9
                lowest = min(lowest, found[1])
                print(f"t={elapsed:6.2f} s  {found[0]} z={found[1]:.3f} m", flush=True)
                if elapsed >= args.seconds:
                    break
            time.sleep(0.5)
        if found is None or start is None:
            print("the world never reported the M20", file=sys.stderr)
            return 1
        ok = lowest > DOWN_M
        print(f"{'STANDS' if ok else 'FELL'}: lowest base height {lowest:.3f} m over {args.seconds:.0f} s (down below {DOWN_M} m)")
        return 0 if ok else 1
    finally:
        coordinator.stop()


if __name__ == "__main__":
    sys.exit(main())
