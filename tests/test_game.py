"""Small HTTP integration checks for the two playable match paths."""
import os
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

TEMP_DATABASE = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = str(Path(TEMP_DATABASE.name) / "chess-test.db")
os.environ["SECRET_KEY"] = "test-only-secret-not-for-production"

from app import app, db  # noqa: E402


class ChessGameTests(unittest.TestCase):
    def setUp(self):
        self.white = app.test_client()
        self.black = app.test_client()

    def csrf(self, client):
        client.get("/register")
        with client.session_transaction() as session:
            return session["csrf_token"]

    def register(self, client, name):
        response = client.post("/register", data={"csrf_token": self.csrf(client), "username": name, "password": "StrongPass123"})
        self.assertEqual(response.status_code, 302)

    def make_bot_due(self, game_id):
        with app.app_context():
            db().execute("UPDATE games SET bot_move_due_at=? WHERE id=?", ("2000-01-01T00:00:00.000+00:00", game_id))
            db().commit()

    def test_bot_games_start_and_reply_for_both_colors(self):
        self.register(self.white, "BotTester")
        dashboard = self.white.get("/dashboard")
        self.assertIn(b'Start as White', dashboard.data)
        self.assertIn(b'Start as Black', dashboard.data)
        self.assertIn(b'Find a player', dashboard.data)
        token = self.csrf(self.white)
        start = self.white.post("/quick-play", data={"csrf_token": token, "color": "white"})
        self.assertEqual(start.status_code, 302)
        game_url = start.headers["Location"]
        page = self.white.get(game_url)
        self.assertIn(b'Interactive chess board', page.data)
        self.assertEqual(page.data.count(b'class="board-square '), 64)
        self.assertEqual(page.data.count(b'class="piece"'), 32)
        self.assertIn(b'data-square="e2"', page.data)
        self.assertIn(b'class="piece"', page.data)
        self.assertNotIn(b'window.KNIGHTLY_GAME', page.data)
        self.assertIn("script-src 'self'", page.headers["Content-Security-Policy"])
        embedded = re.search(rb"data-game='([^']+)'", page.data)
        self.assertIsNotNone(embedded)
        self.assertEqual(json.loads(embedded.group(1))["id"], int(start.headers["Location"].split("/")[-1]))
        game_id = game_url.split("/")[-1]
        legal = self.white.get(f"/api/game/{game_id}/legal?from=e2").json["moves"]
        self.assertIn("e2e4", legal)
        moved = self.white.post(f"/api/game/{game_id}/move", json={"uci": "e2e4"}, headers={"X-CSRF-Token": token})
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(len(moved.json["moves"]), 1)
        self.assertEqual(moved.json["turn"], "black")
        with app.app_context():
            due = db().execute("SELECT bot_move_due_at FROM games WHERE id=?", (game_id,)).fetchone()[0]
        remaining = (datetime.fromisoformat(due) - datetime.now(timezone.utc)).total_seconds()
        self.assertGreater(remaining, 0.8)
        self.assertLess(remaining, 2.7)
        self.assertEqual(len(self.white.get(f"/api/game/{game_id}").json["moves"]), 1)
        self.make_bot_due(game_id)
        bot_reply = self.white.get(f"/api/game/{game_id}").json
        self.assertEqual(len(bot_reply["moves"]), 2)
        self.assertEqual(bot_reply["turn"], "white")
        with app.app_context():
            self.assertIsNone(db().execute("SELECT bot_move_due_at FROM games WHERE id=?", (game_id,)).fetchone()[0])
        invalid = self.white.post(f"/api/game/{game_id}/move", json={"uci": "e2e5"}, headers={"X-CSRF-Token": token})
        self.assertEqual(invalid.status_code, 422)

        other = self.white.post("/quick-play", data={"csrf_token": token, "color": "black"})
        other_id = other.headers["Location"].split("/")[-1]
        other_state = self.white.get(f"/api/game/{other_id}").json
        self.assertEqual(other_state["turn"], "white")
        self.assertEqual(len(other_state["moves"]), 0)
        self.make_bot_due(other_id)
        other_state = self.white.get(f"/api/game/{other_id}").json
        self.assertEqual(other_state["turn"], "black")
        self.assertEqual(len(other_state["moves"]), 1)
        resigned = self.white.post(f"/game/{other_id}/resign", data={"csrf_token": token})
        self.assertEqual(resigned.status_code, 302)
        rematch = self.white.post(f"/game/{other_id}/rematch", data={"csrf_token": token})
        self.assertEqual(rematch.status_code, 302)
        rematch_id = rematch.headers["Location"].split("/")[-1]
        rematch_state = self.white.get(f"/api/game/{rematch_id}").json
        self.assertEqual(rematch_state["turn"], "white")
        self.assertEqual(len(rematch_state["moves"]), 0)
        self.make_bot_due(rematch_id)
        rematch_state = self.white.get(f"/api/game/{rematch_id}").json
        self.assertEqual(rematch_state["turn"], "black")
        self.assertEqual(len(rematch_state["moves"]), 1)

    def test_player_challenge_turns_and_access(self):
        self.register(self.white, "AliceTest")
        self.register(self.black, "BobbyTest")
        with app.app_context():
            opponent_id = db().execute("SELECT id FROM users WHERE username='BobbyTest'").fetchone()[0]
            challenge_id_before = db().execute("SELECT COALESCE(MAX(id),0) FROM challenges").fetchone()[0]
        self.assertEqual(self.white.post(f"/challenge/{opponent_id}", data={"csrf_token": self.csrf(self.white)}).status_code, 302)
        challenge_id = challenge_id_before + 1
        accepted = self.black.post(f"/challenge/{challenge_id}/accept", data={"csrf_token": self.csrf(self.black)})
        self.assertEqual(accepted.status_code, 302)
        game_id = accepted.headers["Location"].split("/")[-1]
        self.assertEqual(self.black.get(f"/api/game/{game_id}/legal?from=e7").json["moves"], [])
        self.assertEqual(self.white.post(f"/api/game/{game_id}/move", json={"uci":"e2e4"}, headers={"X-CSRF-Token": self.csrf(self.white)}).status_code, 200)
        self.assertEqual(self.black.get(f"/api/game/{game_id}").json["turn"], "black")
        self.assertIn("e7e5", self.black.get(f"/api/game/{game_id}/legal?from=e7").json["moves"])
        self.assertEqual(self.black.post(f"/api/game/{game_id}/move", json={"uci":"e7e5"}, headers={"X-CSRF-Token": self.csrf(self.black)}).status_code, 200)
        self.assertEqual(len(self.white.get(f"/api/game/{game_id}").json["moves"]), 2)


if __name__ == "__main__":
    unittest.main()
