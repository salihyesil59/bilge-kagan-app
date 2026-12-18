import { copy, render } from "./markdown.js";
import { T } from "./tr.js";
import { act, api, h, modelButton, openUrl, toast } from "./util.js";

const C = T.chat;

export class ChatView {
  // app: {state, refreshChats, go}
  constructor(app) {
    this.app = app;
    this.id = null;
    this.plain = false; // düz sohbet: araç ve sistem mesajı yok
    this.busy = false;
    this.log = h("div", { id: "log" });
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
        }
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
    this.plainNote = h("span.mode", { title: C.plainHelp, hidden: true }, C.plainNote);
    this.root = [
      this.log,
      h("div", { id: "composer" }, this.notice, h("div.box", this.input, h("div.row",
        this.modeRow,
        this.plainNote,
        this.button))),
    ];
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
    this.button.disabled = !this.busy && s !== "ready" && s !== "resting";
    if (this.hello) this.hello.textContent = this.plain ? C.helloPlain : state.library.files ? C.helloLibrary(state.library.files) : C.helloEmpty;
  }

  setPlain(plain) {
    this.plain = plain;
    for (const label of this.modeRow) label.hidden = plain;
    this.plainNote.hidden = !plain;
  }

  async open(id, plain = false) {
    this.id = id;
    this.hello = null;
    this.log.replaceChildren();
    if (!id) {
      this.setPlain(plain);
      this.hello = h("p.muted");
      this.log.append(h("div.empty", h("div.rune", { lang: "otk" }, T.rune), h("h1", C.hello), this.hello,
        h("p.small.muted", C.aiNote)));
    } else {
      const { messages, plain } = await api("chats/" + id);
      if (this.id !== id) return;
      this.setPlain(plain);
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
    if (last) last.append(h("button.icon.again", { onclick: () => this.send(true) }, C.again));
  }

  async send(again = false) {
    const text = this.input.value.trim();
    if (this.busy || this.button.disabled || (!again && !text)) return;
    if (again) this.log.lastElementChild.remove();
    else {
      if (!this.id) this.log.replaceChildren();
      this.hello = null;
      this.addUser(text);
      this.input.value = "";
      this.grow();
    }
    const answer = new Answer(this);
    this.log.append(answer.root);
    this.setBusy(true);
    this.log.scrollTop = this.log.scrollHeight;
    const started = this.id;
    try {
      const r = await fetch("/api/ask", { method: "POST", body: JSON.stringify({ chat: this.id, text, again, plain: this.plain }) });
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
            if (!again) this.input.value = text;
            this.grow();
            answer.root.previousElementSibling?.remove();
            answer.root.remove();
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
    }
  }

  setBusy(busy) {
    this.busy = busy;
    this.button.textContent = busy ? C.stop : C.send;
    this.button.disabled = false;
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
    return s && h("button.cite", { title: label(s), onclick: () => showSource(s) }, String(n));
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
        list.map((s) => h("button" + (used.has(s.n) ? ".used" : ""), { onclick: () => showSource(s) }, `[${s.n}] ${label(s)}`))));
    }
    this.foot.append(h("div.actions", this.text ? h("button.icon", { onclick: () => copy(this.text) }, T.copy) : ""));
  }
}

function label(s) {
  return s.type === "web" ? `${s.title} (${new URL(s.url).hostname})` : s.title + (s.page ? `, ${C.page(s.page)}` : "");
}

async function showSource(s) {
  const panel = document.getElementById("panel");
  const close = h("button.icon.right", { onclick: () => (panel.hidden = true) }, T.close);
  if (s.type === "web") {
    panel.replaceChildren(h("div.row", h("strong.grow", s.title), close), h("p.small.muted", s.url),
      h("button.btn", { onclick: () => openUrl(s.url) }, C.openPage));
  } else {
    const text = h("div.text", "…");
    panel.replaceChildren(h("div.row", h("strong.grow", s.title), close),
      h("p.small.muted", s.path + (s.page ? `, ${C.page(s.page)}` : "")),
      h("button.btn", { onclick: act(() => api("open", { chunk: s.chunk })) }, C.openFile), text);
    api("passage/" + s.chunk).then((d) => (text.textContent = d.text), (e) => (text.textContent = e.message));
  }
  panel.hidden = false;
}
