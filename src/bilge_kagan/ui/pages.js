import { showSource } from "./chat.js";
import { T } from "./tr.js";
import { act, api, docList, dropFiles, fold, gb, h, icon, modelButton, num, openUrl, progress, toast, upload } from "./util.js";

// Her sayfa {root, update(state)}. update yalnızca görünen veri değişince çizer; böylece tıklamalar kaybolmaz.
function live(root, pick, draw) {
  let last = "";
  return {
    root,
    update(state) {
      const now = JSON.stringify(pick(state));
      if (now === last) return;
      last = now;
      root.replaceChildren(...draw(state).flat().filter(Boolean));
    },
  };
}

const job = (state, key) => state.jobs.find((j) => j.key === key);
const model = (state, id) => state.models.find((m) => m.id === id);
export const hasChatModel = (state) => state.models.some((m) => m.kind === "chat" && m.installed);
const modelName = (m) => [m.name, m.quant].filter(Boolean).join(" ");

// -- ilk açılış ------------------------------------------------------------------

export function setupPage() {
  const S = T.setup;
  let plan = null;
  const refresh = async () => { plan = await api("setup"); };
  const skip = () => h("div.skip", h("button.btn", { onclick: act(() => api("setup/skip", {})) }, S.skip), h("p.small.muted", S.skipHelp));
  const page = live(h("div.welcome"), (s) => [s.jobs, s.config, s.settings, s.models, plan, s.library.dir], (state) => {
    const head = [h("span.rune", { lang: "otk" }, T.rune)];
    const { jobs, config, hardware } = state;
    if (jobs.length) {
      const stopped = jobs.some((j) => j.state === "paused" || j.state === "error");
      const running = jobs.some((j) => j.state === "running");
      const names = (j) => (j.key === "runtime" ? "llama.cpp" : modelName(model(state, j.key.slice(6))));
      return [head, h("h1", S.installing), h("p.muted", S.installingLead),
        jobs.map((j) => h("div.card", h("strong", names(j)), j.state === "done" ? h("div.small.ok", "Tamam") : progress(j))),
        running
          ? h("button.btn", { onclick: act(() => Promise.all(jobs.map((j) => j.key === "runtime" ? api("runtime/pause", {}) : api(`models/${j.key.slice(6)}/pause`, {})))) }, S.pause)
          : stopped
            ? [h("button.btn.primary", { onclick: act(() => api("setup", {})) }, S.resume), skip()]
            : h("p.muted", S.almost)];
    }
    const chat = model(state, config.chat_model);
    const embed = model(state, config.embed_model);
    const row = (a, ...b) => [h("dt", a), h("dd", ...b)];
    const choice = (m, kind) => [modelName(m), " ",
      (m.found || m.external) && h("span.tag.on", S.found), " ",
      h("button.link", { onclick: act(async () => { await api("models/add", { kind }); await refresh(); }) }, S.pick), " ",
      state.settings[kind + "_model"] !== "auto" && h("button.link", { onclick: act(async () => {
        await api("settings", { [kind + "_model"]: "auto" });
        await refresh();
      }) }, S.suggested)];
    return [head, h("h1", T.app), h("p", S.lead),
      h("dl",
        row(S.gpu, hardware.gpu ? `${hardware.gpu.name}, ${Math.round(hardware.gpu.vram / 1024)} GB` : S.noGpu),
        row(S.ram, `${Math.round(hardware.ram / 1024)} GB`),
        row(S.model, choice(chat, "chat")), row(S.embed, choice(embed, "embed")),
        row(S.size, plan ? gb(plan.size) : "…"),
        row(S.folder, state.library.dir + " ", h("button.link", { onclick: act(() => api("folder", { key: "library_dir" })) }, S.change))),
      h("p.small.muted", S.privacy),
      h("button.btn.primary.big", { onclick: act(() => api("setup", {})) }, S.start),
      skip(),
      h("p.small.muted", { style: "margin-top:20px" }, T.abt.built + " — ", h("button.link", { onclick: () => openUrl("https://bilge.gov.tr/license") }, "bilge.gov.tr/license"))];
  });
  refresh().catch((e) => toast(e.message));
  return page;
}

