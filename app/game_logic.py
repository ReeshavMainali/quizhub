from .extensions import db
from .models import GameState, Question, ScoreEvent, Round, utcnow_naive


class GameLogicError(Exception):
    pass


def ordered_teams(game):
    return sorted(game.teams, key=lambda t: (t.order, t.id))


def _first_turn_team_id(game):
    teams = ordered_teams(game)
    return teams[0].id if teams else None


def _next_turn_team_id(game, current_team_id):
    teams = ordered_teams(game)
    if not teams:
        return None
    team_ids = [t.id for t in teams]
    if current_team_id in team_ids:
        return teams[(team_ids.index(current_team_id) + 1) % len(teams)].id
    return teams[0].id


def ensure_turn(game, state):
    team_ids = {t.id for t in game.teams}
    if state.current_turn_team_id not in team_ids:
        state.current_turn_team_id = _first_turn_team_id(game)
    return state.current_turn_team_id


def advance_turn(game, state):
    ensure_turn(game, state)
    state.current_turn_team_id = _next_turn_team_id(game, state.current_turn_team_id)
    return state.current_turn_team_id


def current_turn_team(game, state):
    ensure_turn(game, state)
    return next((t for t in game.teams if t.id == state.current_turn_team_id), None)


def _passed_team_ids(game, question_id):
    if not question_id:
        return set()
    events = ScoreEvent.query.filter_by(
        game_id=game.id,
        question_id=question_id,
        event_type="pass",
        reversed=False,
    ).all()
    return {e.team_id for e in events if e.team_id is not None}


def _question_owner_team_id(game, question, fallback_team_id):
    """Team whose turn it was when this question started.

    Passes change the active answerer for the current question, but the outer
    turn rotation advances from the team that started the question. The first
    pass event records that team.
    """
    if question and question.id:
        first_pass = (
            ScoreEvent.query.filter_by(
                game_id=game.id,
                question_id=question.id,
                event_type="pass",
                reversed=False,
            )
            .order_by(ScoreEvent.id.asc())
            .first()
        )
        if first_pass and first_pass.team_id is not None:
            return first_pass.team_id
    return fallback_team_id


def _advance_after_resolved_question(game, state, question, acting_team_id):
    owner_id = _question_owner_team_id(game, question, acting_team_id)
    state.current_turn_team_id = _next_turn_team_id(game, owner_id)
    return state.current_turn_team_id


def get_or_create_state(game):
    if game.state:
        state = game.state
        team_ids = {t.id for t in game.teams}
        if state.current_turn_team_id not in team_ids and game.teams:
            state.current_turn_team_id = _first_turn_team_id(game)
            db.session.commit()
        return state
    state = GameState(game_id=game.id)
    if game.teams:
        state.current_turn_team_id = _first_turn_team_id(game)
    db.session.add(state)
    db.session.commit()
    return state


def compute_timer_remaining(state):
    if state.timer_duration is None:
        return None
    if state.timer_status == "running" and state.timer_started_at:
        elapsed = (utcnow_naive() - state.timer_started_at).total_seconds()
        remaining = state.timer_duration - elapsed
        return max(0, round(remaining))
    if state.timer_status == "paused" and state.timer_remaining_at_pause is not None:
        return state.timer_remaining_at_pause
    return state.timer_duration


def _start_timer(state, duration):
    state.timer_duration = duration
    state.timer_started_at = utcnow_naive()
    state.timer_status = "running"
    state.timer_remaining_at_pause = None


def _release_active_question(state):
    """Reset any currently active (unresolved) question back to pending."""
    q = state.current_question
    if q and q.status == "active":
        q.status = "pending"


def _release_unused_lightning_pool(state):
    """Return unplayed questions from an interrupted lightning turn back to the pool."""
    if not state.lightning_turn_number:
        return
    unplayed = (
        Question.query.join(Round)
        .filter(
            Round.game_id == state.game_id,
            Question.used_in_lightning_turn == state.lightning_turn_number,
            Question.status != "resolved",
        )
        .all()
    )
    for q in unplayed:
        q.status = "pending"
        q.used_in_lightning_turn = None


