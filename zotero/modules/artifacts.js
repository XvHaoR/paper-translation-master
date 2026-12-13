"use strict";
(() => {
  const PL = PaperLoom;
  PL.Artifacts = {
    async exportHTML(window, state) {
      if (!state.saved || !state.frame?.browsingContext?.currentWindowGlobal) throw new Error("请先打开已保存的 OCR 或译文");
      const snapshot = state.saved;
      const file = await this.pickSaveFile(window, "导出论文 HTML", "paper-article.html", "HTML 阅读页", "*.html");
      if (!file) return false;
      if (state.saved !== snapshot) throw new Error("阅读窗口已更新，请重新导出 HTML");
      const path = typeof file === "string" ? file : file.path;
      const parent = PathUtils.parent(path);
      const base = PathUtils.filename(path).replace(/\.html?$/i, "").replace(/[^\p{L}\p{N} ._-]/gu, "_").trim().slice(0, 100) || "paper";
      let name = `${base}_files`, destination = PathUtils.join(parent, name), suffix = 1;
      while (await IOUtils.exists(destination)) { name = `${base}_files_${++suffix}`; destination = PathUtils.join(parent, name); }
      const page = await PL.ReaderUI.readerActor(state.frame.browsingContext.currentWindowGlobal)
        .sendQuery("paper-export", {assets:encodeURIComponent(name)});
      if (typeof page !== "string" || page.length > 20 * 1024 * 1024) throw new Error("HTML 页面内容无效或过大");
      const saved = await snapshot.attachment.getFilePathAsync();
      if (!saved) throw new Error("保存的 OCR 或译文尚未下载");
      const directory = PathUtils.parent(saved);
      await IOUtils.makeDirectory(destination);
      await Zotero.File.copyDirectory(PathUtils.join(directory, "assets"), destination);
      for (const [target, resource] of [["paper-reader.js", "paper-reader.js"], ["paper-reader.css", "reader.css"]]) {
        await IOUtils.writeUTF8(PathUtils.join(destination, target), await Zotero.File.getResourceAsync(PL.rootURI + "content/" + resource));
      }
      for (const markdown of ["ocr.md", "translation.md", "original.md"]) {
        const original = PathUtils.join(directory, markdown);
        if (await IOUtils.exists(original)) await IOUtils.copy(original, PathUtils.join(destination, markdown));
      }
      // The standalone copy carries the same scoped styles without an actor.
      const output = page.replace("</head>", `<link rel="stylesheet" href="${encodeURIComponent(name)}/paper-reader.css"></head>`);
      await IOUtils.writeUTF8(path, output);
      return true;
    },
    async pickSaveFile(window, title, filename, label, pattern) {
      const { FilePicker } = ChromeUtils.importESModule("chrome://zotero/content/modules/filePicker.mjs");
      const picker = new FilePicker();
      picker.init(window, title, picker.modeSave); picker.defaultString = filename; picker.appendFilter(label, pattern);
      return (await picker.show()) === picker.returnCancel ? null : picker.file;
    },
    async exportTables(window, items) {
      if (!Array.isArray(items) || !items.length || items.length > 200) throw new Error("表格内容无效");
      let count = 0;
      for (const item of items) {
        if (!Array.isArray(item.rows) || item.rows.length > 10000) throw new Error("表格过大");
        for (const row of item.rows) {
          if (!Array.isArray(row)) throw new Error("表格行无效");
          count += row.length;
          if (count > 100000 || row.some(cell => typeof cell !== "string" || cell.length > 100000)) throw new Error("表格过大");
        }
      }
      const xml = "\ufeff" + PL.Excel.buildWorkbook(items);
      if (xml.length > 10 * 1024 * 1024) throw new Error("导出表格超过 10MB");
      const file = await this.pickSaveFile(window, "导出 Excel 表格", "paper-tables.xls", "Excel 工作簿", "*.xls");
      if (!file) return false;
      await IOUtils.writeUTF8(file, xml);
      return true;
    },
    async extract(zipPath, destination, kind) {
      const reader = Cc["@mozilla.org/libjar/zip-reader;1"].createInstance(Ci.nsIZipReader);
      reader.open(Zotero.File.pathToFile(zipPath));
      try {
        await IOUtils.makeDirectory(destination, { ignoreExisting: true });
        const entries = reader.findEntries(null);
        let size = 0;
        while (entries.hasMore()) {
          const name = entries.getNext();
          if (name.endsWith("/")) continue;
          if (!name || name.includes("\\") || name.startsWith("/") || name.includes(":")
            || name.split("/").some(part => !part || part === "." || part === "..")) throw new Error("译文包包含不安全的路径");
          size += reader.getEntry(name).realSize;
          if (size > 300 * 1024 * 1024) throw new Error("文档包超过 300MB 限制");
          const path = PathUtils.join(destination, ...name.split("/"));
          await IOUtils.makeDirectory(PathUtils.parent(path), { createAncestors: true, ignoreExisting: true });
          reader.extract(name, Zotero.File.pathToFile(path));
        }
      }
      finally { reader.close(); }
      for (const name of ["index.html", "manifest.json", kind === "ocr" ? "ocr.md" : "translation.md"]) {
        if (!await IOUtils.exists(PathUtils.join(destination, name))) throw new Error(`文档包缺少 ${name}`);
      }
    },
    async download(source, kind, hash, artifact, language, check = () => {}, serviceURL) {
      if (!PL.alive) throw new Error("处理已停止");
      const temporary = Zotero.getTempDirectory();
      temporary.append("paperloom");
      temporary.createUnique(Ci.nsIFile.DIRECTORY_TYPE, 0o700);
      try {
        const route = kind === "ocr" ? "ocr" : "translations";
        const expected = `/api/documents/${encodeURIComponent(artifact.document_id)}/${route}/${artifact.id}/bundle.zip`;
        if (!/^[a-f0-9]{24}$/.test(artifact.id) || artifact.download_url !== expected) throw new Error("服务返回了无效的文档地址");
        const zip = PathUtils.join(temporary.path, "bundle.zip");
        await Zotero.HTTP.download(PL.serviceURL(serviceURL ?? PL.Service?.url?.()) + expected, zip);
        const directory = PathUtils.join(temporary.path, "content");
        await this.extract(zip, directory, kind);
        if (!PL.alive) throw new Error("处理已停止；服务端结果已保留");
        check();
        return await this.save(source, kind, hash, artifact, directory, language);
      }
      finally {
        // Windows can hold bundle.zip open briefly after the attachment has been saved.
        // Cleanup must also preserve the original download, extraction or import error.
        let cleanupError;
        for (const delay of [0, 300, 1000, 3000]) {
          if (delay) await Zotero.Promise.delay(delay);
          try {
            await IOUtils.remove(temporary.path, { recursive: true, ignoreAbsent: true });
            cleanupError = null;
            break;
          }
          catch (error) { cleanupError = error; }
        }
        if (cleanupError) Zotero.logError(cleanupError);
      }
    },
    async save(source, kind, hash, artifact, directory, language) {
      const mode = artifact.recognition_mode;
      const label = PL.config?.unified && mode ? PL.Recognition.label(mode) : "OCR";
      const file = PathUtils.join(directory, "manifest.json");
      const manifest = await IOUtils.readJSON(file);
      const association = {schema:1, pdf_key:source.key, pdf_md5:hash, role:kind === "ocr" ? "ocr" : "reader"};
      if (kind === "translate") association.language = language;
      const metadata = {...manifest, recognition_mode:mode || manifest.recognition_mode, local_engine:artifact.local_engine || null};
      await IOUtils.writeJSON(file, {...metadata, zotero_attachment:association});
      const { parent } = await PL.AttachmentGroups.ensure(source);
      const parentItemID = parent.id;
      const title = `论文翻译大师 ${kind === "ocr" ? label : `译文 [${language}]${mode ? " · " + label : ""}`} — ${parent.getField("title") || source.key}`;
      const created = [];
      try {
        const reader = await Zotero.Attachments.importSnapshotFromFile({
          file: PathUtils.join(directory, "index.html"), parentItemID, title,
          contentType: "text/html", charset: "utf-8", singleFile: false, url: source.getField("url") || "",
        });
        created.push(reader);
        if (kind === "translate") {
          const md = await Zotero.Attachments.importFromFile({
            file: PathUtils.join(directory, "translation.md"), parentItemID, libraryID: source.libraryID,
            title: `${title} (Markdown)`, contentType: "text/markdown",
          });
          created.push(md);
          const storage = Zotero.Attachments.getStorageDirectory(md).path;
          await Zotero.File.copyDirectory(PathUtils.join(directory, "assets"), PathUtils.join(storage, "assets"));
          await IOUtils.writeJSON(PathUtils.join(storage, "manifest.json"),
            {...metadata, zotero_attachment:{...association, role:"markdown"}});
        }
        await Zotero.DB.executeTransaction(async () => {
          for (const item of created) {
            item.addRelatedItem(source);
            await item.save();
          }
        });
        const status = { state: "ready", message: artifact.needs_review ? "部分内容待核对，请查看识别结果" : "",
          needsReview:!!artifact.needs_review, attachmentID: reader.id, attachmentKey: reader.key,
          hash, documentID: artifact.document_id, exportID: artifact.id, language,
          recognitionMode:mode || null, localEngine:artifact.local_engine || null,
          sourceRevision:kind === "ocr" ? artifact.source_revision || null : null,
          editRevision: kind === "ocr" && artifact.edited ? artifact.source_revision : null,
          ocrRevision: kind === "translate" ? artifact.ocr_revision || null : null };
        PL.Store.set(source, kind, status, language);
        if (kind === "ocr") PL.SemanticSearch?.schedule(source);
        return { ...status, attachment: reader };
      }
      catch (error) {
        for (const item of created.reverse()) await item.eraseTx();
        throw error;
      }
    },
    async exportMarkdown(window, saved, kind) {
      const path = await saved.attachment.getFilePathAsync();
      if (!path) throw new Error("附件尚未下载到本机");
      const directory = PathUtils.parent(path);
      const source = PathUtils.join(directory, kind === "ocr" ? "ocr.md" : "translation.md");
      const { FilePicker } = ChromeUtils.importESModule("chrome://zotero/content/modules/filePicker.mjs");
      const picker = new FilePicker();
      picker.init(window, "保存 Markdown", picker.modeSave);
      picker.defaultString = kind === "ocr" ? "paper-ocr.md" : `paper-${PL.language()}.md`;
      picker.appendFilter("Markdown", "*.md");
      if ((await picker.show()) === picker.returnCancel) return;
      await IOUtils.copy(source, picker.file);
      const output = typeof picker.file === "string" ? picker.file : picker.file.path;
      for (const folder of ["media", "crops"]) {
        const media = PathUtils.join(directory, "assets", folder);
        if (!await IOUtils.exists(media)) continue;
        const destination = PathUtils.join(PathUtils.parent(output), "assets", folder);
        await IOUtils.makeDirectory(destination, { createAncestors: true, ignoreExisting: true });
        await Zotero.File.copyDirectory(media, destination);
      }
    },
  };
})();
