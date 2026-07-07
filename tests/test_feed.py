"""
tests/test_feed.py — Mixtape

Regression tests for the "Friends Listening Now" recency window (Issue #2).

These tests would have caught Issue #2: with the old RECENT_THRESHOLD of 24
hours, a friend whose only listen was 2 hours ago was surfaced as "listening
now." test_stale_listen_excluded_from_listening_now fails against that version
(the 2-hour-old friend appears). The companion test pins the other side of the
boundary so the window can't simply be shrunk to zero.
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
def two_friends(app):
    """`me` is friends with `pal`; `pal` has shared one song."""
    with app.app_context():
        me = User(username="me", email="me@example.com")
        pal = User(username="pal", email="pal@example.com")
        db.session.add_all([me, pal])
        db.session.flush()

        db.session.execute(friendships.insert().values(user_id=me.id, friend_id=pal.id))
        db.session.execute(friendships.insert().values(user_id=pal.id, friend_id=me.id))

        song = Song(title="Frequencies", artist="Static Era", shared_by=pal.id)
        db.session.add(song)
        db.session.commit()
        yield {"me": me, "pal": pal, "song": song}


def _listen(user, song, minutes_ago):
    now = datetime.now(timezone.utc)
    db.session.add(ListeningEvent(
        user_id=user.id, song_id=song.id,
        listened_at=now - timedelta(minutes=minutes_ago),
    ))
    db.session.commit()


def test_recent_listen_appears_in_listening_now(app, two_friends):
    """A friend who listened 5 minutes ago IS shown as listening now."""
    with app.app_context():
        me, pal, song = two_friends["me"], two_friends["pal"], two_friends["song"]
        _listen(pal, song, minutes_ago=5)

        feed = get_friends_listening_now(me.id)
        assert [f["friend"]["username"] for f in feed] == ["pal"]


def test_stale_listen_excluded_from_listening_now(app, two_friends):
    """
    A friend whose only listen was 2 hours ago is NOT shown as listening now.
    Fails against the buggy 24-hour window (pal would appear).
    """
    with app.app_context():
        me, pal, song = two_friends["me"], two_friends["pal"], two_friends["song"]
        _listen(pal, song, minutes_ago=120)  # 2 hours ago

        feed = get_friends_listening_now(me.id)
        assert feed == []
