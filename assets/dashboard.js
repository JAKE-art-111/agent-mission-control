/* dashboard.js — Agent Mission Control 主逻辑（实时版）
 *
 * 数据层：window.MCLive（live-source.js），通过 SSE 连接后端 /api/stream，
 * 读取 ~/.dsh/sessions 下 DeepSeek Harness 的真实会话日志。
 *
 * 渲染层沿用原设计：Agent 侧栏 / 任务看板 / 详情面板 / 活动流 / 图表。
 */
(function () {
  'use strict';

  var PHASES = ['任务启动', '读取分析', '工具调用', '编辑实现', '验证测试', '完成'];

  /* ================= 全局状态 ================= */
  var state = {
    selectedId: null,
    paused: false,
    feedCount: 0,
    taskEls: {},          // id -> card element
    agentMap: {},         // agent id -> {name, short, color}
    lastTokens: 0,        // 用于吞吐图差分
    booted: false
  };

  var $ = function (sel) { return document.querySelector(sel); };
  var SRC = window.MCLive;

  function fmtTokens(n) {
    if (!n) return '0';
    if (n >= 1000000) return (n / 1000000).toFixed(2) + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
    return String(n);
  }
  function fmtElapsed(s) {
    s = s || 0;
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
    if (h) return h + 'h ' + m + 'm';
    return (m ? m + 'm ' : '') + ss + 's';
  }

  /* ================= 渲染：Agent 列表 ================= */
  function renderAgents() {
    var agents = SRC.agents || [];
    var html = '';
    agents.forEach(function (a) {
      var pill = a.status === 'running'
        ? '<span class="status-pill status-running">运行中</span>'
        : '<span class="status-pill status-idle">空闲</span>';
      html += '<div class="agent-item" data-agent="' + escAttr(a.id) + '" style="--c:' + escAttr(a.color || '#4f8cff') + '">'
        + '<div class="agent-avatar" style="color:' + escAttr(a.color || '#4f8cff') + ';border-color:' + escAttr(a.color || '#4f8cff') + '55">' + esc(a.short || 'DSH') + '</div>'
        + '<div class="agent-info">'
        + '<div class="agent-name">' + esc(a.name) + ' ' + pill + '</div>'
        + '<div class="agent-task">' + esc(a.task || '—') + '</div>'
        + '<div class="agent-meta">' + (a.sessions || 0) + ' 会话</div>'
        + '</div></div>';
    });
    $('#agentList').innerHTML = html;
    $('#agentCount').textContent = agents.length;
  }

  /* ================= 渲染：看板 ================= */
  function renderCard(t) {
    var el = document.createElement('div');
    el.className = 'task-card' + (t.id === state.selectedId ? ' selected' : '');
    el.dataset.id = t.id;

    var a = state.agentMap[t.agent] || {};
    var body;
    if (t.status === 'running') {
      body = '<div class="progress indeterminate"><i style="width:' + (t.progress || 0) + '%"></i></div>'
        + '<div class="progress-line"><span>' + PHASES[t.phaseIdx || 0] + '</span><span>' + Math.floor(t.progress || 0) + '%</span></div>';
    } else {
      body = '<div class="progress-line"><span style="color:var(--accent2);">✓ 完成</span><span>' + fmtElapsed(t.elapsed) + '</span></div>';
    }

    el.innerHTML = '<div class="task-title">' + esc(t.title) + '</div>'
      + '<div class="task-repo">' + esc(t.cwd || '—') + '</div>'
      + '<div class="task-tags">'
      + '<span class="agent-tag" style="background:' + (a.color || '#4f8cff') + '22;color:' + (a.color || '#4f8cff') + '">' + esc(a.short || 'DSH') + '</span>'
      + '<span class="task-meta-inline">' + fmtTokens(t.tokens) + ' tok</span>'
      + '</div>' + body;
    return el;
  }

  function mountCard(t) {
    var colStatus = (t.status === 'running') ? 'running' : 'done';
    var col = document.querySelector('.col[data-status="' + colStatus + '"] .col-body');
    if (!col) return;
    var el = renderCard(t);
    if (colStatus === 'done') col.appendChild(el);
    else col.insertBefore(el, col.firstChild);
    state.taskEls[t.id] = el;
  }

  function renderBoard() {
    document.querySelectorAll('.col .col-body').forEach(function (b) { b.innerHTML = ''; });
    state.taskEls = {};
    (SRC.tasks || []).forEach(mountCard);
    refreshCounts();
  }

  function refreshCounts() {
    var counts = { queued: 0, running: 0, review: 0, done: 0 };
    (SRC.tasks || []).forEach(function (t) { counts[t.status === 'running' ? 'running' : 'done']++; });
    document.querySelectorAll('.col').forEach(function (col) {
      col.querySelector('[data-col-count]').textContent = counts[col.dataset.status];
    });
    $('#boardTotal').textContent = (SRC.tasks || []).length;
    return counts;
  }

  function pushDist() {
    if (window.MCCharts) window.MCCharts.setDist(refreshCounts());
  }

  /* ================= 渲染：详情面板 ================= */
  function findTask(id) {
    var tasks = SRC.tasks || [];
    for (var i = 0; i < tasks.length; i++) if (tasks[i].id === id) return tasks[i];
    return null;
  }

  function selectTask(id) {
    state.selectedId = id;
    document.querySelectorAll('.task-card').forEach(function (c) {
      c.classList.toggle('selected', c.dataset.id === id);
    });
    var t = findTask(id);
    if (!t) return;
    $('#dTitle').textContent = t.title;
    $('#dRepo').textContent = t.cwd || '—';
    var a = state.agentMap[t.agent] || {};
    $('#dAgent').textContent = a.name || '—';
    $('#dBranch').textContent = t.cwd || '—';
    renderRing(t);
    renderTrace(t);
    renderFiles(t);
    updateDetailMeta(t);
  }

  function renderRing(t) {
    var C = 213.6;
    $('#ringBar').style.strokeDashoffset = C * (1 - (t.progress || 0) / 100);
    $('#ringNum').textContent = Math.floor(t.progress || 0) + '%';
    $('#dPhase').textContent = t.status === 'done' ? '已完成' : '当前阶段：' + (PHASES[t.phaseIdx || 0] || '进行中');
    $('#dStep').textContent = '会话 ' + String(t.id == null ? '' : t.id).slice(0, 8);
  }

  function updateDetailMeta(t) {
    $('#dElapsed').textContent = fmtElapsed(t.elapsed);
    $('#dTokens').textContent = fmtTokens(t.tokens);
  }

  function renderTrace(t) {
    var html = '';
    (t.trace || []).slice(-14).forEach(function (s) {
      html += '<div class="trace-item">'
        + '<span class="trace-dot t-' + (s.type || 'think') + '"></span>'
        + '<div class="trace-body">'
        + '<div class="trace-name">' + esc(s.name || '') + '<time>' + (s.time || '') + '</time></div>'
        + '<div class="trace-desc">' + esc(s.desc || '') + '</div>'
        + '</div></div>';
    });
    $('#dTrace').innerHTML = html || '<div style="padding:0.4rem 0;color:var(--muted);font-size:0.75rem;">尚无轨迹</div>';
    var box = $('#dTrace');
    box.scrollTop = box.scrollHeight;
  }

  function renderFiles(t) {
    var html = '';
    (t.files || []).forEach(function (f) {
      var total = Math.max(1, (f.a || 0) + (f.d || 0));
      var wa = Math.round(52 * (f.a || 0) / total), wd = 52 - wa;
      html += '<div class="file-row">'
        + '<span class="file-name">' + esc(f.name) + '</span>'
        + '<span class="file-stat"><span class="a">+' + (f.a || 0) + '</span> <span class="d">-' + (f.d || 0) + '</span></span>'
        + '<span class="file-bar"><span class="fa" style="width:' + wa + 'px"></span><span class="fd" style="width:' + wd + 'px"></span></span>'
        + '</div>';
    });
    $('#dFiles').innerHTML = html || '<div style="color:var(--muted);font-size:0.72rem;">暂无文件变更</div>';
  }

  /* ================= 渲染：活动流 ================= */
  function feedLine(agentId, msg, lv, timeStr) {
    var box = $('#feed');
    var line = document.createElement('div');
    line.className = 'feed-line' + (lv ? ' ' + lv : '');
    var a = state.agentMap[agentId] || {};

    var timeEl = document.createElement('span');
    timeEl.className = 'feed-time';
    timeEl.textContent = timeStr || '';

    var agentEl = document.createElement('span');
    agentEl.className = 'feed-agent';
    if (a.color) agentEl.style.color = a.color;
    agentEl.textContent = a.short || '?';

    var msgEl = document.createElement('span');
    msgEl.className = 'feed-msg';
    msgEl.textContent = msg == null ? '' : msg;  // textContent 赋值，杜绝 HTML 注入

    line.appendChild(timeEl);
    line.appendChild(agentEl);
    line.appendChild(msgEl);

    box.appendChild(line);
    while (box.children.length > 80) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
    state.feedCount++;
    $('#feedCount').textContent = state.feedCount;
  }

  // 汇总所有会话的 feed 条目（按最近活跃排序）
  function renderFeed() {
    $('#feed').innerHTML = '';
    state.feedCount = 0;
    var rows = [];
    (SRC.tasks || []).forEach(function (t) {
      (t.feed || []).forEach(function (f) {
        rows.push({ agent: t.agent, msg: f.msg, time: f.time, ts: t.lastActivity });
      });
      // 把最新 trace 也作为活动
      var tr = (t.trace || []);
      if (tr.length) {
        var last = tr[tr.length - 1];
        rows.push({ agent: t.agent, msg: esc(last.name) + ' · ' + esc(last.desc || ''), time: last.time, ts: t.lastActivity });
      }
    });
    rows.sort(function (x, y) { return (y.ts || 0) - (x.ts || 0); });
    rows.slice(0, 40).forEach(function (r) {
      feedLine(r.agent, r.msg, '', r.time);
    });
  }

  /* ================= 统计 / 配额 ================= */
  function renderStats() {
    var s = SRC.stats || {};
    var running = s.running || 0;
    var totalAgents = (SRC.agents || []).length;
    $('#statAgents').innerHTML = running + '<small> / ' + totalAgents + '</small>';
    $('#statAgentsDelta').textContent = running ? running + ' 个会话进行中' : '暂无进行中会话';

    $('#statDone').textContent = s.doneToday || 0;
    $('#statDoneDelta').textContent = '累计已完成会话';

    var m = (s.tokensToday || 0) / 1000000;
    $('#statTokens').innerHTML = m.toFixed(2) + '<small> M</small>';
    $('#statTokensDelta').textContent = '≈ ¥ ' + (s.costToday || 0).toFixed(2);

    $('#statPending').textContent = '0';
    $('#statPendingDelta').textContent = '无阻塞';

    // 配额条
    $('#quotaToken').style.width = Math.min(96, (s.tokensToday || 0) / 20000) + '%';
    $('#quotaTokenText').textContent = m.toFixed(2) + 'M / 20M';
    $('#quotaCost').style.width = Math.min(96, (s.costToday || 0) / 0.5) + '%';
    $('#quotaCostText').textContent = '¥' + (s.costToday || 0).toFixed(1) + ' / ¥50';
    $('#quotaSess').style.width = Math.min(96, totalAgents * 10) + '%';
    $('#quotaSessText').textContent = totalAgents + ' / 10';

    // 吞吐图差分
    var delta = 0;
    if (state.lastTokens > 0) delta = Math.max(0, (s.tokensToday || 0) - state.lastTokens);
    state.lastTokens = s.tokensToday || 0;
    if (window.MCCharts && state.booted) {
      window.MCCharts.pushThroughput(Math.round(delta * 0.4), Math.round(delta * 0.6));
    }
    $('#tpsNow').textContent = '● ' + (running ? (delta || 0) + ' tok/Δ' : '待机');
  }

  /* ================= 时钟 / 事件 ================= */
  function startClock() {
    var el = $('#clock');
    function tick() { el.textContent = new Date().toTimeString().slice(0, 8); }
    tick();
    setInterval(tick, 1000);
  }

  function bindEvents() {
    $('#board').addEventListener('click', function (e) {
      var card = e.target.closest('.task-card');
      if (card) selectTask(card.dataset.id);
    });
    $('#btnSim').addEventListener('click', function () {
      state.paused = !state.paused;
      this.textContent = state.paused ? '恢复刷新' : '暂停刷新';
    });
    $('#agentList').addEventListener('click', function (e) {
      var item = e.target.closest('.agent-item');
      if (!item) return;
      var t = (SRC.tasks || []).filter(function (x) { return x.agent === item.dataset.agent; })[0];
      if (t) selectTask(t.id);
    });
    // 审批卡默认隐藏（真实 DSH 无审批流，保留空态）
    $('#approvalCard').style.display = 'none';
    $('#approvalEmpty').style.display = '';
  }

  /* ================= 快照应用 ================= */
  function buildAgentMap() {
    state.agentMap = {};
    (SRC.agents || []).forEach(function (a) {
      state.agentMap[a.id] = { name: a.name, short: a.short || a.name.slice(0, 2), color: a.color };
    });
  }

  function applySnapshot(snap, isDelta) {
    if (state.paused && isDelta) return;
    buildAgentMap();
    renderAgents();
    renderBoard();
    renderStats();
    if (!isDelta) renderFeed();
    pushDist();

    // 选中会话保持
    if (state.selectedId) {
      var t = findTask(state.selectedId);
      if (t) {
        selectTask(state.selectedId);
      } else {
        state.selectedId = null;
      }
    }
    if (!state.selectedId) {
      var first = (SRC.tasks || []).filter(function (t) { return t.status === 'running'; })[0] || (SRC.tasks || [])[0];
      if (first) selectTask(first.id);
    }
    state.booted = true;
  }

  /* ================= 启动 ================= */
  function init() {
    bindEvents();
    startClock();

    if (!SRC) {
      $('#feed').innerHTML = '<div class="feed-line"><span class="feed-msg" style="color:var(--warn);">未连接实时数据源（请通过 server.py 启动后访问）</span></div>';
      return;
    }

    SRC.onSnapshot = function (snap) { applySnapshot(snap, false); };
    SRC.onDelta = function (snap) { applySnapshot(snap, true); };
    SRC.connect();

    // 连接状态提示
    feedLine('__sys__', '正在连接 DeepSeek Harness 数据源…', 'lv-ok');
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  // 属性上下文转义：额外转义引号，防止属性逃逸
  function escAttr(s) {
    return esc(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;').replace(/`/g, '&#96;');
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
