import { copy, render } from "./markdown.js";
import { speak } from "./speech.js";
import { T } from "./tr.js";
import { act, api, docList, dropFiles, FILES, finished, h, icon, modelButton, openUrl, toast, upload } from "./util.js";

const C = T.chat;

export class ChatView {
  // app: {state, refreshChats, go}
  constructor(app) {
    this.app = app;
    this.id = null;
    this.plain = false; // düz sohbet: araç ve sistem mesajı yok
    this.docs = []; // sohbetin sınırlandığı belgeler; boşsa bütün kütüphane
    this.editing = false; // yazı kutusundaki metin son sorunun yerine geçecek
    this.busy = false;
    this.reading = false; // eklenen dosya aramaya hazırlanıyor
    const drop = dropFiles(() => this.box, (files) => this.addFiles(files));
    this.log = h("div", { id: "log", ...drop });
    this.notice = h("div.notice");
    this.input = h("textarea", {
      rows: 1, placeholder: C.placeholder, "aria-label": C.placeholder,
      oninput: () => {
        this.grow();
        if (this.app.state.chat.state === "resting" && !this.woken) {
          this.woken = true;
          api("wake", {}).catch((e) => toast(e.message));
        }
      },
      onkeydown: (e) => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          this.send();
        } else if (e.key === "Escape" && this.editing) this.stopEdit(true);
      },
    });
    this.button = h("button.btn.primary.right", { onclick: () => (this.busy ? this.stop() : this.send()) }, C.send);
    this.modes = Object.fromEntries(["library_mode", "web_mode"].map((key) => [key, h("select", {
      title: C.modeHelp,
      onchange: (e) => api("settings", { [key]: e.target.value }).catch((err) => toast(err.message)),
    }, Object.entries(C.modes).map(([v, label]) => h("option", { value: v }, label)))]));
    this.modeRow = [
      h("label.mode", T.library, this.modes.library_mode),
      h("label.mode", C.web, this.modes.web_mode),
    ];
    this.pick = h("button.link.small", { title: C.docsHelp, onclick: act(() => this.pickDocs()) }, C.docs);
    this.prompts = h("button.link.small", { title: C.promptsHelp, onclick: act(() => this.pickPrompt()) }, C.prompts);
    this.file = h("input", { type: "file", multiple: true, accept: FILES, hidden: true, onchange: act(async () => {
      const files = [...this.file.files];
      this.file.value = "";
      await this.addFiles(files);
    }) });
    this.attach = h("button.link.small", { title: C.attachHelp, onclick: () => this.file.click() }, C.attach);
    this.fileRow = h("div.step.busy", { hidden: true });
    this.docRow = h("div.docs", { hidden: true });
    this.editRow = h("div.notice", { hidden: true }, h("span.grow", C.editing), h("button.link.small", { onclick: () => this.stopEdit(true) }, T.cancel));
    this.plainNote = h("span.mode", { title: C.plainHelp, hidden: true }, C.plainNote);
    this.box = h("div.box", this.fileRow, this.docRow, this.input, h("div.row",
      this.modeRow,
      this.attach,
      this.pick,
      this.prompts,
      this.plainNote,
      this.button), this.file);
    this.root = [this.log, h("div", { id: "composer", ...drop }, this.notice, this.editRow, this.box)];
  }

  grow() {
    this.input.style.height = "auto";
    this.input.style.height = this.input.scrollHeight + "px";
  }

  // Durum her yenilendiğinde: seçiciler, model durumu
  update(state) {
    for (const [key, select] of Object.entries(this.modes)) {
      if (document.activeElement !== select) select.value = state.settings[key];
    }
    const { state: s, error, notice } = state.chat;
    const remote = state.settings.remote_on;
    const shown = [s, error, notice, remote].join("|");
    if (shown !== this.shown) { // her yenilemede çizilirse tıklama kaybolabilir
      this.shown = shown;
      const off = s === "stopped" || s === "starting" || s === "error";
      this.notice.classList.toggle("off", off);
      this.notice.replaceChildren(
        h("span.grow" + (s === "error" ? ".error" : ""), s === "ready" ? notice : s === "resting" ? C.resting : s === "stopped" ? (remote ? C.unlinked : C.unloaded) : s === "error" ? error : T.status[s]),
        off ? modelButton(this.app, state, s === "starting" ? "button.btn" : "button.btn.primary") : "");
    }
    if (s !== "resting") this.woken = false;
    this.button.disabled = !this.busy && (this.reading || (s !== "ready" && s !== "resting"));
    if (this.hello) this.hello.textContent = this.plain ? C.helloPlain : this.docs.length ? C.helloDocs : state.library.files ? C.helloLibrary(state.library.files) : C.helloEmpty;
  }

  setPlain(plain) {
    this.plain = plain;
    for (const label of this.modeRow) label.hidden = plain;
    this.pick.hidden = this.attach.hidden = plain;
    this.plainNote.hidden = !plain;
  }

  // Sohbeti belgelerle sınırlar; kayıtlı sohbette seçim de kaydedilir
  setDocs(docs) {
    this.docs = docs;
    this.drawDocs();
    if (this.hello) this.update(this.app.state);
    if (this.id) api("chats/" + this.id, { docs }, "PATCH").catch((e) => toast(e.message));
  }

  drawDocs() {
    const { docs, busy } = this;
    this.docRow.hidden = !docs.length;
    this.modeRow[0].hidden = this.plain || docs.length > 0; // belge seçiliyken her zaman onlarda aranır
    this.pick.disabled = busy;
    this.docRow.replaceChildren(
      ...docs.map((d) => h("span.chip", { title: d }, h("span", d.split("/").pop()),
        h("button.icon", { title: C.dropDoc(d), "aria-label": C.dropDoc(d), disabled: busy, onclick: () => this.setDocs(docs.filter((x) => x !== d)) }, icon("close")))),
      h("button.btn.mini", { title: C.summarizeHelp, disabled: busy, onclick: () => this.send(false, C.summaryText(docs.length)) }, C.summarize),
      h("button.btn.mini", { title: T.cards.makeHelp, disabled: busy, onclick: () => this.app.makeCards(docs) }, T.cards.make));
  }

  // Dosyaları kütüphaneye ekler, okunmalarını bekler ve sohbeti onlarla sınırlar
  async addFiles(files) {
    if (this.plain) return toast(C.attachPlain);
    if (this.busy || this.reading) return toast(C.attachBusy);
    const chat = this.id;
    this.reading = true;
    this.fileRow.textContent = C.reading(files.map((f) => f.name).join(", "));
    this.fileRow.hidden = false;
    this.update(this.app.state);
    try {
      const added = await upload(files);
      let known = new Map();
      for (let i = 0; i < 90 && !added.every((path) => known.has(path)); i++) { // büyük belgede bir dakikayı bulabilir
        await new Promise((r) => setTimeout(r, i < 10 ? 300 : 700));
        known = new Map((await api("library/files")).files.map((f) => [f.path, f.chunks]));
      }
      const ready = added.filter((path) => known.get(path));
      if (ready.length < added.length) toast(C.unread(added.filter((path) => !known.get(path)).join(", ")));
      if (ready.length && this.id === chat && !this.plain) this.setDocs([...new Set([...this.docs, ...ready])]);
    } finally {
      this.reading = false;
      this.fileRow.hidden = true;
      this.update(this.app.state);
    }
  }

  async pickDocs() {
    const [{ files }, saved] = await Promise.all([api("library/files"), api("saved/collection")]);
    const paths = new Set(files.map((f) => f.path));
    const chosen = new Set(this.docs);
    const apply = () => this.setDocs([...chosen]);
    let collections = saved.items;
    const name = h("input.grow", { placeholder: C.collectionName, "aria-label": C.collectionName, maxLength: 80, onkeydown: (e) => e.key === "Enter" && store.click() });
    const store = h("button.btn", { onclick: act(async () => {
      collections = (await api("saved/collection", { name: name.value, docs: [...chosen] })).items;
      name.value = "";
      draw();
    }) }, T.save);
    const use = (c) => {
      if (this.busy) return;
      const docs = c.data.filter((d) => paths.has(d)); // silinen belgeler atlanır
      if (!docs.length) return toast(C.collectionGone);
      chosen.clear();
      docs.forEach((d) => chosen.add(d));
      apply();
      draw();
    };
    const draw = () => {
      files.sort((a, b) => chosen.has(b.path) - chosen.has(a.path)); // seçililer üstte; sıralama kararlıdır
      openPanel(C.docs,
        h("p.small.muted", C.docsLead),
        collections.length ? h("div.docs", { "aria-label": C.collections }, collections.map((c) => h("span.chip",
          h("button", { title: c.data.join("\n"), onclick: () => use(c) }, `${c.name} (${c.data.length})`),
          forget("collection", c.name, (items) => { collections = items; draw(); })))) : "",
        h("button.link.small", { onclick: () => { if (this.busy) return; chosen.clear(); apply(); draw(); } }, C.docsClear),
        ...docList(files, (f) => h("label.doc", h("input", {
          type: "checkbox", checked: chosen.has(f.path),
          onchange: (e) => {
            if (this.busy) return (e.target.checked = chosen.has(f.path)); // cevap yazılırken seçim değişmez
            chosen[e.target.checked ? "add" : "delete"](f.path);
            saveRow.hidden = !chosen.size;
            apply();
          },
        }), h("span.grow", f.path))),
        saveRow);
      saveRow.hidden = !chosen.size;
    };
    const saveRow = h("div.row.saverow", name, store);
    draw();
  }

  async pickPrompt() {
    let { items } = await api("saved/prompt");
    const name = h("input", { placeholder: C.promptName, "aria-label": C.promptName, maxLength: 80 });
    const text = h("textarea", { placeholder: C.promptText, "aria-label": C.promptText, rows: 4, value: this.input.value });
    const use = (p) => {
      const typed = this.input.value.trim();
      this.input.value = p.data + (typed && !p.data.includes(typed) ? (/\s$/.test(p.data) ? "" : " ") + typed : "");
      this.grow();
      this.input.focus();
    };
    const row = (p, own) => h("div.doc", h("button.prompt.grow", { onclick: () => use(p) }, h("strong", p.name), h("span.small.muted", p.data)),
      own && forget("prompt", p.name, (left) => { items = left; draw(); }));
    const draw = () => openPanel(C.prompts, h("p.small.muted", C.promptsLead),
      h("div.doclist", items.map((p) => row(p, true)), C.promptDefaults.map((p) => row(p))),
      h("h2", C.promptNew), h("div.newprompt", name, text, h("button.btn", { onclick: act(async () => {
        ({ items } = await api("saved/prompt", { name: name.value, text: text.value }));
        name.value = text.value = "";
        draw();
      }) }, T.save)));
    draw();
  }

  startEdit() {
    const asked = [...this.log.querySelectorAll(".user")].pop();
    if (!asked || this.busy) return;
    this.editing = true;
    this.editRow.hidden = false;
    this.input.value = asked.textContent;
    this.grow();
    this.input.focus();
  }

  stopEdit(clear) {
    if (!this.editing) return;
    this.editing = false;
    this.editRow.hidden = true;
    if (clear) this.input.value = "";
    this.grow();
  }

  async open(id, plain = false) {
    this.id = id;
    this.hello = null;
    this.stopEdit(true);
    this.log.replaceChildren();
    if (!id) {
      this.setPlain(plain);
      this.docs = [];
      this.drawDocs();
      this.hello = h("p.muted");
      this.log.append(h("div.empty", h("div.rune", { lang: "otk" }, T.rune), h("h1", C.hello), this.hello,
        h("p.small.muted", C.aiNote)));
    } else {
      const { messages, plain, docs } = await api("chats/" + id);
      if (this.id !== id) return;
      this.setPlain(plain);
      this.docs = docs;
      this.drawDocs();
      for (const m of messages) {
        if (m.role === "user") this.addUser(m.content);
        else {
          const a = new Answer(this);
          a.load(m.content, m.data);
          this.log.append(a.root);
        }
      }
      this.showAgain();
      this.log.scrollTop = this.log.scrollHeight;
    }
    this.input.focus();
  }

  addUser(text) {
    this.log.append(h("div.user", text));
  }

  showAgain() {
    this.log.querySelectorAll(".again").forEach((b) => b.remove());
    const last = this.log.lastElementChild?.querySelector(".actions");
    if (last) last.append(
      h("button.icon.again", { onclick: () => this.send(true) }, C.again),
      h("button.icon.again", { onclick: () => this.startEdit() }, C.edit),
      h("button.icon.again", { title: C.printHelp, onclick: () => this.print() }, C.print));
  }

  // Yazdırma penceresini açar; belge adı, PDF için önerilen dosya adıdır
  print() {
    const title = document.title;
    document.title = document.querySelector("#chats .item.active > button")?.title || title;
    window.print();
    document.title = title;
  }

  // again: son soruyu yeniden sorar. preset: yazı kutusundaki yerine gönderilecek metin
  async send(again = false, preset) {
    const text = again ? "" : preset ?? this.input.value.trim();
    if (this.busy || this.button.disabled || (!again && !text)) return;
    const edited = this.editing && !again && !preset;
    const replace = again || edited; // sunucudaki son soru ve cevap silinir
    if (replace) this.log.lastElementChild.remove();
    if (edited) this.log.lastElementChild.remove();
    this.stopEdit(!edited);
    if (!again) {
      if (!this.id) this.log.replaceChildren();
      this.hello = null;
      this.addUser(text);
      if (!preset) this.input.value = "";
      this.grow();
    }
    const answer = new Answer(this);
    this.log.append(answer.root);
    this.setBusy(true);
    this.log.scrollTop = this.log.scrollHeight;
    const started = this.id;
    try {
      const r = await fetch("/api/ask", { method: "POST", body: JSON.stringify({ chat: this.id, text, again: replace, plain: this.plain, docs: this.docs }) });
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let rest = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const lines = (rest + value).split("\n");
        rest = lines.pop();
        for (const line of lines.filter(Boolean)) {
          const event = JSON.parse(line);
          if (event.type === "chat") {
            if (this.id === started) this.id = event.id; // kullanıcı bu arada başka sohbete geçmiş olabilir
            this.app.refreshChats();
          } else if (event.type === "busy") {
            toast(event.text);
            if (replace && this.id === started) await this.open(started); // son soru ve cevap yerinde duruyor
            else {
              answer.root.previousElementSibling?.remove();
              answer.root.remove();
            }
            if (!again && !preset) this.input.value = text;
            this.grow();
          } else {
            const follow = this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 80;
            answer.handle(event);
            if (follow) requestAnimationFrame(() => (this.log.scrollTop = this.log.scrollHeight));
          }
        }
      }
    } catch {
      answer.handle({ type: "error", text: T.lost });
    } finally {
      this.setBusy(false);
      this.showAgain();
      this.app.refreshChats();
      finished();
    }
  }

  // Sohbetin bu cevaba kadarki kopyasını açar; eskisi olduğu gibi kalır
  async branch(answer) {
    const answers = [...this.log.querySelectorAll(".answer")].indexOf(answer) + 1;
    const { id } = await api(`chats/${this.id}/copy`, { answers });
    await this.app.go("chat", id);
    await this.app.refreshChats();
    toast(C.branched);
  }

  setBusy(busy) {
    this.busy = busy;
    this.button.textContent = busy ? C.stop : C.send;
    this.button.disabled = false;
    this.drawDocs();
  }

  stop() {
    api("stop", {}).catch((e) => toast(e.message));
  }
}

