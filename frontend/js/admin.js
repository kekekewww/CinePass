/* CinePass 管理後台（模擬）。classic script，無外部相依。
 * 所有後端呼叫一律透過 window.CPApi；動態文字以 textContent 寫入（不經 innerHTML），等同轉義。
 * 金額、付款、票券相關區塊均標示「模擬」。 */
(function () {
  'use strict';

  var U = window.CPU;
  var A = window.CPApi;
  var PAGE = 20;          // 每頁筆數（資料紀錄與資料管理共用）
  var REFRESH_MS = 5000;  // 總覽自動更新間隔
  var TABS = ['overview', 'records', 'manage', 'redeem', 'ops'];
  var RESET_WORD = 'RESET DEMO';

  // 與 backend/admin.py 的 _SAFE 白名單一致
  var RECORD_TABLES = ['orders', 'order_items', 'payments', 'tickets', 'audit_logs', 'import_logs',
    'showtime_seats', 'seat_snapshots', 'users', 'seats', 'cinemas', 'auditoriums', 'movies',
    'showtimes', 'ticket_prices'];
  var TABLE_LABEL = {
    orders: '訂單', order_items: '訂單明細', payments: '付款（模擬）', tickets: '票券（模擬）',
    audit_logs: '稽核紀錄', import_logs: '匯入紀錄', showtime_seats: '場次座位', seat_snapshots: '座位快照',
    users: '會員', seats: '座位', cinemas: '影城', auditoriums: '影廳', movies: '片名',
    showtimes: '場次', ticket_prices: '票價'
  };

  var POSTERS = [
    ['', '留空（無海報）'],
    ['assets/sim-light.svg', 'sim-light.svg（模擬海報）'],
    ['assets/sim-tide.svg', 'sim-tide.svg（模擬海報）']
  ];
  var INT_MAX = 2147483647;

  // 資料管理設定。cols：[API 欄位, 表頭]；fields：新增／編輯表單（依 API.md「管理員專用」）
  var MANAGE = {
    cinemas: {
      label: '影城', editable: true,
      cols: [['id', '編號'], ['name', '名稱'], ['source', '來源'], ['active', '狀態']],
      fields: [
        { key: 'name', label: '影城名稱', kind: 'text', req: true, max: 250, modes: ['create', 'edit'] }
      ]
    },
    movies: {
      label: '片名', editable: true,
      cols: [['id', '編號'], ['title', '片名'], ['duration_minutes', '片長（分）'], ['rating', '分級'], ['poster', '海報'], ['active', '狀態']],
      fields: [
        { key: 'title', label: '片名', kind: 'text', req: true, max: 250, modes: ['create', 'edit'] },
        { key: 'duration_minutes', label: '片長（分鐘）', kind: 'int', min: 1, max: 1000000, modes: ['create', 'edit'], hint: '留空則不更新。' },
        { key: 'rating', label: '分級', kind: 'text', max: 250, modes: ['create', 'edit'] },
        { key: 'synopsis', label: '劇情簡介', kind: 'long', max: 5000, modes: ['create', 'edit'] },
        { key: 'poster', label: '海報（本地模擬素材）', kind: 'select', nullable: true, options: POSTERS, modes: ['create', 'edit'], hint: '新增時留空＝不設海報；修改時留空＝清除海報。' }
      ]
    },
    showtimes: {
      label: '場次', editable: true,
      cols: [['id', '編號'], ['cinema_id', '影城編號'], ['auditorium_id', '影廳編號'], ['movie_id', '片名編號'], ['starts_at', '開演時間'], ['version', '版本'], ['surcharge', '加價（NT$）'], ['active', '狀態']],
      fields: [
        { key: 'cinema_id', label: '影城編號', kind: 'int', min: 1, max: INT_MAX, req: true, modes: ['create'] },
        { key: 'auditorium_id', label: '影廳編號', kind: 'int', min: 1, max: INT_MAX, req: true, modes: ['create'], hint: '必須屬於上方的影城編號。' },
        { key: 'movie_id', label: '片名編號', kind: 'int', min: 1, max: INT_MAX, req: true, modes: ['create', 'edit'] },
        { key: 'starts_at', label: '開演時間（台北時間）', kind: 'time', req: true, modes: ['create', 'edit'], hint: '送出時自動加上 +08:00。已有訂單的場次若改時間或片名，後端會回 409。' },
        { key: 'version', label: '版本（例如 2D）', kind: 'text', req: true, max: 250, modes: ['create', 'edit'] },
        { key: 'surcharge', label: '加價（NT$，整數）', kind: 'int', min: 0, max: 1000000, req: true, modes: ['edit'] }
      ]
    },
    ticket_prices: {
      label: '票價', editable: true,
      cols: [['id', '編號'], ['showtime_id', '場次編號'], ['name', '票種'], ['amount', '金額'], ['active', '狀態']],
      fields: [
        { key: 'showtime_id', label: '場次編號', kind: 'int', min: 1, max: INT_MAX, req: true, modes: ['create'] },
        { key: 'name', label: '票種', kind: 'select', options: [['adult', '全票（adult）'], ['student', '學生票（student）'], ['senior', '敬老票（senior）']], modes: ['create', 'edit'] },
        { key: 'amount', label: '金額（NT$，整數）', kind: 'int', min: 0, max: 1000000, req: true, modes: ['create', 'edit'], hint: '調價只套用新訂單，既有訂單票價不變（快照）。' }
      ]
    },
    auditoriums: {
      label: '影廳', readOnly: true,
      cols: [['id', '編號'], ['cinema_id', '影城編號'], ['name', '名稱'], ['active', '狀態']],
      fields: []
    },
    users: {
      label: '會員', toggle: true,
      cols: [['id', '編號'], ['username', '帳號'], ['role', '角色'], ['active', '狀態']],
      fields: []
    }
  };

  var STATS = [
    { key: 'revenue', label: '營收（僅已付款，模擬）', money: true },
    { key: 'paid_orders', label: '已付款訂單' },
    { key: 'tickets', label: '票券數（模擬）' },
    { key: 'redeemed', label: '已核銷票券' },
    { key: 'held_seats', label: '保留中座位' },
    { key: 'sold_seats', label: '已售座位' },
    { key: 'available_seats', label: '可售座位' },
    { key: 'members', label: '會員數' }
  ];

  var state = { epoch: 0, tag: null, user: null, tab: 'overview', timer: null, statsBusy: false, seq: { rec: 0, man: 0, stats: 0 } };
  var rec = { table: 'orders', offset: 0 };
  var man = { table: 'cinemas', offset: 0 };
  var sheetTrigger = null;

  /* ---------- 小工具 ---------- */

  function $(id) { return document.getElementById(id); }

  // 建立元素。props：text 寫入 textContent；on 綁定事件；其餘為屬性（true 代表布林屬性，false/null 略過）。
  function h(tag, props, kids) {
    var node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        var v = props[k];
        if (v === null || v === undefined || v === false) return;
        if (k === 'text') node.textContent = String(v);
        else if (k === 'on') Object.keys(v).forEach(function (ev) { node.addEventListener(ev, v[ev]); });
        else node.setAttribute(k, v === true ? '' : String(v));
      });
    }
    (kids || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }

  function clear(node) { node.textContent = ''; }

  function setMsg(node, type, text) {
    if (!text) { node.hidden = true; node.textContent = ''; node.removeAttribute('data-type'); return; }
    node.hidden = false;
    node.setAttribute('data-type', type);
    node.textContent = text;
  }

  function errText(e) { return (e && e.message) || '發生未知錯誤，請稍後再試。'; }
  function isAuthErr(e) { return !!e && (e.status === 401 || e.status === 403); } // 403＝目前會話不是管理員（例如別的分頁換成一般會員）

  // 失去權限時清除整個後台，包括未顯示的面板。
  function showErr(node, e) {
    if (isAuthErr(e)) { showLogin(errText(e), 'error'); return; }
    setMsg(node, 'error', errText(e));
  }

  function isBusy(btn) { return btn.getAttribute('aria-disabled') === 'true'; }
  function setBusy(btn, busy, label) {
    if (busy) {
      btn.dataset.label = btn.textContent;
      btn.setAttribute('aria-disabled', 'true');
      btn.textContent = label;
    } else {
      btn.removeAttribute('aria-disabled');
      if (btn.dataset.label) { btn.textContent = btn.dataset.label; delete btn.dataset.label; }
    }
  }

  function pagerText(total, offset, count) {
    if (!total) return '共 0 筆';
    if (!count) return '共 ' + total + ' 筆，本頁無資料';
    return '共 ' + total + ' 筆，第 ' + (offset + 1) + '–' + (offset + count) + ' 筆';
  }
  function setPager(prefix, total, offset, count) {
    $(prefix + '-count').textContent = pagerText(total, offset, count);
    $(prefix + '-prev').disabled = offset <= 0;
    $(prefix + '-next').disabled = offset + PAGE >= total;
  }

  function tableBox(label, headers, rows) {
    var thead = h('thead', null, [h('tr', null, headers.map(function (t) { return h('th', { scope: 'col', text: t }); }))]);
    var table = h('table', { class: 'tbl' }, [thead, h('tbody', null, rows)]);
    return h('div', { class: 'tbl-wrap', role: 'region', 'aria-label': label, tabindex: '0' }, [table]);
  }

  // 一般欄位：物件或陣列以 JSON 縮短顯示，超過 60 字截斷並把全文放進 title
  function textCell(v) {
    var td = h('td');
    if (v === null || v === undefined) { td.textContent = '—'; td.setAttribute('class', 'adm-muted'); return td; }
    var full = typeof v === 'object' ? JSON.stringify(v) : String(v);
    if (full.length > 60) { td.textContent = full.slice(0, 60) + '…'; td.setAttribute('title', full); }
    else td.textContent = full;
    return td;
  }

  /* ---------- 登入與身分 ---------- */

  function showLogin(text, type) {
    ++state.epoch;
    state.user = state.tag = conflictKey = null;
    $('app-view').hidden = $('who').hidden = true;
    stopPolling();
    ++state.seq.rec;
    ++state.seq.man;
    ++state.seq.stats;
    state.statsBusy = false;
    if (dlg.open) dlg.close();
    sheetTrigger = null;
    ['who-name', 'sheet-title', 'sheet-body', 'stats-cards', 'status-list', 'pending-conflicts',
      'rec-wrap', 'man-wrap', 'import-result'].forEach(function (id) { clear($(id)); });
    ['stats-msg', 'rec-msg', 'man-msg', 'redeem-result', 'import-msg', 'reset-msg'].forEach(function (id) {
      setMsg($(id), 'info', '');
    });
    ['login-user', 'login-pass', 'redeem-token', 'reset-input'].forEach(function (id) { $(id).value = ''; });
    ['login-btn', 'redeem-btn', 'import-btn', 'reset-btn'].forEach(function (id) { setBusy($(id), false); });
    $('reset-btn').disabled = $('import-result').hidden = true;
    rec.table = $('rec-table').value = 'orders';
    man.table = $('man-table').value = 'cinemas';
    rec.offset = man.offset = 0;
    setPager('rec', 0, 0, 0);
    setPager('man', 0, 0, 0);
    $('boot').hidden = true;
    $('auth-view').hidden = false;
    setMsg($('auth-msg'), type || 'info', text || '');
  }

  function enterApp(res) {
    var user = res && res.user;
    if (!user || typeof res.session_tag !== 'string' || !res.session_tag) {
      showLogin('無法確認登入狀態，請重新載入後核對帳號。', 'error');
      return;
    }
    if (user.role !== 'admin') {
      showLogin('目前登入的帳號「' + user.username + '」沒有管理權限，仍可回購票頁。', 'error');
      return;
    }
    ++state.epoch;
    state.user = user;
    state.tag = res.session_tag;
    $('boot').hidden = $('auth-view').hidden = true;
    $('login-pass').value = $('login-user').value = '';
    $('who-name').textContent = '登入者：' + user.username;
    $('who').hidden = $('app-view').hidden = false;
    setMsg($('auth-msg'), 'info', '');
    selectTab('overview', false);
  }

  // 每次登入均有自己的識別。即使同一帳號重登，也不能承接先前的操作。
  async function sameSession(epoch) {
    if (epoch !== state.epoch || !state.user) return false;
    var res = await A.me();
    if (epoch !== state.epoch) return false;
    if (!res || !res.user || res.user.role !== 'admin' || res.user.id !== state.user.id ||
        res.session_tag !== state.tag) {
      showLogin('登入狀態已變更，已清除後台資料。請重新確認帳號與操作紀錄。', 'error');
      return false;
    }
    return true;
  }

  function failSession(epoch, e) {
    if (epoch === state.epoch) showLogin(errText(e) + '。無法確認身分，請重新登入並核對操作紀錄。', 'error');
  }

  function verifyPage() {
    if (!state.user) return;
    var epoch = state.epoch;
    sameSession(epoch).catch(function (e) { failSession(epoch, e); });
  }

  // 讀取結果回填前再次核身；寫入前也核身，任何失聯均不重送。
  async function adminCall(call, success, failure, finish, valid, current) {
    var epoch = state.epoch, sent = false;
    if (!state.user) return;
    try {
      if (valid && !(await sameSession(epoch))) return;
      if (epoch !== state.epoch || (current && !current())) return;
      sent = true;
      var result = await call();
      if (epoch !== state.epoch || !(await sameSession(epoch)) || epoch !== state.epoch) return;
      if (current && !current()) return;
      if (!result || result.error || (valid && !valid(result))) throw new Error('伺服器回應不完整');
      success(result);
    } catch (e) {
      if (epoch !== state.epoch) return;
      if (isAuthErr(e) || e.code === 'session_changed') { failSession(epoch, e); return; }
      if (current && !current()) return;
      if (valid && !sent) e = new Error('無法確認身分，未送出操作。請確認連線。');
      else if (valid && (!e.status || e.status >= 500 || e.status < 400)) {
        e = new Error('操作結果未知，請先核對資料紀錄，勿直接重送。' + errText(e));
      }
      failure(e);
    } finally {
      if (epoch === state.epoch && finish) finish();
    }
  }

  function itemSaved(res) { return !!res.item && Number.isInteger(res.item.id); }
  function catalogSaved(res) { return !!res.added && !!res.sha256; }

  async function logout() {
    var tag = state.tag;
    if (!tag) return;
    showLogin('後台資料已清除，正在確認伺服器登出狀態…', 'info');
    var epoch = state.epoch;
    try {
      var res = await A.logout(tag);
      if (epoch !== state.epoch) return;
      if (!res || res.ok !== true) throw new Error('回應不完整');
      if (U.signalSession) U.signalSession();
      showLogin('原帳號已登出。共用電腦請確認目前登入狀態。', 'info');
    } catch (e) {
      if (epoch !== state.epoch) return;
      if (e.code === 'session_changed') {
        showLogin('登入狀態已變更，未登出新帳號。請重新登入或重新載入後確認帳號。', 'info');
      } else if (isAuthErr(e)) showLogin(errText(e), 'error');
      else showLogin('登出結果未知，伺服器可能仍保持登入。請恢復連線後重新載入並確認帳號。', 'error');
    }
  }

  async function boot() {
    var epoch = ++state.epoch;
    try {
      var res = await A.me();
      if (epoch === state.epoch) enterApp(res);
    } catch (e) {
      if (epoch === state.epoch) showLogin(isAuthErr(e) ? '' : errText(e), 'error');
    }
  }

  $('login-form').addEventListener('submit', async function (ev) {
    ev.preventDefault();
    var btn = $('login-btn');
    if (state.user || isBusy(btn)) return;
    var epoch = ++state.epoch;
    setBusy(btn, true, '登入中…');
    setMsg($('auth-msg'), 'info', '');
    try {
      var res = await A.login($('login-user').value.trim(), $('login-pass').value);
      if (epoch !== state.epoch) return;
      if (U.signalSession) U.signalSession();
      setBusy(btn, false);
      enterApp(res);
    } catch (e) {
      if (epoch === state.epoch) {
        setBusy(btn, false);
        setMsg($('auth-msg'), 'error', errText(e));
      }
    }
  });

  window.addEventListener('storage', function (ev) {
    if (ev.key !== 'cp41.session' && ev.key !== null) return;
    showLogin('其他分頁已變更登入狀態，請核對帳號及操作紀錄。', 'info');
  });
  window.addEventListener('focus', verifyPage);
  // 返回快取頁面時也維持遮蔽，避免帶入另一分頁剛登入的帳號。
  window.addEventListener('pagehide', function () {
    showLogin('登入狀態可能已變更。請重新登入或重新載入後確認帳號。', 'info');
  });

  $('logout-btn').addEventListener('click', logout);

  /* ---------- 分頁（role=tablist） ---------- */

  function selectTab(name, moveFocus) {
    if (!state.user) return;
    if (state.tab === 'overview' && name !== 'overview') {
      ++state.seq.stats;
      state.statsBusy = false;
    }
    state.tab = name;
    TABS.forEach(function (t) {
      var on = t === name;
      var b = $('tab-' + t);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
      $('panel-' + t).hidden = !on;
    });
    if (moveFocus) $('tab-' + name).focus();
    stopPolling();
    if (name === 'overview') {
      clear($('pending-conflicts'));
      startPolling();
    }
    else if (name === 'records') loadRecords();
    else if (name === 'manage') loadManage();
  }

  TABS.forEach(function (t) {
    $('tab-' + t).addEventListener('click', function () { selectTab(t, false); });
  });

  $('tabs').addEventListener('keydown', function (ev) {
    var i = TABS.indexOf(state.tab);
    var n;
    if (ev.key === 'ArrowRight') n = (i + 1) % TABS.length;
    else if (ev.key === 'ArrowLeft') n = (i - 1 + TABS.length) % TABS.length;
    else if (ev.key === 'Home') n = 0;
    else if (ev.key === 'End') n = TABS.length - 1;
    else return;
    ev.preventDefault();
    selectTab(TABS[n], true);
  });

  /* ---------- a. 總覽 ---------- */

  function loadStats() {
    if (state.statsBusy || !state.user) return;
    state.statsBusy = true;
    var n = ++state.seq.stats;
    adminCall(function () { return A.adminStats(); }, renderStats, function (e) {
      clear($('pending-conflicts'));
      showErr($('stats-msg'), e);
      conflictKey = null;
    }, function () {
      if (state.seq.stats === n) state.statsBusy = false;
    }, null, function () { return state.seq.stats === n; });
  }

  var conflictKey = null;
  function renderConflicts(issues) {
    var box = $('pending-conflicts');
    if (!Array.isArray(issues)) throw new Error('沒有收到待處理清單，請更新總覽。');
    var key = JSON.stringify(issues);
    if (key === conflictKey && box.firstChild) return; // 保留鍵盤焦點
    clear(box);
    box.appendChild(h('h3', { text: '排場待處理（' + issues.length + ' 筆）' }));
    if (!issues.length) box.appendChild(h('p', { class: 'note', text: '目前沒有待處理項目。' }));
    else box.appendChild(h('p', { class: 'note', text: '以下場次暫停售票。請保留原訂單與舊票，核對已付款及核銷紀錄，不自動退款、刪票或移票。停用後仍有已付款或有效保留的場次會繼續占用。處理後請更新總覽與購票頁，確認是否復售。' }));
    issues.forEach(function (issue) {
      var missing = issue.reason === 'duration_missing';
      var reason = missing ? '片長待確認' : '放映時段衝突';
      var block = h('section', { class: 'adm-gap-top' }, [
        h('strong', { text: issue.status + ' · ' + reason + '（' + issue.reason + '）' }),
        h('p', { class: 'note', text: missing ? '核對來源後補登正確片長，排場暫估 240 分鐘。' :
          '查明有無訂單紀錄。無訂單可改期，無有效占用可停用。已有訂單不可改期、換片或改版本。' })
      ]);
      if (issue.auditorium_ids) block.appendChild(h('p', { class: 'note', text: '同館同名、影廳編號不同。請先查核實體影廳，確定為不同廳才可更正名稱。同廳請停用額外入口，切勿改名繞過停售。' }));
      issue.showtime_ids.forEach(function (id, i) {
        var hall = issue.auditorium_ids ? issue.auditorium_ids[i] : issue.auditorium_id;
        block.appendChild(h('div', { class: 'adm-row-actions' }, [
          h('span', { text: '影廳 #' + hall + ' · 場次 #' + id + ' · 已付訂單 ' + issue.paid_orders[i] + ' 筆' }),
          h('button', { type: 'button', class: 'btn btn-sm', text: missing ? '補片長' : '處理場次',
            'aria-label': (missing ? '補片長' : '處理場次') + ' #' + id,
            on: { click: function () { inspectConflict(id, missing); } } })
        ]));
      });
      box.appendChild(block);
    });
    conflictKey = key;
  }

  function inspectConflict(id, missing) {
    man.table = $('man-table').value = missing ? 'movies' : 'showtimes';
    man.offset = 0;
    setMsg($('man-msg'), 'info', '正在查詢場次 #' + id + '…');
    selectTab('manage', true);
    var n = state.seq.man;
    adminCall(async function () {
      var show = (await A.adminGet('showtimes', id)).item;
      if (n !== state.seq.man || state.tab !== 'manage') return;
      return missing ? A.adminGet('movies', show.movie_id) : { item: show };
    }, function (d) {
      var item = d.item;
      var from = $('tab-overview');
      openSheet((missing ? '補片長 · ' + item.title : '處理場次 #' + id + ' · ' + U.fmtStamp(item.starts_at)), from);
      var table = man.table;
      var fields = MANAGE[table].fields.filter(function (f) {
        return f.key === (missing ? 'duration_minutes' : 'starts_at');
      }).map(function (f) { return Object.assign({}, f, { req: true, hint: missing ? '請核對片長，變更適用於本片所有場次。' : f.hint }); });
      buildForm(fields, item, 'edit', function (payload) {
        return A.adminPatch(table, item.id, payload);
      }, '已更新，請核對總覽。', true);
      if (!missing && item.active) $('sheet-body').appendChild(h('button', {
        type: 'button', class: 'btn btn-danger adm-gap-top', text: '停用場次 #' + id,
        on: { click: function (ev) { softDelete(item, ev.currentTarget, true); } }
      }));
      setMsg($('man-msg'), 'info', '');
    }, function (e) { showErr($('man-msg'), e); }, null, null, function () {
      return n === state.seq.man && state.tab === 'manage' && !dlg.open;
    });
  }

  function renderStats(s) {
    renderConflicts(s.pending_conflicts);
    var box = $('stats-cards');
    clear(box);
    STATS.forEach(function (d) {
      var raw = Number(s[d.key] || 0);
      box.appendChild(h('div', { class: 'adm-card adm-stat' }, [
        h('dt', { text: d.label }),
        h('dd', { text: d.money ? U.fmtTWD(raw) : String(raw) })
      ]));
    });
    var list = $('status-list');
    clear(list);
    var by = s.orders_by_status || {};
    var keys = Object.keys(by);
    if (!keys.length) list.appendChild(h('li', { class: 'adm-muted', text: '尚無訂單' }));
    keys.forEach(function (k) {
      list.appendChild(h('li', { text: (U.STATUS[k] || k) + '：' + by[k] + ' 筆' }));
    });
    setMsg($('stats-msg'), 'info', '');
  }

  function startPolling() {
    if (state.timer || document.hidden || !state.user) return;
    loadStats();
    state.timer = setInterval(loadStats, REFRESH_MS);
  }

  function stopPolling() {
    if (state.timer) { clearInterval(state.timer); state.timer = null; }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { stopPolling(); return; }
    verifyPage();
    if (state.user && state.tab === 'overview') startPolling();
  });

  $('stats-refresh').addEventListener('click', function () { loadStats(); });

  /* ---------- b. 資料紀錄 ---------- */

  function columnsOf(items) {
    var keys = [];
    items.forEach(function (it) {
      Object.keys(it).forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
    });
    return keys;
  }

  function loadRecords() {
    if (!state.user) return;
    var n = ++state.seq.rec;
    setMsg($('rec-msg'), 'info', '');
    clear($('rec-wrap'));
    adminCall(function () { return A.adminRecords(rec.table, PAGE, rec.offset); }, function (d) {
      if (n !== state.seq.rec) return; // 已切換資料表，丟棄過期結果
      renderRecords(d);
    }, function (e) {
      if (n === state.seq.rec) showErr($('rec-msg'), e);
    });
  }

  function renderRecords(d) {
    var items = d.items || [];
    var wrap = $('rec-wrap');
    clear(wrap);
    if (!items.length) {
      wrap.appendChild(h('p', { class: 'note', text: '此資料表目前沒有資料。' }));
    } else {
      var cols = columnsOf(items);
      var rows = items.map(function (it) {
        return h('tr', null, cols.map(function (c) { return textCell(it[c]); }));
      });
      wrap.appendChild(tableBox('資料紀錄：' + rec.table, cols, rows));
    }
    setPager('rec', d.total || 0, rec.offset, items.length);
  }

  fillSelect($('rec-table'), RECORD_TABLES, function (t) { return TABLE_LABEL[t] || t; });
  $('rec-table').addEventListener('change', function () {
    rec.table = $('rec-table').value;
    rec.offset = 0;
    loadRecords();
  });
  $('rec-prev').addEventListener('click', function () {
    rec.offset = Math.max(0, rec.offset - PAGE);
    loadRecords();
  });
  $('rec-next').addEventListener('click', function () {
    rec.offset += PAGE;
    loadRecords();
  });

  /* ---------- c. 資料管理 ---------- */

  function loadManage() {
    if (!state.user) return;
    var conf = MANAGE[man.table];
    $('man-add').hidden = !conf.editable;
    var n = ++state.seq.man;
    clear($('man-wrap'));
    adminCall(function () { return A.adminList(man.table, PAGE, man.offset); }, function (d) {
      if (n !== state.seq.man) return;
      renderManage(d);
    }, function (e) {
      if (n === state.seq.man) showErr($('man-msg'), e);
    });
  }

  function manCell(key, it) {
    var v = it[key];
    if (key === 'active') return h('td', null, [h('span', { class: v ? 'badge badge-ok' : 'badge badge-mute', text: v ? '啟用' : '停用' })]);
    if (key === 'amount') return h('td', { text: U.fmtTWD(v || 0) });
    if (key === 'starts_at') return h('td', { text: v ? U.fmtDateTime(v) : '—' });
    if (key === 'role') return h('td', { text: v === 'admin' ? '管理員' : '會員' });
    return textCell(v);
  }

  function actionCell(it, conf) {
    var kids = [];
    if (conf.editable) {
      kids.push(h('button', { type: 'button', class: 'btn btn-sm', text: '編輯', on: { click: function (ev) { openEdit(it, ev.currentTarget); } } }));
      if (it.active) {
        kids.push(h('button', { type: 'button', class: 'btn btn-sm btn-danger', text: '停用（軟刪除）', on: { click: function (ev) { softDelete(it, ev.currentTarget); } } }));
      }
    }
    if (conf.readOnly) {
      kids.push(h('button', { type: 'button', class: 'btn btn-sm', text: '檢視', on: { click: function (ev) { openView(it, ev.currentTarget); } } }));
    }
    if (conf.toggle) {
      if (it.role === 'admin') {
        kids.push(h('button', { type: 'button', class: 'btn btn-sm', disabled: true, text: '管理員（不可變更）' }));
      } else {
        kids.push(h('button', {
          type: 'button',
          class: it.active ? 'btn btn-sm btn-danger' : 'btn btn-sm',
          text: it.active ? '停用' : '啟用',
          on: { click: function (ev) { toggleUser(it, ev.currentTarget); } }
        }));
      }
    }
    return h('td', null, [h('div', { class: 'adm-row-actions' }, kids)]);
  }

  function renderManage(d) {
    var conf = MANAGE[man.table];
    var items = d.items || [];
    var wrap = $('man-wrap');
    clear(wrap);
    if (!items.length) {
      wrap.appendChild(h('p', { class: 'note', text: '此資料表目前沒有資料。' }));
    } else {
      var headers = conf.cols.map(function (c) { return c[1]; }).concat(['操作']);
      var rows = items.map(function (it) {
        var tr = h('tr', null, conf.cols.map(function (c) { return manCell(c[0], it); }));
        tr.appendChild(actionCell(it, conf));
        return tr;
      });
      wrap.appendChild(tableBox('資料管理：' + conf.label, headers, rows));
    }
    setPager('man', d.total || 0, man.offset, items.length);
  }

  fillSelect($('man-table'), Object.keys(MANAGE), function (t) { return MANAGE[t].label; });
  $('man-table').addEventListener('change', function () {
    man.table = $('man-table').value;
    man.offset = 0;
    setMsg($('man-msg'), 'info', '');
    loadManage();
  });
  $('man-prev').addEventListener('click', function () {
    man.offset = Math.max(0, man.offset - PAGE);
    loadManage();
  });
  $('man-next').addEventListener('click', function () {
    man.offset += PAGE;
    loadManage();
  });
  $('man-add').addEventListener('click', function (ev) { openCreate(ev.currentTarget); });

  // 對話框：關閉後焦點回到觸發鈕（Esc 亦同）
  var dlg = $('sheet');
  dlg.addEventListener('close', function () {
    if (dlg.open) return;
    clear($('sheet-body'));
    var t = sheetTrigger;
    sheetTrigger = null;
    if (!state.user) return;
    if (t && t.isConnected) t.focus();
    else $('tab-manage').focus();
  });

  function openSheet(title, trigger) {
    $('sheet-title').textContent = title;
    clear($('sheet-body'));
    dlg.removeAttribute('aria-busy');
    sheetTrigger = trigger || null;
    dlg.showModal();
  }

  function fieldValue(f, item) {
    if (f.kind === 'select') {
      if (!item || item[f.key] === null || item[f.key] === undefined) return f.nullable ? '' : f.options[0][0];
      return String(item[f.key]);
    }
    if (!item) return '';
    if (f.kind === 'time') return item.starts_at ? U.dateOf(item.starts_at) + 'T' + U.timeOf(item.starts_at) : '';
    var v = item[f.key];
    return v === null || v === undefined ? '' : String(v);
  }

  // 現有值不在選項中時（例如匯入資料），保留為選項，避免編輯時被改掉
  function selectOptions(f, cur) {
    var list = f.options.slice();
    var found = list.some(function (o) { return o[0] === cur; });
    if (!found) list.push([cur, '目前值：' + cur]);
    return list;
  }

  // 依欄位定義從表單收集 payload。數字送整數；開演時間補上 +08:00。
  function collect(form, fields, mode) {
    var out = {};
    fields.forEach(function (f) {
      if (f.modes.indexOf(mode) < 0) return;
      var raw = form.querySelector('[name="' + f.key + '"]').value;
      if (f.kind === 'int') {
        if (raw === '') { if (f.req) throw new Error(f.label + ' 必填。'); return; }
        var n = Number(raw);
        if (!Number.isInteger(n) || n < f.min || n > f.max) throw new Error(f.label + ' 必須是 ' + f.min + ' 到 ' + f.max + ' 的整數。');
        out[f.key] = n;
      } else if (f.kind === 'time') {
        if (!raw) throw new Error(f.label + ' 必填。');
        out[f.key] = raw + (raw.length === 16 ? ':00' : '') + '+08:00';
      } else if (f.kind === 'select') {
        if (raw === '') { if (f.nullable && mode === 'edit') out[f.key] = null; return; }
        out[f.key] = raw;
      } else {
        var t = raw.trim();
        if (!t) {
          if (f.req) throw new Error(f.label + ' 不可空白。');
          if (mode === 'edit') out[f.key] = '';
          return;
        }
        out[f.key] = t;
      }
    });
    return out;
  }

  function buildForm(fields, item, mode, submit, okText, overview) {
    var body = $('sheet-body');
    clear(body);
    var msg = h('p', { class: 'msg', role: 'alert', hidden: true });
    var form = h('form', { class: 'adm-form' });
    form.appendChild(msg);

    fields.filter(function (f) { return f.modes.indexOf(mode) >= 0; }).forEach(function (f) {
      var id = 'sf-' + mode + '-' + f.key;
      var cur = fieldValue(f, item);
      var ctl;
      if (f.kind === 'select') {
        ctl = h('select', { id: id, name: f.key, class: 'input' });
        selectOptions(f, cur).forEach(function (o) { ctl.appendChild(h('option', { value: o[0], text: o[1] })); });
        ctl.value = cur;
      } else if (f.kind === 'long') {
        ctl = h('textarea', { id: id, name: f.key, class: 'input', rows: '4', maxlength: f.max, required: !!f.req });
        ctl.value = cur;
      } else {
        var type = f.kind === 'int' ? 'number' : (f.kind === 'time' ? 'datetime-local' : 'text');
        ctl = h('input', {
          id: id, name: f.key, class: 'input', type: type,
          required: !!f.req,
          maxlength: f.kind === 'text' ? f.max : null,
          min: f.kind === 'int' ? f.min : null,
          max: f.kind === 'int' ? f.max : null,
          step: f.kind === 'int' ? '1' : (f.kind === 'time' ? '60' : null),
          inputmode: f.kind === 'int' ? 'numeric' : null,
          autocomplete: 'off'
        });
        ctl.value = cur;
      }
      var hintId = id + '-hint';
      if (f.hint) ctl.setAttribute('aria-describedby', hintId);
      form.appendChild(h('label', { class: 'field', for: id }, [
        h('span', { text: f.label + (f.req ? '（必填）' : '') }),
        ctl
      ]));
      if (f.hint) form.appendChild(h('p', { class: 'note', id: hintId, text: f.hint }));
    });

    form.appendChild(h('div', { class: 'adm-sheet-actions' }, [
      h('button', { type: 'button', class: 'btn btn-ghost', text: '取消', on: { click: function () { dlg.close(); } } }),
      h('button', { type: 'submit', class: 'btn btn-primary', text: '儲存' })
    ]));

    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var btn = form.querySelector('button[type="submit"]');
      if (isBusy(btn) || dlg.hasAttribute('aria-busy')) return;
      var payload;
      try { payload = collect(form, fields, mode); }
      catch (err) { setMsg(msg, 'error', errText(err)); return; }
      setMsg(msg, 'info', '');
      dlg.setAttribute('aria-busy', 'true');
      setBusy(btn, true, '儲存中…');
      adminCall(function () { return submit(payload); }, function () {
        dlg.close();
        setMsg($('man-msg'), 'success', okText);
        if (overview) selectTab('overview', true);
        else loadManage();
      }, function (e) {
        showErr(msg, e);
      }, function () {
        if (form.isConnected) dlg.removeAttribute('aria-busy');
        setBusy(btn, false);
      }, itemSaved, function () {
        return dlg.open && form.isConnected;
      });
    });

    body.appendChild(form);
    var first = form.querySelector('input, select, textarea');
    if (first) first.focus();
  }

  function openCreate(trigger) {
    var conf = MANAGE[man.table];
    var table = man.table;
    openSheet('新增' + conf.label, trigger);
    buildForm(conf.fields, null, 'create', function (payload) {
      return A.adminCreate(table, payload);
    }, '已新增' + conf.label + '。');
  }

  function openEdit(item, trigger) {
    var conf = MANAGE[man.table];
    var table = man.table;
    openSheet('編輯' + conf.label + ' #' + item.id, trigger);
    buildForm(conf.fields, item, 'edit', function (payload) {
      return A.adminPatch(table, item.id, payload);
    }, '已更新' + conf.label + ' #' + item.id + '。');
  }

  function openView(item, trigger) {
    var conf = MANAGE[man.table];
    openSheet('檢視' + conf.label + ' #' + item.id + '（唯讀）', trigger);
    var body = $('sheet-body');
    var dl = h('dl', { class: 'adm-kv' });
    Object.keys(item).forEach(function (k) {
      var v = item[k];
      var text = v === null || v === undefined ? '—' : (typeof v === 'object' ? JSON.stringify(v) : String(v));
      dl.appendChild(h('dt', { text: k }));
      dl.appendChild(h('dd', { text: text }));
    });
    body.appendChild(dl);
    body.appendChild(h('p', { class: 'note', text: '影廳僅供檢視，本頁不提供修改。' }));
    body.appendChild(h('div', { class: 'adm-sheet-actions' }, [
      h('button', { type: 'button', class: 'btn', text: '關閉', on: { click: function () { dlg.close(); } } })
    ]));
  }

  function softDelete(item, trigger, overview) {
    if (isBusy(trigger) || (overview && dlg.hasAttribute('aria-busy'))) return;
    var conf = MANAGE[man.table];
    var table = man.table;
    if (!window.confirm('確定要停用（軟刪除）' + conf.label + ' #' + item.id + '？\n資料不會被刪除，只會把 active 設為 0。')) return;
    setBusy(trigger, true, '停用中…');
    var msg = $('man-msg');
    if (overview) {
      dlg.setAttribute('aria-busy', 'true');
      msg = $('sheet-body').querySelector('.msg');
    }
    setMsg(msg, 'info', '');
    adminCall(function () { return A.adminDelete(table, item.id); }, function () {
      if (overview) { dlg.close(); selectTab('overview', true); return; }
      setMsg($('man-msg'), 'success', '已停用' + conf.label + ' #' + item.id + '。');
      loadManage();
    }, function (e) {
      showErr(msg, e);
    }, function () {
      if (overview && trigger.isConnected) dlg.removeAttribute('aria-busy');
      setBusy(trigger, false);
    }, itemSaved, function () {
      return trigger.isConnected && (!overview || dlg.open);
    });
  }

  function toggleUser(item, btn) {
    if (isBusy(btn)) return;
    var next = item.active ? 0 : 1;
    if (next === 0 && !window.confirm('確定要停用會員「' + item.username + '」？\n停用後該會員的登入工作階段會被清除。')) return;
    setBusy(btn, true, '處理中…');
    setMsg($('man-msg'), 'info', '');
    adminCall(function () { return A.adminPatch('users', item.id, { active: next }); }, function () {
      setMsg($('man-msg'), 'success', (next ? '已啟用' : '已停用') + '會員「' + item.username + '」。');
      loadManage();
    }, function (e) {
      showErr($('man-msg'), e);
    }, function () { setBusy(btn, false); }, itemSaved, function () { return btn.isConnected; });
  }

  /* ---------- d. 票券核銷（模擬） ---------- */

  $('redeem-form').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var btn = $('redeem-btn');
    var out = $('redeem-result');
    var input = $('redeem-token');
    if (isBusy(btn)) return;
    var token = input.value.trim();
    if (!token) { setMsg(out, 'error', '請輸入票碼。'); return; }
    setBusy(btn, true, '核銷中…');
    setMsg(out, 'info', '');
    adminCall(function () { return A.redeem(token); }, function (res) {
      var t = (res && res.ticket) || {};
      setMsg(out, 'success', '核銷成功（模擬票券）。票券編號 #' + t.id + '，核銷時間 ' + (t.redeemed_at ? U.fmtStamp(t.redeemed_at) : '—') + '。');
      input.value = '';
    }, function (e) {
      showErr(out, e);
    }, function () { setBusy(btn, false); }, function (res) {
      return res.ticket && res.ticket.id && res.ticket.redeemed_at;
    });
  });

  /* ---------- e. 匯入／重置 ---------- */

  function renderImport(res) {
    setMsg($('import-msg'), 'success', '匯入完成（模擬目錄）。');
    var box = $('import-result');
    clear(box);
    box.hidden = false;
    var added = (res && res.added) || {};
    var dl = h('dl', { class: 'adm-kv' });
    Object.keys(added).forEach(function (k) {
      dl.appendChild(h('dt', { text: k }));
      dl.appendChild(h('dd', { text: String(added[k]) + ' 筆新增' }));
    });
    box.appendChild(h('p', { class: 'note', text: '各資料表新增筆數' }));
    box.appendChild(dl);
    box.appendChild(h('p', { class: 'note', text: 'sha256（目錄指紋）' }));
    box.appendChild(h('code', { class: 'adm-code', text: String((res && res.sha256) || '—') }));
  }

  $('import-btn').addEventListener('click', function (ev) {
    var btn = ev.currentTarget;
    if (isBusy(btn)) return;
    if (!window.confirm('從固定的離線目錄 data/catalog.json 增補資料？\n既有快照、交易及已改票價會保留。')) return;
    setBusy(btn, true, '匯入中…');
    clear($('import-result'));
    setMsg($('import-msg'), 'info', '');
    adminCall(function () { return A.adminImport(); }, function (res) {
      renderImport(res);
    }, function (e) {
      showErr($('import-msg'), e);
    }, function () { setBusy(btn, false); }, catalogSaved);
  });

  $('reset-input').addEventListener('input', function () {
    $('reset-btn').disabled = $('reset-input').value !== RESET_WORD;
  });

  $('reset-btn').addEventListener('click', function (ev) {
    var btn = ev.currentTarget;
    var msg = $('reset-msg');
    if (isBusy(btn) || btn.disabled || $('reset-input').value !== RESET_WORD) return;
    if (!window.confirm('最後確認：重置展示庫不可復原。\n確定要清空訂單、票券、付款與目錄嗎？')) return;
    setBusy(btn, true, '重置中…');
    setMsg(msg, 'info', '');
    adminCall(function () { return A.adminReset(RESET_WORD); }, function () {
      setMsg(msg, 'success', '展示庫已重置。');
      $('reset-input').value = '';
      btn.disabled = true;
    }, function (e) {
      if (isAuthErr(e)) { showLogin(errText(e), 'error'); return; }
      if (e && e.code === 'reset_disabled') setMsg(msg, 'error', '此資料庫未開放展示重置。');
      else setMsg(msg, 'error', errText(e));
    }, function () { setBusy(btn, false); }, catalogSaved);
  });

  /* ---------- 初始化 ---------- */

  function fillSelect(sel, list, labelOf) {
    list.forEach(function (t) {
      sel.appendChild(h('option', { value: t, text: t + '（' + labelOf(t) + '）' }));
    });
  }
  $('rec-table').value = rec.table;
  $('man-table').value = man.table;
  setPager('rec', 0, 0, 0);
  setPager('man', 0, 0, 0);

  boot();
})();
