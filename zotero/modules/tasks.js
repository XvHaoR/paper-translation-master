"use strict";
(() => {
  const PL = PaperLoom;
  PL.Tasks = {
    queue: [],
    pending: new Map(),
    lanes: new Map(),
    get running() { return [...this.lanes.values()]; },
    // Compatibility for callers that only need to know whether work is active.
    get active() { return this.running[0] || null; },
    forSource(source) { return this.running.find(task => task.kind !== "title" && task.source.id === source.id); },
    autoCandidates: new Map(),
    batches: new Map(),
    async sourceFor(item) {
      const key = item?.isAttachment() && item.attachmentContentType !== "application/pdf" &&
        (await PL.Snapshots.read(item, PL.Store.linkFor(item)))?.sourceKey;
      if (key) item = await Zotero.Items.getByLibraryAndKeyAsync(item.libraryID, key);
      if (!item) throw new Error("原 PDF 附件已删除，已保存结果仍可直接查看");
      if (item.deleted) throw new Error("这篇文献已删除，请刷新论文列表");
      if (item.isRegularItem()) {
        const best = await item.getBestAttachment();
        if (best?.attachmentContentType === "application/pdf") return best;
        const pdf = Zotero.Items.get(item.getAttachments()).find(a => a.attachmentContentType === "application/pdf");
        if (pdf) return pdf;
      }
      if (item.isAttachment() && item.attachmentContentType === "application/pdf") return item;
      throw new Error("请选择带 PDF 的文献，或直接选中 PDF 附件");
    },
    enqueue(source, kind, window = Zotero.getMainWindow(), { force = false, batch = null, mode = PL.Recognition?.defaultMode(), language = PL.language(), tablesOnly = false } = {}) {
      if (kind !== "title" && PL.Editing.jobs.has(PL.Store.key(source))) return Promise.reject(new Error("请等待 OCR 修改保存完成"));
      const key = `${PL.Store.key(source)}/${kind}/${language}/${mode || ""}/${tablesOnly ? "tables" : force ? "force" : "process"}`;
      if (this.pending.has(key)) return this.pending.get(key);
      const preceding = kind === "translate" && [...this.running, ...this.queue].filter(work => work.kind === "ocr" && work.source.id === source.id).pop();
      const prerequisite = preceding || null;
      const promise = new Promise((resolve, reject) => {
        const task = { source, kind, language, window, key, force, mode, batch, resolve, reject, prerequisite, tablesOnly };
        this.queue.push(task);
        if (!tablesOnly && PL.config?.unified && mode === "local" && (kind === "ocr" ||
            kind === "translate" && !PL.Store.get(source)?.ocr?.attachmentID)) PL.LocalOCRControl?.reserve(task);
        if (kind !== "title" && !tablesOnly) PL.Store.set(source, kind, { state: "queued", message: "等待处理" }, language);
      });
      this.pending.set(key, promise);
      this.drain();
      return promise;
    },
    drain() {
      if (!PL.alive) return;
      // OCR and remote LLM requests use independent resources. Keep one worker
      // per kind, and serialize access to each PDF so a translation cannot read
      // a document while that same document is being regenerated.
      for (const kind of ["ocr", "translate", "title"]) {
        if (this.lanes.has(kind)) continue;
        const index = this.queue.findIndex((task, index) => task.kind === kind && (kind === "title" ||
          (!this.forSource(task.source) && !this.queue.slice(0, index).some(earlier => earlier.kind !== "title" && earlier.source.id === task.source.id))));
        if (index < 0) continue;
        const [task] = this.queue.splice(index, 1);
        this.lanes.set(kind, task);
        this.run(task);
      }
    },
    async run(task) {
      task.startedAt = Date.now();
      PL.UI.refreshTasks();
      try {
        if (task.prerequisite?.error || task.prerequisite?.cancelled) throw task.prerequisite.error || new Error("前置识别已取消");
        if (task.kind !== "title" && !task.tablesOnly) PL.Store.set(task.source, task.kind, { state: "processing", message: "正在处理" }, task.language);
        const result = await (task.kind === "title" ? PL.TitleTranslations.translate(task)
          : task.kind === "ocr" ? this.ocrCore(task) : this.translateCore(task));
        task.resolve(result);
      }
      catch (error) {
        task.error = error;
        if (!task.cancelled && task.kind !== "title" && !task.tablesOnly) PL.Store.set(task.source, task.kind, { state: "failed", message: error.message }, task.language);
        task.reject(error);
      }
      finally {
        PL.LocalOCRControl?.finish(task);
        this.pending.delete(task.key);
        this.lanes.delete(task.kind);
        PL.UI.refreshTasks();
        this.drain();
      }
    },
    async request(task, method, path, body, options = {}) {
      this.check(task);
      const result = await PL.request(method, path, body, {
        serviceURL: task.serviceURL, ...options, requestObserver: xhr => { task.xhr = xhr; if (task.cancelled) xhr.abort(); },
      });
      this.check(task);
      return result;
    },
    async fingerprint(source) {
      const path = await source.getFilePathAsync();
      if (!path) throw new Error("PDF 尚未下载，请先下载或定位文件；已有结果仍可离线查看");
      if ((await IOUtils.stat(path)).size > 200 * 1024 * 1024) throw new Error("PDF 超过 200MB 限制");
      return { path, hash: await Zotero.Utilities.Internal.md5Async(Zotero.File.pathToFile(path)) };
    },
    autoPref() {
      if (PL.config?.unified) return PL.Recognition.autoPref();
      return PL.Service?.backend?.() === "cloud" ? "cloudAutoOCR" : "autoOCR";
    },
    async parse(task, fingerprint) {
      const unified = PL.config?.unified;
      const service = unified ? PL.Recognition.service(task.mode) : PL.Service;
      if (unified) {
        task.message = `正在准备${PL.Recognition.label(task.mode)}…`;
        PL.UI.refreshTasks();
      }
      if (unified && task.mode === "local" && PL.LocalOCRControl) await PL.LocalOCRControl.begin(task);
      else await service.ensure();
      task.serviceURL = service.url?.();
      this.check(task);
      const window = task.window;
      if (!window || window.closed) throw new Error("Zotero 窗口已关闭");
      const cloud = unified ? task.mode === "cloud" : service.backend?.() === "cloud";
      if (cloud && (await IOUtils.stat(fingerprint.path)).size > 50000000) throw new Error("云端 OCR 上传上限为 50 MB，请先拆分 PDF");
      const form = new window.FormData();
      const mineru = unified && ["mineru", "mineru-local"].includes(task.mode);
      form.append("ocr_mode", unified && task.mode !== "local" ? task.mode : service.ocrMode());
      form.append("force", String(task.kind === "ocr" && !!task.force || !!PL.Store.get(task.source)?.forceNextOCR));
      form.append("upload", new window.Blob([await IOUtils.read(fingerprint.path)], { type: "application/pdf" }), PathUtils.filename(fingerprint.path));
      // Record the server job ID even if cancellation races with the upload
      // response, so the newly submitted job can still be cancelled below.
      const uploaded = await PL.request("POST", "/api/jobs", undefined, { serviceURL:task.serviceURL,
        body: form, headers: { "Content-Type": "multipart/form-data", ...(mineru ? {"X-PaperLoom-MinerU":task.mode} : cloud ? {"X-PaperLoom-Cloud":"1"} : {}) },
        requestObserver: xhr => { task.xhr = xhr; if (task.cancelled) xhr.abort(); } });
      task.jobID = uploaded.job_id;
      task.jobServiceURL = task.serviceURL;
      if (task.cancelled) {
        await PL.request("POST", `/api/jobs/${encodeURIComponent(task.jobID)}/cancel`, undefined, {serviceURL:task.jobServiceURL});
        this.check(task);
      }
      const deadline = Date.now() + 3600000;
      while (PL.alive && Date.now() < deadline) {
        this.check(task);
        const job = await this.pollJob(task, uploaded.job_id);
        this.check(task);
        if (["failed", "cancelled"].includes(job.state)) throw new Error(job.errors?.join("；") || "OCR 失败");
        if (["ready", "needs_review"].includes(job.state)) return job.document_id;
        const progress = job.progress;
        const seconds = Math.floor((Date.now() - task.startedAt) / 1000);
        const elapsed = seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
        task.message = `${progress?.message || `OCR ${progress?.page || 0}/${progress?.total || "…"}`} · 已用 ${elapsed}`;
        PL.Store.set(task.source, "ocr", { state: "processing", message: task.message });
        PL.UI.refreshTasks();
        await Zotero.Promise.delay(1500);
      }
      throw new Error(PL.alive ? "OCR 等待超时，可重试继续" : "处理已停止");
    },
    async pollJob(task, id) {
      for (let attempt = 0; ; attempt++) {
        try { return await this.request(task, "GET", "/api/jobs/" + encodeURIComponent(id), undefined, {timeout:15000}); }
        catch (error) {
          this.check(task);
          if (attempt >= 3 || (error.status && ![408,429,500,502,503,504].includes(error.status))) throw error;
          task.message = "正在重新连接识别任务…";
          PL.UI.refreshTasks();
          await Zotero.Promise.delay(500 * 2 ** attempt);
        }
      }
    },
    async ocrCore(task, fingerprint) {
      const library = Zotero.Libraries.get(task.source.libraryID);
      if (!library.editable || !library.filesEditable) throw new Error("当前文献库没有写入文件的权限");
      fingerprint ||= await this.fingerprint(task.source);
      const saved = await PL.Store.saved(task.source, "ocr", task.language, fingerprint.hash);
      this.check(task);
      if (saved && !(task.kind === "ocr" && task.force) && !PL.Store.get(task.source)?.forceNextOCR &&
          (!PL.config?.unified || saved.recognitionMode === task.mode && (task.mode !== "local" ||
            saved.localEngine === PL.pref("unifiedLocalEngine", "auto")))) {
        PL.Store.set(task.source, "ocr", { ...saved, attachment: undefined, state: "ready", message: "" });
        return saved;
      }
      let documentID;
      try {
        documentID = await this.parse(task, fingerprint);
        const artifact = await this.request(task, "POST", `/api/documents/${encodeURIComponent(documentID)}/ocr-export`);
        if (PL.config?.unified) {
          artifact.recognition_mode = task.mode;
          if (task.mode === "local") artifact.local_engine = PL.pref("unifiedLocalEngine", "auto");
        }
        this.check(task);
        if ((await this.fingerprint(task.source)).hash !== fingerprint.hash) throw new Error("PDF 在处理期间已修改，请重试");
        PL.Store.ensure(task.source).forceNextOCR = false;
        if (saved?.exportID === artifact.id && (!PL.config?.unified || saved.recognitionMode === task.mode)) {
          PL.Store.set(task.source, "ocr", { ...saved, attachment: undefined, state: "ready", message: "" });
          return saved;
        }
        return await PL.Artifacts.download(task.source, "ocr", fingerprint.hash, artifact, task.language, () => this.check(task), task.serviceURL);
      }
      catch (error) {
        if (!task.cancelled) PL.Store.set(task.source, "ocr", { state: "failed", message: error.message });
        throw error;
      }
      finally { PL.LocalOCRControl?.finish(task); }
    },
    async translateCore(task) {
      const fingerprint = await this.fingerprint(task.source);
      const saved = await PL.Store.saved(task.source, "translate", task.language, fingerprint.hash);
      const latestSource = await PL.Store.saved(task.source, "ocr", task.language, fingerprint.hash);
      this.check(task);
      const previousRevision = PL.Store.get(task.source)?.forceNextTranslation?.[task.language];
      const force = !!(task.force || previousRevision);
      if (task.tablesOnly) {
        if (!PL.config?.unified || !saved || !latestSource?.sourceRevision || saved.ocrRevision !== latestSource.sourceRevision)
          throw new Error(PL.t("解析原文已更新，可在「更多」中更新译文"));
        const path = PathUtils.parent(await saved.attachment.getFilePathAsync());
        const manifest = await IOUtils.readJSON(PathUtils.join(path, "manifest.json"));
        if (manifest.ocr_revision !== latestSource.sourceRevision || manifest.pending_blocks?.length || !manifest.complete)
          throw new Error(PL.t("解析原文已更新，可在「更多」中更新译文"));
        if (manifest.table_translation) throw new Error(PL.t("当前译文已包含表格翻译"));
        await PL.Service.ensure();
        task.serviceURL = PL.Service.url?.();
        await PL.Editing.uploadSource(task, latestSource, latestSource.sourceRevision);
        return PL.Editing.retranslate(task, latestSource, saved, manifest);
      }
      if (saved && !force && !PL.Editing.stale(PL.Store.get(task.source), task.language)) {
        PL.Store.set(task.source, "translate", { ...saved, attachment: undefined, state: "ready", message: "" }, task.language);
        return saved;
      }
      const ocr = (PL.config?.unified && latestSource) || await this.ocrCore(task, fingerprint);
      PL.LocalOCRControl?.finish(task);
      await PL.Service.ensure();
      task.serviceURL = PL.Service.url?.();
      const config = await this.request(task, "GET", "/api/settings");
      if (!config.llm_base_url || !config.llm_model) throw new Error("请在论文翻译大师设置中填写翻译服务地址与模型；OCR 版本已保存");
      task.message = "正在翻译，完成后自动保存…";
      PL.UI.refreshTasks();
      // A saved OCR attachment can outlive the server workspace. If server data
      // was removed, uploading the PDF rebuilds it rather than failing forever.
      let documentID = ocr.documentID;
      if (PL.config?.unified) {
        await PL.Editing.uploadSource(task, ocr, ocr.sourceRevision);
        if (saved && !force) {
          const directory = PathUtils.parent(await saved.attachment.getFilePathAsync());
          const manifest = await IOUtils.readJSON(PathUtils.join(directory,"manifest.json"));
          if (manifest.layout_revision === ocr.sourceRevision && manifest.pending_blocks?.length)
            return PL.Editing.retranslate(task, ocr, saved, manifest);
        }
      }
      else if (ocr.editRevision) await PL.Editing.uploadSource(task, ocr);
      else try { await this.request(task, "GET", `/api/documents/${encodeURIComponent(documentID)}`, undefined, { timeout: 5000 }); }
      catch (_) {
        documentID = await this.parse(task, fingerprint);
        PL.Store.set(task.source, "ocr", { state: "ready", message: "", documentID });
      }
      const revision = force && (typeof previousRevision === "string" && previousRevision || await this.newTranslationRevision(task.source, task.language));
      const artifact = await this.request(task, "POST", `/api/documents/${encodeURIComponent(documentID)}/translations`, {
        lang_to: task.language, force,
        source_revision: (PL.config?.unified ? ocr.sourceRevision : ocr.editRevision) || undefined,
        revision: revision || undefined,
      });
      if (PL.config?.unified) artifact.recognition_mode = ocr.recognitionMode;
      this.check(task);
      if ((await this.fingerprint(task.source)).hash !== fingerprint.hash) throw new Error("PDF 在翻译期间已修改，请重试");
      const result = await PL.Artifacts.download(task.source, "translate", fingerprint.hash, artifact, task.language, () => this.check(task), task.serviceURL);
      if (PL.Store.get(task.source)?.forceNextTranslation) delete PL.Store.get(task.source).forceNextTranslation[task.language];
      await PL.Store.flush();
      return result;
    },
    async newTranslationRevision(source, language) {
      const record = PL.Store.ensure(source);
      const revision = Array.from(crypto.getRandomValues(new Uint8Array(12)), value => value.toString(16).padStart(2,"0")).join("");
      (record.forceNextTranslation ||= {})[language] = revision;
      await PL.Store.flush();
      return revision;
    },
    check(task) {
      if (task.cancelled || !PL.alive) throw new Error("处理已取消");
    },
    async cancel(matches, message, recordCancellation = false) {
      const queued = this.queue.filter(matches);
      this.queue = this.queue.filter(task => !matches(task));
      for (const task of queued) {
        task.cancelled = true; task.reject(new Error(message)); this.pending.delete(task.key);
        PL.LocalOCRControl?.finish(task);
      }
      const running = this.running.filter(matches);
      const settled = running.map(task => this.pending.get(task.key)?.catch(() => {}));
      if (recordCancellation) {
        for (const task of [...queued, ...running]) {
          PL.Store.set(task.source, task.kind, {state:"failed", message}, task.language);
          if (task.kind === "translate" && !PL.Store.get(task.source)?.ocr?.attachmentID)
            PL.Store.set(task.source, "ocr", {state:"failed", message});
        }
      }
      for (const task of running) {
        task.cancelled = true;
        task.xhr?.abort();
      }
      for (const task of running) {
        if (task.jobID) {
          try { await PL.request("POST", `/api/jobs/${encodeURIComponent(task.jobID)}/cancel`, undefined, { timeout: 3000, serviceURL:task.jobServiceURL }); }
          catch (error) { Zotero.logError(error); }
        }
      }
      // Cancelling one paper must not stop the shared model/service or another
      // paper's concurrent translation. The backend cancels just this OCR job.
      await Promise.all(settled);
      PL.UI.refreshTasks();
    },
    async clearOCR(source) {
      if (PL.Editing.jobs.has(PL.Store.key(source))) throw new Error("请等待 OCR 修改保存完成");
      const library = Zotero.Libraries.get(source.libraryID);
      if (!library.editable || !library.filesEditable) throw new Error("当前文献库没有写入权限");
      await this.cancel(task => task.kind !== "title" && task.source.id === source.id, "OCR 结果已清除");
      PL.ReaderUI.releaseOCR(source);
      const attachments = await PL.Snapshots.forSource(source, "ocr");
      if (attachments.length) await Zotero.Items.trashTx(attachments.map(item => item.id));
      const record = PL.Store.ensure(source);
      record.ocr = { state: "pending", message: "旧 OCR 已清除，下次将重新识别" };
      record.forceNextOCR = true;
      if (record.semanticIndexed) record.semanticCleared = true;
      await PL.Store.flush();
      PL.SemanticSearch?.schedule(source);
      PL.Store.refresh();
    },
    async clearTranslation(source, language = PL.language()) {
      const library = Zotero.Libraries.get(source.libraryID);
      if (!library.editable || !library.filesEditable) throw new Error("当前文献库没有写入权限");
      const matches = task => task.source.id === source.id && task.kind === "translate" && task.language === language;
      await this.cancel(matches, "译文已清除");
      PL.ReaderUI.releaseTranslation(source, language);
      const attachments = await PL.Snapshots.forSource(source, "translate", language);
      if (attachments.length) await Zotero.Items.trashTx(attachments.map(item => item.id));
      const record = PL.Store.ensure(source);
      delete record.translations[language];
      await this.newTranslationRevision(source, language);
      PL.Store.refresh();
    },
    async selected(window, action, mode) {
      const items = [...window.ZoteroPane.getSelectedItems()];
      const reader = window.Zotero_Tabs?.selectedType === "reader" && Zotero.Reader.getByTabID(window.Zotero_Tabs.selectedID);
      const view = window.ZoteroPane.itemsView;
      const focus = view?.selection?.focused;
      const focused = Number.isInteger(focus) && focus >= 0 && view.getRow?.(focus)?.ref;
      const current = reader ? Zotero.Items.get(reader.itemID) : items.find(item => item.id === focused?.id) || items[0];
      return this.runItems(window, action, current ? [current] : [], mode, true);
    },
    async runItems(window, action, items, mode, withTitle = false, onBatch) {
      if (!items.length) throw new Error("请先选中文献或 PDF 附件");
      const titlesOnly = action === "translate-title";
      const sources = [];
      const snapshots = new Map();
      const errors = [];
      for (const item of items) {
        try {
          const source = titlesOnly ? PL.TitleTranslations.paper(item) : await this.sourceFor(item);
          if (!source) throw new Error("请选择有标题的文献");
          if (!sources.some(value => value.id === source.id)) sources.push(source);
          if (PL.config?.unified && action.startsWith("open-") && item !== source && item.isAttachment?.()) {
            const saved = await PL.Store.savedAttachment(item, action === "open-ocr" ? "ocr" : "translate");
            if (saved) snapshots.set(source.id, saved);
          }
        }
        catch (error) { errors.push(error.message); }
      }
      const translate = ["translate", "ocr-translate"].includes(action);
      const processing = translate || ["ocr", "force-ocr", "translate-title"].includes(action);
      const batch = processing && sources.length ? {
        id: crypto.randomUUID(), kind: titlesOnly ? "title" : translate ? "translate" : "ocr",
        total: sources.length, done: 0, success: 0, failed: 0, skipped: errors.length, finished: false,
      } : null;
      if (batch) {
        this.batches.set(batch.id, batch); this.lastBatch = batch;
        onBatch?.(batch);
        PL.UI.refreshTasks();
      }
      const promises = sources.map(async source => {
        try {
          if (action === "clear-ocr") { await this.clearOCR(source); return; }
          if (action === "clear-translation") { await this.clearTranslation(source); return; }
          if (titlesOnly) {
            await this.enqueue(source, "title", window, {batch, mode: ""});
            batch.success++;
            return;
          }
          const kind = translate || action === "open-translation" ? "translate" : "ocr";
          let saved;
          if (action.startsWith("open-")) saved = snapshots.get(source.id) || await PL.Store.saved(source, kind);
          else {
            if (action === "ocr-translate") await this.enqueue(source, "ocr", window, {batch, mode});
            const full = this.enqueue(source, kind, window, {force: action === "force-ocr", batch, mode});
            const paper = translate && withTitle && PL.TitleTranslations.paper(source);
            if (paper && PL.TitleTranslations.original(paper)) {
              const results = await Promise.allSettled([full, this.enqueue(paper, "title", window, {batch, mode: ""})]);
              const failures = results.flatMap((result, index) => result.status === "rejected"
                ? [`${index ? "标题" : "全文"}翻译失败：${result.reason.message}`] : []);
              if (failures.length) throw new Error(failures.join("\n"));
              saved = results[0].value;
            } else saved = await full;
          }
          if (!saved) throw new Error(kind === "ocr" ? "尚无 OCR 版本，请先执行 OCR" : "尚无译文，请先执行翻译");
          // Processing is always a background operation, even for a one-paper
          // batch. Only the user's explicit View command creates a reader tab.
          if (action.startsWith("open-") && sources.length === 1) {
            const reader = await PL.ReaderUI.open(source);
            await PL.ReaderUI.setMode(reader, "split", { kind, saved });
          }
          if (batch) batch.success++;
        }
        catch (error) { if (batch) batch.failed++; errors.push(`${source.getField("title") || source.key}：${error.message}`); }
        finally { if (batch) { batch.done++; PL.UI.refreshTasks(); } }
      });
      await Promise.all(promises);
      if (batch) {
        batch.finished = true;
        this.batches.delete(batch.id); PL.UI.refreshTasks();
      }
      if (errors.length) throw new Error(errors.join("\n\n"));
      return batch;
    },
    register() {
      this.observer = Zotero.Notifier.registerObserver({ notify: (event, type, ids) => {
        if (type !== "item") return;
        if (["delete", "trash"].includes(event) && [...PL.Store.links()].some(link => ids.includes(link.attachmentID))) {
          PL.Store.reconcile().then(() => { PL.Store.flush(); PL.Store.refresh(); }).catch(error => Zotero.logError(error));
        }
        if (!PL.pref(this.autoPref(), false)) return;
        if (event === "add") for (const id of ids) this.autoCandidates.set(id, { started: Date.now(), mode:PL.Recognition?.defaultMode() });
        if (event === "add" || (event === "modify" && ids.some(id => this.autoCandidates.has(id)))) {
          clearTimeout(this.autoTimer);
          this.autoTimer = setTimeout(() => this.processAuto().catch(error => Zotero.logError(error)), 1000);
        }
      } }, ["item"], "paperloom");
    },
    async processAuto() {
      if (!PL.alive || !PL.pref(this.autoPref(), false)) { this.autoCandidates.clear(); return; }
      for (const [id, candidate] of this.autoCandidates) {
        if (PL.config?.unified && candidate.mode !== PL.Recognition.defaultMode()) {
          this.autoCandidates.delete(id);
          continue;
        }
        const item = await Zotero.Items.getAsync(id);
        if (!item || item.deleted || !item.isAttachment() || item.attachmentContentType !== "application/pdf") {
          this.autoCandidates.delete(id);
          continue;
        }
        if (!await item.getFilePathAsync()) {
          if (Date.now() - candidate.started > 300000) this.autoCandidates.delete(id);
          continue;
        }
        this.autoCandidates.delete(id);
        // Automatic processing is deliberately OCR-only, regardless of LLM configuration.
        this.enqueue(item, "ocr", undefined, {mode:candidate.mode}).catch(error => Zotero.logError(error));
      }
      if (this.autoCandidates.size) this.autoTimer = setTimeout(() => this.processAuto().catch(error => Zotero.logError(error)), 3000);
    },
    shutdown() {
      clearTimeout(this.autoTimer);
      if (this.observer) Zotero.Notifier.unregisterObserver(this.observer);
      for (const task of this.queue.splice(0)) {
        PL.LocalOCRControl?.finish(task);
        if (task.kind !== "title") PL.Store.set(task.source, task.kind, { state: "failed", message: "处理已停止，可以重试" }, task.language);
        task.reject(new Error("插件已停用"));
      }
      for (const task of this.running) { task.cancelled = true; task.xhr?.abort(); }
      this.pending.clear();
    },
  };
  // Small public entry points are also useful for Zotero's developer console.
  PL.sourceFor = item => PL.Tasks.sourceFor(item);
  PL.ocr = (window, source) => PL.Tasks.enqueue(source, "ocr", window);
  PL.translate = (window, source) => PL.Tasks.enqueue(source, "translate", window);
  PL.savedFor = async (source, language = PL.language(), hash) => (await PL.Store.saved(source, "translate", language, hash))?.attachment;
})();
