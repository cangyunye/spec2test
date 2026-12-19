"use strict";
/* ═══════════════════════════════════════════════════════════════
   CaseCraft Web Shell · 前端交互
   聊天流 + 步骤条 + 门禁评审 + 产物卡片（逻辑图/测试表/变更/检索）
   ═══════════════════════════════════════════════════════════════ */

const $ = (id) => document.getElementById(id);

const S = {
  view: "workbench", // workbench | tasks | assets | notebook | env | task
  sessions: [],      // /api/sessions 最近快照（工作台 / 任务页共用）
  taskFilter: "all",
  taskQuery: "",
  taskSel: new Set(), // 任务页批量删除勾选的 thread_id
  docTab: "summary", // 当前交付文档页签
  docPayload: null,  // /api/sessions/{tid}/docs 响应
  tid: null, running: false, gate: null, gatePayload: null,
  stage: "clarify", startedAt: 0, lastNodeAt: 0, timer: null,
  graph: null, report: null, health: null, noCode: false, testCardEl: null,
  scripts: null,     // 按测试环境生成的自动化脚本元数据（artifact.test_scripts）
  autoScroll: true, live: new Map(), theme: document.documentElement.dataset.theme || "light",
  mermaidReady: false,
  lastSeq: 0,        // 事件游标：断线重连/换会话回来按此补齐丢失进度
  req: {},           // 当前会话 requirement（含 project_root，TC-CHECKLIST 浏览用）
  history: [],       // 回退锚点（GET /history，新→旧）
  msgIds: new Set(), // 已渲染的消息 id：compress 截断会整批重发保留消息，据此去重
  pendingEdit: null, // 「编辑重发」流程中：回退完成后放回输入框的原文
  adoptSel: new Set(),      // 测试卡勾选采纳的用例 id（采纳 = 评审通过）
  exportAdoptedOnly: false, // 导出时仅包含已采纳用例（勾选生效）
  pendingDistill: null,     // 评审通过后要弹的沉淀建议卡：null=不弹，数组=预勾选的采纳集
  distillPromptEl: null,    // 已插出的沉淀建议卡 DOM（防重复）
  stopped: false,           // 流程被用户终止停在半途（服务端 resumable）：composer 显示「⏵ 继续」
  stopping: false,          // 已请求终止、等 stopped 事件落地的过渡态
  stopSeen: false,          // 本轮 run 收到过 stopped 事件（stream_end 时定性用）
  noticeIds: new Set(),     // 已渲染的通知 id：实时事件与会话回放各来一份，按 id 去重
  lib: { root: "", tree: [], exists: true, search: "",       // TC-CHECKLIST 浏览抽屉数据（/api/library 全量缓存）
         tab: "checklist", cases: [], threads: [], casesRoot: "",
         extract: null },  // 文本提取会话：{cases, srcLabel}（/api/case-library/extract 产出的勾选表格）
  wb: {
    pages: { todo: 1, assets: 1, done: 1, notes: 1 },
    loaded: false, loading: false,
    assets: [], checklistItems: 0, casesTotal: 0,
    notes: [], noteLines: 0,
  },
};

/* 全局环境文档库 + 代码仓库库（配置弹层 / 右侧「环境/代码源」页签共用） */
const ENV_LIB = { environments: [], repos: [], tab: "environment", envRoot: "", reposRoot: "" };

/* 需求记事本：业务线 → 时间线 → 条目详情（笔记 / 可选拷问对话 / 可选方案） */
const NB = { lines: [], root: "", lineId: "", entryId: null, detail: null, lineDraft: null, newEntryOpen: false };
const NB_CHANGE_TYPES = { new: "新增", change: "变更", fix: "修复", decision: "决策" };

/* 居中纸面选择窗口（业务类型 / 需求记事本复用；可扩展其他选择器） */
const PICKER = { options: [], current: [], currentValue: "", onPick: null, emptyText: "", query: "" };

/* 是否提供项目代码：true=代码模式（检索/生成）；false=仅需求模式（直接出端到端用例） */
function reqNoCode(req) {
  req = req || {};
  return !(req.existing_code_accessible || String(req.project_root || "").trim());
}

/* ── 小工具 ──────────────────────────────────────────── */

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function h(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}
/* 轻量 markdown 渲染：先 esc() 转义原文，再只注入自己生成的受控标签，防 XSS */
function mdInline(s) {
  let out = esc(s);
  out = out.replace(/`([^`]+)`/g, '<code class="md-code">$1</code>');
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  return out;
}
function mdBlock(md) {
  const frag = document.createDocumentFragment();
  const lines = String(md ?? "").replace(/\r\n?/g, "\n").split("\n");
  const isHead = (l) => /^\s{0,3}#{1,6}\s+/.test(l);
  const isUl = (l) => /^\s*[-*+]\s+/.test(l);
  const isOl = (l) => /^\s*\d+[.)]\s+/.test(l);
  const isHr = (l) => /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(l);
  const isFence = (l) => /^\s*```/.test(l);
  const isQuote = (l) => /^\s{0,3}>\s?/.test(l);
  const isTableSep = (l) => /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/.test(l) && l.includes("|");
  const isTableStart = (idx) => idx + 1 < lines.length && lines[idx].includes("|") && isTableSep(lines[idx + 1]);
  const splitRow = (l) => {
    let s = String(l).trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((x) => x.trim());
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if ((m = line.match(/^\s*```(\w*)\s*$/))) {
      const codeLines = [];
      i += 1;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { codeLines.push(lines[i]); i += 1; }
      i += 1;
      const pre = h("pre", "md-pre");
      pre.appendChild(h("code", null, codeLines.join("\n")));
      frag.appendChild(pre); continue;
    }
    if (isHr(line)) { frag.appendChild(h("hr", "md-hr")); i += 1; continue; }
    if (!line.trim()) { i += 1; continue; }
    if ((m = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/))) {
      const el = h("h4", "md-h");
      el.innerHTML = mdInline(m[2].replace(/\s+#+\s*$/, ""));
      frag.appendChild(el); i += 1; continue;
    }
    if (isTableStart(i)) {
      const headers = splitRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitRow(lines[i])); i += 1;
      }
      const wrap = h("div", "md-table-wrap");
      const table = h("table", "md-table");
      const thead = document.createElement("thead");
      const trh = document.createElement("tr");
      headers.forEach((c) => {
        const th = document.createElement("th");
        th.innerHTML = mdInline(c);
        trh.appendChild(th);
      });
      thead.appendChild(trh); table.appendChild(thead);
      if (rows.length) {
        const tbody = document.createElement("tbody");
        rows.forEach((r) => {
          const tr = document.createElement("tr");
          headers.forEach((_, idx) => {
            const td = document.createElement("td");
            td.innerHTML = mdInline(r[idx] || "");
            tr.appendChild(td);
          });
          tbody.appendChild(tr);
        });
        table.appendChild(tbody);
      }
      wrap.appendChild(table); frag.appendChild(wrap); continue;
    }
    if (isQuote(line)) {
      const buf = [];
      while (i < lines.length && isQuote(lines[i])) {
        buf.push(lines[i].replace(/^\s{0,3}>\s?/, "")); i += 1;
      }
      const bq = h("blockquote", "md-quote");
      bq.innerHTML = buf.map(mdInline).join("<br>");
      frag.appendChild(bq); continue;
    }
    if (isUl(line)) {
      const ul = h("ul", "md-list");
      while (i < lines.length && (m = lines[i].match(/^\s*[-*+]\s+(.*)$/))) {
        const li = document.createElement("li");
        const chk = m[1].match(/^\[([ xX])\]\s+(.*)$/);
        if (chk) {
          li.classList.add("md-check");
          li.innerHTML = (chk[1].toLowerCase() === "x" ? "☑ " : "☐ ") + mdInline(chk[2]);
        } else {
          li.innerHTML = mdInline(m[1]);
        }
        ul.appendChild(li); i += 1;
      }
      frag.appendChild(ul); continue;
    }
    if (isOl(line)) {
      const ol = h("ol", "md-list");
      while (i < lines.length && (m = lines[i].match(/^\s*\d+[.)]\s+(.*)$/))) {
        const li = h("li"); li.innerHTML = mdInline(m[1]); ol.appendChild(li); i += 1;
      }
      frag.appendChild(ol); continue;
    }
    const p = h("div", "md-p");
    const buf = [];
    while (i < lines.length && lines[i].trim() && !isHead(lines[i]) && !isUl(lines[i]) && !isOl(lines[i])
           && !isFence(lines[i]) && !isQuote(lines[i]) && !isHr(lines[i]) && !isTableStart(i)) {
      buf.push(lines[i]); i += 1;
    }
    p.innerHTML = buf.map(mdInline).join("<br>");
    frag.appendChild(p);
  }
  return frag;
}
function fmtDur(ms) { return (ms / 1000).toFixed(1) + "s"; }
function stageName(s) {
  return ({
    clarify: "需求澄清", doc_review: "文档确认", graph: "逻辑制图",
    search: "代码检索", code: "代码生成", test: "测试设计", review: "人工验收", done: "完成",
  })[s] || s;
}
const TIER_NAME = { functional: "功能", performance: "性能", security: "安全" };
/* 用例规范枚举（筛选条与「补录用例」表单共用） */
const CASE_PRIOS = ["P0", "P1", "P2", "P3"];
const CASE_TYPES = ["正向", "反向", "边界值", "等价类", "状态流转", "场景法", "性能", "安全"];

async function api(url, opts) {
  const resp = await fetch(url, opts);
  if (!resp.ok) {
    let msg = await resp.text().catch(() => "");
    try { msg = JSON.parse(msg).detail || msg; } catch { }
    throw new Error(msg.slice(0, 300) || `HTTP ${resp.status}`);
  }
  return resp.json();
}

function toast(title, body, kind, action) {
  const box = $("toasts");
  while (box.children.length >= 3) box.firstChild.remove(); // 最多同时 3 条
  const t = h("div", "toast" + (kind === "err" ? " err" : ""));
  t.appendChild(h("b", null, title));
  if (body) t.appendChild(h("p", null, body));
  if (action) {
    const b = h("button", "toast-act", action.label);
    b.onclick = (e) => { e.stopPropagation(); t.remove(); action.onClick(); };
    t.appendChild(b);
  }
  t.onclick = () => t.remove();
  box.appendChild(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 250); }, 4500);
}

/* 错误分类：给用户可懂的标题 + 下一步建议 */
function classifyError(text) {
  const t = String(text || "");
  // LLM.OUTPUT_FORMAT 是本地 schema 校验拒绝（模型没按约定 JSON 输出），
  // 与 Key/额度/网络无关，必须排在通用 LLM. 判断前面（曾致误导用户自查网络）
  if (/OUTPUT_FORMAT/i.test(t))
    return { title: "模型输出不符合约定格式", adv: "系统已自动重试；若持续出现，把内容换种说法（分条说明），或在设置里更换模型。" };
  if (/LLM\.|api[_ ]?key|API key|401|Unauthorized|quota|余额/i.test(t))
    return { title: "LLM 调用失败", adv: "检查 .env 中的 Agent / 模型配置；可运行 `devflow check-llm` 自检。" };
  if (/CLARIFY\.LOOP/i.test(t))
    return { title: "澄清轮次用尽", adv: "需求信息长期不完整已终止流程；建议新建会话并在开头给出更完整的需求。" };
  if (/LINT/i.test(t))
    return { title: "生成代码未通过 Lint", adv: "流程会自动重试修复；若多次失败可驳回图后在需求中补充约束。" };
  if (/review/i.test(t))
    return { title: "评审回退", adv: "", info: true };
  return { title: "节点执行出错", adv: "流程已记录错误并停止；可修复后重试，或新建会话。" };
}

/* ── 主题 ────────────────────────────────────────────── */

const MERMAID_VARS = {
  dark: {
    primaryColor: "#1f1f24", primaryTextColor: "#f2f2f0", primaryBorderColor: "#3a3a44",
    lineColor: "#6e6e78", secondaryColor: "#17171b", tertiaryColor: "#17171b",
    mainBkg: "#1f1f24", nodeBorder: "#3a3a44", fontSize: "13px",
  },
  light: {
    primaryColor: "#f1f1ee", primaryTextColor: "#161613", primaryBorderColor: "#b9b7af",
    lineColor: "#8c8c85", secondaryColor: "#ffffff", tertiaryColor: "#ffffff",
    mainBkg: "#f1f1ee", nodeBorder: "#b9b7af", fontSize: "13px",
  },
};

function initMermaid() {
  if (typeof mermaid === "undefined") return;
  mermaid.initialize({
    startOnLoad: false, theme: "base", securityLevel: "loose",
    themeVariables: MERMAID_VARS[S.theme] || MERMAID_VARS.dark,
    flowchart: { curve: "basis", htmlLabels: true },
  });
  S.mermaidReady = true;
}

function toggleTheme() {
  S.theme = S.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = S.theme;
  localStorage.setItem("df-theme", S.theme);
  initMermaid();
  if (S.graph?.mermaid_source) renderGraphInto($("gCanvasBody"), S.graph.mermaid_source, null);
}

/* ── Mermaid 渲染 ────────────────────────────────────── */

async function renderMermaid(el, src) {
  if (!S.mermaidReady) initMermaid();
  if (!S.mermaidReady) throw new Error("mermaid 未加载");
  el.removeAttribute("data-processed");
  el.textContent = src;
  await mermaid.run({ nodes: [el] });
}

/* ── 步骤条 ──────────────────────────────────────────── */

const STEPS = [
  ["clarify", "需求澄清"], ["graph", "逻辑制图"],
  ["search", "代码检索"], ["code", "代码生成"], ["test", "测试设计"],
  ["review", "人工验收"], ["done", "完成"],
];
const STAGE_ORDER = { clarify: 0, graph: 1, search: 2, code: 3, test: 4, review: 5, done: 6 };

function buildStepper() {
  const nav = $("stepper");
  nav.innerHTML = "";
  STEPS.forEach(([id, label], i) => {
    const step = h("div", "step"); step.dataset.s = id;
    if (STAGE_REVERT_NODE[id]) {
      step.title = "点击回退到此步骤并重跑下游";
      step.onclick = () => {
        if (S.running) { toast("流程推进中", "等当前步骤暂停后再回退", "err"); return; }
        const anchor = anchorForNode(STAGE_REVERT_NODE[id]);
        if (!anchor) { toast("该步骤还没有可回退的存档", "流程执行到这一步后即可回退", "err"); return; }
        openRevertModal(anchor);
      };
    }
    const dot = h("span", "step-dot mono"); dot.textContent = String(i + 1).padStart(2, "0");
    step.appendChild(dot);
    step.appendChild(h("span", "step-label", label));
    nav.appendChild(step);
  });
}

function setStep(idx, running) {
  // 仅需求模式：代码检索/代码生成两步显示为跳过，不参与 done/active 标记
  const skipped = (id) => S.noCode && (id === "search" || id === "code");
  document.querySelectorAll("#stepper .step").forEach((el, i) => {
    if (skipped(el.dataset.s)) {
      el.classList.add("skip");
      el.classList.remove("done", "active", "running");
      return;
    }
    el.classList.remove("skip");
    el.classList.toggle("done", i < idx || (idx === 7 && i === 7));
    el.classList.toggle("active", i === idx && idx !== 7);
    el.classList.toggle("running", !!(running && i === idx));
  });
}
function stepIdxForStage(stage) {
  if (stage === "requirement_review") return 1;   // 制图前门禁：停在「逻辑制图」步
  if (stage === "human_review") return 5;  // 门禁 id（openGate/submitGate 直接传入），漏映射会被兜底回 0
  if (stage in STAGE_ORDER) return STAGE_ORDER[stage];
  return 0;
}

/* ── 动态流 ──────────────────────────────────────────── */

function feedInner() {
  let inner = $("feed").querySelector(".feed-inner");
  if (!inner) {
    inner = h("div", "feed-inner");
    $("feed").appendChild(inner);
  }
  $("feedEmpty")?.remove();
  return inner;
}
function feedAppend(el) {
  feedInner().appendChild(el);
  if (S.autoScroll) $("feed").scrollTop = $("feed").scrollHeight;
}
$("feed")?.addEventListener("scroll", () => {
  const f = $("feed");
  S.autoScroll = f.scrollHeight - f.scrollTop - f.clientHeight < 90;
});

function addUserMsg(text, msgId) {
  const m = h("div", "msg me");
  if (msgId) m.dataset.msgId = msgId;
  m.appendChild(h("span", "who", "YOU"));
  m.appendChild(h("div", "bubble", text));
  attachMsgActions(m, text, true);
  feedAppend(m);
}
function addAiMsg(text, label, msgId) {
  const m = h("div", "msg ai");
  if (msgId) m.dataset.msgId = msgId;
  m.appendChild(h("span", "who", label ? `AI · ${label}` : "AI"));
  m.appendChild(h("div", "bubble", text));
  attachMsgActions(m, text, false);
  feedAppend(m);
}
/* 气泡下方操作行（常显，长内容也不必往上翻找）：
   用户 → 编辑重发（回退+原文回填）/ 回到此处；AI → 回到此处（该回复作废重生成） */
function attachMsgActions(m, text, isUser) {
  const row = h("div", "msg-actions");
  if (isUser) {
    const edit = h("button", "msg-act", "✎ 编辑重发");
    edit.title = "回退到这条消息发出前，并把原文放回输入框供修改后重发";
    edit.onclick = (e) => { e.stopPropagation(); editAndResend(m, text); };
    row.appendChild(edit);
  }
  const rev = h("button", "msg-act", "⟲ 回到此处");
  rev.title = isUser
    ? "回退到这条消息发出前（不改内容），其后的产出作废并重跑"
    : "回退到这条回复之前并重新执行，该回复会重新生成";
  rev.onclick = (e) => { e.stopPropagation(); revertToMessage(m, isUser); };
  row.appendChild(rev);
  m.appendChild(row);
}
function addDivider(label, sub, info) {
  // sub 可能是对象（门禁上的就地修改，如 {platform: "windows"}）：转成 k=v 的可读摘要，
  // 直接拼字符串会渲染成 [object Object]
  if (sub && typeof sub === "object") {
    const parts = Object.entries(sub).map(([k, v]) => {
      const txt = Array.isArray(v) ? v.join("/") : (v && typeof v === "object" ? JSON.stringify(v) : String(v));
      return `${k}=${txt}`;
    });
    const joined = parts.join("；");
    sub = joined.length > 140 ? joined.slice(0, 140) + "…" : joined;
  }
  const d = h("div", "divider" + (info ? " info" : ""));
  const span = h("span", "mono", label + (sub ? `  ·  ${sub}` : ""));
  d.appendChild(span);
  feedAppend(d);
  return d;
}
/* 系统细行：provider 切换 / 使用等可见化信息 */
function addSysLine(text, tone) {
  const d = h("div", "sys-line" + (tone ? ` ${tone}` : ""));
  d.appendChild(h("span", "mono", text));
  feedAppend(d);
  return d;
}

/* ── 通知（notice）：载入回执 / 跳过清单 / 跨系统提示等非对话信息 ──
   服务端不把这类内容写进对话消息（LLM 看不到），经 state.notices 持久 +
   SSE notice 事件实时推送；两个渠道各来一份，按 notice.id 去重 */
function addNotice(n) {
  if (!n || !n.text) return;
  if (n.id) {
    if (S.noticeIds.has(n.id)) return;
    S.noticeIds.add(n.id);
  }
  addSysLine((n.level === "warn" ? "⚠ " : "ⓘ ") + n.text, n.level === "warn" ? "warn" : "ok");
}

function addAsk(items) {
  const card = h("div", "ask");
  card.appendChild(h("div", "who", "NEED INPUT · 需要补充"));
  const ul = h("ul");
  items.forEach((q) => ul.appendChild(h("li", null, q)));
  card.appendChild(ul);
  feedAppend(card);
}
/* 澄清方式选择卡：普通澄清首轮追问后出现一次，点按钮即以该指令继续会话 */
function addModeChoice() {
  const card = h("div", "mode-choice");
  card.appendChild(h("div", "mc-title", "换一种澄清方式？（也可以不选，直接在下方输入补充内容）"));
  const btns = h("div", "mc-btns");
  const pick = (label, text) => {
    const b = h("button", "mc-btn", label);
    b.onclick = () => {
      if (S.running || S.gate) return;
      card.classList.add("picked");
      btns.querySelectorAll(".mc-btn").forEach((x) => { x.disabled = true; });
      addUserMsg(text);
      setRunning(true);
      startRun({ op: "message", text });
    };
    return b;
  };
  btns.appendChild(pick("🧠 头脑风暴 · 逐条探讨", "头脑风暴"));
  btns.appendChild(pick("🔥 拷问 · 逐题深挖", "拷问"));
  card.appendChild(btns);
  feedAppend(card);
}
function addError(text) {
  const c = classifyError(text);
  const card = h("div", "err-card");
  card.appendChild(h("div", "err-title", c.title));
  if (c.adv) card.appendChild(h("div", "err-adv", c.adv));
  card.appendChild(h("div", "err-detail", text));
  feedAppend(card);
}

/* LLM 实时输出气泡（token 流） */
function liveEnsure(node, label) {
  if (S.live.has(node)) return S.live.get(node);
  const show = /clarify/.test(node); // 制图等节点输出为 JSON，默认折叠
  const box = h("div", "live");
  const head = h("div", "live-head");
  const caret = h("span", "caret");
  caret.appendChild(h("i")); caret.appendChild(h("i")); caret.appendChild(h("i"));
  head.appendChild(caret);
  head.appendChild(h("span", null, `AI · ${label || node} 正在输出`));
  head.appendChild(h("span", "live-count mono", "0"));
  box.appendChild(head);
  const body = h("div", "live-body" + (show ? "" : " raw"));
  if (!show) body.style.display = "none";
  box.appendChild(body);
  head.onclick = () => {
    const vis = body.style.display !== "none";
    body.style.display = vis ? "none" : "block";
  };
  feedAppend(box);
  const rec = { el: box, body, count: head.querySelector(".live-count"), text: "", show };
  S.live.set(node, rec);
  return rec;
}
function liveAppend(node, label, chunk) {
  const rec = liveEnsure(node, label);
  rec.text += chunk;
  rec.body.textContent = rec.text;
  rec.count.textContent = rec.text.length + " 字";
  if (S.autoScroll) $("feed").scrollTop = $("feed").scrollHeight;
}
let pendingLive = null; // token 流的暂存文本：canonical messages 未到时才落盘
function liveFinalize(node) {
  const rec = S.live.get(node);
  if (!rec) return;
  if (rec.show && rec.text.trim()) pendingLive = rec.text.trim();
  rec.el.remove();
  S.live.delete(node);
}
function flushPendingLive() {
  if (pendingLive) { addAiMsg(pendingLive, "实时"); pendingLive = null; }
}
function liveClearAll() {
  S.live.forEach((r) => r.el.remove());
  S.live.clear();
}

/* ── 产物卡片 ────────────────────────────────────────── */

function cardShell(title) {
  const card = h("div", "card");
  const head = h("div", "card-head");
  head.appendChild(h("span", "card-title", title));
  const sp = h("span", "spacer");
  head.appendChild(sp);
  const actions = h("div", "card-actions");
  head.appendChild(actions);
  card.appendChild(head);
  return { card, actions };
}
function miniBtn(label, onClick, title) {
  const b = h("button", "mini-btn", label);
  if (title) b.title = title;
  b.onclick = onClick;
  return b;
}

function download(name, text, mime) {
  const blob = new Blob([text], { type: mime || "text/plain;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}

/* 逻辑图卡片：缩放 / 平移 / 节点检查器 */
let gState = { s: 1, tx: 0, ty: 0 };
function gApply(canvas, zoomTag) {
  canvas.style.transform = `translate(${gState.tx}px, ${gState.ty}px) scale(${gState.s})`;
  if (zoomTag) zoomTag.textContent = Math.round(gState.s * 100) + "%";
}

function renderGraphCard(graph) {
  S.graph = graph;
  const gLabel = GRAPH_TYPE_LABELS[graph.graph_type] || "流程图";
  const { card, actions } = cardShell(
    `LOGIC GRAPH · 逻辑图${graph.graph_type && graph.graph_type !== "flowchart" ? " · " + gLabel : ""}`);
  actions.appendChild(miniBtn("−", () => { gState.s = Math.max(.3, gState.s - .15); gApply($("gCanvas"), $("gZoom")); }, "缩小"));
  actions.appendChild(miniBtn("＋", () => { gState.s = Math.min(3, gState.s + .15); gApply($("gCanvas"), $("gZoom")); }, "放大"));
  actions.appendChild(miniBtn("1:1", () => { gState = { s: 1, tx: 0, ty: 0 }; gApply($("gCanvas"), $("gZoom")); }, "重置视图"));
  actions.appendChild(miniBtn("⧉ 复制源码", () => copyText(graph.mermaid_source, "Mermaid 源码已复制")));
  actions.appendChild(miniBtn("↓ .mmd", () => download(`logic-${graph.graph_id || S.tid}.mmd`, graph.mermaid_source)));
  actions.appendChild(miniBtn("⟲ 重制图", () => openRevertForNode("requirement_review"),
    "回退到需求确认的时点（可顺带修改需求），重新生成逻辑图"));

  const vp = h("div", "graph-vp");
  const canvas = h("div", "graph-canvas"); canvas.id = "gCanvas";
  const mEl = h("div", "mermaid"); mEl.id = "gCanvasBody";
  canvas.appendChild(mEl);
  vp.appendChild(canvas);
  const zoomTag = h("span", "zoom-tag mono", "100%"); zoomTag.id = "gZoom";
  vp.appendChild(zoomTag);
  card.appendChild(vp);

  // 平移 / 缩放
  let drag = null;
  vp.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, tx: gState.tx, ty: gState.ty, moved: false };
    vp.setPointerCapture(e.pointerId);
  });
  vp.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    gState.tx = drag.tx + dx; gState.ty = drag.ty + dy;
    gApply(canvas, zoomTag);
  });
  vp.addEventListener("pointerup", () => { setTimeout(() => { drag = null; }, 0); });
  vp.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = vp.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const old = gState.s;
    gState.s = Math.min(3, Math.max(.3, gState.s * (e.deltaY < 0 ? 1.12 : 0.89)));
    const k = gState.s / old;
    gState.tx = mx - (mx - gState.tx) * k;
    gState.ty = my - (my - gState.ty) * k;
    gApply(canvas, zoomTag);
  }, { passive: false });

  // 节点点击检查器
  const inspect = h("div", "g-inspect hidden");
  mEl.addEventListener("click", (e) => {
    if (drag?.moved) return;
    const g = e.target.closest("g.node");
    const nodes = graph.nodes || [];
    const nid = g?.id || g?.dataset?.id;
    const node = nid && nodes.find((n) => (n.node_id || "") === nid.replace(/^flowchart-/, ""));
    if (!node) { inspect.classList.add("hidden"); return; }
    inspect.innerHTML = "";
    inspect.classList.remove("hidden");
    const row = (k, v, mono) => {
      const d = h("div");
      d.appendChild(h("span", "k", k));
      const vv = h("span", "v" + (mono ? " mono" : ""), v || "—");
      d.appendChild(vv);
      return d;
    };
    inspect.appendChild(row("NODE", node.node_id, true));
    inspect.appendChild(row("名称", node.label));
    inspect.appendChild(row("类型", node.node_type, true));
    const cm = h("div");
    cm.appendChild(h("span", "k", "改动"));
    cm.appendChild(h("span", "chip-mod" + (node.is_modified ? " yes" : ""), node.is_modified ? "本次修改" : "复用"));
    inspect.appendChild(cm);
    const cr = node.code_ref;
    if (cr && (cr.file_path || typeof cr === "string")) {
      const ref = typeof cr === "string" ? cr : `${cr.file_path}${cr.line_start ? `:${cr.line_start}-${cr.line_end}` : ""}${cr.symbol ? ` · ${cr.symbol}` : ""}`;
      inspect.appendChild(row("代码", ref, true));
    }
  });
  card.appendChild(inspect);

  feedAppend(card);
  gState = { s: 1, tx: 0, ty: 0 };
  renderGraphInto(mEl, graph.mermaid_source, zoomTag);
  return card;
}

async function renderGraphInto(el, src, zoomTag) {
  try {
    await renderMermaid(el, src);
    gApply($("gCanvas") || el.parentElement, zoomTag);
  } catch (err) {
    const box = el.closest(".card, .gate-panel") || el.parentElement;
    const fb = h("div", "mmd-fallback");
    fb.appendChild(h("div", "err-adv", "Mermaid 渲染失败（语法问题），已回退为源码视图"));
    const pre = h("pre", null, src);
    fb.appendChild(pre);
    const wrap = el.parentElement;
    wrap.replaceChildren(fb);
  }
}

/* 代码检索卡片 */
function renderContextCard(items) {
  const { card } = cardShell(`CODE CONTEXT · 代码检索 · ${items.length}`);
  const body = h("div", "card-body");
  const list = h("div", "ctx-list");
  items.forEach((it) => {
    const file = it.file_path || it.path || it.source || "未知文件";
    const item = h("div", "ctx-item");
    const head = h("div", "ctx-file");
    head.appendChild(h("span", null, "▸ " + file));
    if (it.symbol) head.appendChild(h("span", "chip-mod", String(it.symbol)));
    if (it.score !== undefined) head.appendChild(h("span", "mono", ` score ${Number(it.score).toFixed(2)}`));
    head.appendChild(h("span", "arrow", "▶"));
    const pre = h("pre", "ctx-snippet", it.snippet || it.code || it.content || JSON.stringify(it, null, 2));
    head.onclick = () => item.classList.toggle("open");
    item.appendChild(head);
    item.appendChild(pre);
    list.appendChild(item);
  });
  body.appendChild(list);
  card.appendChild(body);
  feedAppend(card);
}

/* 代码变更卡片 */
function renderChangesCard(changes) {
  const { card, actions } = cardShell(`CODE CHANGES · 代码变更 · ${changes.length}`);
  actions.appendChild(miniBtn("⟲ 重新生成", () => openRevertForNode("graph_render"),
    "回退到图表渲染完成的时点，重新生成代码"));
  const body = h("div", "card-body");
  changes.forEach((ch) => {
    const box = h("div", "diff-file");
    const head = h("div", "diff-head");
    head.appendChild(h("span", null, ch.file_path || "?"));
    head.appendChild(h("span", "act", ch.action || "update"));
    if (ch.lint_passed !== undefined && ch.lint_passed !== null)
      head.appendChild(h("span", "act", ch.lint_passed ? "lint ✓" : "lint ✗"));
    box.appendChild(head);
    const diff = String(ch.diff || "（无 diff 内容）");
    const pre = h("pre", "diff-pre");
    diff.split("\n").forEach((line) => {
      const cls = line.startsWith("+") && !line.startsWith("+++") ? "add"
        : line.startsWith("-") && !line.startsWith("---") ? "del" : null;
      const span = h("span", cls, line || " ");
      pre.appendChild(span);
      pre.appendChild(document.createTextNode("\n"));
    });
    box.appendChild(pre);
    body.appendChild(box);
  });
  card.appendChild(body);
  feedAppend(card);
}

/* 测试场景卡片：筛选 + 导出 */
const tFilter = { tier: "all", prio: "all", q: "" };

/* 兼容两种 case 形态：LLM 分级场景 / 代码级测试（mock provider） */
function normCase(c) {
  const origin = c.origin === "manual" ? "manual" : "ai";
  if (c.title) {
    return {
      case_id: c.case_id || "",
      tier: c.tier || "functional",
      priority: c.priority || "P2",
      case_type: c.case_type || "",
      title: c.title,
      target: c.target || "",
      precondition: c.precondition || "",
      steps: c.steps || "",
      expected: c.expected || "",
      data_requirement: c.data_requirement || "",
      rationale: c.rationale || "",
      origin,
    };
  }
  return {
    case_id: c.case_id || "",
    tier: c.tier || "functional",
    priority: c.priority || "P2",
    case_type: c.case_type || "",
    title: c.test_symbol || c.symbol || "(未命名测试)",
    target: c.test_file || c.target || "",
    precondition: c.precondition || "",
    steps: c.code_snippet || c.steps || "",
    expected: c.expected || "",
    data_requirement: "",
    rationale: c.covered_edges ? `覆盖边：${c.covered_edges.join("、")}` : (c.rationale || ""),
    origin,
  };
}

/* 导出筛选：仅在勾选「仅导出已采纳用例」时按 S.adoptSel 过滤；无选中则提示并中止 */
function chooseExportCases(cases) {
  const list = cases || [];
  if (!S.exportAdoptedOnly) return list;
  const ids = S.adoptSel || new Set();
  const out = list.filter((c) => c && ids.has(c.case_id));
  if (!out.length) {
    toast("没有可导出的已采纳用例", "请先在测试场景卡勾选采纳，或关闭「仅导出已采纳」");
    return null;
  }
  return out;
}

function exportAdoptQuery() {
  if (!S.exportAdoptedOnly) return "";
  const ids = [...(S.adoptSel || [])].filter(Boolean);
  if (!ids.length) {
    toast("没有可导出的已采纳用例", "请先在测试场景卡勾选采纳，或关闭「仅导出已采纳」");
    return null;
  }
  return "&case_ids=" + encodeURIComponent(ids.join(","));
}

function renderTestCard(report) {
  S.report = report;
  const cases = (report.test_cases || []).map(normCase);
  // 补录用例入口：终审门禁待决（评审中）或流程完成后（补录仅影响导出物）
  const canAddCase = S.gate === "human_review" || S.stage === "done";
  const { card, actions } = cardShell(`TEST DESIGN · 测试场景 · ${cases.length}`);
  actions.appendChild(miniBtn("⟲ 重新设计", () => openRevertForNode("checklist_route_match"),
    "回退到清单路由后的时点，重新设计测试用例"));
  if (canAddCase) {
    actions.appendChild(miniBtn("＋ 添加用例", openAddCaseModal,
      "按用例规范补录一条人工用例：表单填写或描述生成，AI 规范化后追加到末尾（编号接续，标记「人工」）"));
    actions.appendChild(miniBtn("⬆ 导入用例", () => $("caseImportFile").click(),
      "导入编辑后的 .csv / .json / .md（CASES.md 可直接改完导回；合并更新/追加或替换全部）"));
  }

  // 测试概述（总-分结构的总文档；方法论来自 doc-based/functional testcase-generator skills）
  if (report.overview || (report.self_check || []).length) {
    const ov = h("div", "card-note t-overview");
    if (report.overview) {
      const row = h("div", "t-ov-row");
      row.appendChild(h("span", "t-ov-mark", "📋"));
      row.appendChild(mdBlock(report.overview));
      ov.appendChild(row);
    }
    (report.self_check || []).forEach((s) => {
      const row = h("div", "t-ov-row");
      row.appendChild(h("span", "t-ov-mark", "✓"));
      row.appendChild(mdBlock(s));
      ov.appendChild(row);
    });
    // 本卡用例若注入了业务检查清单，标注来源（checklist 库 rel_dir）
    (report.checklist_refs || []).forEach((r) => {
      if (r) ov.appendChild(h("div", "t-clref mono", "☰ 业务清单：" + r));
    });
    card.appendChild(ov);
  }

  // 过滤器
  const filters = h("div", "t-filters");
  const tierChip = (key, label) => {
    const b = miniBtn(label, () => {
      tFilter.tier = key;
      filters.querySelectorAll(".mini-btn").forEach((x) => x.classList.remove("on"));
      b.classList.add("on");
      renderRows();
    }, `筛选：${label}`);
    if (key === "all") b.classList.add("on");
    return b;
  };
  filters.appendChild(tierChip("all", "全部"));
  filters.appendChild(tierChip("functional", "功能"));
  filters.appendChild(tierChip("performance", "性能"));
  filters.appendChild(tierChip("security", "安全"));
  const sel = document.createElement("select");
  sel.className = "mini-btn";
  sel.style.appearance = "auto";
  [["all", "优先级"], ["P0", "P0"], ["P1", "P1"], ["P2", "P2"], ["P3", "P3"]].forEach(([v, t]) => {
    const o = document.createElement("option"); o.value = v; o.textContent = t; sel.appendChild(o);
  });
  sel.onchange = () => { tFilter.prio = sel.value; renderRows(); };
  filters.appendChild(sel);
  const search = h("input", "t-search");
  search.placeholder = "搜索标题 / 步骤…";
  search.oninput = () => { tFilter.q = search.value.trim().toLowerCase(); renderRows(); };
  filters.appendChild(search);
  card.appendChild(filters);

  // 采纳工具条：逐条勾选采纳，采纳 = 评审通过（终审门禁弹出后可一键提交）
  const adoptBar = h("div", "t-adopt");
  const adoptCount = h("span", "t-adopt-count mono", "");
  const submitReviewBtn = h("button", "mini-btn adopt-submit", "✓ 提交评审");
  submitReviewBtn.id = "btnSubmitReview";
  submitReviewBtn.onclick = submitAdoptReview;
  const adoptAllBtn = miniBtn("全选/清空", () => {
    if (S.adoptSel.size >= cases.length) cases.forEach((c) => S.adoptSel.delete(c.case_id));
    else cases.forEach((c) => c.case_id && S.adoptSel.add(c.case_id));
    renderRows();
    refreshAdoptUI();
  }, "全选或清空采纳勾选");
  adoptBar.append(adoptCount, adoptAllBtn, submitReviewBtn);
  card.appendChild(adoptBar);

  // 表格
  const wrap = h("div", "t-wrap");
  const table = h("table", "t-table");
  table.appendChild(h("thead", null, "")).innerHTML =
    "<tr><th>采纳</th><th>标识</th><th>层级</th><th>优先级</th><th>类型</th><th>标题</th><th>所属模块</th><th>前置</th><th>步骤</th><th>预期</th><th>依据</th></tr>";
  const tbody = h("tbody");
  table.appendChild(tbody);
  wrap.appendChild(table);
  card.appendChild(wrap);
  // 横向滚动时给吸附的「采纳」列描分隔线，归位后去掉
  wrap.addEventListener("scroll", () => {
    wrap.classList.toggle("is-scrolled", wrap.scrollLeft > 0);
  }, { passive: true });

  const count = h("div", "card-note", "");
  card.appendChild(count);

  function pass(c) {
    if (tFilter.tier !== "all" && c.tier !== tFilter.tier) return false;
    if (tFilter.prio !== "all" && String(c.priority).toUpperCase() !== tFilter.prio) return false;
    if (tFilter.q) {
      const blob = [c.case_id, c.case_type, c.title, c.target, c.steps, c.expected, c.precondition].join(" ").toLowerCase();
      if (!blob.includes(tFilter.q)) return false;
    }
    return true;
  }
  function renderRows() {
    tbody.innerHTML = "";
    const shown = cases.filter(pass);
    if (!shown.length) {
      tbody.appendChild(h("tr", null, "")).appendChild(
        Object.assign(document.createElement("td"), { colSpan: 11, className: "t-empty", textContent: "没有匹配的测试场景" }));
    }
    shown.forEach((c) => {
      const tr = h("tr", "t-row");
      const tdAdopt = h("td");
      const adopt = h("input", "t-adopt-cb");
      adopt.type = "checkbox";
      adopt.title = "勾选采纳（= 评审通过）";
      adopt.dataset.cid = c.case_id || "";
      adopt.checked = S.adoptSel.has(c.case_id);
      adopt.onchange = () => {
        if (adopt.checked) S.adoptSel.add(c.case_id);
        else S.adoptSel.delete(c.case_id);
        refreshAdoptUI();
      };
      tdAdopt.appendChild(adopt);
      tr.appendChild(tdAdopt);
      const tdId = h("td", "mono");
      tdId.appendChild(document.createTextNode(c.case_id || "—"));
      if (c.origin === "manual") {
        tdId.appendChild(h("span", "manual-badge", "人工"));
        const del = h("button", "manual-del", "×");
        del.title = "删除此人工用例（其余编号保持不变）";
        del.onclick = () => deleteManualCase(c.case_id);
        tdId.appendChild(del);
      }
      tr.appendChild(tdId);
      const tdTier = h("td");
      tdTier.appendChild(h("span", `tier ${c.tier || ""}`, TIER_NAME[c.tier] || c.tier || "—"));
      tr.appendChild(tdTier);
      const tdP = h("td");
      tdP.appendChild(h("span", `prio ${String(c.priority).toUpperCase()}`, String(c.priority || "—").toUpperCase()));
      tr.appendChild(tdP);
      tr.appendChild(h("td", null, c.case_type || "—"));
      tr.appendChild(h("td", "t-title", c.title || "—"));
      [c.target, c.precondition, c.steps, c.expected, c.rationale].forEach((v) =>
        tr.appendChild(h("td", null, v || "—")));
      // 行点击 = 宽屏查看用例详情；勾选框/删除按钮自己消费点击，不冒泡触发行打开
      tr.onclick = (e) => {
        if (e.target.closest("input,button")) return;
        if (c.case_id) openCaseDetail(c.case_id);
      };
      tbody.appendChild(tr);
    });
    if (canAddCase) {
      // 表格底部 ghost 行：与卡片工具条的「＋ 添加用例」同款入口（仍走表单，不做自由行编辑）
      const trAdd = h("tr", "t-addrow");
      const tdAdd = h("td");
      tdAdd.colSpan = 11;
      const addBtn = h("button", "t-addrow-btn", "＋ 添加用例");
      addBtn.title = "按用例规范补录（表单填写或描述生成）";
      addBtn.onclick = openAddCaseModal;
      tdAdd.appendChild(addBtn);
      trAdd.appendChild(tdAdd);
      tbody.appendChild(trAdd);
    }
    count.textContent = `显示 ${shown.length} / ${cases.length} 条 · 通过 ${report.run?.passed ?? "—"} · 失败 ${report.run?.failed ?? "—"}`;
  }
  renderRows();
  refreshAdoptUI();

  // 导出
  actions.appendChild(miniBtn("↓ CSV", () => {
    const list = chooseExportCases(cases);
    if (list) exportTestCSV(list);
  }, "导出 CSV（Excel 可开）；勾选「仅导出已采纳用例」时只导采纳集"));
  actions.appendChild(miniBtn("↓ MD", () => {
    const list = chooseExportCases(cases);
    if (list) exportTestMD(list, report);
  }, "导出 Markdown（总-分结构）；勾选「仅导出已采纳用例」时只导采纳集"));
  actions.appendChild(miniBtn("⧉ 复制", () => {
    const list = chooseExportCases(cases);
    if (list) copyText(testToMD(list, report), "测试用例文档已复制");
  }));
  if (cases.length) {
    actions.appendChild(miniBtn("☰ 沉淀", () => openDistill(report), "勾选有效用例，AI 归纳为业务检查清单入库"));
  }

  // test_run 会把同一份报告再推一次（回填执行统计）：已有卡片就原地替换，不重复插卡
  if (S.testCardEl && S.testCardEl.isConnected) S.testCardEl.replaceWith(card);
  else feedAppend(card);
  S.testCardEl = card;
  renderExportBar();
  return card;
}

/* 采纳工具条状态：计数 + 提交按钮只在终审门禁待决时可点 */
function refreshAdoptUI() {
  const bar = document.querySelector(".t-adopt");
  if (!bar) return;
  const total = (S.report?.test_cases || []).filter((c) => c && c.case_id).length;
  bar.querySelector(".t-adopt-count").textContent = `已采纳 ${S.adoptSel.size} / ${total}`;
  const btn = bar.querySelector(".adopt-submit");
  const ready = S.gate === "human_review";
  btn.disabled = !ready || !S.adoptSel.size;
  btn.title = ready
    ? "勾选采纳的用例即视为评审通过，一键提交"
    : "终审门禁就绪后（测试执行完成）可提交";
}

/* 测试卡已渲染则按当前状态原地重画（S.report 缓存当前报告） */
function refreshTestCard() {
  if (S.report && S.testCardEl && S.testCardEl.isConnected) renderTestCard(S.report);
}

/* 提交采纳 = 终审自动通过：服务端校验正停在 human_review 门禁才接受 */
async function submitAdoptReview() {
  if (!S.tid || !S.report) return;
  const adopted = (S.report.test_cases || [])
    .map((c) => c.case_id).filter((id) => id && S.adoptSel.has(id));
  if (!adopted.length) { toast("请先勾选要采纳的用例", "采纳即评审通过；要整体退回请用终审门禁的「请修改」"); return; }
  if (S.gate !== "human_review") { toast("终审门禁尚未就绪", "等测试执行完成、人工验收卡弹出后即可一键提交"); return; }
  try {
    const resp = await api(`/api/sessions/${S.tid}/review/adopt`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ case_ids: adopted }),
    });
    $("gateModal").classList.add("hidden");
    $("gatePill").classList.add("hidden");
    S.gate = null;
    refreshAdoptUI();
    refreshTestCard();  // 评审结束：测试卡的「＋ 添加用例」入口随状态显隐
    const registered = Number(resp.case_library_registered || 0);
    addDivider(
      `评审通过 · 已采纳 ${resp.adopted.length} 条用例（已登记入用例库）`,
      "可继续沉淀为业务清单", true,
    );
    S.pendingDistill = resp.adopted || [];
    setRunning(true);
    attachEvents();
    toast("评审已通过", registered
      ? `采纳 ${resp.adopted.length} 条 · ${registered} 条已登记入用例库`
      : `采纳 ${resp.adopted.length} 条 · 用例库登记失败（可从会话重新沉淀）`, null,
      { label: "☰ 用例库", onClick: () => openLibraryDrawer("cases") });
  } catch (err) {
    toast("提交失败", err.message, "err");
  }
}

/* ── 评审期人工补录用例 ────────────────────────────────
   入口：测试卡工具条 / 表格底部 ghost 行（评审门禁待决或流程完成后）。
   三个渠道收敛到同一个表单：手填（结构化字段 = 用例规范约束）+
   「从描述生成」（AI 把自由文本提取回填表单）。提交时默认 AI 规范化
   （失败降级原文），服务端编号接续追加（TC-{max+1}）并标记 origin=manual。 */

const AC_FIELDS = [
  ["title", "标题 *", "input", "谁在什么条件下做什么、预期什么结果（一句话）"],
  ["target", "所属模块", "input", "例：订单支付"],
  ["precondition", "前置条件", "input", "账号 / 环境 / 数据状态"],
  ["steps", "步骤 *", "textarea", "1. …\n2. …\n3. …（祈使句分步描述）"],
  ["expected", "预期结果 *", "textarea", "可验收的预期结果"],
  ["data_requirement", "数据要求", "input", "测试数据（可空）"],
  ["rationale", "设计依据", "input", "验收:<准则> / 边界:<场景> / 功能:<功能点>"],
];

function openAddCaseModal() {
  if (!S.tid || !S.report) return;
  buildAddCaseForm(null);
  $("addCaseHint").textContent = "";
  $("addCaseModal").classList.remove("hidden");
}

function closeAddCaseModal() {
  $("addCaseModal").classList.add("hidden");
}

function buildAddCaseForm(prefill) {
  const body = $("addCaseBody");
  body.innerHTML = "";
  const form = h("div", "ac-form");
  // 场景描述：对话在评审期间不可用，补录用例的想法直接粘这里让 AI 提取
  const descSec = h("div", "ac-field ac-desc");
  descSec.appendChild(h("label", null, "场景描述（可选）"));
  const desc = h("textarea", "ac-input");
  desc.id = "acDesc";
  desc.rows = 2;
  desc.placeholder = "用自然语言描述一个测试场景，点下方「✦ 从描述生成」让 AI 提取成结构化字段…";
  descSec.appendChild(desc);
  form.appendChild(descSec);
  // 枚举行：层级 / 优先级 / 类型
  const row = h("div", "ac-row");
  const mkSel = (id, label, opts) => {
    const f = h("div", "ac-field");
    f.appendChild(h("label", null, label));
    const sel = document.createElement("select");
    sel.id = id;
    sel.className = "ac-input";
    opts.forEach(([v, t]) => {
      const o = document.createElement("option");
      o.value = v; o.textContent = t;
      sel.appendChild(o);
    });
    f.appendChild(sel);
    return f;
  };
  row.appendChild(mkSel("acTier", "层级", [["functional", "功能"], ["performance", "性能"], ["security", "安全"]]));
  row.appendChild(mkSel("acPrio", "优先级", CASE_PRIOS.map((p) => [p, p])));
  row.appendChild(mkSel("acType", "类型", CASE_TYPES.map((t) => [t, t])));
  form.appendChild(row);
  // 结构化字段（输入 / 过程 / 输出等 = 用例设计规范的表单化约束）
  AC_FIELDS.forEach(([key, label, kind, ph]) => {
    const f = h("div", "ac-field");
    f.appendChild(h("label", null, label));
    let el;
    if (kind === "textarea") { el = h("textarea", "ac-input"); el.rows = key === "steps" ? 3 : 2; }
    else el = h("input", "ac-input");
    el.id = "ac" + key[0].toUpperCase() + key.slice(1);
    el.placeholder = ph;
    f.appendChild(el);
    form.appendChild(f);
  });
  // AI 规范化开关（默认开）
  const norm = h("label", "ac-norm");
  const cb = h("input");
  cb.type = "checkbox";
  cb.id = "acNormalize";
  cb.checked = true;
  norm.appendChild(cb);
  norm.appendChild(document.createTextNode(" AI 规范化后追加（按用例规范整理措辞；AI 不可用时原文入库）"));
  form.appendChild(norm);
  body.appendChild(form);
  if (prefill) fillAddCaseForm(prefill);
}

function fillAddCaseForm(fields) {
  const set = (id, v) => {
    const el = $(id);
    if (el && v !== undefined && String(v ?? "") !== "") el.value = v;
  };
  set("acTier", fields.tier);
  set("acPrio", fields.priority);
  set("acType", fields.case_type);
  AC_FIELDS.forEach(([key]) => set("ac" + key[0].toUpperCase() + key.slice(1), fields[key]));
}

function collectAddCaseFields() {
  const val = (id) => ($(id) ? $(id).value.trim() : "");
  return {
    tier: val("acTier") || "functional",
    priority: val("acPrio") || "P1",
    case_type: val("acType") || "正向",
    title: val("acTitle"),
    target: val("acTarget"),
    precondition: val("acPrecondition"),
    steps: val("acSteps"),
    expected: val("acExpected"),
    data_requirement: val("acData_requirement"),
    rationale: val("acRationale"),
  };
}

/* 「✦ 从描述生成」：自由描述提取 / 草稿字段润色，结果回填表单，确认权在用户 */
async function genAddCase() {
  const desc = $("acDesc").value.trim();
  const fields = collectAddCaseFields();
  if (!desc && !fields.title && !fields.steps && !fields.expected) {
    $("addCaseHint").textContent = "请先填写场景描述，或至少填标题 / 步骤 / 预期之一";
    return;
  }
  const btn = $("btnAddCaseGen");
  btn.disabled = true;
  btn.textContent = "✦ 生成中…";
  $("addCaseHint").textContent = "";
  try {
    const resp = await api(`/api/sessions/${S.tid}/cases/normalize`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: desc, fields }),
    });
    if (resp.normalized) {
      fillAddCaseForm(resp.fields);
      $("addCaseHint").textContent = "已生成 / 整理，请确认后追加";
    } else {
      $("addCaseHint").textContent = resp.reason || "AI 暂不可用，可手填后直接追加";
    }
  } catch (err) {
    $("addCaseHint").textContent = "生成失败：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "✦ 从描述生成";
  }
}

async function submitAddCase() {
  const fields = collectAddCaseFields();
  for (const k of ["title", "steps", "expected"]) {
    if (!fields[k]) { $("addCaseHint").textContent = "必填：标题 / 步骤 / 预期结果"; return; }
  }
  const btn = $("btnAddCaseSubmit");
  btn.disabled = true;
  btn.textContent = "✓ 追加中…";
  $("addCaseHint").textContent = "";
  try {
    const resp = await api(`/api/sessions/${S.tid}/cases`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...fields, normalize: $("acNormalize").checked }),
    });
    closeAddCaseModal();
    if (resp.case && resp.case.case_id) S.adoptSel.add(resp.case.case_id);  // 主动补录视为认可，可取消
    renderTestCard(resp.report);  // 原地替换测试卡（新用例 + 「人工」标记）
    toast(resp.normalized ? "用例已追加（AI 规范化）" : "用例已追加（原文）",
      `${resp.case.case_id} 已加入用例表末尾并自动勾选采纳`);
  } catch (err) {
    $("addCaseHint").textContent = "追加失败：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "✓ 追加用例";
  }
}

async function importSessionCases(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file || !S.tid) return;
  const replace = confirm(
    `导入 ${file.name} 到当前测试场景？\n\n`
    + "确定 = 替换全部测试场景（文件外的旧用例将被删除）\n"
    + "取消 = 合并导入（按编号更新已有、新编号追加，保留其他用例）"
  );
  const fd = new FormData();
  fd.append("file", file);
  fd.append("replace", replace ? "true" : "false");
  try {
    const resp = await api(`/api/sessions/${S.tid}/cases/import`, { method: "POST", body: fd });
    if (Array.isArray(resp.adopted_cases)) S.adoptSel = new Set(resp.adopted_cases);
    renderTestCard(resp.report);
    toast("导入完成",
      `共 ${resp.imported} 条 · 新增 ${resp.added} · 更新 ${resp.updated}`
      + (resp.skipped ? ` · 跳过 ${resp.skipped}` : ""));
  } catch (err) {
    toast("导入失败", err.message, "err");
  }
}

async function deleteManualCase(caseId) {
  if (!S.tid) return;
  if (!confirm(`删除人工用例 ${caseId}？（其余编号保持不变）`)) return;
  try {
    const resp = await api(`/api/sessions/${S.tid}/cases/${encodeURIComponent(caseId)}`, { method: "DELETE" });
    S.adoptSel.delete(caseId);
    renderTestCard(resp.report);
    toast("已删除", `${caseId} 已移除（编号留空，不重排）`);
  } catch (err) {
    toast("删除失败", err.message, "err");
  }
}

/* 用例详情模态：行点击打开，宽屏阅读长文本字段；弹窗内可直接切换采纳 */
let detailCase = null;

function openCaseDetail(caseId) {
  if (!S.report) return;
  const raw = (S.report.test_cases || []).find((x) => x && x.case_id === caseId);
  if (!raw) return;
  const c = normCase(raw);
  detailCase = c;
  $("btnCaseDetailDelete").classList.remove("hidden");
  $("btnCaseDetailAdopt").classList.remove("hidden");
  $("caseDetailTitle").textContent = c.title || caseId;
  $("caseDetailSub").textContent = `${c.case_id}${c.origin === "manual" ? " · 人工补录" : ""}`;
  renderCaseDetailBody(c);
  syncCaseDetailAdopt();
  $("caseDetailHint").textContent = "";
  $("caseDetailModal").classList.remove("hidden");
}

/* 用例库行点击：只读详情（无会话上下文，不显示采纳/删除） */
function openLibraryCaseDetail(raw) {
  const c = normCase(raw);
  detailCase = null;
  $("btnCaseDetailDelete").classList.add("hidden");
  $("btnCaseDetailAdopt").classList.add("hidden");
  $("caseDetailTitle").textContent = c.title || c.case_id || "用例详情";
  $("caseDetailSub").textContent = `${c.case_id || "—"} · 来源 ${raw.thread_id || "—"}`
    + (c.origin === "manual" ? " · 人工" : "");
  renderCaseDetailBody(c);
  $("caseDetailHint").textContent = "";
  $("caseDetailModal").classList.remove("hidden");
}

function renderCaseDetailBody(c) {
  const body = $("caseDetailBody");
  body.innerHTML = "";
  const form = h("div", "cd-form");
  // meta 行：层级 / 优先级 / 类型 / 所属模块 / 前置条件
  const meta = h("div", "cd-meta");
  const metaItem = (label, node) => {
    const f = h("div", "cd-meta-item");
    f.appendChild(h("span", "cd-label", label));
    f.appendChild(node);
    return f;
  };
  meta.appendChild(metaItem("层级", h("span", `tier ${c.tier || ""}`, TIER_NAME[c.tier] || c.tier || "—")));
  meta.appendChild(metaItem("优先级", h("span", `prio ${String(c.priority).toUpperCase()}`, String(c.priority || "—").toUpperCase())));
  meta.appendChild(metaItem("类型", h("span", "cd-val", c.case_type || "—")));
  meta.appendChild(metaItem("所属模块", h("span", "cd-val", c.target || "—")));
  meta.appendChild(metaItem("前置条件", h("span", "cd-val", c.precondition || "—")));
  form.appendChild(meta);
  // 全文块：步骤 / 预期结果 /（数据要求）/ 设计依据，pre-wrap 完整换行不截断
  const sec = (label, text) => {
    const f = h("div", "cd-sec");
    f.appendChild(h("span", "cd-label", label));
    f.appendChild(h("div", "cd-text", text || "—"));
    return f;
  };
  form.appendChild(sec("步骤", c.steps));
  form.appendChild(sec("预期结果", c.expected));
  if (c.data_requirement) form.appendChild(sec("数据要求", c.data_requirement));
  form.appendChild(sec("设计依据", c.rationale));
  body.appendChild(form);
}

function closeCaseDetail() {
  $("caseDetailModal").classList.add("hidden");
  detailCase = null;
}

async function deleteCaseFromDetail() {
  if (!S.tid || !detailCase?.case_id) return;
  const id = detailCase.case_id;
  if (!confirm(`删除测试场景 ${id}？\n删除后将不再出现在导出、采纳与后续沉淀中（其余编号留空，不重排）。`)) return;
  try {
    const resp = await api(`/api/sessions/${S.tid}/cases/${encodeURIComponent(id)}`, { method: "DELETE" });
    S.adoptSel.delete(id);
    closeCaseDetail();
    if (resp.report) renderTestCard(resp.report);
    toast("已删除", `${id} 已移除`);
  } catch (err) {
    toast("删除失败", err.message, "err");
  }
}

function syncCaseDetailAdopt() {
  if (!detailCase) return;
  const on = S.adoptSel.has(detailCase.case_id);
  const btn = $("btnCaseDetailAdopt");
  btn.textContent = on ? "✓ 已采纳（点击取消）" : "✓ 采纳此用例";
  btn.classList.toggle("primary", !on);
  btn.classList.toggle("ghost", on);
  btn.disabled = !detailCase.case_id;
}

function toggleCaseDetailAdopt() {
  if (!detailCase || !detailCase.case_id) return;
  const id = detailCase.case_id;
  if (S.adoptSel.has(id)) S.adoptSel.delete(id);
  else S.adoptSel.add(id);
  // 同步表格行内勾选框（不整卡重画，避免重置表格滚动位置）
  const cb = S.testCardEl && S.testCardEl.querySelector(`.t-adopt-cb[data-cid="${CSS.escape(id)}"]`);
  if (cb) cb.checked = S.adoptSel.has(id);
  syncCaseDetailAdopt();
  refreshAdoptUI();
}

/* 沉淀建议卡：终审通过后服务端主动询问（AI 归纳 / 手写入库 / 暂不） */
function addDistillPrompt(adoptedIds) {
  if (S.distillPromptEl && S.distillPromptEl.isConnected) return;
  const card = h("div", "card dp-card");
  const head = h("div", "card-head");
  head.appendChild(h("span", "card-title", "ASSET · 沉淀建议"));
  card.appendChild(head);
  const bodyEl = h("div", "dp-body");
  const n = (adoptedIds || []).length;
  bodyEl.appendChild(h("div", null, n
    ? `本轮已采纳 ${n} 条用例。要把它们归纳为业务检查清单入库吗？入库后下次同类需求会自动路由参照。`
    : "评审已通过。可以把本轮用例归纳为业务检查清单入库，供日后同类需求参照；也支持手写清单。"));
  const actions = h("div", "dp-actions");
  actions.appendChild(miniBtn("✦ AI 归纳入库", () => { removeDistillPrompt(); openDistill(S.report, n ? adoptedIds : null); },
    n ? "预勾选已采纳的用例，AI 归纳后预览入库" : "AI 归纳全部用例后预览入库"));
  actions.appendChild(miniBtn("✍ 手写清单入库", () => { removeDistillPrompt(); openManualModal(); }, "按库规范手写，AI 规范化后入库"));
  actions.appendChild(miniBtn("⚙ 沉淀业务线路", () => { removeDistillPrompt(); openRunbookModal(); },
    "把本次真实执行走通的 setup/operation/teardown 归档为 runbook（预览确认后写入）"));
  actions.appendChild(miniBtn("暂不", async () => {
    removeDistillPrompt();
    try { await api(`/api/sessions/${S.tid}/distill/dismiss`, { method: "POST" }); } catch { /* 忽略：仅影响恢复后是否再提示 */ }
  }, "本会话不再提示"));
  bodyEl.appendChild(actions);
  card.appendChild(bodyEl);
  feedAppend(card);
  S.distillPromptEl = card;
}

function removeDistillPrompt() {
  if (S.distillPromptEl && S.distillPromptEl.isConnected) S.distillPromptEl.remove();
  S.distillPromptEl = null;
}

/* ── 沉淀业务线路（runbook）：验收后基于真实执行归纳，预览确认后写盘 ── */
async function openRunbookModal() {
  if (!S.tid) return;
  const td = await fetchChecklistTree();
  S.runbook = { preview: null, tree: td.tree, root: td.root, formEl: null, prevEl: null };
  const body = $("runbookBody");
  body.innerHTML = "";
  const form = h("div", "dl-form");
  form.appendChild(bizSectionEl(td.tree, td.root).bizSec);
  const prev = h("div");
  body.append(form, prev);
  S.runbook.formEl = form;
  S.runbook.prevEl = prev;
  runbookShowForm(true);
  $("runbookModal").classList.remove("hidden");
}

function closeRunbookModal() {
  $("runbookModal").classList.add("hidden");
  S.runbook = null;
}

function runbookShowForm(form) {
  const d = S.runbook;
  d.formEl.classList.toggle("hidden", !form);
  d.prevEl.classList.toggle("hidden", form);
  $("btnRunbookGen").classList.toggle("hidden", !form);
  $("btnRunbookBack").classList.toggle("hidden", form);
  $("btnRunbookCommit").classList.toggle("hidden", form || !d.preview);
  $("runbookHint").textContent = "";
}

async function genRunbook() {
  const d = S.runbook;
  const biz = collectBusiness(d.tree, d.formEl);
  if (biz.err) { $("runbookHint").textContent = biz.err; return; }
  const btn = $("btnRunbookGen");
  btn.disabled = true;
  btn.textContent = "✦ 归纳中…";
  try {
    const res = await api(`/api/sessions/${S.tid}/runbook/distill`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_dir: biz.business.rel_dir }),
    });
    d.preview = res.preview;
    const el = d.prevEl;
    el.innerHTML = "";
    el.appendChild(h("div", "dl-notes", `新步骤 ${res.preview.new_steps} 条、丢弃无证据 ${res.preview.dropped_steps} 条；`
      + `写入 ${res.preview.rel_dir}/${res.preview.filename}（新步骤均为未验证，可直接编辑注释修正）`));
    const ta = h("textarea", "dl-input mono");
    ta.rows = 18;
    ta.value = res.preview.runbook_md;
    ta.oninput = () => { d.preview.runbook_md = ta.value; };
    el.appendChild(ta);
    runbookShowForm(false);
  } catch (err) {
    $("runbookHint").textContent = "归纳失败：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "✦ 归纳预览";
  }
}

async function commitRunbook() {
  const d = S.runbook;
  if (!d?.preview) return;
  const btn = $("btnRunbookCommit");
  btn.disabled = true;
  try {
    await api(`/api/sessions/${S.tid}/runbook/commit`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rel_dir: d.preview.rel_dir,
        env_id: d.preview.env_id,
        runbook_md: d.preview.runbook_md,
      }),
    });
    toast("已写入业务线路", `${d.preview.rel_dir}/${d.preview.filename}（下次同类需求命中时参考）`, null);
    closeRunbookModal();
  } catch (err) {
    $("runbookHint").textContent = "写入失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

function testToCSV(cases, withThreadId = false) {
  const head = ["标识", "层级", "优先级", "类型", "标题", "所属模块", "前置条件", "步骤", "预期结果", "数据要求", "设计依据", "来源"];
  if (withThreadId) head.push("thread_id");
  const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const rows = cases.map((c) => {
    const vals = [c.case_id, TIER_NAME[c.tier] || c.tier, c.priority, c.case_type, c.title, c.target,
      c.precondition, c.steps, c.expected, c.data_requirement, c.rationale,
      c.origin === "manual" ? "人工" : "AI"];
    if (withThreadId) vals.push(c.thread_id || "");
    return vals.map(q).join(",");
  });
  return "\uFEFF" + [head.map(q).join(","), ...rows].join("\r\n");
}

/* 总-分结构 Markdown（方法论来自 doc-based/functional testcase-generator skills）：
   概述（INDEX：范围/统计/口径）→ 分模块用例清单 → 质量自检结论 */
function testToMD(cases, report) {
  report = report || {};
  const lines = ["# 测试用例文档", ""];

  // ── 总文档：概述 + 公共口径 ──
  lines.push("## 1. 概述（INDEX）", "");
  if (report.overview) lines.push(report.overview, "");
  const byTier = {};
  cases.forEach((c) => { const t = TIER_NAME[c.tier] || c.tier || "其他"; byTier[t] = (byTier[t] || 0) + 1; });
  const tierStat = Object.entries(byTier).map(([t, n]) => `${t} ${n}`).join(" · ");
  const p0 = cases.filter((c) => String(c.priority).toUpperCase() === "P0").length;
  lines.push(
    `- 用例总数：${cases.length}（${tierStat || "—"}；P0 ${p0} 条）`,
    "- 优先级口径：P0 核心路径与关键校验 · P1 边界与重要异常 · P2 次要异常与体验",
    "- 类型口径：正向 / 反向 / 边界值 / 等价类 / 状态流转 / 场景法 / 性能 / 安全",
    "",
  );

  // ── 分文档：按所属模块分组的用例清单 ──
  const groups = new Map();
  cases.forEach((c) => {
    const mod = c.target || "通用";
    if (!groups.has(mod)) groups.set(mod, []);
    groups.get(mod).push(c);
  });
  lines.push("## 2. 分模块用例", "");
  const cell = (v) => String(v ?? "").replace(/\|/g, "\\|").replace(/\n/g, " ");
  let gi = 0;
  groups.forEach((modCases, mod) => {
    gi += 1;
    lines.push(`### 2.${gi} ${mod}`, "",
      "| 标识 | 层级 | 优先级 | 类型 | 标题 | 前置 | 步骤 | 预期 | 依据 | 来源 |",
      "|---|---|---|---|---|---|---|---|---|---|");
    modCases.forEach((c) => lines.push(
      "| " + [c.case_id, TIER_NAME[c.tier] || c.tier, c.priority, c.case_type, c.title,
       c.precondition, c.steps, c.expected, c.rationale,
       c.origin === "manual" ? "人工" : "AI"].map(cell).join(" | ") + " |"));
    lines.push("");
  });

  // ── 质量自检 ──
  const checks = report.self_check || [];
  if (checks.length) {
    lines.push("## 3. 质量自检", "");
    checks.forEach((s) => lines.push(`- ${s}`));
    lines.push("");
  }
  return lines.join("\n");
}
function exportTestCSV(cases) { download(`casecraft-tests-${S.tid || "export"}.csv`, testToCSV(cases), "text/csv;charset=utf-8"); toast("已导出 CSV", `${cases.length} 条测试场景`); }
function exportTestMD(cases, report) { download(`casecraft-tests-${S.tid || "export"}.md`, testToMD(cases, report)); toast("已导出 Markdown", `${cases.length} 条测试场景`); }

