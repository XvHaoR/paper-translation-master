"use strict";
(() => {
  const PL = PaperLoom;
  const translationTitle = /^(?:论文翻译大师|PaperLoom) 译文 \[([^\]]+)\]/;
  const snapshotTitle = /^(?:论文翻译大师|PaperLoom) /;
  const languagePattern = /^[a-z]{2,8}(?:[-_][a-z0-9]{1,8})*$/i;
  const pdfKeyPattern = /^[A-Z0-9]{8}$/;
  const md5Pattern = /^[a-f0-9]{32}$/i;
  const roleTypes = {ocr: ["text/html"], reader: ["text/html"], markdown: ["text/markdown", "text/plain"]};
  const title = item => item.getField("title");
  const markdown = item => roleTypes.markdown.includes(item.attachmentContentType);
  const validRole = (item, role) => Object.hasOwn(roleTypes, role) && roleTypes[role].includes(item.attachmentContentType);

  PL.Snapshots = {
    candidate(item) {
      if (!item?.isAttachment() || item.deleted) return false;
      if (item.attachmentContentType !== "text/html" && !markdown(item)) return false;
      return snapshotTitle.test(title(item)) || /^index\.html$/i.test(item.attachmentFilename || "") ||
        !!PL.AttachmentGroups.sourceKey(item);
    },

    async candidates() {
      const search = new Zotero.Search();
      search.addCondition("itemType", "is", "attachment");
      return (await Zotero.Items.getAsync(await search.search())).filter(item => this.candidate(item));
    },

    async siblings(item) {
      if (!item.parentItemID) return [];
      const parent = await Zotero.Items.getAsync(item.parentItemID);
      return parent?.isRegularItem() && !parent.deleted ? Zotero.Items.get(parent.getAttachments()) : [];
    },

    async read(item, known = null, fingerprints = new Map()) {
      if (!item?.isAttachment() || item.deleted) return null;
      if (item.attachmentContentType !== "text/html" && !markdown(item)) return null;
      const tags = PL.tags(item);
      const tag = name => tags.find(value => value.startsWith(`paperloom:${name}:`))?.slice(11 + name.length);
      const legacyKey = PL.AttachmentGroups.sourceKey(item);
      const legacyRole = legacyKey && ["ocr", "reader", "markdown"].find(role => tags.includes("paperloom:" + role));
      if (!known && !legacyKey && !this.candidate(item)) return null;
      const path = await item.getFilePathAsync();
      const manifest = (path && await IOUtils.readJSON(PathUtils.join(PathUtils.parent(path), "manifest.json")).catch(() => null)) || {};
      const stored = manifest.zotero_attachment;
      const association = stored?.schema === 1 && pdfKeyPattern.test(stored.pdf_key) && validRole(item, stored.role)
        ? stored : null;
      const manifestRole = /^[a-f0-9]{24}$/.test(manifest.id) && manifest.document_id &&
        manifest.files?.reader === "index.html" && (manifest.files.markdown === "ocr.md" ? "ocr" :
          manifest.files.markdown === "translation.md" ? "reader" : null);
      const declaredRole = validRole(item, manifestRole) && manifestRole;
      const titleLanguage = translationTitle.exec(title(item))?.[1];
      let role = association?.role || declaredRole || known?.role || legacyRole;
      let sourceKey = association?.pdf_key || known?.sourceKey || legacyKey;
      let hash = (association && md5Pattern.test(association.pdf_md5) && association.pdf_md5) ||
        known?.hash || (legacyKey && tag("hash")) || null;
      let inherited = null;

      if (!sourceKey && (role || snapshotTitle.test(title(item)))) {
        const related = (await Promise.all((item.relatedItems || []).map(key =>
          Zotero.Items.getByLibraryAndKeyAsync(item.libraryID, key)))).filter(PL.AttachmentGroups.isPDF);
        if (related.length === 1) {
          sourceKey = related[0].key;
          role ||= markdown(item) ? "markdown" : titleLanguage ? "reader" : "ocr";
        }
        else if (declaredRole) {
          const candidates = (await this.siblings(item)).filter(PL.AttachmentGroups.isPDF);
          const digest = /(?:^|-)([a-f0-9]{16})$/.exec(manifest.document_id)?.[1];
          const matches = digest ? (await Promise.all(candidates.map(async pdf => ({
            pdf, fingerprint: await this.fingerprint(pdf, fingerprints),
          })))).filter(value => value.fingerprint?.digest === digest) : [];
          if (matches.length === 1) {
            sourceKey = matches[0].pdf.key;
            hash = await Zotero.Utilities.Internal.md5Async(matches[0].fingerprint.path);
          }
        }
        else if (markdown(item) && titleLanguage && title(item).endsWith(" (Markdown)")) {
          const readers = (await this.siblings(item)).filter(sibling => sibling.attachmentContentType === "text/html" &&
            !sibling.deleted && title(sibling) === title(item).slice(0, -" (Markdown)".length));
          if (readers.length === 1) {
            inherited = await this.read(readers[0], null, fingerprints);
            if (inherited?.role === "reader") {
              sourceKey = inherited.sourceKey; hash = inherited.hash; role = "markdown";
            }
          }
        }
      }
      if (!sourceKey || !validRole(item, role)) return null;
      const language = [association?.language, manifest.lang_to, known?.language, legacyKey && tag("lang"), titleLanguage]
        .find(value => value && languagePattern.test(value)) || "zh";
      return {sourceKey, role, language, hash, path, manifest,
        documentID: manifest.document_id || known?.documentID || (legacyKey && tag("document")) || inherited?.documentID,
        exportID: manifest.id || known?.exportID || (legacyKey && tag("export")) || inherited?.exportID};
    },

    async fingerprint(pdf, cache) {
      if (!cache.has(pdf.id)) {
        cache.set(pdf.id, (async () => {
          const path = await pdf.getFilePathAsync();
          if (!path) return null;
          const stream = Cc["@mozilla.org/network/file-input-stream;1"].createInstance(Ci.nsIFileInputStream);
          const hash = Cc["@mozilla.org/security/hash;1"].createInstance(Ci.nsICryptoHash);
          hash.init(hash.SHA256);
          stream.init(Zotero.File.pathToFile(path), -1, -1, 0);
          try { hash.updateFromStream(stream, 0xFFFFFFFF); }
          finally { stream.close(); }
          const digest = Array.from(hash.finish(false), byte => byte.charCodeAt(0).toString(16).padStart(2, "0")).join("");
          return {path, digest:digest.slice(0, 16)};
        })().catch(error => { Zotero.logError(error); return null; }));
      }
      return cache.get(pdf.id);
    },

    async forSource(source, kind, language) {
      const search = new Zotero.Search();
      search.libraryID = source.libraryID;
      search.addCondition("tag", "is", `paperloom:pdf:${source.key}`);
      const siblings = await this.siblings(source);
      const tagged = await Zotero.Items.getAsync(await search.search());
      const linked = Object.values(PL.Store.get(source)?.translations || {});
      linked.push(PL.Store.get(source)?.ocr);
      const saved = await Zotero.Items.getAsync(linked.map(status => status?.attachmentID).filter(Boolean));
      const items = new Map([...siblings, ...tagged, ...saved].filter(Boolean).map(item => [item.id, item]));
      const fingerprints = new Map();
      const attachments = [];
      for (const item of items.values()) {
        const info = await this.read(item, PL.Store.linkFor(item), fingerprints);
        if (info?.sourceKey === source.key && (kind === "ocr" ? info.role === "ocr" :
          info.role !== "ocr" && info.language === language)) attachments.push(item);
      }
      return attachments;
    },
  };
})();