// -- kütüphane -------------------------------------------------------------------

// Belgelerin içinde arama: modelsiz de çalışır (kelimelerle); arama modeli yüklüyse anlamca yakın yerler de gelir
function searchBox() {
  const L = T.lib;
  const results = h("div.found", { "aria-live": "polite" });
  let asked = "";
  let timer;
  const find = async () => {
    const query = input.value.trim();
    if (query === asked) return;
    asked = query;
    if (query.length < 2) return results.replaceChildren();
    try {
      const { hits, words } = await api("library/search?q=" + encodeURIComponent(query));
      if (query !== asked) return; // bu arada başka bir şey yazıldı
      const marked = (text) => text.split(/([^\p{L}\p{N}]+)/u).map((w) => (w && words.some((x) => fold(w).startsWith(x)) ? h("mark", w) : w));
      results.replaceChildren(...(hits.length
        ? hits.map((s) => h("button.card.hit", { onclick: () => showSource(s, query) },
          h("div.small.muted", s.path + (s.page ? `, ${T.chat.page(s.page)}` : "")), h("div", marked(s.text))))
        : [h("p.small.muted", L.nothing)]));
    } catch (e) {
      toast(e.message);
    }
  };
  const input = h("input", {
    type: "search", placeholder: L.search, "aria-label": L.search,
    oninput: () => {
      clearTimeout(timer);
      timer = setTimeout(find, 350);
    },
  });
  return h("div.librarysearch", input, results);
}

