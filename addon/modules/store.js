"use strict";
(() => {
  const PL = PaperLoom;
  PL.Store = {
    records: {},
    writeQueue: Promise.resolve(),
    key(source) { return `${source.libraryID}/${source.key}`; },
    get(source) { return this.records[this.key(source)]; },
    attachmentStatus(kind, attachment, hash, metadata) {
      const count = metadata.context_review_count;
      const translated = kind === "translate";
      return {
        state: "ready", attachmentID: attachment.id, attachmentKey: attachment.key, hash,
        documentID: metadata.document_id, exportID: metadata.id,
        nativeParserVersion: metadata.native_parser_version || null,
        needsReview: !!metadata.needs_review,
        message: !metadata.needs_review ? "" : translated ? "部分内容待核对，请查看译文" : "部分内容待核对，请查看解析结果",
        editRevision: !translated && metadata.edited ? metadata.source_revision : null,
        ocrRevision: translated ? metadata.ocr_revision || null : null,
        ...(translated ? {
          translationProfile: metadata.translation_profile || null,
          contextReviewCount: Number.isSafeInteger(count) && count > 0 ? count : 0,
          contextFallback: metadata.context_fallback === true,
          selectedVersion: false,
        } : {}),
      };
    },
    async savedExport(source, language, hash, artifact) {
      // Switching modes can return an older export. Its reader and Markdown
      // already belong to this PDF; confirm the local manifest before reuse.
      const search = new Zotero.Search();
      search.libraryID = source.libraryID;
      const exportTag = `paperloom:export:${artifact.id}`;
      const required = ["paperloom:reader", `paperloom:pdf:${source.key}`, `paperloom:hash:${hash}`, `paperloom:lang:${language}`, exportTag];
      search.addCondition("tag", "is", exportTag);
      const items = await Zotero.Items.getAsync(await search.search());
      for (const item of items) {
        if (!item?.isAttachment() || item.deleted || item.libraryID !== source.libraryID) continue;
        const tags = PL.tags(item);
        if (!required.every(tag => tags.includes(tag))) continue;
        try {
          const path = await item.getFilePathAsync();
          if (!path || !(await IOUtils.read(path, {maxBytes: 1})).length) continue;
          const metadata = await IOUtils.readJSON(PathUtils.join(PathUtils.parent(path), "manifest.json"));
          if (metadata.id !== artifact.id || metadata.lang_to !== language || metadata.document_id !== artifact.document_id
              || metadata.translation_profile !== artifact.translation_profile) continue;
          return { ...this.attachmentStatus("translate", item, hash, metadata), selectedVersion: true, attachment: item };
        }
        catch (_) { /* Missing or unreadable synced copies must not block a fresh download. */ }
      }
      return null;
    },
    async load() {
      this.directory = PathUtils.join(Zotero.Profile.dir, "paperloom");
      this.path = PathUtils.join(this.directory, "state.json");
      await IOUtils.makeDirectory(this.directory, { ignoreExisting: true });
      try {
        const data = await IOUtils.readJSON(this.path);
        if (data.schema === 2 && data.records && typeof data.records === "object") this.records = data.records;
      }
      catch (error) { if (await IOUtils.exists(this.path)) Zotero.logError(error); }
      for (const record of Object.values(this.records)) {
        for (const status of [record.ocr, ...Object.values(record.translations || {})]) {
          if (status && ["queued", "processing"].includes(status.state)) {
            status.state = "failed";
            status.message = "上次处理被中断，请重试；已保存结果会保留";
          }
        }
      }
      await this.reconcile();
      await this.flush();
    },
    async reconcile() {
      // Native attachments survive profile-cache removal and sync to other machines.
      const search = new Zotero.Search();
      search.addCondition("joinMode", "any");
      search.addCondition("tag", "is", "paperloom:ocr");
      search.addCondition("tag", "is", "paperloom:reader");
      const items = await Zotero.Items.getAsync(await search.search());
      const present = new Set(items.filter(item => !item.deleted).map(item => item.id));
      for (const attachment of items) {
        if (!attachment.isAttachment() || attachment.deleted) continue;
        const tags = PL.tags(attachment);
        const value = prefix => tags.find(tag => tag.startsWith(prefix))?.slice(prefix.length);
        const sourceKey = value("paperloom:pdf:");
        if (!sourceKey) continue;
        const source = await Zotero.Items.getByLibraryAndKeyAsync(attachment.libraryID, sourceKey);
        if (!source) continue;
        const kind = tags.includes("paperloom:ocr") ? "ocr" : "translate";
        const language = value("paperloom:lang:") || "zh";
        let documentID = value("paperloom:document:");
        let metadata = {};
        const path = await attachment.getFilePathAsync();
        if (path) {
          try { metadata = await IOUtils.readJSON(PathUtils.join(PathUtils.parent(path), "manifest.json")); documentID ||= metadata.document_id; }
          catch (_) { /* Legacy/synced attachments may have no metadata locally. */ }
        }
        const record = this.ensure(source);
        const previous = kind === "ocr" ? record.ocr : record.translations[language];
        // A user can select a previously generated profile with a lower ID.
        // Keep it active across restarts until another export replaces it.
        const selected = kind === "translate" && previous?.selectedVersion && present.has(previous.attachmentID);
        const replace = !previous?.attachmentID || attachment.id >= previous.attachmentID ||
          (kind === "translate" && !present.has(previous.attachmentID));
        if (selected ? attachment.id === previous.attachmentID : replace) {
          const status = this.attachmentStatus(kind, attachment, value("paperloom:hash:"), metadata);
          status.documentID = documentID;
          status.exportID = value("paperloom:export:") || metadata.id;
          if (selected) status.selectedVersion = true;
          if (!path) { status.state = "missing"; status.message = "请先下载已同步的附件"; }
          if (kind === "ocr") record.ocr = status;
          else record.translations[language] = status;
        }
      }
      for (const record of Object.values(this.records)) {
        for (const status of [record.ocr, ...Object.values(record.translations || {})]) {
          if (!status?.attachmentID) continue;
          const item = await Zotero.Items.getAsync(status.attachmentID);
          if (!item || item.deleted) {
            delete status.attachmentID;
            delete status.attachmentKey;
            status.state = "pending";
            status.message = "保存的附件已删除";
          }
        }
      }
    },
    ensure(source) {
      const key = this.key(source);
      const record = this.records[key] ||= { libraryID: source.libraryID, sourceKey: source.key, translations: {} };
      record.itemID = source.id;
      record.parentID = source.parentItemID || null;
      record.translations ||= {};
      return record;
    },
    set(source, kind, status, language = PL.language()) {
      const record = this.ensure(source);
      if (kind === "ocr") record.ocr = { ...record.ocr, ...status };
      else record.translations[language] = { ...record.translations[language], ...status };
      this.flush();
      this.refresh([source.id, source.parentItemID].filter(Boolean));
    },
    async flush() {
      if (!this.path) return;
      const snapshot = JSON.stringify({ schema: 2, records: this.records });
      this.writeQueue = this.writeQueue.catch(error => Zotero.logError(error)).then(() =>
        IOUtils.writeUTF8(this.path, snapshot, { tmpPath: this.path + ".tmp" }));
      return this.writeQueue;
    },
    refresh(ids = true) {
      for (const window of Zotero.getMainWindows()) {
        const view = window.ZoteroPane?.itemsView;
        view?.invalidateRowCache?.(ids);
        view?.tree?.invalidate();
      }
      PL.ReaderUI?.refresh();
    },
    stateForItem(item, kind) {
      const records = Object.values(this.records).filter(record => record.itemID === item.id || record.parentID === item.id);
      const statuses = records.map(record => kind === "ocr" ? record.ocr : record.translations?.[PL.language()]).filter(Boolean);
      for (const state of ["processing", "queued", "failed", "ready", "missing"]) {
        if (statuses.some(status => status.state === state)) return state;
      }
      return "pending";
    },
    label(item, kind) {
      if (!item.isRegularItem() && !(item.isAttachment() && item.attachmentContentType === "application/pdf")) return "";
      const state = this.stateForItem(item, kind);
      if (kind === "ocr" && state === "ready" && Object.values(this.records).some(r => (r.itemID === item.id || r.parentID === item.id) && r.ocr?.needsReview)) return "已解析·待核对";
      if (kind === "translate" && state === "ready" && Object.values(this.records).some(record =>
        (record.itemID === item.id || record.parentID === item.id) && PL.Editing?.stale(record))) return "原文已修改";
      return ({ processing: kind === "ocr" ? "解析中…" : "翻译中…", queued: "排队中", failed: "失败 · 可重试",
        ready: kind === "ocr" ? "已解析" : "已翻译", missing: "待下载", pending: kind === "ocr" ? "未解析" : "未翻译" })[state];
    },
    async saved(source, kind, language = PL.language(), hash) {
      const record = this.get(source);
      const status = kind === "ocr" ? record?.ocr : record?.translations?.[language];
      if (!status?.attachmentID || (hash && status.hash !== hash)) return null;
      const attachment = await Zotero.Items.getAsync(status.attachmentID);
      if (!attachment || attachment.deleted || !await attachment.getFilePathAsync()) return null;
      return { ...status, attachment };
    },
  };
})();
