/* CampusPulse（校园脉冲）前端交互脚本（零外部依赖，原生 Fetch + SVG） */
(() => {
  const state = {
    profile: null,
    seedNotices: [],
    currentEvent: null,
    imageBase64: null,
    scheduleDraft: [],
  };

  const QUICK_RULE_QUESTIONS = [
    "申请校级一等奖学金对GPA和挂科有什么要求？",
    "体测和专业必修实验课冲突怎么申请缓测？",
    "大创项目负责人要求几年级、几人组队？",
    "毕业前第二课堂素拓学分要修满多少分？",
    "学校食堂二楼麻辣香锅明天会降价吗？（超纲拒答测试）",
    "东区宿舍空调坏了找哪个电话维修？（超纲拒答测试）",
  ];

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        detail = j.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return resp.json();
  }

  // ---------- 导航切换 ----------
  function initTabs() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.view;
        document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${target}`));
        if (target === "tasks") loadTasks();
        if (target === "rules") loadRulesList();
        if (target === "benchmark") loadBenchmark();
      });
    });
  }

  // ---------- 健康状态与个人画像 ----------
  async function loadHealth() {
    try {
      const h = await api("/api/health");
      const badge = $("#mode-badge");
      if (h.demo_mode) {
        badge.className = "pill pill-demo";
        badge.textContent = `离线 DEMO 模式 · 校规 ${h.total_rules} 条`;
      } else {
        badge.className = "pill pill-live";
        badge.textContent = `LIVE 模型 (${h.reasoning_model}) · 校规 ${h.total_rules} 条`;
      }
    } catch (e) {
      $("#mode-badge").textContent = "后端未连接";
    }
  }

  async function loadProfile() {
    state.profile = await api("/api/profile");
    renderProfileStrip();
  }

  function renderProfileStrip() {
    const p = state.profile;
    if (!p) return;
    const gap = Math.max(0, (p.second_class_required - p.second_class_credits)).toFixed(1);
    $("#profile-strip").innerHTML = `
      <div class="profile-tags">
        <strong>👤 当前画像：${esc(p.student_name)}</strong>
        <span class="pill pill-info">${esc(p.grade)} · ${esc(p.year_label)} · ${esc(p.major_category)}${esc(p.education)}</span>
        <span class="pill pill-rel">GPA ${Number(p.gpa).toFixed(2)} · 挂科 ${p.failed_courses} 门</span>
        <span class="pill pill-cond">二课学分 ${p.second_class_credits} / ${p.second_class_required}（差 ${gap} 分）</span>
        <span class="pill pill-irr">固定日程 ${(p.schedule || []).length} 项</span>
      </div>
      <span class="muted">所有通知解析与冲突检测均实时对照此画像</span>
    `;
  }

  // ---------- 示例通知 ----------
  async function loadSeedNotices() {
    const data = await api("/api/seed-notices");
    state.seedNotices = data.notices || [];
    const wrap = $("#seed-pills");
    wrap.innerHTML = state.seedNotices
      .map((n) => {
        const isNoise = n.ground_truth && n.ground_truth.is_noise;
        const label = `${n.id.replace("notice_", "#")} ${n.ground_truth?.category || "通知"}${n.ground_truth?.has_schedule_conflict ? " ⚠️冲突" : ""}${isNoise ? " (噪声)" : ""}`;
        return `<button class="seed-pill ${isNoise ? "noise-hint" : ""}" data-id="${esc(n.id)}">${esc(label)}</button>`;
      })
      .join("");

    wrap.querySelectorAll(".seed-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const found = state.seedNotices.find((x) => x.id === btn.dataset.id);
        if (!found) return;
        $("#input-channel").value = found.source_channel || "校园通知群";
        $("#input-raw-text").value = found.raw_text || "";
        parseCurrentNotice();
      });
    });
  }

  // ---------- 碎片通知解析 ----------
  async function parseCurrentNotice() {
    const rawText = $("#input-raw-text").value.trim();
    const channel = $("#input-channel").value.trim() || "校园通知群";
    if (!rawText && !state.imageBase64) {
      showToast("请先粘贴通知文本、点击示例或上传截图");
      return;
    }
    const btn = $("#btn-parse-notice");
    btn.disabled = true;
    btn.textContent = "⏳ 正在抽取前置条件与检测冲突...";
    try {
      const res = await api("/api/ingest", {
        method: "POST",
        body: JSON.stringify({
          raw_text: rawText,
          source_channel: channel,
          image_base64: state.imageBase64,
        }),
      });
      state.currentEvent = res.event;
      renderParseResult(res);
      showToast(res.auto_archived ? "已识别为无关/噪声通知并自动折叠过滤" : "解析完成！已同步加入行动清单");
    } catch (e) {
      showToast(`解析失败：${e.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "⚡ 智能解析并匹配我的画像";
    }
  }

  function renderParseResult(res) {
    const ev = res.event;
    $("#parse-empty").classList.add("hidden");
    const box = $("#parse-result");
    box.classList.remove("hidden");

    const actions = $("#result-actions");
    if (res.auto_archived) {
      actions.classList.add("hidden");
    } else {
      actions.classList.remove("hidden");
      $("#btn-export-single-ics").href = `/api/tasks/export.ics?event_id=${encodeURIComponent(ev.event_id)}`;
    }

    const relBadge =
      ev.relevance === "RELEVANT"
        ? `<span class="pill pill-rel">🟢 与你强相关</span>`
        : ev.relevance === "CONDITIONAL"
        ? `<span class="pill pill-cond">🟡 需核对条件</span>`
        : `<span class="pill pill-irr">⚪ 已自动折叠过滤（不打扰）</span>`;

    const conflictHtml = (ev.conflicts || [])
      .map(
        (c) => `
        <div class="conflict-banner">
          <strong>⚠️ 日程时间冲突预警：与「${esc(c.schedule_title)}」重叠</strong>
          <div>冲突日期：${esc(c.date)} ｜ 通知时段：${esc(c.event_time)} ｜ 固定课表：${esc(c.schedule_time)}（${esc(c.location || "教学楼")}）</div>
          <div>建议动作：${esc(c.suggestion)}</div>
        </div>`
      )
      .join("");

    const prereqHtml = (ev.prerequisites || []).length
      ? `<div class="sub-block">
          <h4>⏱️ 隐含前置条件与倒推时间线</h4>
          <div class="timeline">
            ${ev.prerequisites
              .map(
                (pr) => `
                <div class="tl-item">
                  <div class="tl-time">建议完成：${esc(pr.due_at || ev.deadline || "尽快")}</div>
                  <div class="tl-title">${esc(pr.title)}</div>
                  <div class="tl-note">${esc(pr.lead_note)}</div>
                </div>`
              )
              .join("")}
          </div>
        </div>`
      : "";

    const missingHtml = (ev.missing_items || []).length
      ? `<div class="sub-block">
          <h4>📋 个人画像核对与待备材料</h4>
          <ul class="bullet-list">${ev.missing_items.map((m) => `<li>${esc(m)}</li>`).join("")}</ul>
        </div>`
      : "";

    const rulesHtml = (ev.matched_rules || []).length
      ? `<div class="sub-block">
          <h4>📖 关联校规依据</h4>
          <ul class="bullet-list">
            ${ev.matched_rules
              .map((r) => `<li><strong>${esc(r.source_ref)}</strong>：${esc(r.topic)}</li>`)
              .join("")}
          </ul>
        </div>`
      : "";

    box.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
        ${relBadge}
        <span class="pill pill-info">${esc(ev.category)}</span>
        <span class="muted">解析引擎：${esc(ev.parser_mode)}</span>
      </div>
      <h3 style="margin:6px 0;">${esc(ev.title)}</h3>
      <p class="muted" style="margin-bottom:10px;">${esc(ev.relevance_reason)}</p>
      ${conflictHtml}
      <div class="meta-grid">
        <div class="meta-box"><div class="k">核心截止时间 (DDL)</div><div class="v">${esc(ev.deadline || "无明确截止时间")}</div></div>
        <div class="meta-box"><div class="k">活动 / 考试时段</div><div class="v">${ev.event_start ? esc(`${ev.event_start} ~ ${(ev.event_end || "").slice(11)}`) : "—"}</div></div>
        <div class="meta-box"><div class="k">办理地点 / 系统</div><div class="v">${esc(ev.location || "详见通知")}</div></div>
        <div class="meta-box"><div class="k">面向对象</div><div class="v">${esc(ev.target_audience || "相关同学")}</div></div>
      </div>
      ${prereqHtml}
      ${missingHtml}
      ${rulesHtml}
    `;
  }

  // ---------- 视图 2：行动清单 ----------
  async function loadTasks() {
    const includeArchived = $("#toggle-archived").checked;
    const data = await api(`/api/tasks?include_archived=${includeArchived}`);
    const s = data.summary || {};

    $("#task-kpis").innerHTML = `
      <div class="kpi-card"><div class="val">${s.active_tasks ?? 0}</div><div class="lbl">当前活跃待办（含前置子任务）</div></div>
      <div class="kpi-card"><div class="val danger">${s.conflict_events ?? 0}</div><div class="lbl">检测到日程冲突的通知</div></div>
      <div class="kpi-card"><div class="val">${s.filtered_noise_events ?? 0}</div><div class="lbl">已自动折叠过滤的噪声通知</div></div>
      <div class="kpi-card"><div class="val">${(data.events || []).length}</div><div class="lbl">累计解析通知总数</div></div>
    `;

    const list = $("#tasks-list");
    const tasks = data.tasks || [];
    if (!tasks.length) {
      list.innerHTML = `<div class="empty-state"><div class="empty-icon">📭</div><p>暂无行动任务，请先在「碎片通知收割台」解析校园通知。</p></div>`;
      return;
    }

    list.innerHTML = tasks
      .map((t) => {
        const cls = ["task-item", t.is_done ? "done" : "", t.has_conflict ? "conflict" : "", t.is_archived ? "archived" : ""]
          .filter(Boolean)
          .join(" ");
        const typePill =
          t.task_type === "PREREQ"
            ? `<span class="pill pill-cond">前置子任务</span>`
            : `<span class="pill pill-info">主任务</span>`;
        const conflictPill = t.has_conflict ? `<span class="pill pill-danger">⚠️ 日程冲突</span>` : "";
        const archPill = t.is_archived ? `<span class="pill pill-irr">已自动折叠</span>` : "";
        return `
          <div class="${cls}">
            <div class="task-left">
              <input type="checkbox" data-task-id="${esc(t.task_id)}" ${t.is_done ? "checked" : ""} />
              <div>
                <div class="task-title">${esc(t.title)}</div>
                <div class="task-meta">
                  ${typePill}${conflictPill}${archPill}
                  <span>⏰ ${esc(t.due_at || "未指定时间")}</span>
                  ${t.location ? `<span>📍 ${esc(t.location)}</span>` : ""}
                </div>
                ${t.notes ? `<div class="muted">${esc(t.notes)}</div>` : ""}
              </div>
            </div>
            <div class="inline-actions">
              <button class="btn btn-outline btn-sm btn-task-draft" data-event-id="${esc(t.event_id)}">✉️ 草稿</button>
            </div>
          </div>`;
      })
      .join("");

    list.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      cb.addEventListener("change", async () => {
        await api(`/api/tasks/${encodeURIComponent(cb.dataset.taskId)}`, {
          method: "PATCH",
          body: JSON.stringify({ is_done: cb.checked }),
        });
        loadTasks();
      });
    });

    list.querySelectorAll(".btn-task-draft").forEach((btn) => {
      btn.addEventListener("click", () => openDraftModal(btn.dataset.eventId));
    });
  }

  // ---------- 视图 3：校规资格助手 ----------
  function initRuleQuickQuestions() {
    const wrap = $("#rule-quick-questions");
    wrap.innerHTML = QUICK_RULE_QUESTIONS.map((q) => {
      const cleanQ = q.replace(/（超纲拒答测试）/, "");
      const isOos = q.includes("超纲");
      return `<button class="seed-pill ${isOos ? "noise-hint" : ""}" data-q="${esc(cleanQ)}">${esc(q)}</button>`;
    }).join("");
    wrap.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("#input-rule-question").value = btn.dataset.q;
        askRuleQuestion();
      });
    });
  }

  async function askRuleQuestion() {
    const q = $("#input-rule-question").value.trim();
    if (q.length < 2) {
      showToast("请输入至少 2 个字的校规问题");
      return;
    }
    const btn = $("#btn-ask-rule");
    btn.disabled = true;
    try {
      const res = await api("/api/rules/ask", {
        method: "POST",
        body: JSON.stringify({ question: q }),
      });
      const box = $("#rule-answer-box");
      if (res.refused) {
        box.className = "answer-box refused";
        box.innerHTML = `
          <div><span class="pill pill-cond">🛡️ 防幻觉护栏已触发 · 诚实拒答</span> <span class="muted">最高检索分：${res.top_score}</span></div>
          <div class="answer-text">${esc(res.answer)}</div>
        `;
      } else {
        box.className = "answer-box grounded";
        const cites = (res.citations || []).map((c) => `<span class="pill pill-rel">📜 ${esc(c)}</span>`).join(" ");
        box.innerHTML = `
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
            <span class="pill pill-info">✅ 已基于校规库严格作答</span>
            <span class="muted">BM25 Top-1 得分：${res.top_score}</span>
          </div>
          <div class="answer-text">${esc(res.answer)}</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">${cites}</div>
        `;
      }
    } catch (e) {
      showToast(`查询失败：${e.message}`);
    } finally {
      btn.disabled = false;
    }
  }

  async function loadRulesList() {
    const data = await api("/api/rules/list");
    $("#rules-count-label").textContent = `共 ${data.total} 条校规切片（预置示例 ${data.seed_count} 条 + 本校自定义上传 ${data.custom_count} 条）`;
    $("#rules-library-list").innerHTML = (data.rules || [])
      .map(
        (r) => `
        <div class="rule-card ${r.is_custom ? "custom" : ""}">
          <div class="rule-head">
            <strong>${esc(r.topic)}</strong>
            <span class="pill ${r.is_custom ? "pill-info" : "pill-irr"}">${r.is_custom ? "本校上传" : esc(r.category)}</span>
          </div>
          <div class="rule-ref">📖 ${esc(r.source_ref)}</div>
          <div class="rule-content">${esc(r.content)}</div>
        </div>`
      )
      .join("");
  }

  // ---------- 视图 4：离线评测看板 ----------
  async function loadBenchmark() {
    const data = await api("/api/benchmark");
    if (!data.available) {
      $("#bench-meta").textContent = data.message || "尚未生成评测报告";
      return;
    }
    const s = data.summary;
    $("#bench-meta").textContent = `评测时间：${data.generated_at} ｜ 样本：${data.dataset.seed_notices} 条真实通知 + ${data.dataset.in_scope_qa} 条库内问答 + ${data.dataset.out_of_scope_qa} 条超纲拒答`;

    $("#bench-kpis").innerHTML = `
      <div class="kpi-card"><div class="val">${s.dim1_ddl_accuracy_pct}%</div><div class="lbl">DDL 抽取准确率 / 前置召回 ${s.dim1_prereq_recall_pct}%</div></div>
      <div class="kpi-card"><div class="val">${s.dim2_noise_fpr_pct}%</div><div class="lbl">噪声与无关通知误推率 (FPR，越低越好)</div></div>
      <div class="kpi-card"><div class="val">${s.dim3_conflict_accuracy_pct}%</div><div class="lbl">个人日程冲突检测准确率</div></div>
      <div class="kpi-card"><div class="val">${s.dim4_rag_top1_hit_pct}% / ${s.dim4_oos_refusal_rate_pct}%</div><div class="lbl">校规 Top-1 命中 / 超纲诚实拒答率</div></div>
    `;

    const bars = [
      { label: "维度1 · DDL 抽取准确率", val: s.dim1_ddl_accuracy_pct, color: "#0f766e" },
      { label: "维度1 · 隐含前置条件召回率", val: s.dim1_prereq_recall_pct, color: "#0d9488" },
      { label: "维度1 · 画像相关性分类准确率", val: s.dim1_relevance_accuracy_pct, color: "#0284c7" },
      { label: "维度2 · 噪声拦截纯净度 (100 - FPR)", val: 100 - s.dim2_noise_fpr_pct, color: "#059669" },
      { label: "维度3 · 个人日程冲突检测准确率", val: s.dim3_conflict_accuracy_pct, color: "#2563eb" },
      { label: "维度4 · 校规 RAG Top-1 命中率", val: s.dim4_rag_top1_hit_pct, color: "#7c3aed" },
      { label: "维度4 · 超纲问题防幻觉拒答率", val: s.dim4_oos_refusal_rate_pct, color: "#d97706" },
    ];
    const rowH = 34;
    const svgH = bars.length * rowH + 16;
    $("#bench-chart").innerHTML = `
      <svg width="100%" viewBox="0 0 760 ${svgH}" role="img" aria-label="四维离线评测指标柱状图">
        ${bars
          .map((b, i) => {
            const y = 10 + i * rowH;
            const w = Math.max(4, (b.val / 100) * 430);
            return `
              <text x="8" y="${y + 18}" font-size="12.5" fill="#334155" font-weight="600">${esc(b.label)}</text>
              <rect x="255" y="${y + 4}" width="430" height="18" rx="6" fill="#f1f5f9"></rect>
              <rect x="255" y="${y + 4}" width="${w}" height="18" rx="6" fill="${b.color}"></rect>
              <text x="696" y="${y + 18}" font-size="12.5" fill="#0f172a" font-weight="700">${b.val.toFixed(1)}%</text>
            `;
          })
          .join("")}
      </svg>
    `;

    const rows = (data.notice_details || [])
      .map(
        (d) => `
        <tr>
          <td>${esc(d.id)}</td>
          <td>${esc(d.title)}</td>
          <td>${esc(d.pred_deadline || "—")} ${d.ddl_ok ? "✅" : "❌"}</td>
          <td>${esc(d.pred_relevance)} ${d.relevance_ok ? "✅" : "❌"}</td>
          <td>${(d.matched_prereq_keywords || []).length}/${(d.expected_prereq_keywords || []).length}</td>
          <td>${d.pred_conflict ? "⚠️ 冲突" : "无"} ${d.conflict_ok ? "✅" : "❌"}</td>
        </tr>`
      )
      .join("");

    $("#bench-tables").innerHTML = `
      <h4 style="margin:14px 0 6px;">10 条校园通知盲测逐条明细</h4>
      <table class="data-table">
        <thead><tr><th>ID</th><th>抽取标题</th><th>DDL 校验</th><th>相关性校验</th><th>隐含前置命中</th><th>冲突检测</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    `;
  }

  // ---------- 弹窗：画像编辑 ----------
  function openModal(id) {
    $(`#${id}`).classList.remove("hidden");
  }
  function closeModal(id) {
    $(`#${id}`).classList.add("hidden");
  }

  function openProfileModal() {
    const p = state.profile;
    if (!p) return;
    $("#pf-name").value = p.student_name;
    $("#pf-grade").value = p.grade;
    $("#pf-year").value = p.year_label;
    $("#pf-edu").value = p.education;
    $("#pf-major").value = p.major_category;
    $("#pf-gpa").value = p.gpa;
    $("#pf-failed").value = p.failed_courses;
    $("#pf-sc").value = p.second_class_credits;
    $("#pf-sc-req").value = p.second_class_required;
    state.scheduleDraft = JSON.parse(JSON.stringify(p.schedule || []));
    renderScheduleEditor();
    openModal("modal-profile");
  }

  function renderScheduleEditor() {
    const wrap = $("#pf-schedule-list");
    wrap.innerHTML = state.scheduleDraft
      .map(
        (s, idx) => `
        <div class="schedule-row" data-idx="${idx}">
          <input class="sc-title" value="${esc(s.title)}" placeholder="课程/日程名称" />
          <input class="sc-date" value="${esc(s.date)}" placeholder="YYYY-MM-DD" />
          <input class="sc-start" value="${esc(s.start_time)}" placeholder="HH:MM" />
          <input class="sc-end" value="${esc(s.end_time)}" placeholder="HH:MM" />
          <input class="sc-loc" value="${esc(s.location || "")}" placeholder="地点" />
          <button class="btn btn-ghost btn-sm btn-del-sc" data-idx="${idx}">🗑️</button>
        </div>`
      )
      .join("");

    wrap.querySelectorAll(".btn-del-sc").forEach((b) => {
      b.addEventListener("click", () => {
        syncScheduleDraftFromDom();
        state.scheduleDraft.splice(Number(b.dataset.idx), 1);
        renderScheduleEditor();
      });
    });
  }

  function syncScheduleDraftFromDom() {
    const rows = document.querySelectorAll("#pf-schedule-list .schedule-row");
    state.scheduleDraft = Array.from(rows).map((r, i) => ({
      id: `sch_${String(i + 1).padStart(2, "0")}`,
      title: r.querySelector(".sc-title").value.trim() || "固定日程",
      date: r.querySelector(".sc-date").value.trim() || "2026-12-23",
      start_time: r.querySelector(".sc-start").value.trim() || "14:00",
      end_time: r.querySelector(".sc-end").value.trim() || "15:40",
      location: r.querySelector(".sc-loc").value.trim(),
    }));
  }

  async function saveProfileModal() {
    syncScheduleDraftFromDom();
    const payload = {
      student_name: $("#pf-name").value.trim() || "林同学",
      grade: $("#pf-grade").value.trim() || "2024级",
      year_label: $("#pf-year").value.trim() || "大三",
      education: $("#pf-edu").value.trim() || "本科生",
      major_category: $("#pf-major").value.trim() || "工科",
      gpa: parseFloat($("#pf-gpa").value) || 3.45,
      failed_courses: parseInt($("#pf-failed").value, 10) || 0,
      second_class_credits: parseFloat($("#pf-sc").value) || 2.5,
      second_class_required: parseFloat($("#pf-sc-req").value) || 4.0,
      schedule: state.scheduleDraft,
    };
    try {
      state.profile = await api("/api/profile", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      renderProfileStrip();
      closeModal("modal-profile");
      showToast("个人校园画像已保存！后续解析与冲突检测将立即生效");
    } catch (e) {
      showToast(`保存失败：${e.message}`);
    }
  }

  // ---------- 弹窗：导入本校规章 ----------
  async function submitRuleUpload() {
    const title = $("#up-title").value.trim() || "本校规章手册";
    const category = $("#up-category").value.trim() || "本校自定义规章";
    const sourceRef = $("#up-source").value.trim() || `《${title}》`;
    const content = $("#up-content").value.trim();
    if (content.length < 10) {
      showToast("规章正文至少需要 10 个字");
      return;
    }
    const btn = $("#btn-submit-upload");
    btn.disabled = true;
    try {
      const res = await api("/api/rules/upload", {
        method: "POST",
        body: JSON.stringify({ title, category, source_ref: sourceRef, content }),
      });
      closeModal("modal-upload");
      $("#up-content").value = "";
      await Promise.all([loadHealth(), loadRulesList()]);
      showToast(`导入成功！已自动切片 ${res.inserted_chunks} 条并重建 BM25 索引`);
    } catch (e) {
      showToast(`导入失败：${e.message}`);
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- 弹窗：沟通草稿 ----------
  async function openDraftModal(eventId) {
    if (!eventId) return;
    try {
      const res = await api("/api/action/draft", {
        method: "POST",
        body: JSON.stringify({ event_id: eventId, draft_type: "auto" }),
      });
      $("#draft-recipient").value = res.recipient || "";
      $("#draft-subject").value = res.subject_line || "";
      $("#draft-body").value = res.body || "";
      openModal("modal-draft");
    } catch (e) {
      showToast(`生成草稿失败：${e.message}`);
    }
  }

  // ---------- 事件绑定 ----------
  function bindEvents() {
    $("#btn-parse-notice").addEventListener("click", parseCurrentNotice);
    $("#btn-clear-input").addEventListener("click", () => {
      $("#input-raw-text").value = "";
      state.imageBase64 = null;
      $("#image-file-name").textContent = "未选择图片";
      $("#image-preview-wrap").classList.add("hidden");
      $("#btn-clear-image").classList.add("hidden");
    });

    $("#input-image-file").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        state.imageBase64 = reader.result;
        $("#image-file-name").textContent = file.name;
        $("#image-preview").src = reader.result;
        $("#image-preview-wrap").classList.remove("hidden");
        $("#btn-clear-image").classList.remove("hidden");
      };
      reader.readAsDataURL(file);
    });

    $("#btn-clear-image").addEventListener("click", () => {
      state.imageBase64 = null;
      $("#input-image-file").value = "";
      $("#image-file-name").textContent = "未选择图片";
      $("#image-preview-wrap").classList.add("hidden");
      $("#btn-clear-image").classList.add("hidden");
    });

    $("#btn-open-draft").addEventListener("click", () => {
      if (state.currentEvent) openDraftModal(state.currentEvent.event_id);
    });

    $("#toggle-archived").addEventListener("change", loadTasks);
    $("#btn-ask-rule").addEventListener("click", askRuleQuestion);
    $("#input-rule-question").addEventListener("keydown", (e) => {
      if (e.key === "Enter") askRuleQuestion();
    });
    $("#btn-refresh-bench").addEventListener("click", loadBenchmark);

    $("#btn-open-profile").addEventListener("click", openProfileModal);
    $("#btn-add-schedule").addEventListener("click", () => {
      syncScheduleDraftFromDom();
      state.scheduleDraft.push({
        id: "",
        title: "新增固定课程",
        date: "2026-12-26",
        start_time: "14:00",
        end_time: "16:00",
        location: "教学楼",
      });
      renderScheduleEditor();
    });
    $("#btn-save-profile").addEventListener("click", saveProfileModal);

    $("#btn-open-upload").addEventListener("click", () => openModal("modal-upload"));
    $("#btn-open-upload-inline").addEventListener("click", () => openModal("modal-upload"));
    $("#up-file").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      if (!$("#up-title").value.trim()) {
        $("#up-title").value = file.name.replace(/\.(txt|md)$/i, "");
      }
      const reader = new FileReader();
      reader.onload = () => {
        $("#up-content").value = String(reader.result || "");
      };
      reader.readAsText(file, "utf-8");
    });
    $("#btn-submit-upload").addEventListener("click", submitRuleUpload);

    $("#btn-copy-draft").addEventListener("click", async () => {
      const text = `主题：${$("#draft-subject").value}\n\n${$("#draft-body").value}`;
      try {
        await navigator.clipboard.writeText(text);
        showToast("已复制到剪贴板，可直接粘贴发送！");
      } catch (_) {
        $("#draft-body").select();
        document.execCommand("copy");
        showToast("草稿正文已复制！");
      }
    });

    document.querySelectorAll("[data-close]").forEach((el) => {
      el.addEventListener("click", () => closeModal(el.dataset.close));
    });
  }

  async function init() {
    initTabs();
    initRuleQuickQuestions();
    bindEvents();
    await Promise.all([loadHealth(), loadProfile(), loadSeedNotices(), loadRulesList(), loadBenchmark()]);
  }

  init();
})();