def select_round(game, state, round_obj):
    if round_obj.game_id != game.id:
        raise GameLogicError("That round does not belong to this game.")
    _release_active_question(state)
    _release_unused_lightning_pool(state)
    state.current_round_id = round_obj.id
    state.current_question_id = None
    state.current_turn_team_id = _first_turn_team_id(game)
    state.question_phase = "idle"
    state.timer_status = "stopped"
    state.timer_started_at = None
    state.timer_duration = None
    state.timer_remaining_at_pause = None
    state.lightning_team_id = None
    state.lightning_correct = 0
    state.lightning_total = 0
    state.lightning_points_earned = 0
    db.session.commit()


def reset_game_for_replay(game, state):
    """Reset scores, questions, events, and live state so a completed game can be played again."""
    rounds = sorted(game.rounds, key=lambda r: (r.order, r.id))
    if not rounds:
        raise GameLogicError("Add at least one round before replaying.")
    if not game.teams:
        raise GameLogicError("Add at least one team before replaying.")

    for team in game.teams:
        team.score = 0
    for round_obj in game.rounds:
        for question in round_obj.questions:
            question.status = "pending"
            question.used_in_lightning_turn = None

    ScoreEvent.query.filter_by(game_id=game.id).delete(synchronize_session=False)

    state.current_round_id = rounds[0].id
    state.current_question_id = None
    state.current_turn_team_id = _first_turn_team_id(game)
    state.timer_duration = None
    state.timer_started_at = None
    state.timer_status = "stopped"
    state.timer_remaining_at_pause = None
    state.question_phase = "idle"
    state.lightning_team_id = None
    state.lightning_correct = 0
    state.lightning_total = 0
    state.lightning_points_earned = 0
    state.lightning_turn_number = 0
    game.status = "active"
    db.session.commit()


def start_question(game, state, question):
    if question.round.game_id != game.id:
        raise GameLogicError("That question does not belong to this game.")
    if question.status == "resolved":
        raise GameLogicError("That question has already been played.")
    if state.current_question_id != question.id:
        _release_active_question(state)
    ensure_turn(game, state)
    round_obj = question.round
    _start_timer(state, round_obj.effective_timer())
    state.current_question_id = question.id
    state.current_round_id = round_obj.id
    state.question_phase = "active"
    question.status = "active"
    db.session.commit()


def next_pending_question(round_obj, exclude_lightning=True):
    q = (
        Question.query.filter_by(round_id=round_obj.id, status="pending")
        .filter(Question.used_in_lightning_turn.is_(None) if exclude_lightning else True)
        .order_by(Question.order)
        .first()
    )
    return q


def pause_timer(state):
    if state.timer_status == "running":
        state.timer_remaining_at_pause = compute_timer_remaining(state)
        state.timer_status = "paused"
        db.session.commit()


def resume_timer(state):
    if state.timer_status == "paused":
        if state.timer_remaining_at_pause is not None:
            state.timer_duration = state.timer_remaining_at_pause
        state.timer_started_at = utcnow_naive()
        state.timer_status = "running"
        state.timer_remaining_at_pause = None
        db.session.commit()


def restart_timer(state):
    round_obj = state.current_round
    if round_obj and state.question_phase == "active":
        _start_timer(state, round_obj.effective_timer())
        db.session.commit()


def mark_correct(game, state, team=None):
    question = state.current_question
    if not question or state.question_phase != "active" or question.status == "resolved":
        raise GameLogicError("No active question to score.")
    if team is None:
        team = current_turn_team(game, state)
    elif team.game_id != game.id:
        raise GameLogicError("That team does not belong to this game.")
    if not team:
        raise GameLogicError("No team is currently on turn.")
    state.current_turn_team_id = team.id
    team.score += question.points
    question.status = "resolved"
    state.question_phase = "revealed"
    state.timer_status = "stopped"
    event = ScoreEvent(
        game_id=game.id, team_id=team.id, question_id=question.id,
        round_id=question.round_id, event_type="correct", points=question.points,
    )
    db.session.add(event)
    _advance_after_resolved_question(game, state, question, team.id)
    db.session.commit()


