"""Declarative input validation, deterministic generation, and reductions."""

from __future__ import annotations

import hashlib
import random
import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from itertools import takewhile
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_GENERATED_TESTS = 128
MAX_STDIN_BYTES = 512 * 1024
MAX_GENERATION_INPUT_BYTES = 16 * 1024 * 1024
MAX_FIELD_LENGTH = 2_048
MAX_CASES = 32
MIN_INTEGER = -(2**63)
MAX_INTEGER = 2**63 - 1

Int64 = Annotated[int, Field(ge=MIN_INTEGER, le=MAX_INTEGER)]
FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z_0-9]{0,63}$")]
Length = Annotated[int, Field(ge=0, le=MAX_FIELD_LENGTH)]
Row = dict[str, int | list[int] | str]
Rows = list[Row]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IntField(InputModel):
    kind: Literal["int"]
    name: FieldName
    min: Int64
    max: Int64

    @model_validator(mode="after")
    def check_bounds(self) -> IntField:
        if self.min > self.max:
            raise ValueError(f"{self.name}: min must be at most max")
        return self


class ArrayField(InputModel):
    kind: Literal["array"]
    name: FieldName
    length_from: FieldName
    min: Int64
    max: Int64
    order: Literal["any", "sorted", "unsorted"] = "any"
    distinct: bool = False

    @model_validator(mode="after")
    def check_bounds(self) -> ArrayField:
        if self.min > self.max:
            raise ValueError(f"{self.name}: min must be at most max")
        if self.order == "unsorted" and self.min == self.max:
            raise ValueError(f"{self.name}: unsorted arrays require at least two possible values")
        return self


class StringField(InputModel):
    kind: Literal["string"]
    name: FieldName
    min_length: Length
    max_length: Length
    alphabet: Annotated[str, Field(min_length=1, max_length=94)]
    length_from: FieldName | None = None

    @model_validator(mode="after")
    def check_bounds(self) -> StringField:
        if self.min_length > self.max_length:
            raise ValueError(f"{self.name}: min_length must be at most max_length")
        if self.length_from is None and self.min_length == 0:
            raise ValueError(f"{self.name}: an empty string requires a length_from field")
        if len(set(self.alphabet)) != len(self.alphabet) or any(
            not 33 <= ord(character) <= 126 for character in self.alphabet
        ):
            raise ValueError(f"{self.name}: alphabet must contain distinct printable ASCII token characters")
        return self


ProblemField = Annotated[IntField | ArrayField | StringField, Field(discriminator="kind")]
DependentField = ArrayField | StringField


class ProblemSpec(InputModel):
    id: Annotated[str, Field(min_length=1, max_length=100)]
    version: Literal["1"] = "1"
    fields: Annotated[list[ProblemField], Field(min_length=1, max_length=16)]
    min_cases: Annotated[int, Field(ge=1, le=MAX_CASES)] = 1
    max_cases: Annotated[int, Field(ge=1, le=MAX_CASES)] = 1
    counted: bool = False
    comparator: Literal["tokens"] = "tokens"
    group_initial_integers: bool = False

    @model_validator(mode="after")
    def check_layout(self) -> ProblemSpec:
        if self.min_cases > self.max_cases:
            raise ValueError("min_cases must be at most max_cases")
        if not self.counted and (self.min_cases != 1 or self.max_cases != 1):
            raise ValueError("multiple rows require counted framing")
        known: dict[str, ProblemField] = {}
        for field in self.fields:
            if field.name in known:
                raise ValueError(f"duplicate field {field.name}")
            if not isinstance(field, IntField) and field.length_from is not None:
                if not isinstance(known.get(field.length_from), IntField):
                    raise ValueError(f"{field.name}: length_from must name an earlier integer field")
            known[field.name] = field
        bounds = _length_bounds(self)
        for name, (minimum, maximum) in bounds.items():
            if minimum > maximum:
                raise ValueError(f"{name}: no length satisfies its dependent fields")
            if maximum > MAX_FIELD_LENGTH:
                raise ValueError(f"{name}: dependent field lengths must be at most {MAX_FIELD_LENGTH}")
        max_row_size = 0
        for field in self.fields:
            if isinstance(field, IntField):
                max_row_size += max(len(str(field.min)), len(str(field.max))) + 1
            elif isinstance(field, ArrayField):
                value_width = max(len(str(field.min)), len(str(field.max)))
                max_row_size += bounds[field.length_from][1] * (value_width + 1)
            else:
                max_row_size += (bounds[field.length_from][1] if field.length_from else field.max_length) + 1
        if max_row_size * self.max_cases + 3 > MAX_STDIN_BYTES:
            raise ValueError("maximum encoded input exceeds the engine input size limit")
        return self