function copyText(text, okMsg) {
  const done = () => toast("已复制", okMsg);
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  else fallbackCopy(text, done);
}
function fallbackCopy(text, done) {
  const ta = document.createElement("textarea");
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); done(); } catch { toast("复制失败", "请手动选择复制", "err"); }
  ta.remove();
}

/* 自动化测试脚本卡：按测试环境生成的 pytest 套件 + 平台运行器（远程环境可下载带走） */
function renderScriptsCard(p) {
  S.scripts = p || null;
  const card = h("div", "card scripts-card");
  const head = h("div", "card-head");
  head.appendChild(h("div", "card-title", "AUTOMATION · 自动化测试脚本"));
  card.appendChild(head);
  const body = h("div", "scripts-body");
  if (!p || !p.generated) {
    body.appendChild(h("p", "cl-hint", "未生成可自动执行的脚本：" + ((p && (p.reason || p.error)) || "未知原因")));
    card.appendChild(body);
    feedAppend(card);
    return;
  }
  const modeLabel = { local_pytest: "本机 pytest", script_run: "脚本运行", service_api: "服务接口", remote_exec: "远程（打包交付）" }[p.mode] || p.mode || "本机";
  body.appendChild(h("p", "cl-hint",
    `按「${modeLabel}」生成 ${(p.files || []).length} 个文件（pytest 套件 + 平台运行器）→ ${p.dir || ""}`));
  const list = h("div", "scripts-files");
  (p.files || []).forEach((f) => {
    const row = h("div", "scripts-file");
    row.appendChild(h("span", "mono", String(f.path || "").split("/").pop() || String(f.path || "")));
    row.appendChild(h("span", "scripts-kind", f.kind || ""));
    list.appendChild(row);
  });
  body.appendChild(list);
  if ((p.notes || []).length) body.appendChild(h("p", "cl-hint", "生成备注：" + p.notes.join("；")));
  const actions = h("div", "scripts-actions");
  if (S.tid) {
    actions.appendChild(miniBtn("↓ 下载脚本包", async () => {
      const resp = await fetch(`/api/sessions/${S.tid}/export?format=scripts`);
      if (!resp.ok) { toast("下载失败", (await resp.text()).slice(0, 120), "err"); return; }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = `casecraft-scripts-${S.tid}.zip`;
      a.click();
      URL.revokeObjectURL(url);
      toast("已下载脚本包", "含 pytest 套件、运行器与 README");
    }));
  }
  body.appendChild(actions);
  card.appendChild(body);
  feedAppend(card);
}

/* 全量导出条 */
function renderExportBar() {
  if (document.querySelector(".exportbar") || !S.tid) return;
  const { card } = cardShell("EXPORT · 导出交付物");
  const bar = h("div", "exportbar");
  bar.appendChild(h("span", "t", "人读交付文档（老板摘要 / 设计方案 / 测试用例 / 任务清单）+ 机器产物："));
  const onlyWrap = h("label", "ex-only");
  const onlyCb = h("input");
  onlyCb.type = "checkbox";
  onlyCb.checked = !!S.exportAdoptedOnly;
  onlyCb.onchange = () => { S.exportAdoptedOnly = onlyCb.checked; };
  onlyWrap.append(onlyCb, h("span", null, "仅导出已采纳用例"));
  bar.appendChild(onlyWrap);
  const docBtn = (format, label, filename, toastLabel, filterable = false) => miniBtn(label, async () => {
    const q = filterable ? exportAdoptQuery() : "";
    if (q === null) return;
    const resp = await fetch(`/api/sessions/${S.tid}/export?format=${format}${q}`);
    if (!resp.ok) { toast("导出失败", (await resp.text()).slice(0, 140), "err"); return; }
    download(filename, await resp.text(), "text/markdown;charset=utf-8");
    toast("已导出", toastLabel);
  }, `下载 ${filename}（Markdown，可编辑后回灌继续执行）`);
  bar.appendChild(docBtn("summary", "↓ 老板摘要", `SUMMARY-${S.tid}.md`, "老板摘要"));
  bar.appendChild(docBtn("spec", "↓ 设计方案", `SPEC-${S.tid}.md`, "设计方案"));
  bar.appendChild(docBtn("cases", "↓ 测试用例", `CASES-${S.tid}.md`, "测试用例", true));
  bar.appendChild(docBtn("tasks", "↓ 任务清单", `TASKS-${S.tid}.md`, "任务清单"));
  bar.appendChild(miniBtn("↓ 文档包", async () => {
    const resp = await fetch(`/api/sessions/${S.tid}/export?format=docs`);
    if (!resp.ok) { toast("导出失败", (await resp.text()).slice(0, 140), "err"); return; }
    download(`casecraft-docs-${S.tid}.zip`, await resp.blob(), "application/zip");
    toast("已导出", "交付文档包（含图示）");
  }, "zip：四份文档 + 图示目录"));
  bar.appendChild(miniBtn("↓ Markdown 汇总", async () => {
    const q = exportAdoptQuery();
    if (q === null) return;
    const resp = await fetch(`/api/sessions/${S.tid}/export?format=md${q}`);
    if (!resp.ok) { toast("导出失败", (await resp.text()).slice(0, 140), "err"); return; }
    download(`casecraft-${S.tid}.md`, await resp.text(), "text/markdown;charset=utf-8");
    toast("已导出", "Markdown 汇总");
  }));
  bar.appendChild(miniBtn("↓ JSON", async () => {
    const q = exportAdoptQuery();
    if (q === null) return;
    const resp = await fetch(`/api/sessions/${S.tid}/export?format=json${q}`);
    if (!resp.ok) { toast("导出失败", (await resp.text()).slice(0, 140), "err"); return; }
    download(`casecraft-${S.tid}.json`, JSON.stringify(await resp.json(), null, 2), "application/json");
    toast("已导出", "结构化 JSON");
  }));
  if (S.report) bar.appendChild(miniBtn("↓ 测试 CSV", () => {
    const list = chooseExportCases((S.report.test_cases || []).map(normCase));
    if (list) exportTestCSV(list);
  }));
  card.appendChild(bar);
  feedAppend(card);
}

