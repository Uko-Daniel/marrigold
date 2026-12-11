"""Tests for Stage 5A public read endpoints.

Menu, menu detail, zones, availability inline, ETag/304, Cache-Control.
"""
from __future__ import annotations

from datetime import date

import pytest
from django.utils import timezone

from tests.factories import (
    MenuItemAvailabilityFactory,
    MenuItemFactory,
    UserFactory,
    ZoneFactory,
)


# --- Menu list ---


@pytest.mark.django_db
def test_menu_list_empty(client):
    r = client.get("/api/menu")
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.django_db
def test_menu_list_returns_available_items(client):
    MenuItemFactory(name="Jollof Rice", is_available=True)
    MenuItemFactory(name="Fried Rice", is_available=True)
    r = client.get("/api/menu")
    assert r.status_code == 200
    names = [i["name"] for i in r.json()]
    assert "Jollof Rice" in names
    assert "Fried Rice" in names


@pytest.mark.django_db
def test_menu_list_excludes_unavailable(client):
    MenuItemFactory(name="Visible", is_available=True)
    MenuItemFactory(name="Hidden", is_available=False)
    r = client.get("/api/menu")
    names = [i["name"] for i in r.json()]
    assert "Visible" in names
    assert "Hidden" not in names


@pytest.mark.django_db
def test_menu_list_excludes_archived(client):
    MenuItemFactory(name="Active")
    MenuItemFactory(name="Archived", is_archived=True)
    r = client.get("/api/menu")
    names = [i["name"] for i in r.json()]
    assert "Active" in names
    assert "Archived" not in names


@pytest.mark.django_db
def test_menu_list_filters_by_category(client):
    MenuItemFactory(name="Jollof", category="rice")
    MenuItemFactory(name="Chicken", category="protein")
    r = client.get("/api/menu?category=rice")
    names = [i["name"] for i in r.json()]
    assert names == ["Jollof"]


@pytest.mark.django_db
def test_menu_list_filters_by_meal_window(client):
    MenuItemFactory(name="Lunch Only", meal_windows=["lunch"])
    MenuItemFactory(name="Dinner Only", meal_windows=["dinner"])
    MenuItemFactory(name="Any Time", meal_windows=[])
    r = client.get("/api/menu?meal_window=lunch")
    names = [i["name"] for i in r.json()]
    assert "Lunch Only" in names
    assert "Any Time" in names
    assert "Dinner Only" not in names


@pytest.mark.django_db
def test_menu_list_invalid_meal_window(client):
    r = client.get("/api/menu?meal_window=brunch")
    assert r.status_code == 400


@pytest.mark.django_db
def test_menu_list_availability_embedded_when_window_given(client):
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    chef = UserFactory(role="kitchen")
    today = timezone.localdate()
    MenuItemAvailabilityFactory(
        menu_item=item, date=today, meal_window="lunch",
        state="sold_out", set_by=chef,
    )
    r = client.get("/api/menu?meal_window=lunch")
    assert r.status_code == 200
    body = r.json()
    jollof = next(i for i in body if i["name"] == "Jollof")
    assert jollof["availability"] == "sold_out"


@pytest.mark.django_db
def test_menu_list_hides_not_offered(client):
    item = MenuItemFactory(name="Egusi", meal_windows=["lunch"])
    chef = UserFactory(role="kitchen")
    MenuItemAvailabilityFactory(
        menu_item=item, date=timezone.localdate(), meal_window="lunch",
        state="not_offered", set_by=chef,
    )
    r = client.get("/api/menu?meal_window=lunch")
    names = [i["name"] for i in r.json()]
    assert "Egusi" not in names


@pytest.mark.django_db
def test_menu_list_default_availability_when_no_row(client):
    MenuItemFactory(name="Fresh Item", meal_windows=["lunch"])
    r = client.get("/api/menu?meal_window=lunch")
    body = r.json()
    item = body[0]
    assert item["availability"] == "available"


@pytest.mark.django_db
def test_menu_list_no_availability_when_no_window(client):
    MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    r = client.get("/api/menu")
    body = r.json()
    assert body[0]["availability"] is None


# --- Menu detail ---


@pytest.mark.django_db
def test_menu_detail_by_slug(client):
    MenuItemFactory(name="Jollof Rice", slug="jollof-rice")
    r = client.get("/api/menu/jollof-rice")
    assert r.status_code == 200
    assert r.json()["name"] == "Jollof Rice"


@pytest.mark.django_db
def test_menu_detail_404(client):
    r = client.get("/api/menu/does-not-exist")
    assert r.status_code == 404


@pytest.mark.django_db
def test_menu_detail_includes_availability(client):
    item = MenuItemFactory(name="Jollof", slug="jollof", meal_windows=["lunch"])
    MenuItemAvailabilityFactory(
        menu_item=item, date=timezone.localdate(), meal_window="lunch",
        state="sold_out",
    )
    r = client.get("/api/menu/jollof?meal_window=lunch")
    assert r.status_code == 200
    assert r.json()["availability"] == "sold_out"


# --- Zones ---


@pytest.mark.django_db
def test_zones_list_active_only(client):
    ZoneFactory(name="Moremi Hall", is_active=True)
    ZoneFactory(name="Closed Zone", is_active=False)
    r = client.get("/api/zones")
    assert r.status_code == 200
    names = [z["name"] for z in r.json()]
    assert "Moremi Hall" in names
    assert "Closed Zone" not in names


@pytest.mark.django_db
def test_zones_include_fee_and_cutoffs(client):
    from datetime import time
    ZoneFactory(
        name="Moremi Hall",
        fee_kobo=5000,
        cutoff_lunch=time(11, 30),
    )
    r = client.get("/api/zones")
    z = r.json()[0]
    assert z["fee_kobo"] == 5000
    assert z["cutoff"]["lunch"] == "11:30:00"


# --- ETag + Cache-Control ---


@pytest.mark.django_db
def test_menu_has_etag_and_cache_control(client):
    MenuItemFactory(name="Jollof")
    r = client.get("/api/menu")
    assert r.status_code == 200
    assert "ETag" in r
    assert r["ETag"].startswith('"') and r["ETag"].endswith('"')
    assert "Cache-Control" in r
    assert "public" in r["Cache-Control"]


@pytest.mark.django_db
def test_menu_304_on_matching_etag(client):
    MenuItemFactory(name="Jollof")
    r1 = client.get("/api/menu")
    etag = r1["ETag"]
    r2 = client.get("/api/menu", headers={"If-None-Match": etag})
    assert r2.status_code == 304


@pytest.mark.django_db
def test_menu_etag_changes_when_content_changes(client):
    MenuItemFactory(name="Jollof")
    r1 = client.get("/api/menu")
    etag1 = r1["ETag"]

    MenuItemFactory(name="New Dish")
    r2 = client.get("/api/menu")
    etag2 = r2["ETag"]
    assert etag1 != etag2


@pytest.mark.django_db
def test_zones_has_etag_and_cache_control(client):
    ZoneFactory()
    r = client.get("/api/zones")
    assert "ETag" in r
    assert "Cache-Control" in r


@pytest.mark.django_db
def test_unlisted_paths_have_no_etag(client):
    r = client.get("/api/auth/login")
    # Not a real login (405 or similar), but the important thing is
    # middleware should not have added ETag to a non-whitelisted path.
    assert "ETag" not in r