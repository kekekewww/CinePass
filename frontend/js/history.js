/* 歷史訂單視圖：window.CPHistory。classic script，IIFE，依賴 CPU／CPApi／CPTicket（需先載入）。
 * mount(container, opts) -> { refresh(), destroy() }
 *   opts.userId：會員編號（離線快取鍵 history.<userId>）
 *   opts.onResume(order)：按「回到付款」時呼叫（僅 held 且未逾時才顯示該按鈕）
 *   opts.onNotice(text, type)：可選，回報離線／錯誤訊息（type: warn | error）
 * 全部網路請求走 window.CPApi；動態文字一律 CPU.esc 轉義。 */
(function () {
  'use strict';
  var U = window.CPU, A = window.CPApi, T = window.CPTicket;
  var TICK_MS = 1000;   // 保留倒數更新（每秒，只改文字）
  var POLL_MS = 4000;   // 展開中的電子票重抓（僅頁面可見時）
  var FILTERS = [
    { f: 'all', label: '全部' },
    { f: 'held', label: '保留中' },
    { f: 'paid', label: '已付款' },
    { f: 'other', label: '其他' }
  ];
  var seq = 0;

  function esc(s) { return U.esc(s); }

  // 快取時間以台北時間（UTC+8）顯示
  function stamp(at) {
    if (typeof at !== 'number' || isNaN(at)) return '未知';
    return new Date(at + 8 * 3600 * 1000).toISOString().slice(0, 19).replace('T', ' ');
  }
  // 保留剩餘秒數（以伺服器時間校正）；無法解析回 null
  function remainSec(expiresAt) {
    var exp = U.parseTime(expiresAt);
    return isNaN(exp) ? null : (exp - A.serverNow()) / 1000;
  }
  function cdText(expiresAt) {
    var s = remainSec(expiresAt);
    if (s === null) return '剩餘時間未知';
    return s <= 0 ? '已逾時' : '保留中，剩餘 ' + U.fmtCountdown(s);
  }
  function matches(o, f) {
    if (f === 'all') return true;
    if (f === 'held') return o.status === 'held';
    if (f === 'paid') return o.status === 'paid';
    return o.status !== 'held' && o.status !== 'paid';
  }
  function skeleton() {
    var btns = FILTERS.map(function (x) {
      return '<button type="button" class="btn hi-filter" data-act="filter" data-f="' + x.f +
        '" aria-pressed="' + (x.f === 'all' ? 'true' : 'false') + '">' + x.label + '</button>';
    }).join('');
    return '<div class="hi-offline msg" data-type="warn" role="alert" hidden></div>' +
      '<div class="hi-error msg" data-type="error" role="alert" hidden></div>' +
      '<p class="note hi-status" role="status" aria-live="polite"></p>' +
      '<div class="hi-filters" role="group" aria-label="依狀態篩選">' + btns + '</div>' +
      '<p class="note">票價為下單當下快照，之後調價不影響。</p>' +
      '<div class="hi-list"></div>';
  }

  function mount(container, opts) {
    opts = opts || {};
    var pfx = 'hi' + (++seq);
    var key = 'history.' + opts.userId;
    var root = document.createElement('div');
    root.className = 'hi-root';
    root.innerHTML = skeleton();
    container.appendChild(root);

    var listEl = root.querySelector('.hi-list');
    var statusEl = root.querySelector('.hi-status');
    var offEl = root.querySelector('.hi-offline');
    var errEl = root.querySelector('.hi-error');

    var st = {
      destroyed: false,
      loaded: false,       // 是否已有可顯示的訂單（線上或快取）
      orders: [],          // 列表（後端順序，最新在前）
      err: '',             // 目前的錯誤訊息
      filter: 'all',
      inflight: null,      // 進行中的列表請求
      queued: false,       // 進行中又收到 refresh：完成後補跑一次
      expanded: {},        // orderId -> true（已展開電子票）
      gone: {},            // orderId -> true（確認已不存在，不再補查）
      tk: {},              // orderId -> { order, offline?, err? } 電子票明細狀態
      busy: {},            // orderId -> true（明細請求進行中，避免重疊）
      paint: {},           // orderId -> 上次寫入票券區的 HTML（避免無變化時重繪）
      notified: {},        // orderId -> true（已因逾時觸發過 refresh）
      tickTimer: 0,
      pollTimer: 0
    };

    // 身分守門：app 提供 verify()（核對 /auth/me）與 isCurrent()（這個視圖是否仍屬於目前身分）。
    // 換人後 app 會 destroy 這個視圖；遲到的回應即使抵達也不寫快取、不更新畫面。
    function current() { return !st.destroyed && (typeof opts.isCurrent !== 'function' || opts.isCurrent()); }
    function verified() {
      if (typeof opts.verify !== 'function') return Promise.resolve(true);
      return Promise.resolve(opts.verify()).then(function (r) { return r !== 'changed' && r !== 'out' && current(); }, function () { return current(); });
    }
    function unauthorized(e) {
      if (!e || e.status !== 401) return false;
      if (current()) {
        U.dropIdentityData();
        destroy();
        if (typeof opts.onUnauthorized === 'function') opts.onUnauthorized();
      }
      return true;
    }
    function notify(text, type) {
      if (typeof opts.onNotice === 'function') opts.onNotice(text, type);
    }
    function setStatus(text) { statusEl.textContent = text || ''; }
    function showBox(el, text) { el.textContent = text || ''; el.hidden = !text; }

    function findOrder(id) {
      for (var i = 0; i < st.orders.length; i++) {
        if (String(st.orders[i].id) === String(id)) return st.orders[i];
      }
      return null;
    }
    function applyOrders(list) {
      st.orders = list;
      st.loaded = true;
      // 已不存在或已非已付款的訂單，收合狀態一併清除
      Object.keys(st.expanded).forEach(function (id) {
        var o = findOrder(id);
        if (!o || o.status !== 'paid') delete st.expanded[id];
      });
    }
    function regionOf(id) {
      return root.querySelector('[data-tk="' + id + '"]');
    }

    // 票券區的 HTML（依明細狀態：載入中／離線快取／錯誤／電子票）
    function ticketsHtml(id) {
      var s = st.tk[id] || {}, h = '';
      if (s.offline) h += '<p class="msg" data-type="warn">離線快取，可能不是最新</p>';
      if (s.err) h += '<p class="msg" data-type="error">' + esc(s.err) + '</p>';
      if (s.order) h += T.renderAll(s.order) || '<p class="note">尚未出票。</p>';
      else if (!s.err) h += '<p class="note">載入電子票中…</p>';
      return h;
    }
    // 只在內容真的改變時才寫入票券區，避免 4 秒輪詢造成 QR 閃動
    function paint(id) {
      if (st.destroyed || !st.expanded[id]) return;
      var h = ticketsHtml(id);
      if (h === st.paint[id]) return;
      var region = regionOf(id);
      if (!region) return;
      st.paint[id] = h;
      region.innerHTML = h;
    }
    function setTickets(id) {
      var region = regionOf(id);
      if (!region) return;
      var h = ticketsHtml(id);
      st.paint[id] = h;
      region.innerHTML = h;
    }

    // 抓取單張訂單明細（含 qr）。只更新票券區，不重繪整個列表。
    function fetchDetail(id) {
      if (st.destroyed || st.busy[id] || st.gone[id]) return;
      st.busy[id] = true;
      verified().then(function (ok) {
        if (!ok) return null;
        return A.order(id).then(function (d) {
          if (!current()) return;
          st.tk[id] = { order: d.order };
          U.save('order.' + id, { uid: opts.userId, order: d.order });
        }, function (e) {
          if (!current() || unauthorized(e)) return;
          var prev = st.tk[id] || {};
          if (e && (e.status === 403 || e.status === 404)) {
            // 先核對過身分（verified）仍是同一人：這筆訂單已不存在或不屬於此會員。只清這一筆並停止反覆補查。
            st.gone[id] = true; delete st.expanded[id]; U.drop('order.' + id);
            st.tk[id] = { err: '這筆訂單已不存在或無法讀取，已清除本機資料。' };
            notify('訂單 #' + id + ' 已不存在或無法讀取，已清除這筆本機資料，不再重複查詢。', 'warn');
            setTimeout(refresh, 0);
            return;
          }
          fetchFail(id, e, prev);
        });
      }).then(function () {
        st.busy[id] = false;
        paint(id);
      });
    }
    function fetchFail(id, e, prev) {
        if (e && e.network) {
          var c = U.load('order.' + id, null);
          if (c && c.uid === opts.userId && c.order) st.tk[id] = { order: c.order, offline: true };
          else if (prev.order) st.tk[id] = { order: prev.order, err: '連線中斷，電子票可能不是最新' };
          else st.tk[id] = { err: (e.message || '無法連線') + '（沒有離線快取）' };

        } else {
          st.tk[id] = { order: prev.order, err: (e && e.message) || '電子票載入失敗' };
        }
    }

    function poll() {
      if (!current() || container.closest('[hidden]') || document.visibilityState === 'hidden') return;
      Object.keys(st.expanded).forEach(function (id) {
        if (st.expanded[id]) fetchDetail(id);
      });
    }

    // 每秒更新倒數文字；到 0 改顯示「已逾時」並觸發一次 refresh
    function tick() {
      if (st.destroyed) return;
      var nodes = root.querySelectorAll('[data-cd]'), expired = [];
      for (var i = 0; i < nodes.length; i++) {
        var n = nodes[i], id = n.getAttribute('data-cd');
        var s = remainSec(n.getAttribute('data-exp'));
        if (s === null) continue;
        if (s <= 0) {
          n.textContent = '已逾時';
          var rb = root.querySelector('[data-act="resume"][data-id="' + id + '"]');
          if (rb) rb.hidden = true;
          if (!st.notified[id]) { st.notified[id] = true; expired.push(id); }
        } else {
          n.textContent = '保留中，剩餘 ' + U.fmtCountdown(s);
        }
      }
      if (expired.length) refresh();
    }

    function cardHtml(o) {
      var id = o.id, pid = pfx + '-' + id;
      var tone = U.STATUS_TONE[o.status] || 'mute';
      var label = U.STATUS[o.status] || o.status;
      var held = o.status === 'held', paid = o.status === 'paid';
      var rem = held ? remainSec(o.expires_at) : null;
      var live = held && rem !== null && rem > 0;
      var open = paid && !!st.expanded[id];

      var seats = (o.items || []).map(function (it) {
        return '<li><span class="hi-seat-label">' + esc(it.label) + '</span>' +
          '<span>' + esc(U.priceName(it.price_name)) + '</span>' +
          '<span class="hi-price">下單時票價 ' + esc(U.fmtTWD(it.unit_price)) + '</span></li>';
      }).join('');

      var cd = held ? '<p class="hi-cd" data-cd="' + esc(id) + '" data-exp="' + esc(o.expires_at) + '">' + esc(cdText(o.expires_at)) + '</p>' : '';

      var actions = '';
      if (live) {
        actions += '<button type="button" class="btn btn-primary" data-act="resume" data-id="' + esc(id) +
          '" data-key="rs:' + esc(id) + '">回到付款</button>';
      }
      if (paid) {
        actions += '<button type="button" class="btn hi-toggle" data-act="toggle" data-id="' + esc(id) +
          '" data-key="tk:' + esc(id) + '" aria-expanded="' + (open ? 'true' : 'false') +
          '" aria-controls="' + pid + '-tk">' + (open ? '收合電子票' : '查看電子票') + '</button>';
      }

      var region = '';
      if (paid) {
        var inner = '';
        if (open) { inner = ticketsHtml(id); st.paint[id] = inner; }
        region = '<div class="hi-tickets" id="' + pid + '-tk" data-tk="' + esc(id) + '"' +
          (open ? '' : ' hidden') + '>' + inner + '</div>';
      }

      return '<article class="hi-card" aria-labelledby="' + pid + '-h">' +
        '<div class="hi-head"><h3 class="hi-title" id="' + pid + '-h">' + esc(o.title) + '</h3>' +
        '<span class="badge badge-' + tone + '">' + esc(label) + '</span></div>' +
        '<p class="hi-meta">訂單 #' + esc(id) + '｜' + esc(o.cinema) + '｜' + esc(o.auditorium) + '</p>' +
        '<p class="hi-meta">場次 ' + U.fmtDateTimeHtml(o.starts_at) + '（台北時間 UTC+8）</p>' +
        '<ul class="hi-seats" aria-label="座位與票種">' + seats + '</ul>' +
        '<p class="hi-total mono">' + esc(U.fmtTWD(o.total)) + ' <span class="hi-sim">模擬付款</span></p>' +
        '<p class="hi-meta">下單時間 ' + esc(U.fmtStamp(o.created_at)) + '</p>' +
        cd +
        (actions ? '<div class="hi-actions">' + actions + '</div>' : '') +
        region +
        '</article>';
    }

    // 重繪列表。保留鍵盤焦點（依 data-key 還原），避免焦點跳走。
    function renderList() {
      if (st.destroyed) return;
      var active = document.activeElement, focusKey = null;
      if (active && listEl.contains(active)) focusKey = active.getAttribute('data-key');

      if (!st.loaded) {
        listEl.innerHTML = st.err ? '' : '<p class="hi-empty">載入中…</p>';
      } else if (!st.orders.length) {
        listEl.innerHTML = '<p class="hi-empty">目前沒有訂單，去選一場電影吧</p>';
      } else {
        var shown = st.orders.filter(function (o) { return matches(o, st.filter); });
        listEl.innerHTML = shown.length
          ? shown.map(cardHtml).join('')
          : '<p class="hi-empty">此篩選下沒有訂單</p>';
      }

      if (focusKey) {
        var nodes = listEl.querySelectorAll('[data-key]');
        for (var i = 0; i < nodes.length; i++) {
          if (nodes[i].getAttribute('data-key') === focusKey) {
            nodes[i].focus({ preventScroll: true });
            break;
          }
        }
      }
    }

    function syncFilters() {
      var btns = root.querySelectorAll('[data-act="filter"]');
      Array.prototype.forEach.call(btns, function (b) {
        b.setAttribute('aria-pressed', b.getAttribute('data-f') === st.filter ? 'true' : 'false');
      });
    }

    // 展開／收合電子票。展開時抓明細；焦點留在按鈕上。
    function toggle(id, btn) {
      var region = regionOf(id);
      if (!region) return;
      if (st.expanded[id]) {
        delete st.expanded[id];
        region.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        btn.textContent = '查看電子票';
        return;
      }
      st.expanded[id] = true;
      region.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      btn.textContent = '收合電子票';
      setTickets(id);
      fetchDetail(id);
    }

    function onClick(ev) {
      var t = ev.target && ev.target.closest ? ev.target.closest('[data-act]') : null;
      if (!current() || !t || !root.contains(t)) return;
      var act = t.getAttribute('data-act');
      if (act === 'filter') {
        st.filter = t.getAttribute('data-f');
        syncFilters();
        renderList();
      } else if (act === 'retry') {
        refresh();
      } else if (act === 'toggle') {
        toggle(t.getAttribute('data-id'), t);
      } else if (act === 'resume') {
        var o = findOrder(t.getAttribute('data-id'));
        if (o && typeof opts.onResume === 'function') {
          verified().then(function (ok) {
            if (!ok || !current() || container.closest('[hidden]')) return;
            return A.order(o.id).then(function (d) {
              if (!current() || container.closest('[hidden]')) return;
              if (d.order.status === 'held' && remainSec(d.order.expires_at) > 0) opts.onResume(d.order);
              else { notify('訂單狀態已變更，請查看最新結果。', 'warn'); refresh(); }
            }, function (e) {
              if (current() && !unauthorized(e)) notify('無法確認保留狀態，請重新查詢。', 'warn');
            });
          });
        }
      }
    }

    function showErrBox(text) {
      errEl.textContent = '';
      if (!text) { errEl.hidden = true; return; }
      var sp = document.createElement('span'); sp.textContent = text + ' ';
      var b = document.createElement('button'); b.type = 'button'; b.className = 'btn hi-retry'; b.setAttribute('data-act', 'retry'); b.textContent = '重試';
      errEl.appendChild(sp); errEl.appendChild(b); errEl.hidden = false;
    }
    function doLoad() {
      if (!st.loaded) renderList();
      setStatus(st.loaded ? '更新中…' : '載入中…');
      return verified().then(function (ok) {
        if (!ok) return;
        return A.orders().then(function (d) {
          if (!current()) return;
          var list = (d && d.orders) || [];
          U.save(key, { uid: opts.userId, at: Date.now(), orders: list });
          st.err = '';
          applyOrders(list);
          showBox(offEl, '');
          showErrBox('');
        }, function (e) {
          if (!current() || unauthorized(e)) return;
          var cached = e && e.network ? U.load(key, null) : null;
          if (cached && cached.orders && cached.uid === opts.userId) {
            st.err = '';
            applyOrders(cached.orders);
            var t = '離線快取，可能不是最新（快取時間 ' + stamp(cached.at) + '）';
            showBox(offEl, t);
            showErrBox('');
            notify(t, 'warn');
            return;
          }
          var msg = (e && e.message) || '載入失敗';
          if (e && e.network) msg += '（沒有離線快取）';
          st.err = msg;
          showErrBox(msg);
          notify(msg, 'error');
        });
      }).then(function () {
        if (st.destroyed) return;
        setStatus('');
        renderList();
      });
    }

    // 合併重複呼叫：進行中時只標記，完成後補跑一次，不會重疊請求
    function refresh() {
      if (st.destroyed) return Promise.resolve();
      if (st.inflight) { st.queued = true; return st.inflight; }
      var finish = function () {
        st.inflight = null;
        if (st.queued && !st.destroyed) { st.queued = false; return refresh(); }
      };
      st.inflight = doLoad().then(finish, finish);
      return st.inflight;
    }

    function destroy() {
      if (st.destroyed) return;
      st.destroyed = true;
      clearInterval(st.tickTimer);
      clearInterval(st.pollTimer);
      root.removeEventListener('click', onClick);
      if (root.parentNode) root.parentNode.removeChild(root);
    }

    root.addEventListener('click', onClick);
    st.tickTimer = setInterval(tick, TICK_MS);
    st.pollTimer = setInterval(poll, POLL_MS);
    syncFilters();
    renderList();
    refresh();

    return { refresh: refresh, destroy: destroy };
  }

  window.CPHistory = { mount: mount };
})();
