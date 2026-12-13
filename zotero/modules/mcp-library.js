"use strict";
(() => {
  const PL = PaperLoom;
  const pendingFor = 10 * 60_000;
  const roles = ["document_title", "heading", "paragraph", "abstract", "figure_caption",
    "table_caption", "list", "equation_block", "equation_inline", "table", "code", "reference", "footnote", "authors"];
  const string = {type: "string"};
  const integer = (minimum, maximum) => ({type: "integer", minimum, maximum});
  const choices = (...values) => ({type: "string", enum: values});
  const tool = (name, description, properties, required = [], proposes = false) => ({
    name, description, inputSchema: {type: "object", properties, required, additionalProperties: false},
    annotations: {readOnlyHint: !proposes, destructiveHint: false, idempotentHint: !proposes, openWorldHint: false},
  });

  class UserError extends Error {}
  function check(condition, message) { if (!condition) throw new UserError(message); }
  function text(value, max, label, allowEmpty = false) {
    check(typeof value === "string" && value.length <= max && (allowEmpty || value.trim()),
      "Invalid " + label + " (maximum " + max + " characters).");
    return value;
  }
  const byKey = (library, key) => Zotero.Items.getByLibraryAndKeyAsync(library, key);
  const idFor = item => item.libraryID + "/" + item.key;

  async function paperFor(id) {
    const match = typeof id === "string" && /^(\d+)\/([A-Z0-9]{8})$/.exec(id);
    check(match, "Use a paper_id returned by search_papers or selected_papers.");
    const item = await byKey(Number(match[1]), match[2]);
    const paper = PL.TitleTranslations.paper(item);
    check(paper, "This paper is unavailable.");
    return paper;
  }

  function summary(paper) {
    const library = Zotero.Libraries.get(paper.libraryID);
    const group = library?.libraryType === "group" && Zotero.Groups.getByLibraryID(paper.libraryID);
    return {
      paper_id: idFor(paper), title: PL.TitleTranslations.original(paper),
      translated_title: PL.TitleTranslations.text(paper) || undefined,
      authors: paper.firstCreator || undefined, year: paper.getField("year") || undefined,
      doi: paper.getField("DOI") || undefined,
      zotero_url: "zotero://select/" + (group ? "groups/" + group.id : "library") + "/items/" + paper.key,
    };
  }

  function pdfs(paper) {
    return (paper.isRegularItem() ? Zotero.Items.get(paper.getAttachments()) : [paper])
      .filter(item => PL.AttachmentGroups.isPDF(item));
  }

  async function snapshot(paper, args, kind, language) {
    let sources = pdfs(paper);
    if (args.pdf_key !== undefined) {
      sources = sources.filter(pdf => pdf.key === args.pdf_key);
      check(sources.length, "That PDF key does not belong to this paper.");
    }
    for (const source of sources) {
      const saved = await PL.Store.saved(source, kind, language);
      if (saved?.attachment.libraryID === source.libraryID &&
          (await PL.Snapshots.read(saved.attachment, PL.Store.linkFor(saved.attachment)))?.sourceKey === source.key) {
        const path = await saved.attachment.getFilePathAsync();
        if (path) return {source, saved, directory: PathUtils.parent(path)};
      }
    }
    return null;
  }

  async function readJSON(directory, name) {
    const path = PathUtils.join(directory, name);
    return await IOUtils.exists(path) ? IOUtils.readJSON(path) : null;
  }

  function role(block) {
    if (block.type !== "caption") return block.type;
    return /table/i.test(block.layout_label) || /^\s*(?:table\b|表\s*\d)/i.test(block.content?.text)
      ? "table_caption" : "figure_caption";
  }

  function body(block) {
    const value = block?.content || {};
    return value.latex || value.html || value.text || value.items?.join("\n") || block?.layout_label || "";
  }

  function slices(value) {
    // Split lengthy tables and paragraphs without dropping any of their text.
    return value.match(/[\s\S]{1,2400}/gu) || [""];
  }

  function chunkBlocks(blocks, originals) {
    return blocks.flatMap(block => {
      const target = slices(body(block));
      const source = originals && slices(body(originals.get(block.id)));
      return Array.from({length: Math.max(target.length, source?.length ?? 0)}, (_, i) => ({
        block_id: block.id, page: block.page, type: role(block), part: i + 1,
        text: target[i] ?? "", original: source?.[i],
      }));
    });
  }

  async function readPaper(args) {
    const paper = await paperFor(args.paper_id);
    const sources = pdfs(paper);
    const metadata = {...summary(paper), abstract: paper.getField("abstractNote") || "",
      zotero_title: paper.getField("title") || "",
      pdfs: sources.map(pdf => {
        const record = PL.Store.get(pdf);
        return {pdf_key: pdf.key, source_saved: !!record?.ocr?.attachmentID,
          translation_languages: Object.keys(record?.translations || {}).filter(lang => record.translations[lang]?.attachmentID)};
      })};
    const view = args.view ?? "metadata";
    if (view === "metadata") return metadata;
    const language = args.language ?? PL.language();
    check(typeof language === "string" && /^[A-Za-z][A-Za-z0-9-]{0,15}$/.test(language), "Invalid language code.");
    const kind = view === "source" ? "ocr" : "translate";
    const entry = await snapshot(paper, args, kind, language);
    check(entry, kind === "ocr"
      ? "No saved recognition result is available locally. Run recognition or download the saved attachment in Zotero."
      : "No saved translation in this language is available locally. Translate or download it in Zotero.");
    let chunks;
    if (kind === "ocr") {
      const data = await readJSON(entry.directory, "source.json");
      if (Array.isArray(data?.blocks)) chunks = chunkBlocks(data.blocks);
    } else {
      const data = await readJSON(entry.directory, "translation-state.json");
      if (Array.isArray(data?.translated) && (view !== "bilingual" || Array.isArray(data.originals))) {
        const originals = view === "bilingual" ? new Map(data.originals.map(block => [block.id, block])) : null;
        chunks = chunkBlocks(data.translated, originals);
      }
    }
    const format = chunks ? "blocks" : "markdown";
    if (!chunks) {
      const readMarkdown = async filename => {
        const path = PathUtils.join(entry.directory, filename);
        return await IOUtils.exists(path) ? slices(await IOUtils.readUTF8(path)) : null;
      };
      const target = await readMarkdown(kind === "ocr" ? "ocr.md" : "translation.md");
      const original = view === "bilingual" ? await readMarkdown("original.md") : null;
      check(target && (view !== "bilingual" || original?.length),
        "The saved attachment has no readable text for this view.");
      chunks = Array.from({length: Math.max(target.length, original?.length ?? 0)}, (_, i) => ({
        text: target[i] ?? "", original: original?.[i],
      }));
    }
    const offset = args.offset ?? 0, limit = args.limit ?? 4;
    const end = Math.min(chunks.length, offset + limit);
    return {
      paper_id: metadata.paper_id, title: metadata.title, zotero_url: metadata.zotero_url,
      pdf_key: entry.source.key, snapshot: entry.saved.attachment.key, view, format,
      ...(kind === "translate" ? {language, source_has_changed: PL.Editing.stale(PL.Store.get(entry.source), language)} : {}),
      chunks: chunks.slice(offset, end), next_offset: end < chunks.length ? end : null, total_chunks: chunks.length,
    };
  }

  PL.MCPLibrary = {
    UserError,
    requests: new Map(),
    tools: [
      tool("selected_papers", "Get the open Zotero PDF or the papers selected in the Zotero library.",
        {limit: integer(1, 30)}),
      tool("search_papers", "Find Zotero papers by title, author, year, or DOI in accessible libraries.",
        {query: string, limit: integer(1, 30)}, ["query"]),
      tool("read_paper", "Read Zotero metadata or saved recognition/translation. Page numbers are physical PDF pages. For full text follow next_offset. Use the returned snapshot and block IDs for edit proposals.",
        {paper_id: string, view: choices("metadata", "source", "translation", "bilingual"), pdf_key: string,
          language: string, offset: integer(0, 200000), limit: integer(1, 8)}, ["paper_id"]),
      tool("propose_ocr_edit", "Propose a text or type correction to one saved recognition block. Returns a request ID; the user reviews it in Zotero Settings > Codex MCP before anything is saved. Use source view to obtain snapshot and block_id.",
        {paper_id: string, pdf_key: string, snapshot: string, block_id: string, markdown: string, role: choices(...roles)},
        ["paper_id", "pdf_key", "snapshot", "block_id"], true),
      tool("propose_metadata_edit", "Propose a change to a Zotero item's title or abstract. Requires the current value from read_paper metadata. Returns a request ID; the user reviews it in Zotero Settings > Codex MCP before saving.",
        {paper_id: string, field: choices("title", "abstractNote"), expected_value: string, value: string},
        ["paper_id", "field", "expected_value", "value"], true),
      tool("edit_status", "Check whether a proposed edit is pending, saved, rejected, expired, or failed.",
        {request_id: string}, ["request_id"]),
    ],

    async call(name, args) {
      const {properties, required} = this.tools.find(tool => tool.name === name).inputSchema;
      check(args && typeof args === "object" && !Array.isArray(args)
        && Object.keys(args).every(key => Object.hasOwn(properties, key))
        && required.every(key => Object.hasOwn(args, key)), "Invalid tool arguments.");
      for (const [key, value] of Object.entries(args)) {
        const schema = properties[key];
        check(schema.type === "string" ? typeof value === "string" && (!schema.enum || schema.enum.includes(value))
          : Number.isInteger(value) && value >= schema.minimum && value <= schema.maximum, "Invalid " + key + ".");
      }
      if (name === "read_paper") return readPaper(args);
      if (name === "selected_papers") return this.selected(args.limit ?? 10);
      if (name === "search_papers") return this.search(text(args.query, 300, "query").trim(), args.limit ?? 10);
      if (name === "propose_ocr_edit") return this.proposeRecognition(args);
      if (name === "propose_metadata_edit") return this.proposeMetadata(args);
      return this.status(args.request_id);
    },

    selected(limit) {
      const win = Zotero.getMainWindow();
      const tabs = win?.Zotero_Tabs;
      const reader = tabs?.selectedType === "reader" && Zotero.Reader.getByTabID(tabs.selectedID);
      const items = reader ? [Zotero.Items.get(reader.itemID)] : win?.ZoteroPane?.getSelectedItems() || [];
      const unique = new Map();
      for (const item of items) {
        const paper = PL.TitleTranslations.paper(item);
        if (paper) unique.set(idFor(paper), {...summary(paper), ...(reader ? {pdf_key: item.key} : {})});
        if (unique.size >= limit) break;
      }
      return {papers: [...unique.values()]};
    },

    async search(query, limit) {
      const unique = new Map();
      for (const library of Zotero.Libraries.getAll()) {
        if (!["user", "group"].includes(library.libraryType)) continue;
        const search = new Zotero.Search();
        search.libraryID = library.libraryID;
        if (/^(?:https:\/\/(?:dx\.)?doi\.org\/)?10\.\d{4,}\//i.test(query)) {
          search.addCondition("DOI", "is", query.replace(/^https:\/\/(?:dx\.)?doi\.org\//i, ""));
        } else {
          search.addCondition("quicksearch-titleCreatorYear", "contains", query);
        }
        const ids = await search.search();
        for (let index = 0; index < ids.length && unique.size < limit; index += 50) {
          const items = await Zotero.Items.getAsync(ids.slice(index, index + 50));
          for (const item of items) {
            const paper = PL.TitleTranslations.paper(item);
            if (paper) unique.set(idFor(paper), summary(paper));
            if (unique.size >= limit) break;
          }
        }
        if (unique.size >= limit) break;
      }
      return {papers: [...unique.values()]};
    },

    clean() {
      const now = Date.now();
      for (const request of this.requests.values()) {
        if (request.status === "pending" && now >= request.expires) this.finish(request, "expired");
        if (request.status !== "applying" && now > request.expires + pendingFor) this.requests.delete(request.id);
      }
    },
    clear() { this.requests.clear(); },
    next() {
      this.clean();
      return [...this.requests.values()].find(request => request.status === "pending");
    },
    finish(request, status, detail) {
      request.status = status;
      request.detail = detail;
      delete request.edit;
      delete request.before;
      delete request.after;
    },
    stage(edit, paper, label, before, after) {
      check(PL.MCP.server && PL.alive, "The MCP server is disabled.");
      this.clean();
      const active = [...this.requests.values()].filter(request => ["pending", "applying"].includes(request.status));
      check(active.length < 8 && this.requests.size < 60, "Too many edit requests. Review pending requests in Zotero and try again.");
      const id = crypto.randomUUID();
      this.requests.set(id, {id, edit, title: PL.TitleTranslations.original(paper), label,
        before, after, expires: Date.now() + pendingFor, status: "pending"});
      return this.status(id);
    },
    status(id) {
      this.clean();
      const request = this.requests.get(id);
      check(request, "Unknown edit request. It may have expired or the MCP server was restarted.");
      return {request_id: id, status: request.status,
        instruction: request.status === "pending" ? "Review this request in Zotero > Paper Translation Master Settings > Codex MCP." : undefined,
        detail: request.detail};
    },

    async proposeRecognition(args) {
      check(args.markdown !== undefined || args.role !== undefined, "Provide markdown or role.");
      if (args.markdown !== undefined) text(args.markdown, 8000, "markdown");
      const paper = await paperFor(args.paper_id);
      const entry = await snapshot(paper, args, "ocr");
      check(entry && entry.saved.attachment.key === args.snapshot, "The recognition version has changed. Read the source again.");
      check(PL.AttachmentGroups.writable(entry.source), "This library does not allow editing attachments.");
      const base = await readJSON(entry.directory, "editor.json");
      const active = await readJSON(entry.directory, "source.json");
      check(Array.isArray(base?.blocks) && Array.isArray(active?.blocks),
        "This saved recognition version must first be opened in the Zotero OCR editor.");
      const block = active.blocks.find(value => value.id === args.block_id);
      check(block && roles.includes(role(block)) && base.blocks.some(value => value.id === block.id),
        "This block is unavailable or cannot be edited with MCP.");
      const before = body(block);
      const after = args.markdown ?? before;
      const newRole = args.role ?? role(block);
      check(before !== after || role(block) !== newRole, "The proposal would make no change.");
      return this.stage({
        kind: "ocr", libraryID: entry.source.libraryID, pdfKey: entry.source.key,
        attachmentID: entry.saved.attachment.id, blockID: block.id, markdown: args.markdown, role: args.role,
      }, paper, PL.t`OCR 第 ${block.page} 页 · ${block.id}`,
        role(block) + "\n" + before, newRole + "\n" + after);
    },

    async proposeMetadata(args) {
      const paper = await paperFor(args.paper_id);
      check(paper.isRegularItem() && Zotero.Libraries.get(paper.libraryID)?.editable,
        "This Zotero item does not allow metadata edits.");
      const before = paper.getField(args.field) || "";
      const after = text(args.value, 8000, "value", args.field === "abstractNote").trim();
      check(args.expected_value === before, "The field has changed. Read the metadata again.");
      check(before !== after, "The proposal would make no change.");
      return this.stage({kind: "metadata", paperID: idFor(paper), field: args.field, before, after},
        paper, args.field === "title" ? PL.t("Zotero 标题") : PL.t("Zotero 摘要"), before, after);
    },

    async decide(id, approve, window) {
      this.clean();
      const request = this.requests.get(id);
      if (!request || request.status !== "pending") throw new Error(PL.t("这条修改请求已处理或过期。"));
      if (!approve) {
        this.finish(request, "rejected");
        return;
      }
      request.status = "applying";
      const edit = request.edit;
      try {
        if (edit.kind === "metadata") {
          const paper = await paperFor(edit.paperID);
          check(PL.alive && Zotero.Libraries.get(paper.libraryID)?.editable && (paper.getField(edit.field) || "") === edit.before,
            "The item changed or is no longer editable. Read it again and make a new request.");
          try {
            paper.setField(edit.field, edit.after);
            await paper.saveTx();
          } catch (error) {
            paper.setField(edit.field, edit.before);
            throw error;
          }
          PL.Store.refresh([paper.id]);
        } else {
          const source = await byKey(edit.libraryID, edit.pdfKey);
          check(PL.alive && PL.AttachmentGroups.isPDF(source), "The PDF is unavailable.");
          const saved = await PL.Store.saved(source, "ocr");
          check(saved?.attachment.id === edit.attachmentID, "The recognition version has changed. Read it again and make a new request.");
          const path = await saved.attachment.getFilePathAsync();
          const base = path && await readJSON(PathUtils.parent(path), "editor.json");
          check(base, "The editable OCR snapshot is unavailable.");
          const patch = {...base.changes?.[edit.blockID]};
          if (edit.markdown !== undefined) patch.markdown = edit.markdown;
          if (edit.role !== undefined) patch.role = edit.role;
          const {pendingLanguages} = await PL.Editing.saveSource(source, {
            changes: {...base.changes, [edit.blockID]: patch},
            insertions: base.insertions, order: base.order, moved: base.moved,
          }, {window, expectedAttachmentID: edit.attachmentID});
          this.finish(request, "saved", {pending_translation_languages: pendingLanguages});
          return;
        }
        this.finish(request, "saved");
      } catch (error) {
        Zotero.logError(error);
        this.finish(request, "failed", error instanceof UserError ? error.message : "Zotero could not complete the approved change.");
        throw error;
      }
    },
  };
})();
