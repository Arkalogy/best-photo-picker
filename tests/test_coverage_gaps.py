"""Tests targeting coverage gaps in blueprints, settings, schema, and workers — part 1 of 3."""

# Shared fixtures are imported by name and re-bound as test parameters.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from tests._coverage_gaps_shared import (  # noqa: F401
    _real,
    _suppress_config,
    app_with_photos,
    bare_app,
)

# ===================================================================
# Calendar Blueprint (64% → 80%+)
# ===================================================================


class TestCalendarBlueprint:
    """Cover calendar endpoints."""

    def test_calendar_months_empty(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/months")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "months" in data

    def test_calendar_months_with_photos(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/months")
            assert resp.status_code == 200
            data = resp.get_json()
            assert len(data["months"]) >= 1

    def test_calendar_days_missing_params(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/days")
            assert resp.status_code == 400

    def test_calendar_days_invalid_month(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/days?year=2024&month=13")
            assert resp.status_code == 400

    def test_calendar_days_valid(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/days?year=2024&month=6")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "days" in data
            assert data["year"] == 2024
            assert data["month"] == 6

    def test_calendar_year_missing_param(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/year")
            assert resp.status_code == 400

    def test_calendar_year_invalid(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/year?year=999")
            assert resp.status_code == 400

    def test_calendar_year_valid(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/year?year=2024")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["year"] == 2024
            assert "months" in data

    def test_calendar_photos_missing_params(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/photos")
            assert resp.status_code == 400

    def test_calendar_photos_by_date(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/photos?date=2024-06-15")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "photos" in data

    def test_calendar_photos_by_range(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/calendar/photos?start=2024-06-15&end=2024-06-20")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "photos" in data
            assert len(data["photos"]) >= 1

    def test_on_this_day_empty(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/on-this-day")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "years" in data

    def test_on_this_day_with_params(self, app_with_photos):
        app, _ = app_with_photos
        with app.test_client() as c:
            resp = c.get("/api/v1/on-this-day?month=6&day=15")
            assert resp.status_code == 200
            data = resp.get_json()
            assert "years" in data

    def test_on_this_day_invalid_month(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/on-this-day?month=13")
            assert resp.status_code == 400

    def test_on_this_day_invalid_day(self, bare_app):
        app, _ = bare_app
        with app.test_client() as c:
            resp = c.get("/api/v1/on-this-day?day=32")
            assert resp.status_code == 400


# ===================================================================
# Settings DB (68% → 90%+)
# ===================================================================


class TestSettingsDB:
    """Cover get_setting, set_setting, delete_setting functions."""

    @pytest.fixture()
    def conn(self, tmp_path):
        from bpp.db.connection import init_db

        db_path = str(tmp_path / "photopicker.db")
        return init_db(db_path)

    def test_get_setting_default(self, conn):
        from bpp.db.settings import get_setting

        assert get_setting(conn, "nonexistent") is None
        assert get_setting(conn, "nonexistent", "fallback") == "fallback"

    def test_set_and_get_setting(self, conn):
        from bpp.db.settings import get_setting, set_setting

        set_setting(conn, "my_key", "my_value")
        assert get_setting(conn, "my_key") == "my_value"

    def test_set_setting_upsert(self, conn):
        from bpp.db.settings import get_setting, set_setting

        set_setting(conn, "k", "v1")
        set_setting(conn, "k", "v2")
        assert get_setting(conn, "k") == "v2"

    def test_delete_setting(self, conn):
        from bpp.db.settings import delete_setting, get_setting, set_setting

        set_setting(conn, "temp", "val")
        assert get_setting(conn, "temp") == "val"
        delete_setting(conn, "temp")
        assert get_setting(conn, "temp") is None

    def test_set_setting_numeric(self, conn):
        from bpp.db.settings import get_setting, set_setting

        set_setting(conn, "threshold", 0.55)
        assert get_setting(conn, "threshold") == "0.55"