/* ── 运行提交 + 事件订阅 ───────────────────────────────
   POST 提交立即返回；进度统一走 GET /events 订阅：
   服务端按游标(seq)回放缓冲 + 实时 tail，断线自动重连补齐，浏览器关闭后
   回来打开会话也能接上正在推进的流程（run 在服务端继续，与客户端无关）。 */

let evtAbort = null, sawEnd = false, evtBackoff = 350, evtGotAny = false;

function stopEvents() {
  if (evtAbort) { evtAbort.abort(); evtAbort = null; }
}

/* 提交一次推进（用户消息 / 门禁决策）。成功后立即挂事件流。 */
async function startRun(params) {
  if (!S.tid) return false;
  S.stopped = false; S.stopping = false; S.stopSeen = false;  // 新 run 启动即脱离终止态
  const isGate = params.op === "gate";
  let fields = null;
  if (params.fields) { try { fields = JSON.parse(params.fields); } catch { fields = null; } }
  const url = isGate ? `/api/sessions/${S.tid}/gates` : `/api/sessions/${S.tid}/messages`;
  const body = JSON.stringify(isGate
    ? {
        decision: params.decision,
        comment: params.comment || null,
        selected: params.selected ? params.selected.split(",").filter(Boolean) : null,
        fields,
        answers: params.answers || null,
      }
    : { text: params.text || "" });
  try {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    });
    if (resp.status === 409) {
      // 服务端该会话已有 run 在跑（如另一端提交/重启续跑）：直接接上实时进度
      toast("该会话正在推进中", "已接上正在进行的实时进度");
      setRunning(true);
      attachEvents();
      return false;
    }
    if (!resp.ok) {
      let detail = "";
      try { detail = (await resp.text()).slice(0, 140); } catch { /* 忽略 */ }
      toast(`提交失败（HTTP ${resp.status}）`, detail || "服务返回错误", "err");
      setRunning(false); updateComposer();
      return false;
    }
  } catch (err) {
    toast("连接中断", "与服务器的连接失败，请检查服务是否在运行", "err");
    setRunning(false); updateComposer();
    return false;
  }
  attachEvents();
  return true;
}

/* 订阅当前会话事件流；连接断开自动按游标重连续看，直到收到 stream_end。 */
function attachEvents() {
  stopEvents();
  sawEnd = false;
  const ctrl = new AbortController();
  evtAbort = ctrl;

  const deliverFrame = (frame) => {
    const line = frame.split("\n").find((l) => l.startsWith("data:"));
    if (!line) return;  // ": ping" 保活注释行
    let e; try { e = JSON.parse(line.slice(5).trim()); } catch { return; }
    if (e.type === "stream_meta") { S.serverRunning = !!e.running; return; }
    if (typeof e.seq === "number") S.lastSeq = Math.max(S.lastSeq, e.seq);
    evtGotAny = true;
    if (e.type === "stream_end") { sawEnd = true; stopEvents(); onStreamEnd(e); return; }
    onEvent(e);
  };

  (async () => {
    while (!ctrl.signal.aborted) {
      evtGotAny = false;
      try {
        const resp = await fetch(`/api/sessions/${S.tid}/events?after=${S.lastSeq}`, { signal: ctrl.signal });
        if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
        evtBackoff = 350;
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const frame = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            if (frame.trim()) deliverFrame(frame);
          }
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;  // 主动 detach（换会话/收尾）
      }
      if (sawEnd || ctrl.signal.aborted) return;
      if (!evtGotAny && S.serverRunning === false) {
        // 服务端无进行中的 run，回放也已完整：不再空转重连
        setRunning(false); updateComposer();
        return;
      }
      // 断线：指数退避重连，服务端按游标补发丢失事件
      await new Promise((r) => setTimeout(r, evtBackoff));
      evtBackoff = Math.min(8000, evtBackoff * 2);
    }
  })();
}

function setRunning(on) {
  S.running = on;
  $("flowbar").hidden = !on || S.view === "workbench";
  if (S.view === "task") renderTaskHeader();
  if (on) {
    S.startedAt = Date.now(); S.lastNodeAt = Date.now();
    clearInterval(S.timer);
    S.timer = setInterval(() => {
      $("composerTimer").textContent = fmtDur(Date.now() - S.startedAt);
    }, 200);
  } else {
    clearInterval(S.timer);
    $("composerTimer").textContent = "";
  }
  updateComposer();
}

function onEvent(e) {
  if (e.type !== "messages") flushPendingLive();
  switch (e.type) {
    case "stage": {
      const prev = S.stage;
      S.stage = e.stage;
      if (e.stage !== prev && e.stage !== "done") {
        setStep(stepIdxForStage(e.stage), true);
        addDivider(`进入 ${stageName(e.stage)}`, null, true);
      }
      if (e.stage === "done" && !S.gate) setStep(6, true);
      updateComposer();
      break;
    }
    case "node_done": {
      const now = Date.now();
      const dur = fmtDur(now - S.lastNodeAt);
      S.lastNodeAt = now;
      liveFinalize(e.node);
      if (e.node !== "compress_messages") {
        const d = addDivider(`${e.label} ✓`, dur);
        d.dataset.node = e.node;
        attachRevertBtn(d);
      }
      break;
    }
    case "token":
      if (e.content) liveAppend(e.node || "ai", e.label, e.content);
      break;
    case "messages":
      liveClearAll();
      pendingLive = null; // canonical 内容已到，丢弃 token 暂存避免重复
      (e.messages || []).forEach((m) => {
        const c = String(m.content || "").trim();
        if (!c) return;
        if (m.id) {
          if (S.msgIds.has(m.id)) return;  // 截断时整批重发保留消息：按 id 去重
          S.msgIds.add(m.id);
        }
        if (m.type === "human") addUserMsg(c, m.id);
        else addAiMsg(c, null, m.id);
      });
      break;
    case "question":
      addAsk(e.missing || e.questions || []);
      break;
    case "provider":
      // Agent 会话切换 / 使用可见化：哪个执行体在干活一目了然
      if (e.status === "skip") {
        addSysLine(`↯ Agent ${e.provider} ${e.ctx || ""}失败（${e.code}）`, "warn");
      } else if (e.status === "disabled") {
        addSysLine(`⛔ Agent ${e.provider} 鉴权失败（${String(e.reason || "").slice(0, 60)}）；重新登录 Agent 后恢复`, "warn");
      } else {
        addSysLine(`✓ 本阶段由 ${e.provider} · ${e.model} 完成`, "ok");
      }
      break;
    case "mode_choice":
      addModeChoice();
      break;
    case "notice":
      // 非对话通知（载入回执/跳过清单/跨系统提示）：UI 渠道渲染，不进对话气泡
      addNotice(e.notice);
      break;
    case "artifact":
      liveClearAll();
      renderArtifact(e.kind, e.payload);
      break;
    case "gate":
      liveClearAll();
      openGate(e.gate, e.payload);
      break;
    case "stopped":
      // 用户终止落地：定性留给 stream_end（可能实为门禁挂起的竞争态）
      S.stopSeen = true;
      break;
    case "error": {
      const c = classifyError(e.error);
      if (c.info) addDivider("评审驳回 · 自动回退", null, true);
      else { addError(e.error); toast(c.title, c.adv || e.error.slice(0, 120), "err"); }
      break;
    }
  }
}

function renderArtifact(kind, payload) {
  if (kind === "logic_graph") renderGraphCard(payload);
  else if (kind === "code_context") renderContextCard(Array.isArray(payload) ? payload : []);
  else if (kind === "code_changes") renderChangesCard(Array.isArray(payload) ? payload : []);
  else if (kind === "test_report") renderTestCard(payload);
  else if (kind === "test_scripts") renderScriptsCard(payload);
  else if (kind === "env") renderEnvCard(payload);
}

function onStreamEnd(e) {
  sawEnd = true;
  setRunning(false);
  liveClearAll();
  flushPendingLive();
  refreshSessions();
  loadHistory();  // 刷新回退锚点（本轮新落盘的步骤变为可回退点）
  const userStopped = S.stopSeen && !S.gate && S.stage !== "done";
  S.stopSeen = false;
  S.stopping = false;
  if (S.gate) {
    const gateStage = S.gate === "requirement_review" ? "requirement_review" : "review";
    setStep(stepIdxForStage(gateStage), false);
    updateComposer();
  } else if (userStopped) {
    S.stopped = true;
    setStep(stepIdxForStage(S.stage), false);
    addDivider("⏹ 流程已终止", `停在 ${stageName(S.stage)} · 点输入框「⏵」从断点继续`);
    toast("流程已终止", "进度已保留在断点：可从断点继续，或用「从此重来」换方向");
    updateComposer();
  } else if (S.stage === "done") {
    setStep(6, false);
    addDivider("全流程完成 ✦", "产物可导出");
    toast("全流程完成",
      S.noCode ? "逻辑图与端到端测试用例已就绪，可在导出条打包带走。" : "逻辑图、代码与测试场景已就绪，可在导出条打包带走。");
    updateComposer();
  } else {
    updateComposer();
  }
  // 交付文档抽屉打开时，阶段收尾后刷新当前文档（人改过的磁盘内容仍优先）
  if (!$("docDrawer").classList.contains("hidden")) loadDocs(S.docTab);
  // 终审通过后服务端主动询问沉淀（采纳提交与门禁通过两条路径都汇到这里）
  if (S.pendingDistill !== null) {
    const adopted = S.pendingDistill;
    S.pendingDistill = null;
    if (S.stage === "done" && S.testCardEl && S.testCardEl.isConnected) addDistillPrompt(adopted);
  }
}

/* ── 门禁 ────────────────────────────────────────────── */

const GATE_META = {
  requirement_review: { tag: "GATE 1/2 · 需求确认", title: "需求确认：这些字段准确吗？" },
  human_review: { tag: "GATE 2/2 · 人工验收", title: "人工验收：产物达到验收标准了吗？" },
};

/* 门禁弹窗里的「改上游重来」直达按钮（需求确认门禁自带字段编辑，无需回退入口）。 */
const GATE_REEDIT = {
  human_review: { target: "requirement_review", label: "⟲ 改需求重跑",
    title: "需求有变？回到需求确认的时点就地改需求，重跑制图到测试全链路（当前产物作废）" },
};

/* 从门禁弹窗发起回退：门禁收起到悬浮签（取消回退时仍可回到决策），
   回退提交成功后 openSession 会按新分支重建、一并清掉门禁态。 */
function gateReedit() {
  const t = GATE_REEDIT[S.gate];
  if (!t) return;
  const anchor = anchorForNode(t.target);
  if (!anchor) {
    toast("该步骤暂无可回退的存档", "流程还没执行到这一步，或存档尚未生成", "err");
    return;
  }
  closeGateToPeek();
  openRevertModal(anchor);
}

const GRAPH_TYPE_ICONS = { flowchart: "⎯>", sequence: "⇄", state: "◉", er: "▤", journey: "☺" };
const GRAPH_TYPE_LABELS = { flowchart: "流程图", sequence: "时序图", state: "状态图", er: "ER 图", journey: "用户旅程图" };

function gateSubText(gate) {
  if (gate === "requirement_review") {
    return "AI 从描述中提炼的字段已标出 · 可直接修改后确认 · 确认后才会进入制图；驳回则先补充需求";
  }
  return S.noCode
    ? "REJECT 将回传意见并重新设计测试用例"
    : "REJECT 将回传意见并回到代码生成";
}

function openGate(gate, payload) {
  S.gate = gate;
  S.gatePayload = payload || {};
  if (S.gatePayload.mode) S.noCode = S.gatePayload.mode === "no_code";
  const meta = GATE_META[gate] || { tag: "GATE", title: "确认" };
  $("gateTag").textContent = meta.tag;
  $("gateTitle").textContent = meta.title;
  $("gateSub").textContent = gateSubText(gate);
  $("gateComment").value = "";
  $("gateCommentWrap").classList.add("hidden");
  $("btnGateSubmit").classList.add("hidden");
  $("btnGatePeek").classList.add("hidden");
  // 「改上游重来」直达按钮：需求确认门禁自带字段编辑不提供，其余门禁按表配置
  const reedit = GATE_REEDIT[gate];
  $("btnGateReedit").textContent = reedit ? reedit.label : "";
  $("btnGateReedit").title = reedit ? reedit.title : "";
  $("btnGateReedit").classList.toggle("hidden", !reedit);

  const body = $("gateBody");
  body.innerHTML = "";
  if (gate === "requirement_review") {
    // 需求确认门禁：字段可编辑，「确认需求」进制图 /「驳回」退回补充需求
    $("btnApprove").textContent = "确认需求";
    $("btnReject").textContent = "请先补充需求";
    $("btnReject").classList.remove("hidden");
    $("btnApprove").classList.remove("hidden");
    S.rrEdits = {};
    body.appendChild(gateRequirementBody(S.gatePayload));
  } else {
    $("btnReject").textContent = "请修改";
    $("btnApprove").textContent = "通过";
    $("btnReject").classList.remove("hidden");
    $("btnApprove").classList.remove("hidden");
    $("btnGatePeek").classList.remove("hidden");
    body.appendChild(gateReviewBody(S.gatePayload));
    if (gate === "human_review") {
      body.appendChild(h("p", "cl-hint",
        "提示：「通过」= 采纳测试卡勾选的用例并登记入用例库（未勾选会先确认，直接通过则不采纳）；"
        + "也可在测试卡点「✓ 提交评审」，效果相同。"));
    }
  }

  $("gateModal").classList.remove("hidden");
  $("gatePill").classList.add("hidden");
  setStep(stepIdxForStage(gate), false);
  // 终审门禁就绪：测试卡按当前状态重画，显出「＋ 添加用例」补录入口
  if (gate === "human_review") refreshTestCard();
  refreshAdoptUI();
  updateComposer();
  if (S.view === "task") renderTaskHeader();
}

/* 需求确认卡（制图前门禁）：逐字段可编辑，AI 推断字段高亮；只回传被改动的字段 */
function gateRequirementBody(p) {
  const wrap = h("div", "rr-wrap");
  if ((p.fields || []).some((f) => f.source === "mock"))
    wrap.appendChild(h("div", "warn",
      "LLM 调用失败，以下字段来自 Mock 演示兜底（与你的需求无关），请勿直接确认；修复 Agent 配置后重新发送需求。"));
  const list = h("div", "rr-list");
  (p.fields || []).forEach((f) => {
    const row = h("div", "rr-row" + (f.inferred ? " inferred" : ""));
    const head = h("div", "rr-head");
    head.appendChild(h("span", "rr-label", f.label || f.key));
    if (f.inferred)
      head.appendChild(h("span", "rr-badge",
        f.source === "doc" ? "文档抽取" : f.source === "mock" ? "Mock 演示数据" : "AI 推断"));
    head.appendChild(h("span", "rr-key mono", f.key));
    row.appendChild(head);
    row.appendChild(rrControl(f));
    list.appendChild(row);
  });
  wrap.appendChild(list);
  wrap.appendChild(h("p", "rr-hint",
    "标「AI 推断 / 文档抽取」的是模型提炼的内容（非原文照抄），请重点核对；"
    + "修改任一字段后点「确认需求」，只有改动的字段会回传并覆盖。"));
  return wrap;
}

/* 字段控件：text 多行 / str 单行 / list 每行一项 / bool 勾选 */
function rrControl(f) {
  const kind = f.kind || "str";
  const norm = () => {
    if (kind === "bool") return f.value === true;
    if (kind === "list") return Array.isArray(f.value) ? f.value : [];
    return f.value == null ? "" : String(f.value);
  };
  const push = (v) => {
    if (JSON.stringify(v) === JSON.stringify(norm())) delete S.rrEdits[f.key];
    else S.rrEdits[f.key] = v;
  };
  if (kind === "bool") {
    const cb = h("input", "rr-bool");
    cb.type = "checkbox";
    cb.checked = norm();
    cb.onchange = () => push(cb.checked);
    return cb;
  }
  if (kind === "list") {
    const ta = h("textarea", "rr-input");
    ta.rows = Math.min(6, Math.max(2, norm().length || 2));
    ta.value = norm().join("\n");
    ta.placeholder = "每行一项";
    ta.oninput = () => push(ta.value.split("\n").map((s) => s.trim()).filter(Boolean));
    return ta;
  }
  if (kind === "text") {
    const ta = h("textarea", "rr-input");
    ta.rows = 3;
    ta.value = norm();
    ta.oninput = () => push(ta.value);
    return ta;
  }
  const inp = h("input", "rr-input");
  inp.type = "text";
  inp.value = norm();
  inp.oninput = () => push(inp.value);
  return inp;
}

/* TC-CHECKLIST 浏览抽屉（右侧向左展开）：标题导航 + 关键词检索，点标题进详情阅读模态。
   数据源为非会话接口 /api/library，每次打开重取（沉淀/入库后即是新内容）；
   库根可切换——项目根模式读 <root>/.checklist，库根模式直接指定，都不填 = 全局默认。
   不要求会话存在；会话的 project_root 只作首次预填，不覆盖用户显式输入的库根。 */
/* 资产 / 环境页与右侧抽屉共用同一套数据与渲染逻辑：按当前视图决定落点容器 */
function libBodyEl() {
  if (S.view === "assets") return $("assetBody");
  if (S.view === "env") return $("envBody");
  return $("libDrawerBody");
}
function libRootTextEl() {
  if (S.view === "assets") return $("assetRoot");
  if (S.view === "env") return $("envRoot");
  return $("libDrawerRoot");
}
function libModeEl() {
  return S.view === "assets" ? $("assetMode") : $("libDrawerMode");
}
function libRootInputEl() {
  return S.view === "assets" ? $("assetRootInput") : $("libDrawerRootInput");
}

function showLibDrawer() {
  closeDocDrawer();
  if (S.view !== "assets") $("assetBody").innerHTML = "";
  if (S.view !== "env") $("envBody").innerHTML = "";
  $("libScrim").classList.remove("hidden");
  $("libDrawer").classList.remove("hidden");
  S.lib.search = "";
  $("libDrawerSearch").value = "";
  const body = $("libDrawerBody");
  body.innerHTML = "";
  body.appendChild(h("div", "cl-empty", "加载中…"));
  return body;
}

async function openAssetsPage(tab = "checklist", rel = "") {
  const wanted = typeof tab === "string" ? tab : "checklist";
  const wantedRel = typeof rel === "string" ? rel : "";
  leaveTaskSurface();
  $("libDrawerBody").innerHTML = "";
  $("envBody").innerHTML = "";
  setView("assets");
  S.lib.search = "";
  $("assetSearch").value = "";
  setLibTab(wanted);
  const modeEl = libModeEl();
  const rootInput = libRootInputEl();
  if (!rootInput.value.trim()) {
    const sessionRoot = String((S.req || {}).project_root || "").trim();
    modeEl.value = sessionRoot ? "project_root"
      : (localStorage.getItem("df-lib-mode") || "project_root");
    rootInput.value = sessionRoot || (localStorage.getItem("df-lib-root") || "");
  }
  loadLibDrawerRoots();
  if (S.lib.tab === "cases") await loadCaseLibrary();
  else {
    await loadLibraryDrawer();
    if (wantedRel) flashLibRow(wantedRel);
  }
}

async function openEnvPage() {
  leaveTaskSurface();
  $("libDrawerBody").innerHTML = "";
  $("assetBody").innerHTML = "";
  setView("env");
  setLibTab("environment");
  ENV_LIB.tab = "environment";
  await loadEnvManager();
}

/* ── 需求记事本（业务线 / 时间线 / 可选拷问与方案）──────────────── */

async function openNotebookPage(lineId, entryId) {
  // onclick 直绑时首个参数是事件，只认字符串
  const lid = typeof lineId === "string" ? lineId : "";
  const eid = typeof entryId === "string" ? entryId : "";
  leaveTaskSurface();
  setView("notebook");
  NB.entryId = null; NB.detail = null; NB.newEntryOpen = false;
  closeNbLineForm();
  if (lid) NB.lineId = lid;
  await loadNotebooks();
  if (lid && eid && NB.lineId === lid) await openNotebookEntry(eid);
}

async function loadNotebooks() {
  const main = $("nbMain");
  if (!main) return;
  try {
    const data = await api("/api/notebooks");
    NB.lines = data.lines || [];
    NB.root = data.root || "";
  } catch (err) {
    main.innerHTML = "";
    main.appendChild(h("div", "nb-empty", "加载失败：" + err.message));
    return;
  }
  if (!NB.lines.some((l) => l.id === NB.lineId)) NB.lineId = NB.lines.length ? NB.lines[0].id : "";
  renderNotebookPage();
  renderNotebookOptions(NB.lines);
}

async function refreshNotebooksData() {
  try {
    const data = await api("/api/notebooks");
    NB.lines = data.lines || [];
    NB.root = data.root || "";
    renderNotebookOptions(NB.lines);
  } catch { /* 静默：下次刷新恢复 */ }
}

function currentNbLine() {
  return NB.lines.find((l) => l.id === NB.lineId) || null;
}

function renderNotebookPage() {
  if (!$("nbMain") || !$("nbLineList")) return;
  renderNbLineList();
  if (NB.entryId && NB.detail) renderNbEntry();
  else renderNbTimeline();
}

function renderNbLineList() {
  const box = $("nbLineList");
  if (!box) return;
  box.innerHTML = "";
  if (!NB.lines.length) {
    box.appendChild(h("div", "nb-line-meta", "还没有业务线"));
    return;
  }
  NB.lines.forEach((line) => {
    const btn = h("button", "nb-line-item" + (line.id === NB.lineId ? " active" : ""));
    btn.type = "button";
    btn.appendChild(h("span", "nb-line-name", line.name || line.id));
    btn.appendChild(h("span", "nb-line-meta", `${(line.entries || []).length} 条需求${line.description ? " · " + line.description : ""}`));
    btn.onclick = () => {
      NB.lineId = line.id;
      NB.entryId = null; NB.detail = null; NB.newEntryOpen = false;
      renderNotebookPage();
    };
    box.appendChild(btn);
  });
}

function openNbLineForm(draft) {
  NB.lineDraft = draft;
  if ($("nbLineModalTitle")) $("nbLineModalTitle").textContent = draft.id ? "编辑业务线" : "新建业务线";
  $("nbLineModal").classList.remove("hidden");
  renderNbLineForm();
}

function closeNbLineForm() {
  NB.lineDraft = null;
  if ($("nbLineModal")) $("nbLineModal").classList.add("hidden");
  if ($("nbLineForm")) $("nbLineForm").innerHTML = "";
}

function renderNbLineForm() {
  const box = $("nbLineForm");
  if (!box) return;
  box.innerHTML = "";
  const d = NB.lineDraft;
  if (!d) return;
  const field = (labelText, el, hint) => {
    const wrap = h("div", "nb-line-field");
    wrap.appendChild(h("label", null, labelText + (hint ? ` · ${hint}` : "")));
    wrap.appendChild(el);
    return wrap;
  };
  const nameIn = Object.assign(h("input", "dl-input"), { placeholder: "如：支付业务线", value: d.name || "" });
  nameIn.oninput = () => { d.name = nameIn.value; };
  const descIn = Object.assign(h("input", "dl-input"), { placeholder: "一句话说明（可选）", value: d.description || "" });
  descIn.oninput = () => { d.description = descIn.value; };
  const bodyTa = Object.assign(h("textarea", "dl-input"), {
    rows: 12, placeholder: "业务背景 / 长期约束（可选）：自然语言或 Markdown 均可，会显示在时间线上方作为该业务线的背景",
    value: d.body || "",
  });
  bodyTa.oninput = () => { d.body = bodyTa.value; };
  box.append(
    field("业务线名称（必填）", nameIn),
    field("一句话说明（可选）", descIn),
    field("背景与长期约束（可选）", bodyTa, "自然语言或 Markdown 均可"),
  );
  nameIn.focus();
}

async function nbSaveLineDraft() {
  const d = NB.lineDraft;
  if (!d) return;
  if (!d.name.trim()) { toast("请填写业务线名称", ""); return; }
  const btn = $("btnNbLineSave");
  if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
  try {
    const payload = { name: d.name.trim(), description: d.description.trim(), body: d.body };
    const r = d.id
      ? await api(`/api/notebooks/lines/${encodeURIComponent(d.id)}`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        })
      : await api("/api/notebooks/lines", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
    closeNbLineForm();
    NB.lineId = r.line.id;
    NB.entryId = null; NB.detail = null;
    toast("业务线已保存", r.line.name || r.line.id);
    await loadNotebooks();
  } catch (err) { toast("保存失败", err.message, "err"); }
  finally {
    if (btn) { btn.disabled = false; btn.textContent = "保存业务线"; }
  }
}

function renderNbTimeline() {
  const main = $("nbMain");
  main.innerHTML = "";
  const line = currentNbLine();
  if (!line) {
    main.appendChild(h("div", "nb-empty", "还没有业务线。点击左侧「＋ 新建」创建一条业务线，开始记录需求时间线。"));
    return;
  }
  const head = h("div", "nb-head");
  head.appendChild(h("h3", null, line.name || line.id));
  head.appendChild(h("span", "spacer"));
  head.appendChild(miniBtn("编辑", async () => {
    try {
      const r = await api(`/api/notebooks/lines/${encodeURIComponent(line.id)}`);
      openNbLineForm({
        id: r.line.id, name: r.line.name || "", description: r.line.description || "", body: r.line.body || "",
      });
    } catch (err) { toast("读取失败", err.message, "err"); }
  }, "编辑业务线信息与背景"));
  head.appendChild(miniBtn("删除", async () => {
    if (!confirm(`删除业务线「${line.name || line.id}」及其全部需求条目？`)) return;
    try {
      await api(`/api/notebooks/lines/${encodeURIComponent(line.id)}`, { method: "DELETE" });
      toast("已删除业务线", line.name || line.id);
      NB.lineId = ""; NB.entryId = null; NB.detail = null; NB.newEntryOpen = false;
      await loadNotebooks();
    } catch (err) { toast("删除失败", err.message, "err"); }
  }));
  main.appendChild(head);
  if (line.description) main.appendChild(h("p", "nb-desc", line.description));
  if ((line.body || "").trim()) {
    const bg = h("div", "nb-background");
    bg.appendChild(mdBlock(line.body));
    main.appendChild(bg);
  }
  const actions = h("div", "nb-actions");
  actions.appendChild(miniBtn(NB.newEntryOpen ? "取消新建" : "＋ 新建需求条目", () => {
    NB.newEntryOpen = !NB.newEntryOpen; renderNbTimeline();
  }));
  actions.appendChild(h("span", "nb-hint", "时间线条目 = 一次需求提出 / 变更；点击条目进入笔记、可选拷问与方案"));
  main.appendChild(actions);
  if (NB.newEntryOpen) renderNbNewEntryForm(main);
  const entries = line.entries || [];
  if (!entries.length) {
    main.appendChild(h("div", "nb-empty", "这条业务线还没有需求条目。"));
    return;
  }
  const tl = h("div", "nb-timeline");
  entries.forEach((e) => {
    const item = h("button", "nb-tl-item");
    item.type = "button";
    const top = h("div", "nb-tl-top");
    top.appendChild(h("span", "nb-tl-title", e.title || e.id));
    top.appendChild(h("span", "nb-badge", NB_CHANGE_TYPES[e.change_type] || e.change_type || "新增"));
    if (e.has_plan) top.appendChild(h("span", "nb-badge", "方案"));
    item.appendChild(top);
    const meta = h("div", "nb-tl-meta");
    meta.appendChild(h("span", "mono", fmtShortTime(e.created_at) || e.created_at || ""));
    if (e.sessions && e.sessions.length) meta.appendChild(h("span", null, `已关联会话 ${e.sessions.length}`));
    if (e.preview) meta.appendChild(h("span", "nb-preview", e.preview));
    item.appendChild(meta);
    item.onclick = () => openNotebookEntry(e.id);
    tl.appendChild(item);
  });
  main.appendChild(tl);
}

/* 编辑器内链助手：输入 / 弹出需求条目选择菜单，选中插入 [标题](notebook:<line>/<entry>) */
function nbLinkCandidates(query, excludeRef) {
  const q = String(query || "").toLowerCase();
  const out = [];
  (NB.lines || []).forEach((line) => {
    (line.entries || []).forEach((e) => {
      const ref = `${line.id}/${e.id}`;
      if (ref === excludeRef) return;
      const hay = `${e.title || ""} ${line.name || ""} ${ref}`.toLowerCase();
      if (q && !hay.includes(q)) return;
      out.push({
        ref, lineId: line.id, lineName: line.name || line.id,
        entryId: e.id, title: e.title || e.id,
        sameLine: line.id === NB.lineId, createdAt: e.created_at || "",
      });
    });
  });
  out.sort((a, b) => (Number(b.sameLine) - Number(a.sameLine)) || String(b.createdAt).localeCompare(String(a.createdAt)));
  return out.slice(0, 8);
}

function attachNbSlash(ta, excludeRef) {
  const wrap = h("div", "nb-slash-wrap");
  const menu = h("div", "nb-slash-menu hidden");
  wrap.append(ta, menu);
  let state = { open: false, start: -1, items: [], active: 0 };
  const close = () => { state.open = false; menu.classList.add("hidden"); };
  const render = () => {
    menu.innerHTML = "";
    if (!state.items.length) menu.appendChild(h("div", "nb-slash-empty", "没有匹配的需求条目"));
    state.items.forEach((item, idx) => {
      const row = h("button", "nb-slash-item" + (idx === state.active ? " active" : ""));
      row.type = "button";
      row.appendChild(h("span", "nb-slash-title", item.title));
      row.appendChild(h("span", "nb-slash-meta", `${item.lineName}${item.sameLine ? " · 本业务线" : ""}${item.createdAt ? " · " + (fmtShortTime(item.createdAt) || item.createdAt) : ""}`));
      row.addEventListener("mousedown", (ev) => { ev.preventDefault(); choose(item); });
      menu.appendChild(row);
    });
    menu.classList.remove("hidden");
    const act = menu.querySelector(".nb-slash-item.active");
    if (act && act.scrollIntoView) act.scrollIntoView({ block: "nearest" });
  };
  const choose = (item) => {
    const caret = ta.selectionStart ?? ta.value.length;
    const before = ta.value.slice(0, state.start);
    const after = ta.value.slice(caret);
    const label = String(item.title || item.ref).replace(/[\]\r\n]+/g, " ").trim() || item.ref;
    const insert = `[${label}](notebook:${item.ref})`;
    ta.value = before + insert + after;
    const pos = before.length + insert.length;
    ta.focus();
    ta.setSelectionRange(pos, pos);
    close();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const update = () => {
    const caret = ta.selectionStart ?? 0;
    const before = ta.value.slice(0, caret);
    const m = before.match(/(?:^|\s)\/([^\s\n]*)$/);
    if (!m) { close(); return; }
    const query = m[1];
    state = { open: true, start: caret - query.length - 1, items: nbLinkCandidates(query, excludeRef), active: 0 };
    render();
  };
  ta.addEventListener("input", update);
  ta.addEventListener("click", update);
  ta.addEventListener("keydown", (ev) => {
    if (!state.open) return;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (!state.items.length) return;
      const delta = ev.key === "ArrowDown" ? 1 : -1;
      state.active = (state.active + delta + state.items.length) % state.items.length;
      render();
    } else if (ev.key === "Enter" || ev.key === "Tab") {
      if (state.items.length) { ev.preventDefault(); choose(state.items[state.active]); }
    } else if (ev.key === "Escape") {
      ev.preventDefault(); close();
    }
  });
  ta.addEventListener("blur", () => setTimeout(close, 120));
  return wrap;
}

function renderNbLinks() {
  const box = $("nbLinksBox");
  if (!box) return;
  box.innerHTML = "";
  const e = NB.detail || {};
  const links = e.links || [], backs = e.backlinks || [];
  if (!links.length && !backs.length) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  const group = (label, items, back) => {
    const row = h("div", "nb-links-row");
    row.appendChild(h("span", "nb-links-label", label));
    items.forEach((it) => {
      const name = (back ? it.title : (it.exists ? it.target_title : it.title)) || it.ref;
      const lineName = back ? it.line_name : it.target_line_name;
      const cross = it.line_id !== NB.lineId && it.exists;
      const b = h("button", "nb-link-chip" + (it.exists ? "" : " broken"),
        `${back ? "← " : ""}${name}${it.exists ? (cross && lineName ? `（${lineName}）` : "") : " · 目标不存在"}`);
      b.type = "button";
      b.title = it.ref;
      b.onclick = () => {
        if (!it.exists) { toast("关联目标不存在", it.ref, "err"); return; }
        openNotebookPage(it.line_id, it.entry_id);
      };
      row.appendChild(b);
    });
    box.appendChild(row);
  };
  if (links.length) group("关联需求", links, false);
  if (backs.length) group("被引用", backs, true);
}

function renderNbNewEntryForm(main) {
  const box = h("div", "nb-section");
  const titleIn = Object.assign(h("input", "nb-input"), { placeholder: "需求标题（必填，如：退款审批新增主管节点）" });
  const typeSel = h("select", "dl-select");
  Object.entries(NB_CHANGE_TYPES).forEach(([v, label]) => typeSel.appendChild(new Option(label, v)));
  const noteTa = Object.assign(h("textarea", "nb-textarea"), {
    rows: 5, placeholder: "原始笔记：Markdown 或自然语言均可；输入 / 可关联已有需求（先写模糊想法，稍后再用拷问聊清楚）",
  });
  const actions = h("div", "nb-actions");
  actions.appendChild(miniBtn("创建条目", async () => {
    if (!titleIn.value.trim()) { toast("请填写需求标题", ""); return; }
    try {
      const r = await api(`/api/notebooks/lines/${encodeURIComponent(NB.lineId)}/entries`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: titleIn.value.trim(), note: noteTa.value, change_type: typeSel.value }),
      });
      NB.newEntryOpen = false;
      NB.entryId = r.entry.id; NB.detail = r.entry;
      await refreshNotebooksData();
      renderNotebookPage();
    } catch (err) { toast("创建失败", err.message, "err"); }
  }));
  actions.appendChild(miniBtn("取消", () => { NB.newEntryOpen = false; renderNbTimeline(); }));
  const row = h("div", "nb-row");
  row.append(titleIn, typeSel);
  box.append(row, attachNbSlash(noteTa, null), actions);
  main.appendChild(box);
}

async function openNotebookEntry(entryId) {
  try {
    const r = await api(`/api/notebooks/lines/${encodeURIComponent(NB.lineId)}/entries/${encodeURIComponent(entryId)}`);
    NB.entryId = entryId; NB.detail = r.entry; NB.newEntryOpen = false;
    renderNotebookPage();
  } catch (err) { toast("读取条目失败", err.message, "err"); }
}

