"use strict";
(() => {
  const PL = PaperLoom;
  // A session owns only the browser/action connection. Appearance and source
  // navigation have separate lifetimes and cannot unregister these callbacks.
  PL.ReaderSession = {
    async legacyPrograms(folder) {
      // Older translations omitted algorithm sections, but the source OCR
      // still exists next to the HTML. Send only matching bounded fragments
      // and neighbour IDs to this document, never the whole state file.
      try {
        const path = PathUtils.join(folder, "translation-state.json");
        if ((await IOUtils.stat(path)).size > 16 * 1024 * 1024) return [];
        const blocks = (await IOUtils.readJSON(path)).originals;
        if (!Array.isArray(blocks) || blocks.length > 20000) return [];
        let budget = 512000;
        return blocks.map(b => {
          const id = String(b.id || "").slice(0,160);
          const text = b.content?.text;
          if (typeof text !== "string" || text.length > 100000 || text.length > budget ||
              !(/^(algorithm|algorithm_body|pseudo_?code|code_block)$/i.test(b.layout_label) ||
                /^\s*(?:algorithm|算法|演算法)\s*[A-Z]?\d+/i.test(text) ||
                /^\s*(?:inputs?|requires?|输入|輸入)\s*[:：]/i.test(text) && text.includes("\n"))) return {id};
          budget -= text.length;
          return {id, type:b.type, layout_label:b.layout_label, page:b.page,
            bbox:Array.isArray(b.bbox) ? b.bbox.slice(0,4) : [], content:{text}};
        });
      } catch (_) { return []; } // Legacy metadata is optional.
    },
    matches(state, frame = state.frame) {
      return !!state.uri && frame === state.frame &&
        frame?.currentURI?.spec?.split("#")[0] === state.uri.split("#")[0];
    },
    bind(state) {
      const frame = state.frame, uri = state.uri;
      if (!frame?.browsingContext?.id) return;
      state.bridgeID = frame.browsingContext.id;
      frame._paperloomFind = command => {
        if (!PL.alive || !this.matches(state, frame) || state.pane?.hidden) return;
        if (command === "open") state.find?.open();
        if (command === "close") state.find?.close(false);
      };
      frame._paperloomAction = data => {
        if (!PL.alive || state.frame !== frame || state.uri !== uri) throw new Error(PL.t("阅读窗口已更新，请重试"));
        return PL.ReaderUI.action(state, data);
      };
      frame._paperloomOptions = () => {
        let annotations = [];
        try { annotations = PL.ReaderAnnotations?.list(state) || []; }
        catch (error) { Zotero.logError(error); }
        const legacyPrograms = this.matches(state,frame) ? state.legacyPrograms : [];
        return { view: PL.ReaderUI.viewOptions(state), css: PL.readerStyle, annotations, uiStrings: PL.uiStrings, legacyPrograms };
      };
    },
    unbind(state) {
      state.navigation?.reset();
      state.legacyPrograms = null;
      PL.ReverseSelection.clear(state);
      PL.ScrollSync.unbind(state);
      if (state.frame) { delete state.frame._paperloomAction; delete state.frame._paperloomOptions; delete state.frame._paperloomFind; }
      state.bridgeID = null; state.bridgeGlobal = null; state.bridgePending = null;
      state.bridgeStatus = "closed"; state.bridgeError = "";
    },
    async connect(state) {
      const frame = state.frame, global = frame?.browsingContext?.currentWindowGlobal;
      if (!global || global.documentURI?.spec?.split("#")[0] !== state.uri?.split("#")[0]) return false;
      this.bind(state);
      if (state.bridgeGlobal === global && state.bridgeStatus === "ready") return true;
      if (state.bridgePending?.global === global) return state.bridgePending.promise;
      state.bridgeStatus = "connecting";
      const current = () => PL.alive && state.frame === frame && frame.browsingContext?.currentWindowGlobal === global;
      const promise = Promise.resolve().then(async () => {
        try {
          const result = await PL.ReaderUI.readerActor(global).sendQuery("reader-connect");
          if (!current()) return false;
          state.bridgeGlobal = global;
          state.bridgeStatus = result?.available ? "ready" : "waiting";
          state.bridgeError = result?.available ? "" : result?.error || PL.t("段落定位连接尚未完成");
          return result?.available === true;
        } catch (error) {
          if (current()) { state.bridgeStatus = "failed"; state.bridgeError = error.message; Zotero.logError(error); }
          return false;
        } finally {
          if (state.bridgePending?.promise === promise) state.bridgePending = null;
        }
      });
      state.bridgePending = { global, promise };
      return promise;
    },
  };
})();