class TestStrategy(InputModel):
    id: Annotated[str, Field(min_length=1, max_length=64)]
    priority: Annotated[int, Field(ge=-1_000, le=1_000)] = 0


class TestCase(InputModel):
    id: Annotated[str, Field(min_length=1, max_length=128)]
    stdin: Annotated[str, Field(max_length=MAX_STDIN_BYTES)]
    strategy: Annotated[str, Field(min_length=1, max_length=64)]


def _dependent_fields(problem: ProblemSpec) -> dict[str, list[DependentField]]:
    dependent: dict[str, list[DependentField]] = defaultdict(list)
    for field in problem.fields:
        if not isinstance(field, IntField) and field.length_from is not None:
            dependent[field.length_from].append(field)
    return dependent


def _length_bounds(problem: ProblemSpec) -> dict[str, tuple[int, int]]:
    dependencies = _dependent_fields(problem)
    bounds: dict[str, tuple[int, int]] = {}
    for field in problem.fields:
        if not isinstance(field, IntField) or field.name not in dependencies:
            continue
        minimum = max(0, field.min)
        maximum = field.max
        for dependent in dependencies[field.name]:
            if isinstance(dependent, StringField):
                minimum = max(minimum, dependent.min_length)
                maximum = min(maximum, dependent.max_length)
            else:
                if dependent.order == "unsorted":
                    minimum = max(minimum, 2)
                if dependent.distinct:
                    maximum = min(maximum, dependent.max - dependent.min + 1)
        bounds[field.name] = (minimum, maximum)
    return bounds


def _integer(tokens: Iterator[str], field: str, minimum: int, maximum: int) -> int:
    token = next(tokens, "")
    if re.fullmatch(r"[+-]?[0-9]{1,20}", token) is None:
        raise ValueError(f"{field}: expected an integer")
    value = int(token)
    if not minimum <= value <= maximum:
        raise ValueError(f"{field}: value must be between {minimum} and {maximum}")
    return value


def parse_input(problem: ProblemSpec, stdin: str) -> Rows:
    """Decode bounded, whitespace-separated input according to the problem specification."""
    if len(stdin) > MAX_STDIN_BYTES or not stdin.isascii():
        raise ValueError("stdin must be ASCII and within the input size limit")
    tokens = (match.group() for match in re.finditer(r"\S+", stdin, re.ASCII))
    count = _integer(tokens, "case count", problem.min_cases, problem.max_cases) if problem.counted else 1
    bounds = _length_bounds(problem)
    rows: Rows = []
    for _ in range(count):
        row: Row = {}
        for field in problem.fields:
            if isinstance(field, IntField):
                minimum, maximum = bounds.get(field.name, (field.min, field.max))
                row[field.name] = _integer(tokens, field.name, minimum, maximum)
            elif isinstance(field, ArrayField):
                length = row[field.length_from]
                assert isinstance(length, int)
                values = [_integer(tokens, field.name, field.min, field.max) for _ in range(length)]
                if field.distinct and len(set(values)) != length:
                    raise ValueError(f"{field.name}: values must be distinct")
                if field.order != "any":
                    sorted_values = all(left <= right for left, right in zip(values, values[1:]))
                    if sorted_values != (field.order == "sorted"):
                        raise ValueError(f"{field.name}: values must be {field.order}")
                row[field.name] = values
            else:
                declared_length = row[field.length_from] if field.length_from else None
                value = "" if declared_length == 0 else next(tokens, "")
                if not field.min_length <= len(value) <= field.max_length or (
                    declared_length is not None and len(value) != declared_length
                ):
                    raise ValueError(f"{field.name}: invalid string length")
                if set(value).difference(field.alphabet):
                    raise ValueError(f"{field.name}: string contains characters outside its alphabet")
                row[field.name] = value
        rows.append(row)
    if next(tokens, None) is not None:
        raise ValueError("unexpected trailing input")
    return rows