export function libraryPage(app) {
  const L = T.lib;
  const ask = (f, text) => act(() => app.askDocs([f.path], text));
  const row = (f) => h("div.doc",
    h("div.grow", h("div.name", f.path), h("div.small.muted", `${f.size < 1e6 ? Math.ceil(f.size / 1e3) + " KB" : gb(f.size)}, ${L.chunks(num(f.chunks))}`)),
    f.chunks > 0 && [h("button.btn.mini", { onclick: ask(f) }, L.ask),
      h("button.btn.mini", { title: T.chat.summarizeHelp, disabled: app.state.chat.state !== "ready", onclick: ask(f, T.chat.summaryText(1)) }, T.chat.summarize),
      h("button.btn.mini", { title: T.cards.makeHelp, onclick: act(() => app.makeCards([f.path])) }, T.cards.make)],
    h("button.btn.mini", { onclick: act(() => api("open", { doc: f.path })) }, L.openFile),
    h("button.icon", { title: T.remove, "aria-label": `${f.path}: ${T.remove}`, onclick: act(async () => {
      if (!confirm(L.confirmDelete(f.path))) return;
      await api("library/delete", { doc: f.path });
      toast(L.deleted);
    }) }, icon("close")));
  const files = h("div");
  let drawn = "";
  // Belgeler durumla birlikte gelmez: yalnızca kütüphane değişince okunur
  const updateFiles = (state) => {
    const l = state.library;
    const now = [l.dir, l.phase === "indexing" ? "…" + Math.floor(l.done / 50) : [l.files, l.chunks], state.chat.state].join("|");
    if (now === drawn) return;
    drawn = now;
    api("library/files").then((r) => {
      const typed = files.querySelector("input")?.value;
      if (now !== drawn) return;
      const parts = docList(r.files, row);
      files.replaceChildren(h("h2", L.files), ...parts);
      if (typed) {
        parts[0].value = typed;
        parts[0].dispatchEvent(new Event("input"));
      }
    }).catch((e) => toast(e.message));
  };
  const info = live(h("div"), (s) => [s.library, s.config, s.chat.state, s.embed], (state) => {
    const l = state.library;
    const bar = (d, t) => h("div.bar", h("i", { style: `width:${t ? (100 * d) / t : 0}%` }));
    let status;
    if (l.phase === "indexing") status = [h("div", L.indexing(num(l.done), num(l.total), l.name)), bar(l.done, l.total)];
    else if (l.phase === "ocr") status = [h("div", L.ocr(num(l.done), num(l.total), l.name)), bar(l.done, l.total)];
    else if (state.config.embed_device === "off") status = h("div.muted", L.embedOff);
    else if (state.embed.state === "error") status = [h("div.error", state.embed.error), h("button.link", { onclick: act(() => api("restart", {})) }, T.restart)];
    else if (l.embedded < l.chunks && state.embed.state === "stopped") status = h("div.muted", L.embedWaits(num(l.embedded), num(l.chunks)));
    else if (l.embedded < l.chunks) status = [h("div", L.embedding(num(l.embedded), num(l.chunks))), bar(l.embedded, l.chunks), h("div.small.muted", [l.eta && L.left(l.eta), L.embeddingHelp, state.config.embed_bulk && state.chat.state === "ready" && l.chunks - l.embedded >= 300 && L.bulkSoon].filter(Boolean).join(" "))];
    else status = l.files ? h("div.ok", L.upToDate) : null;
    const list = (title, help, files) => files.length
      ? h("details.card", h("summary", title, h("span.tag", num(files.length))), help && h("p.small.muted", help), h("ul.files.small", files.map((f) => h("li", f))))
      : null;
    return [h("div.card", h("div.row", h("strong.grow", { style: "overflow-wrap:anywhere" }, l.dir), h("span.muted", L.summary(num(l.files), num(l.chunks)))), status),
      l.error && h("p.error", l.error), list(L.textless, state.settings.ocr === "off" ? L.textlessOff : l.ocr_missing ? L.textlessMissing : L.textlessHelp, l.textless), list(L.failed, "", l.failed)];
  });
  const drop = h("div.drop", dropFiles(() => drop, async (dropped) => {
    const added = await upload(dropped);
    if (added.length) toast(L.uploaded(added.length));
  }), icon("upload"), L.drop);
  const root = h("div.page", h("h1", T.library), h("p.muted", L.lead), searchBox(),
    h("div.row",
      h("button.btn.primary", { onclick: act(() => api("library/open", {})) }, L.open),
      h("button.btn", { onclick: act(async () => {
        const { added } = await api("library/add", {});
        if (added) toast(L.uploaded(added));
      }) }, L.add),
      h("button.btn", { onclick: act(() => api("folder", { key: "library_dir" })) }, L.choose)),
    drop, info.root, files);
  return {
    root,
    update(state) {
      info.update(state);
      updateFiles(state);
    },
  };
}

// -- modeller --------------------------------------------------------------------

// Yazılan adres ve anahtar durum yenilenince silinmesin diye alanlar bir kez kurulur
function remoteCard(app) {
  const R = T.mod.remote;
  const { remote_on, remote_url } = app.state.settings;
  const enter = (e) => e.key === "Enter" && connect.click();
  const url = h("input", { id: "remote_url", value: remote_url, placeholder: "127.0.0.1:8080", spellcheck: false, onkeydown: enter });
  const key = h("input", { id: "remote_key", type: "password", autocomplete: "off", onkeydown: enter });
  const send = async (value) => {
    if (!url.value.trim()) throw new Error(R.noUrl);
    await api("remote", { url: url.value, key: value });
    key.value = "";
  };
  const connect = h("button.btn.primary", { onclick: act(() => send(key.value.trim() || undefined)) }, T.connect);
  const info = live(h("div"), (s) => [s.settings, s.chat, s.remote], (state) => {
    const { settings, chat, remote } = state;
    key.placeholder = remote.key ? R.keySaved : R.keyEmpty;
    const set = (name) => (e) => api("settings", { [name]: e.target.value === "" ? "auto" : name === "remote_ctx" ? Number(e.target.value) : e.target.value }).catch((err) => toast(err.message));
    const on = settings.remote_on;
    return [
      on && h("div.small" + (chat.state === "error" ? ".error" : chat.state === "ready" ? ".ok" : ".muted"), chat.state === "error" ? chat.error : `${T.status[chat.state === "stopped" ? "offline" : chat.state === "starting" ? "connecting" : chat.state]} · ${settings.remote_url}`),
      on && chat.state === "ready" && h("div.row",
        h("label.mode", R.model, h("select", { onchange: set("remote_model") }, remote.models.map((m) => h("option", { value: m, selected: m === remote.model }, m)))),
        h("label.mode", R.ctx, h("input", { type: "number", min: 2048, step: 1024, style: "width:110px", placeholder: chat.ctx, value: settings.remote_ctx === "auto" ? "" : settings.remote_ctx, onchange: set("remote_ctx") }))),
      (on || remote.key) && h("div.row",
        on && h("button.btn", { onclick: act(() => api("remote/off", {})) }, R.back),
        remote.key && h("button.link.small", { onclick: act(() => send("")) }, R.forget)),
    ];
  });
  const root = h("details.card", { open: remote_on || !hasChatModel(app.state) }, h("summary", h("strong", R.title)),
    h("p.small.muted", R.lead),
    h("div.remote", h("label", { htmlFor: "remote_url" }, R.url), url, h("label", { htmlFor: "remote_key" }, R.key), key, h("span"), h("div", connect)),
    info.root);
  return { root, update: info.update };
}