class Answer {
  constructor(view) {
    this.view = view;
    this.sources = new Map();
    this.text = "";
    this.thought = "";
    this.steps = {};
    this.thinkText = h("div");
    this.thinkLabel = h("summary", C.thinking);
    this.think = h("details.think", { hidden: true }, this.thinkLabel, this.thinkText);
    this.stepBox = h("div");
    this.body = h("div");
    this.foot = h("div");
    this.wait = h("div.step.busy", C.thinking);
    this.root = h("div.answer", this.stepBox, this.think, this.wait, this.body, this.foot);
  }

  load(content, data) {
    this.wait.remove();
    for (const s of data.sources || []) this.sources.set(s.n, s);
    for (const [i, s] of (data.steps || []).entries()) {
      this.addStep(i, s.name, s.args);
      this.endStep(i, (s.sources || []).length, s.error);
    }
    this.thought = data.reasoning || "";
    this.text = content;
    this.finish(data.error);
  }

  handle(e) {
    if (e.type === "reasoning") {
      this.thought += e.text;
      this.think.hidden = false;
      this.thinkText.textContent = this.thought;
      this.wait.hidden = true;
      this.thinkLabel.textContent = C.thinking;
    } else if (e.type === "content") {
      this.text += e.text;
      this.wait.hidden = true;
      this.thinkLabel.textContent = C.thought;
      this.draw();
    } else if (e.type === "reset") {
      this.text = e.content;
      this.draw();
    } else if (e.type === "tool") {
      this.addStep(e.id, e.name, e.args);
      this.thought += this.thought ? "\n\n" : "";
    } else if (e.type === "progress") {
      this.steps[e.id].querySelector(".n").textContent = C.part(e.done + 1, e.total);
    } else if (e.type === "tool_result") {
      for (const s of e.sources) this.sources.set(s.n, s);
      this.endStep(e.id, e.sources.length, e.error);
    } else if (e.type === "notice") {
      this.foot.append(h("div.small.muted", e.text));
    } else if (e.type === "done") {
      this.text = e.content;
      this.finish();
    } else if (e.type === "error") {
      this.finish(e.text);
    }
  }

