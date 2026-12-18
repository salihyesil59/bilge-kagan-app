import { ChatView } from "./chat.js";
import { aboutPage, libraryPage, modelsPage, settingsPage, setupPage } from "./pages.js";
import { T } from "./tr.js";
import { act, api, h, toast } from "./util.js";

const PAGES = { library: libraryPage, models: modelsPage, settings: settingsPage, about: aboutPage, setup: setupPage };
const side = document.getElementById("side");
const main = document.getElementById("main");

const app = {
  state: null,
  page: null, // görünen sayfa {root, update}
  name: "",
  chat: null,

  // Bir sayfaya geçer; chat için id sohbetin numarası (null: yeni sohbet)
  async go(name, id) {
    if (name === this.name && name !== "chat" && !id) return;
    this.name = name;
    document.getElementById("panel").hidden = true;
    if (name === "chat") {
      this.chat ??= new ChatView(this);
      if (this.chat.busy && this.chat.id !== id) this.chat = new ChatView(this); // süren cevap arka planda biter
      this.page = this.chat;
      main.replaceChildren(...this.chat.root);
      if (!this.chat.busy) await this.chat.open(id ?? null);
    } else {
      if (id) await refresh(true); // ayarlar kaydedildi: yeni değerlerle kur
      this.page = PAGES[name](this);
      main.replaceChildren(this.page.root);
    }
    this.page.update(this.state);
    this.mark();
  },

  mark() {
    for (const el of side.querySelectorAll("[data-key]")) {
      const key = this.name === "chat" ? "chat:" + this.chat.id : this.name;
      el.classList.toggle("active", el.dataset.key === key);
    }
  },

  async refreshChats() {
    const { chats } = await api("chats");
    document.getElementById("chats").replaceChildren(...chats.map((c) => h("div.item", { "data-key": "chat:" + c.id },
      h("button", { title: c.title, onclick: () => this.go("chat", c.id) }, c.title),
      h("button.icon", { title: T.remove, "aria-label": T.remove, onclick: act(async () => {
        if (!confirm(T.confirmDeleteChat(c.title))) return;
        await api("chats/" + c.id, undefined, "DELETE");
        if (this.chat?.id === c.id) await this.go("chat", null);
        await this.refreshChats();
      }) }, "×"))));
    this.mark();
  },
};

const news = h("button.link.small.news", { hidden: true, onclick: () => app.go("settings") });
const status = h("button.status.small", { onclick: () => app.go("settings") });
side.append(
  h("div.brand", T.app, h("span.rune", { lang: "otk" }, "𐰋")),
  h("button.btn", { onclick: () => app.go("chat", null) }, T.newChat),
  h("div", { id: "chats" }),
  ...["library", "models", "settings", "about"].map((p) => h("div.item", { "data-key": p }, h("button", { onclick: () => app.go(p) }, T[p]))),
  news, status);

async function refresh(force) {
  const state = await api("state");
  // Modeller sayfasındaki "uygun" etiketi: her şey Otomatik olsaydı seçilecek model
  if (force || !app.state || app.state.config.chat_model !== state.config.chat_model) {
    app.recommended = (await api("preview", { chat_model: "auto", ctx: "auto", kv_type: "auto", backend: "auto" })).chat_model;
  }
  state.recommended = app.recommended;
  app.state = state;
  return state;
}

let lost = false;
async function poll() {
  try {
    const state = await refresh();
    lost = false;
    const ready = state.settings.setup_done;
    side.hidden = !ready;
    if (ready && (!app.name || app.name === "setup")) {
      await app.refreshChats();
      await app.go("chat", null);
    } else if (!ready && app.name !== "setup") await app.go("setup");
    app.page.update(state);
    status.className = "status small " + state.chat.state;
    status.textContent = T.status[state.chat.state];
    status.title = state.chat.error;
    news.hidden = !state.update.version;
    news.textContent = T.newVersion(state.update.version);
    const active = state.jobs.some((j) => j.state === "running") || state.update.state === "checking" || state.library.phase || state.chat.state === "starting" || app.name === "setup";
    setTimeout(poll, active ? 1000 : 3000);
  } catch (e) {
    if (!lost) toast(e.message === "Failed to fetch" ? T.lost : e.message);
    lost = true;
    setTimeout(poll, 3000);
  }
}

// Bırakılan dosya pencereyi o dosyaya götürmesin
for (const type of ["dragover", "drop"]) window.addEventListener(type, (e) => e.preventDefault());
poll();
