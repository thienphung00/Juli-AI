"""One handler per seller / Ops route pair (ETL-R6, D458, D819): the ``seller_or_ops`` scope.

A route pair is one seller URL under ``/v1/demo/...`` and its Ops twin under
``/v1/ops/shops/{shop_id}/...`` (and, for reads, the Ops ``/view/...`` copy). Each pair has
ONE handler. It is mounted at the seller URL with the usual decorator, and at the Ops URL(s)
with :func:`mount_ops`. The handler takes ``scope: ShopScope = Depends(SPEC.seller)``, where
``SPEC = seller_or_ops(...)``; :func:`mount_ops` mounts the same handler with the parameter
bound to ``SPEC``'s Ops dependency instead. Callers do not change: both URLs stay.

Each scope keeps its own checks; this module adds no auth logic, it only composes the
existing dependencies:

- seller: ``get_active_shop`` (or ``require_writable_shop`` for a write) and
  ``get_current_user``, then the capability gate ``capability_gate.check_open`` when the
  spec has one (the check ``require_capability`` runs);
- Ops: the ``viewer`` (read) or ``operator`` (write) role of ``api/routes/ops.py`` (Access,
  JWT, staff row), the Ops capability gate ``require_ops_capability`` when the spec has one,
  then ``ops._view_shop`` (404 for an unknown shop; the shop's read scope).

The Ops parts are looked up when ``mount_ops`` runs, inside ``ops.py`` after its auth
dependencies exist, and the capability gates at request time: ``capability_gate`` imports
``ops``, and ``ops`` imports the seller route modules, so an import here would be a cycle.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import typing
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.params import Depends as DependsParam
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop, require_writable_shop
from juli_backend.core.security import get_current_user
from juli_backend.database import Shop, User, get_session

#: The parameter name a merged handler gives its scope.
SCOPE_PARAM = "scope"

SELLER = "seller"
STAFF = "staff"


@dataclass(frozen=True)
class Actor:
    """Who acts: ``kind`` is ``seller`` or ``staff``; ``id`` the user; ``staff_id`` the staff row.

    The shape of ``shopee_recommendations.manual.Actor`` (which this layer may not import): a
    handler that records one builds it as ``manual.Actor(a.kind, a.id, a.staff_id)``.
    """

    kind: str
    id: uuid.UUID
    staff_id: uuid.UUID | None = None


@dataclass(frozen=True)
class ShopScope:
    """The resolved scope: ``(shop_id, actor)``, plus the shop row and the Ops context.

    ``actor`` is ``Actor("seller", user.id)`` or ``Actor("staff", user.id, staff.id)``.
    ``staff`` is the Ops ``OpsContext`` (its ``staff.actor`` is the audit actor), else None.
    """

    shop_id: uuid.UUID
    actor: Actor
    shop: Shop
    staff: Any | None = None

    @property
    def is_staff(self) -> bool:
        return self.actor.kind == STAFF

    def __iter__(self) -> typing.Iterator[Any]:
        """``shop_id, actor = scope``."""
        return iter((self.shop_id, self.actor))


class SellerOrOps:
    """One route pair's scope. Use :func:`seller_or_ops` to build it."""

    def __init__(
        self,
        cap_seller: str | None,
        cap_ops: str | None,
        *,
        write: bool,
        requires_data_on: tuple[str, ...] | None,
        seller_shop: Callable[..., Awaitable[Shop]],
    ) -> None:
        self.cap_seller = cap_seller
        self.cap_ops = cap_ops
        self.write = write
        self.requires_data_on = requires_data_on
        self.seller = self._seller_dependency(seller_shop)
        self._ops: Callable[..., Awaitable[ShopScope]] | None = None

    def _seller_dependency(
        self, seller_shop: Callable[..., Awaitable[Shop]]
    ) -> Callable[..., Awaitable[ShopScope]]:
        spec = self

        async def seller_scope(
            shop: Shop = Depends(seller_shop),
            user: User = Depends(get_current_user),
        ) -> ShopScope:
            if spec.requires_data_on is not None:
                from juli_backend.api.capability_gate import check_open

                check_open(shop.platform, spec.cap_seller, spec.requires_data_on)
            return ShopScope(shop_id=shop.id, actor=Actor(SELLER, user.id), shop=shop)

        seller_scope.__dict__["seller_or_ops"] = spec
        return seller_scope

    def ops(self) -> Callable[..., Awaitable[ShopScope]]:
        """The Ops dependency; built on first use, from ``api/routes/ops.py``'s own parts."""
        if self._ops is None:
            self._ops = self._ops_dependency()
        return self._ops

    def _ops_dependency(self) -> Callable[..., Awaitable[ShopScope]]:
        ops = importlib.import_module("juli_backend.api.routes.ops")
        role = ops.operator if self.write else ops.viewer
        spec = self

        async def ops_scope(
            shop_id: uuid.UUID,
            ctx: Any = Depends(role),
            session: AsyncSession = Depends(get_session),
        ) -> ShopScope:
            if spec.requires_data_on is not None:
                from juli_backend.api.capability_gate import require_ops_capability

                gate = require_ops_capability(spec.cap_ops, requires_data_on=spec.requires_data_on)
                await gate(shop_id, session)
            shop = await ops._view_shop(session, shop_id)
            actor = Actor(STAFF, ctx.user.id, ctx.staff.id)
            return ShopScope(shop_id=shop.id, actor=actor, shop=shop, staff=ctx)

        return ops_scope