async function nbPutEntry(payload) {
  const r = await api(`/api/notebooks/lines/${encodeURIComponent(NB.lineId)}/entries/${encodeURIComponent(NB.entryId)}`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  NB.detail = r.entry;
  return r.entry;
}

function renderNbPlanHint(el, check, mock) {
  if (!el) return;
  const parts = [];
  if (check) {
    if (check.ok) parts.push("✓ 六个必备章节齐全且无待确认占位符");
    else {
      if (check.missing && check.missing.length) parts.push("缺少/为空章节：" + check.missing.join("、"));
      if (check.placeholders && check.placeholders.length) parts.push("含待确认占位符：" + check.placeholders.join("、"));
    }
  }
  if (mock) parts.push("Agent 不可用，结果为兜底/Mock");
  el.className = "nb-hint" + (check && !check.ok ? " err" : "");
  el.textContent = parts.join(" · ");
}

function renderNbChat() {
  const box = $("nbChatList");
  if (!box) return;
  box.innerHTML = "";
  const chat = (NB.detail && NB.detail.chat) || [];
  if (!chat.length) {
    box.appendChild(h("div", "cl-empty", "还没有对话。需求模糊时可以在这里和助手把缺口问清楚；文档已清晰可跳过。"));
    return;
  }
  chat.forEach((m) => {
    const row = h("div", "nb-chat-msg " + (m.role === "user" ? "user" : "assistant"));
    row.appendChild(h("div", "nb-chat-role", m.role === "user" ? "你" : "助手"));
    const body = h("div", "nb-chat-body");
    if (m.role === "user") body.textContent = m.content || "";
    else body.appendChild(mdBlock(m.content || ""));
    row.appendChild(body);
    box.appendChild(row);
  });
  box.scrollTop = box.scrollHeight;
}

async function nbSendChat() {
  if (!NB.entryId || !NB.detail) return;
  const inp = $("nbChatInput"), btn = $("nbChatSend");
  if (!inp || !btn || btn.disabled) return;
  const msg = inp.value.trim();
  if (!msg) return;
  const lineId = NB.lineId, entryId = NB.entryId;
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await api(`/api/notebooks/lines/${encodeURIComponent(lineId)}/entries/${encodeURIComponent(entryId)}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: msg }),
    });
    if (NB.entryId === entryId && NB.lineId === lineId && NB.detail) {
      NB.detail.chat = r.chat || [];
      if ($("nbChatInput")) $("nbChatInput").value = "";
      renderNbChat();
    }
    if (r.mock) toast("Agent 不可用", "已使用 Mock 兜底回复", "err");
  } catch (err) {
    toast("对话失败", err.message, "err");
  } finally {
    if (NB.entryId === entryId && NB.lineId === lineId) {
      const b2 = $("nbChatSend");
      if (b2) { b2.disabled = false; b2.textContent = "发送"; }
    }
  }
}

function renderNbEntry() {
  const main = $("nbMain");
  main.innerHTML = "";
  const e = NB.detail;
  const top = h("div", "nb-detail-head");
  top.appendChild(miniBtn("← 返回时间线", async () => {
    NB.entryId = null; NB.detail = null;
    await loadNotebooks();
  }));
  top.appendChild(h("span", "nb-hint", `创建 ${fmtShortTime(e.created_at) || e.created_at || "—"}`));
  top.appendChild(h("span", "spacer"));
  top.appendChild(miniBtn("删除条目", async () => {
    if (!confirm(`删除需求条目「${e.title || e.id}」？`)) return;
    try {
      await api(`/api/notebooks/lines/${encodeURIComponent(NB.lineId)}/entries/${encodeURIComponent(e.id)}`, { method: "DELETE" });
      toast("已删除条目", e.title || e.id);
      NB.entryId = null; NB.detail = null;
      await loadNotebooks();
    } catch (err) { toast("删除失败", err.message, "err"); }
  }));
  main.appendChild(top);
  if (e.sessions && e.sessions.length) {
    const srow = h("div", "nb-tl-meta");
    srow.appendChild(h("span", null, "关联会话："));
    e.sessions.forEach((s) => {
      srow.appendChild(miniBtn(s.thread_id, () => {
        openSession(s.thread_id).then(closeSidebar).catch(() => toast("无法打开会话", s.thread_id, "err"));
      }, "打开关联会话"));
    });
    main.appendChild(srow);
  }
  const headRow = h("div", "nb-row");
  const titleIn = Object.assign(h("input", "nb-input"), { value: e.title || "", placeholder: "需求标题" });
  const typeSel = h("select", "dl-select");
  Object.entries(NB_CHANGE_TYPES).forEach(([v, label]) => typeSel.appendChild(new Option(label, v)));
  typeSel.value = e.change_type || "new";
  headRow.append(titleIn, typeSel);
  main.appendChild(headRow);
  const linksBox = h("div", "nb-links hidden"); linksBox.id = "nbLinksBox";
  main.appendChild(linksBox);
  renderNbLinks();

  const selfRef = `${NB.lineId}/${e.id}`;
  const noteSec = h("div", "nb-section");
  const noteTitle = h("div", "nb-sec-title", "原始笔记");
  noteTitle.appendChild(h("span", "nb-hint", "预先手写或自然语言；输入 / 可关联其他需求并插入内链"));
  const noteTa = Object.assign(h("textarea", "nb-textarea"), {
    rows: 14, value: e.note || "", placeholder: "写下需求背景、现状、期望、边界……输入 / 可关联已有需求",
  });
  const noteActions = h("div", "nb-actions");
  noteActions.appendChild(miniBtn("保存条目", async () => {
    try {
      await nbPutEntry({ title: titleIn.value.trim(), change_type: typeSel.value, note: noteTa.value });
      renderNbLinks();
      toast("已保存", titleIn.value.trim() || e.id);
      await refreshNotebooksData();
    } catch (err) { toast("保存失败", err.message, "err"); }
  }));
  noteSec.append(noteTitle, attachNbSlash(noteTa, selfRef), noteActions);
  main.appendChild(noteSec);

  const chatSec = h("div", "nb-section");
  const chatTitle = h("div", "nb-sec-title", "拷问 / 梳理（可选）");
  chatTitle.appendChild(h("span", "nb-hint", "需求模糊时和助手对话，一次追问一个缺口；文档已清楚可跳过"));
  const chatList = h("div", "nb-chat-list"); chatList.id = "nbChatList";
  const chatInput = Object.assign(h("textarea", "nb-textarea"), {
    id: "nbChatInput", rows: 3, placeholder: "描述你的想法或回答助手的问题（Enter 发送，Shift+Enter 换行）",
  });
  const chatActions = h("div", "nb-actions");
  const chatBtn = miniBtn("发送", nbSendChat);
  chatBtn.id = "nbChatSend";
  chatActions.appendChild(chatBtn);
  chatInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); nbSendChat(); }
  });
  chatSec.append(chatTitle, chatList, chatInput, chatActions);
  main.appendChild(chatSec);

  const planSec = h("div", "nb-section");
  const planTitle = h("div", "nb-sec-title", "需求方案（可选）");
  planTitle.appendChild(h("span", "nb-hint", "可由「生成方案」产出或手写；输入 / 可关联其他需求；选入新会话优先注入方案"));
  const planTa = Object.assign(h("textarea", "nb-textarea"), {
    id: "nbPlan", rows: 18, value: e.plan || "",
    placeholder: "## 背景与目标\n## 范围与非目标\n## 需求变更\n## 验收标准\n## 约束与风险\n## 实施任务",
  });
  const planHint = h("div", "nb-hint"); planHint.id = "nbPlanHint";
  const planActions = h("div", "nb-actions");
  planActions.appendChild(miniBtn("✦ 生成方案", async () => {
    planHint.className = "nb-hint"; planHint.textContent = "生成中…";
    try {
      const r = await api(`/api/notebooks/lines/${encodeURIComponent(NB.lineId)}/entries/${encodeURIComponent(e.id)}/plan`, { method: "POST" });
      planTa.value = r.plan || "";
      NB.detail.plan = r.plan || "";
      NB.detail.plan_check = r.plan_check;
      renderNbPlanHint(planHint, r.plan_check, r.mock);
      toast("方案已生成", r.plan_check && r.plan_check.ok ? "结构校验通过" : "可继续编辑或补问缺口");
      await refreshNotebooksData();
    } catch (err) { planHint.className = "nb-hint err"; planHint.textContent = "生成失败：" + err.message; }
  }, "基于原始笔记和拷问对话生成六段式方案"));
  planActions.appendChild(miniBtn("校验并保存", async () => {
    try {
      const saved = await nbPutEntry({ plan: planTa.value });
      renderNbLinks();
      renderNbPlanHint(planHint, saved.plan_check, false);
      toast("方案已保存", saved.plan_check && saved.plan_check.ok ? "结构校验通过" : "存在缺口提示");
      await refreshNotebooksData();
    } catch (err) { planHint.className = "nb-hint err"; planHint.textContent = "保存失败：" + err.message; }
  }, "保存方案并校验六个必备章节"));
  planActions.appendChild(miniBtn("清空方案", async () => {
    if (!planTa.value.trim()) return;
    if (!confirm("清空当前方案？（保存后生效）")) return;
    planTa.value = "";
    planHint.className = "nb-hint"; planHint.textContent = "已清空，点「校验并保存」生效";
  }));
  planSec.append(planTitle, attachNbSlash(planTa, selfRef), planActions, planHint);
  main.appendChild(planSec);

  renderNbChat();
  renderNbPlanHint(planHint, e.plan_check, false);
}

async function openLibraryDrawer(tab) {
  // onclick 直绑时首个参数是点击事件，只认字符串页签名
  const wanted = typeof tab === "string" ? tab : "checklist";
  setLibTab(wanted);
  showLibDrawer();
  if (wanted !== "environment") {
    // 首次（输入为空时）预填库根：会话 project_root > 上次使用 > 留空（全局默认）
    if (!libRootInputEl().value.trim()) {
      const sessionRoot = String((S.req || {}).project_root || "").trim();
      libModeEl().value = sessionRoot ? "project_root"
        : (localStorage.getItem("df-lib-mode") || "project_root");
      libRootInputEl().value = sessionRoot || (localStorage.getItem("df-lib-root") || "");
    }
    loadLibDrawerRoots();
  }
  if (S.lib.tab === "cases") await loadCaseLibrary();
  else if (S.lib.tab === "environment") await loadEnvManager();
  else await loadLibraryDrawer();
}

async function openEnvManager() {
  setLibTab("environment");
  showLibDrawer();
  await loadEnvManager();
}

async function onLibraryChip() {
  if (S.view === "task") return openLibraryDrawer("checklist");
  return openAssetsPage("checklist");
}

async function onEnvChip() {
  if (S.view === "task") return openEnvManager();
  return openEnvPage();
}

/* 页签切换：清单库（TC-CHECKLIST）↔ 用例库 ↔ 环境/代码源（抽屉与资产页共用） */
function setLibTab(tab) {
  S.lib.tab = tab === "cases" ? "cases" : tab === "environment" ? "environment" : "checklist";
  $("libTabChecklist").classList.toggle("active", S.lib.tab === "checklist");
  $("libTabCases").classList.toggle("active", S.lib.tab === "cases");
  if ($("libTabEnv")) $("libTabEnv").classList.toggle("active", S.lib.tab === "environment");
  if ($("assetTabChecklist")) $("assetTabChecklist").classList.toggle("active", S.lib.tab === "checklist");
  if ($("assetTabCases")) $("assetTabCases").classList.toggle("active", S.lib.tab === "cases");
  const casesHidden = S.lib.tab !== "cases";
  const rootHidden = S.lib.tab !== "checklist";
  const searchHidden = S.lib.tab !== "checklist" && S.lib.tab !== "cases";
  [["libCasesActions", casesHidden], ["assetCasesActions", casesHidden]]
    .forEach(([id, hidden]) => { const el = $(id); if (el) el.classList.toggle("hidden", hidden); });
  [["libRootBar", rootHidden], ["assetRootBar", rootHidden]]
    .forEach(([id, hidden]) => { const el = $(id); if (el) el.classList.toggle("hidden", hidden); });
  ["libDrawerSearch", "assetSearch"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.classList.toggle("hidden", searchHidden);
    el.placeholder = S.lib.tab === "cases" ? "检索用例标题 / 编号 / 模块…" : "检索业务 / 检查点…";
  });
  const hb = document.querySelector(".lib-drawer-head b");
  const hsub = document.querySelector(".lib-drawer-sub");
  if (hb) hb.textContent = S.lib.tab === "environment" ? "环境与代码源" : "TC-CHECKLIST";
  if (hsub) hsub.textContent = S.lib.tab === "environment" ? "部署环境文档（AGENTS.md 式主索引）· 独立代码仓库配置" : "testcases 检查清单";
}

/* 环境/代码源抽屉管理：部署环境 Markdown + 代码仓库（自然语言规范化） ── */

const ENV_FORM_FIELD_IDS = [
  "envEditId", "envEditName", "envEditKind", "envEditPlatforms",
  "envEditServices", "envEditApps", "envEditText",
];
const REPO_FORM_FIELD_IDS = [
  "repoEditId", "repoEditName", "repoEditLocal", "repoEditGit",
  "repoEditApps", "repoEditDesc",
];

/* 刷新列表时保留未保存表单草稿：保存环境不应清掉仓库草稿，反之亦然 */
function snapshotEnvForm(body) {
  const snap = {};
  ENV_FORM_FIELD_IDS.concat(REPO_FORM_FIELD_IDS).forEach((id) => {
    const el = body.querySelector("#" + id);
    if (el) snap[id] = el.value;
  });
  ["envEditHint", "repoEditHint"].forEach((id) => {
    const el = body.querySelector("#" + id);
    if (el) snap[id] = el.textContent;
  });
  return snap;
}

function restoreEnvForm(body, snap) {
  Object.entries(snap || {}).forEach(([id, val]) => {
    const el = body.querySelector("#" + id);
    if (!el) return;
    if (id.endsWith("Hint")) el.textContent = val;
    else el.value = val;
  });
}

async function loadEnvManager() {
  const body = libBodyEl();
  const draft = snapshotEnvForm(body);
  body.innerHTML = "";
  body.appendChild(h("div", "cl-empty", "加载中…"));
  try {
    const [envRes, repoRes] = await Promise.all([
      api("/api/environments"),
      api("/api/repos"),
    ]);
    ENV_LIB.environments = envRes.environments || [];
    ENV_LIB.repos = repoRes.repos || [];
    ENV_LIB.envRoot = envRes.root || "";
    ENV_LIB.reposRoot = repoRes.root || "";
    if (libBodyEl() === $("envBody")) updateEnvRootText();
    else libRootTextEl().textContent = `环境库：${ENV_LIB.envRoot || "—"} · 仓库库：${ENV_LIB.reposRoot || "—"}`;
    renderEnvManager();
    restoreEnvForm(body, draft);
    loadEnvRepoOptions();
  } catch (err) {
    body.innerHTML = "";
    body.appendChild(h("div", "cl-empty", "加载失败：" + err.message));
    restoreEnvForm(body, draft);
  }
}

function updateEnvRootText() {
  const el = $("envRoot");
  if (!el) return;
  el.textContent = ENV_LIB.tab === "repos"
    ? `仓库库：${ENV_LIB.reposRoot || "—"}`
    : `环境库：${ENV_LIB.envRoot || "—"}`;
}

function setEnvTab(tab) {
  ENV_LIB.tab = tab === "repos" ? "repos" : "environment";
  $("envTabEnvironment").classList.toggle("active", ENV_LIB.tab === "environment");
  $("envTabRepos").classList.toggle("active", ENV_LIB.tab === "repos");
  const body = $("envBody");
  if (body) {
    body.querySelectorAll(".envmg-env").forEach((el) => el.classList.toggle("hidden", ENV_LIB.tab !== "environment"));
    body.querySelectorAll(".envmg-repo").forEach((el) => el.classList.toggle("hidden", ENV_LIB.tab !== "repos"));
  }
  updateEnvRootText();
}

function renderEnvManager() {
  const body = libBodyEl();
  body.innerHTML = "";
  const wrap = h("div", "envmg envmg-env");

  // 部署环境文档
  wrap.appendChild(h("h4", "envmg-title", "部署环境文档（全局）"));
  wrap.appendChild(h("p", "cl-hint", "环境文档类比 AGENTS.md：自然语言描述 SSH / Web 测试目标 / 数据库 / 进程与业务启动指引；不含代码仓库与分支。可在下方粘贴自然语言，点「规范化」补全标准头部。"));
  const envList = h("div", "envmg-list");
  if (!ENV_LIB.environments.length) envList.appendChild(h("div", "cl-empty", "还没有环境文档。"));
  ENV_LIB.environments.forEach((e) => {
    const row = h("div", "envmg-row");
    const info = h("div", "envmg-info");
    info.appendChild(h("b", null, e.name || e.id));
    info.appendChild(h("span", "mono", ` ${e.id} · ${e.kind || "shared"}`
      + (e.platforms?.length ? ` · ${e.platforms.join("/")}` : "")
      + (e.services?.length ? ` · ${e.services.join("/")}` : "")));
    row.appendChild(info);
    row.appendChild(miniBtn("编辑", async () => {
      try {
        const rec = await api(`/api/environments/${encodeURIComponent(e.id)}`);
        $("envEditId").value = rec.id;
        $("envEditName").value = rec.name || "";
        $("envEditKind").value = rec.kind || "shared";
        $("envEditPlatforms").value = (rec.platforms || []).join(", ");
        $("envEditServices").value = (rec.services || []).join(", ");
        $("envEditApps").value = (rec.apps || []).join(", ");
        $("envEditText").value = rec.raw || "";
        $("envEditHint").textContent = `已载入 ${rec.id}`;
      } catch (err) { toast("读取失败", err.message, "err"); }
    }, "载入到下方编辑"));
    row.appendChild(miniBtn("删除", async () => {
      if (!confirm(`删除环境文档 ${e.id}？`)) return;
      try { await api(`/api/environments/${encodeURIComponent(e.id)}`, { method: "DELETE" });
        toast("已删除环境", e.id); await loadEnvManager(); } catch (err) { toast("删除失败", err.message, "err"); }
    }));
    envList.appendChild(row);
  });
  wrap.appendChild(envList);
  const envForm = h("div", "dl-form envmg-form");
  const envMetaPayload = () => ({
    kind: $("envEditKind").value || "shared",
    platforms: $("envEditPlatforms").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
    services: $("envEditServices").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
    apps: $("envEditApps").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
  });
  const idRow = h("div", "field-row");
  const idField = h("div", "field");
  idField.append(h("label", null, "环境 id（文件名，必填）"), Object.assign(h("input", "dl-input mono"), {
    id: "envEditId", placeholder: "如 qa-win11-order", spellcheck: "false",
  }));
  const nameField = h("div", "field");
  nameField.append(h("label", null, "环境名称（必填）"), Object.assign(h("input", "dl-input"), {
    id: "envEditName", placeholder: "如 订单测试环境（Windows）",
  }));
  const kindField = h("div", "field");
  const kindSel = h("select", "dl-select");
  [["test", "test（测试环境）"], ["dev", "dev（开发环境）"], ["shared", "shared（共用）"]]
    .forEach(([v, label]) => kindSel.appendChild(new Option(label, v)));
  kindSel.id = "envEditKind";
  kindField.append(h("label", null, "环境类型"), kindSel);
  idRow.append(idField, nameField, kindField);
  envForm.appendChild(idRow);
  const tagRow = h("div", "field-row");
  const tf1 = h("div", "field");
  tf1.append(h("label", null, "平台 platforms（可选，逗号分隔）"), Object.assign(h("input", "dl-input"), {
    id: "envEditPlatforms", placeholder: "windows, linux, macos", spellcheck: "false",
  }));
  const tf2 = h("div", "field");
  tf2.append(h("label", null, "服务 services（可选，逗号分隔）"), Object.assign(h("input", "dl-input"), {
    id: "envEditServices", placeholder: "ssh, web, database", spellcheck: "false",
  }));
  tagRow.append(tf1, tf2);
  envForm.appendChild(tagRow);
  const appField = h("div", "field");
  appField.append(h("label", null, "部署应用/进程名 apps（可选，逗号分隔）"), Object.assign(h("input", "dl-input"), {
    id: "envEditApps", placeholder: "order-web, order-api", spellcheck: "false",
  }));
  envForm.appendChild(appField);
  const taField = h("div", "field");
  taField.append(h("label", null, "自然语言说明（AI 会整理成标准 Markdown；也可直接编辑标准 Markdown）"), Object.assign(h("textarea", "dl-input"), {
    id: "envEditText", rows: 9, spellcheck: "false",
    placeholder: "一次写全即可：SSH 测试机（主机/端口/用户）、Web 可测地址与页面入口、数据库（类型/地址/库名/客户端或 JDBC）、部署应用与进程启动/日志、业务启动步骤、禁止事项……",
  }));
  envForm.appendChild(taField);
  const envActions = h("div", "cl-empty-actions");
  envActions.appendChild(miniBtn("✦ 整理并检查", async () => {
    const text = $("envEditText").value.trim();
    if (!text) { toast("先输入自然语言环境说明", ""); return; }
    $("envEditHint").textContent = "整理中…";
    try {
      const r = await api("/api/environments/normalize", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          env_id: $("envEditId").value.trim(),
          name: $("envEditName").value.trim(),
          ...envMetaPayload(),
        }),
      });
      $("envEditText").value = r.content || "";
      const how = r.ai_normalized ? "AI 已整理" : "Agent 不可用，已最小规范化（未编造连接信息）";
      const gaps = (r.hints || []).length ? ` · 可能缺：${r.hints.join("；")}` : " · 常见连接信息未发现缺口";
      $("envEditHint").textContent = how + gaps + " · 可直接保存，也可修改后再点一次";
    } catch (err) { $("envEditHint").textContent = "整理失败：" + err.message; }
  }, "一次完成：AI 整理正文 + 按所选服务检查常见连接信息缺口（不阻塞保存）"));
  envActions.appendChild(miniBtn("保存环境", async () => {
    const id = $("envEditId").value.trim();
    if (!id) { toast("请填写环境 id", ""); return; }
    try {
      const r = await api("/api/environments", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id,
          content: $("envEditText").value.trim(),
          name: $("envEditName").value.trim(),
          ...envMetaPayload(),
        }),
      });
      toast("环境已保存", `${r.name} · ${r.id}`);
      await loadEnvManager();
    } catch (err) { toast("保存失败", err.message, "err"); }
  }, "保存到全局环境文档库（未整理的自然语言会自动规范化）"));
  envForm.appendChild(envActions);
  envForm.appendChild(Object.assign(h("span", "cl-hint"), { id: "envEditHint" }));
  wrap.appendChild(envForm);

  // 代码仓库
  const repoWrap = h("div", "envmg envmg-repo");
  repoWrap.appendChild(h("h2", "envmg-title", "代码仓库配置（独立全局库）"));
  repoWrap.appendChild(h("p", "cl-hint", "仓库只描述名称、本地路径 / Git 地址与应用别名；不绑定环境、不写死分支。分支在需求/会话选择仓库时由用户显式指定。"));
  const repoList = h("div", "envmg-list");
  if (!ENV_LIB.repos.length) repoList.appendChild(h("div", "cl-empty", "还没有代码仓库配置。"));
  ENV_LIB.repos.forEach((r) => {
    const row = h("div", "envmg-row");
    const info = h("div", "envmg-info");
    info.appendChild(h("b", null, r.name || r.id));
    info.appendChild(h("span", "mono", ` ${r.id}`
      + (r.local_path ? ` · local=${r.local_path}` : "")
      + (r.git_url ? ` · git=${r.git_url}` : "")
      + (r.apps?.length ? ` · apps=${r.apps.join(",")}` : "")));
    row.appendChild(info);
    row.appendChild(miniBtn("编辑", async () => {
      try {
        const rec = await api(`/api/repos/${encodeURIComponent(r.id)}`);
        $("repoEditId").value = rec.id;
        $("repoEditName").value = rec.name || "";
        $("repoEditLocal").value = rec.local_path || "";
        $("repoEditGit").value = rec.git_url || "";
        $("repoEditApps").value = (rec.apps || []).join(", ");
        $("repoEditDesc").value = rec.body || "";
        $("repoEditHint").textContent = `已载入 ${rec.id}`;
      } catch (err) { toast("读取失败", err.message, "err"); }
    }, "载入到下方编辑"));
    row.appendChild(miniBtn("删除", async () => {
      if (!confirm(`删除代码仓库配置 ${r.id}？`)) return;
      try { await api(`/api/repos/${encodeURIComponent(r.id)}`, { method: "DELETE" });
        toast("已删除仓库", r.id); await loadEnvManager(); } catch (err) { toast("删除失败", err.message, "err"); }
    }));
    repoList.appendChild(row);
  });
  repoWrap.appendChild(repoList);
  const repoForm = h("div", "dl-form envmg-form");
  const repoRow = h("div", "field-row");
  const f = (label, id, placeholder, cls) => {
    const field = h("div", "field");
    field.append(h("label", null, label), Object.assign(h("input", cls || "dl-input", ""), {
      id, placeholder, spellcheck: "false",
    }));
    return field;
  };
  repoRow.append(
    f("仓库 id", "repoEditId", "如 order-web", "dl-input mono"),
    f("仓库名称", "repoEditName", "如 订单前端"),
    f("本地路径 local_path", "repoEditLocal", "如 D:/work/order-web"),
    f("Git 地址 git_url", "repoEditGit", "如 git@git.example.com:team/order-web.git"),
  );
  repoForm.appendChild(repoRow);
  const appsField = h("div", "field");
  appsField.append(h("label", null, "应用/进程别名（逗号分隔，可选）"), Object.assign(h("input", "dl-input"), {
    id: "repoEditApps", placeholder: "如 order-web, 订单前端", spellcheck: "false",
  }));
  repoForm.appendChild(appsField);
  const descField = h("div", "field");
  descField.append(h("label", null, "仓库说明（Markdown，可选）"), Object.assign(h("textarea", "dl-input"), {
    id: "repoEditDesc", rows: 3, spellcheck: "false", placeholder: "业务范围、入口提示等",
  }));
  repoForm.appendChild(descField);
  const repoActions = h("div", "cl-empty-actions");
  repoActions.appendChild(miniBtn("保存仓库", async () => {
    const id = $("repoEditId").value.trim();
    if (!id) { toast("请填写仓库 id", ""); return; }
    try {
      const r = await api("/api/repos", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id,
          name: $("repoEditName").value.trim(),
          local_path: $("repoEditLocal").value.trim(),
          git_url: $("repoEditGit").value.trim(),
          apps: $("repoEditApps").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
          description: $("repoEditDesc").value.trim(),
        }),
      });
      toast("仓库已保存", `${r.name} · ${r.id}`);
      await loadEnvManager();
    } catch (err) { toast("保存失败", err.message, "err"); }
  }, "保存到全局代码仓库库"));
  repoForm.appendChild(repoActions);
  repoForm.appendChild(Object.assign(h("span", "cl-hint"), { id: "repoEditHint" }));
  repoWrap.appendChild(repoForm);

  body.appendChild(wrap);
  body.appendChild(repoWrap);
  if (body === $("envBody")) setEnvTab(ENV_LIB.tab);
}

/* 入库提示「查看」直达：按会话库根打开抽屉并定位闪烁到新业务行 */
async function openLibraryDrawerAt(rel) {
  setLibTab("checklist");
  if (S.view === "task") showLibDrawer();
  else if (S.view !== "assets") await openAssetsPage("checklist");
  libModeEl().value = "project_root";
  libRootInputEl().value = String((S.req || {}).project_root || "").trim();
  saveLibDrawerRoot();
  loadLibDrawerRoots();
  await loadLibraryDrawer();
  flashLibRow(rel);
}

/* 在抽屉列表里定位某个业务行：滚动到中间并短暂高亮 */
function flashLibRow(rel) {
  const btn = [...libBodyEl().querySelectorAll(".lib-nav-row")].find((b) => b.dataset.rel === rel);
  if (!btn) return;
  btn.scrollIntoView({ block: "center" });
  btn.classList.add("lib-item-flash");
  setTimeout(() => btn.classList.remove("lib-item-flash"), 1800);
}

/* 库根切换加载：Enter / 切类型触发；用户显式操作才写入记忆（df-lib-*） */
async function loadLibraryDrawer() {
  const body = libBodyEl();
  const mode = libModeEl().value;
  const value = libRootInputEl().value.trim();
  libRootTextEl().textContent = "";
  body.innerHTML = "";
  body.appendChild(h("div", "cl-empty", "加载中…"));
  const params = new URLSearchParams();
  if (value) params.set(mode, value);
  try {
    const data = await api("/api/library" + (params.toString() ? "?" + params.toString() : ""));
    S.lib.root = data.root || "";
    S.lib.tree = data.tree || [];
    S.lib.exists = data.exists !== false;
    renderLibDrawer();
    // 常见误区点破：<项目根>/.checklist 不存在时 resolve_root 会静默回退全局默认库
    if (!S.lib.tree.length && mode === "project_root" && value
        && !S.lib.root.replace(/[\\/]+$/, "").toLowerCase().endsWith(".checklist")) {
      body.appendChild(h("div", "cl-empty",
        `${value} 下没有找到 .checklist 目录，当前显示的是回退后的全局默认库。`
        + "请确认项目根路径；也可把上方类型切为「库根」直接指定清单目录。"));
    }
  } catch (err) {
    body.innerHTML = "";
    body.appendChild(h("div", "cl-empty", "加载失败：" + err.message));
  }
}

/* 最近用过的 project_root（取自历史会话），供库根输入下拉速选 */
async function loadLibDrawerRoots() {
  try {
    const data = await api("/api/library/roots");
    const list = $("libDrawerRootList");
    list.innerHTML = "";
    (data.roots || []).forEach((r) => list.appendChild(h("option", null, r)));
    if (data.default) {
      ["libDrawerRootInput", "assetRootInput"].forEach((id) => {
        const el = $(id);
        if (el && !el.value.trim()) el.placeholder = `留空 = 全局默认（${data.default}）`;
      });
    }
  } catch { /* 便利项，失败不阻塞浏览 */ }
}

function saveLibDrawerRoot() {
  localStorage.setItem("df-lib-mode", libModeEl().value);
  localStorage.setItem("df-lib-root", libRootInputEl().value.trim());
}

function closeLibDrawer() {
  $("libDrawer").classList.add("hidden");
  $("libScrim").classList.add("hidden");
  $("libraryModal").classList.add("hidden");
}

/* ═══ 用例库页签：跨会话登记用例的浏览 / 删除 / 导入 / 勾选沉淀 ═══
   数据源 /api/case-library（无会话依赖）；采纳即登记（Web 终审 / CLI approve），
   也可导入 CaseCraft 导出的 CSV 或 JSON 用例；勾选任意子集可独立沉淀为清单。 */

async function loadCaseLibrary() {
  const body = libBodyEl();
  body.innerHTML = "";
  body.appendChild(h("div", "cl-empty", "加载中…"));
  try {
    const data = await api("/api/case-library");
    S.lib.casesRoot = data.root || "";
    S.lib.cases = data.cases || [];
    S.lib.threads = data.threads || [];
    renderCaseLibList();
  } catch (err) {
    body.innerHTML = "";
    body.appendChild(h("div", "cl-empty", "加载失败：" + err.message));
  }
}

function caseLibMatches(c, q) {
  if (!q) return true;
  return [c.case_id, c.title, c.target, c.expected, c.thread_id]
    .join(" ").toLowerCase().includes(q);
}

function renderCaseLibList() {
  const body = libBodyEl();
  body.innerHTML = "";
  const q = String(S.lib.search || "").trim().toLowerCase();
  const threads = S.lib.threads || [];
  if (!threads.length) {
    body.appendChild(h("div", "cl-empty",
      `用例库还是空的 · 库根：${S.lib.casesRoot || "—"}。`
      + "采纳即登记：终审勾选采纳 / CLI `approve 1,3-5` 自动入库；也可 ⬆ 导入 CSV/JSON 用例，"
      + "或 ✎ 文本提取——粘贴自己写的用例让 AI 整理成表格后勾选入库。"));
    libRootTextEl().textContent = `用例库：${S.lib.casesRoot || "—"}`;
    return;
  }
  let shown = 0;
  const bar = caseLibDownloadBar();
  body.appendChild(bar);
  threads.forEach((t) => {
    const cases = (S.lib.cases || []).filter((c) => c.thread_id === t.thread_id && caseLibMatches(c, q));
    if (q && !cases.length) return;
    shown += cases.length;
    body.appendChild(caseLibThreadRow(t, cases));
    cases.forEach((c) => body.appendChild(caseLibRow(c)));
  });
  if (q && !shown) {
    bar.remove();
    body.appendChild(h("div", "cl-empty", "没有匹配的用例，换个关键词试试。"));
  } else {
    const boxes = [...bar.parentElement.querySelectorAll(".case-lib-row input[type=checkbox]")];
    const allCb = bar.querySelector(".case-lib-all-cb");
    const countEl = bar.querySelector(".case-lib-sel-count");
    const sync = () => {
      const n = boxes.filter((b) => b.checked).length;
      countEl.textContent = `已选 ${n} 条`;
      allCb.checked = boxes.length > 0 && n === boxes.length;
      allCb.indeterminate = n > 0 && n < boxes.length;
    };
    boxes.forEach((b) => b.addEventListener("change", sync));
    allCb.onchange = () => { boxes.forEach((b) => { b.checked = allCb.checked; }); sync(); };
    sync();
  }
  libRootTextEl().textContent = `用例库：${S.lib.casesRoot || "—"} · ${threads.length} 来源 · ${(S.lib.cases || []).length} 条`;
}

function caseLibDownloadBar() {
  const bar = h("div", "case-lib-dlbar");
  const allWrap = h("label", "case-lib-all");
  const allCb = h("input", "case-lib-all-cb");
  allCb.type = "checkbox";
  allWrap.append(allCb, h("span", null, "全选"));
  bar.appendChild(allWrap);
  bar.appendChild(h("span", "cl-hint case-lib-sel-count", "已选 0 条"));
  bar.appendChild(h("span", "spacer"));
  bar.appendChild(miniBtn("↓ CSV", () => exportCaseLibrary("csv"), "下载勾选的用例（CSV，含 thread_id，可编辑后重新导入覆盖）"));
  bar.appendChild(miniBtn("↓ Markdown", () => exportCaseLibrary("md"), "下载勾选的用例（Markdown 阅读版）"));
  bar.appendChild(miniBtn("↓ JSON", () => exportCaseLibrary("json"), "下载勾选的用例（JSON，保留来源与全部字段，可重新导入覆盖）"));
  return bar;
}

function selectedCaseLibraryCases() {
  const boxes = [...libBodyEl().querySelectorAll(".case-lib-row input[type=checkbox]:checked")];
  if (!boxes.length) {
    toast("先勾选用例", "在用例库列表勾选要下载的用例", "err");
    return null;
  }
  const byKey = new Map((S.lib.cases || []).map((c) => [`${c.thread_id}\u0000${c.case_id}`, c]));
  return boxes.map((b) => byKey.get(`${b.dataset.thread}\u0000${b.dataset.caseId}`)).filter(Boolean);
}

function exportCaseLibrary(format) {
  const cases = selectedCaseLibraryCases();
  if (!cases) return;
  const d = new Date();
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}`;
  if (format === "csv") {
    download(`casecraft-library-${cases.length}-${stamp}.csv`, testToCSV(cases, true), "text/csv;charset=utf-8");
    toast("已导出 CSV", `${cases.length} 条（含 thread_id，可重新导入覆盖）`);
  } else if (format === "json") {
    download(`casecraft-library-${cases.length}-${stamp}.json`, JSON.stringify(cases, null, 2), "application/json");
    toast("已导出 JSON", `${cases.length} 条（保留来源与全部字段）`);
  } else {
    download(`casecraft-library-${cases.length}-${stamp}.md`, testToMD(cases, null), "text/markdown;charset=utf-8");
    toast("已导出 Markdown", `${cases.length} 条`);
  }
}

function caseLibThreadRow(t, cases) {
  const row = h("div", "lib-nav-row case-thread");
  row.appendChild(h("b", "mono", t.thread_id));
  row.appendChild(h("span", "cl-dir", `${cases.length} 条 · 最近采纳 ${t.last_adopted_at || "—"}`));
  const del = miniBtn("🗑", async (e) => {
    e.stopPropagation();
    if (!confirm(`注销来源 ${t.thread_id} 的全部 ${t.count} 条登记用例？`)) return;
    try {
      await api(`/api/case-library/threads/${encodeURIComponent(t.thread_id)}`, { method: "DELETE" });
      toast("已注销来源", t.thread_id);
      loadCaseLibrary();
    } catch (err) { toast("删除失败", err.message, "err"); }
  }, "注销该来源全部登记用例（不影响原会话）");
  del.style.marginLeft = "auto";
  row.appendChild(del);
  return row;
}

function caseLibRow(c) {
  const row = h("div", "lib-drawer-hit case-row case-lib-row");
  row.title = "点击查看用例详情";
  row.onclick = () => openLibraryCaseDetail(c);
  const cb = h("input");
  cb.type = "checkbox";
  cb.title = "勾选用于沉淀清单";
  cb.dataset.thread = c.thread_id;
  cb.dataset.caseId = c.case_id;
  cb.onclick = (e) => e.stopPropagation();
  row.appendChild(cb);
  row.appendChild(h("span", "mono", c.case_id));
  row.appendChild(h("span", "prio " + String(c.priority || "P2").toUpperCase(), String(c.priority || "P2").toUpperCase()));
  row.appendChild(h("span", "dl-case-title", c.title || "—"));
  if (c.origin === "manual") row.appendChild(h("span", "manual-badge", "人工"));
  const del = miniBtn("🗑", async (e) => {
    e.stopPropagation();
    e.preventDefault(); // label 内点击不误触勾选
    if (!confirm(`删除登记用例 ${c.case_id}？`)) return;
    try {
      await api(`/api/case-library/cases/${encodeURIComponent(c.thread_id)}/${encodeURIComponent(c.case_id)}`,
        { method: "DELETE" });
      toast("已删除", c.case_id);
      loadCaseLibrary();
    } catch (err) { toast("删除失败", err.message, "err"); }
  }, "删除该条登记用例（不影响原会话）");
  del.style.marginLeft = "auto";
  row.appendChild(del);
  return row;
}

async function importCaseFile(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const out = await api("/api/case-library/import", { method: "POST", body: fd });
    toast("用例已入库", `${out.thread_id} · ${out.registered}/${out.total_in_file} 条`);
    loadCaseLibrary();
  } catch (err) { toast("导入失败", err.message, "err"); }
}

/* 勾选用例 → 内联业务表单 → AI 归纳预览 → 确认入库（/api/library/*，无会话依赖）。
   与会话内沉淀弹窗同规范：业务目录已有清单自动 merge，预览确认后才落盘。 */
async function distillSelectedFromLibrary() {
  const boxes = [...libBodyEl().querySelectorAll("input[type=checkbox]:checked")];
  const selections = boxes.map((b) => ({ thread_id: b.dataset.thread, case_id: b.dataset.caseId }));
  if (!selections.length) { toast("先勾选用例", "在用例库列表勾选要沉淀的用例", "err"); return; }
  const prev = { selections, tree: [], formEl: null, prevEl: null, preview: null };
  try { prev.tree = (await api("/api/library")).tree || []; } catch { /* 库树失败不阻塞新建业务 */ }
  const body = libBodyEl();
  body.innerHTML = "";
  const formEl = h("div", "dl-form");
  formEl.appendChild(bizSectionEl(prev.tree, S.lib.casesRoot || "").bizSec);
  formEl.appendChild(h("div", "cl-hint", `已选 ${selections.length} 条用例，AI 归纳为「可验证的一句话检查点」后登记到所选业务目录。`));
  const actions = h("div", "cl-empty-actions");
  actions.appendChild(miniBtn("✦ 生成预览", () => genLibDistill(prev), "AI 归纳为清单条目"));
  actions.appendChild(miniBtn("↩ 返回列表", () => renderCaseLibList()));
  formEl.appendChild(actions);
  prev.formEl = formEl;
  prev.prevEl = h("div", "hidden");
  body.appendChild(formEl);
  body.appendChild(prev.prevEl);
}

async function genLibDistill(prev) {
  const biz = collectBusiness(prev.tree, prev.formEl);
  if (biz.err) { toast("缺少业务类型", biz.err, "err"); return; }
  try {
    // cases（文本提取勾选子集，无需先入库）优先；否则按 (thread, case_id) 从用例库取
    const payload = prev.cases
      ? { business: biz.business, cases: prev.cases, source_label: "extract" }
      : { business: biz.business, selections: prev.selections };
    const preview = await api("/api/library/distill", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    prev.preview = preview;
    renderDistillPreviewInto(prev.prevEl, preview);
    prev.formEl.classList.add("hidden");
    prev.prevEl.classList.remove("hidden");
    const actions = h("div", "cl-empty-actions");
    actions.appendChild(miniBtn("✓ 确认入库", () => commitLibDistill(prev)));
    actions.appendChild(miniBtn("↩ 返回修改", () => {
      actions.remove();
      prev.prevEl.classList.add("hidden");
      prev.formEl.classList.remove("hidden");
    }));
    prev.prevEl.appendChild(actions);
  } catch (err) { toast("归纳失败", err.message, "err"); }
}

async function commitLibDistill(prev) {
  if (!prev.preview) return;
  try {
    await api("/api/library/commit", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rel_dir: prev.preview.rel_dir,
        scenario_md: prev.preview.scenario_md,
        checklist_md: prev.preview.checklist_md,
      }),
    });
    toast("已登记到 TC-CHECKLIST", `${prev.preview.rel_dir}/checklist.md（下次生成自动路由可用）`, null,
      { label: "☰ 查看", onClick: () => openLibraryDrawerAt(prev.preview.rel_dir) });
    setLibTab("checklist");
    await loadLibraryDrawer();
    flashLibRow(prev.preview.rel_dir);
  } catch (err) { toast("写入失败", err.message, "err"); }
}