def pass_question(game, state, target_team=None):
    question = state.current_question
    if not question or state.question_phase != "active" or question.status == "resolved":
        raise GameLogicError("No active question to pass.")
    teams = ordered_teams(game)
    if len(teams) < 2:
        raise GameLogicError("At least two teams are needed to pass.")
    current = current_turn_team(game, state)
    if not current:
        raise GameLogicError("No team is currently on turn.")

    passed_ids = _passed_team_ids(game, question.id)
    team_ids = [t.id for t in teams]
    start = team_ids.index(current.id)
    next_team = None
    for step in range(1, len(teams)):
        candidate = teams[(start + step) % len(teams)]
        if candidate.id not in passed_ids and candidate.id != current.id:
            next_team = candidate
            break
    if not next_team:
        raise GameLogicError("All teams have had a chance to answer — reveal the answer.")

    state.current_turn_team_id = next_team.id
    _start_timer(state, question.round.effective_timer())
    state.question_phase = "active"
    event = ScoreEvent(
        game_id=game.id, team_id=current.id, question_id=question.id,
        round_id=question.round_id, event_type="pass", points=0,
    )
    db.session.add(event)
    db.session.commit()


def reveal_answer(game, state):
    question = state.current_question
    if not question or state.question_phase != "active" or question.status == "resolved":
        raise GameLogicError("No active question to reveal.")
    team = current_turn_team(game, state)
    if not team:
        raise GameLogicError("No team is currently on turn.")
    question.status = "resolved"
    state.question_phase = "revealed"
    state.timer_status = "stopped"
    event = ScoreEvent(
        game_id=game.id, team_id=team.id, question_id=question.id,
        round_id=question.round_id, event_type="reveal", points=0,
    )
    db.session.add(event)
    _advance_after_resolved_question(game, state, question, team.id)
    db.session.commit()


# ---------------------------------------------------------------- lightning

def start_lightning_turn(game, state, round_obj, team, count):
    if round_obj.type != "lightning":
        raise GameLogicError("That round is not a lightning round.")
    if count < 1:
        raise GameLogicError("Lightning turn must include at least 1 question.")
    _release_active_question(state)
    _release_unused_lightning_pool(state)
    pool = (
        Question.query.filter_by(round_id=round_obj.id, status="pending")
        .filter(Question.used_in_lightning_turn.is_(None))
        .order_by(Question.order)
        .limit(count)
        .all()
    )
    if not pool:
        raise GameLogicError("No unused questions left in this round for a lightning turn.")

    turn_number = state.lightning_turn_number + 1
    for q in pool:
        q.used_in_lightning_turn = turn_number

    state.lightning_turn_number = turn_number
    state.lightning_team_id = team.id
    state.current_turn_team_id = team.id
    state.lightning_correct = 0
    state.lightning_total = len(pool)
    state.lightning_points_earned = 0
    state.current_round_id = round_obj.id
    db.session.commit()

    first = pool[0]
    start_question(game, state, first)
    return len(pool)


def lightning_mark(game, state, correct):
    question = state.current_question
    if (
        not question
        or state.question_phase != "active"
        or question.status == "resolved"
        or question.used_in_lightning_turn != state.lightning_turn_number
    ):
        raise GameLogicError("No active lightning question to mark.")
    team = state.lightning_team
    if not team:
        raise GameLogicError("Lightning team is missing.")
    question.status = "resolved"

    if correct:
        team.score += question.points
        state.lightning_correct += 1
        state.lightning_points_earned += question.points
        event_type = "lightning_correct"
        points = question.points
    else:
        event_type = "lightning_incorrect"
        points = 0

    event = ScoreEvent(
        game_id=game.id, team_id=team.id, question_id=question.id,
        round_id=question.round_id, event_type=event_type, points=points,
    )
    db.session.add(event)
    db.session.commit()

    nxt = (
        Question.query.filter_by(
            round_id=question.round_id,
            used_in_lightning_turn=state.lightning_turn_number,
            status="pending",
        )
        .order_by(Question.order)
        .first()
    )
    if nxt:
        start_question(game, state, nxt)
        return {"turn_complete": False}
    else:
        state.current_question_id = None
        state.question_phase = "lightning_turn_complete"
        state.timer_status = "stopped"
        advance_turn(game, state)
        db.session.commit()
        return {"turn_complete": True}


# -------------------------------------------------------------------- undo

