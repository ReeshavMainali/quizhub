import io
import re
import tempfile
import unittest

from app import create_app, game_logic
from app.csv_import import CsvImportError, parse_and_import
from app.extensions import db, socketio
from app.models import Game, Question, Round, Team


class QuizHubTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "UPLOAD_FOLDER": self.tmpdir.name,
            }
        )
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()
        self.tmpdir.cleanup()

    def _csrf(self, html):
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(m, "CSRF token missing from HTML form")
        return m.group(1)

    def _create_game(self, name="Test Quiz"):
        game = Game(name=name, default_timer=30)
        db.session.add(game)
        db.session.commit()
        return game

    def test_csrf_enforced_on_post(self):
        res = self.client.post("/games", data={"name": "Blocked"})
        self.assertEqual(res.status_code, 400)

        page = self.client.get("/").get_data(as_text=True)
        token = self._csrf(page)
        res = self.client.post("/games", data={"name": "Allowed", "csrf_token": token})
        self.assertEqual(res.status_code, 302)

    def test_add_team_rejects_invalid_color(self):
        game = self._create_game()
        page = self.client.get(f"/games/{game.id}/setup").get_data(as_text=True)
        token = self._csrf(page)
        res = self.client.post(
            f"/games/{game.id}/teams",
            data={
                "name": "Alpha",
                "color": 'red"><img src=x onerror=alert(1)>',
                "csrf_token": token,
            },
        )
        self.assertEqual(res.status_code, 302)
        team = Team.query.filter_by(game_id=game.id).first()
        self.assertTrue(team.color.startswith("#"))
        self.assertEqual(len(team.color), 7)

    def test_csv_import_handles_bad_encoding_and_extra_columns(self):
        game = self._create_game()
        with self.assertRaises(CsvImportError):
            parse_and_import(game, io.BytesIO(b"\xff\xfe\x00\x00"))

        bad_cols = b"round_name,round_type,question,answer\nR1,normal,Q1,A1,extra\n"
        with self.assertRaises(CsvImportError):
            parse_and_import(game, io.BytesIO(bad_cols))

        good = b"round_name,round_type,question,answer,points\nR1,normal,Q1,A1,15\n"
        res = parse_and_import(game, io.BytesIO(good))
        self.assertEqual(res, {"rounds_created": 1, "questions_created": 1})

    def test_move_round_after_delete_no_order_collision(self):
        game = self._create_game()
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0)
        r2 = Round(game_id=game.id, name="R2", type="normal", order=1)
        r3 = Round(game_id=game.id, name="R3", type="normal", order=2)
        db.session.add_all([r1, r2, r3])
        db.session.commit()

        page = self.client.get(f"/games/{game.id}/setup").get_data(as_text=True)
        token = self._csrf(page)
        self.client.post(f"/games/{game.id}/rounds/{r2.id}/delete", data={"csrf_token": token})
        self.client.post(
            f"/games/{game.id}/rounds",
            data={"name": "R4", "type": "normal", "csrf_token": token},
        )
        r4 = Round.query.filter_by(game_id=game.id, name="R4").first()
        self.assertEqual(r4.order, 3)

        self.client.post(
            f"/games/{game.id}/rounds/{r4.id}/move",
            data={"direction": "up", "csrf_token": token},
        )
        rounds = sorted(Game.query.get(game.id).rounds, key=lambda r: r.order)
        self.assertEqual([r.name for r in rounds], ["R1", "R4", "R3"])

    def test_switch_question_and_undo_across_rounds(self):
        game = self._create_game()
        t1 = Team(game_id=game.id, name="T1", order=0)
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0)
        r2 = Round(game_id=game.id, name="R2", type="normal", order=1)
        db.session.add_all([t1, r1, r2])
        db.session.flush()
        q1 = Question(round_id=r1.id, text="Q1", answer="A1", points=10, order=0)
        q2 = Question(round_id=r1.id, text="Q2", answer="A2", points=20, order=1)
        db.session.add_all([q1, q2])
        db.session.commit()

        state = game_logic.get_or_create_state(game)
        game_logic.start_question(game, state, q1)
        # Switch to q2 before resolving q1 -> q1 should return to pending
        game_logic.start_question(game, state, q2)
        self.assertEqual(q1.status, "pending")
        self.assertEqual(q2.status, "active")

        game_logic.mark_correct(game, state, t1)
        self.assertEqual(t1.score, 20)
        with self.assertRaises(game_logic.GameLogicError):
            game_logic.mark_correct(game, state, t1)

        game_logic.select_round(game, state, r2)
        game_logic.undo_last_action(game, state)
        self.assertEqual(t1.score, 0)
        self.assertEqual(state.current_round_id, r1.id)
        self.assertEqual(state.current_question_id, q2.id)
        self.assertEqual(q2.status, "active")

    def test_resume_timer_from_zero_does_not_reset_duration(self):
        game = self._create_game()
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0, timer_seconds=15)
        db.session.add(r1)
        db.session.flush()
        q1 = Question(round_id=r1.id, text="Q1", answer="A1", points=10, order=0)
        db.session.add(q1)
        db.session.commit()

        state = game_logic.get_or_create_state(game)
        game_logic.start_question(game, state, q1)
        state.timer_status = "paused"
        state.timer_remaining_at_pause = 0
        db.session.commit()

        game_logic.resume_timer(state)
        self.assertEqual(state.timer_duration, 0)
        self.assertEqual(game_logic.compute_timer_remaining(state), 0)

    def test_lightning_turn_validation_and_interruption(self):
        game = self._create_game()
        t1 = Team(game_id=game.id, name="T1", order=0)
        r1 = Round(game_id=game.id, name="L1", type="lightning", order=0)
        r2 = Round(game_id=game.id, name="N1", type="normal", order=1)
        db.session.add_all([t1, r1, r2])
        db.session.flush()
        q1 = Question(round_id=r1.id, text="LQ1", answer="A1", points=10, order=0)
        q2 = Question(round_id=r1.id, text="LQ2", answer="A2", points=10, order=1)
        db.session.add_all([q1, q2])
        db.session.commit()

        sio = socketio.test_client(self.app)
        sio.emit("start_lightning_turn", {"game_id": game.id, "round_id": r1.id, "team_id": t1.id, "count": -1})
        err = [m for m in sio.get_received() if m["name"] == "action_error"]
        self.assertTrue(err)

        state = game_logic.get_or_create_state(game)
        game_logic.start_lightning_turn(game, state, r1, t1, 2)
        game_logic.lightning_mark(game, state, True)
        # Interrupt before q2 is answered by switching round
        game_logic.select_round(game, state, r2)
        self.assertEqual(q1.status, "resolved")
        self.assertEqual(q2.status, "pending")
        self.assertIsNone(q2.used_in_lightning_turn)


if __name__ == "__main__":
    unittest.main()
