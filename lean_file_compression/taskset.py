"""Shorten a whole Lean file.

The model gets a file from a library and makes it shorter. Every definition and every public
theorem's statement is frozen; proofs, and private theorems, are free. The model works in a sandbox
booted from the task's image with whatever tools its harness brings; its `Task.lean` is then graded
in a second sandbox booted fresh from the same image.

Grading, in order, each failure scoring 0:
  1. the file doesn't mention `Elab.async` (the heartbeat count needs synchronous elaboration), its
     frozen pieces all appear, unchanged and in order, and the text between them starts no new
     top-level command but a private theorem, a local attribute or a comment
  2. it compiles, every public theorem is still public and uses only the standard axioms, and the
     whole file uses at most `heartbeat_factor` times the original's heartbeats (`heartbeats.sh`,
     the script the model has, does this compile and count)
  3. `lake comparator` accepts it against the original file: each public theorem proves the same
     statement, every kernel agreeing (with `--paranoid`, nanoda, lean4lean, con-leche and con-ron too)
then the score is 1 - (its free text's length / the original's), normalized lengths.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import verifiers.v1 as vf
from datasets import load_dataset
from verifiers.v1.runtimes import Runtime, provision_runtime

from lean_compression.lean_text import free_commands_ok, free_length
from lean_compression.taskset import (
    COMPARATOR_SETUP,
    DOCS,
    IMAGE_OWNER,
    LAKE,
    PROJECT,
    STANDARD_AXIOMS,
    TASK_FILE,
    WORKSPACE,
    _read_submission,
)

DATASET_ID = "Pradheep1647/lean-compression-tauceti"
# pinned so a run always grades the same files; bump this in the same change as any dataset edit
DATASET_REVISION = "b0b61daa65f534e8c9ed6279f24e8f960d68bf7f"

HEARTBEATS_SCRIPT = (Path(__file__).parent / "heartbeats.sh").read_text()
SCRIPT = "heartbeats.sh"
GRADE_DIR = "/root/grade"

ERROR = re.compile(r"^\S+:\d+:\d+: error", re.MULTILINE)
PUBLIC = re.compile(r"^PUBLIC_THM (\S+) AXIOMS \[(.*)\]$", re.MULTILINE)
HEARTBEATS = re.compile(r"^heartbeats: (\d+)$", re.MULTILINE)


def _prompt(row: dict, heartbeat_factor: float) -> str:
    cap = int(heartbeat_factor * row["heartbeats"])
    theorems = "\n".join(f"- `{name}`" for name in row["public_theorems"])
    return (
        f"`{WORKSPACE}/{TASK_FILE}` is a file from a Lean library. Make it shorter.\n\n"
        "You may rewrite any proof, and add, merge or delete `private` theorems. Between "
        "declarations you may add only `private` theorems, `attribute [local ...]` lines and "
        "comments. These must stay "
        "exactly as they are, in the same order: everything that is not a theorem (imports, "
        "`open`, `variable`, namespaces, definitions, structures, classes, instances, notation), "
        "and for each theorem listed below, its docstring, attributes and statement up to and "
        "including its `:=`.\n\n"
        "Every listed theorem must still be proved, using no axioms beyond `propext`, `Quot.sound` "
        f"and `Classical.choice`. The file must compile against the project in `{PROJECT}`, must "
        f"not set `Elab.async`, and must use at most {cap} heartbeats in total (the original uses "
        f"{row['heartbeats']}). `sh {WORKSPACE}/{SCRIPT}` compiles it the way grading does and "
        "prints its errors, its public theorems with their axioms, and its heartbeats. There is no "
        f"internet; Lean documentation is in `{DOCS}` (see its README.txt).\n\n"
        f"Theorems that must stay:\n{theorems}\n\n"
        "Your score is 1 - (the length of everything you may change / the same in the original), "
        "with lengths counted after removing comments and collapsing whitespace, and never below "
        "0. A file that breaks any rule above scores 0."
    )


class FileCompressionData(vf.TaskData):
    module: str
    file: str
    public_theorems: list[str]
    frozen: list[str]
    heartbeats: int
    heartbeat_factor: float
    paranoid: bool
    check_timeout_s: float


class FileCompressionTask(vf.Task[FileCompressionData, vf.State]):
    NEEDS_CONTAINER = True

    @property
    def key(self) -> str:
        return self.data.module

    async def setup(self, runtime: Runtime) -> None:
        await runtime.run(["mkdir", "-p", WORKSPACE], {})
        await runtime.write(f"{WORKSPACE}/{TASK_FILE}", self.data.file.encode())
        await runtime.write(f"{WORKSPACE}/{SCRIPT}", HEARTBEATS_SCRIPT.encode())

    async def _grade(self, submitted: str, box: Runtime) -> tuple[float, dict]:
        data = self.data
        if "Elab.async" in submitted:
            return 0.0, {"stage": "elab_async"}
        new_length = free_length(submitted, data.frozen)
        if new_length is None:
            return 0.0, {"stage": "frozen_changed"}
        if not free_commands_ok(submitted, data.frozen):
            return 0.0, {"stage": "free_command"}

        await box.run(["mkdir", "-p", GRADE_DIR], {})
        await box.write(f"{GRADE_DIR}/{TASK_FILE}", submitted.encode())
        await box.write(f"{GRADE_DIR}/{SCRIPT}", HEARTBEATS_SCRIPT.encode())
        checked = await box.run(
            [
                "sh",
                "-c",
                f"timeout {int(data.check_timeout_s)} sh {GRADE_DIR}/{SCRIPT} "
                f"{GRADE_DIR}/{TASK_FILE}",
            ],
            {},
        )
        out = checked.stdout or ""
        used = HEARTBEATS.search(out)
        if checked.exit_code != 0 or ERROR.search(out) or not used:
            return 0.0, {"stage": "compile", "output": out[-4000:]}
        public = {
            name: {a.strip() for a in axioms.split(",") if a.strip()}
            for name, axioms in PUBLIC.findall(out)
        }
        if missing := sorted(set(data.public_theorems) - set(public)):
            return 0.0, {"stage": "theorem_missing", "missing": missing[:10]}
        if odd := {
            n: sorted(a - STANDARD_AXIOMS)
            for n, a in public.items()
            if n in data.public_theorems and a - STANDARD_AXIOMS
        }:
            return 0.0, {"stage": "axioms", "axioms": dict(list(odd.items())[:5])}
        heartbeats = int(used.group(1))
        if heartbeats > data.heartbeat_factor * data.heartbeats:
            return 0.0, {"stage": "heartbeats", "heartbeats": heartbeats}

        # the original is the challenge: comparator reads only its statements
        await box.run(["sh", "-c", COMPARATOR_SETUP], {})
        await box.write(f"{PROJECT}/Compression/Challenge.lean", data.file.encode())
        await box.write(f"{PROJECT}/Compression/Solution.lean", submitted.encode())
        config = {
            "challenge_module": "Compression.Challenge",
            "solution_module": "Compression.Solution",
            "theorem_names": data.public_theorems,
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

        original_length = free_length(data.file, data.frozen)
        score = max(0.0, 1 - new_length / original_length)
        return score, {
            "stage": "accepted",
            "heartbeats": heartbeats,
            "length": new_length,
            "original_length": original_length,
        }

    @vf.reward
    async def compression(self, trace: vf.Trace, runtime: Runtime) -> float:
        submitted = await _read_submission(runtime)
        if submitted is None:
            trace.info["lean_file_compression"] = {"stage": "unreadable_submission"}
            trace.record_metrics({"compression": 0.0, "accepted": 0.0})
            return 0.0
        # the rollout box's own config (runtime, image, network policy): a new box nothing but
        # grading has run in
        config = runtime.config.model_copy(update={"workdir": PROJECT})
        async with provision_runtime(config) as grader:
            await grader.set_network(config)
            score, details = await self._grade(submitted, grader)
        trace.record_metrics(
            {"compression": score, "accepted": float(details["stage"] == "accepted")}
        )
        trace.info["lean_file_compression"] = {**details, "submission": submitted}
        return score


class LeanFileCompressionConfig(vf.TasksetConfig):
    # a candidate file may use this many times the original's heartbeats
    heartbeat_factor: float = 2.0
    # true: nanoda, lean4lean, con-leche and con-ron check the proofs too, not only lean's kernel.
    # keep it on for evals; training runs pass --taskset.paranoid false (see the readme)
    paranoid: bool = True
    check_timeout_s: float = 1800.0
    scoring_timeout_s: float = 5400.0
    task_id: str | None = None


class LeanFileCompressionTaskset(vf.Taskset[FileCompressionTask, LeanFileCompressionConfig]):
    def load(self) -> Iterator[FileCompressionTask]:
        rows = load_dataset(DATASET_ID, split="train", revision=DATASET_REVISION)
        for idx, row in enumerate(rows):
            if self.config.task_id is not None and row["module"] != self.config.task_id:
                continue
            yield FileCompressionTask(
                FileCompressionData(
                    idx=idx,
                    name=row["module"],
                    prompt=_prompt(row, self.config.heartbeat_factor),
                    image=f"{IMAGE_OWNER}/{row['image']}",
                    workdir=WORKSPACE,
                    # the model endpoint stays reachable (framework-aware policy); nothing else does
                    network=vf.NetworkPolicyConfig(allow=[]),
                    resources=vf.TaskResources(cpu=4, memory=16, disk=40),
                    timeout=vf.TaskTimeout(scoring=self.config.scoring_timeout_s),
                    module=row["module"],
                    file=row["file"],
                    public_theorems=row["public_theorems"],
                    frozen=row["frozen"],
                    heartbeats=row["heartbeats"],
                    heartbeat_factor=self.config.heartbeat_factor,
                    paranoid=self.config.paranoid,
                    check_timeout_s=self.config.check_timeout_s,
                ),
                self.config.task,
            )
