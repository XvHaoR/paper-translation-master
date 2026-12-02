"use strict";
(() => {
  const PL = PaperLoom;
  PL.uiLocales = Object.freeze({
    "zh-CN": "简体中文", "zh-TW": "繁體中文", en: "English", ja: "日本語",
    es: "Español", fr: "Français", de: "Deutsch",
  });
  const own = (catalog, key) => catalog && Object.hasOwn(catalog, key);
  const canonical = input => {
    const locale = (input || "").replaceAll("_", "-").toLowerCase();
    if (/^zh-(?:hant|tw|hk|mo)(?:-|$)/.test(locale)) return "zh-TW";
    if (/^zh(?:-|$)/.test(locale)) return "zh-CN";
    const language = locale.split("-")[0];
    return Object.hasOwn(PL.uiLocales, language) ? language : "en";
  };
  PL.loadLocale = async (systemLocale, preferred) => {
    PL.uiLocale = preferred !== "auto" && Object.hasOwn(PL.uiLocales, preferred)
      ? preferred : canonical(systemLocale);
    if (PL.uiLocale === "zh-CN") {
      PL.uiStrings = null;
      return;
    }
    const read = async locale => JSON.parse(await Zotero.File.getResourceAsync(PL.rootURI + "content/" + locale + ".json"));
    if (PL.uiLocale === "zh-TW" || PL.uiLocale === "en") {
      PL.uiStrings = await read(PL.uiLocale);
      return;
    }
    const [en, chosen] = await Promise.all([read("en"), read(PL.uiLocale)]);
    PL.uiStrings = {...en, ...chosen};
  };
  PL.t = (message, ...values) => {
    const template = Array.isArray(message);
    const key = template ? message.map((part, index) => index ? "{" + (index - 1) + "}" + part : part).join("") : message;
    const text = own(PL.uiStrings, key) ? PL.uiStrings[key] : key;
    return template ? text.replace(/\{(\d+)\}/g, (placeholder, index) =>
      Number(index) < values.length ? String(values[index]) : placeholder) : text;
  };
  PL.localizeDialog = doc => {
    const root = doc.documentElement;
    root.setAttribute("lang", PL.uiLocale || "zh-CN");
    if (!PL.uiStrings) return;
    const text = doc.createTreeWalker(root, 4); // SHOW_TEXT
    for (let node; (node = text.nextNode());) {
      const key = node.data.trim();
      if (key && !node.parentElement?.closest("script, style") && own(PL.uiStrings, key)) {
        node.data = node.data.replace(key, () => PL.t(key));
      }
    }
    for (const node of [root, ...root.querySelectorAll("[aria-label], [title], [placeholder], [label]")]) {
      for (const attribute of ["aria-label", "title", "placeholder", "label"]) {
        if (node.hasAttribute(attribute)) node.setAttribute(attribute, PL.t(node.getAttribute(attribute)));
      }
    }
  };
})();
