/* live-source.js — DeepSeek Harness 实时数据源
 * 通过 SSE 连接后端 /api/stream，把真实会话数据喂给 dashboard。
 * 暴露 window.MCLive，供 dashboard.js 在 init 时使用。
 */
(function () {
  'use strict';

  var API_BASE = window.MC_API_BASE || '';

  function LiveSource() {
    this.agents = [];
    this.tasks = [];
    this.stats = { doneToday: 0, running: 0, tokensToday: 0, costToday: 0 };
    this.onSnapshot = null;   // function(snapshot)
    this.onDelta = null;      // function(snapshot)  —— 后续有变化时调用
    this._es = null;
  }

  LiveSource.prototype.connect = function () {
    var self = this;
    var url = API_BASE + '/api/stream';
    try {
      this._es = new EventSource(url);
    } catch (e) {
      this._fallbackPoll();
      return;
    }

    this._es.addEventListener('snapshot', function (ev) {
      var snap;
      try { snap = JSON.parse(ev.data); } catch (e) { return; }
      self._apply(snap);
      var first = !self._gotFirst;
      self._gotFirst = true;
      if (first && self.onSnapshot) self.onSnapshot(snap);
      else if (!first && self.onDelta) self.onDelta(snap);
    });

    this._es.onerror = function () {
      // EventSource 会自动重连；这里仅保证有兜底轮询
      if (!self._pollTimer) {
        self._pollTimer = setInterval(function () {
          if (self._es && self._es.readyState === 1) return;
          self._fallbackPoll();
        }, 5000);
      }
    };
  };

  LiveSource.prototype._fallbackPoll = function () {
    var self = this;
    fetch(API_BASE + '/api/snapshot')
      .then(function (r) { return r.json(); })
      .then(function (snap) { self._apply(snap); if (self.onDelta) self.onDelta(snap); })
      .catch(function () {});
  };

  LiveSource.prototype._apply = function (snap) {
    this.agents = snap.agents || [];
    this.tasks = snap.tasks || [];
    if (snap.stats) this.stats = snap.stats;
  };

  LiveSource.prototype.disconnect = function () {
    if (this._es) { this._es.close(); this._es = null; }
    if (this._pollTimer) { clearInterval(this._pollTimer); this._pollTimer = null; }
  };

  window.MCLive = new LiveSource();
})();
