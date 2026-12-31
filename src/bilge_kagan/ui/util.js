import { T } from "./tr.js";

// h("div.card", {onclick}, "metin", node, …): metinler her zaman metin düğümü olur, HTML olarak yorumlanmaz.
export function h(spec, ...rest) {
  const [tag, ...classes] = spec.split(".");
  const el = document.createElement(tag || "div");
  if (classes.length) el.className = classes.join(" ");
  let props = {};
  if (rest[0] && typeof rest[0] === "object" && !(rest[0] instanceof Node) && !Array.isArray(rest[0])) props = rest.shift();
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el) el[k] = v;
    else if (v !== undefined) el.setAttribute(k, v);
  }
  el.append(...rest.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

const ICONS = {
  plus: "M12 5v14M5 12h14",
  plain: "M4 5h16v11H11l-4 4v-4H4z",
  library: "M5 4h4v16H5zM9 4h4v16H9zM13.5 5.2l3.8-1 3.7 14.6-3.8 1z",
  cards: "M8 8h12v12H8zM16 8V4H4v12h4M11.5 14h5",
  models: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  about: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v5M12 7.5v.5",
  pin: "M9 4h6M10 4v6l-3 4h10l-3-4V4M12 14v6",
  edit: "M4 20h4L19 9l-4-4L4 16zM13 7l4 4",
  export: "M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19h14",
  close: "M6 6l12 12M18 6L6 18",
  upload: "M12 16V5M7.5 9.5L12 5l4.5 4.5M5 19h14",
};

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "ico");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

// Modeli yükleme, yüklemeden vazgeçme ya da bellekten çıkarma düğmesi; hangisi olacağını modelin durumu belirler
export function modelButton(app, state, spec = "button.btn") {
  const s = state.chat.state;
  const load = s === "stopped" || s === "error";
  const [on, onHelp, off, offHelp] = state.settings.remote_on
    ? [T.connect, T.connectHelp, T.disconnect, T.disconnectHelp] : [T.load, T.loadHelp, T.eject, T.ejectHelp];
  return h(spec, { title: load ? onHelp : s === "starting" ? "" : offHelp, onclick: act(() => app.model(load ? "load" : "eject")) },
    load ? on : s === "starting" ? T.cancel : off);
}

export async function api(path, body, method) {
  const r = await fetch("/api/" + path, {
    method: method || (body === undefined ? "GET" : "POST"),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

// Uzun süren iş bitti: kullanıcı başka bir penceredeyse görev çubuğundaki simge yanıp söner
export const finished = () => document.hasFocus() || api("notify", {}).catch((e) => toast(e.message));

let timer;
export function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (el.hidden = true), 5000);
}

// Düğme işlemi: sürerken düğme kapalı, hata olursa kullanıcıya gösterilir
export function act(fn) {
  return async (e) => {
    const button = e.currentTarget;
    button.disabled = true;
    try {
      await fn(e);
    } catch (err) {
      toast(err.message === "Failed to fetch" ? T.lost : err.message);
    } finally {
      button.disabled = false;
    }
  };
}

export const fold = (text) => text.toLocaleLowerCase("tr").replace(/ı/g, "i").normalize("NFD").replace(/[\u0300-\u036f]/g, "");

export const FILES = ".pdf,.docx,.pptx,.xlsx,.epub,.html,.htm,.md,.txt";

// Dosyaları kütüphaneye ekler; eklenenlerin kütüphanedeki adlarını döndürür
export async function upload(files) {
  const good = [...files].filter((f) => FILES.split(",").some((end) => f.name.toLowerCase().endsWith(end)));
  if (good.length < files.length) toast(T.lib.unsupported);
  const added = [];
  for (const f of good) {
    const r = await fetch("/api/library/upload?name=" + encodeURIComponent(f.name), { method: "POST", body: f });
    const data = await r.json();
    if (r.ok) added.push(data.path);
    else toast(data.error);
  }
  return added;
}

// Bırakılan dosyaları alan öğenin olayları; box, sürükleme sırasında işaretlenen öğe
export function dropFiles(box, take) {
  const over = (on) => (e) => {
    e.preventDefault();
    box().classList.toggle("over", on);
  };
  return {
    ondragover: over(true), ondragleave: over(false),
    ondrop: (e) => {
      over(false)(e);
      if (e.dataTransfer.files.length) take([...e.dataTransfer.files]).catch((err) => toast(err.message === "Failed to fetch" ? T.lost : err.message));
    },
  };
}

// Belge listesi: ada göre süzme kutusu ve row(belge) satırları. Büyük kütüphanede ilk 200 eşleşme gösterilir.
export function docList(files, row) {
  const L = T.lib;
  const list = h("div.doclist");
  const filter = h("input", { type: "search", placeholder: L.filter, "aria-label": L.filter, hidden: files.length < 8, oninput: () => draw() });
  const draw = () => {
    const wanted = fold(filter.value.trim());
    const found = files.filter((f) => fold(f.path + " " + f.title).includes(wanted));
    list.replaceChildren(...found.slice(0, 200).map(row),
      ...(found.length > 200 ? [h("p.small.muted", L.more(num(found.length - 200)))] : []),
      ...(found.length ? [] : [h("p.small.muted", files.length ? L.noFiles : L.empty)]));
  };
  draw();
  return [filter, list];
}

export const gb = (bytes) => bytes && bytes < 1e8 ? Math.ceil(bytes / 1e6) + " MB" : (bytes / 1e9).toLocaleString("tr", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " GB";
export const num = (n) => n.toLocaleString("tr");
export const openUrl = (url) => api("open", { url }).catch((e) => toast(e.message));

export function progress(job) {
  const percent = job.total ? Math.min(100, (100 * job.done) / job.total) : 0;
  const left = job.speed ? (job.total - job.done) / job.speed : 0;
  const time = left > 90 ? `, yaklaşık ${Math.ceil(left / 60)} dk` : left ? ", birazdan bitiyor" : "";
  const speed = job.speed ? `, ${(job.speed / 1e6).toLocaleString("tr", { maximumFractionDigits: 1 })} MB/sn` : "";
  return h("div",
    h("div.bar", { role: "progressbar", "aria-valuenow": Math.round(percent) }, h("i", { style: `width:${percent}%` })),
    job.error
      ? h("div.small.error", job.error)
      : h("div.small.muted", `${job.step} ${gb(job.done)} / ${gb(job.total)}${speed}${time}`));
}
