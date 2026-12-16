/* 座位圖：依後端 layout（null 為走道）繪製，約每 2 秒輪詢同步，鍵盤方向鍵移動。window.CPSeatMap。
 * create(container, opts) -> { setShowtime(id), setPicked(labels), setLocked(bool), refreshNow(), getData(), stop() }
 * opts: onToggle(label)         點可選／已選座位
 *       onBlocked(label,status) 點不可選座位（held/sold/unavailable/mine…）
 *       onData(data, prev)      每次取得新座位資料（含 server_time）
 *       onSync(info)            { ok, at(ms), error(ApiError|null), retryMs }
 * 狀態：available(可選)、selected(本機已選)、held(他人保留)、holding(我保留中、尚未付款)、bought(我已購買)、sold(他人已售)、unavailable(初始不開放)。
 * 後端對本人已付款座位回 status=sold 且 mine=true，對本人保留座位回 status=held 且 mine=true，兩者在此分開呈現。 */
(function () {
  'use strict';
  var Api = window.CPApi, U = window.CPU, esc = U.esc;
  var TEXT = { available: '可選', selected: '已選', held: '他人保留中，不可選', holding: '你保留中，尚未付款', bought: '你已購買', sold: '已售出，不可選', unavailable: '不開放選位' };
  var POLL_MS = 2000;

  function create(container, opts) {
    opts = opts || {};
    container.classList.add('cp-seatmap');
    var showtimeId = null, data = null, builtKey = null, picked = {}, locked = false;
    var timer = null, ctl = null, fails = 0, focusLabel = null, grid = [], byLabel = {}, stopped = false;

    function statusOf(seat) {
      if (!seat) return 'unavailable';
      if (seat.status === 'sold') return seat.mine ? 'bought' : 'sold';
      if (seat.status === 'held') return seat.mine ? 'holding' : 'held';
      if (seat.status === 'unavailable') return 'unavailable';
      return picked[seat.label] ? 'selected' : 'available';
    }

    function build() {
      var seatBy = {};
      data.seats.forEach(function (s) { seatBy[s.label] = s; });
      grid = []; byLabel = {};
      var cols = 0, aisles = 0;
      data.layout.forEach(function (row) { var c = 0, a = 0; row.forEach(function (l) { if (l === null) a++; else c++; }); cols = Math.max(cols, c); aisles = Math.max(aisles, a); });
      var html = ['<div class="cp-scroll" tabindex="-1"><div class="cp-scroll-in" style="--ncols:' + cols + ';--naisle:' + aisles + '">',
        '<div class="cp-screen" aria-hidden="true"><span>銀幕</span></div>',
        '<div class="cp-seat-grid" role="group" aria-label="座位圖，方向鍵移動，Enter 或空白鍵選取">'];
      data.layout.forEach(function (row, ri) {
        var first = row.filter(Boolean)[0] || '';
        var rowName = first.charAt(0);
        grid.push(row.slice());
        html.push('<div class="cp-row" data-row="' + esc(rowName) + '"><span class="cp-row-label" aria-hidden="true">' + esc(rowName) + '</span>');
        row.forEach(function (label, ci) {
          if (label === null) { html.push('<span class="cp-aisle" aria-hidden="true"></span>'); return; }
          html.push('<button type="button" class="cp-seat" data-seat="' + esc(label) + '" data-r="' + ri + '" data-c="' + ci + '" tabindex="-1">' +
            '<span class="cp-seat-num">' + esc(label.slice(1)) + '</span></button>');
          byLabel[label] = seatBy[label] || null;
        });
        html.push('<span class="cp-row-label" aria-hidden="true">' + esc(rowName) + '</span></div>');
      });
      html.push('</div></div><p class="cp-scroll-hint">座位區可左右滑動</p><ul class="cp-legend" aria-label="圖例">' +
        '<li><i class="cp-seat-key is-free"></i>可選</li><li><i class="cp-seat-key is-selected"></i>已選</li>' +
        '<li><i class="cp-seat-key is-holding"></i>你保留中（未付款）</li><li><i class="cp-seat-key is-bought"></i>你已購買</li>' +
        '<li><i class="cp-seat-key is-held"></i>他人保留中</li><li><i class="cp-seat-key is-sold"></i>已售出</li>' +
        '<li><i class="cp-seat-key is-unavailable"></i>不開放</li><li><i class="cp-aisle-key"></i>走道</li></ul>');
      container.innerHTML = html.join('');

      builtKey = showtimeId + '|' + JSON.stringify(data.layout);
    }

    function patch() {
      if (!data) return;
      var seatBy = {};
      data.seats.forEach(function (s) { seatBy[s.label] = s; });
      var any = false, firstOpen = null;
      container.querySelectorAll('.cp-seat').forEach(function (b) {
        var label = b.dataset.seat, st = statusOf(seatBy[label]);
        byLabel[label] = seatBy[label] || null;
        b.className = 'cp-seat is-' + (st === 'available' ? 'free' : st);
        b.setAttribute('aria-pressed', st === 'selected' ? 'true' : 'false');
        b.setAttribute('aria-label', label.charAt(0) + ' 排 ' + label.slice(1) + ' 號，' + TEXT[st]);
        var blocked = !(st === 'available' || st === 'selected') || (locked && st !== 'selected');
        b.setAttribute('aria-disabled', blocked ? 'true' : 'false');
        b.dataset.status = st;
        if (!firstOpen && (st === 'available' || st === 'selected')) firstOpen = b;
        if (label === focusLabel) { b.tabIndex = 0; any = true; } else b.tabIndex = -1;
      });
      if (!any) { var f = firstOpen || container.querySelector('.cp-seat'); if (f) { f.tabIndex = 0; focusLabel = f.dataset.seat; } }
      container.classList.toggle('is-locked', locked);
    }

    function apply(next) {
      var prev = data;
      data = next;
      var key = showtimeId + '|' + JSON.stringify(next.layout);
      var hadFocus = container.contains(document.activeElement) && document.activeElement.dataset && document.activeElement.dataset.seat;
      if (key !== builtKey) build();
      patch();
      if (hadFocus) { var el = container.querySelector('[data-seat="' + hadFocus + '"]'); if (el) el.focus({ preventScroll: true }); }
      if (opts.onData) opts.onData(next, prev);
    }

    function schedule(ms) { clearTimeout(timer); if (!stopped && showtimeId) timer = setTimeout(poll, ms); }

    function poll() {
      if (!showtimeId || stopped) return;
      if (document.hidden) { schedule(POLL_MS); return; }
      var id = showtimeId, ep = opts.getEpoch ? opts.getEpoch() : 0;
      if (ctl) ctl.abort();
      ctl = new AbortController();
      Api.seats(id, { signal: ctl.signal, timeout: 6000 }).then(function (d) {
        if (id !== showtimeId) return;
        if (opts.getEpoch && opts.getEpoch() !== ep) { schedule(0); return; } // 回應期間身分已變：mine 屬於舊身分，丟棄並立刻重抓
        fails = 0;
        apply(d);
        if (opts.onSync) opts.onSync({ ok: true, at: Date.now(), error: null });
        schedule(POLL_MS);
      }, function (err) {
        if (id !== showtimeId || (err && err.code === 'aborted')) return;
        fails++;
        if (!data) container.innerHTML = '<p class="cp-loading" role="status">' + (err && err.code === 'no_snapshot' ? '此場次的座位圖尚未公布，暫無可選座位。' : '座位資料暫時讀不到（' + esc((err && err.message) || '連線問題') + '），會自動重試。') + '</p>';
        var wait = Math.min(POLL_MS * Math.pow(2, Math.min(fails, 3)), 10000);
        if (opts.onSync) opts.onSync({ ok: false, at: Date.now(), error: err, retryMs: wait });
        schedule(wait);
      });
    }

    function move(b, key) {
      var r = +b.dataset.r, c = +b.dataset.c, row = grid[r], nr = r, nc = c, step;
      function pick(rr, cc, dir) { var line = grid[rr], i = cc; while (i >= 0 && i < line.length && line[i] === null) i += dir; return i >= 0 && i < line.length ? i : -1; }
      if (key === 'ArrowLeft' || key === 'ArrowRight') {
        step = key === 'ArrowLeft' ? -1 : 1; nc = pick(r, c + step, step); if (nc < 0) return null;
      } else if (key === 'Home') { nc = pick(r, 0, 1); } else if (key === 'End') { nc = pick(r, row.length - 1, -1); }
      else if (key === 'ArrowUp' || key === 'ArrowDown') {
        nr = r + (key === 'ArrowUp' ? -1 : 1); if (nr < 0 || nr >= grid.length) return null;
        nc = grid[nr][c] !== null ? c : (pick(nr, c, 1) >= 0 ? pick(nr, c, 1) : pick(nr, c, -1));
      } else return null;
      return container.querySelector('.cp-seat[data-r="' + nr + '"][data-c="' + nc + '"]');
    }

    container.addEventListener('click', function (e) {
      var b = e.target.closest('.cp-seat'); if (!b) return;
      focusLabel = b.dataset.seat;
      var st = b.dataset.status;
      if (b.getAttribute('aria-disabled') === 'true') { if (opts.onBlocked) opts.onBlocked(b.dataset.seat, st, locked); return; }
      if (opts.onToggle) opts.onToggle(b.dataset.seat);
    });
    container.addEventListener('focusin', function (e) { var b = e.target.closest('.cp-seat'); if (b) focusLabel = b.dataset.seat; });
    container.addEventListener('keydown', function (e) {
      var b = e.target.closest('.cp-seat'); if (!b) return;
      if (e.key === ' ' || e.key === 'Enter') return; // button 預設行為會觸發 click
      var next = move(b, e.key);
      if (next === null && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].indexOf(e.key) < 0) return;
      e.preventDefault();
      if (next) { b.tabIndex = -1; next.tabIndex = 0; focusLabel = next.dataset.seat; next.focus(); }
    });
    document.addEventListener('visibilitychange', function () { if (!document.hidden && showtimeId) { clearTimeout(timer); poll(); } });

    return {
      setShowtime: function (id) {
        if (id === showtimeId) return;
        showtimeId = id; data = null; builtKey = null; fails = 0; focusLabel = null;
        if (ctl) ctl.abort();
        clearTimeout(timer);
        if (!id) { container.innerHTML = ''; return; }
        container.innerHTML = '<p class="cp-loading" role="status">座位圖載入中…</p>';
        poll();
      },
      setPicked: function (labels) { picked = {}; labels.forEach(function (l) { picked[l] = true; }); patch(); },
      setLocked: function (v) { locked = !!v; patch(); },
      refreshNow: function () { if (showtimeId) { clearTimeout(timer); poll(); } },
      getData: function () { return data; },
      statusOf: function (label) { return statusOf(byLabel[label]); },
      stop: function () { stopped = true; clearTimeout(timer); if (ctl) ctl.abort(); }
    };
  }
  window.CPSeatMap = { create: create, POLL_MS: POLL_MS };
})();
