# lean-compression

[![Dataset on HF](https://huggingface.co/datasets/huggingface/badges/resolve/main/dataset-on-hf-md.svg)](https://huggingface.co/datasets/Pradheep1647/lean-compression-tauceti)

RL environments where a model makes existing Lean 4 proofs shorter. Two tasksets live here:

| taskset | the model gets | it may change | tasks |
|---|---|---|---|
| `lean_compression` | one theorem with its proof, at the end of its file | that proof | 50 theorems, in `lean_compression/tasks.jsonl` |
| `lean_file_compression` | a whole file | every proof, and its `private` theorems (rewrite, merge or delete) | 52 files, on [Hugging Face](https://huggingface.co/datasets/Pradheep1647/lean-compression-tauceti) |

Both draw from [Tau Ceti](https://github.com/TauCetiProject/TauCeti) at commit `75c8aed` (Lean
`v4.37.0-rc1`). No model takes part in grading: Lean and a length formula decide every score.

## Run an eval

```bash
uv sync
uv run eval --taskset.id lean_compression -n 1 -r 2
uv run eval --taskset.id lean_file_compression -n 1 -r 2
```

The model works in a Prime sandbox with its own harness's tools and no internet. The sandbox holds
the project checkout in `/root/project` and Lean documentation in `/root/docs`. The taskset adds no
tools of its own.

## Run training

Pass `--taskset.paranoid false` in training runs. Comparator then checks proofs with Lean's kernel
only, instead of with Lean's kernel, nanoda, lean4lean, con-leche and con-ron. Keep the default
(`true`) for evals, where one wrong accept costs more than the time.

> **What `--paranoid` means.** A kernel is the small program that has the last word on whether a
> proof is correct. Lean has its own, and nanoda, lean4lean, con-leche and con-ron are four more,
> written independently. With `--paranoid`, a proof passes only if all five accept it, so a bug in
> one kernel can't let a wrong proof through. Without it, Lean's kernel decides alone, which is
> what every Lean user relies on day to day.

| one grade | Lean's kernel only | `--paranoid` |
|---|---|---|
| one theorem (`IsOpen.isFilledIn_closedBall_sdiff_thickening`) | 92 s | 176 s |
| whole file (`RotationNumber`, 102 lines) | 255 s | 371 s |

Most of the remaining time is compiling the file and Comparator building the challenge and the
solution. The default stays `true`: a missed flag then costs time in training, not trust in an eval.

## How a submission is graded

When the model finishes, its `/workspace/Task.lean` is graded in a second sandbox, booted fresh from
the same image. Each check below scores 0 if it fails, and the cheap checks run first.

1. **Frozen text is intact.** For one theorem, the file must start with the original text up to the
   theorem's `:=`. For a whole file, every frozen piece must appear unchanged and in order, the
   file must not mention `Elab.async`, and the text between frozen pieces may start only `private`
   theorems, `attribute [local ...]` lines and comments.
2. **It compiles**, and every graded theorem uses only `propext`, `Quot.sound` and
   `Classical.choice`.
3. **It stays within twice the original's heartbeats.** One theorem is counted with
   `#count_heartbeats in`. A whole file is counted by `lean_file_compression/heartbeats.sh`, the same
   script the model can run.
4. **`lake comparator --paranoid` accepts it.** Comparator checks that every graded theorem proves
   the same statement as the original. Lean's kernel, nanoda, lean4lean, con-leche and con-ron must
   all accept the proofs.

The score is `1 - new_length / original_length`, never below 0. Length counts the text the model
may change, with comments removed and whitespace collapsed. The unchanged original scores exactly 0.

## Why it is built this way

**Why freeze statements instead of judging them.** A shorter proof of a weaker statement is easy to
write. With every statement frozen, "is it the same claim" becomes a kernel check that Comparator
does exactly. No LLM judge sits in the reward, so a model cannot argue its way to a score.

**Why freeze definitions and attributes in whole files.** A statement means what its definitions
say. If a definition could change, a hard theorem could become easy while its text stays identical.
Attributes such as `@[simp]` change how other files use a theorem, and Comparator does not check
them. A `private` theorem is invisible outside its file, so the model may delete or merge it. For
the same reason, new text between declarations may only add private theorems: a new public theorem,
instance or global attribute would change what other files see.

**Why a heartbeat cap.** Length alone rewards a one-line `grind` that runs for a minute, and Mathlib
reviewers reject golfs that slow the build. Heartbeats count Lean's work deterministically, so the
same proof gets the same count in any sandbox. Wall-clock time does not.

**Why whole-file counts use synchronous elaboration.** Lean checks theorem bodies on worker threads,
and the heartbeat counter belongs to one thread. With `Elab.async` on, a whole-file count misses
four to seven times the work. `heartbeats.sh` sets it off, and grading rejects a file that sets it
back.

**Why Tau Ceti.** It is AI-written, so its proofs have room to shrink. Its maintainers already ask
for this work: the repo gets a steady stream of "golf the long proof of X" pull requests. It is on
Lean 4.37, and `lake comparator` needs 4.35 or later. Its public build cache makes a 51,000-file
library usable in a sandbox image.

**Why the tasks drop theorems that automation closes.** If `grind`, `simp_all` or `aesop` proves a
theorem alone, there is nothing to learn from shortening it. None of the 80 candidates fell to them.

## Build the data

The commands below rebuild both task sets. `select.py` and `select_files.py` read sources from
GitHub. The `measure` scripts compile every candidate in one Prime sandbox.

```bash
rev=75c8aed5fea63047615a25a9763fd5b68a86e891
uv run generator/select.py --rev $rev > candidates.jsonl
uv run images/build.py --repo https://github.com/TauCetiProject/TauCeti --rev $rev \
	--module <each candidate's module> ...
uv run generator/measure.py candidates.jsonl --image prime/pradheep/<image> \
	> lean_compression/tasks.jsonl
uv run generator/select_files.py --rev $rev --paths paths.json > files.jsonl
uv run generator/measure_files.py files.jsonl --image prime/pradheep/<image> > file_tasks.jsonl
```

- `select.py` takes one tactic proof of 10 to 80 lines per file, with its docstring, attributes and
  `... in` lines.
- `measure.py` records each proof's heartbeats. It drops proofs that fail to compile, use other
  axioms, or close by automation.
- `select_files.py` cuts files of 100 to 600 lines into frozen and free text.
- `measure_files.py` counts each file's heartbeats and asks Lean which theorems are public. It keeps
  a file only if Lean agrees with the cut.

The dataset card lives in `hf/README.md`. Git ignores it, and it is uploaded to the dataset repo.

## Sandbox images

`images/build.py` builds one image per project commit. The image holds the checkout with the named
modules built, `bubblewrap` (for Comparator's sandbox) and `/root/docs`. Tau Ceti is too large to
build whole, so only the named modules and their imports are built, and they download from Tau
Ceti's cache. The image tag hashes the whole Dockerfile, so a changed image never reuses an old tag.
Add `--dry-run` to print the Dockerfile without building it.