def seller_or_ops(
    cap_seller: str | None,
    cap_ops: str | None,
    *,
    write: bool = False,
    requires_data_on: tuple[str, ...] | None = None,
    seller_shop: Callable[..., Awaitable[Shop]] | None = None,
) -> SellerOrOps:
    """The scope of one route pair.

    ``write`` picks the Ops ``operator`` role (``viewer`` otherwise) and, unless
    ``seller_shop`` is given, the seller's ``require_writable_shop``. ``requires_data_on``:
    ``None`` = the pair has no capability gate today (the routes take ``get_active_shop`` and
    ``viewer`` / ``operator`` only); a tuple = the seller runs ``check_open(platform,
    cap_seller, requires_data_on)`` and Ops ``require_ops_capability(cap_ops, ...)``, as
    ``require_capability`` / ``require_ops_capability`` do on today's gated routes.
    ``seller_shop``: the seller's shop dependency when it differs from the ``write`` default
    (a write route that takes plain ``get_active_shop`` today keeps it).
    """
    if seller_shop is None:
        seller_shop = require_writable_shop if write else get_active_shop
    return SellerOrOps(
        cap_seller,
        cap_ops,
        write=write,
        requires_data_on=requires_data_on,
        seller_shop=seller_shop,
    )


def _spec_of(handler: Callable[..., Any]) -> SellerOrOps:
    param = inspect.signature(handler).parameters.get(SCOPE_PARAM)
    default = param.default if param is not None else None
    dependency = default.dependency if isinstance(default, DependsParam) else None
    spec = getattr(dependency, "seller_or_ops", None)
    if not isinstance(spec, SellerOrOps):
        raise TypeError(f"{handler.__qualname__} takes no `scope = Depends(<spec>.seller)`")
    return spec


def bind_ops(handler: Callable[..., Awaitable[Any]], *, name: str, module: str) -> Any:
    """``handler`` with its ``scope`` parameter bound to its spec's Ops dependency.

    The same body runs; only the signature FastAPI reads differs. ``name`` / ``module`` keep
    the Ops route's own ``module:function`` key (the reviewer gate and operation ids use it),
    so an Ops URL never shares a key with its seller twin.
    """
    spec = _spec_of(handler)
    hints = typing.get_type_hints(handler, include_extras=True)
    signature = inspect.signature(handler)
    params = [
        p.replace(
            annotation=hints.get(p.name, p.annotation),
            default=Depends(spec.ops()) if p.name == SCOPE_PARAM else p.default,
        )
        for p in signature.parameters.values()
    ]

    @functools.wraps(handler)
    async def endpoint(**kwargs: Any) -> Any:
        return await handler(**kwargs)

    # FastAPI reads the dependencies from ``__signature__`` (``inspect.signature``).
    bound = signature.replace(
        parameters=params, return_annotation=hints.get("return", signature.return_annotation)
    )
    endpoint.__dict__["__signature__"] = bound
    endpoint.__name__ = name
    endpoint.__qualname__ = name
    endpoint.__module__ = module
    return endpoint


def mount_ops(
    router: APIRouter,
    path: str,
    handler: Callable[..., Awaitable[Any]],
    *,
    methods: list[str],
    name: str,
    module: str,
    **route_kwargs: Any,
) -> None:
    """Mount the merged ``handler`` at an Ops ``path`` of ``router`` (see :func:`bind_ops`)."""
    router.add_api_route(
        path,
        bind_ops(handler, name=name, module=module),
        methods=methods,
        name=name,
        **route_kwargs,
    )


__all__ = [
    "SCOPE_PARAM",
    "Actor",
    "SellerOrOps",
    "ShopScope",
    "bind_ops",
    "mount_ops",
    "seller_or_ops",
]
