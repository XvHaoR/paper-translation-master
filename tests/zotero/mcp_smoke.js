const mcpOriginalStartup = startup;
startup = async function (...args) {
  await mcpOriginalStartup(...args);
  setTimeout(runMCPSmoke, 0);
};

async function runMCPSmoke() {
  const PL = PaperLoom;
  try {
    await Zotero.uiReadyPromise;
    await Zotero.Libraries.userLibrary.waitForDataLoad("item");
    const win = Zotero.getMainWindow();
    if (PL.MCP.server) throw new Error("MCP must start disabled");
    const paper = new Zotero.Item("journalArticle");
    paper.setField("title", "MCP fixture 文献");
    paper.setField("abstractNote", "Original abstract");
    paper.setField("DOI", "10.9876/mcp-fixture");
    await paper.saveTx();
    const pdf = await Zotero.Attachments.importFromFile({file: mcpTest.pdf, parentItemID: paper.id});
    const manifest = await IOUtils.readJSON(PathUtils.join(mcpTest.ocr, "manifest.json"));
    await PL.Artifacts.save(pdf, "ocr", "fixture", manifest, mcpTest.ocr, "zh");
    const translated = await IOUtils.readJSON(PathUtils.join(mcpTest.translation, "manifest.json"));
    await PL.Artifacts.save(pdf, "translate", "fixture", translated, mcpTest.translation, "zh");
    PL.Service.project = async () => mcpTest.root;
    PL.Service.python = async () => mcpTest.python;

    const dialog = PL.UI.settings(win);
    const wait = async (predicate, timeout = 20000) => {
      const deadline = Date.now() + timeout;
      while (!await predicate()) {
        if (Date.now() > deadline) throw new Error("Timed out waiting for fixture action");
        await Zotero.Promise.delay(100);
      }
    };
    await wait(() => dialog.document.getElementById("mcpEnabled") && dialog.document.readyState === "complete");
    const $ = id => dialog.document.getElementById(id);
    if (PL.uiLocale !== "fr" || $("close").textContent !== "Fermer" || $("mcpApprove").textContent !== "Approuver et enregistrer") {
      throw new Error("French settings locale was not applied in Zotero");
    }
    $("tab-mcp").click();
    $("mcpEnabled").click();
    if (!PL.MCP.server) throw new Error("Could not enable MCP in settings");

    await IOUtils.writeJSON(mcpTest.ready, {token: PL.pref("mcpToken", ""), paper_id: PL.Store.key(paper), pdf_key: pdf.key});
    for (const verdict of ["reject", "approve", "ocr", "conflict"]) {
      const file = PathUtils.join(mcpTest.run, verdict + ".json");
      await wait(() => IOUtils.exists(file), 45000);
      const {id} = await IOUtils.readJSON(file);
      await wait(() => PL.MCPLibrary.next()?.id === id && !$("mcpReview").hidden);
      if (paper.getField("abstractNote") !== (verdict === "reject" || verdict === "approve" ? "Original abstract" : "Updated abstract")) {
        throw new Error("Metadata changed without approval");
      }
      if (verdict === "ocr" && !$("mcpAfter").value.includes("OCR 已校订")) throw new Error("OCR review preview missing");
      if (verdict === "conflict") {
        paper.setField("abstractNote", "Updated separately in Zotero");
        await paper.saveTx();
      }
      $(verdict === "reject" ? "mcpReject" : "mcpApprove").click();
      await wait(() => !["pending", "applying"].includes(PL.MCPLibrary.status(id).status));
    }
    await wait(() => IOUtils.exists(PathUtils.join(mcpTest.run, "done")));
    $("mcpEnabled").click();
    if (PL.MCP.server || PL.pref("mcpEnabled", true)) throw new Error("MCP still enabled");
    await IOUtils.writeJSON(mcpTest.result, {ok: true});
  } catch (error) {
    await IOUtils.writeJSON(mcpTest.result, {ok: false, error: String(error), stack: error.stack});
  }
  Zotero.quit();
}