export function modelsPage(app) {
  const M = T.mod;
  const remote = remoteCard(app);
  const list = live(h("div"), (s) => [s.settings.remote_on, s.models, s.jobs, s.config, s.models_dir, s.chat.state, s.embed.state], (state) => {
    const { config } = state;
    const call = (m, action) => act(() => api(`models/${m.id}/${action}`, {}));
    const card = (m) => {
      const j = job(state, "model:" + m.id);
      const unused = m.kind === "chat" && state.settings.remote_on; // yerine dış sunucu kullanılıyor
      const chosen = m.id === config.chat_model || m.id === config.embed_model;
      const active = chosen && !unused;
      const running = j?.state === "running";
      const server = m.kind === "chat" ? state.chat.state : state.embed.state;
      const buttons = [];
      if (m.id === config.chat_model && m.installed && !unused) buttons.push(modelButton(app, state, server === "stopped" || server === "error" ? "button.btn.primary" : "button.btn"));
      if (running) buttons.push(h("button.btn", { onclick: call(m, "pause") }, M.pause));
      else if (!m.installed && !m.local) buttons.push(h("button.btn.primary", { onclick: call(m, "download") }, m.found ? M.useFound : m.partial ? M.resume : M.download));
      if (m.outdated && !running) buttons.push(h("button.btn.primary", { title: m.external ? M.updateExternal : "", onclick: call(m, "update") }, M.update(gb(m.size))));
      if (m.installed && !active) buttons.push(h("button.btn", { onclick: call(m, "use") }, M.use));
      if (m.installed || m.partial) buttons.push(h("button.btn", { onclick: act(() => api("show", { model: m.id })) }, T.show));
      if (!running && !chosen && (m.installed || m.partial || m.local)) {
        buttons.push(h("button.btn.danger", { onclick: act(async () => {
          if (m.local || m.external || confirm(M.confirm(modelName(m)))) await api(`models/${m.id}/delete`, {});
        }) }, m.local || m.external ? M.forget : M.remove));
      }
      return h("div.card" + (active ? ".active" : ""),
        h("div.row", h("div.grow",
          h("div.row", h("strong", modelName(m)), h("span.muted.small", gb(m.size)),
            active && h("span.tag.on", server === "ready" ? M.loaded : M.active), m.id === state.recommended && h("span.tag", M.recommended), m.outdated && h("span.tag", M.outdated)),
          h("div.small.muted", m.local ? `${M.local}: ${m.path}` : m.note),
          (m.found || m.external) && h("div.small.muted", { style: "overflow-wrap:anywhere" }, `${M.found}: ${m.found || m.path}`),
          m.local && !m.installed && h("div.small.error", M.missing)), buttons),
        j && (running || j.error) && progress(j));
    };
    const of = (kind) => state.models.filter((m) => m.kind === kind).map(card);
    const pageOf = (kind) => h("button.link.small", { onclick: () => openUrl(state.models.find((m) => m.kind === kind).page) }, M.page);
    return [h("div.row", h("h2.grow", M.chat), pageOf("chat")), of("chat"),
      h("div.row", h("button.btn", { onclick: act(() => api("models/add", {})) }, M.add),
        h("button.btn", { onclick: act(async () => toast(M.scanned((await api("models/scan", {})).found))) }, M.scan),
        h("button.btn", { onclick: act(async () => toast(M.checked((await api("models/check", {})).updates))) }, M.check)),
      h("div.row", h("h2.grow", M.embed), pageOf("embed")), of("embed"),
      h("p.small.muted", { style: "margin-top:20px" }, `${M.folder}: ${state.models_dir} `,
        h("button.link", { onclick: act(() => api("folder", { key: "models_dir" })) }, T.setup.change))];
  });
  return {
    root: h("div.page", h("h1", T.models), h("p.muted", M.lead), remote.root, list.root),
    update(state) {
      remote.update(state);
      list.update(state);
    },
  };
}

