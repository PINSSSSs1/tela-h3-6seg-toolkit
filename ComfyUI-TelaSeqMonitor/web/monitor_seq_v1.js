import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// 续接步骤监视 v1 —— 适配 MieTelaSegmentSamplerV1（分段续接），老的 BZ 监视器不动
console.log("[续接步骤监视] monitor_seq_v1 已加载");

const CN = {
  KSampler: "采样器",
  KSamplerAdvanced: "采样器",
  BanZhang_MMH3_Upscale: "终极放大",
  MiniMaxH3OneClickHDStar7: "一键高清",
  MieTelaRef2VASamplerV2: "Tela 采样",
  MieTelaFL2VASamplerV2: "Tela 采样",
  MieTelaSegmentSamplerV1: "续接采样",
};
const STEP_NODES = new Set(Object.keys(CN));

function fmt(ms) {
  if (ms === null || ms === undefined || ms < 0 || !isFinite(ms)) return "-";
  const s = Math.round(ms / 1000);
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? m + " 分 " + String(r).padStart(2, "0") + " 秒" : r + " 秒";
}
function findNode(id) {
  try {
    if (app.graph && app.graph.getNodeById) {
      const n = app.graph.getNodeById(Number(id));
      if (n) return n;
    }
    return ((app.graph && app.graph._nodes) || []).find((x) => String(x.id) === String(id)) || null;
  } catch (e) { return null; }
}
function typeOf(id) { const n = findNode(id); return n ? n.type : ""; }
function labelOf(id) {
  const n = findNode(id);
  if (n && n.title) return n.title + "（#" + id + "）";
  const t = typeOf(id);
  return (CN[t] || t || "未知节点") + "（#" + id + "）";
}

