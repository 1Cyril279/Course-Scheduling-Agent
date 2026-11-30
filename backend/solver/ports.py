from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from backend.modules.academic.domain import Slot
from backend.modules.rules.domain import RuleDefinition
from backend.modules.scheduling.domain import ScheduleSolution, SessionDemand


@dataclass(frozen=True, slots=True)
class SolverInput:
    slots: tuple[Slot, ...]
    demands: tuple[SessionDemand, ...]
    rules: tuple[RuleDefinition, ...]
    # Scheduling jobs are allowed to run for up to thirty minutes unless the
    # caller supplies a smaller bounded budget.
    time_limit_seconds: float = 1800
    random_seed: int = 1
    num_workers: int = 8
    teacher_capacities: tuple[tuple[str, int], ...] = ()
    # Per-teacher limits carried on the teacher record rather than as rules.
    # Every field defaults to empty so callers that do not supply them (and the
    # randomised oracle tests) keep the previous model exactly.
    teacher_daily_maximums: tuple[tuple[str, int], ...] = ()
    teacher_consecutive_maximums: tuple[tuple[str, int], ...] = ()
    teacher_double_period_forbidden: tuple[str, ...] = ()
    teacher_preferred_slots: tuple[tuple[str, tuple[str, ...]], ...] = ()


ProgressCallback = Callable[[str, int, int, bool], None]
CancelCallback = Callable[[], bool]


class SolverPort(ABC):
    @abstractmethod
    def solve(
        self,
        solver_input: SolverInput,
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
    ) -> ScheduleSolution:
        raise NotImplementedError