def make_case(problem: ProblemSpec, rows: Rows, strategy: str) -> TestCase:
    """Serialize, validate, and assign a stable ID to a structured input."""
    if not problem.min_cases <= len(rows) <= problem.max_cases:
        raise ValueError("incorrect number of input rows")
    lines = [str(len(rows))] if problem.counted else []
    names = {field.name for field in problem.fields}
    prefix_size = 0
    if problem.group_initial_integers:
        prefix_size = sum(1 for _ in takewhile(lambda field: isinstance(field, IntField), problem.fields))
    for row in rows:
        if row.keys() != names:
            raise ValueError("input fields do not match the problem specification")
        row_start = len(lines)
        for field in problem.fields:
            value = row[field.name]
            if isinstance(field, ArrayField):
                if not isinstance(value, list) or any(type(item) is not int for item in value):
                    raise ValueError(f"{field.name}: expected an integer array")
                if value:
                    lines.append(" ".join(map(str, value)))
            elif isinstance(field, IntField):
                if type(value) is not int:
                    raise ValueError(f"{field.name}: expected an integer")
                lines.append(str(value))
            else:
                if not isinstance(value, str):
                    raise ValueError(f"{field.name}: expected a string")
                if value:
                    lines.append(value)
        if prefix_size > 1:
            prefix_end = row_start + prefix_size
            lines[row_start:prefix_end] = [" ".join(lines[row_start:prefix_end])]
    stdin = "\n".join(lines) + "\n"
    if parse_input(problem, stdin) != rows:
        raise ValueError("input values changed during serialization")
    digest = hashlib.sha256(stdin.encode("ascii")).hexdigest()[:16]
    return TestCase(id=f"case-{digest}", stdin=stdin, strategy=strategy)


DEFAULT_STRATEGIES = (
    "min", "max", "all_negative", "zero", "single", "empty", "all_equal", "duplicates",
    "increasing", "decreasing", "alternating", "skewed", "unsorted", "overflow",
    "binary_boundary", "random",
)
SUPPORTED_STRATEGIES = frozenset(DEFAULT_STRATEGIES)


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return min(max(value, minimum), maximum)


def _length(low: int, high: int, strategy: str, variant: int, rng: random.Random) -> int:
    if strategy == "random" or variant > 1:
        return rng.randint(low, high)
    if strategy == "max":
        return high
    preferred = {
        "single": 1, "all_negative": 1, "all_equal": 2, "duplicates": 3,
        "increasing": 3, "decreasing": 3, "alternating": 4, "skewed": 4,
        "unsorted": 3, "overflow": 5, "binary_boundary": 1 if variant == 0 else 2,
    }
    return _clamp(preferred.get(strategy, low), low, high)


def _number(low: int, high: int, strategy: str, variant: int, rng: random.Random) -> int:
    if strategy == "min":
        return low
    if strategy in {"max", "overflow"}:
        return high
    if strategy == "all_negative" and low < 0:
        return low if variant == 0 else rng.randint(low, min(high, -1))
    if strategy in {"zero", "single", "empty", "all_equal", "duplicates"}:
        return _clamp(0 if variant == 0 else variant, low, high)
    return rng.randint(low, high)


def _distinct_random(low: int, high: int, length: int, rng: random.Random) -> list[int]:
    # Floyd sampling works for the full 64-bit span without constructing a large range.
    selected: set[int] = set()
    values: list[int] = []
    for end in range(high - low - length + 1, high - low + 1):
        draw = rng.randint(0, end)
        value = end if draw in selected else draw
        selected.add(value)
        values.append(low + value)
    rng.shuffle(values)
    return values


