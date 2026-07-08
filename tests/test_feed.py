"""
tests/test_feed.py — Mixtape

Regression tests for Issue #2: "Friends Listening Now" must only show
friends who listened during the current calendar day. The original code
used a rolling 24-hour window, so a listen late the previous evening
still showed the next morning; test_yesterday_evening_listen_excluded
fails against that code.
"""

import pytest
from datetime import datetime, timedelta, timezone
from app import create_app, db
from models import User, Song, ListeningEvent, friendships
from services.feed_service import get_friends_listening_now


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
        me = User(username="nova", email="nova@example.com")
        darius = User(username="darius", email="darius@example.com")
        simone = User(username="simone", email="simone@example.com")
        db.session.add_all([me, darius, simone])
        db.session.flush()

        db.session.execute(friendships.insert().values(user_id=me.id, friend_id=darius.id))
        db.session.execute(friendships.insert().values(user_id=me.id, friend_id=simone.id))

        song = Song(title="Track", artist="Artist", shared_by=me.id)
        db.session.add(song)
        db.session.commit()
        yield {"me": me, "darius": darius, "simone": simone, "song": song}


def test_yesterday_evening_listen_excluded(app, seed):
    """A friend whose last listen was late yesterday must not appear today."""
    with app.app_context():
        now = datetime.now(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # One hour before midnight today == late yesterday evening.
        db.session.add(ListeningEvent(
            user_id=seed["darius"].id,
            song_id=seed["song"].id,
            listened_at=midnight - timedelta(hours=1),
        ))
        db.session.commit()

        feed = get_friends_listening_now(seed["me"].id)
        assert [f["friend"]["username"] for f in feed] == []


def test_todays_listen_included(app, seed):
    """A friend who listened earlier today must appear in the feed."""
    with app.app_context():
        now = datetime.now(timezone.utc)
        db.session.add(ListeningEvent(
            user_id=seed["simone"].id,
            song_id=seed["song"].id,
            listened_at=now - timedelta(minutes=30),
        ))
        db.session.commit()

        feed = get_friends_listening_now(seed["me"].id)
        assert [f["friend"]["username"] for f in feed] == ["simone"]
