"""D385: a shop invite grants the client's whole business (SQLite) + migration 149 static checks.

Accepting a shop invite makes the person an active ``member`` of the business that owns the shop,
so they see every shop of it on every platform (a TikTok shop beside the invited Shopee shop,
shops added later too). A second accept changes nothing; a person removed from the business is
added again only by accepting a NEW invite. Migration 149 upgrades people who joined earlier.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from juli_backend.api.routes.ops import get_ops_user
from juli_backend.core.security import get_current_user
from juli_backend.models.businesses import Business, BusinessMember
from juli_backend.models.models import ShopMember, User
from juli_backend.models.ops import OpsStaff
from juli_backend.repositories.identity import ShopsRepo
from juli_backend.services import businesses
from juli_backend.services.ops import mailer as ops_mailer
from tests.support.api import build_app, client_for
from tests.support.builders import make_shop, make_user

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/149_b7_invite_business_wide.py"
)


@pytest.fixture(autouse=True)
def bypass_access(monkeypatch):
    monkeypatch.setenv("OPS_CF_ACCESS_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")


class FakeMailer:
    def __init__(self) -> None:
        self.sent: list[ops_mailer.InviteMail] = []

    async def send_invite(self, mail):
        self.sent.append(mail)
        return True

    async def send_notice(self, *, to: str, subject: str, body: str) -> bool:
        return True


@pytest.fixture(autouse=True)
def fake_mailer():
    mailer = FakeMailer()
    ops_mailer.set_mailer(mailer)
    yield mailer
    ops_mailer.set_mailer(None)


def _client(session, user: User):
    app = build_app(session)

    async def current() -> User:
        await session.refresh(user)
        return user

    app.dependency_overrides[get_current_user] = current
    app.dependency_overrides[get_ops_user] = current
    return client_for(app)


async def _staff(session) -> User:
    email = f"operator-{uuid.uuid4().hex[:6]}@app-juli.com"
    user = await make_user(session, email=email)
    session.add(OpsStaff(id=uuid.uuid4(), email=email, role="operator", active=True))
    await session.flush()
    return user


async def _business(session):
    """One business with a seller owner, a Shopee shop and a TikTok shop; the owner is a member."""
    owner = await make_user(session, email="owner@gmail.com")
    business = Business(id=uuid.uuid4(), name="B")
    session.add(business)
    await session.flush()
    session.add(
        BusinessMember(
            id=uuid.uuid4(),
            business_id=business.id,
            user_id=owner.id,
            role="owner",
            email="owner@gmail.com",
            added_via="owner",
        )
    )
    shopee = await make_shop(session, owner, platform="shopee", business_id=business.id)
    tiktok = await make_shop(session, owner, platform="tiktok", business_id=business.id)
    session.add(
        ShopMember(
            id=uuid.uuid4(),
            shop_id=shopee.id,
            user_id=owner.id,
            email="owner@gmail.com",
            added_via="owner",
        )
    )
    await session.flush()
    return business.id, shopee.id, tiktok.id


async def _invite(session, staff: User, shop_id, email: str, mailer) -> str:
    async with _client(session, staff) as client:
        created = await client.post(f"/v1/ops/shops/{shop_id}/invites", json={"email": email})
    assert created.status_code == 201, created.text
    return mailer.sent[-1].accept_url.split("#")[1]


async def _accept(session, person: User, token: str) -> dict:
    async with _client(session, person) as client:
        response = await client.post("/v1/shop-invites/accept", json={"token": token})
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _rows(session, business_id, user_id) -> list[BusinessMember]:
    return list(
        (
            await session.execute(
                select(BusinessMember).where(
                    BusinessMember.business_id == business_id, BusinessMember.user_id == user_id
                )
            )
        )
        .scalars()
        .all()
    )


async def test_accepting_a_shop_invite_opens_every_shop_of_the_business(session, fake_mailer):
    business_id, shopee_id, tiktok_id = await _business(session)
    staff = await _staff(session)
    person = await make_user(session, email="invitee@gmail.com")
    person_id = person.id
    await _accept(
        session, person, await _invite(session, staff, shopee_id, "invitee@gmail.com", fake_mailer)
    )

    (row,) = await _rows(session, business_id, person_id)
    assert (row.role, row.added_via, row.removed_at) == ("member", "invite", None)
    assert {s.id for s in await ShopsRepo(session).list(person_id)} == {shopee_id, tiktok_id}

    # a shop added to the business later is theirs too (access follows the business)
    later = await make_shop(
        session,
        await make_user(session, email="x@gmail.com"),
        platform="tiktok",
        business_id=business_id,
    )
    assert later.id in {s.id for s in await ShopsRepo(session).list(person_id)}


async def test_a_second_accept_adds_nothing(session, fake_mailer):
    business_id, shopee_id, _ = await _business(session)
    staff = await _staff(session)
    person = await make_user(session, email="again@gmail.com")
    person_id = person.id
    token = await _invite(session, staff, shopee_id, "again@gmail.com", fake_mailer)
    first = await _accept(session, person, token)
    again = await _accept(session, person, token)  # the same link, opened again
    assert first["already_joined"] is False and again["already_joined"] is True
    assert len(await _rows(session, business_id, person_id)) == 1
    # and the service itself is a no-op for a person who is already a member
    assert await businesses.add_shop_invitee(session, shopee_id, person) is False
    assert len(await _rows(session, business_id, person_id)) == 1


async def test_an_existing_business_owner_keeps_their_role(session, fake_mailer):
    business_id, shopee_id, _ = await _business(session)
    owner = (
        await session.execute(select(User).where(User.email == "owner@gmail.com"))
    ).scalar_one()
    assert await businesses.add_shop_invitee(session, shopee_id, owner) is False
    (row,) = await _rows(session, business_id, owner.id)
    assert row.role == "owner"


async def test_a_removed_member_returns_only_through_a_new_invite(session, fake_mailer):
    business_id, shopee_id, tiktok_id = await _business(session)
    staff = await _staff(session)
    person = await make_user(session, email="back@gmail.com")
    person_id = person.id
    await _accept(
        session, person, await _invite(session, staff, shopee_id, "back@gmail.com", fake_mailer)
    )
    async with _client(session, staff) as client:
        removed = await client.delete(f"/v1/ops/shops/{shopee_id}/members/{person_id}")
    assert removed.status_code == 200
    assert await ShopsRepo(session).list(person_id) == []
    assert await businesses.member_of(session, business_id, person_id) is None

    token = await _invite(session, staff, shopee_id, "back@gmail.com", fake_mailer)
    await _accept(session, person, token)
    rows = await _rows(session, business_id, person_id)
    assert sorted(r.removed_at is None for r in rows) == [False, True]  # old row stays soft-deleted
    assert {s.id for s in await ShopsRepo(session).list(person_id)} == {shopee_id, tiktok_id}


async def test_a_shop_without_a_business_adds_no_business_row(session):
    owner = await make_user(session)
    shop = await make_shop(session, owner)
    person = await make_user(session, email="nb@gmail.com")
    assert shop.business_id is None
    assert await businesses.add_shop_invitee(session, shop.id, person) is False
    assert (await session.execute(select(BusinessMember))).scalars().all() == []


# ------------------------------------------------------------------ migration 149 (static)


def _module():
    spec = importlib.util.spec_from_file_location("m149", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_revision_id_and_chain():
    mod = _module()
    assert mod.revision == "149_b7_invite_business_wide" and len(mod.revision) <= 32
    assert mod.down_revision == "148_b7_tiktok_rekey_readcount"


def test_upgrade_is_literal_idempotent_member_insert_inside_a_definer_function():
    text = MIGRATION.read_text("utf-8")
    up = text.split("def upgrade")[1].split("def downgrade")[0]
    assert "SECURITY DEFINER" in up and "SET search_path = pg_catalog, public" in up
    assert "INSERT INTO public.business_members" in up
    assert "'member'" in up and "'backfill'" in up
    assert "m.removed_at IS NULL" in up
    # idempotent AND removal stays final: any business_members row (removed too) blocks the insert
    assert "NOT EXISTS (SELECT 1 FROM public.business_members bm" in up
    assert "bm.removed_at" not in up
    assert "ON CONFLICT DO NOTHING" in up
    assert "REVOKE ALL ON FUNCTION" in up and "TO {OPS_ROLE}" in up
    assert 'f"""' not in up and "f'''" not in up  # literal SQL: no interpolated statement body
    assert "DROP FUNCTION IF EXISTS" in text.split("def downgrade")[1]


def test_the_migration_passes_the_additive_gate():
    import sys

    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [f.render() for f in result.findings] == [] and result.accepted
