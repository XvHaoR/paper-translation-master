"use strict";
(() => {
  const PL = PaperLoom;
  PL.loadLocale = async locale => {
    PL.uiStrings = /^zh-(?:Hant|TW|HK|MO)(?:-|$)/i.test(locale)
      ? JSON.parse(await Zotero.File.getResourceAsync(PL.rootURI + "content/zh-TW.json")) : null;
  };
  PL.t = (message, ...values) => {
    const template = Array.isArray(message);
    const key = template ? message.map((part, index) => index ? `{${index - 1}}${part}` : part).join("") : message;
    const catalog = PL.uiStrings;
    const text = catalog && Object.hasOwn(catalog, key) ? catalog[key] : key;
    return template ? text.replace(/\{(\d+)\}/g, (placeholder, index) =>
      Number(index) < values.length ? String(values[index]) : placeholder) : text;
  };
  PL.localizeDialog = doc => {
    if (!PL.uiStrings) return;
    const root = doc.documentElement;
    const text = doc.createTreeWalker(root, 4); // SHOW_TEXT
    for (let node; (node = text.nextNode());) {
      const key = node.data.trim();
      if (key && !node.parentElement?.closest("script, style") && Object.hasOwn(PL.uiStrings, key)) {
        node.data = node.data.replace(key, () => PL.t(key));
      }
    }
    for (const node of [root, ...root.querySelectorAll("[aria-label], [title], [placeholder], [label]")]) {
      for (const attribute of ["aria-label", "title", "placeholder", "label"]) {
        if (node.hasAttribute(attribute)) node.setAttribute(attribute, PL.t(node.getAttribute(attribute)));
      }
    }
    root.setAttribute("lang", "zh-TW");
  };
})();
