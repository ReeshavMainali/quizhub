import os
import uuid
from flask import (
    Blueprint, render_template, request, redirect, url_for, flash, jsonify,
    current_app, abort, Response
)
from werkzeug.utils import secure_filename

from .extensions import db
from .models import Game, Team, Round, Question, ScoreEvent, TEAM_COLORS, ROUND_TYPES
from .csv_import import parse_and_import, CsvImportError
from . import game_logic

bp = Blueprint("main", __name__)

IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp"}
AUDIO_EXTS = {"mp3", "wav", "ogg", "m4a"}


def _ext(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _save_upload(file_storage, allowed_exts):
    if not file_storage or not file_storage.filename:
        return None
    ext = _ext(file_storage.filename)
    if ext not in allowed_exts:
        raise ValueError(f"Unsupported file type: .{ext}")
    stem = secure_filename(file_storage.filename.rsplit(".", 1)[0]) or "media"
    filename = f"{uuid.uuid4().hex}_{stem}.{ext}"
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], filename)
    file_storage.save(path)
    return filename


def _delete_upload(filename):
    if not filename:
        return
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], os.path.basename(filename))
    try:
        os.remove(path)
    except OSError:
        pass


def _parse_bounded_int(raw, default=None, min_val=None, max_val=None, field_name="Value"):
    s = (raw or "").strip()
    if not s:
        return default
    try:
        val = int(s)
    except ValueError:
        raise ValueError(f"{field_name} must be a whole number.")
    if min_val is not None and val < min_val:
        raise ValueError(f"{field_name} must be at least {min_val}.")
    if max_val is not None and val > max_val:
        raise ValueError(f"{field_name} must be at most {max_val}.")
    return val


def _clear_state_for_question(state, question_id):
    if state and state.current_question_id == question_id:
        state.current_question_id = None
        state.current_turn_team_id = None
        state.question_phase = "idle"
        state.timer_status = "stopped"
        state.timer_duration = None
        state.timer_started_at = None
        state.timer_remaining_at_pause = None


# --------------------------------------------------------------- dashboard

@bp.route("/")
def dashboard():
    games = Game.query.order_by(Game.created_at.desc()).all()
    return render_template("dashboard.html", games=games)