function initNode(node) {
  if (node.__mon) return;
  node.__mon = {
    runStart: 0, runEnd: 0, note: "", totalSegs: 0,
    order: [], rec: new Map(), el: null,
  };

  const ta = document.createElement("textarea");
  ta.readOnly = true;
  ta.style.cssText =
    "width:100%;height:100%;box-sizing:border-box;resize:none;border:none;outline:none;" +
    "background:#0b0b0b;color:#6cf09a;font:13px/1.5 monospace;padding:8px;border-radius:4px;" +
    "margin:0;display:block;";
  ta.value = "等待运行…";
  let domWidget = null;
  try {
    domWidget = node.addDOMWidget("monitor", "monitor", ta, {
      getValue() { return ""; }, setValue() {}, hideOnZoom: false,
    });
    if (domWidget) {
      domWidget.computeSize = function (width) {
        const h = Math.max(80, (node.size ? node.size[1] : 320) - 72);
        return [width, h];
      };
    }
  } catch (e) { console.error("[续接步骤监视] addDOMWidget 失败", e); }
  ta.value = "等待运行…";

  node.__mon.el = ta;
  try {
    const box = ta.parentElement;
    if (box) {
      box.style.height = "100%";
      box.style.padding = "0";
      box.style.margin = "0";
      box.style.background = "transparent";
    }
  } catch (e) {}
  if (!node.size || node.size[0] < 360) node.size = [440, 320];

  const fit = () => {
    try {
      const h = Math.max(80, (node.size ? node.size[1] : 320) - 72);
      ta.style.height = h + "px";
      if (domWidget && domWidget.computeSize) {
        try { node.setSize([node.size[0], node.size[1]]); } catch (e) {}
      }
    } catch (e) {}
  };
  fit();
  const origResize = node.onResize;
  node.onResize = function (size) {
    if (origResize) { try { origResize.apply(this, arguments); } catch (e) {} }
    fit();
  };

  const recOf = (id) => {
    const m = node.__mon;
    let r = m.rec.get(id);
    if (!r) {
      r = { id: id, label: labelOf(id), type: typeOf(id), steps: [], cur: 0, max: 0,
            active: false, startedAt: 0, stepAt: 0, total: 0 };
      m.rec.set(id, r);
      m.order.push(id);
    }
    return r;
  };

  const render = () => {
    const m = node.__mon;
    const now = performance.now();
    const out = [];
    let doneCount = 0, activeId = null;

    for (const id of m.order) {
      const r = m.rec.get(id);
      if (!r) continue;
      let total = 0;
      for (const v of r.steps) total += v;
      if (r.active) total += (now - r.stepAt);
      else if (r.total > total && r.steps.length === 0) total = r.total;
      if (!r.active && !r.steps.length && total < 1000) continue;
      if (r.active) activeId = id; else doneCount++;

      out.push(r.label);
      if (r.active) {
        out.push("  正在第 " + Math.min(r.cur + 1, r.max || r.cur + 1) + "/" + (r.max || "?") + " 步 · 本步已用 " + fmt(now - r.stepAt));
      } else {
        out.push("  ✓ 本段完成");
      }
      if (r.steps.length) out.push("  " + r.steps.map((v, i) => (i + 1) + "步 " + fmt(v)).join("，"));
      out.push("  本段总计 " + fmt(total));
      out.push("");
    }

    const nseg = m.totalSegs || m.order.length;
    if (m.order.length || m.runStart) {
      out.push("—— " + (activeId
        ? "第 " + Math.min(doneCount + 1, nseg || 1) + "/" + nseg + " 段进行中"
        : doneCount + "/" + (nseg || doneCount) + " 段完成") + " ——");
      out.push("本次任务总计 " + fmt(m.runStart ? (m.runEnd || now) - m.runStart : 0));
    }
    if (m.note) out.push(m.note);
    if (!m.runStart && !m.order.length) out.unshift("等待运行…");
    ta.value = out.join("\n");
  };

  const closeRec = (id, at) => {
    const m = node.__mon;
    const r = m.rec.get(String(id)) || m.rec.get(Number(id));
    if (!r || !r.active) return;
    r.total = at - r.startedAt;
    r.active = false;
  };

  api.addEventListener("execution_start", () => {
    const m = node.__mon;
    m.runStart = performance.now(); m.runEnd = 0;
    m.note = "运行中…";
    m.order = []; m.rec = new Map();
    try {
      m.totalSegs = ((app.graph && app.graph._nodes) || []).filter((n) => n && STEP_NODES.has(n.type)).length;
    } catch (e) { m.totalSegs = 0; }
    render();
  });

  api.addEventListener("progress_state", (e) => {
    const m = node.__mon;
    const d = (e && e.detail) || {};
    const nodes = d.nodes || {};
    const now = performance.now();
    if (!m.runStart) m.runStart = now;

    for (const key of Object.keys(nodes)) {
      const t = typeOf(key);
      if (!STEP_NODES.has(t)) continue;
      const info = nodes[key] || {};
      const r = recOf(key);
      if (!r.active) { r.active = true; r.startedAt = r.startedAt || now; r.stepAt = r.stepAt || now; }
      const max = Number(info.max || 0);
      const v = Number(info.value || 0);
      if (max && max !== r.max) {
        if (v < r.cur) { r.cur = 0; r.stepAt = now; }
        r.max = max;
      }
      while (r.cur < v) { r.steps.push(now - r.stepAt); r.stepAt = now; r.cur++; }
      if (r.active && r.max > 0 && r.cur >= r.max) {
        r.total = now - r.startedAt;
        r.active = false;
      }
    }
    render();
  });

  api.addEventListener("executed", (e) => {
    const d = (e && e.detail) || {};
    if (d.node === undefined || d.node === null) return;
    const id = d.node;
    if (!STEP_NODES.has(typeOf(id))) return;
    closeRec(id, performance.now());
    render();
  });

  const finish = (txt) => {
    const m = node.__mon;
    const now = performance.now();
    for (const id of m.order) closeRec(id, now);
    m.runEnd = now;
    m.note = txt;
    render();
  };
  api.addEventListener("execution_success", () => finish("✅ 完成"));
  api.addEventListener("execution_error", () => finish("❌ 出错"));

  setInterval(() => {
    const m = node.__mon;
    if (!m.runStart) return;
    for (const id of m.order) {
      const r = m.rec.get(id);
      if (r && r.active) { render(); return; }
    }
  }, 1000);

  render();
  console.log("[续接步骤监视] 已初始化 #" + node.id);
}

app.registerExtension({
  name: "TelaSeq.StepMonitor.V1",
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== "TelaSeqStepMonitor") return;
    const orig = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      orig?.apply(this, arguments);
      try { initNode(this); } catch (e) { console.error("[续接步骤监视] init 异常", e); }
    };
  },
});

setInterval(() => {
  try {
    for (const n of ((app.graph && app.graph._nodes) || [])) {
      if (n && n.type === "TelaSeqStepMonitor" && !n.__mon) {
        console.log("[续接步骤监视] 扫描补初始化 #" + n.id);
        initNode(n);
      }
    }
  } catch (e) { console.error("[续接步骤监视] 扫描出错", e); }
}, 1500);
