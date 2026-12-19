(() => {
  const gameId = window.QUIZHUB.gameId;
  const socket = io({ transports: ["websocket", "polling"] });

  const stageEl = document.getElementById("stage");
  const listEl = document.getElementById("question-list");
  const scoreboardEl = document.getElementById("scoreboard");
  const toastArea = document.getElementById("toast-area");
  const connDot = document.getElementById("conn-dot");
  const finalOverlay = document.getElementById("final-overlay");

  let state = null;
  let ring = null;

  // ------------------------------------------------------------- helpers

  function esc(str) {
    const d = document.createElement("div");
    d.textContent = str == null ? "" : String(str);
    return d.innerHTML;
  }

  function avatarHtml(t, size = 28) {
    if (t && t.avatar_url) {
      return `<img src="${esc(t.avatar_url)}" alt="" class="rounded-lg object-cover border border-border shrink-0" style="width:${size}px;height:${size}px">`;
    }
    const dot = Math.max(8, Math.round(size * 0.5));
    return `<span class="rounded-lg bg-surface border border-border flex items-center justify-center shrink-0" style="width:${size}px;height:${size}px">
      <span class="rounded-full" style="width:${dot}px;height:${dot}px;background:${esc((t && t.color) || "#8CB0D1")}"></span>
    </span>`;
  }

  function showToast(message, kind = "error") {
    const el = document.createElement("div");
    el.className =
      "rounded-lg px-4 py-2.5 text-sm border animate-fade-up " +
      (kind === "error"
        ? "bg-danger/10 border-danger/30 text-danger"
        : "bg-success/10 border-success/30 text-success");
    el.textContent = message;
    toastArea.prepend(el);
    setTimeout(() => el.remove(), 4500);
  }

  function teamPassOptions(teams, selectedId) {
    return [...teams]
      .sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || a.id - b.id)
      .map(
        (t) =>
          `<option value="${t.id}" ${t.id === selectedId ? "selected" : ""}>${esc(t.name)}</option>`
      )
      .join("");
  }

  function teamById(id) {
    return (state.teams || []).find((t) => t.id === id) || null;
  }

  // -------------------------------------------------------------- socket

  socket.on("connect", () => {
    connDot.classList.remove("bg-muted", "bg-danger");
    connDot.classList.add("bg-success");
    socket.emit("join", { game_id: gameId, role: "host" });
  });

  socket.on("disconnect", () => {
    connDot.classList.remove("bg-success");
    connDot.classList.add("bg-danger");
  });

  socket.on("state_update", (payload) => {
    state = payload;
    render();
  });

  socket.on("action_error", (payload) => showToast(payload.message, "error"));

  function showFinalResults(teams) {
    const standings = document.getElementById("final-standings");
    standings.innerHTML = (teams || [])
      .map(
        (t, i) => `
        <li class="flex items-center justify-between rounded-lg border border-border px-3 py-2">
          <span class="flex items-center gap-2">
            <span class="text-muted text-xs w-4">${i + 1}</span>
            ${avatarHtml(t, 28)}
            <span class="font-medium">${esc(t.name)}</span>
          </span>
          <span class="font-display font-semibold">${t.score}</span>
        </li>`
      )
      .join("");
    finalOverlay.classList.remove("hidden");
  }

  socket.on("game_ended", (payload) => {
    showFinalResults(payload && payload.teams);
  });

  // ------------------------------------------------------------- actions

  document.getElementById("undo-btn").addEventListener("click", () => {
    socket.emit("undo", { game_id: gameId });
  });

  document.getElementById("end-game-btn").addEventListener("click", () => {
    if (confirm("End the game and show final results on the display?")) {
      socket.emit("end_game", { game_id: gameId });
    }
  });

  document.querySelectorAll(".round-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      socket.emit("select_round", { game_id: gameId, round_id: Number(btn.dataset.roundId) });
    });
  });

  // -------------------------------------------------------------- render

  function render() {
    if (!state) return;
    renderRoundTabs();
    renderStage();
    renderQuestionList();
    renderScoreboard();
    if (state.status === "completed") {
      showFinalResults(state.teams);
    } else {
      finalOverlay.classList.add("hidden");
    }
  }

  function renderRoundTabs() {
    document.querySelectorAll(".round-tab").forEach((btn) => {
      const active = state.round && Number(btn.dataset.roundId) === state.round.id;
      btn.classList.toggle("btn-primary", !!active);
      btn.classList.toggle("btn-secondary", !active);
    });
  }

  function renderScoreboard() {
    scoreboardEl.innerHTML = state.teams
      .map(
        (t) => {
          const onTurn = t.id === state.current_turn_team_id;
          return `
        <li class="flex items-center justify-between rounded-lg border px-3 py-2 ${
          onTurn ? "border-primary bg-primary/10" : "border-border"
        }">
          <span class="flex items-center gap-2 text-sm font-medium">
            ${avatarHtml(t, 32)}
            ${esc(t.name)}
          </span>
          <span class="flex items-center gap-2">
            ${onTurn ? '<span class="text-[10px] uppercase tracking-wide text-primary font-semibold">On turn</span>' : ""}
            <span class="font-display font-semibold">${t.score}</span>
          </span>
        </li>`;
        }
      )
      .join("");
  }

  function renderQuestionList() {
    if (!state.round) {
      listEl.innerHTML = "";
      return;
    }
    const rows = (state.round_questions || [])
      .map((q) => {
        const clickable = q.status === "pending" && state.round.type !== "lightning";
        const statusBadge =
          q.status === "resolved"
            ? '<span class="badge bg-muted/10 border-border text-muted">done</span>'
            : q.is_current
            ? '<span class="badge bg-primary/10 border-primary/30 text-primary">current</span>'
            : q.status === "pending" && q.id && state.round.type === "lightning" && !q.is_current
            ? '<span class="badge bg-lightning/10 border-lightning/30 text-lightning">pool</span>'
            : '<span class="badge bg-border/40 border-border text-muted">pending</span>';
        return `
        <li class="flex items-center justify-between gap-3 py-2 border-b border-border last:border-0 ${
          clickable ? "cursor-pointer hover:bg-surface2 -mx-2 px-2 rounded-lg" : ""
        }" ${clickable ? `data-question-id="${q.id}"` : ""}>
          <span class="text-sm truncate">${esc(q.text)}</span>
          <span class="flex items-center gap-2 shrink-0">
            <span class="text-xs text-muted">${q.points} pt</span>
            ${statusBadge}
          </span>
        </li>`;
      })
      .join("");

    listEl.innerHTML = `
      <h2 class="font-display font-semibold mb-2">Questions in this round</h2>
      ${
        state.round.type === "lightning"
          ? '<p class="text-xs text-muted mb-3">Lightning rounds pull questions automatically when a team\'s turn starts.</p>'
          : '<p class="text-xs text-muted mb-3">Click a pending question to jump straight to it.</p>'
      }
      <ul>${rows || '<li class="text-sm text-muted py-2">No questions in this round.</li>'}</ul>
    `;

    listEl.querySelectorAll("[data-question-id]").forEach((li) => {
      li.addEventListener("click", () => {
        socket.emit("start_question", { game_id: gameId, question_id: Number(li.dataset.questionId) });
      });
    });
  }

  function renderStage() {
    if (ring) {
      ring.stop();
      ring = null;
    }
    if (!state.round) {
      stageEl.innerHTML = `<div class="m-auto text-center text-muted py-10">
        <p class="font-display text-lg mb-1">No round selected</p>
        <p class="text-sm">Choose a round above to begin.</p>
      </div>`;
      return;
    }
    stageEl.innerHTML =
      state.round.type === "lightning" ? lightningStageHtml() : normalStageHtml();
    wireStageEvents();
  }

  function ringSvg(id, size) {
    const r = size / 2 - 6;
    return `
      <div class="relative shrink-0" style="width:${size}px;height:${size}px">
        <svg id="${id}" viewBox="0 0 ${size} ${size}" class="w-full h-full -rotate-90">
          <circle class="ring-track" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgb(var(--color-border))" stroke-width="6"/>
          <circle class="ring-progress stroke-primary" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke-width="6" stroke-linecap="round"/>
        </svg>
        <span id="${id}-label" class="ring-label absolute inset-0 flex items-center justify-center font-display font-semibold text-xl">–</span>
      </div>`;
  }

  function timerControls() {
    return `
      <div class="flex items-center gap-1.5">
        <button data-action="pause_timer" class="btn-secondary !px-2.5 !py-1.5 text-xs">Pause</button>
        <button data-action="resume_timer" class="btn-secondary !px-2.5 !py-1.5 text-xs">Resume</button>
        <button data-action="restart_timer" class="btn-secondary !px-2.5 !py-1.5 text-xs">Restart</button>
      </div>`;
  }

  function boardStageHtml() {
    const cells = (state.board || [])
      .map((q) => {
        if (q.status === "resolved") {
          return `<button type="button" disabled class="board-cell text-2xl bg-border/30 border-border/40 text-muted opacity-50 cursor-not-allowed">${q.number}</button>`;
        }
        const cls = q.is_current
          ? "bg-primary text-surface border-primary"
          : "bg-surface2 text-text border-border hover:border-primary";
        return `<button type="button" data-board-qid="${q.id}" class="board-cell text-2xl cursor-pointer ${cls}">${q.number}</button>`;
      })
      .join("");
    const allDone = (state.board || []).length > 0 && state.board.every((q) => q.status === "resolved");
    const turnTeam = teamById(state.current_turn_team_id);
    const prompt = allDone
      ? "Round complete — every question has been played"
      : turnTeam
      ? `<span class="inline-flex items-center justify-center gap-2 align-middle">${avatarHtml(turnTeam, 36)}<span style="color:${esc(turnTeam.color)}">${esc(turnTeam.name)}</span></span>'s turn — pick a number`
      : "Have them pick a number";
    return `
      <div class="m-auto w-full text-center py-4">
        <p class="text-xs uppercase tracking-wide text-muted mb-1">${esc(state.round.name)}</p>
        <p class="font-display text-lg mb-4">${prompt}</p>
        <div class="board-grid max-w-2xl mx-auto">${cells}</div>
      </div>`;
  }

  function normalStageHtml() {
    const phase = state.phase;
    if (phase === "idle" || phase === "round_complete") {
      return boardStageHtml();
    }

    const q = state.question;
    if (!q) return "";
    const media = `
      ${q.image_url ? `<img src="${q.image_url}" class="max-h-48 rounded-lg border border-border mx-auto mb-4" alt="">` : ""}
      ${q.audio_url ? `<button data-action="play_audio" class="btn-secondary mx-auto mb-4">▶ Play audio clip</button>` : ""}
    `;
    const choices = q.choices
      ? `<div class="grid grid-cols-2 gap-2 max-w-md mx-auto mb-4 text-sm">
          ${q.choices.map((c, i) => `<div class="rounded-lg border border-border px-3 py-2">${String.fromCharCode(65 + i)}. ${esc(c)}</div>`).join("")}
        </div>`
      : "";

    const turnTeam = teamById(state.current_turn_team_id);
    const nextTeam = teamById(state.next_turn_team_id);

    if (phase === "revealed") {
      return `
        <div class="flex items-start justify-between gap-4 mb-4">
          <span class="badge bg-primary/10 border-primary/30 text-primary">${esc(state.round.name)}</span>
          <span class="text-xs text-muted">${q.points} pts</span>
        </div>
        <p class="font-display text-xl mb-4">${esc(q.text)}</p>
        ${media}
        ${choices}
        <div class="rounded-lg bg-success/10 border border-success/30 px-4 py-3 mb-4">
          <p class="text-xs uppercase tracking-wide text-success mb-1">Answer</p>
          <p class="font-medium">${esc(q.answer)}</p>
        </div>
        ${
          turnTeam
            ? `<p class="text-sm text-muted mb-4 flex items-center gap-2">Next up: ${avatarHtml(turnTeam, 28)}<span class="font-medium" style="color:${esc(turnTeam.color)}">${esc(turnTeam.name)}</span></p>`
            : ""
        }
        <button data-action="next_question" class="btn-primary mt-auto">Back to board →</button>
      `;
    }

    // active
    return `
      <div class="flex items-start justify-between gap-4 mb-4">
        <div class="flex items-center gap-4">
          ${ringSvg("ring-main", 64)}
          <div>
            <span class="badge bg-primary/10 border-primary/30 text-primary">${esc(state.round.name)}</span>
            <p class="text-xs text-muted mt-1 flex items-center gap-1.5">
              ${
                turnTeam
                  ? `${avatarHtml(turnTeam, 22)}${esc(turnTeam.name)} · `
                  : ""
              }${q.points} pts
            </p>
          </div>
        </div>
        ${timerControls()}
      </div>
      <p class="font-display text-xl mb-3">${esc(q.text)}</p>
      ${media}
      ${choices}
      <div class="rounded-lg bg-surface2 border border-border px-4 py-3 mb-5">
        <p class="text-xs uppercase tracking-wide text-muted mb-1">Answer (host only)</p>
        <p class="font-medium">${esc(q.answer)}</p>
      </div>
      <div class="mt-auto space-y-3">
        <div class="grid grid-cols-2 gap-3">
          <button data-action="mark_correct" class="btn-success !py-4 text-base" ${turnTeam ? "" : "disabled"}>
            ✓ Correct${turnTeam ? ` (+${q.points} to ${esc(turnTeam.name)})` : ""}
          </button>
          <button data-action="reveal_answer" class="btn-secondary !py-4 text-base" ${turnTeam ? "" : "disabled"}>
            ✗ Incorrect / Reveal
          </button>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button data-action="pass_question" class="btn-secondary" ${state.can_pass && nextTeam ? "" : "disabled"}>
            ${state.can_pass && nextTeam ? `Pass → ${esc(nextTeam.name)}` : "Pass unavailable"}
          </button>
          <span class="text-xs text-muted">Pass keeps the question active and restarts the timer.</span>
        </div>
      </div>
    `;
  }

  function lightningStageHtml() {
    const phase = state.phase;
    const lightning = state.lightning;
    const turnSize = state.round.lightning_turn_size;
    const lTeam = lightning && lightning.team ? lightning.team : { name: "Team", color: "rgb(var(--color-primary))" };

    const summary = lightning
      ? `<div class="rounded-lg bg-lightning/10 border border-lightning/30 px-4 py-3 mb-4 flex items-center justify-between">
          <span class="text-sm">
            <span class="font-medium" style="color:${esc(lTeam.color)}">${esc(lTeam.name)}</span>
            — ${lightning.correct}/${lightning.total} correct, ${lightning.points_earned} pts this turn
          </span>
        </div>`
      : "";

    if (phase === "idle" || phase === "lightning_turn_complete" || phase === "round_complete") {
      return `
        ${summary}
        <div class="m-auto text-center py-6 w-full max-w-sm mx-auto">
          <p class="font-display text-lg mb-4">Start a lightning turn</p>
          <div class="space-y-3 text-left">
            <div>
              <label class="label">Team</label>
              <select id="lightning-team" class="input" ${state.teams.length ? "" : "disabled"}>${teamPassOptions(state.teams, state.current_turn_team_id)}</select>
            </div>
            <div>
              <label class="label">Questions this turn</label>
              <input id="lightning-count" type="number" class="input" min="1" max="20" value="${turnSize}">
            </div>
            <button data-action="start_lightning_turn" class="btn-lightning w-full" ${state.teams.length ? "" : "disabled"}>Start turn ⚡</button>
          </div>
        </div>
      `;
    }

    const q = state.question;
    return `
      ${summary}
      <div class="flex items-center gap-4 mb-4">
        ${ringSvg("ring-main", 64)}
        <div>
          <span class="badge bg-lightning/10 border-lightning/30 text-lightning">Lightning</span>
          <p class="text-xs text-muted mt-1">${q ? q.points : ""} pts</p>
        </div>
      </div>
      <p class="font-display text-xl mb-4">${q ? esc(q.text) : ""}</p>
      <div class="rounded-lg bg-surface2 border border-border px-4 py-3 mb-5">
        <p class="text-xs uppercase tracking-wide text-muted mb-1">Answer (host only)</p>
        <p class="font-medium">${q ? esc(q.answer) : ""}</p>
      </div>
      <div class="mt-auto grid grid-cols-2 gap-3">
        <button data-action="lightning_correct" class="btn-success !py-4 text-base">✓ Correct</button>
        <button data-action="lightning_incorrect" class="btn-danger !py-4 text-base">✗ Incorrect</button>
      </div>
    `;
  }

  function wireStageEvents() {
    if (document.getElementById("ring-main")) {
      ring = new TimerRing(
        document.getElementById("ring-main"),
        document.getElementById("ring-main-label"),
        26
      );
      if (state.timer && state.timer.duration) {
        ring.set(state.timer.duration, state.timer.remaining, state.timer.status);
      }
    }

    stageEl.querySelectorAll("[data-board-qid]").forEach((el) => {
      el.addEventListener("click", () => {
        socket.emit("start_question", { game_id: gameId, question_id: Number(el.dataset.boardQid) });
      });
    });

    stageEl.querySelectorAll("[data-action]").forEach((el) => {
      el.addEventListener("click", () => {
        const action = el.dataset.action;
        if (action === "mark_correct") {
          socket.emit("mark_correct", { game_id: gameId });
        } else if (action === "pass_question") {
          socket.emit("pass_question", { game_id: gameId });
        } else if (action === "reveal_answer") {
          socket.emit("reveal_answer", { game_id: gameId });
        } else if (action === "next_question") {
          socket.emit("next_question", { game_id: gameId });
        } else if (action === "play_audio") {
          socket.emit("play_audio", { game_id: gameId });
        } else if (action === "pause_timer") {
          socket.emit("pause_timer", { game_id: gameId });
        } else if (action === "resume_timer") {
          socket.emit("resume_timer", { game_id: gameId });
        } else if (action === "restart_timer") {
          socket.emit("restart_timer", { game_id: gameId });
        } else if (action === "start_lightning_turn") {
          const teamId = Number(document.getElementById("lightning-team").value);
          const count = Number(document.getElementById("lightning-count").value);
          if (!teamId) {
            showToast("Add a team before starting a turn.", "error");
            return;
          }
          if (!Number.isInteger(count) || count < 1) {
            showToast("Enter a valid question count (at least 1).", "error");
            return;
          }
          socket.emit("start_lightning_turn", {
            game_id: gameId,
            round_id: state.round.id,
            team_id: teamId,
            count: count,
          });
        } else if (action === "lightning_correct") {
          socket.emit("lightning_mark", { game_id: gameId, correct: true });
        } else if (action === "lightning_incorrect") {
          socket.emit("lightning_mark", { game_id: gameId, correct: false });
        }
      });
    });
  }
})();
