(() => {
  const gameId = window.QUIZHUB.gameId;
  const socket = io({ transports: ["websocket", "polling"] });

  const stageEl = document.getElementById("stage");
  const stepperEl = document.getElementById("round-stepper");
  const scoreboardEl = document.getElementById("scoreboard-strip");
  const startOverlay = document.getElementById("start-overlay");
  const finalOverlay = document.getElementById("final-overlay");
  const audioEl = document.getElementById("clip-audio");

  let state = null;
  let prevScores = {};
  let ring = null;
  let prevQuestionId = null;

  function esc(str) {
    const d = document.createElement("div");
    d.textContent = str == null ? "" : String(str);
    return d.innerHTML;
  }

  function avatarHtml(t, size = 32) {
    if (t && t.avatar_url) {
      return `<img src="${esc(t.avatar_url)}" alt="" class="rounded-xl object-cover border border-border shrink-0" style="width:${size}px;height:${size}px">`;
    }
    const dot = Math.max(8, Math.round(size * 0.5));
    return `<span class="rounded-xl bg-surface border border-border flex items-center justify-center shrink-0" style="width:${size}px;height:${size}px">
      <span class="rounded-full" style="width:${dot}px;height:${dot}px;background:${esc((t && t.color) || "#8CB0D1")}"></span>
    </span>`;
  }

  function setAudioIndicator(playing) {
    const indicator = document.getElementById("audio-indicator");
    if (!indicator) return;
    indicator.querySelectorAll(".eq-bar").forEach((bar) => {
      bar.style.animationPlayState = playing ? "running" : "paused";
      bar.style.opacity = playing ? "1" : "0.3";
    });
  }

  audioEl.addEventListener("playing", () => setAudioIndicator(true));
  audioEl.addEventListener("pause", () => setAudioIndicator(false));
  audioEl.addEventListener("ended", () => setAudioIndicator(false));

  // ------------------------------------------------------- unlock overlay

  const SILENT_WAV =
    "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";

  startOverlay.addEventListener("click", () => {
    startOverlay.classList.add("hidden");
    document.documentElement.requestFullscreen?.().catch(() => {});
    // Prime the audio element inside this user-gesture so later programmatic
    // play() calls (triggered by the host, not a click here) are allowed.
    audioEl.muted = true;
    audioEl.src = SILENT_WAV;
    audioEl.play().catch(() => {}).finally(() => {
      audioEl.pause();
      audioEl.removeAttribute("src");
      audioEl.muted = false;
    });
  });

  document.getElementById("fullscreen-toggle").addEventListener("click", () => {
    if (document.fullscreenElement) {
      document.exitFullscreen?.();
    } else {
      document.documentElement.requestFullscreen?.().catch(() => {});
    }
  });

  document.getElementById("theme-toggle").addEventListener("click", () => {
    document.documentElement.classList.toggle("dark");
    localStorage.setItem("quizhub-theme", document.documentElement.classList.contains("dark") ? "dark" : "light");
  });

  // -------------------------------------------------------------- socket

  socket.on("connect", () => socket.emit("join", { game_id: gameId, role: "display" }));

  socket.on("state_update", (payload) => {
    const newQId = payload && payload.question ? payload.question.id : null;
    if (prevQuestionId && newQId !== prevQuestionId) {
      try {
        audioEl.pause();
        audioEl.currentTime = 0;
        audioEl.removeAttribute("src");
      } catch (e) {}
    }
    prevQuestionId = newQId;

    state = payload;
    render();
  });

  socket.on("audio_play", () => {
    if (state && state.question && state.question.audio_url) {
      try {
        audioEl.pause();
        audioEl.currentTime = 0;
        audioEl.src = state.question.audio_url;
        audioEl.load();
        audioEl.play().catch(() => {});
      } catch (e) {}
    }
  });

  function showFinalResults(teams) {
    document.getElementById("final-standings").innerHTML = (teams || [])
      .map(
        (t, i) => `
        <div class="flex items-center justify-between rounded-2xl border px-6 py-4 animate-fade-up
          ${i === 0 ? "border-lightning bg-lightning/10" : "border-border bg-surface"}"
          style="animation-delay:${i * 90}ms">
          <span class="flex items-center gap-4">
            <span class="font-display text-2xl w-8 ${i === 0 ? "text-lightning" : "text-muted"}">${i + 1}</span>
            ${avatarHtml(t, 44)}
            <span class="font-display text-2xl">${esc(t.name)}</span>
          </span>
          <span class="font-display text-3xl font-semibold">${t.score}</span>
        </div>`
      )
      .join("");
    finalOverlay.classList.remove("hidden");
  }

  socket.on("game_ended", (payload) => {
    showFinalResults(payload && payload.teams);
  });

  // -------------------------------------------------------------- render

  function render() {
    if (!state) return;
    renderStepper();
    renderStage();
    renderScoreboard();
    if (state.status === "completed") {
      showFinalResults(state.teams);
    } else {
      finalOverlay.classList.add("hidden");
    }
  }

  function renderStepper() {
    stepperEl.innerHTML = (state.rounds || [])
      .map(
        (r) => `<span class="px-3 py-1.5 rounded-full text-xs font-medium border ${
          r.is_current
            ? "bg-primary text-surface border-primary"
            : "border-border text-muted"
        }">${esc(r.name)}</span>`
      )
      .join("");
  }

  function renderScoreboard() {
    const sorted = [...state.teams].sort((a, b) => b.score - a.score);
    scoreboardEl.innerHTML = sorted
      .map((t) => {
        const grew = prevScores[t.id] !== undefined && t.score > prevScores[t.id];
        const onTurn = t.id === state.current_turn_team_id;
        return `
        <div class="flex items-center gap-3 rounded-2xl border px-4 py-3 ${
          onTurn ? "border-primary bg-primary/10 shadow-lift" : "border-border bg-surface2"
        } ${grew ? "animate-pulse-score" : ""}">
          ${avatarHtml(t, 56)}
          <div class="min-w-0 flex-1 text-left">
            <p class="font-display font-semibold text-lg sm:text-xl truncate">${esc(t.name)}</p>
            ${onTurn ? '<p class="text-xs uppercase tracking-widest text-primary font-semibold mt-0.5">On turn</p>' : ""}
          </div>
          <span class="font-display font-semibold text-3xl shrink-0">${t.score}</span>
        </div>`;
      })
      .join("");
    state.teams.forEach((t) => (prevScores[t.id] = t.score));
  }

  function bigRing(size) {
    const r = size / 2 - 10;
    return `
      <div class="relative mx-auto mb-6" style="width:${size}px;height:${size}px">
        <svg id="ring-main" viewBox="0 0 ${size} ${size}" class="w-full h-full -rotate-90">
          <circle class="ring-track" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgb(var(--color-border))" stroke-width="10"/>
          <circle class="ring-progress stroke-primary" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke-width="10" stroke-linecap="round"/>
        </svg>
        <span id="ring-main-label" class="ring-label absolute inset-0 flex items-center justify-center font-display font-semibold" style="font-size:${size * 0.28}px">–</span>
      </div>`;
  }

  function boardStageHtml() {
    const cells = (state.board || [])
      .map((q) => {
        const cls =
          q.status === "resolved"
            ? "board-cell board-cell--display bg-border/30 border-border/40 text-muted opacity-40"
            : q.is_current
            ? "board-cell board-cell--display bg-primary text-surface border-primary"
            : "board-cell board-cell--display bg-surface text-text border-border";
        return `<div class="${cls}">${q.number}</div>`;
      })
      .join("");
    const allDone = (state.board || []).length > 0 && state.board.every((q) => q.status === "resolved");
    const turnTeam = (state.teams || []).find((t) => t.id === state.current_turn_team_id);
    return `
      <div class="w-full">
        <p class="text-sm uppercase tracking-widest text-muted mb-3">${esc(state.round.name)}</p>
        ${
          allDone
            ? `<p class="font-display text-3xl sm:text-4xl mb-6">Round complete</p>`
            : `${
                turnTeam
                  ? `<p class="font-display text-3xl sm:text-4xl mb-1 flex items-center justify-center gap-3">
                       ${avatarHtml(turnTeam, 56)}
                       <span style="color:${esc(turnTeam.color)}">${esc(turnTeam.name)}'s turn</span>
                     </p>`
                  : ""
              }
               <p class="text-xl text-muted mb-6">Pick a number</p>`
        }
        <div class="board-grid max-w-6xl mx-auto">${cells}</div>
      </div>`;
  }

  function renderStage() {
    if (ring) {
      ring.stop();
      ring = null;
    }
    if (!state.round) {
      stageEl.innerHTML = `<p class="font-display text-3xl text-muted">Get ready…</p>`;
      return;
    }

    const phase = state.phase;

    if (phase === "idle" || phase === "round_complete") {
      if (state.round.type === "lightning") {
        stageEl.innerHTML = `
          <p class="text-sm uppercase tracking-widest text-muted mb-3">${
            phase === "round_complete" ? "Round complete" : "Up next"
          }</p>
          <p class="font-display text-4xl sm:text-5xl">${esc(state.round.name)}</p>`;
      } else {
        stageEl.innerHTML = boardStageHtml();
      }
      return;
    }

    if (state.round.type === "lightning" && (phase === "lightning_turn_complete")) {
      const l = state.lightning;
      const lTeam = l && l.team ? l.team : { name: "Team", color: "rgb(var(--color-primary))" };
      stageEl.innerHTML = l
        ? `
        <p class="text-sm uppercase tracking-widest text-lightning mb-3">⚡ Turn complete</p>
        <p class="font-display text-3xl mb-2" style="color:${esc(lTeam.color)}">${esc(lTeam.name)}</p>
        <p class="font-display text-6xl font-semibold mb-2">${l.correct} / ${l.total}</p>
        <p class="text-muted">+${l.points_earned} points</p>`
        : `<p class="font-display text-3xl text-muted">Ready for the next turn</p>`;
      return;
    }

    const q = state.question;
    if (!q) return;

    const media = `
      ${q.image_url ? `<img src="${q.image_url}" class="max-h-[38vh] rounded-2xl border border-border mx-auto mb-6 shadow-lift" alt="">` : ""}
      ${q.audio_url ? `<div id="audio-indicator" class="flex items-center justify-center gap-1 mb-6 h-6">
          ${[0, 1, 2, 3, 4].map((i) => `<span class="w-1.5 bg-accent rounded-full eq-bar" style="animation-delay:${i * 0.12}s"></span>`).join("")}
        </div>` : ""}
    `;

    const choices = q.choices
      ? `<div class="grid grid-cols-2 gap-3 max-w-2xl mx-auto mb-6 text-lg sm:text-xl">
          ${q.choices
            .map(
              (c, i) =>
                `<div class="rounded-xl border border-border bg-surface px-5 py-3">
                  <span class="text-muted mr-2">${String.fromCharCode(65 + i)}</span>${esc(c)}
                </div>`
            )
            .join("")}
        </div>`
      : "";

    if (phase === "revealed") {
      const nextTeam = (state.teams || []).find((t) => t.id === state.current_turn_team_id);
      stageEl.innerHTML = `
        ${state.round.type === "lightning" ? `<p class="text-sm uppercase tracking-widest text-lightning mb-3">⚡ Lightning round</p>` : ""}
        <p class="font-display text-2xl sm:text-3xl mb-6 max-w-4xl">${esc(q.text)}</p>
        ${media}
        ${choices}
        <div class="inline-block rounded-2xl bg-success/10 border border-success/30 px-8 py-5 animate-fade-up">
          <p class="text-xs uppercase tracking-widest text-success mb-1">Answer</p>
          <p class="font-display text-3xl font-semibold">${esc(q.answer)}</p>
        </div>
        ${
          nextTeam
            ? `<p class="text-sm text-muted mt-5 flex items-center justify-center gap-2">
                 Next up: ${avatarHtml(nextTeam, 28)}
                 <span class="font-medium" style="color:${esc(nextTeam.color)}">${esc(nextTeam.name)}</span>
               </p>`
            : ""
        }`;
      setAudioIndicator(!audioEl.paused && !audioEl.ended);
      return;
    }

    // active
    const lightningTeam =
      state.lightning && state.lightning.team
        ? state.lightning.team
        : { name: "Team", color: "rgb(var(--color-primary))" };
    const turnTeam = (state.teams || []).find((t) => t.id === state.current_turn_team_id) || {};
    const turnBanner =
      state.round.type === "lightning" && state.lightning
        ? `<p class="text-sm uppercase tracking-widest text-lightning mb-1">⚡ Lightning — <span style="color:${esc(lightningTeam.color)}">${esc(lightningTeam.name)}</span></p>
           <p class="text-xs text-muted mb-4">${state.lightning.correct} / ${state.lightning.total} so far</p>`
        : state.current_turn_team_id
        ? `<p class="font-display text-lg mb-4 flex items-center justify-center gap-2">
             ${avatarHtml(turnTeam, 36)}
             <span style="color:${esc(turnTeam.color || "")}">${esc(turnTeam.name || "")}'s turn</span>
           </p>`
        : "";

    stageEl.innerHTML = `
      ${bigRing(220)}
      ${turnBanner}
      <p class="font-display text-3xl sm:text-4xl mb-6 max-w-4xl">${esc(q.text)}</p>
      ${media}
      ${choices}
    `;

    setAudioIndicator(!audioEl.paused && !audioEl.ended);
    ring = new TimerRing(document.getElementById("ring-main"), document.getElementById("ring-main-label"), 100);
    if (state.timer && state.timer.duration) {
      ring.set(state.timer.duration, state.timer.remaining, state.timer.status);
    }
  }
})();
