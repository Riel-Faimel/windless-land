"""Validated, immutable structure module and block registries."""

from __future__ import annotations

from collections.abc import Iterable

from .modules import DEFAULT_STRUCTURE_MODULES
from .palette import DEFAULT_STRUCTURE_BLOCKS
from .specs import StructureBlockSpec, StructureModule, StructureSpec


def _materialize(values: Iterable, label: str) -> tuple:
    try:
        return tuple(values)
    except TypeError as error:
        raise TypeError(f"{label} must be an iterable") from error


class StructureRegistry:
    """Ordered structure modules plus the block palette they may reference."""

    __slots__ = ("_modules", "_block_specs", "_by_key", "_blocks_by_key")

    def __init__(
        self,
        modules: Iterable[StructureModule] | None = None,
        blocks: Iterable[StructureBlockSpec] | None = None,
    ) -> None:
        if modules is None:
            modules = DEFAULT_STRUCTURE_MODULES
        if blocks is None:
            blocks = DEFAULT_STRUCTURE_BLOCKS
        block_items = _materialize(blocks, "structure block specs")
        blocks_by_key: dict[str, StructureBlockSpec] = {}
        for block in block_items:
            if not isinstance(block, StructureBlockSpec):
                raise TypeError(
                    "structure blocks must be StructureBlockSpec instances"
                )
            if block.key in blocks_by_key:
                raise ValueError(f"duplicate structure block key {block.key!r}")
            blocks_by_key[block.key] = block
        module_items = _materialize(modules, "structure modules")
        by_key: dict[str, StructureModule] = {}
        for module in module_items:
            spec = getattr(module, "spec", None)
            if not isinstance(spec, StructureSpec):
                raise TypeError(
                    "structure modules must expose a StructureSpec as .spec"
                )
            if not callable(getattr(module, "generate", None)):
                raise TypeError(
                    f"structure module {spec.key!r} is missing generate()"
                )
            if spec.key in by_key:
                raise ValueError(f"duplicate structure key {spec.key!r}")
            unknown = sorted(set(spec.block_kinds) - set(blocks_by_key))
            if unknown:
                raise ValueError(
                    f"structure {spec.key!r} references unknown block kinds "
                    f"{unknown!r}"
                )
            by_key[spec.key] = module
        self._modules = module_items
        self._block_specs = block_items
        self._by_key = by_key
        self._blocks_by_key = blocks_by_key

    # --------------------------------------------------------------- modules

    @property
    def modules(self) -> tuple[StructureModule, ...]:
        return self._modules

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(module.spec.key for module in self._modules)

    def get(self, key: str) -> StructureModule:
        if not isinstance(key, str) or key not in self._by_key:
            raise ValueError(f"unknown structure key {key!r}")
        return self._by_key[key]

    def get_spec(self, key: str) -> StructureSpec:
        return self.get(key).spec

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._by_key

    # ---------------------------------------------------------------- blocks

    @property
    def block_specs(self) -> tuple[StructureBlockSpec, ...]:
        return self._block_specs

    @property
    def block_keys(self) -> tuple[str, ...]:
        return tuple(spec.key for spec in self._block_specs)

    def get_block_spec(self, key: str) -> StructureBlockSpec:
        if not isinstance(key, str) or key not in self._blocks_by_key:
            raise ValueError(f"unknown structure block kind {key!r}")
        return self._blocks_by_key[key]

    def validate_block_kind(self, key: object) -> str:
        if not isinstance(key, str) or key not in self._blocks_by_key:
            raise ValueError(f"unknown structure block kind {key!r}")
        return key

    def variant_count(self, key: str) -> int:
        return self.get_block_spec(key).variants

    def is_blocking(self, key: str) -> bool:
        return self.get_block_spec(key).blocking


DEFAULT_STRUCTURE_REGISTRY = StructureRegistry(
    DEFAULT_STRUCTURE_MODULES, DEFAULT_STRUCTURE_BLOCKS
)

__all__ = ["DEFAULT_STRUCTURE_REGISTRY", "StructureRegistry"]