@bp.route("/games", methods=["POST"])
def create_game():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Give the game a name.", "error")
        return redirect(url_for("main.dashboard"))
    try:
        default_timer = _parse_bounded_int(
            request.form.get("default_timer"), default=30, min_val=5, max_val=300, field_name="Default timer"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.dashboard"))
    game = Game(name=name, default_timer=default_timer)
    db.session.add(game)
    db.session.commit()
    return redirect(url_for("main.game_setup", game_id=game.id))


@bp.route("/games/<int:game_id>/delete", methods=["POST"])
def delete_game(game_id):
    game = Game.query.get_or_404(game_id)
    media_files = [
        fn
        for r in game.rounds
        for q in r.questions
        for fn in (q.image_filename, q.audio_filename)
        if fn
    ]
    media_files.extend(t.avatar_filename for t in game.teams if t.avatar_filename)
    db.session.delete(game)
    db.session.commit()
    for fn in media_files:
        _delete_upload(fn)
    flash(f"Deleted '{game.name}'.", "info")
    return redirect(url_for("main.dashboard"))


@bp.route("/games/<int:game_id>/edit")
def edit_game(game_id):
    game = Game.query.get_or_404(game_id)
    return render_template("edit_game.html", game=game)


@bp.route("/games/<int:game_id>/edit", methods=["POST"])
def update_game(game_id):
    game = Game.query.get_or_404(game_id)
    name = request.form.get("name", "").strip()
    if not name:
        flash("Game name can't be empty.", "error")
        return redirect(url_for("main.edit_game", game_id=game.id))
    try:
        default_timer = _parse_bounded_int(
            request.form.get("default_timer"), default=game.default_timer,
            min_val=5, max_val=300, field_name="Default timer"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.edit_game", game_id=game.id))
    game.name = name
    game.default_timer = default_timer
    db.session.commit()
    flash("Game updated.", "success")
    return redirect(url_for("main.dashboard"))


# ------------------------------------------------------------------ setup

@bp.route("/games/<int:game_id>/setup")
def game_setup(game_id):
    game = Game.query.get_or_404(game_id)
    return render_template(
        "game_setup.html", game=game, team_colors=TEAM_COLORS, round_types=ROUND_TYPES
    )


@bp.route("/games/<int:game_id>/teams", methods=["POST"])
def add_team(game_id):
    game = Game.query.get_or_404(game_id)
    name = request.form.get("name", "").strip()
    color = request.form.get("color", TEAM_COLORS[0])
    if color not in TEAM_COLORS:
        color = TEAM_COLORS[0]
    if not name:
        flash("Team name can't be empty.", "error")
        return redirect(url_for("main.game_setup", game_id=game.id))

    avatar_mode = request.form.get("avatar_mode", "color")
    avatar_filename = None
    if avatar_mode == "image":
        avatar_file = request.files.get("avatar")
        if not avatar_file or not avatar_file.filename:
            flash("Choose a display picture or switch back to color dot.", "error")
            return redirect(url_for("main.game_setup", game_id=game.id))
        try:
            avatar_filename = _save_upload(avatar_file, IMAGE_EXTS)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("main.game_setup", game_id=game.id))

    next_order = max((t.order for t in game.teams), default=-1) + 1
    team = Team(
        game_id=game.id,
        name=name,
        color=color,
        order=next_order,
        avatar_filename=avatar_filename,
    )
    db.session.add(team)
    db.session.commit()
    return redirect(url_for("main.game_setup", game_id=game.id))


@bp.route("/games/<int:game_id>/teams/<int:team_id>/delete", methods=["POST"])
def delete_team(game_id, team_id):
    team = Team.query.filter_by(id=team_id, game_id=game_id).first_or_404()
    state = team.game.state
    if state:
        if state.current_turn_team_id == team.id:
            state.current_turn_team_id = None
        if state.lightning_team_id == team.id:
            # Return the interrupted turn's unplayed questions to the pool and
            # clear the lightning turn so the round is not left stuck.
            game_logic._release_active_question(state)
            game_logic._release_unused_lightning_pool(state)
            state.lightning_team_id = None
            state.lightning_correct = 0
            state.lightning_total = 0
            state.lightning_points_earned = 0
            if state.question_phase in ("active", "revealed", "lightning_turn_complete"):
                state.current_question_id = None
                state.question_phase = "idle"
            state.timer_status = "stopped"
            state.timer_duration = None
            state.timer_started_at = None
            state.timer_remaining_at_pause = None
    ScoreEvent.query.filter_by(team_id=team.id).update({"team_id": None})
    avatar_filename = team.avatar_filename
    db.session.delete(team)
    db.session.commit()
    _delete_upload(avatar_filename)
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/teams/<int:team_id>/edit", methods=["GET", "POST"])
def edit_team(game_id, team_id):
    team = Team.query.filter_by(id=team_id, game_id=game_id).first_or_404()
    if request.method == "GET":
        return render_template("edit_team.html", game=team.game, team=team, team_colors=TEAM_COLORS)

    name = request.form.get("name", "").strip()
    color = request.form.get("color", TEAM_COLORS[0])
    if not name:
        flash("Team name can't be empty.", "error")
        return redirect(url_for("main.edit_team", game_id=game_id, team_id=team_id))

    avatar_mode = request.form.get("avatar_mode", "color")
    old_avatar = team.avatar_filename
    old_to_delete = None
    if avatar_mode == "image":
        avatar_file = request.files.get("avatar")
        if avatar_file and avatar_file.filename:
            try:
                new_avatar = _save_upload(avatar_file, IMAGE_EXTS)
            except ValueError as e:
                flash(str(e), "error")
                return redirect(url_for("main.edit_team", game_id=game_id, team_id=team_id))
            team.avatar_filename = new_avatar
            if old_avatar and old_avatar != new_avatar:
                old_to_delete = old_avatar
        elif not old_avatar:
            flash("Choose a display picture or switch back to color dot.", "error")
            return redirect(url_for("main.edit_team", game_id=game_id, team_id=team_id))
    else:
        team.avatar_filename = None
        if old_avatar:
            old_to_delete = old_avatar

    team.name = name
    if color in TEAM_COLORS:
        team.color = color
    db.session.commit()
    _delete_upload(old_to_delete)
    flash("Team updated.", "success")
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/rounds", methods=["POST"])
def add_round(game_id):
    game = Game.query.get_or_404(game_id)
    name = request.form.get("name", "").strip()
    rtype = request.form.get("type", "normal")

    if not name:
        flash("Round name can't be empty.", "error")
        return redirect(url_for("main.game_setup", game_id=game.id))
    if rtype not in ROUND_TYPES:
        abort(400)

    try:
        timer_seconds = _parse_bounded_int(
            request.form.get("timer_seconds"), default=None, min_val=5, max_val=300, field_name="Timer override"
        )
        turn_size = _parse_bounded_int(
            request.form.get("lightning_turn_size"), default=6, min_val=1, max_val=20, field_name="Lightning turn size"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.game_setup", game_id=game.id))

    next_order = max((r.order for r in game.rounds), default=-1) + 1
    round_obj = Round(
        game_id=game.id,
        name=name,
        type=rtype,
        order=next_order,
        timer_seconds=timer_seconds,
        lightning_turn_size=turn_size,
    )
    db.session.add(round_obj)
    db.session.commit()
    return redirect(url_for("main.game_setup", game_id=game.id))


@bp.route("/games/<int:game_id>/rounds/<int:round_id>/delete", methods=["POST"])
def delete_round(game_id, round_id):
    round_obj = Round.query.filter_by(id=round_id, game_id=game_id).first_or_404()
    media_files = [
        fn for q in round_obj.questions for fn in (q.image_filename, q.audio_filename) if fn
    ]
    q_ids = [q.id for q in round_obj.questions]
    state = round_obj.game.state
    if state:
        if state.current_question_id in q_ids:
            _clear_state_for_question(state, state.current_question_id)
        if state.current_round_id == round_obj.id:
            state.current_round_id = None
            state.current_question_id = None
            state.current_turn_team_id = None
            state.question_phase = "idle"
            state.timer_status = "stopped"
            state.timer_duration = None
            state.timer_started_at = None
            state.timer_remaining_at_pause = None
            state.lightning_team_id = None
            state.lightning_correct = 0
            state.lightning_total = 0
            state.lightning_points_earned = 0
    if q_ids:
        ScoreEvent.query.filter(ScoreEvent.question_id.in_(q_ids)).update(
            {"question_id": None}, synchronize_session=False
        )
    ScoreEvent.query.filter_by(round_id=round_obj.id).update({"round_id": None})
    db.session.delete(round_obj)
    db.session.commit()
    for fn in media_files:
        _delete_upload(fn)
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/rounds/<int:round_id>/move", methods=["POST"])
def move_round(game_id, round_id):
    game = Game.query.get_or_404(game_id)
    round_obj = Round.query.filter_by(id=round_id, game_id=game_id).first_or_404()
    direction = request.form.get("direction")
    if direction not in ("up", "down"):
        abort(400)
    rounds = sorted(game.rounds, key=lambda r: (r.order, r.id))
    for i, r in enumerate(rounds):
        r.order = i
    idx = rounds.index(round_obj)
    swap_idx = idx - 1 if direction == "up" else idx + 1
    if 0 <= swap_idx < len(rounds):
        rounds[idx].order, rounds[swap_idx].order = rounds[swap_idx].order, rounds[idx].order
    db.session.commit()
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/rounds/<int:round_id>/edit", methods=["GET", "POST"])
def edit_round(game_id, round_id):
    round_obj = Round.query.filter_by(id=round_id, game_id=game_id).first_or_404()
    if request.method == "GET":
        return render_template("edit_round.html", game=round_obj.game, round=round_obj, round_types=ROUND_TYPES)

    name = request.form.get("name", "").strip()
    rtype = request.form.get("type", "normal")

    if not name:
        flash("Round name can't be empty.", "error")
        return redirect(url_for("main.edit_round", game_id=game_id, round_id=round_id))
    if rtype not in ROUND_TYPES:
        abort(400)

    try:
        timer_seconds = _parse_bounded_int(
            request.form.get("timer_seconds"), default=None, min_val=5, max_val=300, field_name="Timer override"
        )
        turn_size = _parse_bounded_int(
            request.form.get("lightning_turn_size"), default=6, min_val=1, max_val=20, field_name="Lightning turn size"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.edit_round", game_id=game_id, round_id=round_id))

    old_type = round_obj.type
    round_obj.name = name
    round_obj.type = rtype
    round_obj.timer_seconds = timer_seconds
    round_obj.lightning_turn_size = turn_size

    if old_type == "lightning" and rtype != "lightning":
        # Free questions tagged by earlier lightning turns so they are playable
        # in the converted round.
        for q in round_obj.questions:
            q.used_in_lightning_turn = None
        state = round_obj.game.state
        if state and state.current_round_id == round_obj.id:
            state.lightning_team_id = None
            state.lightning_correct = 0
            state.lightning_total = 0
            state.lightning_points_earned = 0
            if state.question_phase == "lightning_turn_complete":
                state.question_phase = "idle"
    elif old_type != "lightning" and rtype == "lightning":
        # A normal question that is already on screen cannot be marked by the
        # lightning controls, so clear it (an active question returns to pending).
        state = round_obj.game.state
        if (
            state
            and state.current_round_id == round_obj.id
            and state.question_phase in ("active", "revealed")
        ):
            game_logic._release_active_question(state)
            state.current_question_id = None
            state.question_phase = "idle"
            state.timer_status = "stopped"
            state.timer_duration = None
            state.timer_started_at = None
            state.timer_remaining_at_pause = None

    db.session.commit()
    flash("Round updated.", "success")
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/rounds/<int:round_id>/questions", methods=["POST"])
def add_question(game_id, round_id):
    round_obj = Round.query.filter_by(id=round_id, game_id=game_id).first_or_404()
    text = request.form.get("text", "").strip()
    answer = request.form.get("answer", "").strip()
    choices = [request.form.get(f"choice_{c}", "").strip() for c in ("a", "b", "c", "d")]
    choices = [c for c in choices if c] or None

    if not text or not answer:
        flash("Question and answer are required.", "error")
        return redirect(url_for("main.game_setup", game_id=game_id))

    try:
        points = _parse_bounded_int(
            request.form.get("points"), default=10, min_val=1, max_val=1000, field_name="Points"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.game_setup", game_id=game_id))

    next_order = max((q.order for q in round_obj.questions), default=-1) + 1
    question = Question(
        round_id=round_obj.id,
        text=text,
        answer=answer,
        choices=choices,
        points=points,
        order=next_order,
    )

    if round_obj.type == "av":
        try:
            question.image_filename = _save_upload(request.files.get("image"), IMAGE_EXTS)
            question.audio_filename = _save_upload(request.files.get("audio"), AUDIO_EXTS)
        except ValueError as e:
            _delete_upload(question.image_filename)
            _delete_upload(question.audio_filename)
            flash(str(e), "error")
            return redirect(url_for("main.game_setup", game_id=game_id))

    db.session.add(question)
    db.session.commit()
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/questions/<int:question_id>/delete", methods=["POST"])
def delete_question(game_id, question_id):
    question = Question.query.join(Round).filter(
        Question.id == question_id, Round.game_id == game_id
    ).first_or_404()
    media_files = [fn for fn in (question.image_filename, question.audio_filename) if fn]
    _clear_state_for_question(question.round.game.state, question.id)
    ScoreEvent.query.filter_by(question_id=question.id).update({"question_id": None})
    db.session.delete(question)
    db.session.commit()
    for fn in media_files:
        _delete_upload(fn)
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/questions/<int:question_id>/edit", methods=["GET", "POST"])
def edit_question(game_id, question_id):
    # GET: render form; POST: apply updates
    question = Question.query.join(Round).filter(
        Question.id == question_id, Round.game_id == game_id
    ).first_or_404()
    round_obj = question.round
    game = round_obj.game

    if request.method == "GET":
        return render_template("edit_question.html", game=game, round=round_obj, question=question)

    # POST - update fields
    text = request.form.get("text", "").strip()
    answer = request.form.get("answer", "").strip()
    choices = [request.form.get(f"choice_{c}", "").strip() for c in ("a", "b", "c", "d")]
    choices = [c for c in choices if c] or None

    if not text or not answer:
        flash("Question and answer are required.", "error")
        return redirect(url_for("main.edit_question", game_id=game_id, question_id=question_id))

    try:
        points = _parse_bounded_int(
            request.form.get("points"), default=question.points, min_val=1, max_val=1000, field_name="Points"
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.edit_question", game_id=game_id, question_id=question_id))

    question.text = text
    question.answer = answer
    question.points = points
    question.choices = choices

    # handle new uploads first so a validation error does not remove existing media
    new_image = None
    new_audio = None
    if round_obj.type == "av":
        try:
            new_image = _save_upload(request.files.get("image"), IMAGE_EXTS)
            new_audio = _save_upload(request.files.get("audio"), AUDIO_EXTS)
        except ValueError as e:
            _delete_upload(new_image)
            _delete_upload(new_audio)
            flash(str(e), "error")
            return redirect(url_for("main.edit_question", game_id=game_id, question_id=question_id))

    # handle removals & replacements
    old_to_delete = []
    if request.form.get("remove_image") == "1" and not new_image:
        if question.image_filename:
            old_to_delete.append(question.image_filename)
        question.image_filename = None
    elif new_image:
        if question.image_filename:
            old_to_delete.append(question.image_filename)
        question.image_filename = new_image

    if request.form.get("remove_audio") == "1" and not new_audio:
        if question.audio_filename:
            old_to_delete.append(question.audio_filename)
        question.audio_filename = None
    elif new_audio:
        if question.audio_filename:
            old_to_delete.append(question.audio_filename)
        question.audio_filename = new_audio

    db.session.commit()
    for fn in old_to_delete:
        _delete_upload(fn)
    flash("Question updated.", "success")
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/import-csv", methods=["POST"])
def import_csv(game_id):
    game = Game.query.get_or_404(game_id)
    file = request.files.get("csv_file")
    if not file or not file.filename:
        flash("Choose a CSV file first.", "error")
        return redirect(url_for("main.game_setup", game_id=game_id))
    try:
        result = parse_and_import(game, file.stream)
        flash(
            f"Imported {result['questions_created']} question(s) across "
            f"{result['rounds_created']} new round(s).",
            "success",
        )
    except CsvImportError as e:
        flash(str(e), "error")
    return redirect(url_for("main.game_setup", game_id=game_id))


@bp.route("/games/<int:game_id>/sample.csv")
def sample_csv(game_id):
    sample = (
        "round_name,round_type,question,answer,choice_a,choice_b,choice_c,choice_d,points\n"
        "General Knowledge,normal,What is the capital of Nepal?,Kathmandu,Kathmandu,"
        "Pokhara,Lalitpur,Biratnagar,10\n"
        "General Knowledge,normal,Who wrote Muna Madan?,Laxmi Prasad Devkota,,,,,10\n"
        "Speed Round,lightning,7 x 8?,56,,,,,10\n"
        "Speed Round,lightning,Capital of France?,Paris,,,,,10\n"
    )
    return Response(
        sample, mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=quizhub_sample.csv"},
    )


@bp.route("/games/<int:game_id>/start", methods=["POST"])
def start_game(game_id):
    game = Game.query.get_or_404(game_id)
    if not game.teams:
        flash("Add at least one team before starting.", "error")
        return redirect(url_for("main.game_setup", game_id=game_id))
    if not game.rounds:
        flash("Add at least one round before starting.", "error")
        return redirect(url_for("main.game_setup", game_id=game_id))
    state = game_logic.get_or_create_state(game)
    if game.status == "active" and state.current_round_id:
        return redirect(url_for("main.control", game_id=game_id))
    if game.status == "completed":
        flash("This game has already been completed.", "info")
        return redirect(url_for("main.control", game_id=game_id))
    game.status = "active"
    first_round = sorted(game.rounds, key=lambda r: (r.order, r.id))[0]
    game_logic.select_round(game, state, first_round)
    db.session.commit()
    return redirect(url_for("main.control", game_id=game_id))


@bp.route("/games/<int:game_id>/replay", methods=["POST"])
def replay_game(game_id):
    game = Game.query.get_or_404(game_id)
    if game.status != "completed":
        flash("Only completed games can be replayed.", "info")
        return redirect(url_for("main.control", game_id=game_id))
    if not game.teams or not game.rounds:
        flash("Add at least one team and one round before replaying.", "error")
        return redirect(url_for("main.game_setup", game_id=game_id))
    state = game_logic.get_or_create_state(game)
    try:
        game_logic.reset_game_for_replay(game, state)
    except game_logic.GameLogicError as e:
        flash(str(e), "error")
        return redirect(url_for("main.game_setup", game_id=game_id))
    from .sockets import broadcast_state

    broadcast_state(game)
    return redirect(url_for("main.control", game_id=game_id))


# ---------------------------------------------------------------- live app

@bp.route("/games/<int:game_id>/control")
def control(game_id):
    game = Game.query.get_or_404(game_id)
    state = game_logic.get_or_create_state(game)
    rounds = sorted(game.rounds, key=lambda r: r.order)
    return render_template("control.html", game=game, state=state, rounds=rounds)


@bp.route("/games/<int:game_id>/display")
def display(game_id):
    game = Game.query.get_or_404(game_id)
    return render_template("display.html", game=game)


@bp.route("/api/games/<int:game_id>/state")
def api_state(game_id):
    game = Game.query.get_or_404(game_id)
    state = game_logic.get_or_create_state(game)
    return jsonify(game_logic.serialize_state(game, state, include_answer=False))


@bp.route("/api/games/<int:game_id>/host-state")
def api_host_state(game_id):
    game = Game.query.get_or_404(game_id)
    state = game_logic.get_or_create_state(game)
    return jsonify(game_logic.serialize_state(game, state, include_answer=True))

