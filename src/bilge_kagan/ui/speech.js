import { T } from "./tr.js";
import { toast } from "./util.js";

// Cevabı Windows'un bilgisayarda kurulu Türkçe sesiyle okur. Metni dışarı gönderen çevrimiçi sesler kullanılmaz.
const synth = window.speechSynthesis;
synth.getVoices(); // liste ilk istekten sonra dolar
let current = null; // okuyan düğme

export function stopSpeaking() {
  const button = current;
  current = null;
  if (button) button.textContent = T.chat.speak;
  synth.cancel();
}

// body: ekrandaki cevap; kaynak numaraları okunmaz, formül ve kodun yerine adı söylenir
function sentences(body) {
  const copy = body.cloneNode(true);
  copy.querySelectorAll(".cite, button").forEach((el) => el.remove());
  copy.querySelectorAll(".katex-display, .katex").forEach((el) => el.replaceWith(` ${T.chat.formula} `));
  copy.querySelectorAll("pre").forEach((el) => el.replaceWith(`\n${T.chat.code}\n`));
  copy.querySelectorAll("p, li, h1, h2, h3, h4, th, td, blockquote").forEach((el) => el.append("\n"));
  return copy.textContent.split(/\n+|(?<=[.!?…])\s+/).map((s) => s.trim()).filter((s) => /[\p{L}\d]/u.test(s));
}

export function speak(body, button) {
  const same = current === button;
  stopSpeaking();
  if (same) return;
  const voice = synth.getVoices().find((v) => v.localService && /^tr\b/i.test(v.lang));
  if (!voice) return toast(T.chat.noVoice);
  const parts = sentences(body);
  if (!parts.length) return;
  current = button;
  button.textContent = T.chat.speakStop;
  parts.forEach((text, i) => {
    const said = new SpeechSynthesisUtterance(text);
    said.voice = voice;
    said.lang = voice.lang;
    if (i === parts.length - 1) said.onend = () => current === button && stopSpeaking();
    synth.speak(said);
  });
}
