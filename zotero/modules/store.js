"use strict";
(() => {
  const PL = PaperLoom;
  PL.Store = {
    records: {},
    writeQueue: Promise.resolve(),
    key(source) { return `${source.libraryID}/${source.key}`; },
    get(source) { return this.records[this.key(source)]; },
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
    *links() {
      for (const record of Object.values(this.records)) {
        for (const [language, role, status] of [["", "ocr", record.ocr],
          ...Object.entries(record.translations || {}).map(([lang, value]) => [lang, "reader", value])]) {
          if (status?.attachmentID) yield {...status, libraryID:record.libraryID, sourceKey:record.sourceKey, role, language};
        }
      }
    },
    linkFor(item) {
      if (!item?.isAttachment()) return null;
      for (const link of this.links()) {
        if (link.libraryID === item.libraryID && (link.attachmentKey ? link.attachmentKey === item.key :
          link.attachmentID === item.id)) return link;
      }
      return null;
    },
    async reconcile(ids) {
      const links = new Map([...this.links()].map(link =>
        [`${link.libraryID}/${link.attachmentKey || link.attachmentID}`, link]));
      const fingerprints = new Map();
      const items = ids ? await Zotero.Items.getAsync(ids) : await PL.Snapshots.candidates();
      for (const attachment of items) {
        if (!attachment?.isAttachment() || attachment.deleted) continue;
        const known = links.get(`${attachment.libraryID}/${attachment.key}`) ||
          links.get(`${attachment.libraryID}/${attachment.id}`);
        const info = await PL.Snapshots.read(attachment, known, fingerprints);
        if (!info || info.role === "markdown") continue;
        const source = await Zotero.Items.getByLibraryAndKeyAsync(attachment.libraryID, info.sourceKey);
        if (!PL.AttachmentGroups.isPDF(source)) continue;
        const {language, path, hash, documentID, exportID, manifest:metadata} = info;
        const kind = info.role === "ocr" ? "ocr" : "translate";
        const record = this.ensure(source);
        const previous = kind === "ocr" ? record.ocr : record.translations[language];
        const previousItem = previous?.attachmentID && await Zotero.Items.getAsync(previous.attachmentID);
        if (!previousItem || previousItem.deleted || previousItem.libraryID !== record.libraryID ||
            (previous.attachmentKey && previousItem.key !== previous.attachmentKey) || attachment.id >= previous.attachmentID) {
          const status = { state: path ? "ready" : "missing", attachmentID: attachment.id, attachmentKey: attachment.key,
            language,
            recognitionMode:metadata.recognition_mode || (metadata.native_parser_version ? "layout" : known?.recognitionMode || null),
            localEngine:metadata.local_engine || known?.localEngine || null, needsReview:!!(metadata.needs_review ?? known?.needsReview),
            sourceRevision:kind === "ocr" ? metadata.source_revision || known?.sourceRevision || null : null,
            hash, documentID, exportID,
            editRevision: kind === "ocr" ? (metadata.edited == null ? known?.editRevision || null :
              metadata.edited ? metadata.source_revision : null) : null,
            ocrRevision: metadata.ocr_revision || known?.ocrRevision || null,
            message: path ? "" : "请先下载已同步的附件" };
          if (previous && ["queued", "processing"].includes(previous.state)) {
            status.state = previous.state;
            status.message = previous.message;
          }
          if (kind === "ocr") record.ocr = status;
          else record.translations[language] = status;
        }
      }
      for (const record of Object.values(this.records)) {
        for (const status of [record.ocr, ...Object.values(record.translations || {})]) {
          if (!status?.attachmentID) continue;
          const item = await Zotero.Items.getAsync(status.attachmentID);
          if (!item || item.deleted || item.libraryID !== record.libraryID ||
              (status.attachmentKey && item.key !== status.attachmentKey)) {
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
      if (kind === "ocr" && state === "ready" && Object.values(this.records)
        .some(record => (record.itemID === item.id || record.parentID === item.id) && record.ocr?.needsReview)) return PL.t("已识别 · 待核对");
      if (kind === "translate" && state === "ready" && Object.values(this.records).some(record =>
        (record.itemID === item.id || record.parentID === item.id) && PL.Editing?.stale(record))) return PL.t("原文已修改");
      return ({ processing: kind === "ocr" ? PL.t("识别中…") : PL.t("翻译中…"), queued: PL.t("排队中"), failed: PL.t("失败 · 可重试"),
        ready: kind === "ocr" ? PL.t("已 OCR") : PL.t("已翻译"), missing: PL.t("待下载"), pending: kind === "ocr" ? PL.t("未 OCR") : PL.t("未翻译") })[state];
    },
    async saved(source, kind, language = PL.language(), hash) {
      const record = this.get(source);
      const status = kind === "ocr" ? record?.ocr : record?.translations?.[language];
      if (!status?.attachmentID || (hash && status.hash !== hash)) return null;
      const attachment = await Zotero.Items.getAsync(status.attachmentID);
      if (!attachment || attachment.deleted || !await attachment.getFilePathAsync()) return null;
      if (attachment.libraryID !== source.libraryID || (status.attachmentKey && attachment.key !== status.attachmentKey)) return null;
      return { ...status, attachment, language };
    },
    async savedAttachment(attachment, kind) {
      const info = await PL.Snapshots.read(attachment, this.linkFor(attachment));
      if (!info?.path || info.role !== (kind === "ocr" ? "ocr" : "reader")) return null;
      const {manifest, hash, documentID, exportID, language} = info;
      return {
        attachment, attachmentID:attachment.id, hash, documentID, exportID, language,
        recognitionMode:manifest.recognition_mode || (manifest.native_parser_version ? "layout" : null),
        sourceRevision:manifest.source_revision || null, needsReview:!!manifest.needs_review,
        ocrRevision:manifest.ocr_revision || null,
      };
    },
  };
})();
