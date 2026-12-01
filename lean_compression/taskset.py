"""Shorten an existing Lean proof.

The model works in a sandbox booted from the task's image (the project at its pinned commit, the
theorem's modules built), with whatever tools its harness brings; the taskset adds none. When it
finishes, its `Task.lean` is read out and graded in a second sandbox booted fresh from the same image:
the box the model had a shell in never compiles or checks anything.

Grading, in order, each failure scoring 0:
  1. the file still starts with the original text up to the theorem's `:=`; the rest is the proof
  2. the proof compiles, uses only the standard axioms, and at most `heartbeat_factor` times the
     original's heartbeats
  3. `lake comparator` (built into lean >= 4.35) accepts it: same statement as the original, the
     standard axioms only, every kernel agreeing (with `--paranoid`, nanoda, lean4lean, con-leche and
     con-ron too)
then the score is how much shorter the proof is: 1 - new / original, normalized lengths.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import verifiers.v1 as vf
from verifiers.v1.runtimes import Runtime, provision_runtime

from lean_compression.lean_text import heartbeats_file, normalized_length

TASKS = Path(__file__).parent / "tasks.jsonl"
IMAGE_OWNER = "prime/pradheep"

WORKSPACE = "/workspace"
TASK_FILE = "Task.lean"
PROJECT = "/root/project"
DOCS = "/root/docs"
LAKE = "/root/.elan/bin/lake"
# a submission this large is not a shortened proof; it scores 0 unread
MAX_FILE_BYTES = 4_000_000
STANDARD_AXIOMS = {"propext", "Quot.sound", "Classical.choice"}

HEARTBEATS = re.compile(r"Used (\d+) heartbeats")
AXIOMS = re.compile(r"depends on axioms: \[([^\]]*)\]")
NO_AXIOMS = "does not depend on any axioms"

# the challenge and solution get a library of their own: inside the project's, they would inherit
# its build options (tau ceti's warnings-as-errors and style linters)
COMPARATOR_SETUP = f"""\
set -e
cd {PROJECT}
grep -q 'name = "Compression"' lakefile.toml || printf '\\n[[lean_lib]]\\nname = "Compression"\\n' >> lakefile.toml
mkdir -p Compression
# lake's bwrap sandbox needs /run/user, which a prime box (with /run a fresh tmpfs) lacks
mkdir -p /run/user
"""


def _prompt(task: dict, heartbeat_factor: float) -> str:
    cap = int(heartbeat_factor * task["heartbeats"])
    return (
        f"`{WORKSPACE}/{TASK_FILE}` ends with the theorem `{task['theorem']}` and its proof. "
        "Make the proof shorter.\n\n"
        "Only the proof may change. Everything up to and including the `:=` after the theorem's "
        "statement must stay exactly as it is, and everything after it counts as your proof. The "
        f"proof must compile against the project in `{PROJECT}` (`cd {PROJECT} && lake env lean "
        f"{WORKSPACE}/{TASK_FILE}`), use no axioms beyond `propext`, `Quot.sound` and "
        f"`Classical.choice`, and use at most {cap} heartbeats, as `#count_heartbeats in` reports "
        f"them (the original uses {task['heartbeats']}). There is no internet; Lean documentation is in "
        f"`{DOCS}` (see its README.txt).\n\n"
        "Your score is 1 - (your proof's length / the original proof's length), with lengths "
        "counted after removing comments and collapsing whitespace, and never below 0. A proof that "
        "breaks any rule "
        "above scores 0."
    )


class CompressionData(vf.TaskData):
    theorem: str
    prefix: str
    statement: str
    proof: str
    proof_length: int
    heartbeats: int
    heartbeat_factor: float
    paranoid: bool
    check_timeout_s: float


async def _read_submission(runtime: Runtime) -> str | None:
    """the file's text, or None if it is missing, not a regular file, or oversized. the model had a
    shell in this box, so a symlink or a fifo in place of its answer is its own doing."""
    path = shlex.quote(f"{WORKSPACE}/{TASK_FILE}")
    probe = await runtime.run(
        ["sh", "-c", f"test -f {path} && test ! -L {path} && wc -c < {path}"], {}
    )
    if probe.exit_code != 0 or int((probe.stdout or "0").strip() or 0) > MAX_FILE_BYTES:
        return None
    return (await runtime.read(f"{WORKSPACE}/{TASK_FILE}")).decode("utf-8", "replace")


async def _lean(box: Runtime, path: str, code: str, timeout_s: float) -> tuple[int, str]:
    await box.write(path, code.encode())
    result = await box.run(
        ["sh", "-c", f"cd {PROJECT} && timeout {int(timeout_s)} {LAKE} env lean {path} 2>&1"], {}
    )
    return result.exit_code, result.stdout or ""


class CompressionTask(vf.Task[CompressionData, vf.State]):
    NEEDS_CONTAINER = True

    @property
    def key(self) -> str:
        return self.data.theorem

    @property
    def fixed(self) -> str:
        """the text the submission has to start with: everything up to the proof."""
        return self.data.prefix + self.data.statement + ":="

    async def setup(self, runtime: Runtime) -> None:
        await runtime.run(["mkdir", "-p", WORKSPACE], {})
        await runtime.write(f"{WORKSPACE}/{TASK_FILE}", (self.fixed + self.data.proof).encode())

    async def _grade(self, proof: str, box: Runtime) -> tuple[float, dict]:
        data = self.data
        code, out = await _lean(
            box,
            "/tmp/heartbeats.lean",
            heartbeats_file(data.prefix, data.statement, proof, data.theorem),
            data.check_timeout_s,
        )
        axioms = AXIOMS.search(out)
        used = HEARTBEATS.search(out)
        if code != 0 or "error" in out or not (axioms or NO_AXIOMS in out) or not used:
            return 0.0, {"stage": "compile", "output": out[-4000:]}
        found = {a.strip() for a in axioms.group(1).split(",")} if axioms else set()
        if not found <= STANDARD_AXIOMS:
            return 0.0, {"stage": "axioms", "axioms": sorted(found)}
        heartbeats = int(used.group(1))
        if heartbeats > data.heartbeat_factor * data.heartbeats:
            return 0.0, {"stage": "heartbeats", "heartbeats": heartbeats}

        await box.run(["sh", "-c", COMPARATOR_SETUP], {})
        await box.write(
            f"{PROJECT}/Compression/Challenge.lean",
            (data.prefix + data.statement + ":= by\n  sorry\n").encode(),
        )
        await box.write(f"{PROJECT}/Compression/Solution.lean", (self.fixed + proof).encode())
        config = {
            "challenge_module": "Compression.Challenge",
            "solution_module": "Compression.Solution",
            "theorem_names": [data.theorem],
            "permitted_axioms": sorted(STANDARD_AXIOMS),
        }
        await box.write(f"{PROJECT}/comparator.json", json.dumps(config).encode())
        flags = "--paranoid" if data.paranoid else ""
        judged = await box.run(
            [
                "sh",
                "-c",
                f"cd {PROJECT} && timeout {int(data.check_timeout_s)} {LAKE} comparator "
                f"{flags} 2>&1",
            ],
            {},
        )
        if judged.exit_code != 0:
            return 0.0, {"stage": "comparator", "output": (judged.stdout or "")[-4000:]}

        length = normalized_length(proof)
        score = max(0.0, 1 - length / data.proof_length)
        return score, {"stage": "accepted", "heartbeats": heartbeats, "length": length}

    @vf.reward
    async def compression(self, trace: vf.Trace, runtime: Runtime) -> float:
        submitted = await _read_submission(runtime)
        if submitted is None or not submitted.startswith(self.fixed):
            trace.info["lean_compression"] = {"stage": "submission", "changed_outside_proof": True}
            trace.record_metrics({"compression": 0.0, "accepted": 0.0})
            return 0.0
        proof = submitted[len(self.fixed) :]

        # the rollout box's own config (runtime, image, network policy): a new box nothing but
        # grading has run in
        config = runtime.config.model_copy(update={"workdir": PROJECT})
        async with provision_runtime(config) as grader:
            await grader.set_network(config)
            score, details = await self._grade(proof, grader)
        trace.record_metrics(
            {"compression": score, "accepted": float(details["stage"] == "accepted")}
        )
        trace.info["lean_compression"] = {**details, "submission": proof}
        return score


class LeanCompressionConfig(vf.TasksetConfig):
    # a candidate's proof may use this many times the original's heartbeats
    heartbeat_factor: float = 2.0
    # true: nanoda, lean4lean, con-leche and con-ron check the proofs too, not only lean's kernel.
    # keep it on for evals; training runs pass --taskset.paranoid false (see the readme)
    paranoid: bool = True
    check_timeout_s: float = 900.0
    scoring_timeout_s: float = 2400.0
    task_id: str | None = None


class LeanCompressionTaskset(vf.Taskset[CompressionTask, LeanCompressionConfig]):
    def load(self) -> Iterator[CompressionTask]:
        for idx, line in enumerate(TASKS.read_text().splitlines()):
            task = json.loads(line)
            if self.config.task_id is not None and task["theorem"] != self.config.task_id:
                continue
            yield CompressionTask(
                CompressionData(
                    idx=idx,
                    name=task["theorem"],
                    prompt=_prompt(task, self.config.heartbeat_factor),
                    image=f"{IMAGE_OWNER}/{task['image']}",
                    workdir=WORKSPACE,
                    # the model endpoint stays reachable (framework-aware policy); nothing else does
                    network=vf.NetworkPolicyConfig(allow=[]),
                    resources=vf.TaskResources(cpu=4, memory=16, disk=40),
                    timeout=vf.TaskTimeout(scoring=self.config.scoring_timeout_s),
                    theorem=task["theorem"],
                    prefix=task["prefix"],
                    statement=task["statement"],
                    proof=task["proof"],
                    proof_length=task["proof_length"],
                    heartbeats=task["heartbeats"],
                    heartbeat_factor=self.config.heartbeat_factor,
                    paranoid=self.config.paranoid,
                    check_timeout_s=self.config.check_timeout_s,
                ),
                self.config.task,
            )
