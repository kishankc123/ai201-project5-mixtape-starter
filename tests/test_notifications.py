"""
tests/test_notifications.py — Mixtape

Regression tests for Issue #4: rating a song must notify the sharer.
The original rate_song() saved the Rating but never created a
notification; test_rating_notifies_sharer fails against that code.
"""

import pytest
from app import create_app, db
from models import User, Song
from services.notification_service import rate_song, get_notifications


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def seed(app):
    with app.app_context():
        sharer = User(username="aaliya", email="aaliya@example.com")
        rater = User(username="kenji", email="kenji@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Shared Song", artist="Some Artist", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_notifies_sharer(app, seed):
    """Rating a shared song creates a notification for its original sharer."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        rate_song(seed["rater"].id, seed["song"].id, 5)

        notifs = get_notifications(sharer_id)
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"
        assert "kenji" in notifs[0]["body"]


def test_rating_own_song_does_not_notify(app, seed):
    """Rating your own song should not create a notification for yourself."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        rate_song(sharer_id, seed["song"].id, 4)
        assert get_notifications(sharer_id) == []