/* ═══ 用例库页签 · 文本提取：自己写的用例 → AI 一次性整理成表格 → 勾选入库/归纳 ═══
   输入不限格式（Excel 复制的段落 / Word 用例文档 / 聊天记录）；一次 LLM 调用出全部
   结构化用例（一次性生成表格），勾选子集两条去路：登记入用例库（collection）/
   直通归纳为清单条目。AI 只整理不创作——模板集合的价值在忠实还原用户的用例习惯。 */

function openCaseExtract() {
  S.lib.extract = null;
  const body = libBodyEl();
  body.innerHTML = "";
  const wrap = h("div", "case-extract-form");
  wrap.appendChild(h("h4", null, "从文本提取用例模板"));
  wrap.appendChild(h("div", "cl-hint",
    "粘贴或上传你写的测试用例（格式不限），AI 一次性整理成结构化表格；只整理不创作——"
    + "解析结果勾选后可登记入用例库，或直接归纳为清单条目。"));
  const ta = h("textarea", "dl-input case-extract-ta");
  ta.rows = 10;
  ta.placeholder = "在此粘贴用例，例如：\n\n1. 正常支付：已登录用户用余额支付订单 → 支付成功，余额扣减\n2. 余额不足时支付 → 提示余额不足，订单状态不变\n…";
  wrap.appendChild(ta);
  const actions = h("div", "cl-empty-actions");
  actions.appendChild(miniBtn("✦ 解析用例", () => runCaseExtract(ta.value), "AI 整段解析为结构化用例表格"));
  actions.appendChild(miniBtn("📄 上传文件", () => $("libCaseExtractFile").click(), "支持 .docx / .txt / .md"));
  actions.appendChild(miniBtn("↩ 返回列表", () => renderCaseLibList()));
  wrap.appendChild(actions);
  const hint = h("div", "dl-root mono", "");
  wrap.appendChild(hint);
  body.appendChild(wrap);
}

async function extractFromFile(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  const body = libBodyEl();
  const hint = body.querySelector(".case-extract-form .dl-root");
  if (hint) hint.textContent = `解析中：${file.name}…`;
  try {
    const out = await api("/api/case-library/extract", { method: "POST", body: fd });
    S.lib.extract = { cases: out.cases || [], srcLabel: file.name };
    renderCaseExtractTable();
  } catch (err) {
    toast("解析失败", err.message, "err");
    if (hint) hint.textContent = "";
  }
}

async function runCaseExtract(text) {
  if (!String(text || "").trim()) {
    toast("先粘贴用例内容", "把用例原文贴进上方文本框，或点「上传文件」", "err");
    return;
  }
  const body = libBodyEl();
  const hint = body.querySelector(".case-extract-form .dl-root");
  if (hint) hint.textContent = "解析中（一次性整段解析，长文本可能要等一会儿）…";
  try {
    const fd = new FormData();
    fd.append("text", text);
    const out = await api("/api/case-library/extract", { method: "POST", body: fd });
    S.lib.extract = { cases: out.cases || [], srcLabel: "" };
    renderCaseExtractTable();
  } catch (err) {
    toast("解析失败", err.message, "err");
    if (hint) hint.textContent = "";
  }
}

/* 提取结果表格：每条用例一行（勾选 + 编号/优先级/标题 + 明细），头部全选 + 两条去路 */
function renderCaseExtractTable() {
  const ex = S.lib.extract;
  if (!ex || !(ex.cases || []).length) { renderCaseLibList(); return; }
  const body = libBodyEl();
  body.innerHTML = "";
  const head = h("div", "case-extract-head");
  const all = h("label", "case-extract-all");
  const allCb = h("input");
  allCb.type = "checkbox";
  allCb.checked = true;
  allCb.onchange = () => {
    body.querySelectorAll(".case-row input[type=checkbox]").forEach((cb) => { cb.checked = allCb.checked; });
  };
  all.appendChild(allCb);
  all.appendChild(h("span", null, `全选（共 ${ex.cases.length} 条）`));
  head.appendChild(all);
  head.appendChild(h("span", "cl-hint", `来源：${ex.srcLabel || "粘贴文本"} · 勾选后登记入库或归纳清单`));
  body.appendChild(head);
  ex.cases.forEach((c, i) => body.appendChild(caseExtractRow(c, i)));
  const actions = h("div", "cl-empty-actions case-extract-actions");
  const labelIn = h("input", "dl-input mono");
  labelIn.placeholder = "来源标签（可选，缺省 extracted-日期）";
  actions.appendChild(labelIn);
  actions.appendChild(miniBtn("☑ 登记勾选用例到用例库", () => registerExtractedCases(labelIn.value),
    "勾选的用例写入用例库（collection），后续可随时沉淀/复用"));
  actions.appendChild(miniBtn("✦ 用勾选用例归纳清单", () => distillExtractedCases(),
    "跳过入库，直接把勾选用例 AI 归纳为 checklist 条目"));
  actions.appendChild(miniBtn("↩ 重新解析", () => openCaseExtract()));
  body.appendChild(actions);
}

function caseExtractRow(c, i) {
  const wrap = h("div", "case-extract-item");
  const row = h("label", "lib-drawer-hit case-row");
  const cb = h("input");
  cb.type = "checkbox";
  cb.checked = true;
  cb.dataset.idx = String(i);
  row.appendChild(cb);
  row.appendChild(h("span", "mono", c.case_id || `#${i + 1}`));
  row.appendChild(h("span", "prio " + String(c.priority || "P1").toUpperCase(), String(c.priority || "P1").toUpperCase()));
  row.appendChild(h("span", "dl-case-title", c.title || "—"));
  wrap.appendChild(row);
  const detail = h("div", "case-extract-detail");
  const meta = [c.case_type, c.target ? `模块：${c.target}` : "", c.precondition ? `前置：${c.precondition}` : ""]
    .filter(Boolean).join(" · ");
  if (meta) detail.appendChild(h("div", "ced-meta", meta));
  if (c.steps) detail.appendChild(h("div", "ced-line", "步骤：" + c.steps));
  if (c.expected) detail.appendChild(h("div", "ced-line", "预期：" + c.expected));
  if (c.rationale) detail.appendChild(h("div", "ced-line", "依据：" + c.rationale));
  if (detail.childNodes.length) wrap.appendChild(detail);
  return wrap;
}

function checkedExtractedCases() {
  const boxes = [...libBodyEl().querySelectorAll(".case-row input[type=checkbox]:checked")];
  const cases = boxes.map((b) => S.lib.extract.cases[Number(b.dataset.idx)]).filter(Boolean);
  if (!cases.length) toast("先勾选用例", "在解析表格里勾选要处理的用例", "err");
  return cases;
}

async function registerExtractedCases(label) {
  const cases = checkedExtractedCases();
  if (!cases.length) return;
  try {
    const out = await api("/api/case-library/register", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ thread_label: label || "", cases }),
    });
    toast("已登记入用例库", `${out.thread_id} · ${out.registered} 条（采纳库勾选可沉淀清单）`);
    S.lib.extract = null;
    await loadCaseLibrary();
  } catch (err) { toast("登记失败", err.message, "err"); }
}

async function distillExtractedCases() {
  const cases = checkedExtractedCases();
  if (!cases.length) return;
  const prev = { selections: [], cases, tree: [], formEl: null, prevEl: null, preview: null };
  try { prev.tree = (await api("/api/library")).tree || []; } catch { /* 库树失败不阻塞新建业务 */ }
  const body = libBodyEl();
  body.innerHTML = "";
  const formEl = h("div", "dl-form");
  formEl.appendChild(bizSectionEl(prev.tree, S.lib.casesRoot || "").bizSec);
  formEl.appendChild(h("div", "cl-hint",
    `已勾选 ${cases.length} 条用例，AI 归纳为「可验证的一句话检查点」后登记到所选业务目录（用例本身不登记入用例库）。`));
  const actions = h("div", "cl-empty-actions");
  actions.appendChild(miniBtn("✦ 生成预览", () => genLibDistill(prev), "AI 归纳为清单条目"));
  actions.appendChild(miniBtn("↩ 返回表格", () => renderCaseExtractTable()));
  formEl.appendChild(actions);
  prev.formEl = formEl;
  prev.prevEl = h("div", "hidden");
  body.appendChild(formEl);
  body.appendChild(prev.prevEl);
}

/* 关键词命中：业务名 / 目录 / 描述 / 关键词 / 检查点文本 */
function libNodeMatches(node, q) {
  if (!q) return true;
  const blob = [node.name, node.rel_dir, node.description, ...(node.keywords || []),
    ...(node.sections || []).flatMap((sec) => (sec.items || []).map((it) => it.text)),
  ].join(" ").toLowerCase();
  return blob.includes(q);
}

function renderLibDrawer() {
  const body = libBodyEl();
  body.innerHTML = "";
  const q = String(S.lib.search || "").trim().toLowerCase();
  if (!S.lib.tree.length) {
    body.appendChild(h("div", "cl-empty", S.lib.exists === false
      ? `路径不存在：${S.lib.root}`
      : `TC-CHECKLIST 还是空的 · 库根：${S.lib.root}。上方填项目根可读取 <项目>/.checklist，或先沉淀 / 导入入库。`));
  } else {
    let shown = 0;
    S.lib.tree.forEach((biz) => {
      shown += appendLibDrawerNode(body, biz, 0, q);
      (biz.children || []).forEach((sub) => {
        shown += appendLibDrawerNode(body, sub, 1, q);
      });
    });
    if (q && !shown) body.appendChild(h("div", "cl-empty", "没有匹配的业务或检查点，换个关键词试试。"));
  }
  const total = S.lib.tree.reduce((a, n) =>
    a + (n.item_count || 0) + (n.children || []).reduce((b, c) => b + (c.item_count || 0), 0), 0);
  libRootTextEl().textContent = `库根：${S.lib.root || "—"}`
    + (S.lib.tree.length ? ` · ${S.lib.tree.length} 业务 · ${total} 条` : "");
}

/* 一行业务标题 +（检索态）命中的检查点直列；返回是否显示。
   检索即所得：命中在检查点文本里时直接列出条目，点一条直达阅读模态对应位置。 */
function appendLibDrawerNode(body, node, depth, q) {
  const hits = q ? libNodeItemHits(node, q) : [];
  if (q && !hits.length && !libNodeMatches(node, q)) return 0;
  body.appendChild(libDrawerRow(node, depth, hits.length));
  const cap = Math.min(hits.length, 8); // 单业务最多直列 8 条，防长清单刷爆抽屉
  for (let i = 0; i < cap; i++) body.appendChild(libDrawerHit(node, hits[i], depth, q));
  if (hits.length > cap) {
    const more = h("button", "lib-drawer-hit d" + depth, `还有 ${hits.length - cap} 条命中…`);
    more.type = "button";
    more.onclick = () => openLibReader(node.rel_dir);
    body.appendChild(more);
  }
  return 1;
}

/* 检查点文本命中明细（记录分节/条目下标，供阅读模态滚动定位） */
function libNodeItemHits(node, q) {
  const hits = [];
  (node.sections || []).forEach((sec, secIdx) => {
    (sec.items || []).forEach((it, idx) => {
      if (String(it.text || "").toLowerCase().includes(q))
        hits.push({ sec: secIdx, idx, priority: it.priority, text: it.text });
    });
  });
  return hits;
}

/* 检索高亮：先 esc 转义原文，查询词同样转义并做正则转义后包 <mark>，防 XSS */
function libHighlight(text, q) {
  let out = esc(text);
  const eq = esc(q).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  if (eq) out = out.replace(new RegExp(eq, "gi"), (m) => '<mark class="lib-hl">' + m + "</mark>");
  return out;
}

function libDrawerRow(node, depth, hitCount = 0) {
  const btn = h("button", "lib-nav-row" + (depth ? " sub" : ""));
  btn.type = "button";
  btn.dataset.rel = node.rel_dir;
  btn.appendChild(h("span", "lib-nav-name", node.name || node.rel_dir));
  btn.appendChild(h("span", "cl-dir mono", node.rel_dir));
  const count = hitCount > 0 ? `命中 ${hitCount} 条`
    : (node.has_checklist ? `${node.item_count} 条` : "无清单");
  btn.appendChild(h("span", "lib-nav-count", count));
  btn.onclick = () => openLibReader(node.rel_dir);
  return btn;
}

/* 命中条目行：优先级徽标 + 高亮文本 */
function libDrawerHit(node, hit, depth, q) {
  const btn = h("button", "lib-drawer-hit d" + depth);
  btn.type = "button";
  btn.appendChild(h("span", "lib-pri-badge " + (hit.priority || "other").toLowerCase(), hit.priority || "—"));
  const txt = h("span", "lib-drawer-hit-text");
  txt.innerHTML = libHighlight(hit.text || "", q);
  btn.appendChild(txt);
  btn.onclick = () => openLibReaderAt(node.rel_dir, hit.sec, hit.idx);
  return btn;
}

/* 从命中条目直达：打开阅读模态并滚动定位到该条（短暂高亮） */
function openLibReaderAt(rel, secIdx, itemIdx) {
  const node = (S.lib.tree || []).flatMap((b) => [b, ...(b.children || [])]).find((n) => n.rel_dir === rel);
  if (!node) return;
  openLibReaderNode(node);
  const sec = $("libraryBody").querySelectorAll(".lib-sec")[secIdx];
  const li = sec ? sec.querySelectorAll(".lib-item")[itemIdx] : null;
  if (li) {
    li.scrollIntoView({ block: "center" });
    li.classList.add("lib-item-flash");
    setTimeout(() => li.classList.remove("lib-item-flash"), 1800);
  }
}

/* 详情阅读模态：scenario 路由标签 + checklist 分节条目（P0-P2 徽标），
   usage / 描述走 mdBlock / mdInline 轻量 markdown 渲染（先转义再注入受控标签）。
   node 可来自抽屉缓存（S.lib.tree）或门禁预览的按需拉取。 */
function openLibReader(rel) {
  const node = (S.lib.tree || []).flatMap((b) => [b, ...(b.children || [])]).find((n) => n.rel_dir === rel);
  if (node) openLibReaderNode(node);
}

function openLibReaderNode(node) {
  $("libReaderTitle").textContent = node.name || node.rel_dir;
  $("libReaderSub").textContent = node.has_checklist
    ? `${node.rel_dir} · ${node.item_count} 条检查点`
    : `${node.rel_dir} · 无 checklist（仅路由标签）`;
  const body = $("libraryBody");
  body.innerHTML = "";
  body.appendChild(libReaderArticle(node));
  $("libraryModal").classList.remove("hidden");
}

function libReaderArticle(node) {
  const art = h("article", "lib-article");
  const head = h("header", "lib-art-head");
  const title = h("div", "lib-art-title");
  title.appendChild(h("span", "cl-dir mono", node.rel_dir));
  if (node.updated) title.appendChild(h("span", "lib-badge mono", "updated " + node.updated));
  head.appendChild(title);
  if (node.description) head.appendChild(h("p", "lib-desc", node.description));
  if (node.keywords?.length) {
    const kw = h("div", "lib-kw");
    node.keywords.forEach((k) => kw.appendChild(h("span", "lib-kw-chip mono", k)));
    head.appendChild(kw);
  }
  if (node.references?.length) {
    const refs = h("div", "lib-refs");
    node.references.forEach((r) =>
      refs.appendChild(h("span", "lib-ref mono", `↳ ${r.path}${r.desc ? " · " + r.desc : ""}`)));
    head.appendChild(refs);
  }
  if (node.usage) {
    const usage = h("section", "lib-usage");
    usage.appendChild(h("h3", "lib-sec-title", "使用场景"));
    // 沉淀/导入产出的 usage 首行固定是「## 使用场景」，与分节标题重复，剥离之
    usage.appendChild(mdBlock(String(node.usage).replace(/^\s*#{1,6}\s*使用场景\s*(\n|$)/, "")));
    head.appendChild(usage);
  }
  if (node.sources?.length) head.appendChild(h("div", "lib-meta mono", "溯源：" + node.sources.join("、")));
  art.appendChild(head);
  if (!node.has_checklist) {
    art.appendChild(h("div", "cl-empty", "该目录暂无 checklist.md（仅路由标签 scenario.md）。"));
    return art;
  }
  (node.sections || []).forEach((sec, si) => art.appendChild(libReaderSection(sec, node.rel_dir, si)));
  return art;
}

/* 清单阅读里的勾选进度（个人轻量进度，存本地 localStorage，不上传） */
function libCheckStorageKey(rel, si, ii) {
  return `df-check:${rel}:${si}:${ii}`;
}

function libReaderSection(sec, rel = "", si = 0) {
  const wrap = h("section", "lib-sec");
  const cat = String(sec.category || "未分节");
  if (cat.includes("正向")) wrap.classList.add("sec-pos");
  else if (cat.includes("反向")) wrap.classList.add("sec-neg");
  else if (cat.includes("边界")) wrap.classList.add("sec-edge");
  const head = h("h2", "lib-sec-title");
  head.appendChild(h("span", "lib-sec-name", cat));
  const count = h("span", "lib-sec-count", `${(sec.items || []).length} 条`);
  const prog = h("span", "lib-sec-progress");
  head.append(count, prog);
  wrap.appendChild(head);
  const bar = h("div", "lib-sec-bar");
  bar.appendChild(h("i"));
  wrap.appendChild(bar);
  const ul = h("ul", "lib-items");
  const items = sec.items || [];
  const refresh = () => {
    const done = ul.querySelectorAll(".lib-check:checked").length;
    prog.textContent = done ? `已勾选 ${done} / ${items.length}` : "";
    bar.firstChild.style.width = items.length ? `${(done / items.length) * 100}%` : "0";
  };
  items.forEach((it, ii) => {
    const li = h("li", "lib-item");
    const cb = h("input", "lib-check");
    cb.type = "checkbox";
    cb.title = "勾选已完成";
    try { cb.checked = localStorage.getItem(libCheckStorageKey(rel, si, ii)) === "1"; } catch { /* 本地存储不可用时忽略 */ }
    li.classList.toggle("done", cb.checked);
    cb.onchange = () => {
      try {
        if (cb.checked) localStorage.setItem(libCheckStorageKey(rel, si, ii), "1");
        else localStorage.removeItem(libCheckStorageKey(rel, si, ii));
      } catch { /* 忽略 */ }
      li.classList.toggle("done", cb.checked);
      refresh();
    };
    li.appendChild(cb);
    li.appendChild(h("span", "lib-pri-badge " + (it.priority || "other").toLowerCase(), it.priority || "—"));
    const txt = h("span", "lib-item-text");
    txt.innerHTML = mdInline(it.text || "");
    li.appendChild(txt);
    ul.appendChild(li);
  });
  wrap.appendChild(ul);
  refresh();
  return wrap;
}

function gateReviewBody(p) {
  const wrap = h("div");
  const ts = p.test_summary || {};
  const stats = h("div", "g-stats");
  const stat = (label, val, bad) => {
    const s = String(val);
    const d = h("div", "g-stat" + (bad ? " bad" : "") + (s.length > 10 ? " long" : ""));
    d.appendChild(h("b", null, s));
    d.appendChild(h("span", null, label));
    return d;
  };
  stats.appendChild(stat("变更文件", p.code_changes_count ?? (p.code_changes || []).length));
  stats.appendChild(stat("测试通过", ts.passed ?? "—"));
  stats.appendChild(stat("测试失败", ts.failed ?? "—", Number(ts.failed) > 0));
  stats.appendChild(stat("覆盖率", ts.coverage_pct !== undefined ? ts.coverage_pct + "%" : "—"));
  stats.appendChild(stat("测试场景", ts.case_count ?? "—"));
  // 执行闭环：测试数字是否来自真实 pytest（仅需求模式下不执行属预期，不标红）
  stats.appendChild(
    stat(
      "测试执行",
      ts.executed ? `pytest ✓ ${ts.duration_sec ?? 0}s` : `未执行${ts.skip_reason ? " · " + ts.skip_reason : ""}`,
      ts.executed ? Number(ts.failed) > 0 || Number(ts.failure_count) > 0 : !S.noCode,
    ),
  );
  wrap.appendChild(stats);

  const changes = p.code_changes || [];
  if (changes.length) {
    const sec = h("div", "g-sec");
    sec.appendChild(h("h4", null, "代码变更"));
    const list = h("div", "ctx-list");
    changes.forEach((ch) => {
      const item = h("div", "ctx-item open");
      const head = h("div", "ctx-file");
      head.appendChild(h("span", null, ch.file_path || "?"));
      head.appendChild(h("span", "act", ch.action || ""));
      head.appendChild(h("span", "act", ch.lint_passed ? "lint ✓" : "lint ✗"));
      head.appendChild(h("span", "act", ch.test_passed === true ? "test ✓" : ch.test_passed === false ? "test ✗" : "test ?"));
      list.appendChild(item);
      item.appendChild(head);
    });
    sec.appendChild(list);
    wrap.appendChild(sec);
  }
  if (!changes.length && p.summary) {
    const pre = h("pre", "ctx-snippet", p.summary);
    pre.style.display = "block";
    wrap.appendChild(pre);
  }
  return wrap;
}

function closeGateToPeek() {
  $("gateModal").classList.add("hidden");
  $("gatePillText").textContent =
    S.gate === "requirement_review" ? "需求确认待决策" : "人工验收待决策";
  $("gatePill").classList.remove("hidden");
}
function reopenGate() {
  $("gatePill").classList.add("hidden");
  if (S.gate) openGate(S.gate, S.gatePayload);
}
function submitGate(decision, comment) {
  if (!S.gate) return;
  // 终审「通过」= 采纳提交：测试卡勾了用例就走采纳链路（登记用例库，与「✓ 提交评审」同路）；
  // 一个没勾时明确确认——直接通过将不做采纳、用例不登记入用例库
  if (S.gate === "human_review" && decision === "approve" && S.report) {
    if (S.adoptSel.size > 0) { submitAdoptReview(); return; }
    const go = confirm(
      "未勾选任何采纳用例：直接通过将不做采纳，用例也不会登记入用例库。\n\n"
      + "· 推荐：点「取消」回测试卡勾选采纳，再点「通过」或「✓ 提交评审」\n"
      + "· 确认不要这批用例入库：点「确定」直接通过"
    );
    if (!go) return;
  }
  const gate = S.gate;
  const isReqReview = gate === "requirement_review";
  // 需求确认门禁：approve/reject 映射为 confirm/reject，携带就地修改的字段
  const reqEdits = isReqReview ? (S.rrEdits || {}) : {};
  const editCount = Object.keys(reqEdits).length;
  const fields = editCount ? JSON.stringify(reqEdits) : "";
  $("gateModal").classList.add("hidden");
  $("gatePill").classList.add("hidden");
  S.gate = null;
  refreshAdoptUI();
  if (isReqReview) {
    if (decision === "approve") {
      addDivider(
        editCount ? `需求已确认 · 修改 ${editCount} 个字段` : "需求已确认 · 进入制图",
        editCount ? reqEdits : null, true,
      );
    } else {
      addDivider("需求未确认 · 退回补充", comment ? `「${comment.slice(0, 40)}」` : null, true);
    }
  } else if (gate === "human_review" && decision === "approve") {
    // 终审直接通过（确认放弃采纳）：之后也弹沉淀建议（无预勾选 = 全部用例）
    S.pendingDistill = [];
    addDivider("评审通过 · 未做采纳（用例未登记入用例库，可用「☰ 沉淀」归纳入库）", null, true);
  } else {
    addDivider(decision === "approve" ? "评审通过 · 继续推进" : "已驳回 · 意见回传",
      comment ? `「${comment.slice(0, 40)}${comment.length > 40 ? "…" : ""}」` : null, true);
  }
  if (decision === "approve") setStep(stepIdxForStage(gate) + 1, true);
  setRunning(true);
  startRun(isReqReview
    ? { op: "gate", decision: decision === "approve" ? "confirm" : "reject", comment: comment || "", fields }
    : { op: "gate", decision, comment: comment || "" });
  toast(
    isReqReview ? (decision === "approve"
      ? (editCount ? `已确认并按修改后的清单制图（${editCount} 项）` : "需求已确认，开始制图")
      : "需求已退回，请补充后继续")
      : decision === "approve" ? "已通过" : "意见已回传",
    isReqReview ? (decision === "approve" ? "确认内容将作为制图与用例设计依据" : "补充需求后会重新澄清并再次请你确认")
      : decision === "approve" ? "流程继续推进" : "正在按意见重新执行",
  );
}

/* ── 测试环境档案卡（只读展示）──────────────────────── */

const ENV_STATUS_ICONS = { ok: "✓", warn: "⚠", fail: "✕", skip: "—", unknown: "?" };

/* 测试环境档案卡（对话流里持久展示）：模式 / 编码 / 预检未通过项 / 档案要点 */
function renderEnvCard(payload) {
  const p = payload || {};
  const profile = p.profile || {};
  const pre = p.preflight || {};
  const mode = pre.mode || {};
  const enc = pre.encoding || {};
  const card = h("div", "card env-card");
  const head = h("div", "card-head");
  head.appendChild(h("div", "card-title", "测试环境档案 · " + (mode.label || "执行条件")));
  card.appendChild(head);
  const chips = [];
  if (String(profile.platform || "").trim()) chips.push("平台 " + profile.platform);
  if (String(profile.access || "").trim()) chips.push(profile.access);
  if (String(profile.deploy_form || "").trim()) chips.push(profile.deploy_form);
  if (String(profile.service_type || "").trim()) chips.push(profile.service_type);
  if (enc.label) chips.push("编码 " + enc.label);
  if (pre.newline) chips.push("行尾 " + pre.newline);
  if (chips.length) card.appendChild(h("div", "env-chips", chips.join(" · ")));
  if ((pre.checks || []).length) {
    const counts = pre.counts || {};
    card.appendChild(h("div", "env-sum",
      `${pre.summary || "环境预检"}（通过 ${counts.ok || 0} · 警告 ${counts.warn || 0} · `
      + `未通过 ${counts.fail || 0}${counts.unknown ? " · 待目标机确认 " + counts.unknown : ""}）`));
    const list = h("div", "env-check-list");
    (pre.checks || []).forEach((c) => {
      if (c.status === "ok" || c.status === "skip") return;  // 卡片只列要人看的
      const row = h("div", "env-check " + (c.status || ""));
      row.appendChild(h("span", "env-ico", ENV_STATUS_ICONS[c.status] || "·"));
      const body = h("div", "env-check-body");
      body.appendChild(h("span", "env-check-label", c.label || c.id));
      body.appendChild(h("span", "env-check-detail", c.detail || ""));
      row.appendChild(body);
      list.appendChild(row);
    });
    if (list.children.length) card.appendChild(list);
  }
  const bits = [];
  (profile.components || []).forEach((c) => bits.push(
    "组件 " + (c.name || "?")
    + (c.base_url ? " " + c.base_url : (c.port ? " 端口 " + c.port : ""))
    + (c.restart ? "（重启：" + c.restart + "）" : "")));
  (profile.databases || []).forEach((d) => bits.push(
    "数据库 " + (d.name || "?") + (d.kind ? " " + d.kind : "")
    + (d.host ? " @" + d.host : "") + (d.port ? ":" + d.port : "")
    + (d.charset ? " charset=" + d.charset : "")));
  const scope = profile.change_scope || {};
  if (scope.branch || scope.base_ref || scope.head_ref) {
    bits.push("变更范围 " + [scope.branch, scope.base_ref && (scope.base_ref + ".." + (scope.head_ref || "HEAD"))]
      .filter(Boolean).join(" "));
  }
  if ((profile.prohibitions || []).length || (profile.banned_tools || []).length) {
    bits.push("禁止事项 " + (profile.prohibitions || []).length + " 条"
      + ((profile.banned_tools || []).length ? "（禁调用 " + profile.banned_tools.join("/") + "）" : ""));
  }
  if (bits.length) {
    const box = h("div", "env-bits");
    bits.forEach((b) => box.appendChild(h("div", "env-bit", "· " + b)));
    card.appendChild(box);
  }
  feedAppend(card);
}

/* ── 沉淀 Checklist（用例 → 业务清单入库）────────────── */

const REL_DIR_RE = /^[A-Za-z0-9][A-Za-z0-9_-]*(\/[A-Za-z0-9][A-Za-z0-9_-]*)*$/;

/* 业务类型选择区（沉淀 / 文档导入 / 手写清单三种弹窗共用）：
   已有业务下拉（含子业务/条目数）或新建（英文目录 / 中文名 / 路由描述） */
function bizSectionEl(tree, rootLabel) {
  const bizSec = h("div", "dl-sec");
  bizSec.appendChild(h("h4", null, "业务类型（清单将登记到该目录）"));
  const sel = h("select", "dl-select");
  sel.appendChild(new Option("— 选择已有业务 —", ""));
  (tree || []).forEach((biz) => {
    sel.appendChild(new Option(`${biz.rel_dir} · ${biz.name}${biz.item_count ? `（${biz.item_count} 条）` : "（空）"}`, biz.rel_dir));
    (biz.children || []).forEach((sub) => {
      sel.appendChild(new Option(`  ↳ ${sub.rel_dir} · ${sub.name}${sub.item_count ? `（${sub.item_count} 条）` : "（空）"}`, sub.rel_dir));
    });
  });
  sel.appendChild(new Option("＋ 新建业务类型…", "__new__"));
  bizSec.appendChild(sel);
  const newWrap = h("div", "dl-new hidden");
  const dirIn = h("input", "dl-input mono");
  dirIn.placeholder = "英文目录名，如 refund 或 payment/chargeback";
  const nameIn = h("input", "dl-input");
  nameIn.placeholder = "业务中文名，如 退款子业务";
  const descIn = h("input", "dl-input");
  descIn.placeholder = "一句话路由描述：什么需求应路由到此（AI 也会辅助归纳）";
  newWrap.append(dirIn, nameIn, descIn);
  sel.onchange = () => newWrap.classList.toggle("hidden", sel.value !== "__new__");
  bizSec.appendChild(newWrap);
  if (rootLabel) bizSec.appendChild(h("div", "dl-root mono", "TC-CHECKLIST：" + rootLabel));
  return { bizSec, sel };
}

/* 从弹窗表单收集业务归属：{business} 或 {err} */
function collectBusiness(tree, formEl) {
  const sel = formEl.querySelector(".dl-select");
  if (sel.value === "__new__") {
    const [dirIn, nameIn, descIn] = formEl.querySelectorAll(".dl-new .dl-input");
    const rel = dirIn.value.trim();
    if (!REL_DIR_RE.test(rel)) {
      return { err: "业务目录名非法：限英文/数字/连字符，可用 / 表示子业务（如 refund 或 payment/chargeback）" };
    }
    return { business: { rel_dir: rel, name: nameIn.value.trim(), description: descIn.value.trim() } };
  }
  if (sel.value) {
    const meta = (tree || []).flatMap((b) => [b, ...(b.children || [])]).find((x) => x.rel_dir === sel.value);
    return { business: { rel_dir: sel.value, name: meta?.name || "" } };
  }
  return { err: "请先选择业务类型，或新建一个" };
}

async function fetchChecklistTree() {
  const treeData = { root: "", tree: [] };
  try {
    const data = await api(`/api/sessions/${S.tid}/checklist-tree`);
    treeData.tree = data.tree || [];
    treeData.root = data.root || "";
  } catch { /* 库树拉取失败不阻塞：仍可新建业务 */ }
  return treeData;
}

async function openDistill(report, preselectIds = null) {
  const cases = (report.test_cases || []).filter((c) => c && c.case_id);
  if (!cases.length || !S.tid) return;
  S.distill = { report, cases, preview: null, formEl: null, prevEl: null, preselect: preselectIds };
  const treeData = await fetchChecklistTree();
  S.distill.tree = treeData.tree;
  S.distill.root = treeData.root;
  buildDistillBody();
  $("distillModal").classList.remove("hidden");
}

function closeDistill() {
  $("distillModal").classList.add("hidden");
  S.distill = null;
}

function buildDistillBody() {
  const d = S.distill;
  const body = $("distillBody");
  body.innerHTML = "";
  d.formEl = distillFormEl();
  d.prevEl = h("div");
  d.prevEl.classList.add("hidden");
  body.appendChild(d.formEl);
  body.appendChild(d.prevEl);
  distillShowForm(true);
}

function distillShowForm(form) {
  const d = S.distill;
  d.formEl.classList.toggle("hidden", !form);
  d.prevEl.classList.toggle("hidden", form);
  $("btnDistillGen").classList.toggle("hidden", !form);
  $("btnDistillBack").classList.toggle("hidden", form);
  $("btnDistillCommit").classList.toggle("hidden", form || !d.preview);
  $("distillHint").textContent = "";
}

function distillFormEl() {
  const d = S.distill;
  const wrap = h("div", "dl-form");

  // ── 业务类型 ──
  const { bizSec } = bizSectionEl(d.tree, d.root);
  wrap.appendChild(bizSec);

  // ── 用例勾选（有采纳集时只预勾选采纳的用例）──
  const pre = Array.isArray(d.preselect) ? d.preselect : null;
  const caseSec = h("div", "dl-sec");
  const caseHead = h("div", "dl-case-head");
  caseHead.appendChild(h("h4", null, pre
    ? `有效用例（${d.cases.length} · 已预勾选采纳的 ${pre.length} 条）`
    : `有效用例（${d.cases.length}）`));
  const allBtn = miniBtn("全选/清空", () => {
    const boxes = caseList.querySelectorAll("input");
    const target = ![...boxes].every((b) => b.checked);
    boxes.forEach((b) => { b.checked = target; });
  });
  caseHead.appendChild(allBtn);
  caseSec.appendChild(caseHead);
  const caseList = h("div", "dl-cases");
  d.cases.forEach((c) => {
    const row = h("label", "dl-case");
    const cb = h("input");
    cb.type = "checkbox";
    cb.checked = !pre || pre.includes(c.case_id);
    cb.value = c.case_id;
    row.appendChild(cb);
    row.appendChild(h("span", "mono", c.case_id));
    row.appendChild(h("span", "prio " + String(c.priority || "P2").toUpperCase(), String(c.priority || "P2").toUpperCase()));
    row.appendChild(h("span", "dl-case-title", c.title || "—"));
    caseList.appendChild(row);
  });
  caseSec.appendChild(caseList);
  wrap.appendChild(caseSec);
  return wrap;
}

function collectDistillRequest() {
  const d = S.distill;
  const biz = collectBusiness(d.tree, d.formEl);
  if (biz.err) return biz;
  const caseIds = [...d.formEl.querySelectorAll(".dl-cases input:checked")].map((b) => b.value);
  if (!caseIds.length) return { err: "至少勾选一条有效用例" };
  return { business: biz.business, case_ids: caseIds };
}

async function genDistill() {
  const req = collectDistillRequest();
  if (req.err) { $("distillHint").textContent = req.err; return; }
  const btn = $("btnDistillGen");
  btn.disabled = true;
  btn.textContent = "✦ 归纳中…";
  $("distillHint").textContent = "";
  try {
    const preview = await api(`/api/sessions/${S.tid}/checklist/distill`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(req),
    });
    S.distill.preview = preview;
    renderDistillPreviewInto(S.distill.prevEl, preview);
    distillShowForm(false);
  } catch (err) {
    $("distillHint").textContent = "归纳失败：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "✦ 生成预览";
  }
}

/* 双栏预览（scenario.md / checklist.md）：沉淀、导入、手写三种弹窗共用 */
function renderDistillPreviewInto(el, p) {
  el.innerHTML = "";
  const head = h("div", "dl-pv-head");
  head.appendChild(h("span", "dl-mode", p.mode === "merge" ? "合并模式（保留已有条目并去重）" : "新建模式"));
  head.appendChild(h("span", "mono", p.case_count
    ? `${p.rel_dir} · ${p.case_count} 条用例`
    : `${p.rel_dir}`));
  el.appendChild(head);
  if (p.merge_notes) el.appendChild(h("div", "dl-notes", "合并说明：" + p.merge_notes));
  const grid = h("div", "dl-pv-grid");
  [["scenario.md（路由标签）", p.scenario_md], ["checklist.md（检查清单）", p.checklist_md]].forEach(([title, md]) => {
    const box = h("div", "dl-pv-box");
    box.appendChild(h("h4", null, title));
    const pre = h("pre", "dl-pv-pre mono", md);
    box.appendChild(pre);
    grid.appendChild(box);
  });
  el.appendChild(grid);
}

async function commitPreview(modalHintId, preview) {
  await api(`/api/sessions/${S.tid}/checklist/commit`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      rel_dir: preview.rel_dir,
      scenario_md: preview.scenario_md,
      checklist_md: preview.checklist_md,
    }),
  });
}

