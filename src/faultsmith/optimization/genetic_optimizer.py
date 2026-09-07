"""Genetic Algorithm for parameter optimization."""

import random

from .optimizer import ParameterOptimizer


class GeneticOptimizer(ParameterOptimizer):
    """Genetic Algorithm for optimizing fault injection parameters."""

    def __init__(
        self,
        parameter_space: dict[str, tuple[float | int, float | int]],
        population_size: int = 20,
        mutation_rate: float = 0.2,
        elite_size: int = 2,
        max_age: int = 0,
        random_injection_rate: float = 0.0,
    ) -> None:
        """
        Initialize the Genetic Algorithm optimizer.

        Args:
            parameter_space: Dictionary mapping parameter names to (min, max) tuples.
            population_size: Number of parameter combinations per generation.
            mutation_rate: Probability of a parameter mutating during reproduction.
            elite_size: Number of top individuals carried over to the next generation.
            max_age: Maximum generations an individual can survive (0 for infinite).
            random_injection_rate: Fraction of population to replace with randoms.
        """
        super().__init__(parameter_space)
        self.population_size = population_size
        self.mutation_rate = mutation_rate
        self.elite_size = elite_size
        self.max_age = max_age
        self.random_injection_rate = random_injection_rate

        self.generation = 0
        self.population: list[dict[str, float | int]] = self._initialize_population()
        self.ages: list[int] = [0] * self.population_size
        self.scores: list[float] = []
        self.current_index = 0

    def ask(self) -> dict[str, float | int]:
        """
        Request the next parameter combination to test.

        Returns:
            The parameter dictionary for the next experiment.
        """
        if self.current_index >= self.population_size:
            self._evolve()

        return self.population[self.current_index]

    def tell(self, parameters: dict[str, float | int], results: dict[str, int]) -> None:
        """
        Report results to evaluate the current individual.

        Args:
            parameters: The parameter configuration that was tested.
            results: A dictionary containing the counts of various outcomes.
        """
        # A simple fitness function prioritizing faults, then resets, avoiding crashes.
        score = (
            results.get("fault", 0) * 100.0
            + results.get("reset", 0) * 10.0
            - results.get("crash", 0) * 5.0
            - results.get("start_ack_timeout", 0) * 5.0
        )
        self.scores.append(score)
        self.current_index += 1

    def _create_random_individual(self) -> dict[str, float | int]:
        """
        Create a single random individual.

        Returns:
            A dictionary representing the individual's parameters.
        """
        individual = {}
        for param, (min_val, max_val) in self.parameter_space.items():
            if isinstance(min_val, int) and isinstance(max_val, int):
                individual[param] = random.randint(min_val, max_val)
            else:
                individual[param] = random.uniform(float(min_val), float(max_val))
        return individual

    def _initialize_population(self) -> list[dict[str, float | int]]:
        """
        Create an initial random population.

        Returns:
            A list of parameter dictionaries.
        """
        return [self._create_random_individual() for _ in range(self.population_size)]

    def _evolve(self) -> None:
        """Evolve the population to the next generation."""
        # Sort population by score descending
        paired = list(zip(self.population, self.scores, self.ages))
        paired.sort(key=lambda x: x[1], reverse=True)

        new_population = []
        new_ages = []

        # Elitism with max age
        for p, score, age in paired:
            if len(new_population) >= self.elite_size:
                break
            if self.max_age > 0 and age >= self.max_age:
                continue
            new_population.append(p)
            new_ages.append(age + 1)

        # Crossover, mutate, and random injection to fill the rest
        num_random = int(self.population_size * self.random_injection_rate)
        spots_left = self.population_size - len(new_population)
        spots_for_random = min(num_random, spots_left)
        spots_for_breeding = spots_left - spots_for_random

        for _ in range(spots_for_breeding):
            parent1 = self._tournament_selection(paired)
            parent2 = self._tournament_selection(paired)
            child = self._crossover(parent1, parent2)
            child = self._mutate(child)
            new_population.append(child)
            new_ages.append(0)

        for _ in range(spots_for_random):
            new_population.append(self._create_random_individual())
            new_ages.append(0)

        self.population = new_population
        self.ages = new_ages
        self.scores = []
        self.current_index = 0
        self.generation += 1

    def _tournament_selection(
        self, paired_population: list[tuple[dict[str, float | int], float, int]]
    ) -> dict[str, float | int]:
        """
        Select a parent using tournament selection.

        Args:
            paired_population: List of tuples containing individual, score, and age.

        Returns:
            The selected parent individual.
        """
        tournament_size = 3
        participants = random.sample(
            paired_population, k=min(tournament_size, len(paired_population))
        )
        participants.sort(key=lambda x: x[1], reverse=True)
        return participants[0][0]

    def _crossover(
        self, parent1: dict[str, float | int], parent2: dict[str, float | int]
    ) -> dict[str, float | int]:
        """
        Perform uniform crossover between two parents.

        Args:
            parent1: The first parent.
            parent2: The second parent.

        Returns:
            The new child individual.
        """
        child = {}
        for param in self.parameter_space:
            if random.random() < 0.5:
                child[param] = parent1[param]
            else:
                child[param] = parent2[param]
        return child

    def _mutate(self, individual: dict[str, float | int]) -> dict[str, float | int]:
        """
        Mutate an individual based on the mutation rate.

        Args:
            individual: The individual to mutate.

        Returns:
            The mutated individual.
        """
        mutated = individual.copy()
        for param, (min_val, max_val) in self.parameter_space.items():
            if random.random() < self.mutation_rate:
                if isinstance(min_val, int) and isinstance(max_val, int):
                    # Mutate by a small random step
                    step = max(1, int((max_val - min_val) * 0.1))
                    change = random.randint(-step, step)
                    new_val = mutated[param] + change
                    mutated[param] = max(min_val, min(max_val, new_val))
                else:
                    step = (float(max_val) - float(min_val)) * 0.1
                    change = random.uniform(-step, step)
                    new_val = float(mutated[param]) + change
                    mutated[param] = max(float(min_val), min(float(max_val), new_val))
        return mutated
