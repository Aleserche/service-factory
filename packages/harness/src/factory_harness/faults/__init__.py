"""Deterministic offline fault-injection primitives (E03)."""

from factory_harness.faults.controller import (
    FaultController,
    FaultInjectingAdapter,
    InjectedCrash,
    bind_fault_controller,
    load_fault_plan,
)
from factory_harness.faults.models import FaultPlan, ModelFault, ToolFault

__all__ = [
    "FaultController",
    "FaultInjectingAdapter",
    "FaultPlan",
    "InjectedCrash",
    "ModelFault",
    "ToolFault",
    "bind_fault_controller",
    "load_fault_plan",
]