async function commitDistill() {
  const d = S.distill;
  if (!d?.preview) return;
  const btn = $("btnDistillCommit");
  btn.disabled = true;
  try {
    await commitPreview("distillHint", d.preview);
    toast("已登记到 TC-CHECKLIST", `${d.preview.rel_dir}/checklist.md（下次生成自动路由可用）`, null,
      { label: "☰ 查看", onClick: () => openLibraryDrawerAt(d.preview.rel_dir) });
    closeDistill();
  } catch (err) {
    $("distillHint").textContent = "写入失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

/* ── 手写 Checklist 入库（AI 规范化 + 去重）──────────── */

async function openManualModal() {
  if (!S.tid) return;
  const treeData = await fetchChecklistTree();
  S.manual = { preview: null, formEl: null, prevEl: null, tree: treeData.tree, root: treeData.root };
  buildManualBody();
  $("manualModal").classList.remove("hidden");
}

function closeManualModal() {
  $("manualModal").classList.add("hidden");
  S.manual = null;
}

function buildManualBody() {
  const d = S.manual;
  const body = $("manualBody");
  body.innerHTML = "";
  d.formEl = manualFormEl();
  d.prevEl = h("div");
  d.prevEl.classList.add("hidden");
  body.append(d.formEl, d.prevEl);
  manualShowForm(true);
}

function manualShowForm(form) {
  const d = S.manual;
  d.formEl.classList.toggle("hidden", !form);
  d.prevEl.classList.toggle("hidden", form);
  $("btnManualGen").classList.toggle("hidden", !form);
  $("btnManualBack").classList.toggle("hidden", form);
  $("btnManualCommit").classList.toggle("hidden", form || !d.preview);
  $("manualHint").textContent = "";
}

function manualFormEl() {
  const d = S.manual;
  const wrap = h("div", "dl-form");
  const { bizSec } = bizSectionEl(d.tree, d.root);
  wrap.appendChild(bizSec);
  const sec = h("div", "dl-sec");
  sec.appendChild(h("h4", null, "清单内容（markdown）"));
  const ta = h("textarea", "dl-input manual-text");
  ta.rows = 12;
  ta.placeholder = "## 正向\n- [P0] 正常下单并用可用余额完成支付，订单状态流转为已支付\n\n## 反向\n- [P0] 余额不足时支付被拒绝并给出明确提示，不产生脏订单\n\n## 边界值\n- [P1] 恰好等于订单金额的余额可支付成功\n\n（合法分节：正向/反向/边界值/等价类/状态流转/场景法/安全/性能；条目格式 - [P0/P1/P2] 可验证的一句话检查点）";
  sec.appendChild(ta);
  wrap.appendChild(sec);
  wrap.appendChild(h("p", "cl-hint", "不必严格符合规范：AI 会把内容归一到 8 分节与 P0-P2 优先级，并去除与已有清单重复的条目。"));
  return wrap;
}

async function genManual() {
  const d = S.manual;
  const biz = collectBusiness(d.tree, d.formEl);
  if (biz.err) { $("manualHint").textContent = biz.err; return; }
  const ta = d.formEl.querySelector(".manual-text");
  if (!ta.value.trim()) { $("manualHint").textContent = "请先写点清单内容"; return; }
  const btn = $("btnManualGen");
  btn.disabled = true;
  btn.textContent = "✦ 规范化中…";
  $("manualHint").textContent = "";
  try {
    const preview = await api(`/api/sessions/${S.tid}/checklist/distill`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: "manual", text: ta.value, business: biz.business }),
    });
    d.preview = preview;
    renderDistillPreviewInto(d.prevEl, preview);
    manualShowForm(false);
  } catch (err) {
    $("manualHint").textContent = "规范化失败：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "✦ 规范化预览";
  }
}

async function commitManual() {
  const d = S.manual;
  if (!d?.preview) return;
  const btn = $("btnManualCommit");
  btn.disabled = true;
  try {
    await commitPreview("manualHint", d.preview);
    toast("手写清单已入库", `${d.preview.rel_dir}/checklist.md（下次生成自动路由可用）`, null,
      { label: "☰ 查看", onClick: () => openLibraryDrawerAt(d.preview.rel_dir) });
    closeManualModal();
  } catch (err) {
    $("manualHint").textContent = "写入失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

/* ── 会话 ────────────────────────────────────────────── */

async function refreshSessions() {
  try {
    const data = await api("/api/sessions");
    S.sessions = data;
    const gateCount = data.filter((s) => s.gate).length;
    const badge = $("gateCount");
    badge.textContent = String(gateCount);
    badge.classList.toggle("hidden", !gateCount);
    const tc = $("taskCount");
    tc.textContent = data.length ? String(data.length) : "";
    tc.classList.toggle("hidden", !data.length);
    if (S.view === "workbench") renderWorkbench();
    if (S.view === "tasks") renderTaskList();
    if (S.view === "task") renderTaskHeader();
  } catch {
    if (S.view === "workbench") $("wbSub").textContent = "任务列表加载失败";
    if (S.view === "tasks") $("tasksSub").textContent = "任务列表加载失败";
  }
}

const STATUS_TEXT = { running: "运行中", resumable: "可继续", done: "已完成", active: "待输入" };
function sessStatusText(s) {
  if (s.status === "waiting_gate") return s.gate === "requirement_review" ? "待确认" : "待验收";
  return STATUS_TEXT[s.status] || "待输入";
}
function sessBindingParts(s) {
  const parts = [];
  if (s.environment_name || s.environment_id) parts.push("环境 " + (s.environment_name || s.environment_id));
  (s.code_repos || []).forEach((r) => {
    const name = r.name || r.repo_id;
    if (name) parts.push(name + (r.branch ? "@" + r.branch : ""));
  });
  return parts;
}
function fmtShortTime(iso) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function leaveTaskSurface() {
  stopEvents();
  closeDocDrawer();
  closeLibDrawer();
  $("gateModal").classList.add("hidden");
  $("gatePill").classList.add("hidden");
  S.gate = null;
  setRunning(false);
  closeSidebar();
}

function setView(view) {
  S.view = view;
  const isTask = view === "task";
  const map = {
    workbench: "workbenchView",
    tasks: "tasksView",
    assets: "assetsView",
    notebook: "notebookView",
    env: "envView",
  };
  Object.entries(map).forEach(([v, id]) => $(id).classList.toggle("hidden", view !== v));
  $("taskHeader").classList.toggle("hidden", !isTask);
  $("feed").classList.toggle("hidden", !isTask);
  $("composer").classList.toggle("hidden", !isTask);
  $("stepper").classList.toggle("hidden", !isTask);
  $("flowbar").hidden = !isTask || !S.running;
  const navs = { workbench: "navWorkbench", tasks: "navTasks", assets: "navAssets", notebook: "navNotebook", env: "navEnv" };
  Object.entries(navs).forEach(([v, id]) => $(id).classList.toggle("active", view === v));
  if (isTask) renderTaskHeader();
}

function showWorkbench() {
  leaveTaskSurface();
  setView("workbench");
  renderWorkbench();
  refreshSessions();
  refreshWorkbenchPanels();
}

function showTasksPage() {
  leaveTaskSurface();
  setView("tasks");
  renderTaskList();
  refreshSessions();
}

function wbTimeValue(iso) {
  const t = new Date(iso).getTime();
  return Number.isFinite(t) ? t : 0;
}

async function refreshWorkbenchPanels() {
  const wb = S.wb;
  if (wb.loading) return;
  wb.loading = true;
  try {
    const [libRes, caseRes, nbRes] = await Promise.allSettled([
      api("/api/library"),
      api("/api/case-library"),
      api("/api/notebooks"),
    ]);
    const assetRows = [];
    let checklistItems = 0;
    if (libRes.status === "fulfilled") {
      const tree = (libRes.value && libRes.value.tree) || [];
      const nodes = [];
      tree.forEach((biz) => { nodes.push(biz); (biz.children || []).forEach((sub) => nodes.push(sub)); });
      nodes.forEach((n) => {
        const count = Number(n.item_count || 0);
        checklistItems += count;
        assetRows.push({
          kind: "清单",
          title: n.name || n.rel_dir || "未命名业务",
          meta: [n.rel_dir || "", `${count} 条`],
          time: n.updated || "",
          go: () => openAssetsPage("checklist", n.rel_dir || ""),
        });
      });
    }
    let casesTotal = 0;
    if (caseRes.status === "fulfilled") {
      const d = caseRes.value || {};
      const threads = d.threads || [];
      const cases = d.cases || [];
      casesTotal = cases.length || threads.reduce((a, t) => a + Number(t.count || 0), 0);
      threads.forEach((t) => {
        assetRows.push({
          kind: "用例",
          title: t.thread_id || "未命名来源",
          meta: [`${Number(t.count || 0)} 条用例`, "跨会话用例库"],
          time: t.last_adopted_at || "",
          go: () => openAssetsPage("cases"),
        });
      });
    }
    assetRows.sort((a, b) => wbTimeValue(b.time) - wbTimeValue(a.time));
    const notes = [];
    let noteLines = 0;
    if (nbRes.status === "fulfilled") {
      const lines = (nbRes.value && nbRes.value.lines) || [];
      noteLines = lines.length;
      lines.forEach((line) => {
        (line.entries || []).forEach((e) => {
          notes.push({
            title: e.title || e.id || "未命名需求",
            meta: [
              line.name || line.id || "",
              NB_CHANGE_TYPES[e.change_type] || e.change_type || "新增",
              ...(e.has_plan ? ["方案"] : []),
            ],
            time: e.updated_at || e.created_at || "",
            go: () => openNotebookPage(line.id, e.id),
          });
        });
      });
    }
    notes.sort((a, b) => wbTimeValue(b.time) - wbTimeValue(a.time));
    wb.assets = assetRows;
    wb.checklistItems = checklistItems;
    wb.casesTotal = casesTotal;
    wb.notes = notes;
    wb.noteLines = noteLines;
    wb.loaded = true;
  } finally {
    wb.loading = false;
    if (S.view === "workbench") renderWorkbench();
  }
}

function wbPaged(key, items, size) {
  const pages = Math.max(1, Math.ceil(items.length / size));
  const page = Math.min(Math.max(1, S.wb.pages[key] || 1), pages);
  S.wb.pages[key] = page;
  return { page, pages, items: items.slice((page - 1) * size, page * size) };
}

function wbPager(key, total, paged) {
  const foot = h("div", "wb-pager");
  foot.appendChild(h("span", "wb-pager-total", `共 ${total} 条`));
  const nav = h("div", "wb-pager-nav");
  const turn = (n) => { S.wb.pages[key] = n; renderWorkbench(); };
  const prev = h("button", "wb-page-btn", "‹ 上一页");
  prev.type = "button";
  prev.disabled = paged.page <= 1;
  prev.onclick = () => turn(paged.page - 1);
  const pos = h("span", "wb-pager-pos", `${paged.page} / ${paged.pages}`);
  const next = h("button", "wb-page-btn", "下一页 ›");
  next.type = "button";
  next.disabled = paged.page >= paged.pages;
  next.onclick = () => turn(paged.page + 1);
  nav.append(prev, pos, next);
  foot.appendChild(nav);
  return foot;
}

function wbPanel(key, opts) {
  const total = opts.items.length;
  const paged = wbPaged(key, opts.items, opts.pageSize);
  const sec = h("section", "wb-section wb-panel");
  const head = h("div", "wb-sec-head");
  head.appendChild(h("h3", null, opts.title));
  head.appendChild(h("span", "count", String(total)));
  if (opts.hint) head.appendChild(h("span", "wb-sec-hint", opts.hint));
  if (opts.onMore) {
    const more = h("button", "wb-more", opts.moreLabel || "查看全部 →");
    more.type = "button";
    more.onclick = opts.onMore;
    head.appendChild(more);
  }
  sec.appendChild(head);
  const body = h("div", "wb-panel-body");
  if (opts.loading) {
    body.appendChild(h("div", "wb-empty", "加载中…"));
  } else if (!total) {
    body.appendChild(h("div", "wb-empty" + (opts.emptyGood ? " good" : ""), opts.emptyText));
  } else {
    const list = h("div", "wb-list");
    paged.items.forEach((item) => list.appendChild(opts.rowEl(item)));
    body.appendChild(list);
  }
  sec.appendChild(body);
  sec.appendChild(wbPager(key, total, paged));
  return sec;
}

function wbSimpleRow(item) {
  const row = h("div", "wb-row");
  row.setAttribute("role", "button");
  row.tabIndex = 0;
  const open = () => { if (typeof item.go === "function") item.go(); };
  row.onclick = open;
  row.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
  };
  if (item.kind) row.appendChild(h("span", "wb-tag", item.kind));
  const main = h("div", "wb-row-main");
  main.appendChild(h("div", "wb-row-title", item.title));
  const metaParts = (item.meta || []).filter(Boolean);
  if (metaParts.length) {
    const meta = h("div", "wb-row-meta");
    metaParts.forEach((p) => meta.appendChild(h("span", null, String(p))));
    main.appendChild(meta);
  }
  row.appendChild(main);
  const side = h("div", "wb-row-side");
  const t = fmtShortTime(item.time);
  if (t) side.appendChild(h("span", "wb-time", t));
  row.appendChild(side);
  return row;
}

function deleteSessionFromRow(s, btn) {
  if (!btn.classList.contains("confirm")) {
    btn.classList.add("confirm");
    btn.textContent = "确认删除";
    setTimeout(() => { btn.classList.remove("confirm"); btn.textContent = "删除"; }, 2600);
    return;
  }
  api(`/api/sessions/${s.thread_id}`, { method: "DELETE" })
    .then(() => {
      toast("已删除任务", s.title || s.thread_id);
      if (S.tid === s.thread_id) {
        S.tid = null;
        localStorage.removeItem("df-last-tid");
      }
      refreshSessions();
    })
    .catch((err) => toast("删除失败", err.message, "err"));
}

async function deleteSelectedTasks() {
  const ids = [...S.taskSel];
  if (!ids.length) return;
  if (!confirm(`确认删除选中的 ${ids.length} 个任务？删除后不可恢复。`)) return;
  const btn = $("taskBulkDel");
  btn.disabled = true;
  btn.textContent = "删除中…";
  try {
    const res = await api("/api/sessions/batch-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ thread_ids: ids }),
    });
    const failed = res.failed || [];
    res.deleted.forEach((tid) => S.taskSel.delete(tid));
    if (ids.includes(S.tid)) {
      S.tid = null;
      localStorage.removeItem("df-last-tid");
    }
    toast(
      failed.length ? `已删除 ${res.deleted.length} 个，失败 ${failed.length} 个` : `已删除 ${res.deleted.length} 个任务`,
      failed.length ? "运行中的任务需等流程结束或被跳过" : "",
      failed.length ? "err" : undefined,
    );
    await refreshSessions();
  } catch (err) {
    toast("批量删除失败", err.message, "err");
  } finally {
    renderTaskList();
  }
}

function wbTaskRow(s, opts = {}) {
  const row = h("div", "wb-row" + (opts.gate ? " gate" : ""));
  row.setAttribute("role", "button");
  row.tabIndex = 0;
  row.onclick = () => openSession(s.thread_id);
  row.onkeydown = (e) => {
    if (e.target !== row) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openSession(s.thread_id); }
  };
  if (opts.selectable) {
    const cb = h("input");
    cb.type = "checkbox";
    cb.checked = !!opts.selected;
    cb.title = "选择任务";
    cb.onclick = (e) => e.stopPropagation();
    cb.onkeydown = (e) => e.stopPropagation();
    cb.onchange = () => opts.onSelect(cb.checked);
    row.appendChild(cb);
  }
  const main = h("div", "wb-row-main");
  main.appendChild(h("div", "wb-row-title", s.title || "（未命名需求）"));
  const meta = h("div", "wb-row-meta");
  meta.appendChild(h("span", null, stageName(s.stage) || s.stage || "需求澄清"));
  sessBindingParts(s).forEach((p) => meta.appendChild(h("span", null, p)));
  main.appendChild(meta);
  row.appendChild(main);
  const side = h("div", "wb-row-side");
  const status = h("span", "sess-status st-" + (s.status || "active"), sessStatusText(s));
  side.appendChild(status);
  const t = fmtShortTime(s.updated_at);
  if (t) side.appendChild(h("span", "wb-time", t));
  if (opts.deletable) {
    const del = h("button", "wb-del", "删除");
    del.type = "button";
    del.title = "删除任务";
    del.onclick = (e) => { e.stopPropagation(); deleteSessionFromRow(s, del); };
    side.appendChild(del);
  }
  row.appendChild(side);
  return row;
}

function renderWorkbench() {
  const box = $("wbBody");
  if (!box) return;
  const wb = S.wb;
  const data = S.sessions || [];
  const byTimeDesc = (a, b) => wbTimeValue(b.updated_at) - wbTimeValue(a.updated_at);
  const todo = data
    .filter((s) => s.gate || s.status === "running" || s.status === "resumable")
    .slice().sort(byTimeDesc);
  const recentDone = data
    .filter((s) => !s.gate && s.status === "done")
    .slice().sort(byTimeDesc);
  const gates = data.filter((s) => s.gate).length;
  $("wbSub").textContent = `待处理门禁 ${gates} · 待我处理 ${todo.length} · 已完成 ${recentDone.length}`;
  box.innerHTML = "";
  const board = h("div", "wb-board");
  const mainCol = h("div", "wb-col wb-col-main");
  const sideCol = h("div", "wb-col wb-col-side");
  mainCol.appendChild(wbPanel("todo", {
    title: "待我处理",
    hint: "门禁 / 进行中 / 可继续",
    items: todo,
    pageSize: 6,
    loading: false,
    emptyText: "暂无待处理任务。停在需求确认、人工验收或等待继续时会出现在这里。",
    emptyGood: true,
    rowEl: (s) => wbTaskRow(s, { gate: !!s.gate }),
    onMore: showTasksPage,
    moreLabel: "全部任务 →",
  }));
  mainCol.appendChild(wbPanel("done", {
    title: "最近完成",
    hint: "按完成时间倒序",
    items: recentDone,
    pageSize: 4,
    loading: false,
    emptyText: "暂无已完成任务。",
    rowEl: (s) => wbTaskRow(s),
    onMore: () => { S.taskFilter = "done"; showTasksPage(); },
    moreLabel: "已完成任务 →",
  }));
  sideCol.appendChild(wbPanel("notes", {
    title: "需求记事本",
    hint: `业务线 ${wb.noteLines} 条`,
    items: wb.notes,
    pageSize: 3,
    loading: !wb.loaded,
    emptyText: "暂无需求条目。到「需求记事本」创建业务线与条目。",
    rowEl: wbSimpleRow,
    onMore: () => openNotebookPage(),
    moreLabel: "打开记事本 →",
  }));
  sideCol.appendChild(wbPanel("assets", {
    title: "清单与用例",
    hint: `清单 ${wb.checklistItems} 条 · 用例 ${wb.casesTotal} 条`,
    items: wb.assets,
    pageSize: 4,
    loading: !wb.loaded,
    emptyText: "暂无测试资产。可在「清单与用例」页沉淀清单或登记用例。",
    rowEl: wbSimpleRow,
    onMore: () => openAssetsPage(S.lib.tab === "cases" ? "cases" : "checklist"),
    moreLabel: "打开知识库 →",
  }));
  board.append(mainCol, sideCol);
  box.appendChild(board);
}

const TASK_FILTERS = [
  { key: "all", label: "全部" },
  { key: "waiting_gate", label: "待决策" },
  { key: "running", label: "运行中" },
  { key: "resumable", label: "可继续" },
  { key: "done", label: "已完成" },
  { key: "active", label: "待输入" },
];

function renderTaskList() {
  if (S.view !== "tasks") return;
  const data = S.sessions || [];
  $("tasksSub").textContent = `共 ${data.length} 个任务（按最近活动排序）`;
  const filtersBox = $("taskFilters");
  filtersBox.innerHTML = "";
  TASK_FILTERS.forEach((f) => {
    const count = f.key === "all" ? data.length : data.filter((s) => s.status === f.key).length;
    const btn = h("button", "tf-btn" + (S.taskFilter === f.key ? " active" : ""), `${f.label} ${count}`);
    btn.type = "button";
    btn.onclick = () => { S.taskFilter = f.key; renderTaskList(); };
    filtersBox.appendChild(btn);
  });
  const input = $("taskSearch");
  if (input.value !== S.taskQuery) input.value = S.taskQuery;
  const q = S.taskQuery.trim().toLowerCase();
  const list = data.filter((s) => {
    if (S.taskFilter !== "all" && s.status !== S.taskFilter) return false;
    if (!q) return true;
    const blob = [s.title, s.thread_id, stageName(s.stage), ...sessBindingParts(s)]
      .join(" ").toLowerCase();
    return blob.includes(q);
  });
  const box = $("tasksBody");
  box.innerHTML = "";
  const validIds = new Set(data.map((s) => s.thread_id));
  [...S.taskSel].forEach((tid) => { if (!validIds.has(tid)) S.taskSel.delete(tid); });
  const listIds = list.map((s) => s.thread_id);
  const picked = listIds.filter((tid) => S.taskSel.has(tid)).length;
  const selAll = $("taskSelAll");
  selAll.checked = !!listIds.length && picked === listIds.length;
  selAll.indeterminate = picked > 0 && picked < listIds.length;
  selAll.disabled = !listIds.length;
  selAll.onchange = () => {
    listIds.forEach((tid) => (selAll.checked ? S.taskSel.add(tid) : S.taskSel.delete(tid)));
    renderTaskList();
  };
  const bulkBtn = $("taskBulkDel");
  bulkBtn.disabled = !S.taskSel.size;
  bulkBtn.textContent = S.taskSel.size ? `删除选中 ${S.taskSel.size}` : "删除选中";
  if (!list.length) {
    box.appendChild(h("div", "wb-empty",
      data.length ? "没有匹配的任务，换个筛选或关键词试试。" : "暂无任务，点右上角「＋ 新建任务」开始。"));
    return;
  }
  list.forEach((s) => box.appendChild(wbTaskRow(s, {
    gate: !!s.gate,
    deletable: true,
    selectable: true,
    selected: S.taskSel.has(s.thread_id),
    onSelect: (on) => {
      if (on) S.taskSel.add(s.thread_id); else S.taskSel.delete(s.thread_id);
      renderTaskList();
    },
  })));
}

function renderTaskHeader() {
  if (!S.tid) {
    $("taskTitle").textContent = "新任务";
    $("taskMeta").innerHTML = "";
    $("taskGateBtn").classList.add("hidden");
    $("btnTaskDocs").classList.add("hidden");
    return;
  }
  $("btnTaskDocs").classList.remove("hidden");
  const meta = (S.sessions || []).find((s) => s.thread_id === S.tid);
  $("taskTitle").textContent = (meta && meta.title) || S.tid;
  const box = $("taskMeta");
  box.innerHTML = "";
  const statusText = S.gate
    ? (S.gate === "requirement_review" ? "待确认" : "待验收")
    : (S.stopped ? "可继续" : (S.stage === "done" ? "已完成" : (S.running ? "运行中" : "")));
  if (statusText) box.appendChild(h("span", "sess-status st-" + (S.gate ? "waiting_gate" : (S.running ? "running" : (S.stopped ? "resumable" : "done"))), statusText));
  box.appendChild(h("span", null, stageName(S.stage) || "需求澄清"));
  (meta ? sessBindingParts(meta) : []).forEach((p) => box.appendChild(h("span", null, p)));
  const btn = $("taskGateBtn");
  btn.classList.toggle("hidden", !S.gate);
  btn.textContent = S.gate === "human_review" ? "去处理人工验收" : "去处理需求确认";
}

/* ── 交付文档预览抽屉（任务详情内） ─────────────────── */

const DOC_FALLBACK_TABS = [
  { key: "summary", label: "老板摘要", filename: "SUMMARY.md" },
  { key: "spec", label: "设计方案", filename: "SPEC.md" },
  { key: "cases", label: "测试用例", filename: "CASES.md" },
  { key: "tasks", label: "任务清单", filename: "TASKS.md" },
];

function closeDocDrawer() {
  $("docDrawer").classList.add("hidden");
  $("docDrawer").classList.remove("fullscreen");
  $("btnDocFullscreen").classList.remove("on");
  $("btnDocFullscreen").title = "全屏查看";
  $("btnDocFullscreen").setAttribute("aria-label", "全屏查看");
  $("docScrim").classList.add("hidden");
}

function toggleDocFullscreen(force) {
  const el = $("docDrawer");
  const on = force !== undefined ? force : !el.classList.contains("fullscreen");
  el.classList.toggle("fullscreen", on);
  const btn = $("btnDocFullscreen");
  btn.classList.toggle("on", on);
  btn.title = on ? "退出全屏" : "全屏查看";
  btn.setAttribute("aria-label", on ? "退出全屏" : "全屏查看");
}

function renderDocTabs(active) {
  const tabs = $("docTabs");
  tabs.innerHTML = "";
  const docs = (S.docPayload && S.docPayload.docs) || DOC_FALLBACK_TABS;
  docs.forEach((d) => {
    const btn = h("button", "lib-tab" + (d.key === active ? " active" : ""), d.label || d.key);
    btn.type = "button";
    if (d.exists === false) btn.appendChild(h("span", "doc-tab-badge", "未生成"));
    btn.onclick = () => {
      S.docTab = d.key;
      renderDocTabs(d.key);
      renderDocContent(d.key);
    };
    tabs.appendChild(btn);
  });
}

function renderDocContent(key) {
  const body = $("docBody");
  body.innerHTML = "";
  const docs = (S.docPayload && S.docPayload.docs) || [];
  const d = docs.find((x) => x.key === key);
  if (!d || !d.exists) {
    const name = (d && d.filename) || (DOC_FALLBACK_TABS.find((x) => x.key === key) || {}).filename || "文档";
    body.appendChild(h("div", "doc-empty",
      `尚未生成 ${name}。流程推进到对应阶段后会自动同步；也可在导出条下载时生成。`));
    return;
  }
  body.appendChild(mdBlock(d.content));
}

async function loadDocs(key) {
  const body = $("docBody");
  const tid = S.tid;
  if (!tid) return;
  body.innerHTML = "";
  body.appendChild(h("div", "doc-empty", "加载交付文档…"));
  try {
    const data = await api(`/api/sessions/${tid}/docs`);
    if (S.tid !== tid) return;
    S.docPayload = data;
    const docs = data.docs || [];
    const wanted = docs.find((d) => d.key === key) ? key : ((docs.find((d) => d.exists) || docs[0] || {}).key || "summary");
    S.docTab = wanted;
    renderDocTabs(wanted);
    renderDocContent(wanted);
  } catch (err) {
    body.innerHTML = "";
    body.appendChild(h("div", "doc-empty", "交付文档加载失败：" + err.message));
  }
}

async function openDocDrawer(key) {
  if (!S.tid) return;
  closeLibDrawer();
  $("docScrim").classList.remove("hidden");
  $("docDrawer").classList.remove("hidden");
  S.docPayload = null;
  renderDocTabs(key || S.docTab);
  await loadDocs(key || S.docTab);
}

async function downloadCurrentDoc() {
  if (!S.tid) return;
  const docs = (S.docPayload && S.docPayload.docs) || [];
  const d = docs.find((x) => x.key === S.docTab) || DOC_FALLBACK_TABS.find((x) => x.key === S.docTab);
  if (!d) return;
  const key = d.key;
  const base = (d.filename || (key.toUpperCase() + ".md")).replace(/\.md$/i, "");
  try {
    const resp = await fetch(`/api/sessions/${S.tid}/export?format=${key}`);
    if (!resp.ok) { toast("导出失败", (await resp.text()).slice(0, 140), "err"); return; }
    download(`${base}-${S.tid}.md`, await resp.text(), "text/markdown;charset=utf-8");
    toast("已导出", d.label || base);
  } catch (err) {
    toast("导出失败", err.message, "err");
  }
}

async function openSession(tid) {
  // 换会话随时允许：旧会话若有 run 在推进，服务端会继续跑完，回来时按游标续看
  stopEvents();
  try {
    const snap = await api(`/api/sessions/${tid}`);
    resetFeed();
    // 先清掉上一状态的弹窗：回退/切会话后新状态可能没有挂起门禁，旧弹窗不能残留
    $("gateModal").classList.add("hidden");
    $("gatePill").classList.add("hidden");
    closeDocDrawer();
    S.docPayload = null;
    S.tid = tid;
    localStorage.setItem("df-last-tid", tid);
    setView("task");
    updateCfgBtn();
    S.gate = null; S.graph = null; S.report = null; S.scripts = null;
    S.stopped = false; S.stopping = false; S.stopSeen = false;
    S.history = [];
    S.adoptSel = new Set();
    S.exportAdoptedOnly = false;
    S.pendingDistill = null;
    S.distillPromptEl = null;
    S.noticeIds = new Set();
    S.lastSeq = Number(snap.last_seq || 0);
    const vals = snap.values || {};
    S.req = vals.requirement || {};
    S.adoptSel = new Set((vals.adopted_cases || []).filter(Boolean));
    // 先定模式与阶段：产物卡渲染依赖（测试卡的「＋ 添加用例」按阶段显隐）
    S.noCode = reqNoCode(vals.requirement);
    S.stage = snap.stage || "clarify";
    setView("task");
    // 先取回退锚点：气泡下方的「回到此处」要用锚点数据把消息定位到步骤
    await loadHistory();
    // 回放对话
    (vals.messages || []).forEach((m) => {
      const c = String(m.content || "").trim();
      if (!c) return;
      if (m.id) S.msgIds.add(m.id);
      if (m.type === "human") addUserMsg(c, m.id); else addAiMsg(c, null, m.id);
    });
    // 回放通知（载入回执/跳过清单等非对话信息，按 id 去重）
    (vals.notices || []).forEach(addNotice);
    // 回放产物
    if (vals.code_context?.length) renderContextCard(vals.code_context);
    if (vals.logic_graph) renderGraphCard(vals.logic_graph);
    if (vals.code_changes?.length) renderChangesCard(vals.code_changes);
    if (vals.test_report) renderTestCard(vals.test_report);
    if (vals.test_scripts) renderScriptsCard(vals.test_scripts);
    if (vals.env_profile && Object.keys(vals.env_profile).length) {
      renderEnvCard({ profile: vals.env_profile, preflight: vals.env_preflight });
    }
    // 画步骤条（模式与阶段已在回放前定好）
    setStep(stepIdxForStage(S.stage), false);
    if (S.stage === "done" && !(snap.next || []).length) setStep(6, false);
    // 挂起的门禁
    const next = snap.next || [];
    if (next.includes("requirement_review")) {
      // 需求确认门禁：载荷由服务端按 state.requirement 重算（interrupt 载荷不落 checkpoint）
      try {
        const r = await api(`/api/sessions/${tid}/requirement-review`);
        if (r.pending) openGate("requirement_review", r);
      } catch { /* 载荷重算失败不阻塞会话打开 */ }
    } else if (next.includes("review")) {
      const run = (vals.test_report || {}).run || {};
      openGate("human_review", {
        mode: S.noCode ? "no_code" : "with_code",
        code_changes: vals.code_changes || [],
        code_changes_count: (vals.code_changes || []).length,
        test_summary: {
          passed: run.passed ?? "—", failed: run.failed ?? "—",
          coverage_pct: run.coverage_pct ?? 0,
          case_count: (vals.test_report?.test_cases || []).length,
          executed: !!run.executed,
          skip_reason: run.skip_reason,
          duration_sec: run.duration_sec ?? 0,
          failure_count: (Number(run.failed) || 0) + (Number(run.errors) || 0),
        },
      });
    }
    addDivider(`已恢复会话 ${tid}`, stageName(S.stage), true);
    // 已完成且未「暂不」的会话：恢复时补一张沉淀建议卡（AI 归纳 / 手写 / 暂不）
    if (S.stage === "done" && vals.test_report && !vals.distill_dismissed && !(snap.next || []).length) {
      addDistillPrompt(vals.adopted_cases || []);
    }
    // 断线/误关浏览器恢复：服务端仍在推进 → 立即接上实时进度（历史由快照回放）
    if (snap.running) {
      S.stopped = false;
      setRunning(true);
      attachEvents();
      addSysLine("● 流程正在服务端推进，已接上实时进度", "ok");
    } else {
      setRunning(false);
      if (snap.resumable) {
        // 此前被用户终止停在半途：恢复「⏵ 继续」态（进度在 checkpoint，未丢）
        S.stopped = true;
        addSysLine("⏹ 流程此前被终止，停在半途 — 点输入框「⏵」从断点继续", "warn");
      }
    }
    refreshSessions();
    closeSidebar();
    updateComposer();
  } catch (err) {
    toast("打开会话失败", err.message, "err");
    if (S.tid === tid) {
      S.tid = null;
      localStorage.removeItem("df-last-tid");
      showEmptyState();
      updateComposer();
    }
  }
}

