/* Smoke-test the Live workspace controller without a browser or desktop input. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const htmlPath = path.join(__dirname, "..", "..", "web", "static", "index.html");
const html = fs.readFileSync(htmlPath, "utf8");
const start = html.indexOf("// ------------------------------------------------------------- live");
const end = html.indexOf("// ------------------------------------------------------------- views");
assert.ok(start > 0 && end > start, "Live script markers not found");
const liveCode = html.slice(start, end);

class ClassList {
  constructor() { this.values = new Set(); }
  add(name) { this.values.add(name); }
  remove(name) { this.values.delete(name); }
  contains(name) { return this.values.has(name); }
  toggle(name, force) {
    if (force === undefined) force = !this.contains(name);
    if (force) this.add(name); else this.remove(name);
    return force;
  }
}

class El {
  constructor(id) {
    this.id = id;
    this.textContent = "";
    this.innerHTML = "";
    this.value = "";
    this.src = "";
    this.placeholder = "";
    this.disabled = false;
    this.hidden = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this.dataset = {};
    this.attributes = {};
    this.classList = new ClassList();
    this.listeners = {};
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) {
    if (name === "src") return this.src || null;
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
  }
  removeAttribute(name) {
    if (name === "src") this.src = "";
    else delete this.attributes[name];
  }
  addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
  focus() {}
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

const state = { workspaceId: "ws-test", view: "live" };
const elements = {};
const ids = [
  "liveBadge", "liveOrb", "liveState", "liveHint", "liveControls", "liveControlHint",
  "liveReviewBox", "liveReviewSummary", "liveMeta", "liveElapsed", "liveElapsedValue",
  "liveConnection", "liveScreen", "liveScreenImg", "liveScreenOverlay",
  "liveScreenOverlayTitle", "liveScreenOverlayText", "liveScreenTag", "liveScreenHint",
  "liveScreenDims", "liveMonitor", "liveScreenRefresh", "livePrompt", "liveSendBtn", "liveExecuteBtn", "liveComposerHint",
  "liveComposerNote", "liveReqCount", "liveTranscript", "liveRev", "liveEvents",
];
ids.forEach(id => { elements[id] = new El(id); });
elements.liveConnection.hidden = true;
elements.liveScreenImg.hidden = true;
elements.liveScreenTag.hidden = true;
elements.liveReviewBox.hidden = true;
elements.liveEllipsis = null;
elements.liveMonitor.disabled = true;

const navLive = new El("navLive");
const suggestions = [1, 2, 3].map(index => {
  const el = new El("suggestion-" + index);
  el.attributes["data-live-suggestion"] = "подсказка " + index;
  return el;
});
const documentStub = {
  hidden: false,
  querySelector(selector) {
    return selector.includes('nav-item[data-view="live"]') ? navLive : null;
  },
  querySelectorAll(selector) {
    if (selector === "#liveControls button") return [new El("button"), new El("button")];
    if (selector === ".live-suggestion") return suggestions;
    return [];
  },
};
const $ = id => elements[id] || null;

function boot(api) {
  const toasts = [];
  const factory = new Function(
    "$", "esc", "api", "toast", "state", "document", "setTimeout",
    liveCode + "\nreturn {renderLive, loadLive, liveAction, sendLiveRequest, executeLiveRequest, retryLiveRequest, liveUpdateElapsed, liveScreenCapture: renderLiveScreenCapture, getSnapshot: () => liveSnapshot, getLog: () => liveEventLog};"
  );
  const ui = factory($, esc, api, (text, kind) => toasts.push({text, kind}), state, documentStub, () => 0);
  ui.toasts = toasts;
  return ui;
}

function snapshot(stateName, session = null, review = null, revision = 1, requests = [], executions = []) {
  return {state: stateName, revision, session, review, requests, executions};
}

function session(id = "sess-1", kind = "live", ageSeconds = 65) {
  return {id, kind, started_at: new Date(Date.now() - ageSeconds * 1000).toISOString()};
}

async function run() {
  // Idle with the composer visible and active before starting.
  let api = async () => ({});
  let ui = boot(api);
  ui.renderLive(snapshot("idle"));
  assert.equal(elements.liveState.textContent, "Готов");
  assert.equal(elements.liveBadge.className, "badge");
  assert.match(elements.liveControls.innerHTML, /Запустить Live/);
  assert.equal(elements.livePrompt.disabled, false);
  assert.equal(elements.liveSendBtn.disabled, false);
  assert.match(elements.liveComposerNote.textContent, /запустит новый Live-сеанс/);
  assert.equal(elements.liveReviewBox.hidden, true);
  assert.equal(elements.liveScreenImg.hidden, true);
  assert.equal(elements.liveMonitor.disabled, true);
  assert.match(elements.liveScreenOverlayTitle.textContent, /после запуска Live/);
  assert.equal(elements.liveTranscript.innerHTML.includes("Пока пусто"), true);
  assert.equal(elements.liveReqCount.textContent, "0");
  assert.equal(navLive.classList.contains("is-live"), false);

  // Active session: screen is requested, composer is enabled, transcript is empty.
  ui.renderLive(snapshot("live", session()));
  assert.equal(elements.liveState.textContent, "Live");
  assert.match(elements.liveBadge.className, /badge ok/);
  assert.match(elements.liveControls.innerHTML, /Пауза/);
  assert.match(elements.liveControls.innerHTML, /Остановить/);
  assert.equal(elements.livePrompt.disabled, false);
  assert.equal(elements.liveSendBtn.disabled, false);
  assert.match(elements.liveScreenOverlayTitle.textContent, /Получаю экран/);
  assert.equal(elements.liveScreenTag.hidden, false);
  assert.equal(elements.liveScreenTag.textContent, "LIVE");
  assert.equal(navLive.classList.contains("is-live"), true);
  assert.equal(ui.getLog()[0].text, "Сеанс запущен");
  assert.equal(elements.liveMeta.innerHTML.includes("Live"), true);
  assert.equal(elements.liveMeta.innerHTML.includes("sess-1"), true);
  ui.liveUpdateElapsed();
  assert.match(elements.liveElapsedValue.textContent, /^\d\d:\d\d$/);

  // Screen capture is wired into the image and clears the placeholder.
  assert.equal(ui.liveScreenCapture({png_base64: "AAAA", width: 1366, height: 768}), true);
  assert.equal(elements.liveScreenImg.hidden, false);
  assert.match(elements.liveScreenImg.src, /^data:image\/png;base64,AAAA$/);
  assert.equal(elements.liveScreenOverlay.hidden, true);
  assert.equal(elements.liveScreenDims.textContent, "1366×768");

  // Pause disables the composer and shows resume/stop.
  ui.renderLive(snapshot("paused", session()));
  assert.equal(elements.liveState.textContent, "Пауза");
  assert.match(elements.liveControls.innerHTML, /Продолжить/);
  assert.equal(elements.livePrompt.disabled, true);
  assert.match(elements.liveComposerNote.textContent, /паузе/);
  assert.equal(elements.liveScreenTag.textContent, "ПАУЗА");
  assert.equal(ui.getLog()[0].text, "Пауза");

  // Resume.
  ui.renderLive(snapshot("live", session()));
  assert.equal(ui.getLog()[0].text, "Сеанс продолжен");
  assert.equal(elements.livePrompt.disabled, false);
  assert.equal(elements.liveScreenTag.textContent, "LIVE");

  // Local review: prominent card, composer blocked, only Stop available.
  ui.renderLive(snapshot("reviewing", session(), {id: "review-1", summary: "Win+R <b>test</b>"}));
  assert.equal(elements.liveState.textContent, "Нужно подтверждение");
  assert.equal(elements.liveReviewBox.hidden, false);
  assert.match(elements.liveReviewSummary.textContent, /Win\+R <b>test<\/b>/);
  assert.equal(elements.livePrompt.disabled, true);
  assert.match(elements.liveComposerNote.textContent, /подтверждения/);
  assert.match(elements.liveControls.innerHTML, /Остановить сеанс/);
  assert.doesNotMatch(elements.liveControls.innerHTML, /Разрешить|Подтвердить/);
  assert.match(ui.getLog()[0].text, /Ожидает локального подтверждения/);
  assert.equal(elements.liveScreenTag.textContent, "ПОДТВЕРЖДЕНИЕ");

  // Stop and then reset.
  ui.renderLive(snapshot("stopped", session()));
  assert.equal(elements.liveState.textContent, "Остановлен");
  assert.match(elements.liveControls.innerHTML, /Новый сеанс/);
  assert.match(elements.liveControls.innerHTML, /Сбросить/);
  assert.equal(elements.livePrompt.disabled, false);
  assert.match(elements.liveScreenOverlayTitle.textContent, /Сеанс завершён/);
  assert.equal(elements.liveScreenImg.hidden, true);
  assert.equal(elements.liveReviewBox.hidden, true);
  assert.equal(ui.getLog()[0].text, "Сеанс остановлен");
  ui.renderLive(snapshot("idle"));
  assert.equal(ui.getLog()[0].text, "Сеанс сброшен");
  assert.equal(navLive.classList.contains("is-live"), false);

  // Request submission -> pending transcript -> ready plan.
  let submitted = null;
  const requestNow = {
    id: "lr-1", text: "Что сейчас на экране?", status: "queued",
    created_at: new Date().toISOString(), reply: null, error: "",
  };
  const activeSession = session("sess-req");
  const requestUi = boot(async (url, opts) => {
    if (url === "/api/live/request") {
      submitted = JSON.parse(opts.body);
      return {live: snapshot("live", activeSession, null, 2, [requestNow])};
    }
    return {};
  });
  requestUi.renderLive(snapshot("live", activeSession));
  elements.livePrompt.value = "Что сейчас на экране?";
  await requestUi.sendLiveRequest();
  assert.deepEqual(submitted, {text: "Что сейчас на экране?", monitor_id: null});
  assert.equal(elements.livePrompt.value, "");
  assert.match(elements.liveTranscript.innerHTML, /Что сейчас на экране\?/);
  assert.match(elements.liveTranscript.innerHTML, /Запрос принят/);
  assert.equal(elements.liveReqCount.textContent, "1");
  assert.equal(elements.livePrompt.disabled, true);
  assert.equal(elements.liveSendBtn.disabled, true);
  assert.match(elements.liveSendBtn.textContent, /Обработка/);
  assert.equal(ui.toasts.length, 0);

  const ready = {
    ...requestNow, status: "ready",
    reply: {summary: "На экране открыт редактор.", steps: ["Проверьте окно.", "Сохраните файл."], clarification: "Уточните имя."},
  };
  requestUi.renderLive(snapshot("live", activeSession, null, 3, [ready]));
  assert.match(elements.liveTranscript.innerHTML, /На экране открыт редактор/);
  assert.match(elements.liveTranscript.innerHTML, /Сохраните файл/);
  assert.match(elements.liveTranscript.innerHTML, /Уточните имя/);
  assert.equal(elements.livePrompt.disabled, false);
  assert.match(elements.liveSendBtn.textContent, /План/);

  // Failed and cancelled states are rendered clearly.
  requestUi.renderLive(snapshot("live", activeSession, null, 4, [
    {...requestNow, status: "failed", error: "Провайдер вернул 401"},
  ]));
  assert.match(elements.liveTranscript.innerHTML, /Провайдер вернул 401/);
  assert.match(elements.liveTranscript.innerHTML, /live-msg agent failed/);
  assert.match(elements.liveTranscript.innerHTML, /Повторить/);
  requestUi.renderLive(snapshot("live", activeSession, null, 5, [
    {...requestNow, status: "cancelled", error: "Сеанс сброшен"},
  ]));
  assert.match(elements.liveTranscript.innerHTML, /Обработка отменена/);
  assert.match(elements.liveTranscript.innerHTML, /Сеанс сброшен/);

  // Offline and recovery.
  let offline = true;
  const offlineUi = boot(async url => {
    if (url === "/api/live") {
      if (offline) throw new Error("offline");
      return {live: snapshot("idle")};
    }
    return {};
  });
  offlineUi.renderLive(snapshot("idle"));
  await offlineUi.loadLive();
  assert.equal(elements.liveConnection.hidden, false);
  assert.equal(elements.liveBadge.textContent, "Нет связи");
  assert.equal(elements.liveOrb.dataset.state, "offline");
  assert.equal(elements.livePrompt.disabled, true);
  assert.match(elements.liveScreenOverlayTitle.textContent, /Нет связи/);
  assert.equal(offlineUi.getLog()[0].text, "Связь с агентом потеряна");
  offline = false;
  await offlineUi.loadLive();
  assert.equal(elements.liveConnection.hidden, true);
  assert.equal(elements.liveBadge.textContent, "Готов");
  assert.equal(elements.livePrompt.disabled, false);
  assert.match(elements.liveScreenOverlayTitle.textContent, /после запуска Live/);
  assert.match(offlineUi.getLog().map(item => item.text).join("|"), /Связь восстановлена/);

  // Action requests and restart.
  const actions = [];
  const actionSession = session("sess-action");
  const actionUi = boot(async (url, opts) => {
    const body = JSON.parse(opts.body || "{}");
    actions.push(body.action);
    if (body.action === "reset") return {live: snapshot("idle")};
    if (body.action === "start") return {live: snapshot("live", session("sess-restart"))};
    return {live: snapshot("paused", actionSession)};
  });
  actionUi.renderLive(snapshot("live", actionSession));
  await actionUi.liveAction("pause");
  assert.deepEqual(actions, ["pause"]);
  assert.match(elements.liveControls.innerHTML, /Продолжить/);
  actionUi.renderLive(snapshot("stopped", actionSession));
  await actionUi.liveAction("restart");
  assert.deepEqual(actions, ["pause", "reset", "start"]);
  assert.match(elements.liveControls.innerHTML, /Пауза/);

  // Viewer can inspect but cannot send requests or capture screen.
  state.workspace = {id: "ws-test", role: "viewer"};
  const viewerUi = boot(async () => ({}));
  viewerUi.renderLive(snapshot("live", session("sess-viewer")));
  assert.equal(elements.livePrompt.disabled, true);
  assert.match(elements.liveComposerNote.textContent, /Наблюдатель/);
  assert.equal(elements.liveSendBtn.disabled, true);
  assert.equal(elements.liveExecuteBtn.disabled, true);
  assert.equal(elements.liveScreenRefresh.disabled, true);
  assert.match(elements.liveScreenOverlayTitle.textContent, /Только просмотр/);
  assert.match(elements.liveControls.innerHTML, /disabled/);
  state.workspace = null;

  // Retry a failed request.
  let retried = null;
  const retryUi = boot(async (url, opts) => {
    if (url === "/api/live/request") {
      retried = JSON.parse(opts.body);
      return {live: snapshot("live", activeSession, null, 6, [
        {...requestNow, status: "queued"},
      ])};
    }
    return {};
  });
  retryUi.renderLive(snapshot("live", activeSession, null, 6, [
    {...requestNow, id: "lr-failed", status: "failed", error: "Сбой", monitor_id: "disp-2"},
  ]));
  elements.livePrompt.value = "Мой черновик";
  await retryUi.retryLiveRequest("lr-failed");
  assert.deepEqual(retried, {text: "Что сейчас на экране?", monitor_id: "disp-2"});
  assert.equal(elements.livePrompt.value, "Мой черновик");
  assert.match(elements.liveTranscript.innerHTML, /Запрос принят/);

  // A slow GET started before a request must not overwrite the queued snapshot.
  let getCount = 0;
  let resolveStalePoll = null;
  const staleUi = boot(async (url, opts) => {
    if (url === "/api/live") {
      getCount += 1;
      if (getCount === 1) return {live: snapshot("live", activeSession)};
      if (getCount === 2) {
        return new Promise(resolve => {
          resolveStalePoll = () => resolve({live: snapshot("idle")});
        });
      }
      return {live: snapshot("live", activeSession)};
    }
    if (url === "/api/live/request") {
      return {live: snapshot("live", activeSession, null, 8, [
        {...requestNow, status: "queued"},
      ])};
    }
    return {};
  });
  staleUi.renderLive(snapshot("live", activeSession));
  await staleUi.loadLive();
  const pendingPoll = staleUi.loadLive();
  await Promise.resolve();
  elements.livePrompt.value = "Что сейчас на экране?";
  await staleUi.sendLiveRequest();
  assert.match(elements.liveTranscript.innerHTML, /Запрос принят/);
  assert.ok(resolveStalePoll, "slow poll should be pending");
  resolveStalePoll();
  await pendingPoll;
  assert.match(elements.liveTranscript.innerHTML, /Запрос принят/);
  assert.equal(elements.livePrompt.disabled, true);
  assert.equal(elements.liveState.textContent, "Live");

  // Execute submission: queued execution blocks the composer; done renders steps.
  let executeBody = null;
  const executionNow = {
    id: "le-1", text: "Открой блокнот", status: "queued",
    created_at: new Date().toISOString(), summary: "", error: "",
    steps: [], step_count: 0, elapsed_ms: 0, monitor_id: null,
  };
  const executeUi = boot(async (url, opts) => {
    if (url === "/api/live/execute") {
      executeBody = JSON.parse(opts.body);
      return {live: snapshot("live", activeSession, null, 10, [], [executionNow])};
    }
    return {};
  });
  executeUi.renderLive(snapshot("live", activeSession));
  elements.livePrompt.value = "Открой блокнот";
  await executeUi.executeLiveRequest();
  assert.deepEqual(executeBody, {text: "Открой блокнот", monitor_id: null});
  assert.equal(elements.livePrompt.value, "");
  assert.equal(elements.liveExecuteBtn.disabled, true);
  assert.match(elements.liveExecuteBtn.textContent, /В очереди/);
  assert.equal(elements.liveSendBtn.disabled, true);
  assert.match(elements.liveTranscript.innerHTML, /Агент · выполнение/);
  assert.match(elements.liveTranscript.innerHTML, /Жду запуск/);
  assert.equal(elements.liveReqCount.textContent, "1");
  executeUi.renderLive(snapshot("live", activeSession, null, 11, [], [
    {...executionNow, status: "done", summary: "Блокнот открыт.",
      steps: [
        {summary: "Нажать «Пуск»", status: "executed", action_type: "click"},
        {summary: "Блокнот открыт.", status: "completed", action_type: "finish"},
      ], step_count: 2, elapsed_ms: 1000},
  ]));
  assert.match(elements.liveTranscript.innerHTML, /Блокнот открыт/);
  assert.match(elements.liveTranscript.innerHTML, /Нажать «Пуск»/);
  assert.match(elements.liveTranscript.innerHTML, /выполнено/);
  assert.equal(elements.livePrompt.disabled, false);
  assert.equal(elements.liveExecuteBtn.disabled, false);
  assert.match(elements.liveExecuteBtn.textContent, /Выполнить/);

  console.log("Live UI workspace smoke: OK");
}

run().catch(error => { console.error(error); process.exit(1); });
