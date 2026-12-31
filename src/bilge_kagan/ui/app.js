import { cardsPage } from "./cards.js";
import { ChatView } from "./chat.js";
import { aboutPage, hasChatModel, libraryPage, modelsPage, settingsPage, setupPage } from "./pages.js";
import { stopSpeaking } from "./speech.js";
import { T } from "./tr.js";
import { act, api, h, icon, modelButton, toast } from "./util.js";

const PAGES = { library: libraryPage, cards: cardsPage, models: modelsPage, settings: settingsPage, about: aboutPage, setup: setupPage };
const ZOOM = { small: 0.9, normal: 1, large: 1.15, huge: 1.3 };
const side = document.getElementById("side");
const main = document.getElementById("main");

const app = {
  state: null,
  page: null, // görünen sayfa {root, update}
  name: "",
  chat: null,

  // Bir sayfaya geçer; chat için id sohbetin numarası (null: yeni sohbet), plain yeni sohbetin düz olması
  async go(name, id, plain = false) {
    if (name === this.name && name !== "chat" && !id) return;
    this.name = name;
    stopSpeaking();
    document.getElementById("panel").hidden = true;
    if (name === "chat") {
      this.chat ??= new ChatView(this);
      if (this.chat.busy && (!id || this.chat.id !== id)) this.chat = new ChatView(this); // süren cevap arka planda biter
      this.page = this.chat;
      main.replaceChildren(...this.chat.root);
      if (!this.chat.busy) await this.chat.open(id ?? null, plain);
    } else {
      if (id) await refresh(true); // ayarlar kaydedildi: yeni değerlerle kur
      this.page = PAGES[name](this, this.cardDocs);
      this.cardDocs = undefined;
      main.replaceChildren(this.page.root);
    }
    this.page.update(this.state);
    this.mark();
  },

  // "load" ya da "eject"; sonucu beklemeden yeni durumu gösterir
  async model(action) {
    await api(action, {});
    show(await refresh());
  },

  mark() {
    for (const el of side.querySelectorAll("[data-key]")) {
      const key = this.name === "chat" ? "chat:" + this.chat.id : this.name;
      el.classList.toggle("active", el.dataset.key === key);
    }
  },

  // Yeni sohbet açar, onu verilen belgelerle sınırlar; text verilirse hemen gönderir
  async askDocs(docs, text) {
    await this.go("chat", null);
    this.chat.setDocs(docs);
    if (text) await this.chat.send(false, text);
  },

  // Kartlar sayfasını, yeni deste için bu belgeler seçili olarak açar
  async makeCards(docs) {
    this.name = "";
    this.cardDocs = docs;
    await this.go("cards");
  },

  async refreshChats() {
    const query = search.value.trim();
    const { chats } = await api("chats" + (query ? "?q=" + encodeURIComponent(query) : ""));
    if (query !== search.value.trim()) return; // bu arada başka bir şey yazıldı
    const list = document.getElementById("chats");
    if (list.querySelector("input")) return; // ad yazılırken liste yenilenmesin
    const tool = (name, label, fn) => h("button.icon", { title: label, "aria-label": label, onclick: act(fn) }, icon(name));
    list.replaceChildren(...chats.map((c) => {
      const open = h("button", { title: c.title, onclick: () => this.go("chat", c.id) }, c.plain ? icon("plain") : "", c.title,
        c.snippet && h("span.snippet", c.snippet));
      return h("div.item" + (c.pinned ? ".pinned" : ""), { "data-key": "chat:" + c.id }, open,
        tool("pin", c.pinned ? T.unpin : T.pin, async () => {
          await api("chats/" + c.id, { pinned: !c.pinned }, "PATCH");
          await this.refreshChats();
        }),
        tool("edit", T.rename, () => this.rename(c, open)),
        tool("export", T.exportChat, async () => {
          if ((await api(`chats/${c.id}/export`, {})).saved) toast(T.exported);
        }),
        tool("close", T.remove, async () => {
          if (!confirm(T.confirmDeleteChat(c.title))) return;
          await api("chats/" + c.id, undefined, "DELETE");
          if (this.chat?.id === c.id) await this.go("chat", null);
          await this.refreshChats();
        }));
    }));
    if (query && !chats.length) list.append(h("p.small.muted.none", T.noChats));
    this.mark();
  },

  // Başlığın yerine yazı kutusu koyar: Enter ya da dışarı tıklama kaydeder, Esc vazgeçer
  rename(chat, button) {
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const title = input.value.trim();
      input.replaceWith(button);
      try {
        if (save && title && title !== chat.title) await api("chats/" + chat.id, { title }, "PATCH");
        await this.refreshChats();
      } catch (e) {
        toast(e.message);
      }
    };
    const input = h("input", {
      value: chat.title, maxLength: 120, "aria-label": T.rename,
      onblur: () => finish(true),
      onkeydown: (e) => {
        if (e.key === "Enter" && !e.isComposing) finish(true);
        else if (e.key === "Escape") finish(false);
      },
    });
    button.replaceWith(input);
    input.focus();
    input.select();
  },
};