/* ── 步骤回退（time-travel）─────────────────────────── */

/* 顶部步骤条 → 代表性回退锚点（回退到该节点刚完成，重跑其下游） */
const STAGE_REVERT_NODE = {
  clarify: "clarify_extract", graph: "graph_generate",
  search: "code_search", code: "graph_render", test: "checklist_route_match", review: "test_run",
};

async function loadHistory() {
  if (!S.tid) { S.history = []; return; }
  try {
    const r = await api(`/api/sessions/${S.tid}/history`);
    S.history = r.steps || [];
  } catch { S.history = []; }
}

function anchorForNode(node) {
  return S.history.find((s) => s.node === node) || null;  // 列表新→旧，取最近一次
}

/* 步骤分隔线上的「⟲ 从此重来」按钮 */
function attachRevertBtn(d) {
  const btn = h("button", "revert-dot", "⟲ 从此重来");
  btn.title = "回退到该步骤刚完成的时点，重跑之后的流程";
  btn.onclick = (e) => {
    e.stopPropagation();
    openRevertForNode(d.dataset.node);
  };
  d.appendChild(btn);
}

/* 消息 → 回退目标：找到最早包含这条消息的锚点，再往前一步 =
   这条消息发出前的存档（回退后该消息及其之后作废、重新执行）。
   锚点是节点级存档，history 新→旧；「最早包含」= 从旧往新第一个命中的下标。 */
function revertTargetForMessage(msgId) {
  if (!msgId) return null;
  for (let i = S.history.length - 1; i >= 0; i--) {
    if (!(S.history[i].message_ids || []).includes(msgId)) continue;
    return S.history[i + 1] || null;  // +1 = 时间上更早一步；没有则无存档可回
  }
  return null;
}

/* 兜底：本轮实时发出的用户气泡还没有服务端 id（消息写入 checkpoint 才有），
   按「第 k 条用户消息 ↔ 第 k 个 compress_messages 锚点」的位置关系定位。 */
function ordinalUserTarget(msgEl) {
  const idx = [...document.querySelectorAll("#feed .msg.me")].indexOf(msgEl);
  if (idx < 0) return null;
  const compressAnchors = [...S.history].filter((s) => s.node === "compress_messages").reverse();
  const turn = compressAnchors[idx];
  if (!turn) return null;
  const i = S.history.findIndex((s) => s.checkpoint_id === turn.checkpoint_id);
  return S.history[i + 1] || null;
}

function messageRevertTarget(m) {
  return revertTargetForMessage(m?.dataset?.msgId) || ordinalUserTarget(m);
}

/* 气泡下方的「⟲ 回到此处」 */
function revertToMessage(m, isUser) {
  if (S.running) { toast("流程推进中", "等当前步骤暂停后再回退", "err"); return; }
  const target = messageRevertTarget(m);
  if (!target) {
    toast("这条消息之前没有可回退的存档",
      isUser ? "可用「编辑重发」把内容放回输入框继续" : "请在更靠后的对话位置回退",
      "err");
    return;
  }
  openRevertModal(target, isUser ? {} : { notice: "这条回复将作废并重新生成。" });
}

function openRevertForNode(node) {
  const anchor = node && anchorForNode(node);
  if (!anchor) {
    toast("该步骤暂无可回退的存档", "流程还没执行到这一步，或存档尚未生成", "err");
    return;
  }
  openRevertModal(anchor);
}

async function openRevertModal(anchor, opts = {}) {
  if (!anchor) {
    toast("找不到可回退的存档点", "这条消息之前没有已落盘的步骤", "err");
    return;
  }
  if (S.running) {
    toast("流程推进中", "等当前步骤暂停（门禁或完成）后再回退", "err");
    return;
  }
  S.revertCheckpointId = anchor.checkpoint_id;
  S.rrEdits = {};
  const body = $("revertBody");
  body.innerHTML = "";
  const head = h("div", "rv-anchor");
  head.appendChild(h("b", null, `⟲ ${anchor.label || anchor.node}`));
  if (anchor.ts) head.appendChild(h("span", "mono", new Date(anchor.ts).toLocaleString()));
  body.appendChild(head);

  // 将作废并重跑的下游步骤（历史里比锚点更新的步骤，倒序展示 = 执行顺序）
  const i = S.history.findIndex((s) => s.checkpoint_id === anchor.checkpoint_id);
  const down = i >= 0 ? [...S.history.slice(0, i)].reverse() : [];
  const wrap = h("div", "rv-down");
  wrap.appendChild(h("div", "rv-down-title", down.length
    ? `以下 ${down.length} 步的产出将作废并重跑：`
    : "该步骤之后暂无已落盘的产出，确认后直接从这一步继续。"));
  if (down.length) {
    const ul = h("ul");
    down.forEach((s) => ul.appendChild(h("li", null, s.label || s.node)));
    wrap.appendChild(ul);
  }
  body.appendChild(wrap);

  // 需求就地编辑：改完随回退生效，下游按新需求执行（改需求重制图的关键入口）
  try {
    const rr = await api(`/api/sessions/${S.tid}/requirement-review`);
    if ((rr.fields || []).length) {
      const sec = h("div", "rv-req");
      sec.appendChild(h("div", "rv-req-title", "顺带修改需求（可选）— 只有改动的字段会覆盖："));
      sec.appendChild(gateRequirementBody(rr));
      body.appendChild(sec);
    }
  } catch { /* 需求载荷拉取失败不阻塞回退 */ }

  if (opts.notice) body.appendChild(h("p", "rr-hint", opts.notice));
  $("revertHint").textContent = "";
  $("revertModal").classList.remove("hidden");
}

async function submitRevert() {
  if (!S.tid || !S.revertCheckpointId) return;
  const btn = $("btnRevertGo");
  btn.disabled = true;
  try {
    const fields = Object.keys(S.rrEdits || {}).length ? S.rrEdits : null;
    const resp = await api(`/api/sessions/${S.tid}/revert`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ checkpoint_id: S.revertCheckpointId, fields }),
    });
    $("revertModal").classList.add("hidden");
    S.revertCheckpointId = null;
    toast("已回退",
      `回到「${resp.label || resp.node}」${fields ? `（需求已改 ${Object.keys(fields).length} 处）` : ""}`
      + (resp.restored ? ` · ${resp.restored}` : " · 下游将重跑"));
    // 按回退后的存档重建对话流；若续跑已开始，openSession 会自动接上实时进度
    await openSession(S.tid);
    if (S.pendingEdit) {
      $("chatInput").value = S.pendingEdit;
      S.pendingEdit = null;
      autoresize(); updateComposer();
      $("chatInput").focus();
    }
  } catch (err) {
    $("revertHint").textContent = "回退失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

/* 「编辑重发」：回退到这条消息发出前，并把原文放回输入框供修改后重发。 */
function editAndResend(msgEl, text) {
  if (S.running) {  // 门禁挂起 = 图已暂停，允许编辑；只有推进中才拦
    toast("流程推进中", "等当前步骤暂停后再编辑历史消息", "err");
    return;
  }
  const backToComposer = () => {
    $("chatInput").value = text;
    autoresize(); updateComposer();
    $("chatInput").focus();
  };
  const pre = messageRevertTarget(msgEl);
  if (!pre) {
    // 第一条消息之前没有存档点。发送通道被门禁/半途终止锁死时「直接发送」做不到，
    // 不把原文放回输入框误导——指到真实可用的回头路
    if (S.gate === "requirement_review") {
      toast("需求确认待决策", "在确认窗中直接修改字段，或「驳回，先补充需求」后重新描述", "err");
      return;
    }
    if (S.gate) {
      const t = GATE_REEDIT[S.gate];
      toast("门禁待决策，暂不能重发历史消息",
        `点右下角悬浮签回到门禁弹窗，用「${t ? t.label : "⟲ 从此重来"}」回退改需求；或先完成决策再编辑`, "err");
      return;
    }
    if (S.stopped && S.stage !== "done") {
      toast("流程终止在半途，暂不能重发历史消息",
        "先点输入框「⏵ 继续」跑完当前轮，或用步骤分隔线的「⟲ 从此重来」回退", "err");
      return;
    }
    backToComposer();
    toast("已放回输入框", "这条消息之前没有存档点；修改后直接发送即可");
    return;
  }
  S.pendingEdit = text;
  openRevertModal(pre, { notice: "回退到这条消息发出前；确认后原文会放回输入框，修改后重新发送。" });
}

/* ── 输入区 ──────────────────────────────────────────── */

function updateComposer() {
  const input = $("chatInput");
  const hint = $("composerHint");
  const send = $("btnSend");
  send.textContent = "↑";
  send.classList.remove("stop", "resume");
  send.setAttribute("aria-label", "发送");
  if (S.running) {
    // 提交之后发送键就地变终止键：点击 → stopRun（等当前节点边界生效）
    hint.textContent = S.stopping ? "正在终止…（等当前节点边界生效）" : "流程推进中 · 点 ■ 终止";
    send.textContent = "■";
    send.classList.add("stop");
    send.setAttribute("aria-label", "终止流程");
    send.disabled = false;
    input.disabled = true;
  } else if (S.gate) {
    hint.textContent = S.gate === "requirement_review"
      ? "需求确认待决策 — 请在确认窗中核对字段并确认或补充需求"
      : "人工验收待决策 — 评审抽屉内通过 / 请修改，或「⟲ 改需求重跑」回退改需求";
    send.disabled = true;
    input.disabled = true;
  } else if (S.stopped && S.stage !== "done") {
    hint.textContent = `流程已终止（停在 ${stageName(S.stage)}）· 点 ⏵ 从断点继续，已输入内容保留`;
    send.textContent = "⏵";
    send.classList.add("resume");
    send.setAttribute("aria-label", "从断点继续");
    send.disabled = false;
    input.disabled = false;
  } else if (!S.tid) {
    hint.textContent = "描述需求开始全链路 · Enter 发送 · ⚙ 运行配置 · ⇪ 导入文档";
    send.disabled = !input.value.trim();
    input.disabled = false;
  } else if (S.stage === "done") {
    hint.textContent = "全流程已完成 · 可导出产物，或点「＋ 新建任务」开启下一轮";
    send.disabled = true;
    input.disabled = false;
  } else {
    hint.textContent = S.stage === "clarify"
      ? "当前阶段：需求澄清 · 回答或补充，Enter 发送 · 可回复「头脑风暴」或「拷问」切换澄清方式"
      : `当前阶段：${stageName(S.stage)} · 回答或补充，Enter 发送`;
    send.disabled = !input.value.trim();
    input.disabled = false;
  }
}

function autoresize() {
  const t = $("chatInput");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, Math.round(window.innerHeight * 0.4)) + "px";
}

function sendChat() {
  const t = $("chatInput");
  const text = t.value.trim();
  if (!text || S.running || S.gate || S.stopped) return;
  if (!S.tid) { createAndStart(text); return; }  // 单一入口：无会话时发送 = 创建会话
  t.value = ""; autoresize();
  addUserMsg(text);
  setRunning(true);
  startRun({ op: "message", text });
}

/* composer 主按钮 / Enter 的统一入口：运行中 = 终止，半途终止态 = 继续，否则发送 */
function composerAction() {
  if (S.running) { stopRun(); return; }
  if (S.stopped && S.stage !== "done") { resumeRun(); return; }
  sendChat();
}

/* 终止当前推进：只置服务端停止标志，实际停止由 SSE 的 stopped 事件确认收尾 */
async function stopRun() {
  if (!S.tid || S.stopping) return;
  S.stopping = true;
  updateComposer();
  try {
    const resp = await fetch(`/api/sessions/${S.tid}/stop`, { method: "POST" });
    if (resp.status === 409) {
      // run 已自然结束（门禁/完成/错误）：stream_end 走正常收尾，无需终止
      toast("流程已暂停", "当前没有需要终止的推进");
      S.stopping = false; updateComposer();
      return;
    }
    if (!resp.ok) {
      let detail = "";
      try { detail = (await resp.text()).slice(0, 140); } catch { /* 忽略 */ }
      toast(`终止失败（HTTP ${resp.status}）`, detail || "服务返回错误", "err");
      S.stopping = false; updateComposer();
      return;
    }
    // 置位成功：保持运行态显示与 ■ 按钮，等 stopped → stream_end 落地
  } catch (err) {
    toast("连接中断", "与服务器的连接失败，请检查服务是否在运行", "err");
    S.stopping = false; updateComposer();
  }
}

/* 从断点继续（用户终止后的续跑）：stream(None) 恢复挂起节点 */
async function resumeRun() {
  if (!S.tid || S.running || S.gate) return;
  S.stopped = false;
  setRunning(true);
  try {
    const resp = await fetch(`/api/sessions/${S.tid}/resume`, { method: "POST" });
    if (resp.status === 409) {
      // 可能另一端已续跑/有门禁待决策：接上实时进度对齐（未运行则回放后自动归位）
      let detail = "";
      try { detail = (await resp.text()).slice(0, 140); } catch { /* 忽略 */ }
      toast("无法继续", detail || "服务返回 409", "err");
      attachEvents();
      return;
    }
    if (!resp.ok) {
      let detail = "";
      try { detail = (await resp.text()).slice(0, 140); } catch { /* 忽略 */ }
      toast(`继续失败（HTTP ${resp.status}）`, detail || "服务返回错误", "err");
      setRunning(false);
      S.stopped = S.stage !== "done";
      updateComposer();
      return;
    }
  } catch (err) {
    toast("连接中断", "与服务器的连接失败，请检查服务是否在运行", "err");
    setRunning(false);
    S.stopped = S.stage !== "done";
    updateComposer();
    return;
  }
  attachEvents();
}

async function createAndStart(text) {
  try {
    const createBody = { set_fields: buildSetFields(), set_env: buildSetEnv() };
    const artVal = $("fArtifactsAuto") ? $("fArtifactsAuto").value : "";
    if (artVal) createBody.artifacts_auto = artVal === "1";
    const diaVal = $("fDiagramMode") ? $("fDiagramMode").value : "";
    if (diaVal) createBody.diagram_mode = diaVal;
    const envId = $("fEnvironment") ? $("fEnvironment").value : "";
    const repoBindings = collectEnvRepoBindings();
    if (envId) createBody.environment_id = envId;
    if (repoBindings.length) createBody.code_repos = repoBindings;
    const biz = $("fBusiness") ? $("fBusiness").value : "";
    if (biz) createBody.checklist_businesses = [biz];
    const nbRef = $("fNotebook") ? $("fNotebook").value : "";
    if (nbRef) createBody.notebook_ref = nbRef;
    const { thread_id } = await api("/api/sessions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(createBody),
    });
    S.tid = thread_id;
    localStorage.setItem("df-last-tid", thread_id);
    S.stage = "clarify";
    S.graph = null; S.report = null; S.gate = null; S.scripts = null;
    S.noticeIds = new Set();
    S.history = []; S.lastSeq = 0;
    $("chatInput").value = ""; autoresize();
    resetFeed();
    setStep(0, true);
    addUserMsg(text);
    setRunning(true);
    startRun({ op: "message", text });
    renderCfgChips();
    updateCfgBtn();
    refreshSessions();
    closeSidebar();
  } catch (err) {
    toast("创建会话失败", err.message, "err");
  }
}

/* ＋ 新会话：回到空态，等待 composer 输入（旧会话若有 run 在跑，服务端继续推进） */
function newSession() {
  stopEvents();
  setRunning(false);
  S.tid = null; S.gate = null; S.graph = null; S.report = null; S.scripts = null; S.stage = "clarify";
  S.history = []; S.lastSeq = 0; S.pendingEdit = null;
  S.stopped = false; S.stopping = false; S.stopSeen = false;
  S.noticeIds = new Set();
  localStorage.removeItem("df-last-tid");
  $("gateModal").classList.add("hidden");
  $("gatePill").classList.add("hidden");
  closeDocDrawer();
  S.docPayload = null;
  resetFeed();
  S.view = "task";
  setView("task");
  resetCfgForm();  // 新会话不继承上一单的运行配置（需要示例可点「✦ 示例配置」）
  loadEnvRepoOptions();
  loadBusinessOptions();
  loadNotebookOptions();
  showEmptyState();
  setStep(0, false);
  updateComposer();
  updateCfgBtn();
  refreshSessions();
  closeSidebar();
  $("chatInput").focus();
}

/* ── 部署环境 + 代码仓库选择（配置弹层里的绑定区）── */

function fillRepoSelect(sel, selected) {
  const prev = selected || sel.value || "";
  sel.innerHTML = "";
  sel.appendChild(new Option("选择仓库…", ""));
  (ENV_LIB.repos || []).forEach((r) => {
    sel.appendChild(new Option(`${r.name || r.id}（${r.id}）`, r.id));
  });
  if (prev && ![...sel.options].some((o) => o.value === prev)) {
    sel.appendChild(new Option(`${prev}（已删除/不存在）`, prev));
  }
  sel.value = prev;
}

function addEnvRepoRow(binding) {
  const wrap = $("envRepoRows");
  if (!wrap) return;
  const b = binding || {};
  const row = h("div", "env-repo-row");
  const repoSel = h("select", "dl-select env-repo-sel");
  fillRepoSelect(repoSel, b.repo_id || "");
  const srcSel = h("select", "dl-select env-repo-src");
  ["local", "git"].forEach((s) => srcSel.appendChild(new Option(s, s)));
  const branchIn = h("input", "dl-input env-repo-branch");
  branchIn.placeholder = "显式分支（git / 本地 Git 仓必填）";
  branchIn.value = b.branch || "";
  const syncDefaultSource = () => {
    if (row.dataset.sourceTouched) return;
    const repo = (ENV_LIB.repos || []).find((r) => r.id === repoSel.value);
    if (repo) srcSel.value = repo.local_path ? "local" : (repo.git_url ? "git" : "local");
  };
  srcSel.value = b.source || "local";
  srcSel.onchange = () => { row.dataset.sourceTouched = "1"; };
  repoSel.onchange = () => { row.dataset.sourceTouched = ""; syncDefaultSource(); };
  if (!b.repo_id) syncDefaultSource();
  row.append(repoSel, srcSel, branchIn, miniBtn("×", () => row.remove(), "移除该仓库"));
  wrap.appendChild(row);
}

function collectEnvRepoBindings() {
  const wrap = $("envRepoRows");
  if (!wrap) return [];
  return [...wrap.querySelectorAll(".env-repo-row")].map((row) => ({
    repo_id: row.querySelector(".env-repo-sel")?.value || "",
    source: row.querySelector(".env-repo-src")?.value || "local",
    branch: (row.querySelector(".env-repo-branch")?.value || "").trim(),
  })).filter((x) => x.repo_id);
}

async function loadEnvRepoOptions() {
  try {
    const [envRes, repoRes] = await Promise.all([
      api("/api/environments"),
      api("/api/repos"),
    ]);
    ENV_LIB.environments = envRes.environments || [];
    ENV_LIB.repos = repoRes.repos || [];
  } catch { /* 配置选项加载失败不阻塞页面 */ }
  const envSel = $("fEnvironment");
  if (envSel) {
    const cur = envSel.value;
    envSel.innerHTML = "";
    envSel.appendChild(new Option("不选择（沿用下方本地执行档案）", ""));
    (ENV_LIB.environments || []).forEach((e) => {
      envSel.appendChild(new Option(`${e.name || e.id}（${e.id}）`, e.id));
    });
    if (cur && ![...envSel.options].some((o) => o.value === cur)) {
      envSel.appendChild(new Option(`${cur}（已删除/不存在）`, cur));
    }
    envSel.value = cur;
  }
  const rowsWrap = $("envRepoRows");
  if (rowsWrap) {
    rowsWrap.querySelectorAll(".env-repo-row").forEach((row) => {
      const sel = row.querySelector(".env-repo-sel");
      if (sel) fillRepoSelect(sel, sel.value);
    });
  }
}

async function loadBusinessOptions() {
  const sel = $("fBusiness");
  if (!sel) return;
  const cur = sel.value;
  let tree = [];
  try {
    tree = (await api("/api/library")).tree || [];
  } catch { /* 选项加载失败不阻塞；保留“自动判断” */ }
  sel.innerHTML = "";
  sel.appendChild(new Option("自动判断（AI 按需求路由清单）", ""));
  (tree || []).forEach((biz) => {
    const opt = new Option(`${biz.rel_dir} · ${biz.name}${biz.has_checklist ? "" : "（无清单）"}`, biz.rel_dir);
    opt.disabled = !biz.has_checklist;
    sel.appendChild(opt);
    (biz.children || []).forEach((sub) => {
      const subOpt = new Option(`  ↳ ${sub.rel_dir} · ${sub.name}${sub.has_checklist ? "" : "（无清单）"}`, sub.rel_dir);
      subOpt.disabled = !sub.has_checklist;
      sel.appendChild(subOpt);
    });
  });
  if (cur && ![...sel.options].some((o) => o.value === cur)) {
    sel.appendChild(new Option(cur, cur));
  }
  sel.value = cur;
  syncNewTaskPickers();
}

function renderNotebookOptions(lines) {
  const sel = $("fNotebook");
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = "";
  sel.appendChild(new Option("不使用", ""));
  (lines || []).forEach((line) => {
    const entries = (line.entries || []).filter((e) => e.has_plan || e.has_note);
    if (!entries.length) return;
    const grp = document.createElement("optgroup");
    grp.label = line.name || line.id;
    entries.forEach((e) => {
      const opt = new Option(`${e.title || e.id}（${e.has_plan ? "方案" : "笔记"}）`, `${line.id}/${e.id}`);
      grp.appendChild(opt);
    });
    sel.appendChild(grp);
  });
  if (cur && ![...sel.options].some((o) => o.value === cur)) sel.appendChild(new Option(cur, cur));
  sel.value = cur;
  syncNewTaskPickers();
}

async function loadNotebookOptions() {
  try {
    const data = await api("/api/notebooks");
    NB.lines = data.lines || [];
    NB.root = data.root || "";
    renderNotebookOptions(NB.lines);
  } catch { /* 选项加载失败不阻塞新会话 */ }
}

async function applyNotebookSelection() {
  const sel = $("fNotebook");
  if (!sel) return;
  renderCfgChips();
  const val = sel.value;
  if (!val) return;
  const [lineId, entryId] = val.split("/");
  try {
    const r = await api(`/api/notebooks/lines/${encodeURIComponent(lineId)}/entries/${encodeURIComponent(entryId)}`);
    const e = r.entry || {};
    const text = String(e.plan || "").trim() || String(e.note || "").trim();
    if (!text) { toast("条目为空", "该条目没有方案或笔记内容", "err"); return; }
    $("chatInput").value = text;
    autoresize(); updateComposer();
    toast("已载入需求记事本", `${e.title || entryId} · ${String(e.plan || "").trim() ? "方案" : "原始笔记"}已填入输入框，可编辑后回车开始`);
  } catch (err) { toast("载入失败", err.message, "err"); }
}

/* ── 新建任务选择器：触发按钮同步 + 居中纸面搜索弹窗 ── */

function syncNewTaskPickers() {
  const setCard = (btnId, selId, fallback) => {
    const btn = $(btnId), sel = $(selId);
    if (!btn || !sel) return;
    const opt = sel.selectedOptions && sel.selectedOptions[0];
    const text = opt ? opt.textContent.trim() : fallback;
    const valEl = btn.querySelector(".nts-card-v");
    if (valEl) valEl.textContent = text;
    btn.classList.toggle("set", !!sel.value);
    btn.title = `${text} · 点击选择（支持搜索）`;
  };
  setCard("btnPickEnvironment", "fEnvironment", "不选择（沿用下方本地执行档案）");
  setCard("btnPickBusiness", "fBusiness", "自动判断（AI 按需求路由清单）");
  setCard("btnPickNotebook", "fNotebook", "不使用");
}

function openPicker(cfg) {
  PICKER.options = cfg.options || [];
  PICKER.current = PICKER.options;
  PICKER.currentValue = cfg.current || "";
  PICKER.onPick = cfg.onPick || null;
  PICKER.emptyText = cfg.emptyText || "没有匹配项";
  PICKER.query = "";
  $("pickerTag").textContent = cfg.tag || "PICKER";
  $("pickerTitle").textContent = cfg.title || "选择";
  $("pickerSub").textContent = cfg.sub || "";
  $("pickerHint").textContent = cfg.hint || "输入关键词筛选 · 点击选中 · Enter 选第一项 · Esc 关闭";
  const search = $("pickerSearch");
  search.value = "";
  search.placeholder = cfg.placeholder || "搜索…";
  $("pickerModal").classList.remove("hidden");
  renderPickerList();
  setTimeout(() => search.focus(), 0);
}

function closePicker() {
  if ($("pickerModal")) $("pickerModal").classList.add("hidden");
  PICKER.onPick = null;
}

function renderPickerList() {
  const list = $("pickerList");
  if (!list) return;
  list.innerHTML = "";
  const q = PICKER.query.trim().toLowerCase();
  const filtered = PICKER.options.filter((o) => {
    if (!q) return true;
    return [o.label, o.group, o.meta, o.preview, o.value]
      .filter(Boolean).join("\n").toLowerCase().includes(q);
  });
  PICKER.current = filtered;
  if (!filtered.length) {
    list.appendChild(h("div", "picker-empty", PICKER.emptyText));
    return;
  }
  let lastGroup = null;
  filtered.forEach((opt) => {
    if (opt.group && opt.group !== lastGroup) list.appendChild(h("div", "picker-group", opt.group));
    lastGroup = opt.group || lastGroup;
    const btn = h("button", "picker-item"
      + (opt.value === PICKER.currentValue ? " active" : "")
      + (opt.disabled ? " disabled" : ""));
    btn.type = "button";
    btn.disabled = !!opt.disabled;
    const main = h("div", "picker-item-main");
    const top = h("div", "picker-item-top");
    top.appendChild(h("span", "picker-item-label", opt.label || opt.value || "（空）"));
    if (opt.badge) top.appendChild(h("span", "nb-badge", opt.badge));
    if (opt.value === PICKER.currentValue) top.appendChild(h("span", "nb-badge", "当前"));
    main.appendChild(top);
    if (opt.meta) main.appendChild(h("div", "picker-item-meta", opt.meta));
    if (opt.preview) main.appendChild(h("div", "picker-item-preview", opt.preview));
    btn.appendChild(main);
    if (opt.disabled) btn.appendChild(h("span", "picker-item-meta", "不可用"));
    btn.onclick = () => pickPickerOption(opt);
    list.appendChild(btn);
  });
}

function pickPickerOption(opt) {
  if (!opt || opt.disabled) return;
  const fn = PICKER.onPick;
  closePicker();
  if (fn) fn(opt.value, opt);
}

function pickFirstPickerOption() {
  const first = (PICKER.current || []).find((o) => !o.disabled);
  if (first) pickPickerOption(first);
}

async function openEnvironmentPicker() {
  const sel = $("fEnvironment");
  if (!sel) return;
  await loadEnvRepoOptions();
  const opts = [{
    value: "",
    label: "不选择",
    group: "默认",
    badge: "默认",
    meta: "沿用下方本地执行档案（可在 ⚙ 运行配置 中填写）",
  }];
  (ENV_LIB.environments || []).forEach((e) => {
    const tags = [e.kind, ...(e.platforms || []), ...(e.services || []), ...(e.apps || [])]
      .filter(Boolean).join(" / ");
    opts.push({
      value: e.id,
      label: e.name || e.id,
      group: "部署环境",
      badge: e.kind || "",
      meta: [e.id, tags].filter(Boolean).join(" · "),
    });
  });
  if (sel.value && !(ENV_LIB.environments || []).some((e) => e.id === sel.value)) {
    opts.push({ value: sel.value, label: sel.value, group: "部署环境", meta: "已删除/不存在" });
  }
  openPicker({
    tag: "ENVIRONMENT",
    title: "选择部署环境",
    sub: "全局环境文档库中的部署环境（在顶栏「🌐 环境」中管理）",
    placeholder: "搜索部署环境（名称 / id / 平台 / 服务）…",
    current: sel.value,
    options: opts,
    emptyText: "没有匹配的部署环境",
    onPick: (value) => {
      sel.value = value;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
      renderCfgChips();
    },
  });
}

function openBusinessPicker() {
  const sel = $("fBusiness");
  if (!sel) return;
  const opts = [...sel.options].map((o) => {
    const raw = o.textContent.trim();
    return {
      value: o.value,
      label: raw.replace(/^↳\s*/, ""),
      disabled: o.disabled,
      badge: o.value === "" ? "默认" : "",
    };
  });
  openPicker({
    tag: "BUSINESS",
    title: "选择业务类型",
    sub: "从清单库选业务类型加载检查清单；不选则由 AI 按需求自动判断",
    placeholder: "搜索业务类型（rel_dir / 名称）…",
    current: sel.value,
    options: opts,
    emptyText: "没有匹配的业务类型",
    onPick: (value) => {
      sel.value = value;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
      renderCfgChips();
    },
  });
}

async function openNotebookPicker() {
  const sel = $("fNotebook");
  if (!sel) return;
  await loadNotebookOptions();
  const opts = [{ value: "", label: "不使用", group: "默认", badge: "默认" }];
  (NB.lines || []).forEach((line) => {
    (line.entries || []).filter((e) => e.has_plan || e.has_note).forEach((e) => {
      opts.push({
        value: `${line.id}/${e.id}`,
        label: e.title || e.id,
        group: line.name || line.id,
        badge: e.has_plan ? "方案" : "笔记",
        meta: [fmtShortTime(e.created_at), NB_CHANGE_TYPES[e.change_type] || e.change_type].filter(Boolean).join(" · "),
        preview: e.preview || "",
      });
    });
  });
  const hasEntries = opts.length > 1;
  openPicker({
    tag: "NOTEBOOK",
    title: "选择需求记事本条目",
    sub: "选中有方案注入方案，否则注入原始笔记；选中后填入输入框可编辑",
    placeholder: "搜索业务线 / 条目标题 / 笔记内容…",
    current: sel.value,
    options: opts,
    emptyText: hasEntries ? "没有匹配的需求条目" : "还没有可用的需求条目（先到需求记事本创建）",
    hint: hasEntries ? "点击选中即填入输入框 · Enter 选第一项 · Esc 关闭" : "可先到左侧「需求记事本」新建业务线与条目",
    onPick: (value) => {
      sel.value = value;
      if (value) applyNotebookSelection();
      else renderCfgChips();
    },
  });
}

/* 测试环境档案（可选）→ --set-env 同款 key=value 列表；禁止事项里提到 PowerShell
   会同时写入禁止调用工具（powershell/pwsh），与服务端的硬拦截口径一致 */
function buildSetEnv() {
  const env = [];
  const platform = $("fEnvPlatform").value;
  if (platform) env.push(`platform=${platform}`);
  const access = $("fEnvAccess").value;
  if (access) env.push(`access=${access}`);
  const deploy = $("fEnvDeploy").value;
  if (deploy) env.push(`deploy_form=${deploy}`);
  const enc = $("fEnvEncoding").value;
  if (enc) env.push(`encoding=${enc}`);
  const dbs = $("fEnvDbs").value.trim();
  if (dbs) env.push(`databases=${dbs}`);  // k=v 行文本，服务端按字段类型解析
  const prohib = $("fEnvProhib").value.split("\n").map((x) => x.trim()).filter(Boolean);
  if (prohib.length) {
    env.push(`prohibitions=${JSON.stringify(prohib)}`);
    const banned = new Set();
    prohib.forEach((p) => {
      if (/powershell|pwsh/i.test(p)) { banned.add("powershell"); banned.add("pwsh"); }
    });
    if (banned.size) env.push(`banned_tools=${JSON.stringify([...banned])}`);
  }
  return env;
}

function buildSetFields() {
  const fields = [];
  const root = $("fRoot").value.trim();
  if (root && root !== ".") fields.push(`project_root=${root}`);
  const mods = tagValues($("tagModules"));
  if (mods.length) fields.push(`target_modules=${JSON.stringify(mods)}`);
  const edges = tagValues($("tagEdges"));
  if (edges.length) fields.push(`edge_cases=${JSON.stringify(edges)}`);
  const acc = tagValues($("tagAccept"));
  if (acc.length) fields.push(`acceptance_criteria=${JSON.stringify(acc)}`);
  const ctx = $("fCtx").value.trim();
  if (ctx) fields.push(`project_context=${ctx}`);
  const ioIn = $("fIoIn").value.trim(), ioOut = $("fIoOut").value.trim();
  if (ioIn || ioOut) fields.push(`io_constraints=${JSON.stringify({ input: ioIn, output: ioOut })}`);
  return fields;
}

function resetFeed() {
  const feed = $("feed");
  feed.innerHTML = "";
  const inner = h("div", "feed-inner");
  feed.appendChild(inner);
  S.autoScroll = true;
  liveClearAll();
  S.msgIds = new Set();
  S.stage = "clarify";
  S.noCode = false;
  S.exportAdoptedOnly = false;
  setStep(0, false);
}

/* 空态引导（无活动会话时） */
function showEmptyState() {
  if (S.tid || $("feedEmpty")) return;
  const d = h("div", "feed-empty");
  d.id = "feedEmpty";
  d.appendChild(h("div", "fe-mark"));
  d.appendChild(h("h2", null, "从一段需求，到一组测试场景"));
  d.appendChild(h("p", null, "CaseCraft 会澄清需求、生成可机读逻辑图与测试场景；提供项目代码时还会检索代码、生成代码并真实执行测试，不提供代码则直接基于需求设计端到端测试用例。关键节点由你把关。在下方输入框描述需求即可开始。"));
  const ol = h("ol", "fe-steps");
  [["01", "输入需求，回答 AI 追问"], ["02", "评审逻辑图，通过或驳回"], ["03", "验收产物，导出测试场景"]]
    .forEach(([n, t]) => {
      const li = h("li");
      li.appendChild(h("b", null, n));
      li.appendChild(document.createTextNode(t));
      ol.appendChild(li);
    });
  d.appendChild(ol);
  const actions = h("div", "fe-actions");
  const btn = h("button", "chip-btn", "✦ 用示例需求试试");
  btn.id = "feSample";
  btn.onclick = () => { fillSample(); $("chatInput").focus(); };
  actions.appendChild(btn);
  d.appendChild(actions);
  feedInner().appendChild(d);
}

/* ── 运行配置弹层 + 配置 chips ───────────────────────── */

/* 默认 = 全空：预填示例值会把计算器字段合进任意需求（澄清合并「已有值优先」，
   用户没提到的字段永远保留旧值 → 制图被带偏与输入无关）。示例请点「✦ 示例配置」。 */
const CFG_DEFAULTS = {
  fRoot: ".", fCtx: "", fIoIn: "", fIoOut: "",
  fArtifactsAuto: "", fDiagramMode: "", fEnvironment: "", fBusiness: "", fNotebook: "",
  fEnvPlatform: "", fEnvAccess: "", fEnvDeploy: "", fEnvEncoding: "", fEnvDbs: "",
  fEnvProhib: "",
};

