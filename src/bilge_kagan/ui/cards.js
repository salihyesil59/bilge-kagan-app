import { showSource } from "./chat.js";
import { render } from "./markdown.js";
import { T } from "./tr.js";
import { act, api, docList, finished as notify, h, icon, num, toast } from "./util.js";

const K = T.cards;

// Kart hazırlama sayfadan çıkılsa da sürer; durumu burada durur
const making = { on: false, done: 0, total: 0, error: "", listener: () => {} };

async function make(body, finished) {
  Object.assign(making, { on: true, done: 0, total: body.count, error: "" });
  making.listener();
  let deck = null;
  try {
    const r = await fetch("/api/decks/make", { method: "POST", body: JSON.stringify(body) });
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const lines = (rest + value).split("\n");
      rest = lines.pop();
      for (const line of lines.filter(Boolean)) {
        const event = JSON.parse(line);
        if (event.type === "progress") Object.assign(making, { done: event.done, total: event.total });
        else if (event.type === "deck") deck = event.id;
        else if (event.type === "error") making.error = event.text;
        making.listener();
      }
    }
  } catch {
    making.error = T.lost;
  }
  making.on = false;
  making.listener();
  notify();
  finished(deck);
}

// Kartlar sayfası: desteler, bir destenin kartları ve çalışma ekranı. docs: yeni deste için seçili gelen belgeler
export function cardsPage(app, docs) {
  const root = h("div.page");
  const status = h("div");
  let view = null; // {keys(e)}: çalışma ekranının kısayolları
  let ready = null;
  const makeButtons = new Set();

  const drawStatus = () => {
    for (const b of makeButtons) b.disabled = making.on || !ready;
    status.replaceChildren(making.on
      ? h("div.card", h("div.row", h("span.grow", K.making(making.done, making.total)), h("button.btn", { onclick: act(() => api("stop", {})) }, T.chat.stop)),
        h("div.bar", h("i", { style: `width:${making.total ? (100 * making.done) / making.total : 0}%` })))
      : making.error ? h("p.error", making.error) : "");
  };
  making.listener = drawStatus;

  const start = (body) => make(body, (deck) => {
    if (!root.isConnected || view) return; // başka sayfaya geçilmiş ya da çalışılıyor
    (deck ? openDeck(deck) : decks()).catch((e) => toast(e.message));
  });
  const makeButton = (label, body) => {
    const button = h("button.btn.primary", { onclick: () => {
      const b = body();
      if (b) start(b);
    } }, label);
    makeButtons.add(button);
    return button;
  };
  const amount = () => h("select.amount", { "aria-label": K.amount }, [10, 20, 40].map((n) => h("option", { value: n }, K.count(n))));
  const show = (...parts) => {
    view = null;
    root.replaceChildren(...parts.flat().filter(Boolean));
    drawStatus();
    root.scrollTop = 0;
  };

  async function decks() {
    makeButtons.clear();
    const [{ decks: list, studied }, { files }] = await Promise.all([api("decks"), api("library/files")]);
    const chosen = new Set(docs);
    files.sort((a, b) => chosen.has(b.path) - chosen.has(a.path));
    const count = amount();
    const due = list.filter((d) => d.due);
    show(h("h1", T.cards.title), h("p.muted", K.lead), status,
      studied.week > 0 && h("p.small.muted", K.studied(studied)),
      due.length > 1 && h("div.row.today", h("button.btn.primary", { onclick: act(() => study(null)) }, K.today(num(due.reduce((n, d) => n + d.due, 0))))),
      list.map((d) => h("div.card", h("div.row",
        h("button.deck.grow", { onclick: act(() => openDeck(d.id)) }, h("strong", d.name), h("span.small.muted", K.summary(num(d.total), num(d.due)))),
        h("button.btn" + (d.due ? ".primary" : ""), { onclick: act(() => study(d.id)) }, K.study)))),
      h("div.row.today", h("button.btn", { title: K.importHelp, onclick: act(async () => {
        const r = await api("decks/import", {});
        if (!r.deck) return;
        await openDeck(r.deck);
        toast(K.imported(num(r.count)));
      }) }, K.import)),
      h("h2", K.create), h("p.small.muted", K.createLead),
      docList(files.filter((f) => f.chunks), (f) => h("label.doc", h("input", {
        type: "checkbox", checked: chosen.has(f.path),
        onchange: (e) => chosen[e.target.checked ? "add" : "delete"](f.path),
      }), h("span.grow", f.path))),
      h("div.row", count, makeButton(K.make, () => {
        if (!chosen.size) return toast(K.noDocs);
        return { docs: [...chosen], count: Number(count.value) };
      })));
  }

  async function openDeck(id) {
    makeButtons.clear();
    const deck = await api("decks/" + id);
    const count = amount();
    const name = h("input.title", {
      value: deck.name, maxLength: 120, "aria-label": T.rename,
      onchange: () => api("decks/" + id, { name: name.value }, "PATCH").catch((e) => toast(e.message)),
    });
    show(h("button.link.small", { onclick: act(decks) }, K.back), name,
      h("p.muted", K.summary(num(deck.cards.length), num(deck.due))), status,
      h("div.row", h("button.btn.primary", { disabled: !deck.cards.length, onclick: act(() => study(id)) }, K.study),
        h("button.btn", { title: K.exportHelp, onclick: act(async () => {
          if ((await api(`decks/${id}/export`, {})).saved) toast(K.exported);
        }) }, K.export),
        h("button.btn.danger", { onclick: act(async () => {
          if (!confirm(K.confirmDelete(deck.name))) return;
          await api("decks/" + id, undefined, "DELETE");
          await decks();
        }) }, T.remove)),
      h("h2", K.list), deck.cards.map((c) => cardRow(id, c)),
      h("h2", K.more), writeCard(id),
      deck.docs.length > 0 && [h("p.small.muted", K.fromDocs(deck.docs.join(", "))),
        h("div.row", count, makeButton(K.make, () => ({ deck: id, count: Number(count.value) })))]);
  }

  function writeCard(deck) {
    const question = h("textarea", { rows: 2, maxLength: 1000, placeholder: K.question, "aria-label": K.question });
    const answer = h("textarea", { rows: 2, maxLength: 4000, placeholder: K.answer, "aria-label": K.answer });
    return h("div.card", h("div.editcard", question, answer, h("div.row", h("button.btn", { onclick: act(async () => {
      await api("cards", { deck, question: question.value, answer: answer.value });
      await openDeck(deck);
      toast(K.added);
    }) }, K.write))));
  }

  function cardRow(deck, card) {
    const row = h("div.card");
    const draw = () => row.replaceChildren(
      h("div.row.top", h("strong.grow", card.question),
        h("button.icon", { title: K.edit, "aria-label": K.edit, onclick: edit }, icon("edit")),
        h("button.icon", { title: T.remove, "aria-label": T.remove, onclick: act(async () => {
          await api("cards/" + card.id, undefined, "DELETE");
          row.remove();
        }) }, icon("close"))),
      render(card.answer, () => null),
      h("div.small.muted", sourceLink(card), card.source.title ? " · " : "", K.next(card.due, card.box)));
    const edit = () => {
      const question = h("textarea", { rows: 2, value: card.question, "aria-label": K.question });
      const answer = h("textarea", { rows: 3, value: card.answer, "aria-label": K.answer });
      row.replaceChildren(h("div.editcard", question, answer, h("div.row",
        h("button.btn.primary", { onclick: act(async () => {
          const next = { question: question.value.trim(), answer: answer.value.trim() };
          await api("cards/" + card.id, next, "PATCH");
          Object.assign(card, next);
          draw();
        }) }, T.save),
        h("button.btn", { onclick: draw }, T.cancel))));
      question.focus();
    };
    draw();
    return row;
  }

  const sourceLink = (card) => {
    const s = card.source;
    return s.title && h("button.link", { onclick: () => showSource(s, card.answer) }, s.title + (s.page ? `, ${T.chat.page(s.page)}` : ""));
  };

  // Zamanı gelen kartları sorar; bilinmeyen kart aynı oturumda yeniden gelir. Gelen yoksa destenin hepsi çalışılır.
  // id null: bütün destelerde zamanı gelenler
  async function study(id) {
    const deck = await api(id ? "decks/" + id : "cards/due");
    const leave = act(() => (id ? openDeck(id) : decks()));
    const now = Date.now() / 1000;
    const due = deck.cards.filter((c) => c.due <= now);
    const queue = due.length ? due : [...deck.cards];
    for (let i = queue.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [queue[i], queue[j]] = [queue[j], queue[i]];
    }
    const total = queue.length;
    const missed = new Set();
    let known = 0;
    const end = () => show(h("div.study", h("h1", K.finished), h("p.muted", K.result(total, total - missed.size)),
      h("div.row.center", id && h("button.btn.primary", { onclick: leave }, K.toDeck), h("button.btn", { onclick: act(decks) }, K.back))));
    const next = () => {
      const card = queue.shift();
      if (!card) return end();
      let open = false;
      let sent = false;
      const answer = h("div.reply", { hidden: true }, render(card.answer, () => null), h("div.small", sourceLink(card)));
      const reveal = h("button.btn.primary.big", { onclick: () => flip() }, K.reveal);
      const grade = async (ok) => {
        if (sent) return;
        sent = true;
        try {
          // bu oturumda bilinememiş kart sonradan bilinse de ilk aralıktan başlar: kutusu zaten sıfırlandı
          await api("cards/" + card.id, { known: ok }, "PATCH");
        } catch (e) {
          sent = false;
          return toast(e.message);
        }
        document.getElementById("panel").hidden = true;
        if (ok) known++;
        else {
          missed.add(card.id);
          queue.push(card);
        }
        if (root.isConnected) next();
      };
      const marks = h("div.row.center", { hidden: true },
        h("button.btn.big", { title: "1", onclick: () => grade(false) }, K.missed), h("button.btn.primary.big", { title: "2", onclick: () => grade(true) }, K.known));
      const flip = () => {
        open = true;
        answer.hidden = marks.hidden = false;
        reveal.hidden = true;
      };
      show(h("div.row", h("button.link.small", { onclick: leave }, K.quit), h("span.small.muted.right", K.progress(known, total))),
        h("div.bar", h("i", { style: `width:${(100 * known) / total}%` })),
        h("div.study", h("div.ask", render(card.question, () => null)), answer, h("div.row.center", reveal), marks, h("p.small.muted", K.keys)));
      view = { keys: (e) => {
        if (!open && (e.key === " " || e.key === "Enter")) flip();
        else if (open && e.key === "1") grade(false);
        else if (open && e.key === "2") grade(true);
        else return;
        e.preventDefault();
      } };
    };
    next();
  }

  const keys = (e) => {
    if (!root.isConnected) return window.removeEventListener("keydown", keys);
    if (view && !e.ctrlKey && !e.altKey && !e.metaKey && !e.target.closest?.("input, textarea, select, #side, #panel")) view.keys(e);
  };
  window.addEventListener("keydown", keys);
  decks().catch((e) => toast(e.message));

  return {
    root,
    update(state) {
      const now = ["ready", "resting"].includes(state.chat.state);
      if (now === ready) return;
      ready = now;
      drawStatus();
    },
  };
}