  addStep(id, name, args) {
    const what = args.query || (this.sources.get(Number(args.source))?.title ?? args.source ?? "");
    this.steps[id] = h("div.step.busy", h("span", `${C.steps[name] || name}: `, h("b", what), h("span.n")));
    this.stepBox.append(this.steps[id]);
  }

  endStep(id, count, error) {
    const el = this.steps[id];
    el.classList.remove("busy");
    const search = /arandı/.test(el.textContent);
    el.querySelector(".n").textContent = error ? ` (${C.failed})` : search ? ` (${C.found(count)})` : "";
  }

  // Akış sırasında kare başına en çok bir kez çizilir
  draw() {
    if (this.pending) return;
    this.pending = requestAnimationFrame(() => {
      this.pending = null;
      this.paint();
    });
  }

  paint() {
    this.body.replaceChildren(this.text ? render(this.text, (n) => this.cite(n)) : "");
  }

  cite(n) {
    const s = this.sources.get(n);
    return s && h("button.cite", { title: label(s), onclick: (e) => showSource(s, citedText(e.currentTarget)) }, String(n));
  }

  finish(error) {
    if (this.pending) cancelAnimationFrame(this.pending);
    this.pending = null;
    this.wait.remove();
    this.think.hidden = !this.thought;
    this.thinkText.textContent = this.thought;
    this.thinkLabel.textContent = C.thought;
    this.paint();
    if (error) this.foot.append(h("div.error", error));
    if (this.sources.size) {
      const used = new Set([...this.text.matchAll(/\[(\d{1,3})\]/g)].map((m) => Number(m[1])));
      const list = [...this.sources.values()].sort((a, b) => used.has(b.n) - used.has(a.n) || a.n - b.n);
      this.foot.append(h("details.sources", { open: true },
        h("summary.small.muted", `${C.sources} (${list.length})`),
        list.map((s) => h("button" + (used.has(s.n) ? ".used" : ""), { onclick: () => {
          const cite = [...this.body.querySelectorAll(".cite")].find((c) => c.textContent === String(s.n));
          showSource(s, cite && citedText(cite));
        } }, `[${s.n}] ${label(s)}`))));
    }
    this.foot.append(h("div.actions", this.text ? [
      h("button.icon", { onclick: () => copy(this.text) }, T.copy),
      h("button.icon", { title: C.speakHelp, onclick: (e) => speak(this.body, e.currentTarget) }, C.speak),
      h("button.icon", { title: C.toCardHelp, onclick: act(() => this.toCard()) }, C.toCard),
      h("button.icon", { title: C.branchHelp, onclick: act(() => this.view.branch(this.root)) }, C.branch),
    ] : ""));
  }

