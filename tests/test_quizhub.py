import io
import os
import re
import tempfile
import unittest

from app import create_app, game_logic
from app.csv_import import CsvImportError, parse_and_import
from app.extensions import db, socketio
from app.models import Game, Question, Round, ScoreEvent, Team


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

    def test_team_avatar_upload_reuse_and_remove(self):
        game = self._create_game()
        page = self.client.get(f"/games/{game.id}/setup").get_data(as_text=True)
        token = self._csrf(page)
        res = self.client.post(
            f"/games/{game.id}/teams",
            data={
                "name": "Falcons",
                "color": "#8CB0D1",
                "avatar_mode": "image",
                "avatar": (io.BytesIO(b"fake-image"), "falcon.png"),
                "csrf_token": token,
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 302)
        team = Team.query.filter_by(game_id=game.id, name="Falcons").first()
        old_filename = team.avatar_filename
        self.assertIsNotNone(old_filename)
        self.assertTrue(old_filename.endswith("_falcon.png"))
        self.assertTrue(team.avatar_url.startswith("/static/uploads/"))
        self.assertTrue(os.path.exists(os.path.join(self.tmpdir.name, old_filename)))
        self.assertIn(old_filename, self.client.get(f"/games/{game.id}/setup").get_data(as_text=True))

        # Reject an invalid image extension.
        bad = self.client.post(
            f"/games/{game.id}/teams",
            data={
                "name": "Bad",
                "avatar_mode": "image",
                "avatar": (io.BytesIO(b"nope"), "evil.exe"),
                "csrf_token": token,
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(bad.status_code, 302)
        self.assertIsNone(Team.query.filter_by(game_id=game.id, name="Bad").first())

        # Switching an existing team back to a color dot removes the uploaded file.
        res = self.client.post(
            f"/games/{game.id}/teams/{team.id}/edit",
            data={
                "name": "Falcons",
                "color": "#000000",
                "avatar_mode": "color",
                "csrf_token": token,
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 302)
        db.session.refresh(team)
        self.assertIsNone(team.avatar_filename)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir.name, old_filename)))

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

    def test_replay_completed_game_resets_progress(self):
        game = self._create_game()
        team = Team(game_id=game.id, name="Alpha", score=40, order=0)
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0)
        r2 = Round(game_id=game.id, name="R2", type="lightning", order=1)
        db.session.add_all([team, r1, r2])
        db.session.flush()
        q1 = Question(round_id=r1.id, text="Q1", answer="A1", points=10, order=0, status="resolved", used_in_lightning_turn=1)
        q2 = Question(round_id=r2.id, text="Q2", answer="A2", points=20, order=0, status="resolved", used_in_lightning_turn=2)
        db.session.add_all([q1, q2])
        db.session.flush()
        db.session.add(
            ScoreEvent(game_id=game.id, team_id=team.id, question_id=q1.id, round_id=r1.id, event_type="correct", points=10)
        )
        state = game_logic.get_or_create_state(game)
        state.current_round_id = r2.id
        state.current_question_id = q2.id
        state.current_turn_team_id = team.id
        state.question_phase = "revealed"
        state.timer_status = "running"
        state.timer_duration = 30
        state.lightning_team_id = team.id
        state.lightning_correct = 1
        state.lightning_total = 1
        state.lightning_points_earned = 20
        state.lightning_turn_number = 2
        game.status = "completed"
        db.session.commit()

        page = self.client.get(f"/games/{game.id}/control").get_data(as_text=True)
        token = self._csrf(page)
        res = self.client.post(f"/games/{game.id}/replay", data={"csrf_token": token})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith(f"/games/{game.id}/control"))

        db.session.expire_all()
        game = Game.query.get(game.id)
        self.assertEqual(game.status, "active")
        self.assertEqual(Team.query.get(team.id).score, 0)
        for q in (q1, q2):
            q = Question.query.get(q.id)
            self.assertEqual(q.status, "pending")
            self.assertIsNone(q.used_in_lightning_turn)
        self.assertEqual(ScoreEvent.query.filter_by(game_id=game.id).count(), 0)
        state = game.state
        self.assertEqual(state.current_round_id, r1.id)
        self.assertIsNone(state.current_question_id)
        self.assertEqual(state.current_turn_team_id, team.id)
        self.assertEqual(state.question_phase, "idle")
        self.assertEqual(state.timer_status, "stopped")
        self.assertIsNone(state.timer_duration)
        self.assertEqual(state.lightning_turn_number, 0)
        self.assertEqual(state.lightning_correct, 0)
        self.assertIsNone(state.lightning_team_id)

    def test_turn_order_scoring_passing_and_round_reset(self):
        game = self._create_game()
        t1 = Team(game_id=game.id, name="T1", order=0)
        t2 = Team(game_id=game.id, name="T2", order=1)
        t3 = Team(game_id=game.id, name="T3", order=2)
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0)
        r2 = Round(game_id=game.id, name="R2", type="normal", order=1)
        db.session.add_all([t1, t2, t3, r1, r2])
        db.session.flush()
        q1 = Question(round_id=r1.id, text="Q1", answer="A1", points=10, order=0)
        q2 = Question(round_id=r1.id, text="Q2", answer="A2", points=20, order=1)
        q3 = Question(round_id=r1.id, text="Q3", answer="A3", points=30, order=2)
        db.session.add_all([q1, q2, q3])
        db.session.commit()

        state = game_logic.get_or_create_state(game)
        game_logic.select_round(game, state, r1)
        self.assertEqual(state.current_turn_team_id, t1.id)

        game_logic.start_question(game, state, q1)
        game_logic.mark_correct(game, state)
        self.assertEqual(t1.score, 10)
        self.assertEqual(state.question_phase, "revealed")
        self.assertEqual(state.current_turn_team_id, t2.id)

        # Changing round resets the turn to the first team.
        game_logic.select_round(game, state, r2)
        self.assertEqual(state.current_turn_team_id, t1.id)
        game_logic.select_round(game, state, r1)
        self.assertEqual(state.current_turn_team_id, t1.id)

        # Pass moves to the next team in sequence and restarts the timer.
        game_logic.start_question(game, state, q2)
        game_logic.pass_question(game, state)
        self.assertEqual(state.current_turn_team_id, t2.id)
        self.assertEqual(state.question_phase, "active")
        last_event = ScoreEvent.query.filter_by(game_id=game.id, event_type="pass").first()
        self.assertEqual(last_event.team_id, t1.id)

        # Undo restores the team that passed.
        game_logic.undo_last_action(game, state)
        self.assertEqual(state.current_turn_team_id, t1.id)
        self.assertEqual(q2.status, "active")

        game_logic.pass_question(game, state)  # T1 -> T2
        game_logic.pass_question(game, state)  # T2 -> T3
        self.assertEqual(state.current_turn_team_id, t3.id)
        with self.assertRaises(game_logic.GameLogicError):
            game_logic.pass_question(game, state)

        # Incorrect/Reveal awards no points and advances immediately.
        # Passing changed the answerer (T3), but the next question belongs to
        # the team after the one that originally had the turn (T1 -> T2).
        game_logic.reveal_answer(game, state)
        self.assertEqual(t1.score, 10)
        self.assertEqual(state.question_phase, "revealed")
        self.assertEqual(state.current_turn_team_id, t2.id)

        # Undo restores turn to the team that acted.
        game_logic.undo_last_action(game, state)
        self.assertEqual(state.current_turn_team_id, t3.id)

        # Resolving again advances from the original turn owner, and starting
        # the next question preserves that turn instead of resetting it.
        game_logic.reveal_answer(game, state)
        self.assertEqual(state.current_turn_team_id, t2.id)
        game_logic.start_question(game, state, q3)
        self.assertEqual(state.current_turn_team_id, t2.id)
        game_logic.mark_correct(game, state)
        self.assertEqual(t2.score, 30)
        self.assertEqual(state.current_turn_team_id, t3.id)

    def test_resolved_question_advances_turn_for_next_question(self):
        game = self._create_game()
        t1 = Team(game_id=game.id, name="T1", order=0)
        t2 = Team(game_id=game.id, name="T2", order=1)
        t3 = Team(game_id=game.id, name="T3", order=2)
        r1 = Round(game_id=game.id, name="R1", type="normal", order=0)
        db.session.add_all([t1, t2, t3, r1])
        db.session.flush()
        q1 = Question(round_id=r1.id, text="Q1", answer="A1", points=10, order=0)
        q2 = Question(round_id=r1.id, text="Q2", answer="A2", points=10, order=1)
        q3 = Question(round_id=r1.id, text="Q3", answer="A3", points=10, order=2)
        db.session.add_all([q1, q2, q3])
        db.session.commit()

        state = game_logic.get_or_create_state(game)
        game_logic.select_round(game, state, r1)
        self.assertEqual(state.current_turn_team_id, t1.id)

        # Wrong/reveal advances to the next team for the following question.
        game_logic.start_question(game, state, q1)
        self.assertEqual(state.current_turn_team_id, t1.id)
        game_logic.reveal_answer(game, state)
        self.assertEqual(state.current_turn_team_id, t2.id)
        game_logic.start_question(game, state, q2)
        self.assertEqual(state.current_turn_team_id, t2.id)

        # Correct also advances, independent of pass chains on the question.
        game_logic.mark_correct(game, state)
        self.assertEqual(t2.score, 10)
        self.assertEqual(state.current_turn_team_id, t3.id)
        game_logic.start_question(game, state, q3)
        self.assertEqual(state.current_turn_team_id, t3.id)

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