def _array(field: ArrayField, length: int, strategy: str, variant: int, rng: random.Random) -> list[int]:
    low, high = field.min, field.max
    if strategy == "all_negative" and low < 0 and (not field.distinct or min(high, -1) - low + 1 >= length):
        high = min(high, -1)
    if strategy == "random":
        values = _distinct_random(low, high, length, rng) if field.distinct else [
            rng.randint(low, high) for _ in range(length)
        ]
    elif field.distinct:
        start = high - length + 1 if strategy in {"max", "overflow"} else low
        values = list(range(start, start + length))
        if strategy in {"decreasing", "unsorted"}:
            values.reverse()
        elif strategy == "alternating":
            values = [values[index // 2 if index % 2 == 0 else -1 - index // 2] for index in range(length)]
    elif strategy in {"increasing", "decreasing"}:
        values = [min(low + index, high) for index in range(length)]
        if strategy == "decreasing":
            values.reverse()
    elif strategy == "alternating":
        values = [low if index % 2 == 0 else high for index in range(length)]
    elif strategy == "skewed":
        values = [low] * max(0, length - 1) + ([high] if length else [])
    elif strategy == "unsorted" and length >= 3:
        values = [high, low, min(low + 1, high)] + [high] * (length - 3)
    else:
        value = _number(low, high, strategy, variant, rng)
        values = [value] * length
    if field.order == "sorted":
        values.sort()
    elif field.order == "unsorted" and all(left <= right for left, right in zip(values, values[1:])):
        if values[0] == values[-1]:
            values[0] = high if low != high else field.max
            values[-1] = low
        else:
            values[0], values[-1] = values[-1], values[0]
    return values


def _row(
    problem: ProblemSpec, bounds: dict[str, tuple[int, int]], strategy: str, variant: int, rng: random.Random
) -> Row:
    row: Row = {}
    for field in problem.fields:
        if isinstance(field, IntField):
            if field.name in bounds:
                row[field.name] = _length(*bounds[field.name], strategy, variant, rng)
            else:
                row[field.name] = _number(field.min, field.max, strategy, variant, rng)
        elif isinstance(field, ArrayField):
            length = row[field.length_from]
            assert isinstance(length, int)
            row[field.name] = _array(field, length, strategy, variant, rng)
        else:
            length = row[field.length_from] if field.length_from is not None else _length(
                field.min_length, field.max_length, strategy, variant, rng
            )
            assert isinstance(length, int)
            row[field.name] = "".join(
                rng.choice(field.alphabet) if strategy == "random" or variant > 1 else field.alphabet[-1 if strategy == "max" else 0]
                for _ in range(length)
            )
    target = next((field for field in problem.fields if isinstance(field, IntField) and field.name == "target" and field.name not in bounds), None)
    array = next((field for field in problem.fields if isinstance(field, ArrayField) and row[field.name]), None)
    values = row[array.name] if array is not None else []
    assert isinstance(values, list)
    if target is not None and values:
        if strategy == "binary_boundary":
            row[target.name] = _clamp(values[-1 if variant % 2 == 0 else 0], target.min, target.max)
        elif strategy == "duplicates" and values.count(values[0]) > 1 and target.min <= values[0] <= target.max:
            row[target.name] = values[0]
        elif strategy == "unsorted" and array is not None and len(values) >= 3 and variant <= 1:
            pair_sum = values[1] + values[2]
            if array.order != "sorted" and not array.distinct and array.min < array.max:
                minimum = max(2 * array.min, target.min)
                maximum = min(2 * (array.max - 1), target.max)
                if minimum <= maximum:
                    pair_sum = _clamp(1 - variant, minimum, maximum)
                    midpoint = pair_sum // 2
                    values[:3] = [array.max, midpoint, pair_sum - midpoint]
            row[target.name] = _clamp(pair_sum, target.min, target.max)
    return row


def generate_tests(
    problem: ProblemSpec, strategies: Sequence[TestStrategy] | None, seed: int, count: int
) -> tuple[list[TestCase], list[str]]:
    """Build up to count distinct valid cases, with priority-ordered seeded attempts."""
    if not 1 <= count <= MAX_GENERATED_TESTS:
        raise ValueError(f"count must be between 1 and {MAX_GENERATED_TESTS}")
    ordered = sorted(strategies or (), key=lambda item: -item.priority)
    requested = list(dict.fromkeys(item.id for item in ordered))
    warnings = [f"Unsupported strategy: {name}" for name in requested if name not in SUPPORTED_STRATEGIES]
    selected = [name for name in requested if name in SUPPORTED_STRATEGIES] or list(DEFAULT_STRATEGIES)
    rng = random.Random(seed)
    bounds = _length_bounds(problem)
    cases: list[TestCase] = []
    seen: set[str] = set()
    processed_bytes = 0
    for attempt in range(max(len(selected), count * 8)):
        strategy = selected[attempt % len(selected)]
        variant = attempt // len(selected)
        if variant > 1 and strategy != "all_negative":
            strategy = "random"
        batch_size = _length(problem.min_cases, problem.max_cases, strategy, variant, rng)
        rows = [_row(problem, bounds, strategy, variant + offset, rng) for offset in range(batch_size)]
        try:
            test = make_case(problem, rows, strategy)
        except ValueError:
            continue
        processed_bytes += len(test.stdin)
        if processed_bytes > MAX_GENERATION_INPUT_BYTES:
            warnings.append("Generation input byte budget reached")
            break
        if test.stdin in seen:
            continue
        seen.add(test.stdin)
        cases.append(test)
        if len(cases) == count:
            break
    return cases, warnings


def complexity(rows: Rows) -> tuple[int, int, int, int]:
    """Order cases by case count, payload size, numeric magnitude, and string characters."""
    size = magnitude = characters = 0
    for row in rows:
        for value in row.values():
            if isinstance(value, int):
                magnitude += abs(value)
            elif isinstance(value, list):
                size += len(value)
                magnitude += sum(map(abs, value))
            else:
                size += len(value)
                characters += sum(map(ord, value))
    return len(rows), size, magnitude, characters


def _chunks(length: int, minimum: int) -> Iterator[tuple[int, int]]:
    width = length - minimum
    while width > 0:
        for start in range(0, length, width):
            yield start, min(start + width, length)
        width //= 2


def _number_replacements(value: int, low: int, high: int) -> list[int]:
    half = abs(value) // 2 if value >= 0 else -(abs(value) // 2)
    proposed = dict.fromkeys(_clamp(item, low, high) for item in (0, 1, -1, half, low, high))
    return [item for item in proposed if abs(item) < abs(value)]


def _structural_reductions(problem: ProblemSpec, rows: Rows) -> Iterator[Rows]:
    for start, end in _chunks(len(rows), problem.min_cases):
        yield rows[:start] + rows[end:]
    dependencies = _dependent_fields(problem)
    bounds = _length_bounds(problem)
    for index, row in enumerate(rows):
        for name, fields in dependencies.items():
            length = row[name]
            assert isinstance(length, int)
            for start, end in _chunks(length, bounds[name][0]):
                changed = {**row, name: length - (end - start)}
                for field in fields:
                    value = row[field.name]
                    assert isinstance(value, (list, str))
                    changed[field.name] = value[:start] + value[end:]
                yield rows[:index] + [changed] + rows[index + 1:]


def _values_reductions(problem: ProblemSpec, rows: Rows) -> Iterator[Rows]:
    lengths = _length_bounds(problem)
    for index, row in enumerate(rows):
        for field in problem.fields:
            value = row[field.name]
            if isinstance(field, IntField) and field.name not in lengths:
                assert isinstance(value, int)
                options: Iterator[int | str | list[int]] = iter(_number_replacements(value, field.min, field.max))
            elif isinstance(field, ArrayField):
                assert isinstance(value, list)
                options = (
                    value[:position] + [replacement] + value[position + 1:]
                    for position, item in enumerate(value)
                    for replacement in _number_replacements(item, field.min, field.max)
                )
            elif isinstance(field, StringField):
                assert isinstance(value, str)
                options = _string_reductions(field, value)
            else:
                continue
            for replacement in options:
                yield rows[:index] + [{**row, field.name: replacement}] + rows[index + 1:]


def _string_reductions(field: StringField, value: str) -> Iterator[str]:
    if field.length_from is None:
        for start, end in _chunks(len(value), field.min_length):
            yield value[:start] + value[end:]
    first = min(field.alphabet)
    for position, character in enumerate(value):
        if first < character:
            yield value[:position] + first + value[position + 1:]


def reductions(problem: ProblemSpec, rows: Rows, *, stop: Callable[[], bool] | None = None) -> Iterator[Rows]:
    """Offer strictly simpler valid inputs, trying structural changes before value changes."""
    original = complexity(rows)
    seen: set[str] = set()
    for candidates in (_structural_reductions(problem, rows), _values_reductions(problem, rows)):
        for candidate in candidates:
            if stop is not None and stop():
                return
            if complexity(candidate) >= original:
                continue
            try:
                case = make_case(problem, candidate, "minimization")
            except ValueError:
                continue
            if case.stdin not in seen:
                seen.add(case.stdin)
                yield candidate