  // Soruyu ve cevabı, düzenlenebilir bir bilgi kartı olarak panelde açar
  async toCard() {
    const K = T.cards;
    const { decks } = await api("decks");
    const used = [...this.text.matchAll(/\[(\d{1,3})\]/g)].map((m) => this.sources.get(Number(m[1]))).filter(Boolean);
    const clean = this.text.replace(/\s*\[(\d{1,3})\]/g, (all, n) => (this.sources.has(Number(n)) ? "" : all));
    const question = h("textarea", { rows: 3, maxLength: 1000, value: this.root.previousElementSibling?.textContent ?? "", "aria-label": K.question });
    const answer = h("textarea", { rows: 10, maxLength: 4000, value: clean.slice(0, 4000), "aria-label": K.answer });
    const name = h("input", { value: K.fromChat, maxLength: 120, "aria-label": K.deckName, hidden: decks.length > 0 });
    const deck = h("select", { "aria-label": K.deck, onchange: () => (name.hidden = deck.value !== "") },
      decks.map((d) => h("option", { value: d.id }, d.name)), h("option", { value: "" }, K.create));
    const panel = openPanel(C.toCard, h("p.small.muted", K.shorten), h("div.newprompt",
      h("label", K.question), question, h("label", K.answer), answer, h("label", K.deck), deck, name,
      h("button.btn.primary", { onclick: act(async () => {
        await api("cards", { deck: Number(deck.value) || null, name: name.value, question: question.value, answer: answer.value, source: used[0] });
        panel.hidden = true;
        toast(K.added);
      }) }, T.save)));
  }
}

