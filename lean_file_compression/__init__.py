"""Shorten a whole Lean file: proofs and private theorems are free, everything else is frozen."""

from lean_file_compression.taskset import LeanFileCompressionTaskset

__all__ = ["LeanFileCompressionTaskset"]
