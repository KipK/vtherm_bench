"""Bench description file: loading and validation."""

from .schema import (
    ArmSpec,
    BenchDescription,
    DependencySpec,
    DescriptionError,
    find_description,
    load_description,
)

__all__ = [
    "ArmSpec",
    "BenchDescription",
    "DependencySpec",
    "DescriptionError",
    "find_description",
    "load_description",
]
