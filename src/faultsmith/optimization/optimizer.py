"""Base classes for parameter optimization during fault injection."""

from abc import ABC, abstractmethod


class ParameterOptimizer(ABC):
    """
    Base class for black-box parameter optimization.
    
    This optimizer uses an ask-and-tell interface. The user asks for the next
    parameter combination to test, runs the experiment, and tells the optimizer
    the results to update its internal state.
    """

    def __init__(self, parameter_space: dict[str, tuple[float | int, float | int]]) -> None:
        """
        Initialize the parameter optimizer.
        
        Args:
            parameter_space: A dictionary mapping parameter names to a tuple of
                             (min_value, max_value) representing the bounds.
        """
        self.parameter_space = parameter_space

    @abstractmethod
    def ask(self) -> dict[str, float | int]:
        """
        Request the next parameter combination to test.
        
        Returns:
            A dictionary containing the parameter values to use in the next experiment.
        """
        pass

    @abstractmethod
    def tell(self, parameters: dict[str, float | int], results: dict[str, int]) -> None:
        """
        Report the results of an experiment to update the optimizer's state.
        
        Args:
            parameters: The parameter combination that was tested.
            results: A dictionary of outcomes, typically containing counts of 
                     "faults", "resets", "crashes", "nofaults", etc.
        """
        pass

