import { marked } from "./vendor/marked.esm.js";
import DOMPurify from "./vendor/purify.es.js";
import katex from "./vendor/katex.js";
import { T } from "./tr.js";
import { h, openUrl, toast } from "./util.js";

marked.setOptions({ gfm: true, breaks: true });

// Önce kod blokları eşleşir ki içlerindeki $ işaretleri formül sanılmasın
const MATH = /(```[\s\S]*?(?:```|$)|`[^`\n]*`)|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?=\S)([^$\n]*?[^\s$])\$(?!\d)/g;
const MARK = /\uE000(\d+)\uE001/;

function textNodes(root, skip) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) if (!walker.currentNode.parentElement.closest(skip)) nodes.push(walker.currentNode);
  return nodes;
}

// Metin düğümünde desene uyan yerlerin yerine make(eşleşme) düğümünü koyar (null: olduğu gibi kalır)
function replaceInText(root, pattern, skip, make) {
  for (const node of textNodes(root, skip)) {
    const parts = [];
    let at = 0;
    for (const m of node.data.matchAll(new RegExp(pattern, "g"))) {
      const el = make(m);
      if (!el) continue;
      parts.push(node.data.slice(at, m.index), el);
      at = m.index + m[0].length;
    }
    if (parts.length) node.replaceWith(...parts, node.data.slice(at));
  }
}

// Model çıktısını güvenli bir DOM parçasına çevirir. onCite(n), n numaralı kaynağın düğmesini ya da null döndürür.
export function render(text, onCite) {
  const math = [];
  const source = text.replace(/[\uE000\uE001]/g, "").replace(MATH, (all, code, d1, d2, i1, i2) => {
    if (code) return code;
    math.push([d1 ?? d2 ?? i1 ?? i2, d1 !== undefined || d2 !== undefined]);
    return `\uE000${math.length - 1}\uE001`;
  });
  const root = h("div.md");
  root.append(DOMPurify.sanitize(marked.parse(source), {
    RETURN_DOM_FRAGMENT: true,
    FORBID_TAGS: ["img", "style", "form", "input", "button", "svg", "math", "video", "audio", "iframe"],
    FORBID_ATTR: ["style", "class", "id"],
  }));
  replaceInText(root, MARK, "none", (m) => {
    const [tex, displayMode] = math[m[1]];
    const el = h(displayMode ? "div" : "span");
    katex.render(tex, el, { displayMode, throwOnError: false, trust: false, maxExpand: 200 });
    return el;
  });
  replaceInText(root, /\[(\d{1,3})\]/, "code, a, .katex", (m) => onCite(Number(m[1])));
  for (const a of root.querySelectorAll("a")) {
    const url = a.getAttribute("href") || "";
    a.title = url;
    a.addEventListener("click", (e) => {
      e.preventDefault();
      if (/^https?:\/\//.test(url)) openUrl(url);
    });
  }
  for (const pre of root.querySelectorAll("pre")) {
    const code = pre.textContent;
    pre.append(h("button.icon", { onclick: () => copy(code) }, T.copy));
  }
  return root;
}

export async function copy(text) {
  await navigator.clipboard.writeText(text);
  toast(T.copied);
}
