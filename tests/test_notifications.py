"""
tests/test_notifications.py — Mixtape

Regression tests for notification creation (Issue #4).

These tests would have caught Issue #4: before the fix, rate_song upserted a
Rating but never called create_notification, so the song's sharer was never
notified about a rating. test_rating_notifies_sharer fails against that buggy
version (0 notifications instead of 1).
"""

import pytest
from app import create_app, db
from models import User, Song
from services.notification_service import rate_song, add_to_playlist, get_notifications
from models import Playlist, playlist_entries


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def sharer_and_song(app):
    """A song shared by `sharer`, plus a separate `other` user who can rate it."""
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        other = User(username="other", email="other@example.com")
        db.session.add_all([sharer, other])
        db.session.flush()

        song = Song(title="After Hours", artist="Night City", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "other": other, "song": song}


def test_rating_notifies_sharer(app, sharer_and_song):
    """
    Rating a song shared by someone else creates exactly one notification for
    the sharer. Fails against the buggy rate_song (it created none).
    """
    with app.app_context():
        sharer = sharer_and_song["sharer"]
        other = sharer_and_song["other"]
        song = sharer_and_song["song"]

        assert get_notifications(sharer.id) == []
        rate_song(other.id, song.id, 5)

        notifs = get_notifications(sharer.id)
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"
        assert "other" in notifs[0]["body"]  # the rater's username appears


def test_rating_own_song_does_not_notify(app, sharer_and_song):
    """A user rating their own song must NOT notify themselves (self-guard)."""
    with app.app_context():
        sharer = sharer_and_song["sharer"]
        song = sharer_and_song["song"]

        rate_song(sharer.id, song.id, 4)
        assert get_notifications(sharer.id) == []