/* 把配置表单重置回默认（新会话 = 干净配置，避免上一单的配置悄悄带进下一单） */
function resetCfgForm() {
  $("fRoot").value = CFG_DEFAULTS.fRoot;
  $("fCtx").value = CFG_DEFAULTS.fCtx;
  $("fIoIn").value = CFG_DEFAULTS.fIoIn;
  $("fIoOut").value = CFG_DEFAULTS.fIoOut;
  $("fArtifactsAuto").value = CFG_DEFAULTS.fArtifactsAuto;
  $("fDiagramMode").value = CFG_DEFAULTS.fDiagramMode;
  $("fEnvironment").value = CFG_DEFAULTS.fEnvironment;
  $("fBusiness").value = CFG_DEFAULTS.fBusiness;
  if ($("fNotebook")) $("fNotebook").value = CFG_DEFAULTS.fNotebook;
  if ($("envRepoRows")) $("envRepoRows").innerHTML = "";
  $("fEnvPlatform").value = CFG_DEFAULTS.fEnvPlatform;
  $("fEnvAccess").value = CFG_DEFAULTS.fEnvAccess;
  $("fEnvDeploy").value = CFG_DEFAULTS.fEnvDeploy;
  $("fEnvEncoding").value = CFG_DEFAULTS.fEnvEncoding;
  $("fEnvDbs").value = CFG_DEFAULTS.fEnvDbs;
  $("fEnvProhib").value = CFG_DEFAULTS.fEnvProhib;
  initTags($("tagModules"), []);
  initTags($("tagEdges"), []);
  initTags($("tagAccept"), []);
  renderCfgChips();
}

function cfgGroups() {
  const mods = tagValues($("tagModules"));
  const edges = tagValues($("tagEdges"));
  const acc = tagValues($("tagAccept"));
  const root = $("fRoot").value.trim();
  const ctx = $("fCtx").value.trim();
  const ioIn = $("fIoIn").value.trim(), ioOut = $("fIoOut").value.trim();
  const groups = [];
  if (root && root !== ".") groups.push({ key: "root", label: `project_root=${root}`, clear: () => { $("fRoot").value = "."; } });
  if (mods.length) groups.push({ key: "mods", label: `目标模块 ${mods.length}`, clear: () => initTags($("tagModules"), []) });
  if (edges.length) groups.push({ key: "edges", label: `边界场景 ${edges.length}`, clear: () => initTags($("tagEdges"), []) });
  if (acc.length) groups.push({ key: "acc", label: `验收标准 ${acc.length}`, clear: () => initTags($("tagAccept"), []) });
  if (ctx && ctx !== CFG_DEFAULTS.fCtx) groups.push({ key: "ctx", label: `背景：${ctx.slice(0, 14)}${ctx.length > 14 ? "…" : ""}`, clear: () => { $("fCtx").value = CFG_DEFAULTS.fCtx; } });
  if ((ioIn && ioIn !== CFG_DEFAULTS.fIoIn) || (ioOut && ioOut !== CFG_DEFAULTS.fIoOut))
    groups.push({ key: "io", label: "IO 约束", clear: () => { $("fIoIn").value = CFG_DEFAULTS.fIoIn; $("fIoOut").value = CFG_DEFAULTS.fIoOut; } });
  const selLabel = (id) => {
    const el = $(id), opt = el.selectedOptions && el.selectedOptions[0];
    return el.value && opt ? opt.textContent.trim() : "";
  };
  const envLabel = selLabel("fEnvironment");
  if (envLabel) groups.push({ key: "environment", label: `环境 ${envLabel}`, clear: () => { $("fEnvironment").value = ""; } });
  const bizLabel = selLabel("fBusiness");
  if (bizLabel) groups.push({ key: "business", label: `业务 ${bizLabel}`, clear: () => { $("fBusiness").value = ""; } });
  const nbLabel = selLabel("fNotebook");
  if (nbLabel) groups.push({
    key: "notebook",
    label: `记事本：${nbLabel.slice(0, 18)}${nbLabel.length > 18 ? "…" : ""}`,
    clear: () => { $("fNotebook").value = CFG_DEFAULTS.fNotebook; },
  });
  const repoRows = $("envRepoRows") ? [...$("envRepoRows").querySelectorAll(".env-repo-row")].filter((r) => r.querySelector(".env-repo-sel")?.value) : [];
  if (repoRows.length) groups.push({ key: "codeRepos", label: `代码仓库 ${repoRows.length}`, clear: () => { $("envRepoRows").innerHTML = ""; } });
  const artLabel = selLabel("fArtifactsAuto");
  if (artLabel) groups.push({ key: "artifactsAuto", label: `交付文档 ${artLabel}`, clear: () => { $("fArtifactsAuto").value = CFG_DEFAULTS.fArtifactsAuto; } });
  const diaLabel = selLabel("fDiagramMode");
  if (diaLabel) groups.push({ key: "diagramMode", label: `图示 ${diaLabel}`, clear: () => { $("fDiagramMode").value = CFG_DEFAULTS.fDiagramMode; } });
  // 测试环境（可选）：平台 / 部署形态 / 编码 / 数据库条数 / 禁止事项条数
  const platformLabel = selLabel("fEnvPlatform");
  if (platformLabel) groups.push({ key: "envPlatform", label: `平台 ${platformLabel}`, clear: () => { $("fEnvPlatform").value = CFG_DEFAULTS.fEnvPlatform; } });
  const accessLabel = selLabel("fEnvAccess");
  if (accessLabel) groups.push({ key: "envAccess", label: `连接 ${accessLabel}`, clear: () => { $("fEnvAccess").value = CFG_DEFAULTS.fEnvAccess; } });
  const deployLabel = selLabel("fEnvDeploy");
  if (deployLabel) groups.push({ key: "envDeploy", label: `部署 ${deployLabel}`, clear: () => { $("fEnvDeploy").value = CFG_DEFAULTS.fEnvDeploy; } });
  const encLabel = selLabel("fEnvEncoding");
  if (encLabel) groups.push({ key: "envEncoding", label: `编码 ${encLabel}`, clear: () => { $("fEnvEncoding").value = CFG_DEFAULTS.fEnvEncoding; } });
  const dbLines = $("fEnvDbs").value.split("\n").map((x) => x.trim()).filter(Boolean);
  if (dbLines.length) groups.push({ key: "envDbs", label: `数据库 ${dbLines.length}`, clear: () => { $("fEnvDbs").value = CFG_DEFAULTS.fEnvDbs; } });
  const proLines = $("fEnvProhib").value.split("\n").map((x) => x.trim()).filter(Boolean);
  if (proLines.length) groups.push({ key: "envProhib", label: `禁止事项 ${proLines.length}`, clear: () => { $("fEnvProhib").value = CFG_DEFAULTS.fEnvProhib; } });
  return groups;
}

function renderCfgChips() {
  const box = $("cfgChips");
  syncNewTaskPickers();
  box.innerHTML = "";
  const groups = cfgGroups();
  $("btnCfg").classList.toggle("on", groups.length > 0);
  if (!groups.length || S.tid) { box.classList.add("hidden"); return; }
  groups.forEach((g) => {
    const chip = h("span", "cfg-chip mono");
    chip.appendChild(document.createTextNode(g.label + " "));
    const x = h("i", null, "×");
    x.onclick = () => { g.clear(); renderCfgChips(); };
    chip.appendChild(x);
    box.appendChild(chip);
  });
  box.classList.remove("hidden");
}

function toggleCfgPop(force) {
  const pop = $("cfgPop");
  const show = force !== undefined ? force : pop.classList.contains("hidden");
  if (show && S.tid) { toast("配置仅在新会话创建时生效", "本会话已按创建时配置运行；点「＋ 新建任务」可重新配置"); return; }
  pop.classList.toggle("hidden", !show);
  if (show) loadEnvRepoOptions();
}

/* ⚙ 仅新会话创建前可开配置；已有会话时置灰（仍可点击以提示原因），chips 一并隐藏 */
function updateCfgBtn() {
  renderCfgChips();
  $("newTaskSetup").classList.toggle("hidden", !!S.tid);
  $("btnCfg").setAttribute("aria-disabled", String(!!S.tid));
  if (S.tid) $("btnCfg").classList.remove("on");
}

/* ── 标签输入组件 ────────────────────────────────────── */

function tagAdd(el, input, text) {
  text = String(text || "").trim();
  if (!text) return;
  if ([...el.querySelectorAll(".tag span")].some((s) => s.textContent === text)) return;
  const tag = h("span", "tag");
  tag.appendChild(h("span", null, text));
  const x = h("i", null, "×");
  x.onclick = (e) => { e.stopPropagation(); tag.remove(); };
  tag.appendChild(x);
  el.insertBefore(tag, input);
}
function tagValues(el) {
  return [...el.querySelectorAll(".tag span")].map((s) => s.textContent);
}
function initTags(el, initial) {
  let input = el.querySelector("input");
  if (!input) {
    input = document.createElement("input");
    input.placeholder = "添加后回车";
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === ",") { e.preventDefault(); tagAdd(el, input, input.value); input.value = ""; }
      else if (e.key === "Backspace" && !input.value) {
        const tags = el.querySelectorAll(".tag");
        if (tags.length) tags[tags.length - 1].remove();
      }
    });
    el.addEventListener("click", () => input.focus());
    el.appendChild(input);
  }
  el.querySelectorAll(".tag").forEach((t) => t.remove());
  (initial || []).forEach((v) => tagAdd(el, input, v));
}

/* ── 配置状态 ────────────────────────────────────────── */

async function loadHealth() {
  try {
    S.health = await api("/api/health");
    const providers = S.health.providers || {};
    const agent = S.health.agents || {};
    const isMock = providers.mode === "mock";
    const dot = $("healthDot");
    dot.className = "dot" + (isMock ? " mock" : " ok");
    // 顶栏只反映实际运行模式；LLM_USE_MOCK_FALLBACK 是失败兜底开关，不代表当前在用 Mock
    $("healthText").textContent = isMock
      ? "Mock 演示模式"
      : agent.active ? `Agent ${agent.active}` : "未配置 Agent";
  } catch {
    $("healthDot").className = "dot bad";
    $("healthText").textContent = "服务异常";
  }
}

function toggleHealthPop() {
  const pop = $("healthPop");
  if (!pop.classList.contains("hidden")) { pop.classList.add("hidden"); return; }
  pop.classList.remove("hidden");
  renderHealthPop();
}

/* 状态面板：LLM 与执行层都走 ACP Agent 会话，这里只展示运行态 */
async function renderHealthPop() {
  const pop = $("healthPop");
  pop.innerHTML = "";
  try { S.health = await api("/api/health"); } catch { /* 用上次缓存 */ }
  const llm = S.health?.llm || {};
  const providers = S.health?.providers || {};

  pop.appendChild(h("h4", null, "执行层"));
  const row = (k, v) => {
    const r = h("div", "row");
    r.appendChild(h("span", null, k));
    r.appendChild(h("span", "mono", String(v)));
    return r;
  };
  const sec = h("div", "sec");
  sec.appendChild(row("检索 / 改码 / 用例", providers.mode === "mock" ? "Mock（离线）" : "同一 Agent 会话"));
  sec.appendChild(row("执行实现", providers.mode === "mock" ? "Mock（离线）" : "ACP Agent"));
  sec.appendChild(row("LLM 失败兜底", llm.mock_fallback ? "开启（仅失败时生效）" : "关闭"));
  sec.appendChild(row("Checkpoint", S.health?.checkpoint_db?.path || ""));
  pop.appendChild(sec);
  if (providers.mode === "mock") {
    pop.appendChild(h("div", "warn",
      "当前为 Mock 演示模式（DEVFLOW_PROVIDERS=mock）：检索 / 改码 / 用例全部返回演示数据。"));
  } else if (llm.mock_fallback) {
    pop.appendChild(h("div", "hint",
      "LLM 失败兜底已开启：仅当 Agent 调用失败时才返回演示数据（LLM_USE_MOCK_FALLBACK=1），正常走上方 ACP Agent 会话。"));
  }
}

/* ── 文档导入 ────────────────────────────────────────── */

async function importDoc(file) {
  if (!/\.(md|txt|docx)$/i.test(file.name)) { toast("不支持的格式", "仅支持 .md / .txt / .docx", "err"); return; }
  const fd = new FormData();
  fd.append("file", file);
  toast("正在解析文档", file.name);
  try {
    const { text, chars } = await api("/api/doc/extract", { method: "POST", body: fd });
    $("chatInput").value = text;
    autoresize();
    updateComposer();
    toast("文档已导入", `${file.name} · ${chars} 字符，检查后回车开始全链路`);
  } catch (err) {
    toast("解析失败", err.message, "err");
  }
}

/* ── 侧栏（移动端） ──────────────────────────────────── */

function closeSidebar() {
  $("sidebar").classList.remove("open");
  $("scrim").hidden = true;
}

/* ── 启动 ────────────────────────────────────────────── */

const SAMPLE_REQ = "开发一个带图形界面的 Python 计算器（GUI，使用 tkinter），支持四则运算、连续运算、除零报错、负数与小数的输入，输入非法字符时给出错误提示。";

function fillSample() {
  $("chatInput").value = SAMPLE_REQ;
  autoresize();
  // 配置恢复为示例值
  $("fRoot").value = ".";
  $("fCtx").value = "桌面 GUI 计算器应用（tkinter）";
  $("fIoIn").value = "按钮点击与表达式";
  $("fIoOut").value = "结果或错误提示";
  initTags($("tagModules"), ["calculator/calc.py"]);
  initTags($("tagEdges"), ["除零", "连续运算", "负数", "小数"]);
  initTags($("tagAccept"), ["四则运算结果正确", "除零给出错误提示", "GUI 可启动"]);
  $("fEnvDeploy").value = "desktop_app";  // 示例：GUI 计算器 → 桌面应用（决定自动化模式）
  renderCfgChips();
  updateComposer();
}

function boot() {
  initMermaid();
  buildStepper();
  setStep(0, false);

  // 配置默认全空（示例走「✦ 示例配置」按钮），避免示例值悄悄混进用户的任意需求
  initTags($("tagModules"), []);
  initTags($("tagEdges"), []);
  initTags($("tagAccept"), []);

  // 顶栏
  $("btnTheme").onclick = toggleTheme;
  $("btnHealth").onclick = toggleHealthPop;
  document.addEventListener("click", (e) => {
    if (!$("healthPop").classList.contains("hidden") &&
        !$("healthPop").contains(e.target) && !$("btnHealth").contains(e.target)) {
      $("healthPop").classList.add("hidden");
    }
    if (!$("cfgPop").classList.contains("hidden") &&
        !$("cfgPop").contains(e.target) && !$("btnCfg").contains(e.target)) {
      toggleCfgPop(false);
    }
  });

  // 侧栏一级导航 + 新任务
  $("btnSidebar").onclick = () => {
    $("sidebar").classList.add("open");
    $("scrim").hidden = false;
  };
  $("scrim").onclick = closeSidebar;
  $("navWorkbench").onclick = showWorkbench;
  $("navTasks").onclick = showTasksPage;
  $("navAssets").onclick = () => openAssetsPage(S.lib.tab === "cases" ? "cases" : "checklist");
  $("navNotebook").onclick = openNotebookPage;
  $("navEnv").onclick = openEnvPage;
  $("nbNewLine").onclick = () => openNbLineForm({ id: "", name: "", description: "", body: "" });
  $("btnNbLineCancel").onclick = closeNbLineForm;
  $("btnNbLineSave").onclick = nbSaveLineDraft;
  $("nbLineModal").addEventListener("click", (e) => { if (e.target === $("nbLineModal")) closeNbLineForm(); });
  $("wbNewTask").onclick = () => { newSession(); closeSidebar(); };
  $("tasksNewTask").onclick = () => { newSession(); closeSidebar(); };
  $("taskSearch").addEventListener("input", () => {
    S.taskQuery = $("taskSearch").value;
    renderTaskList();
  });
  $("taskBulkDel").onclick = deleteSelectedTasks;
  $("taskGateBtn").onclick = () => {
    if (S.gate) reopenGate();
    else if (S.tid) openSession(S.tid);
  };
  $("btnTaskDocs").onclick = () => openDocDrawer();
  $("btnDocDrawerClose").onclick = closeDocDrawer;
  $("btnDocFullscreen").onclick = () => toggleDocFullscreen();
  $("docScrim").onclick = closeDocDrawer;
  $("btnDocDownload").onclick = downloadCurrentDoc;

  // 运行配置弹层
  $("btnCfg").onclick = (e) => { e.stopPropagation(); toggleCfgPop(); };
  $("btnCfgSample").onclick = () => { fillSample(); };
  $("btnCfgClear").onclick = () => { resetCfgForm(); };
  $("btnAddEnvRepo").onclick = () => addEnvRepoRow();
  loadEnvRepoOptions();
  loadBusinessOptions();
  loadNotebookOptions();
  $("cfgPop").addEventListener("input", renderCfgChips);
  ["fEnvironment", "fBusiness"].forEach((id) =>
    $(id).addEventListener("change", renderCfgChips));
  if ($("fNotebook")) $("fNotebook").addEventListener("change", applyNotebookSelection);
  if ($("btnPickEnvironment")) $("btnPickEnvironment").onclick = openEnvironmentPicker;
  if ($("btnPickBusiness")) $("btnPickBusiness").onclick = openBusinessPicker;
  if ($("btnPickNotebook")) $("btnPickNotebook").onclick = openNotebookPicker;
  $("pickerClose").onclick = closePicker;
  $("pickerModal").addEventListener("click", (e) => { if (e.target === $("pickerModal")) closePicker(); });
  $("pickerModal").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); closePicker(); } });
  $("pickerSearch").addEventListener("input", () => { PICKER.query = $("pickerSearch").value; renderPickerList(); });
  $("pickerSearch").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); pickFirstPickerOption(); }
  });

  // 文档导入：按钮 + 拖到输入框
  $("btnDoc").onclick = () => $("fileDoc").click();
  $("fileDoc").addEventListener("change", (e) => { if (e.target.files[0]) importDoc(e.target.files[0]); e.target.value = ""; });
  const box = $("composerBox");
  ["dragover", "dragenter"].forEach((ev) => box.addEventListener(ev, (e) => {
    e.preventDefault(); box.classList.add("dragover");
  }));
  ["dragleave", "drop"].forEach((ev) => box.addEventListener(ev, (e) => {
    e.preventDefault(); box.classList.remove("dragover");
    if (ev === "drop" && e.dataTransfer.files[0]) importDoc(e.dataTransfer.files[0]);
  }));

  // 聊天输入（唯一入口）：运行中 Enter/按钮 = 终止，半途终止态 = 继续
  $("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (!e.shiftKey || e.metaKey || e.ctrlKey)) { e.preventDefault(); composerAction(); }
  });
  $("chatInput").addEventListener("input", () => { autoresize(); updateComposer(); });
  $("btnSend").onclick = composerAction;

  // 文档路径确认 chip：载入走显式摄入端点，「仍按文本发送」对同文本不再重复弹
  // 门禁
  $("btnApprove").onclick = () => submitGate("approve", null);
  $("btnReject").onclick = () => {
    $("gateCommentWrap").classList.remove("hidden");
    $("btnReject").classList.add("hidden");
    $("btnGateSubmit").classList.remove("hidden");
    $("btnGatePeek").classList.add("hidden");
    $("gateComment").focus();
  };
  $("btnGateSubmit").onclick = () => {
    const c = $("gateComment").value.trim();
    submitGate("reject", c || null);
  };
  $("btnGatePeek").onclick = closeGateToPeek;
  $("btnGateReedit").onclick = gateReedit;
  $("gatePill").onclick = reopenGate;
  // 步骤回退（time-travel）
  $("btnRevertCancel").onclick = () => {
    $("revertModal").classList.add("hidden");
    S.revertCheckpointId = null;
    S.pendingEdit = null;
  };
  $("btnRevertGo").onclick = submitRevert;
  // 沉淀 Checklist
  $("btnRunbookCancel").onclick = closeRunbookModal;
  $("btnRunbookBack").onclick = () => runbookShowForm(true);
  $("btnRunbookGen").onclick = genRunbook;
  $("btnRunbookCommit").onclick = commitRunbook;
  $("btnDistillCancel").onclick = closeDistill;
  $("btnDistillGen").onclick = genDistill;
  $("btnDistillBack").onclick = () => distillShowForm(true);
  $("btnDistillCommit").onclick = commitDistill;
  // 手写清单 / TC-CHECKLIST 浏览
  $("btnManualCancel").onclick = closeManualModal;
  $("btnManualGen").onclick = genManual;
  $("btnManualBack").onclick = () => manualShowForm(true);
  $("btnManualCommit").onclick = commitManual;
  // 评审期人工补录用例
  $("btnAddCaseCancel").onclick = closeAddCaseModal;
  $("btnAddCaseGen").onclick = genAddCase;
  $("btnAddCaseSubmit").onclick = submitAddCase;
  $("caseImportFile").onchange = importSessionCases;
  // 用例详情模态（行点击打开）
  $("btnCaseDetailClose").onclick = closeCaseDetail;
  $("btnCaseDetailAdopt").onclick = toggleCaseDetailAdopt;
  $("btnCaseDetailDelete").onclick = deleteCaseFromDetail;
  // TC-CHECKLIST / 环境：任务详情内开抽屉；其余页面走一级页面
  if ($("btnLibrary")) $("btnLibrary").onclick = onLibraryChip;
  if ($("btnEnvironments")) $("btnEnvironments").onclick = onEnvChip;
  $("btnLibDrawerClose").onclick = closeLibDrawer;
  $("libTabEnv").onclick = async () => { setLibTab("environment"); showLibDrawer(); await loadEnvManager(); };
  $("libScrim").onclick = closeLibDrawer;
  $("libDrawerSearch").addEventListener("input", () => {
    S.lib.search = $("libDrawerSearch").value;
    if (S.lib.tab === "cases") renderCaseLibList();
    else if (S.lib.tab === "checklist") renderLibDrawer();
  });
  // 用例库页签：切换 / 导入 / 文本提取 / 勾选沉淀（抽屉 + 资产页共用同一批函数）
  $("libTabChecklist").onclick = async () => { setLibTab("checklist"); await loadLibraryDrawer(); };
  $("libTabCases").onclick = async () => { setLibTab("cases"); await loadCaseLibrary(); };
  $("btnLibCaseImport").onclick = () => $("libCaseImportFile").click();
  $("libCaseImportFile").onchange = importCaseFile;
  $("btnLibCaseExtract").onclick = openCaseExtract;
  $("libCaseExtractFile").onchange = extractFromFile;
  $("btnLibCaseDistill").onclick = distillSelectedFromLibrary;
  $("libDrawerRootInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { saveLibDrawerRoot(); loadLibraryDrawer(); }
  });
  $("libDrawerMode").onchange = () => { saveLibDrawerRoot(); loadLibraryDrawer(); };
  // 测试资产页（一级页面）
  $("assetTabChecklist").onclick = async () => { setLibTab("checklist"); await loadLibraryDrawer(); };
  $("assetTabCases").onclick = async () => { setLibTab("cases"); await loadCaseLibrary(); };
  $("envTabEnvironment").onclick = () => setEnvTab("environment");
  $("envTabRepos").onclick = () => setEnvTab("repos");
  $("assetBtnCaseImport").onclick = () => $("libCaseImportFile").click();
  $("assetBtnCaseExtract").onclick = openCaseExtract;
  $("assetBtnCaseDistill").onclick = distillSelectedFromLibrary;
  $("assetSearch").addEventListener("input", () => {
    S.lib.search = $("assetSearch").value;
    if (S.lib.tab === "cases") renderCaseLibList();
    else if (S.lib.tab === "checklist") renderLibDrawer();
  });
  $("assetRootInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { saveLibDrawerRoot(); loadLibraryDrawer(); }
  });
  $("assetMode").onchange = () => { saveLibDrawerRoot(); loadLibraryDrawer(); };
  $("btnLibraryClose").onclick = () => $("libraryModal").classList.add("hidden");
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("addCaseModal").classList.contains("hidden")) { closeAddCaseModal(); return; }
    if (!$("caseDetailModal").classList.contains("hidden")) { closeCaseDetail(); return; }
    if (!$("manualModal").classList.contains("hidden")) { closeManualModal(); return; }
    if (!$("libraryModal").classList.contains("hidden")) { $("libraryModal").classList.add("hidden"); return; }
    if (!$("docDrawer").classList.contains("hidden")) { closeDocDrawer(); return; }
    if (!$("libDrawer").classList.contains("hidden")) { closeLibDrawer(); return; }
    if (!$("gateModal").classList.contains("hidden")) closeGateToPeek();
  });

  updateComposer();
  renderCfgChips();
  updateCfgBtn();
  loadHealth();

  // 首页 = 工作台；任务在后台继续推进，点进任务再按游标接上实时进度
  showWorkbench();
  setInterval(() => {
    if ((S.view === "workbench" || S.view === "tasks") && !document.hidden) refreshSessions();
  }, 5000);
}

boot();

/* ═══════════════════════════════════════════════════════════════
   Agent 会话：选择 Agent / 模式 / 模型；轮内权限请求与提问
   ═══════════════════════════════════════════════════════════════ */

const AGENT_UI = {
  models: [],          // 当前 Agent 的模型列表
  modelsFor: "",       // models 属于哪个 Agent（换 Agent 要清空，否则串列表）
  modelFilter: "",
  ixKey: "",           // 已渲染交互的指纹（避免重复画卡）
};

const MODE_LABEL = {
  plan: "Plan 只读",
  scope: "Scope 产出目录",
  build: "Build 项目读写",
  auto: "Auto 全自动",
};

/* 顶栏状态面板：只留执行层路由 + 会话权限（Agent / 模型改到输入框下方选） */
const _healthPopBase = renderHealthPop;
renderHealthPop = async function renderHealthPopWithAgent() {
  await _healthPopBase();
  const pop = $("healthPop");
  const sec = h("div", "agent-sec");
  sec.appendChild(h("h4", null, "会话权限"));
  const box = h("div", "sec", "加载中…");
  sec.appendChild(box);
  pop.appendChild(sec);
  try {
    await renderModeSection(box);
  } catch (err) {
    box.textContent = "读取失败: " + err.message;
  }
};

async function renderModeSection(box) {
  const r = await api("/api/agents");
  box.innerHTML = "";
  const modeRow = h("div", "agent-mode");
  ["plan", "scope", "build", "auto"].forEach((m) => {
    const b = h("button", "prov-btn" + (m === r.permission_mode ? " on" : ""), MODE_LABEL[m] || m);
    b.onclick = async () => {
      try {
        await api("/api/agents/mode", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: m }),
        });
        toast("已设权限模式", `${MODE_LABEL[m]}：对新建会话生效；进行中的会话继续用原模式`);
        await renderModeSection(box);
      } catch (err) { toast("设置失败", err.message, "err"); }
    };
    modeRow.appendChild(b);
  });
  box.appendChild(modeRow);
  box.appendChild(h("div", "agent-note",
    "当前模式：" + (MODE_LABEL[r.permission_mode] || r.permission_mode) +
    "（新建会话生效）· plan=只读 · scope=只写产出目录 · build=项目读写 · auto=全自动" +
    "（需显式选择，不产生确认请求）"));
}

/* ── 输入框下方：Agent / 模型 下拉 ───────────────────── */

const AGENT_BAR = { agents: [], active: {}, loaded: false };

const isPlaceholderAgent = (a) => (a.capabilities || {}).implemented === false;

function initAgentBar() {
  const toggle = (openId, closeId) => {
    $(openId).classList.toggle("hidden");
    $(closeId).classList.add("hidden");
  };
  $("ddAgentBtn").onclick = (e) => { e.stopPropagation(); toggle("ddAgentMenu", "ddModelMenu"); };
  $("ddModelBtn").onclick = (e) => {
    e.stopPropagation();
    toggle("ddModelMenu", "ddAgentMenu");
    const a = activeAgent();
    if (a && a.ok && AGENT_UI.modelsFor !== a.name) {
      loadAgentModels(a.name, false).then(drawModelMenu).catch(() => {});
    }
  };
  document.addEventListener("click", (e) => {
    if (!$("ddAgent").contains(e.target)) $("ddAgentMenu").classList.add("hidden");
    if (!$("ddModel").contains(e.target)) $("ddModelMenu").classList.add("hidden");
  });
}

async function loadAgentBar() {
  try {
    const r = await api("/api/agents");
    AGENT_BAR.agents = r.agents || [];
    AGENT_BAR.active = r.active || {};
    AGENT_BAR.loaded = true;
  } catch (err) {
    $("ddAgentVal").textContent = "读取失败";
    return;
  }
  drawAgentBar();
  const a = activeAgent();
  if (a && a.ok && AGENT_UI.modelsFor !== a.name) {
    try { await loadAgentModels(a.name, false); } catch { /* 模型探测失败就留空 */ }
  }
  drawAgentBar();
}

const activeAgent = () => AGENT_BAR.agents.find((a) => a.name === AGENT_BAR.active.name);

function drawAgentBar() {
  const a = activeAgent();
  $("ddAgentVal").textContent = a
    ? (a.title || a.name) + (a.ok ? "" : " · 不可用")
    : (AGENT_BAR.loaded ? "未配置" : "读取中…");
  $("ddModelVal").textContent = AGENT_BAR.active.model || "Agent 默认";
  $("ddModelVal").title = AGENT_BAR.active.model || "";
  $("ddModelBtn").disabled = !(a && a.ok);
  drawAgentMenu();
  drawModelMenu();
}

function drawAgentMenu() {
  const menu = $("ddAgentMenu");
  menu.innerHTML = "";
  const agents = AGENT_BAR.agents;
  const groups = [
    { label: "已安装", items: agents.filter((a) => a.ok) },
    { label: "未安装 · 装好即可切换", items: agents.filter((a) => !a.ok && !isPlaceholderAgent(a)) },
    { label: "本版本不支持", items: agents.filter(isPlaceholderAgent) },
  ];
  groups.forEach((g) => {
    if (!g.items.length) return;
    menu.appendChild(h("div", "dd-group", g.label));
    g.items.forEach((a) => {
      const on = a.name === AGENT_BAR.active.name;
      const row = h("button", "dd-item" + (on ? " on" : "") + (a.ok ? "" : " off"));
      row.appendChild(h("span", "dd-check", on ? "✓" : ""));
      row.appendChild(h("span", "dd-name", a.title || a.name));
      row.appendChild(h("span", "dd-meta", a.ok ? (on ? "当前" : a.version || "") : "不可用"));
      if (a.ok) {
        row.onclick = async () => {
          menu.classList.add("hidden");
          if (on) return;
          try {
            // 模型跟着 Agent 走：切换时清空，回到该 Agent 自己的默认模型
            await api("/api/agents/active", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: a.name, model: "" }),
            });
            AGENT_BAR.active = { name: a.name, model: "" };
            AGENT_UI.models = []; AGENT_UI.modelsFor = ""; AGENT_UI.modelFilter = "";
            toast("已切换 Agent", `${a.name} · 新会话生效，模型回到该 Agent 默认`);
            drawAgentBar();
            loadHealth();
            await loadAgentBar();
          } catch (err) { toast("切换失败", err.message, "err"); }
        };
      } else {
        row.disabled = true;
        row.title = a.hint || "不可用";
      }
      menu.appendChild(row);
      const hint = a.hint
        || (isPlaceholderAgent(a) ? "尚未接入（占位）" : (a.notes || []).join("；"));
      if (!a.ok && hint) menu.appendChild(h("div", "dd-cmd", hint));
    });
  });
}

function drawModelMenu() {
  const menu = $("ddModelMenu");
  menu.innerHTML = "";
  const a = activeAgent();
  if (!a || !a.ok) {
    menu.appendChild(h("div", "dd-empty", "先选择一个可用的 Agent"));
    return;
  }
  const search = h("input", "dd-search");
  search.placeholder = `搜索 ${a.name} 的模型…`;
  search.value = AGENT_UI.modelFilter;
  const list = h("div", "dd-list");
  const draw = () => {
    const q = AGENT_UI.modelFilter.trim().toLowerCase();
    list.innerHTML = "";
    if (AGENT_UI.modelsFor !== a.name && !AGENT_UI.models.length) {
      list.appendChild(h("div", "dd-empty", "加载中…"));
      return;
    }
    const items = AGENT_UI.models.filter((m) =>
      !q || m.id.toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q));
    if (!items.length) list.appendChild(h("div", "dd-empty", "无匹配模型"));
    items.slice(0, 200).forEach((m) => {
      const on = m.id === AGENT_BAR.active.model;
      const b = h("button", "dd-item" + (on ? " on" : ""));
      b.appendChild(h("span", "dd-check", on ? "✓" : ""));
      b.appendChild(h("span", "dd-name", m.name || m.id));
      b.appendChild(h("span", "dd-meta", on ? "当前" : ""));
      b.title = m.id;
      b.onclick = async () => {
        menu.classList.add("hidden");
        try {
          await api("/api/agents/active", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ model: m.id }),
          });
          AGENT_BAR.active.model = m.id;
          drawAgentBar();
          toast("已选模型", `${m.id}：新会话生效`);
          loadHealth();
        } catch (err) { toast("选择失败", err.message, "err"); }
      };
      list.appendChild(b);
    });
  };
  search.addEventListener("input", () => { AGENT_UI.modelFilter = search.value; draw(); });
  const head = h("div", "dd-head");
  head.appendChild(search);
  const refresh = h("button", "prov-btn", "刷新");
  refresh.onclick = async (e) => {
    e.stopPropagation();
    refresh.disabled = true;
    try { await loadAgentModels(a.name, true); draw(); } catch (err) { toast("刷新失败", err.message, "err"); }
    refresh.disabled = false;
  };
  head.appendChild(refresh);
  menu.appendChild(head);
  menu.appendChild(list);
  draw();
}

async function loadAgentModels(name, refresh) {
  if (AGENT_UI.modelsFor !== name) { AGENT_UI.models = []; AGENT_UI.modelsFor = name; }
  const r = await api(`/api/agents/${encodeURIComponent(name)}/models?refresh=${refresh ? 1 : 0}`);
  AGENT_UI.models = r.models || [];
  return AGENT_UI.models;
}

initAgentBar();
loadAgentBar();

/* ── 轮内交互：权限请求 / Agent 提问 ─────────────────── */

let ixCardEl = null;

async function pollInteractions() {
  if (!S.tid) return;
  if (!S.running) { closeIxCard(); AGENT_UI.ixKey = ""; return; }
  let r;
  try { r = await api(`/api/sessions/${S.tid}/interactions`); }
  catch { closeIxCard(); return; }
  const items = r.interactions || [];
  const key = items.map((i) => i.id).join(",");
  if (!items.length) { if (AGENT_UI.ixKey) { AGENT_UI.ixKey = ""; closeIxCard(); } return; }
  if (key === AGENT_UI.ixKey) return;   // 同一条不重画，避免输入框被清空
  AGENT_UI.ixKey = key;
  renderIxCard(items[0]);
}

function closeIxCard() {
  if (ixCardEl) { ixCardEl.remove(); ixCardEl = null; }
}

function renderIxCard(item) {
  closeIxCard();
  const card = h("div", "ix-card");
  card.appendChild(h("div", "ix-head",
    item.kind === "permission" ? "AGENT 请求权限" : "AGENT 提问"));
  card.appendChild(h("div", "ix-q", item.question || "（无描述）"));
  const call = item.tool_call || {};
  if (call.tool || call.path) {
    card.appendChild(h("div", "ix-path", [call.tool, call.path].filter(Boolean).join(" · ")));
  }

  const opts = h("div", "ix-opts");
  const LABELS = {
    allow_once: "允许一次", allow_always: "本会话始终允许",
    reject_once: "拒绝", reject_always: "始终拒绝",
  };
  const defaultOpts = item.kind === "permission"
    ? ["allow_once", "reject_once"]
    : (item.options || []);

  const send = async (value) => {
    try {
      await api(`/api/sessions/${S.tid}/interactions/${item.id}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value }),
      });
      closeIxCard();
      AGENT_UI.ixKey = "";
    } catch (err) { toast("答复失败", err.message, "err"); }
  };

  if (item.kind === "question" && !defaultOpts.length) {
    const input = h("input", "ix-input");
    input.placeholder = "输入答复后发送（超时按取消处理）";
    const ok = h("button", "prov-btn", "答复");
    ok.onclick = () => send(input.value.trim());
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") send(input.value.trim()); });
    card.appendChild(input);
    opts.appendChild(ok);
  } else {
    defaultOpts.forEach((o) => {
      const b = h("button", "prov-btn" + (o.startsWith("reject") ? " bad" : ""), LABELS[o] || o);
      b.onclick = () => send(o);
      opts.appendChild(b);
    });
  }
  if (item.kind === "permission") {
    opts.appendChild((() => {
      const b = h("button", "prov-btn bad", "始终拒绝");
      b.onclick = () => send("reject_always");
      return b;
    })());
  }
  card.appendChild(opts);
  card.appendChild(h("div", "agent-note",
    "限时未答复按" + (item.kind === "permission" ? "拒绝" : "取消") + "处理，不会静默放行。"));
  document.body.appendChild(card);
  ixCardEl = card;
}

setInterval(pollInteractions, 2500);