// -- ayarlar ---------------------------------------------------------------------

const CHOICES = {
  ctx: ["auto", 8192, 16384, 24576, 32768, 40960],
  embed_device: ["auto", "cpu", "gpu", "off"],
  backend: ["auto", "cuda", "vulkan", "rocm", "cpu"],
  kv_type: ["auto", "f16", "q8_0", "q4_0"],
  flash_attn: ["auto", "on", "off"],
  theme: ["system", "light", "dark"],
  text_size: ["small", "normal", "large", "huge"],
  ocr: ["on", "off"],
  check_updates: ["on", "off"],
  model_updates: ["notify", "install", "off"],
};
const NUMBERS = {
  gpu_layers: [0, 999, 1], threads: [1, 256, 1], embed_threads: [1, 256, 1], temperature: [0, 2, 0.05],
  top_p: [0.05, 1, 0.01], presence_penalty: [0, 2, 0.1], repeat_penalty: [1, 2, 0.01], max_tokens: [256, 32768, 256],
};

export function settingsPage(app) {
  const S = T.set;
  const saved = app.state.settings;
  let draft = {};
  const hints = {};
  const value = (key) => draft[key] ?? saved[key];
  const memory = h("div.memory");
  const save = h("button.btn.primary", { onclick: act(async () => {
    await api("settings", draft);
    toast(S.saved);
    app.go("settings", true);
  }) }, S.save);
  const bar = h("div.row.sticky", { hidden: true }, save, h("button.btn", { onclick: () => app.go("settings", true) }, S.undo));

  const show = (key, v) => (typeof v === "number" ? num(v) : S.options[v] || (v === "auto" ? S.auto : v));

  async function changed(key, v) {
    draft[key] = v;
    if (v === saved[key]) delete draft[key];
    bar.hidden = !Object.keys(draft).length;
    try {
      paint(await api("preview", draft));
      save.disabled = false;
    } catch (e) {
      save.disabled = true;
      memory.replaceChildren(h("div.small.error", e.message));
    }
  }

  function paint(cfg) {
    for (const [key, el] of Object.entries(hints)) {
      const v = key === "backend" ? cfg.backend.replace(/-.*/, "") : cfg[key];
      el.textContent = value(key) === "auto" && v !== "auto" ? S.chosen(show(key, v)) : "";
    }
    const g = (mib) => (mib / 1024).toLocaleString("tr", { maximumFractionDigits: 1 });
    const known = !value("chat_model").startsWith("yerel-");
    if (!cfg.vram_total || !known) return memory.replaceChildren(h("div.small.muted", cfg.vram_total ? S.vramUnknown : S.vramCpu));
    const percent = Math.min(100, (100 * cfg.vram_used) / cfg.vram_total);
    memory.replaceChildren(
      h("div.small" + (cfg.fits ? ".muted" : ".error"), S.vram(g(cfg.vram_used), g(cfg.vram_total)) + (cfg.fits ? "" : ". " + S.over)),
      h("div.bar" + (cfg.fits ? "" : ".over"), h("i", { style: `width:${percent}%` })));
  }

  function instructions() {
    const [name, help] = S.fields.instructions;
    return h("div.card.fields", h("div.field.wide", h("label", { htmlFor: "instructions" }, name),
      h("textarea", { id: "instructions", rows: 3, maxLength: 2000, value: saved.instructions, oninput: (e) => changed("instructions", e.target.value.trim()) }),
      h("div.help", help)));
  }

  function backup() {
    const B = S.backup;
    return [h("h2", B.title), h("div.card", h("p.small.muted", B.help), h("div.row",
      h("button.btn", { onclick: act(async () => {
        if ((await api("backup", {})).saved) toast(B.saved);
      }) }, B.save),
      h("button.btn", { onclick: act(async () => {
        if (confirm(B.confirm) && (await api("restore", {})).restored) location.reload();
      }) }, B.restore)))];
  }

  function field(key) {
    const [name, help] = S.fields[key];
    let input;
    if (CHOICES[key]) {
      const options = CHOICES[key].includes(saved[key]) ? CHOICES[key] : [...CHOICES[key], saved[key]];
      input = h("select", { id: key, onchange: (e) => changed(key, options[e.target.selectedIndex]) },
        options.map((v) => h("option", { selected: v === saved[key] }, show(key, v))));
    } else {
      const [min, max, step] = NUMBERS[key];
      const auto = key in app.state.config; // Otomatik seçeneği olan sayı: boş bırakılır
      input = h("input", { id: key, type: "number", min, max, step, placeholder: auto ? S.auto : "",
        value: saved[key] === "auto" ? "" : saved[key],
        onchange: (e) => changed(key, e.target.value === "" ? (auto ? "auto" : saved[key]) : Number(e.target.value)) });
    }
    hints[key] = h("div.value");
    return h("div.field", h("label", { htmlFor: key }, name), input, help ? h("div.help", help) : h("div.help"), hints[key]);
  }
  const group = (title, keys, ...rest) => [title && h("h2", title), h("div.card.fields", keys.map(field), rest)];

  const runtime = live(h("div.card"), (s) => [s.runtime, s.config.backend, s.jobs.filter((j) => j.key === "runtime"), s.settings.runtime_previous], (state) => {
    const { active, installed } = state.runtime;
    const j = job(state, "runtime");
    const call = (what) => act(() => api("runtime/" + what, {}));
    const wanted = state.config.backend;
    const names = { "cuda-13": "CUDA 13", "cuda-12": "CUDA 12", vulkan: "Vulkan", rocm: "ROCm", cpu: "CPU" };
    const before = installed.find((r) => r.id === state.settings.runtime_previous && r.ok);
    const body = [h("div", active ? S.runtime(active.name, active.tag) : S.runtimeNone)];
    if (active && !active.ok) body.push(h("p.error", S.runtimeBroken));
    body.push(h("div.small.muted", { style: "overflow-wrap:anywhere" }, `${S.runtimeFolder}: ${state.runtime_dir} `,
      h("button.link", { onclick: act(() => api("show", {})) }, T.show)));
    if (j && (j.state === "running" || j.error)) body.push(progress(j));
    if (j?.state === "running") body.push(h("button.btn", { onclick: call("pause") }, T.setup.pause));
    else {
      body.push(h("div.row", { style: "margin-top:10px" },
        (!active || !active.ok) && h("button.btn.primary", { onclick: call("install") }, active ? S.repair : S.install),
        active?.ok && active.backend !== wanted && h("button.btn.primary", { onclick: call("install") }, S.switchTo(names[wanted])),
        h("button.btn", { onclick: call("update") }, S.update),
        before && h("button.btn", { onclick: call("rollback") }, S.back(`${before.name} ${before.tag}`)),
        h("button.btn", { onclick: act(() => api("logs", {})) }, S.logs)));
    }
    body.push(h("p.small.muted", { style: "margin:10px 0 0" }, S.updateHelp));
    return body;
  });

  const version = live(h("div.card"), (s) => [s.version, s.update, s.jobs.filter((j) => j.key === "app-update")], (state) => {
    const { update } = state;
    const j = job(state, "app-update");
    const call = (what) => act(() => api("update/" + what, {}));
    const body = [h("div", S.app.current(state.version))];
    if (update.version) {
      body.push(h("p", { style: "margin-top:8px" }, h("strong", S.app.available(update.version, update.size && gb(update.size)))));
      if (update.notes) body.push(h("details", h("summary", S.app.notes), h("div.small.notes", update.notes)));
    } else if (update.state === "ready") body.push(h("div.small.ok", S.app.latest));
    else if (update.state === "error") body.push(h("div.small.error", S.app.error));
    if (j && (j.state === "running" || j.error)) body.push(progress(j));
    body.push(h("div.row", { style: "margin-top:10px" },
      j?.state === "running" ? h("button.btn", { onclick: call("pause") }, T.setup.pause)
        : update.installable && h("button.btn.primary", { onclick: call("install") }, S.app.install),
      update.version && h("button.btn", { onclick: () => openUrl(update.page) }, S.app.page),
      !update.version && h("button.btn", { disabled: update.state === "checking", onclick: call("check") }, update.state === "checking" ? S.app.checking : S.app.check)));
    if (update.version) body.push(h("p.small.muted", { style: "margin:10px 0 0" }, S.app.help));
    return body;
  });

  const tabs = {
    model: h("div",
      group("", ["ctx", "backend", "embed_device"], memory),
      h("details", h("summary", S.advanced),
        group(S.groups.chat, ["kv_type", "gpu_layers", "flash_attn", "threads"]),
        group(S.groups.embed, ["embed_threads"]))),
    sampling: h("div", instructions(), group("", ["temperature", "top_p", "presence_penalty", "repeat_penalty", "max_tokens"])),
    llama: h("div", runtime.root),
    app: h("div", version.root, group("", ["theme", "text_size", "ocr", "check_updates", "model_updates"]), backup()),
  };
  // Kaydedilmemiş değişiklikler sekme değişince kaybolmaz: hepsi sayfada durur, biri görünür
  const tabButtons = Object.fromEntries(Object.keys(tabs).map((key) => [key, h("button", { onclick: () => open(key) }, S.tabs[key])]));
  function open(key) {
    app.settingsTab = key;
    for (const k of Object.keys(tabs)) {
      tabs[k].hidden = k !== key;
      tabButtons[k].setAttribute("aria-pressed", k === key);
    }
  }
  open(app.settingsTab || "model");

  const root = h("div.page", h("h1", T.settings), h("p.muted", S.lead),
    h("div", h("div.tabs", Object.values(tabButtons))), Object.values(tabs), bar);
  paint(app.state.config);
  return {
    root,
    update(state) {
      runtime.update(state);
      version.update(state);
    },
  };
}

// -- hakkında --------------------------------------------------------------------

export function aboutPage() {
  const A = T.abt;
  return live(h("div.page"), (s) => s.version, (state) => [
    h("div.hero", h("div.rune", { lang: "otk" }, T.rune), h("h1", T.app), h("p.muted", A.version(state.version)),
      h("button.btn", { onclick: () => openUrl("https://github.com/salihyesil59/bilge-kagan-app") }, A.code)),
    h("div.card",
      h("p", h("strong", A.built), " — ", h("button.link", { onclick: () => openUrl("https://bilge.gov.tr/license") }, "https://bilge.gov.tr/license")),
      h("p.muted", A.builtTr), h("p", A.text), h("p", A.ai)),
    h("p.small.muted", A.license), h("p.small.muted", A.uses),
  ]);
}