let searching;
const search = h("input", {
  type: "search", id: "search", placeholder: T.searchChats, "aria-label": T.searchChats, title: "Ctrl+K",
  oninput: () => {
    clearTimeout(searching);
    searching = setTimeout(() => app.refreshChats().catch((e) => toast(e.message)), 200);
  },
});
const news = h("button.link.small.news", { hidden: true, onclick: () => {
  app.settingsTab = "app";
  app.go("settings", true);
} });
const modelNews = h("button.link.small.news", { hidden: true, onclick: () => app.go("models") }, T.newModel);
const statusText = h("span");
const statusModel = h("span.name");
const status = h("button.status", { onclick: () => app.go("models") }, statusText, statusModel);
const dock = h("div.dock", status);
const due = h("span.badge", { title: T.cards.dueHelp, hidden: true });
side.append(
  h("div.brand", T.app, h("span.rune", { lang: "otk" }, "𐰋")),
  h("button.btn", { title: "Ctrl+N", onclick: () => app.go("chat", null) }, icon("plus"), T.newChat),
  h("button.btn", { title: T.chat.helloPlain, onclick: () => app.go("chat", null, true) }, icon("plain"), T.plainChat),
  search,
  h("div", { id: "chats" }),
  ...["library", "cards", "models", "settings", "about"].map((p) => h("div.item.nav", { "data-key": p }, h("button", { onclick: () => app.go(p) }, icon(p), T.pages[p], p === "cards" && due))),
  news, modelNews, dock);

async function refresh(force) {
  const state = await api("state");
  // Modeller sayfasındaki "uygun" etiketi: her şey Otomatik olsaydı seçilecek model
  if (force || !app.state || app.state.config.chat_model !== state.config.chat_model) {
    app.recommended = (await api("preview", { chat_model: "auto", ctx: "auto", kv_type: "auto", backend: "auto" })).chat_model;
  }
  state.recommended = app.recommended;
  app.state = state;
  document.documentElement.style.colorScheme = state.settings.theme === "system" ? "" : state.settings.theme;
  document.documentElement.style.zoom = ZOOM[state.settings.text_size];
  return state;
}

let drawn = "";
function show(state) {
  app.page.update(state);
  const m = state.models.find((x) => x.id === state.config.chat_model);
  status.className = "status " + state.chat.state;
  statusText.textContent = T.status[state.chat.state];
  const remote = state.settings.remote_on;
  statusModel.textContent = remote ? state.remote.model || state.settings.remote_url : m ? [m.name, m.quant].filter(Boolean).join(" ") : "";
  status.title = state.chat.error || statusModel.textContent;
  if (drawn !== state.chat.state + remote) { // her yenilemede değişirse tıklama kaybolabilir
    drawn = state.chat.state + remote;
    dock.replaceChildren(status, modelButton(app, state, "button.btn.mini"));
  }
  due.hidden = !state.cards_due;
  due.textContent = state.cards_due;
  modelNews.hidden = !state.models.some((m) => m.outdated);
  news.hidden = !state.update.version;
  news.textContent = T.newVersion(state.update.version);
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
      // Kurulum atlandıysa sohbet edecek bir şey yok: dış sunucu ve modeller gösterilir
      await (state.settings.remote_on || hasChatModel(state) ? app.go("chat", null) : app.go("models"));
    } else if (!ready && app.name !== "setup") await app.go("setup");
    show(state);
    const active = state.jobs.some((j) => j.state === "running") || state.update.state === "checking" || state.library.phase || state.chat.state === "starting" || app.name === "setup";
    setTimeout(poll, active ? 1000 : 3000);
  } catch (e) {
    if (!lost) toast(e.message === "Failed to fetch" ? T.lost : e.message);
    lost = true;
    setTimeout(poll, 3000);
  }
}

// Ctrl+N yeni sohbet, Ctrl+K sohbetlerde arama, Esc sırayla: paneli kapatır, yazılan cevabı durdurur
window.addEventListener("keydown", (e) => {
  if (side.hidden || e.defaultPrevented) return;
  const key = e.key.toLowerCase();
  const panel = document.getElementById("panel");
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (key === "n" || key === "k")) {
    e.preventDefault();
    if (key === "k") search.select();
    else app.go("chat", null).catch((err) => toast(err.message));
  } else if (key === "escape" && !e.target.closest("#side")) {
    if (!panel.hidden) panel.hidden = true;
    else if (app.name === "chat" && app.chat.busy) app.chat.stop();
  }
});

// Bırakılan dosya pencereyi o dosyaya götürmesin
for (const type of ["dragover", "drop"]) window.addEventListener(type, (e) => e.preventDefault());
poll();