function label(s) {
  return s.type === "web" ? `${s.title} (${new URL(s.url).hostname})` : s.title + (s.page ? `, ${C.page(s.page)}` : "");
}

// Kaydedilmiş koleksiyonu ya da istemi silme düğmesi
function forget(kind, name, done) {
  return h("button.icon", { title: T.remove, "aria-label": `${name}: ${T.remove}`, onclick: act(async () => {
    if (confirm(C.confirmForget(name))) done((await api("saved/" + kind, { name }, "DELETE")).items);
  }) }, icon("close"));
}

// Kaynak numarasının dayandığı cümle: numaradan önceki metnin son cümlesi
function citedText(button) {
  const range = document.createRange();
  range.setStart(button.closest("p, li, td, th") ?? button.parentElement, 0);
  range.setEndBefore(button);
  const before = range.cloneContents();
  before.querySelectorAll(".cite").forEach((c) => c.remove());
  return before.textContent.split(/(?<=[.!?])\s+/).filter((x) => /\p{L}{3}/u.test(x)).pop()?.trim().slice(0, 500) ?? "";
}

function openPanel(title, ...content) {
  const panel = document.getElementById("panel");
  panel.classList.remove("wide");
  panel.replaceChildren(h("div.row", h("strong.grow", title), h("button.icon.right", { onclick: () => (panel.hidden = true) }, T.close)), ...content);
  panel.hidden = false;
  panel.scrollTop = 0;
  return panel;
}

