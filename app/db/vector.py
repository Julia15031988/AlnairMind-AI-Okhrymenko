"""A minimal pgvector column type (no extra dependency)."""

from typing import Any

from sqlalchemy import Float, cast
from sqlalchemy.types import UserDefinedType

EMBEDDING_DIMENSION = 384


class Vector(UserDefinedType[list[float]]):
    """``vector(n)``: bound as ``'[a,b,...]'`` text and cast on the server."""

    cache_ok = True

    def __init__(self, dimension: int) -> None:
        self.dimension = dimension

    def get_col_spec(self, **kwargs: Any) -> str:
        return f"VECTOR({self.dimension})"

    def bind_processor(self, dialect: Any) -> Any:
        def process(value: list[float] | None) -> str | None:
            if value is None:
                return None
            return "[" + ",".join(repr(float(x)) for x in value) + "]"

        return process

    def bind_expression(self, bindvalue: Any) -> Any:
        return cast(bindvalue, self)

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        def process(value: str | None) -> list[float] | None:
            if value is None:
                return None
            return [float(x) for x in value.strip("[]").split(",")]

        return process

    class comparator_factory(UserDefinedType.Comparator):  # type: ignore[type-arg]
        def cosine_distance(self, other: Any) -> Any:
            return self.op("<=>", return_type=Float)(other)


def _register_reflection() -> None:
    """Let schema reflection (Alembic checks) recognise ``vector(n)``."""
    from sqlalchemy.dialects.postgresql.base import ischema_names

    ischema_names["vector"] = Vector


_register_reflection()
