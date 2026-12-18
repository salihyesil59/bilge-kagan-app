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

export async function api(path, body, method) {
  const r = await fetch("/api/" + path, {
    method: method || (body === undefined ? "GET" : "POST"),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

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