// quote: cevapta bu kaynağa dayanan cümle; PDF sayfasında ona en çok benzeyen yer işaretlenir
export async function showSource(s, quote = "") {
  if (s.type === "web") {
    openPanel(s.title, h("p.small.muted", s.url), h("button.btn", { onclick: () => openUrl(s.url) }, C.openPage));
    return;
  }
  const text = h("div.text", "…");
  const tools = h("div.row", h("button.btn", { onclick: act(() => api("open", { chunk: s.chunk })) }, C.openFile));
  const panel = openPanel(s.title, h("p.small.muted", s.path + (s.page ? `, ${C.page(s.page)}` : "")), tools, text);
  try {
    const d = await api("passage/" + s.chunk);
    text.textContent = d.text;
    if (d.page && text.isConnected) showPdf(panel, tools, text, s.chunk, d, quote);
  } catch (e) {
    text.textContent = e.message;
  }
}

function showPdf(panel, tools, text, chunk, { page: first, pages }, quote) {
  let page = first;
  const image = h("img.pdf", {
    title: C.zoom, alt: "", onclick: () => image.classList.toggle("zoom"),
    onerror: () => {
      if (box.hidden) return;
      flip();
      toast(C.noImage);
    },
  });
  const box = h("div.pdfbox", image);
  const where = h("span.small.muted");
  const step = (by, label, sign) => h("button.btn", { title: label, "aria-label": label, onclick: () => go(page + by) }, sign);
  const back = step(-1, C.prev, "‹");
  const next = step(1, C.next, "›");
  const nav = h("div.row", back, where, next);
  const go = (n) => {
    page = n;
    image.src = `/api/passage/${chunk}/${n}` + (n === first && quote ? "?q=" + encodeURIComponent(quote) : "");
    image.alt = where.textContent = C.pageOf(n, pages);
    back.disabled = n <= 1;
    next.disabled = n >= pages;
  };
  const flip = () => {
    box.hidden = nav.hidden = !box.hidden;
    text.hidden = !box.hidden;
    panel.classList.toggle("wide", !box.hidden);
    toggle.textContent = box.hidden ? C.showPage : C.showText;
  };
  const toggle = h("button.btn", { onclick: flip }, C.showText);
  tools.append(toggle, nav);
  text.hidden = true;
  text.after(box);
  panel.classList.add("wide");
  go(first);
}
