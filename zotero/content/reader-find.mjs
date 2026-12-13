import {textModel, modelRange} from "./text-alignment.mjs";

const ALL = "paperloom-find-all", CURRENT = "paperloom-find-current";

// Never rewrite the article or change the Selection, which would disturb
// saved annotation offsets and trigger PDF navigation.
export class ReaderFind {
  constructor(actor) {
    this.actor = actor; this.doc = actor.document; this.win = actor.contentWindow;
    this.matches = [];
    this.key = event => {
      if (event.isComposing || event.defaultPrevented || this.doc.body.dataset.zoteroBridge !== "true") return;
      const find = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f";
      if (!find && (event.key !== "Escape" || !this.open)) return;
      event.preventDefault(); event.stopPropagation();
      this.actor.sendAsyncMessage("reader-find-key", find ? "open" : "close");
    };
    this.doc.addEventListener("keydown", this.key, true);
  }
  scan(query) {
    const literal = query.split(/\s+/u).map(s => s.replace(/[.*+?^$()|[\]\\]/g, "\\$&")).join("\\s+");
    const pattern = new RegExp(literal, "giu");
    const nodes = this.doc.querySelectorAll("main .pl-source,main .pl-target");
    for (const node of nodes.length ? nodes : this.doc.querySelectorAll("main")) {
      if (!node.getClientRects().length || node.closest("[hidden],.pl-deleted")) continue;
      const model = textModel(node, {includeHeadings:true});
      for (const hit of model.text.matchAll(pattern)) {
        const range = modelRange(model, hit.index, hit.index + hit[0].length);
        if (range) this.matches.push(range);
      }
    }
  }
  paint(name, ranges, priority) {
    if (!this.win.CSS?.highlights || !this.win.Highlight) {
      if (name === CURRENT) this.showCurrentOverlay();
      return;
    }
    const layer = new this.win.Highlight();
    for (const range of ranges) layer.add(range);
    layer.priority = priority;
    this.win.CSS.highlights.set(name,layer);
  }
  // Older Zotero browsers lack CSS Highlights. Draw only the active hit,
  // without inserting marks into text nodes used for annotation anchors.
  showCurrentOverlay() {
    if (!this.overlay) {
      this.overlay = this.doc.createElement("div");
      this.overlay.className = "pl-find-overlay";
      this.overlay.setAttribute("aria-hidden","true");
      this.doc.body.append(this.overlay);
      this.redraw = () => {
        const range = this.matches[this.index];
        this.overlay.replaceChildren();
        for (const rect of range.getClientRects()) {
          if (!rect.width || !rect.height) continue;
          const mark = this.doc.createElement("i");
          Object.assign(mark.style, {left:rect.left+"px",top:rect.top+"px",width:rect.width+"px",height:rect.height+"px"});
          this.overlay.append(mark);
        }
      };
      this.doc.addEventListener("scroll",this.redraw,true);
      this.win.addEventListener("resize",this.redraw);
    }
    this.redraw();
  }
  search({query,step,open}) {
    this.open = open;
    const mode = this.doc.body.dataset.translationMode;
    const change = !query || query !== this.query || mode !== this.mode;
    if (change) {
      this.clear(); this.query = query; this.mode = mode;
      if (query) this.scan(query);
      this.index = step < 0 ? this.matches.length - 1 : 0;
      if (this.matches.length) {
        this.doc.body.classList.add("pl-finding");
        this.paint(ALL,this.matches,1);
      }
    }
    const count = this.matches.length;
    if (!count) return {index:0,count};
    if (!change && step) this.index = (this.index + step + count) % count;
    const range = this.matches[this.index];
    this.actor.interactions?.suppressScroll();
    const rect = range.getBoundingClientRect();
    if (rect.top < 12 || rect.bottom > this.win.innerHeight - 12)
      this.doc.scrollingElement.scrollTop += rect.top - this.win.innerHeight * .35;
    const parent = range.startContainer.parentElement;
    const table = parent.closest(".paper-table .paper-media-stage") || parent.closest("table");
    if (table) {
      const box = table.getBoundingClientRect();
      if (rect.left < box.left || rect.right > box.right) table.scrollLeft += rect.left - box.left - 12;
    }
    this.paint(CURRENT,[range],2);
    return {index:this.index + 1,count};
  }
  clear() {
    for (const name of [ALL,CURRENT]) this.win.CSS?.highlights?.delete(name);
    if (this.overlay) {
      this.doc.removeEventListener("scroll",this.redraw,true);
      this.win.removeEventListener("resize",this.redraw);
      this.overlay.remove(); this.overlay = null;
    }
    this.doc.body?.classList.remove("pl-finding");
    this.matches = []; this.query = "";
  }
  destroy() {
    this.doc.removeEventListener("keydown",this.key,true);
    this.clear();
  }
}