def undo_last_action(game, state):
    last = (
        ScoreEvent.query.filter_by(game_id=game.id, reversed=False)
        .order_by(ScoreEvent.id.desc())
        .first()
    )
    if not last:
        return None

    last.reversed = True
    if last.team_id and last.points:
        team = last.team
        if team:
            team.score = max(0, team.score - last.points)

    if last.question_id:
        q = Question.query.get(last.question_id)
        if q:
            if state.current_question_id != q.id:
                _release_active_question(state)
            q.status = "active"
            state.current_round_id = q.round_id
            state.current_question_id = q.id
            state.question_phase = "active"

            if last.event_type in ("lightning_correct", "lightning_incorrect"):
                if q.used_in_lightning_turn:
                    state.lightning_turn_number = q.used_in_lightning_turn
                    turn_qs = Question.query.filter_by(
                        round_id=q.round_id,
                        used_in_lightning_turn=q.used_in_lightning_turn,
                    ).all()
                    state.lightning_total = len(turn_qs)
                    turn_q_ids = [tq.id for tq in turn_qs]
                    turn_correct_events = (
                        ScoreEvent.query.filter(
                            ScoreEvent.game_id == game.id,
                            ScoreEvent.question_id.in_(turn_q_ids),
                            ScoreEvent.event_type == "lightning_correct",
                            ScoreEvent.reversed.is_(False),
                        ).all()
                        if turn_q_ids
                        else []
                    )
                    state.lightning_correct = len(turn_correct_events)
                    state.lightning_points_earned = sum(e.points for e in turn_correct_events)
                elif last.event_type == "lightning_correct":
                    state.lightning_correct = max(0, state.lightning_correct - 1)
                    state.lightning_points_earned = max(0, state.lightning_points_earned - last.points)
                state.lightning_team_id = last.team_id or state.lightning_team_id
                state.current_turn_team_id = state.lightning_team_id
            elif last.team_id is not None:
                state.current_turn_team_id = last.team_id

            ensure_turn(game, state)
            _start_timer(state, q.round.effective_timer())

    db.session.commit()
    return last


# ------------------------------------------------------------- serializing

def serialize_state(game, state, include_answer):
    round_obj = state.current_round
    question = state.current_question
    teams_sorted = sorted(game.teams, key=lambda t: t.score, reverse=True)
    turn_order = ordered_teams(game)
    turn_ids = {t.id for t in turn_order}
    turn_team_id = state.current_turn_team_id if state.current_turn_team_id in turn_ids else (
        turn_order[0].id if turn_order else None
    )
    next_turn_team_id = _next_turn_team_id(game, turn_team_id) if turn_order else None
    can_pass = False
    if question and state.question_phase == "active" and len(turn_order) >= 2:
        passed_ids = _passed_team_ids(game, question.id)
        can_pass = any(t.id != turn_team_id and t.id not in passed_ids for t in turn_order)

    data = {
        "game_id": game.id,
        "game_name": game.name,
        "status": game.status,
        "phase": state.question_phase,
        "rounds": [
            {"id": r.id, "name": r.name, "type": r.type, "is_current": round_obj is not None and r.id == round_obj.id}
            for r in sorted(game.rounds, key=lambda x: x.order)
        ],
        "round": round_obj.to_dict() if round_obj else None,
        "question": (question.to_host_dict() if include_answer else question.to_public_dict())
        if question else None,
        "timer": {
            "duration": state.timer_duration,
            "remaining": compute_timer_remaining(state),
            "status": state.timer_status,
        },
        "teams": [t.to_dict() for t in teams_sorted],
        "current_turn_team_id": turn_team_id,
        "next_turn_team_id": next_turn_team_id,
        "can_pass": can_pass,
        "lightning": None,
    }

    if round_obj and round_obj.type == "lightning" and state.lightning_team_id:
        data["lightning"] = {
            "team": state.lightning_team.to_dict() if state.lightning_team else None,
            "correct": state.lightning_correct,
            "total": state.lightning_total,
            "points_earned": state.lightning_points_earned,
        }

    if round_obj:
        data["board"] = [
            {
                "id": q.id,
                "number": idx + 1,
                "status": q.status,
                "is_current": question is not None and q.id == question.id,
            }
            for idx, q in enumerate(sorted(round_obj.questions, key=lambda x: x.order))
        ]

    if include_answer and round_obj:
        data["round_questions"] = [
            {
                "id": q.id,
                "number": idx + 1,
                "text": q.text[:80] + ("…" if len(q.text) > 80 else ""),
                "points": q.points,
                "status": q.status,
                "is_current": question is not None and q.id == question.id,
            }
            for idx, q in enumerate(sorted(round_obj.questions, key=lambda x: x.order))
        ]

    return data
