/* CinePass V4.1 會員購票主程式（A+C：電影主圖＋雙館快購）。接真實後端 /api。classic script，無外部資源。
 * 流程：登入 → 選電影／日期／場次 → 選票種與座位（約 2 秒輪詢同步）→ 確認保留（伺服器 300 秒）→ 模擬付款 → QR 電子票。
 * 狀態以伺服器為準：保留倒數用訂單 expires_at 與回應 server_time 校正，重新整理後從 GET /api/orders 恢復保留中訂單。 */
(function () {
  'use strict';
  var Api = window.CPApi, U = window.CPU, esc = U.esc;
  var $ = function (id) { return document.getElementById(id); };
  var MAX_TICKETS = 8, HOLD_SECONDS = 300;
  var TYPE_ORDER = ['adult', 'student', 'senior'];

  var S = {
    user: null, movies: [], cinemas: [], showtimes: [],
    movieId: null, dateId: null, showtimeId: null,
    qty: { adult: 0, student: 0, senior: 0 }, picked: [],
    phase: 'select',          // select | held | paid | ended
    order: null, ended: null, // ended: { reason, text }
    busy: false, view: 'buy', notice: null, sync: null, ready: false,
    elsewhere: false,         // 偵測到本人在其他分頁／裝置有保留中的座位，但這個分頁沒有該訂單
    expiryPending: false      // 本機倒數已到，等待伺服器確認（離線時仍可按付款，由伺服器判定）
  };
  // 標記只屬於這次登入。清除頁面時同步作廢先前開始的查詢、計時器與交易回呼。
  // 主動登出只遮蔽本頁。其他分頁即使換人，也要等本人在此頁登入或重新載入。
  var manualLogout = false;
  var sessionTag = null, signingOut = null, blockedTag = null, checkingOrder = false;
  var epoch = 0, meInflight = null, forceFocus = false, offlineNoted = false, retryTimer = null;
  var seatmap = null, historyView = null, cdTimer = null, paidTimer = null, afterLogin = null, authMode = 'login', expiring = false;

  /* ---------- 小工具 ---------- */
  function note(type, text) { S.notice = { type: type, text: text }; renderNotice(); }
  function showtime() { for (var i = 0; i < S.showtimes.length; i++) if (S.showtimes[i].id === S.showtimeId) return S.showtimes[i]; return null; }
  function movie() { for (var i = 0; i < S.movies.length; i++) if (S.movies[i].id === S.movieId) return S.movies[i]; return null; }
  function todayId() { return new Date(Api.serverNow() + 8 * 3600e3).toISOString().slice(0, 10); }
  function dates() {
    var seen = {}, out = [];
    S.showtimes.forEach(function (s) { var d = U.dateOf(s.starts_at); if (!seen[d]) { seen[d] = 1; out.push(d); } });
    return out.sort();
  }
  function showsFor(dateId, movieId, cinemaId) {
    return S.showtimes.filter(function (s) { return U.dateOf(s.starts_at) === dateId && s.movie_id === movieId && (cinemaId == null || s.cinema_id === cinemaId); })
      .sort(function (a, b) { return a.starts_at < b.starts_at ? -1 : 1; });
  }
  function priceOf(st, name) { var p = (st && st.prices || []).filter(function (x) { return x.name === name; })[0]; return p || null; }
  function types(st) {
    var names = (st ? st.prices : []).map(function (p) { return p.name; });
    return names.sort(function (a, b) { var ia = TYPE_ORDER.indexOf(a), ib = TYPE_ORDER.indexOf(b); return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib); });
  }
  function qtyTotal() { var n = 0; Object.keys(S.qty).forEach(function (k) { n += S.qty[k]; }); return n; }
  function amount() { var st = showtime(), sum = 0; types(st).forEach(function (t) { var p = priceOf(st, t); sum += (S.qty[t] || 0) * p.amount; }); return sum; }
  function sortedPicks() { return S.picked.slice().sort(U.seatCmp); }
  // 依座位排序，依票種順序（全票→學生→敬老）逐座配票種
  function assignments() {
    var st = showtime(), seq = [];
    types(st).forEach(function (t) { for (var i = 0; i < (S.qty[t] || 0); i++) seq.push(t); });
    return sortedPicks().map(function (label, i) { var p = priceOf(st, seq[i]); return { label: label, price: p }; });
  }
  function canConfirm() {
    var st = showtime();
    return S.phase === 'select' && !S.busy && st && st.bookable && qtyTotal() > 0 && S.picked.length === qtyTotal();
  }
  // API 的 bookable=false 只說明「現在不能買」，沒有原因欄位；只在能從欄位確證時才寫原因，有餘位不代表可以購票，不宣稱已售完。
  function closedReason(s) {
    if (s.available > 0) return '暫停售票';
    if (!s.prices || !s.prices.length) return '票價未公布';
    if (U.parseTime(s.starts_at) <= Api.serverNow()) return '已開演或已過場';
    return s.available === 0 ? '暫無可選座位' : '暫停售票';
  }
  function errText(e) {
    if (!e) return '發生未知錯誤';
    var map = {
      seat_unavailable: '座位剛被他人保留或售出，已更新座位圖，請重新選位。',
      showtime_closed: '此場次已停止售票。', price_unavailable: '此票種目前無法使用，請重新整理場次。',
      order_expired: '保留已逾時，座位已釋出，他人可以購買。', order_conflict: '訂單狀態已變更，已為你更新。',
      unauthorized: '登入已過期，請重新登入。', network: '無法連線到本機伺服器，請確認服務是否運作。'
    };
    return map[e.code] || e.message || '請求失敗';
  }

  /* ---------- 渲染：標頭與英雄區 ---------- */
  function renderHeader() {
    var u = S.user;
    $('who').hidden = !u; $('who').textContent = u ? ('會員 ' + u.username + (u.role === 'admin' ? '（管理員）' : '')) : '';
    $('admin-link').hidden = !(u && u.role === 'admin');
    $('btn-login').hidden = !!u; $('btn-logout').hidden = !u && !blockedTag;
    $('btn-logout').disabled = !!signingOut;
    $('btn-logout').textContent = signingOut ? '登出中…' : (blockedTag ? '重試登出' : '登出');
    document.querySelectorAll('[data-cp="nav"]').forEach(function (b) {
      if (b.getAttribute('data-value') === S.view) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
  }
  // 只在內容真的改變時才寫入 DOM；重繪前記住焦點、重繪後還原，避免鍵盤焦點被定時刷新打掉。
  function setHtml(el, html) {
    if (el.__h === html) return false;
    var active = document.activeElement;
    var f = active && el.contains(active) ? saveFocus() : null;
    el.__h = html; el.innerHTML = html; restoreFocus(f);
    return true;
  }
  function renderMovies() {
    setHtml($('movies'), S.movies.map(function (m) {
      var thumb = m.poster ? '<img src="' + esc(m.poster) + '" alt="" width="36" height="54">' : '<span class="mv-ph" aria-hidden="true">片</span>';
      return '<button type="button" class="mv" data-cp="movie" data-value="' + m.id + '" aria-pressed="' + (m.id === S.movieId) + '">' + thumb +
        '<span class="mv-t">' + esc(m.title) + '</span></button>';
    }).join(''));
  }
  function renderHero() {
    var m = movie();
    $('hero-title').textContent = m ? m.title : '尚無電影';
    $('hero-meta').innerHTML = m ? '<span class="badge-r">' + esc(m.rating || '') + '</span><span>' + m.duration_minutes + ' 分鐘</span><span class="sim-badge">模擬片單</span>' : '';
    $('hero-syn').textContent = m ? (m.synopsis || '') : '';
  }

  /* ---------- 渲染：日期與雙館比較 ---------- */
  function renderDates() {
    var today = todayId(), strip = $('dates'), keep = strip.scrollLeft;
    var html = dates().map(function (d) {
      return '<button type="button" class="date" data-cp="date" data-value="' + d + '" aria-pressed="' + (d === S.dateId) + '" aria-label="' + U.dateLabel(d) + ' 週' + U.weekOf(d) + (d === today ? '，今天' : '') + '">' +
        '<small>' + (d === today ? '今天' : '') + '</small><b>' + U.dateLabel(d) + '</b><span>週' + U.weekOf(d) + '</span></button>';
    }).join('');
    if (!setHtml(strip, html)) return;
    strip.scrollLeft = keep; // 重繪不讓日期列跳回最左；再依選中日期微調成可見
    var cur = strip.querySelector('[aria-pressed="true"]');
    if (cur && strip.clientWidth) {
      var l = cur.offsetLeft, r = l + cur.offsetWidth;
      if (r > keep + strip.clientWidth) strip.scrollLeft = r - strip.clientWidth + 8;
      else if (l < keep) strip.scrollLeft = Math.max(0, l - 8);
    }
  }
  function renderCompare() {
    var html = S.loadError ? loadErrorHTML() : S.cinemas.map(function (c) {
      var shows = showsFor(S.dateId, S.movieId, c.id), adult = [];
      shows.forEach(function (s) { var p = priceOf(s, 'adult'); if (p) adult.push(p.amount); });
      var cur = showtime() && showtime().cinema_id === c.id;
      var hall = shows.length ? shows[0].auditorium : '';
      var chips = shows.map(function (s) {
        var ok = s.bookable, p = priceOf(s, 'adult');
        return '<button type="button" class="chip" data-cp="showtime" data-value="' + s.id + '" aria-pressed="' + (s.id === S.showtimeId) + '"' + (ok ? '' : ' aria-disabled="true"') +
          ' aria-label="' + U.timeOf(s.starts_at) + '，' + esc(s.version) + (ok ? '，剩餘 ' + s.available + ' 位' : '，' + closedReason(s)) + '">' +
          '<b>' + U.timeOf(s.starts_at) + '</b><small>' + esc(s.version) + '</small>' +
          '<small>' + (ok ? '剩 ' + s.available + ' 位' : closedReason(s)) + '</small>' +
          (p ? '<small class="chip-p">全票 ' + U.fmtTWD(p.amount) + '</small>' : '') + '</button>';
      }).join('');
      return '<article class="cc' + (cur ? ' is-current' : '') + '"><h3>' + esc(c.name) + '</h3>' +
        '<p class="cc-sub">' + esc(hall) + (adult.length ? '｜全票 ' + U.fmtTWD(Math.min.apply(null, adult)) + (Math.max.apply(null, adult) !== Math.min.apply(null, adult) ? ' 起' : '') + '（模擬票價）' : '') + '</p>' +
        (shows.length ? '<div class="chips">' + chips + '</div>' : '<p class="cc-none">這天此館沒有此片場次。</p>') + '</article>';
    }).join('');
    setHtml($('compare'), html || '<p class="cc-none">目前沒有場次資料。</p>');
  }
  function renderSeatSum() {
    var s = showtime(), el = $('seat-sum');
    if (!s) { el.textContent = '請先在上方選一個場次。'; return; }
    el.textContent = s.cinema + ' ' + s.auditorium + '｜' + U.fmtDateTime(s.starts_at) + '｜' + s.version + '｜剩 ' + s.available + ' 位（模擬）';
  }

  /* ---------- 渲染：右側面板 ---------- */
  function summaryHTML() {
    var s = showtime(); if (!s) return '<p class="sum">尚未選擇場次。</p>';
    var seats = S.phase === 'held' || S.phase === 'paid' ? S.order.items.map(function (i) { return i.label; }).sort(U.seatCmp) : sortedPicks();
    return '<p class="sum"><b>' + esc(s.title) + '</b><br>' + esc(s.cinema) + '　' + esc(s.auditorium) + '<br>' + U.fmtDateTimeHtml(s.starts_at) + '（台北時間）｜' + esc(s.version) + '<br>座位：<b>' +
      (seats.length ? seats.join('、') : '尚未選座') + '</b>' + (S.phase === 'select' ? '（' + S.picked.length + '／' + qtyTotal() + '）' : '') + '</p>';
  }
  function totalHTML(n) { return '<div class="totalrow"><span>總額（新台幣，模擬）</span><strong class="total" data-cp="total" data-amount="' + n + '">' + U.fmtTWD(n) + '</strong></div>'; }

  function elsewhereHTML() {
    if (!S.elsewhere) return '';
    return '<div class="msg" data-type="warn"><p>你在其他分頁或裝置有保留中的座位，這個分頁沒有那筆訂單。</p>' +
      '<button type="button" class="btn btn-primary" data-cp="resume-held">回到那筆保留中的訂單</button></div>';
  }
  function loadErrorHTML() {
    return '<div class="msg" data-type="error" role="alert"><p>' + esc(S.loadError) + '</p><button type="button" class="btn btn-primary" data-cp="retry-load">重試</button></div>';
  }
  function panelSelect() {
    var st = showtime(), can = canConfirm();
    var rows = types(st).map(function (t) {
      var p = priceOf(st, t), q = S.qty[t] || 0;
      return '<li class="type"><div class="type-n">' + U.priceName(t) + '　' + U.fmtTWD(p.amount) + '<small>' + (U.PRICE_NOTE[t] || '') + '（模擬票價）</small></div>' +
        '<div class="stepper"><button type="button" class="step" data-cp="qty-dec" data-type="' + t + '" aria-label="減少' + U.priceName(t) + '"' + (q <= 0 ? ' aria-disabled="true"' : '') + '>−</button>' +
        '<span class="qty" data-cp="qty" data-type="' + t + '" aria-live="polite">' + q + '</span>' +
        '<button type="button" class="step" data-cp="qty-inc" data-type="' + t + '" aria-label="增加' + U.priceName(t) + '"' + (qtyTotal() >= MAX_TICKETS ? ' aria-disabled="true"' : '') + '>＋</button></div></li>';
    }).join('');
    var lines = assignments().filter(function (a) { return a.price; });
    var linesHTML = lines.length ? '<ul class="lines">' + lines.map(function (a) { return '<li><span>' + esc(a.label) + '　' + U.priceName(a.price.name) + '</span><span>' + U.fmtTWD(a.price.amount) + '</span></li>'; }).join('') + '</ul>' : '';
    var label = !st ? '請先選場次' : (!S.user ? '登入後確認保留' : '確認並保留座位');
    var aria = (can || (st && st.bookable && !S.user && qtyTotal() > 0 && S.picked.length === qtyTotal())) ? '' : ' aria-disabled="true"';
    var hint = !st ? '先選日期與場次。' : (!st.bookable ? '這個場次目前無法購票。' : (qtyTotal() === 0 ? '先選票種與張數，再點座位。' :
      (S.picked.length !== qtyTotal() ? '座位數需等於票數才能保留（最多 ' + MAX_TICKETS + ' 張）。' : (S.user ? '確認後由伺服器為你保留 5 分鐘（300 秒），需於時限內完成模擬付款。' : '保留座位需要會員身分，按下後登入或註冊。'))));
    return '<h2 tabindex="-1" data-cp="panel-heading">你的訂單</h2>' + elsewhereHTML() + summaryHTML() + '<ul class="types">' + rows + '</ul>' + linesHTML + totalHTML(amount()) +
      '<button type="button" class="btn btn-primary btn-block" data-cp="confirm"' + aria + '>' + label + '</button><p class="hint">' + hint + '</p>';
  }
  function panelHeld() {
    var o = S.order;
    var lines = '<ul class="lines">' + o.items.map(function (i) { return '<li><span>' + esc(i.label) + '　' + U.priceName(i.price_name) + '（下單票價）</span><span>' + U.fmtTWD(i.unit_price) + '</span></li>'; }).join('') + '</ul>';
    return '<h2 tabindex="-1" data-cp="panel-heading">座位保留中</h2>' + summaryHTML() +
      '<div class="countdown" data-cp="countdown" data-remaining="' + remaining() + '" role="timer" aria-label="保留倒數">' + U.fmtCountdown(remaining()) + '</div>' +
      (S.expiryPending ? '<p class="msg" data-type="warn">倒數已到，正在向伺服器確認是否逾時。若連不上線，仍可按「模擬付款成功」，由伺服器判定；逾時不會扣款。</p>' : '') +
      '<p class="hint center">以伺服器時間為準，保留到 ' + esc(U.timeOf(o.expires_at)) + ':' + esc(String(o.expires_at).slice(17, 19)) + '</p>' + lines + totalHTML(o.total) +
      '<div class="actions"><button type="button" class="btn btn-primary btn-block" data-cp="pay-ok"' + (S.busy ? ' aria-disabled="true"' : '') + '>模擬付款成功</button>' +
      '<div class="actions-2"><button type="button" class="btn" data-cp="pay-fail"' + (S.busy ? ' aria-disabled="true"' : '') + '>模擬付款失敗</button>' +
      '<button type="button" class="btn btn-danger" data-cp="cancel"' + (S.busy ? ' aria-disabled="true"' : '') + '>取消保留</button></div></div>' +
      '<p class="hint center">付款為模擬，不會扣任何款項；重複點擊不會重複收款。</p>';
  }
  function panelPaid() {
    var o = S.order;
    return '<h2 tabindex="-1" data-cp="panel-heading">電子票（模擬）</h2><p class="sum">訂單 <b>#' + o.id + '</b>｜共 ' + o.items.length + ' 張｜已付款（模擬）</p><div class="tickets">' + CPTicket.renderAll(o) + '</div>' + totalHTML(o.total) +
      '<div class="actions-2"><button type="button" class="btn" data-cp="to-orders">我的訂單</button><button type="button" class="btn btn-primary" data-cp="again">再買一場</button></div>' +
      '<p class="hint">票券為模擬，不可入場；票價為下單當下快照。管理員核銷後這裡會顯示「已核銷」。</p>';
  }
  function panelEnded() {
    return '<h2 tabindex="-1" data-cp="panel-heading">' + esc(S.ended.title) + '</h2><p class="sum">' + esc(S.ended.text) + '</p>' +
      '<button type="button" class="btn btn-primary btn-block" data-cp="again">重新選位</button>';
  }
  function renderPanel() {
    var f = saveFocus(), p = $('panel'), phase = S.phase;
    p.innerHTML = phase === 'held' ? panelHeld() : (phase === 'paid' ? panelPaid() : (phase === 'ended' ? panelEnded() : panelSelect()));
    mirrorNotice(p);
    p.classList.toggle('is-held', phase === 'held');
    restoreFocus(f);
  }
  function renderBar() {
    var b = $('bar');
    if (S.view !== 'buy' || S.phase === 'paid' || S.phase === 'ended') { b.innerHTML = ''; return; }
    if (S.phase === 'held') {
      b.innerHTML = '<div class="bar-t"><small>保留倒數</small><b class="bar-cd">' + U.fmtCountdown(remaining()) + '</b></div><button type="button" class="btn btn-primary" data-act="goto-panel">前往付款</button>';
      return;
    }
    var can = canConfirm(), st = showtime();
    b.innerHTML = '<div class="bar-t"><small>總額' + (qtyTotal() ? '（' + S.picked.length + '／' + qtyTotal() + ' 位）' : '') + '</small><b>' + U.fmtTWD(amount()) + '</b></div>' +
      '<button type="button" class="btn btn-primary" data-act="bar-main"' + (can || (st && st.bookable && !S.user && qtyTotal() > 0 && S.picked.length === qtyTotal()) ? '' : ' aria-disabled="true"') + '>' +
      (can || (!S.user && qtyTotal() > 0 && S.picked.length === qtyTotal()) ? (S.user ? '確認並保留' : '登入後保留') : (qtyTotal() ? '請選滿座位' : '請選票種')) + '</button>';
  }
  function renderNotice() {
    var n = document.querySelector('[data-cp="notice"]');
    n.textContent = S.notice ? S.notice.text : '選好日期、場次、票種與座位，即可模擬購票。';
    n.setAttribute('data-type', S.notice ? S.notice.type : 'info');
    var sn = $('seat-note'), warn = S.notice && (S.notice.type === 'warn' || S.notice.type === 'error');
    sn.hidden = !warn; sn.textContent = warn ? S.notice.text : ''; if (warn) sn.setAttribute('data-type', S.notice.type);
    mirrorNotice($('panel'));
  }
  // 警告與錯誤另外顯示在座位圖下方與訂單面板頂端（視覺複本，不重複朗讀），行動版使用者不必捲回頁首才看到。
  function mirrorNotice(panel) {
    var old = panel.querySelector('.panel-notice'); if (old) old.remove();
    if (!S.notice || (S.notice.type !== 'warn' && S.notice.type !== 'error')) return;
    var p = document.createElement('p'); p.className = 'msg panel-notice'; p.setAttribute('data-type', S.notice.type); p.setAttribute('aria-hidden', 'true'); p.textContent = S.notice.text;
    panel.insertBefore(p, panel.firstChild);
  }
  function renderSync() {
    var el = $('sync'), s = S.sync;
    if (!showtime() || blockedTag) { el.textContent = ''; return; }
    if (manualLogout) { el.textContent = '請重新登入或重新載入頁面查看座位。'; return; }
    if (!s) { el.textContent = '座位同步中…'; return; }
    if (s.ok) { el.textContent = '座位約每 2 秒自動同步｜最後同步 ' + new Date(s.at).toTimeString().slice(0, 8); el.classList.remove('is-bad'); }
    else { el.textContent = '座位同步中斷（' + errText(s.error) + '）' + Math.round((s.retryMs || 0) / 1000) + ' 秒後重試；目前畫面可能不是最新'; el.classList.add('is-bad'); }
  }
  function renderAll() {
    renderHeader(); renderMovies(); renderHero(); renderDates(); renderCompare(); renderSeatSum(); renderPanel(); renderBar(); renderNotice(); renderSync();
  }

  function saveFocus() {
    var a = document.activeElement;
    if (!a || a === document.body || !a.closest || a.closest('#seatmap')) return null;
    var k = { cp: a.getAttribute('data-cp'), v: a.getAttribute('data-value'), t: a.getAttribute('data-type'), act: a.getAttribute('data-act'), id: a.id || null };
    return (k.cp || k.act || k.id) ? k : null;
  }
  function restoreFocus(k) {
    if (!k) return;
    var sel = k.cp ? '[data-cp="' + k.cp + '"]' : (k.act ? '[data-act="' + k.act + '"]' : '#' + k.id);
    if (k.v) sel += '[data-value="' + k.v + '"]';
    if (k.t) sel += '[data-type="' + k.t + '"]';
    var els = document.querySelectorAll(sel), el = null;
    for (var i = 0; i < els.length; i++) if (!els[i].closest('[hidden]') && (els.length === 1 || els[i].offsetParent !== null)) { el = els[i]; break; }
    if (el && el !== document.activeElement) el.focus({ preventScroll: true });
  }
  // 階段切換（保留／已付款／結束／回選位）時給鍵盤與讀屏一個明確落點：面板標題。
  // 使用者自己按的（forceFocus）一定移過去並捲到；被輪詢或逾時帶動的，只在焦點原本就在面板或底列時才移，不搶別處的焦點。
  function focusInPanel() { var a = document.activeElement; return !!(a && a !== document.body && ($('panel').contains(a) || $('bar').contains(a))); }
  function focusPanelHeading(force) {
    var h = $('panel').querySelector('h2'); if (!h) return;
    h.setAttribute('tabindex', '-1'); h.focus({ preventScroll: !force });
  }
  function transition(fn) {
    var was = focusInPanel(), force = forceFocus; forceFocus = false;
    fn();
    if (force || was) focusPanelHeading(force);
  }

  /* ---------- 選擇邏輯 ---------- */
  function syncSeatmap() {
    if (!seatmap) return;
    var st = showtime();
    seatmap.setShowtime(!manualLogout && !blockedTag && S.view === 'buy' && st ? st.id : null);
    seatmap.setPicked(S.phase === 'select' ? S.picked : []);
    seatmap.setLocked(S.phase !== 'select');
  }
  function firstBookable() {
    var list = showsFor(S.dateId, S.movieId).filter(function (s) { return s.bookable; });
    return list.length ? list[0].id : null;
  }
  function ensureShowtime() {
    var cur = showtime();
    if (cur && U.dateOf(cur.starts_at) === S.dateId && cur.movie_id === S.movieId) return;
    S.showtimeId = firstBookable(); S.picked = []; fixQty();
  }
  function fixQty() {
    var st = showtime(), ok = types(st);
    Object.keys(S.qty).forEach(function (k) { if (ok.indexOf(k) < 0) S.qty[k] = 0; });
    while (qtyTotal() > MAX_TICKETS) { for (var i = TYPE_ORDER.length - 1; i >= 0 && qtyTotal() > MAX_TICKETS; i--) if (S.qty[TYPE_ORDER[i]] > 0) S.qty[TYPE_ORDER[i]]--; }
  }
  function guardSelect() {
    if (S.busy) return false;
    if (blockedTag) { warnLogout(); return false; }
    if (S.phase === 'held') { note('warn', '座位保留中，請先付款或取消。'); return false; }
    if (S.phase === 'paid' || S.phase === 'ended') { note('info', '這筆訂單已結束，請按「再買一場」重新選位。'); return false; }
    return true;
  }
  function persistPrefs() { U.save('prefs', { movieId: S.movieId, dateId: S.dateId, showtimeId: S.showtimeId }); }
  function setMovie(id) {
    if (!guardSelect() || id === S.movieId) return;
    S.movieId = id; S.picked = []; ensureShowtime(); persistPrefs(); renderAll(); syncSeatmap();
  }
  function setDate(d) {
    if (!guardSelect() || d === S.dateId) return;
    S.dateId = d; S.picked = []; ensureShowtime(); persistPrefs(); renderAll(); syncSeatmap();
  }
  function setShowtime(id) {
    if (!guardSelect()) return;
    var s = S.showtimes.filter(function (x) { return x.id === id; })[0];
    if (!s) return;
    if (!s.bookable) { note('warn', U.timeOf(s.starts_at) + ' 場次' + closedReason(s) + '，請改選其他場次。'); return; }
    if (id !== S.showtimeId) { S.showtimeId = id; S.picked = []; fixQty(); note('info', '已選 ' + s.cinema + ' ' + U.timeOf(s.starts_at) + ' 場，請選票種與座位。'); }
    persistPrefs(); renderAll(); syncSeatmap();
  }
  function changeQty(type, d) {
    if (!guardSelect()) return;
    var st = showtime(); if (!st || !priceOf(st, type)) return;
    var cur = S.qty[type] || 0, next = cur + d;
    if (next < 0) return;
    if (d > 0 && qtyTotal() >= MAX_TICKETS) { note('warn', '每筆訂單最多 ' + MAX_TICKETS + ' 張（模擬限制）。'); return; }
    S.qty[type] = next;
    // 票數減少時，從最後選的座位開始退選
    while (S.picked.length > qtyTotal()) S.picked.pop();
    S.notice = null; renderNotice(); renderPanel(); renderBar(); seatmap.setPicked(S.picked);
  }
  function toggleSeat(label) {
    if (!guardSelect()) return;
    var i = S.picked.indexOf(label);
    if (i >= 0) { S.picked.splice(i, 1); note('info', '已退選 ' + label + '。'); }
    else if (qtyTotal() === 0) { note('warn', '請先選擇票種與張數。'); return; }
    else if (S.picked.length >= qtyTotal()) { note('warn', '已選滿 ' + qtyTotal() + ' 位，請先退選或增加票數。'); return; }
    else { S.picked.push(label); note('info', '已選 ' + label + '（' + S.picked.length + '／' + qtyTotal() + '）。'); }
    renderPanel(); renderBar(); seatmap.setPicked(S.picked);
  }
  function seatBlocked(label, status, locked) {
    var text = { held: '被其他會員保留中，若對方逾時未付款會自動釋出。', sold: '已售出，不能再選。', unavailable: '為初始不開放座位。', holding: '是你保留中的座位（尚未付款），請在右側付款或取消。', bought: '是你已購買的座位，可到「我的訂單」查看電子票。' }[status];
    if (locked && !text) { guardSelect(); return; }
    note('warn', label + ' ' + (text || '目前無法選取。'));
  }

  function resetAll() {
    if (S.busy || blockedTag) return;
    if (S.phase === 'held') { note('warn', '座位保留中，請先付款或取消，不能直接重來。'); return; }
    S.phase = 'select'; S.order = null; S.ended = null; S.picked = []; S.qty = { adult: 0, student: 0, senior: 0 };
    stopPaidPoll(); stopCountdown();
    note('info', '已重來，請重新選票種與座位。'); renderAll(); syncSeatmap();
  }

  /* ---------- 資料載入 ---------- */
  function loadShowtimes() {
    return Api.showtimes().then(function (d) {
      S.showtimes = d.showtimes; S.loadError = null;
      // 後台「展示重置」會換掉片單與場次編號：目前選的片已不在場次裡，就重讀片單與影城、改選有場次的片
      if (S.ready && S.phase === 'select' && S.showtimes.length && !S.showtimes.some(function (x) { return x.movie_id === S.movieId; })) return reloadCatalog().then(function () { return d; });
      if (S.ready) { if (S.phase === 'select') ensureShowtime(); renderDates(); renderCompare(); renderSeatSum(); renderPanel(); renderBar(); syncSeatmap(); }
      return d;
    });
  }
  function reloadCatalog() {
    return Promise.all([Api.movies(), Api.cinemas()]).then(function (r) {
      S.movies = r[0].movies; S.cinemas = r[1].cinemas;
      var withShows = S.movies.filter(function (m) { return S.showtimes.some(function (x) { return x.movie_id === m.id; }); });
      S.movieId = (withShows[0] || S.movies[0] || {}).id || null; S.showtimeId = null; S.picked = [];
      ensureShowtime(); renderAll(); syncSeatmap();
      note('warn', '片單與場次已更新（可能是後台重置了展示資料），已為你改選目前有場次的電影。');
    }, function () {});
  }
  // 重載同一分頁也不能自動恢復登出未確認的會員。只存此頁公開標記，不跨頁借用。
  function rememberLogout(tag) {
    try {
      if (tag) sessionStorage.setItem('cp41.logoutPending', tag);
      else sessionStorage.removeItem('cp41.logoutPending');
    } catch (e) { /* 禁用儲存時仍維持此頁遮蔽 */ }
  }
  function loadUser() {
    if (manualLogout) return Promise.resolve();
    var ep = epoch;
    return Api.me().then(function (d) {
      if (ep !== epoch || blockedTag) return;
      var pending = null;
      try { pending = sessionStorage.getItem('cp41.logoutPending'); } catch (e) {}
      if (pending && pending === d.session_tag) {
        manualLogout = true; blockedTag = pending; S.user = sessionTag = null; U.dropIdentityData(); return;
      }
      rememberLogout(null);
      S.user = d.user; sessionTag = d.session_tag;
    }, function (e) {
      if (ep !== epoch || blockedTag) return;
      if (e.status !== 401) throw e;
      S.user = sessionTag = null; rememberLogout(null); U.dropIdentityData();
    });
  }

  // 不把舊頁面正在等候的 /me 當成新操作的身分證明。
  function checkIdentity(fresh) {
    if (manualLogout || signingOut || blockedTag) return Promise.resolve('unknown');
    if (!fresh && meInflight) return meInflight;
    var ep = epoch;
    var request = Api.me().then(function (d) { return d; }, function (e) {
      return e.status === 401 ? null : undefined;
    }).then(function (d) {
      if (ep !== epoch || meInflight !== request) return 'unknown';
      meInflight = null;
      if (d === undefined) return 'unknown';
      return adoptIdentity(d && d.user, d && d.session_tag, true);
    });
    meInflight = request;
    return request;
  }
  function adoptIdentity(u, tag, announce) {
    var oldId = S.user ? S.user.id : null, newId = u ? u.id : null;
    if (oldId === newId && sessionTag === tag && !blockedTag) {
      if (u && S.user.role !== u.role) { S.user = u; renderHeader(); }
      return 'same';
    }
    var hadUser = oldId !== null;
    epoch++; meInflight = null; forceFocus = false; checkingOrder = false;
    sessionTag = tag; if (u) { blockedTag = null; rememberLogout(null); }
    U.dropIdentityData(); stopCountdown(); stopPaidPoll(); clearTimeout(retryTimer);
    S.user = u; S.busy = false; S.phase = 'select'; S.order = null; S.ended = null;
    S.notice = null; S.sync = null;
    if (hadUser) { S.picked = []; S.qty = { adult: 0, student: 0, senior: 0 }; }
    S.elsewhere = false; S.expiryPending = false; offlineNoted = false; expiring = false;
    if (historyView) { historyView.destroy(); historyView = null; }
    $('orders-host').textContent = '';
    $('auth-user').value = ''; $('auth-pass').value = ''; afterLogin = null;
    if ($('dlg-auth').open) $('dlg-auth').close();
    // 即使同場也丟棄前一位的「本人已購」狀態。
    if (seatmap) seatmap.setShowtime(null);
    renderAll(); syncSeatmap();
    if (announce) note('warn', u ? '登入已變更，目前帳號為「' + u.username + '」。請確認帳號後再操作。' : '登入已失效，已清除本機訂單與票券，請重新登入。');
    if (u && announce) resumeFromServer();
    if (S.view === 'orders') showOrdersView();
    return u ? 'changed' : 'out';
  }
  function unauthorized(ep) {
    if (ep === epoch && S.user) adoptIdentity(null, null, true);
  }

  /* ---------- 保留訂單：倒數、恢復、逾時 ---------- */
  function remaining() { return S.order ? Math.max(0, (U.parseTime(S.order.expires_at) - Api.serverNow()) / 1000) : 0; }
  function startCountdown() {
    stopCountdown(); expiring = false;
    cdTimer = setInterval(function () {
      var r = remaining();
      var cd = document.querySelector('[data-cp="countdown"]');
      if (cd) { cd.setAttribute('data-remaining', Math.ceil(r)); cd.textContent = U.fmtCountdown(r); }
      var bc = document.querySelector('.bar-cd'); if (bc) bc.textContent = U.fmtCountdown(r);
      if (r <= 0 && !expiring) onExpiry();
    }, 250);
  }
  function stopCountdown() { clearInterval(cdTimer); cdTimer = null; }
  function enterHeld(order) {
    S.order = order; S.phase = 'held'; S.picked = []; S.ended = null; S.elsewhere = false; S.expiryPending = false; offlineNoted = false;
    var s = S.showtimes.filter(function (x) { return x.id === order.showtime_id; })[0];
    if (s) { S.movieId = s.movie_id; S.dateId = U.dateOf(s.starts_at); S.showtimeId = s.id; }
    startCountdown(); transition(renderAll); syncSeatmap(); seatmap.refreshNow();
  }
  function enterPaid(order) {
    S.order = order; S.phase = 'paid'; stopCountdown(); S.picked = []; S.expiryPending = false;
    if (S.user) U.save('order.' + order.id, { uid: S.user.id, order: order });
    transition(renderAll); syncSeatmap(); seatmap.refreshNow(); startPaidPoll();
    var p = $('panel'); p.classList.remove('enter'); void p.offsetWidth; p.classList.add('enter');
  }
  function enterEnded(reason, title, text, type) {
    stopCountdown(); stopPaidPoll();
    S.phase = 'ended'; S.ended = { reason: reason, title: title, text: text }; S.order = null; S.picked = []; S.expiryPending = false;
    note(type || 'warn', text); transition(renderAll); syncSeatmap(); seatmap.refreshNow(); loadShowtimes().catch(function () {});
    var p = $('panel'); p.classList.remove('enter'); void p.offsetWidth; p.classList.add('enter');
  }
  function backToSelect(text, type) {
    stopCountdown(); stopPaidPoll(); S.phase = 'select'; S.order = null; S.ended = null; S.picked = []; S.expiryPending = false;
    if (text) note(type || 'info', text);
    transition(renderAll); syncSeatmap(); seatmap.refreshNow(); loadShowtimes().catch(function () {});
  }
  // 以伺服器狀態為準重新整理目前訂單。resolve { offline:true } 表示連不上伺服器（狀態未知）。
  function refreshOrder() {
    if (!S.order || S.busy) return Promise.resolve({});
    var id = S.order.id, ep = epoch;
    return Api.order(id).then(function (d) {
      if (ep !== epoch || S.busy || !S.order || S.order.id !== id) return {};
      offlineNoted = false;
      if (S.expiryPending && d.order.status === 'held') { S.expiryPending = false; if (S.phase === 'held') renderPanel(); }
      applyOrder(d.order); return {};
    }, function (e) { return S.busy ? {} : onOrderError(e, id, ep); });
  }
  // 訂單讀取失敗：先核對身分再決定。換人 → adoptIdentity 已重置畫面，不碰新身分的資料；同一人但這筆已不存在 → 只清這一筆並停止反覆補查。
  function onOrderError(e, id, ep) {
    if (ep !== epoch || !S.order || S.order.id !== id) return {};
    if (e.network) return { offline: true };
    if (e.status === 401) { unauthorized(ep); return {}; }
    if (e.status === 403 || e.status === 404) {
      return checkIdentity().then(function (r) {
        if (r === 'changed' || r === 'out' || ep !== epoch) return {};
        if (S.order && S.order.id === id) {
          U.drop('order.' + id); stopCountdown(); stopPaidPoll();
          S.phase = 'select'; S.order = null; S.ended = null; S.picked = []; S.expiryPending = false;
          note('warn', '訂單 #' + id + ' 已不存在或無法讀取，已清掉這筆本機資料，不再重複查詢。'); transition(renderAll); syncSeatmap(); seatmap.refreshNow();
        }
        return {};
      });
    }
    note('error', errText(e)); return {};
  }
  function applyOrder(o) {
    if (!S.order || S.order.id !== o.id) return;
    if (o.status === 'held') { if (S.phase !== 'held') return; S.order = o; renderPanel(); return; }
    if (o.status === 'paid') { if (S.phase !== 'paid') note('success', '已確認模擬付款成功，電子票已出票。'); if (S.phase !== 'paid' || JSON.stringify(o.items) !== JSON.stringify(S.order.items)) enterPaid(o); else { S.order = o; if (!paidSame(o)) renderPanel(); } return; }
    if (o.status === 'expired') enterEnded('expired', '保留已逾時', '座位保留已逾時，已釋放給其他會員；你可以重新選位。他人可能已搶到相同座位。', 'warn');
    else if (o.status === 'failed') enterEnded('failed', '模擬付款失敗', '模擬付款失敗，座位已釋放。你可以重新選位再試。', 'error');
    else if (o.status === 'cancelled') backToSelect('已取消保留，座位已釋放。', 'success');
  }
  function paidSame(o) { return $('panel').querySelectorAll('.tk.is-redeemed').length === o.items.filter(function (i) { return i.ticket && i.ticket.redeemed_at; }).length; }
  // 本機倒數歸零：向伺服器確認。連不上時不鎖死付款，提示後每 3 秒再試；連上後以伺服器為準（已逾時 → 結束；仍有效 → 校正倒數）。
  function onExpiry() {
    if (S.busy) return;
    var ep = epoch, id = S.order.id;
    expiring = true;
    if (!S.expiryPending) { S.expiryPending = true; renderPanel(); }
    refreshOrder().then(function (r) {
      if (ep !== epoch || !S.order || S.order.id !== id || S.phase !== 'held') return;
      if (r && r.offline && !offlineNoted) {
        offlineNoted = true;
        note('warn', '保留倒數已到，但目前連不上伺服器，無法確認是否逾時。你仍可按「模擬付款成功」，由伺服器判定；連線恢復後會自動更新。');
      }
      setTimeout(function () { if (ep === epoch && S.phase === 'held' && S.order.id === id) expiring = false; }, r && r.offline ? 3000 : 1500);
    });
  }
  function startPaidPoll() {
    stopPaidPoll();
    paidTimer = setInterval(function () { if (!document.hidden && S.phase === 'paid') refreshOrder(); }, 4000);
  }
  function stopPaidPoll() { clearInterval(paidTimer); paidTimer = null; }

  // 重新整理或登入後，從伺服器找回仍在保留中的訂單
  function resumeFromServer() {
    if (!S.user || S.busy) return Promise.resolve(false);
    var ep = epoch, uid = S.user.id;
    return Api.orders().then(function (d) {
      if (ep !== epoch || S.busy || S.phase !== 'select') return false; // 回來時已換人，不寫入也不套用
      U.save('history.' + uid, { uid: uid, at: Date.now(), orders: d.orders });
      var held = d.orders.filter(function (o) { return o.status === 'held' && U.parseTime(o.expires_at) > Api.serverNow(); });
      if (!held.length || S.phase === 'held') return false;
      enterHeld(held[0]);
      note('info', '已恢復你保留中的訂單 #' + held[0].id + '，請於倒數結束前完成模擬付款。' + (held.length > 1 ? '另有 ' + (held.length - 1) + ' 筆保留中訂單將在時限後自動釋放。' : ''));
      return true;
    }, function (e) { if (e.status === 401) unauthorized(ep); return false; });
  }

  /* ---------- 確認保留（防重送：單一飛行中、網路中斷先查訂單而不盲目重送；每個敏感操作前先核對身分） ---------- */
  // 核對失敗不發送交易。連線恢復後需本人重新確認。
  function guarded(fn) {
    var ep = epoch, order = S.order;
    checkIdentity(true).then(function (r) {
      if (ep !== epoch) return;
      if (r !== 'same' || !S.user || S.order !== order) {
        S.busy = false; renderPanel(); renderBar();
        note('warn', '無法確認身分或訂單已變更，本次操作未送出。請重新確認。'); return;
      }
      fn(ep);
    });
  }
  function confirmHold() {
    if (S.busy || S.phase !== 'select') return;
    if (blockedTag) { warnLogout(); return; }
    var st = showtime();
    if (!st || !st.bookable) { note('warn', '這個場次目前無法購票。'); return; }
    if (qtyTotal() === 0) { note('warn', '請先選票種與張數。'); return; }
    if (S.picked.length !== qtyTotal()) { note('warn', '座位數需等於票數（' + S.picked.length + '／' + qtyTotal() + '）。'); return; }
    if (!S.user) { openAuth('login', 'confirm'); return; }
    if (!seatmap.getData()) { note('warn', '座位資料尚未載入，請稍候。'); return; }
    S.busy = true; renderPanel(); renderBar(); note('info', '正在確認身分並向伺服器保留座位…');
    guarded(doHold);
  }
  function doHold(ep) {
    var st = showtime(), data = seatmap.getData(), by = {};
    if (!st || !st.bookable || !data || S.phase !== 'select' || !qtyTotal() || qtyTotal() !== S.picked.length) {
      S.busy = false; renderPanel(); renderBar(); note('warn', '場次或座位已變更，未送出保留。請重新確認。'); return;
    }
    data.seats.forEach(function (x) { by[x.label] = x; });
    var list = assignments(), items = list.map(function (a) { return { seat_id: by[a.label].id, price_id: a.price.id }; });
    var pend = { uid: S.user.id, at: Date.now(), showtimeId: st.id, labels: list.map(function (a) { return a.label; }).sort() };
    U.save('pending', pend);
    Api.createOrder(st.id, items).then(function (d) {
      if (ep !== epoch) return; // 送出後身分已變：不把這筆訂單顯示給新身分
      U.drop('pending'); S.busy = false; forceFocus = true;
      enterHeld(d.order); note('success', '已為你保留 ' + d.order.items.map(function (i) { return i.label; }).sort(U.seatCmp).join('、') + '，請於 5 分鐘內完成模擬付款。');
    }, function (e) {
      if (ep !== epoch) return;
      if (e.network || e.status >= 500) { reconcile(pend, 0, ep); return; }
      U.drop('pending'); S.busy = false;
      if (e.status === 401) { unauthorized(ep); return; }
      if (e.code === 'seat_unavailable' && S.elsewhere) note('warn', '這些座位已被保留，其中可能是你在其他分頁或裝置保留的。請用面板上的「回到那筆保留中的訂單」付款，或等 5 分鐘自動釋放。');
      else note('error', errText(e));
      if (e.code === 'seat_unavailable' || e.code === 'showtime_closed') { seatmap.refreshNow(); loadShowtimes().catch(function () {}); }
      renderPanel(); renderBar();
    });
  }
  // 結果未知：用 GET /api/orders 比對，不重送 POST
  function reconcile(pend, tries, ep) {
    tries = tries || 0; ep = ep === undefined ? epoch : ep;
    if (ep !== epoch) return;
    S.busy = true; renderPanel(); renderBar();
    if (pend.uid !== undefined && (!S.user || S.user.id !== pend.uid)) { U.drop('pending'); S.busy = false; return; } // 待處理的保留屬於別人，不採用
    Api.orders().then(function (d) {
      if (ep !== epoch) return;
      var hit = d.orders.filter(function (o) {
        return o.status === 'held' && o.showtime_id === pend.showtimeId && U.parseTime(o.created_at) >= pend.at - 15000 &&
          o.items.map(function (i) { return i.label; }).sort().join() === pend.labels.join();
      })[0];
      U.drop('pending'); S.busy = false;
      if (hit) { forceFocus = true; enterHeld(hit); note('success', '網路回應遺失，已找回你剛建立的保留訂單 #' + hit.id + '（沒有重複下單）。'); }
      else { note('error', '尚未查到這筆保留，請先到「我的訂單」確認結果。'); renderPanel(); renderBar(); seatmap.refreshNow(); }
    }, function (e) {
      if (ep !== epoch) return;
      if (e.status === 401) { unauthorized(ep); return; }
      if (e.network || e.status >= 500) {
        note('warn', '無法確認保留結果，連線恢復後會查詢原單，不會重送。');
        retryTimer = setTimeout(function () { reconcile(pend, tries + 1, ep); }, tries < 3 ? 1500 : 5000); return;
      }
      S.busy = false;
      note('error', '無法確認保留結果（' + errText(e) + '）。為避免重複下單，請待連線恢復後按「我的訂單」確認，不要重複送出。');
      renderPanel(); renderBar();
    });
  }
  // 付款／取消的回應遺失時，只讀原訂單。查到結果前不接受另一筆交易。
  function verifyResult(id, ep) {
    if (ep !== epoch || !S.order || S.order.id !== id || checkingOrder) return;
    checkingOrder = S.busy = true;
    note('warn', '連線中斷，正在確認訂單狀態…'); renderPanel();
    Api.order(id).then(function (d) {
      if (ep !== epoch || !S.order || S.order.id !== id) return;
      checkingOrder = S.busy = false;
      if (d.order.status === 'held') note('warn', '已查到原單仍在保留中，請確認後再操作。');
      applyOrder(d.order);
      if (historyView && S.view === 'orders') historyView.refresh();
    }, function (e) {
      if (ep !== epoch || !S.order || S.order.id !== id) return;
      checkingOrder = false;
      if (e.network || e.status >= 500) {
        note('warn', '尚未確認訂單結果。恢復連線後會查詢原單，不會重送。');
        retryTimer = setTimeout(function () { verifyResult(id, ep); }, 3000);
        return;
      }
      S.busy = false; renderPanel(); onOrderError(e, id, ep);
    });
  }
  function pay(success) {
    if (S.busy || S.phase !== 'held') return;
    var id = S.order.id;
    S.busy = true; renderPanel(); note('info', success ? '模擬付款處理中…' : '模擬付款失敗處理中…');
    guarded(function (ep) { doPay(id, success, ep); });
  }
  function doPay(id, success, ep) {
    Api.pay(id, success).then(function (d) {
      if (ep !== epoch) return;
      S.busy = false;
      if (d.order.status === 'paid') { forceFocus = true; enterPaid(d.order); note('success', '模擬付款成功，電子票已出票（模擬，不可入場）。'); }
      else { forceFocus = true; applyOrder(d.order); }
    }, function (e) {
      if (ep !== epoch) return;
      S.busy = false;
      if (e.network || e.status >= 500) { verifyResult(id, ep); return; }
      if (e.status === 401 || e.status === 403 || e.status === 404) { Promise.resolve(onOrderError(e, id, ep)).then(function () { if (S.order && S.order.id === id) renderPanel(); }); return; }
      if (e.code === 'order_expired') { enterEnded('expired', '保留已逾時', errText(e) + ' 付款沒有成立，也沒有扣款。', 'warn'); return; }
      note('error', errText(e)); refreshOrder();
    });
  }
  function cancelHold() {
    if (S.busy || S.phase !== 'held') return;
    var id = S.order.id; S.busy = true; renderPanel();
    guarded(function (ep) {
      Api.cancel(id).then(function (d) { if (ep !== epoch) return; S.busy = false; forceFocus = true; applyOrder(d.order); }, function (e) {
        if (ep !== epoch) return;
        S.busy = false;
        if (e.network || e.status >= 500) { verifyResult(id, ep); return; }
        if (e.status === 401 || e.status === 403 || e.status === 404) { Promise.resolve(onOrderError(e, id, ep)).then(function () { if (S.order && S.order.id === id) renderPanel(); }); return; }
        if (e.code === 'order_expired') { enterEnded('expired', '保留已逾時', errText(e), 'warn'); return; }
        note('error', errText(e)); renderPanel(); refreshOrder();
      });
    });
  }

  /* ---------- 座位輪詢回呼 ---------- */
  function onSeatData(data) {
    S.sync = { ok: true, at: Date.now() }; renderSync();
    var st = showtime(); if (!st) return;
    var by = {}, mineHeld = 0;
    data.seats.forEach(function (s) { by[s.label] = s; if (s.mine && s.status === 'held') mineHeld++; });
    if (S.phase === 'select' && S.picked.length) {
      var lost = S.picked.filter(function (l) { return !by[l] || by[l].status !== 'available'; });
      if (lost.length) {
        S.picked = S.picked.filter(function (l) { return lost.indexOf(l) < 0; });
        note('warn', lost.join('、') + ' 剛被其他會員保留或售出，已從你的選擇移除，請改選其他座位。');
        renderPanel(); renderBar(); seatmap.setPicked(S.picked);
      }
    }
    // 本人在別處（其他分頁／裝置）保留、這個分頁卻沒有那筆訂單：提示並提供回到付款的入口
    var elsewhere = S.phase === 'select' && !!S.user && mineHeld > 0;
    if (elsewhere !== S.elsewhere) {
      S.elsewhere = elsewhere; renderPanel();
      if (elsewhere) note('warn', '你在其他分頁或裝置有保留中的座位（' + data.seats.filter(function (x) { return x.mine && x.status === 'held'; }).map(function (x) { return x.label; }).join('、') + '）。請按面板上的「回到那筆保留中的訂單」付款，或等 5 分鐘自動釋放。');
    }
    var free = data.seats.filter(function (s) { return s.status === 'available'; }).length;
    if (st.available !== free) { st.available = free; renderSeatSum(); renderCompare(); }
    if (S.phase === 'held' && S.order && mineHeld < S.order.items.length && !expiring && !S.busy) { var activeId = S.order.id, ep = epoch; expiring = true; refreshOrder().then(function () { if (epoch === ep && S.phase === 'held' && S.order.id === activeId) expiring = false; }); }
  }
  function onSeatSync(info) { S.sync = info; renderSync(); }

  /* ---------- 登入／註冊 ---------- */
  function openAuth(mode, after) {
    afterLogin = after || null; setAuthMode(mode || 'login'); $('auth-msg').hidden = true;
    var dlg = $('dlg-auth'); if (!dlg.open) dlg.showModal(); $('auth-user').focus();
  }
  function setAuthMode(m) {
    authMode = m;
    $('auth-title').textContent = m === 'login' ? '登入' : '註冊新帳號';
    $('auth-submit').textContent = m === 'login' ? '登入' : '註冊並登入';
    $('auth-pass').setAttribute('autocomplete', m === 'login' ? 'current-password' : 'new-password');
    document.querySelectorAll('[data-cp="auth-mode"]').forEach(function (b) { b.setAttribute('aria-pressed', b.getAttribute('data-value') === m); });
  }
  function submitAuth(e) {
    e.preventDefault();
    var u = $('auth-user').value.trim(), p = $('auth-pass').value, msg = $('auth-msg'), btn = $('auth-submit');
    if (btn.getAttribute('aria-disabled') === 'true') return;
    if (!u || !p) { msg.textContent = '請輸入帳號與密碼。'; msg.hidden = false; return; }
    btn.setAttribute('aria-disabled', 'true'); msg.hidden = true;
    var ep = epoch, mode = authMode, next = afterLogin;
    (mode === 'login' ? Api.login(u, p) : Api.register(u, p)).then(function (d) {
      btn.removeAttribute('aria-disabled');
      if (ep !== epoch) return;
      manualLogout = false; signingOut = null;
      adoptIdentity(d.user, d.session_tag, false); U.signalSession();
      if (!document.activeElement || document.activeElement === document.body || document.activeElement.offsetParent === null) $('btn-logout').focus({ preventScroll: true });
      note('success', (mode === 'login' ? '登入成功，' : '註冊成功，') + '歡迎 ' + d.user.username + '。' + (next === 'confirm' ? '請確認座位後再按保留。' : ''));
      resumeFromServer();
    }, function (er) {
      btn.removeAttribute('aria-disabled');
      if (ep !== epoch) return;
      msg.textContent = errText(er); msg.hidden = false;
    });
  }
  function warnLogout() {
    note('warn', signingOut ? '本頁已隱藏會員資料，正在確認登出…' : '無法確認登出，伺服器可能仍保持登入。請勿交給他人使用，連線恢復後請重試登出。');
  }
  function logout() {
    var tag = sessionTag || blockedTag;
    if (signingOut || !tag) return;
    manualLogout = true; signingOut = blockedTag = tag; rememberLogout(tag);
    adoptIdentity(null, null, false);
    var ep = epoch;
    warnLogout(); $('btn-login').focus({ preventScroll: true });
    Api.logout(tag).then(function (d) {
      if (ep !== epoch) return;
      if (!d || d.ok !== true) { signingOut = null; renderHeader(); warnLogout(); return; }
      signingOut = blockedTag = null; rememberLogout(null);
      U.signalSession(); renderHeader(); renderSync();
      note('info', '原帳號已登出。共用電腦請確認目前登入狀態。');
    }, function (e) {
      if (ep !== epoch) return;
      signingOut = null;
      if (e.status === 401 || e.code === 'session_changed') {
        blockedTag = null; rememberLogout(null); renderHeader();
        renderSync();
        note('warn', '登入狀態已變更，未執行登出。請重新登入或重新載入頁面確認目前帳號。');
      } else { renderHeader(); warnLogout(); }
    });
  }

  /* ---------- 視圖：購票／我的訂單 ---------- */
  function setView(v, push) {
    S.view = v;
    $('view-buy').hidden = v !== 'buy'; $('view-orders').hidden = v !== 'orders';
    $('hero').hidden = v !== 'buy';
    if (push !== false) { try { history.replaceState(null, '', v === 'orders' ? '#orders' : '#'); } catch (e) { /* file:// 以外不會發生 */ } }
    renderHeader(); renderBar(); syncSeatmap();
    if (v === 'orders') showOrdersView();
  }
  function showOrdersView() {
    var host = $('orders-host');
    if (!S.user) {
      if (historyView) { historyView.destroy(); historyView = null; }
      host.innerHTML = '<p class="msg">請先登入，才能查看你的歷史訂單與電子票。</p><button type="button" class="btn btn-primary" data-cp="login">登入／註冊</button>';
      return;
    }
    if (!historyView || historyView.userId !== S.user.id) {
      if (historyView) historyView.destroy();
      host.innerHTML = '';
      var hv = { ep: epoch, uid: S.user.id };
      historyView = window.CPHistory.mount(host, { userId: S.user.id, isCurrent: function () { return hv.ep === epoch && !!S.user && S.user.id === hv.uid; }, verify: checkIdentity, onUnauthorized: function () { unauthorized(hv.ep); },
        onResume: function (o) { if (hv.ep !== epoch || S.busy) return; setView('buy'); forceFocus = true; enterHeld(o); note('info', '已回到訂單 #' + o.id + ' 的付款。'); }, onNotice: function (text, type) { if (hv.ep === epoch) note(type, text); } });
      historyView.userId = S.user.id;
    } else historyView.refresh();
  }

  /* ---------- 事件 ---------- */
  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-cp],[data-act]'); if (!el) return;
    var cp = el.getAttribute('data-cp'), v = el.getAttribute('data-value'), t = el.getAttribute('data-type'), act = el.getAttribute('data-act');
    if (act === 'bar-main') { confirmHold(); return; }
    if (act === 'goto-panel') { $('panel').scrollIntoView({ block: 'start' }); return; }
    switch (cp) {
      case 'nav': setView(v); break;
      case 'movie': setMovie(+v); break;
      case 'date': setDate(v); break;
      case 'showtime': setShowtime(+v); break;
      case 'qty-inc': changeQty(t, 1); break;
      case 'qty-dec': changeQty(t, -1); break;
      case 'confirm': confirmHold(); break;
      case 'pay-ok': pay(true); break;
      case 'pay-fail': pay(false); break;
      case 'cancel': cancelHold(); break;
      case 'again': backToSelect('已準備好，請重新選位。', 'info'); break;
      case 'to-orders': setView('orders'); break;
      case 'reset': resetAll(); break;
      case 'resume-held': resumeHeld(); break;
      case 'retry-load': retryLoad(); break;
      case 'login': openAuth('login', null); break;
      case 'logout': logout(); break;
      case 'auth-mode': setAuthMode(v); break;
      case 'auth-close': $('dlg-auth').close(); break;
    }
  });
  $('auth-form').addEventListener('submit', submitAuth);
  window.addEventListener('hashchange', function () { var v = location.hash === '#orders' ? 'orders' : 'buy'; if (v !== S.view) setView(v, false); });
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) return;
    if (S.ready) checkIdentity().then(function () { if (S.phase === 'held' && !S.busy) refreshOrder(); });
    if (S.ready) loadShowtimes().catch(function () {});
  });
  // 切回此分頁、或別的分頁登入／登出／換人時（storage 事件），立刻核對身分
  window.addEventListener('focus', function () { if (S.ready) checkIdentity(); });
  window.addEventListener('storage', function (e) {
    if (e.key !== 'cp41.session') return;
    if (manualLogout) {
      // 只通知，不讀取新身分。先前的登出回應不能蓋掉較新的跨頁通知。
      if (signingOut) { epoch++; signingOut = null; }
      renderHeader(); renderSync();
      note('warn', '登入狀態已變更。本頁仍隱藏會員資料，請重新登入或重新載入頁面確認。');
      return;
    }
    signingOut = blockedTag = null;
    if (S.user) adoptIdentity(null, null, true);
    else { epoch++; meInflight = null; renderHeader(); }
    checkIdentity(true).then(function () { syncSeatmap(); }); });

  function resumeHeld() {
    if (S.busy) return;
    var ep = epoch; forceFocus = true;
    resumeFromServer().then(function (ok) { if (ep === epoch && !ok) { forceFocus = false; note('warn', '找不到仍在保留中的訂單（可能剛逾時或已被取消）。'); } });
  }
  function retryLoad() { S.loadError = null; note('info', '重新載入場次中…'); renderCompare(); boot(); }

  /* ---------- 啟動 ---------- */
  var pollStarted = false;
  function boot() {
    if (!seatmap) seatmap = CPSeatMap.create($('seatmap'), { onToggle: toggleSeat, onBlocked: seatBlocked, onData: onSeatData, onSync: onSeatSync, getEpoch: function () { return epoch; } });
    return Promise.all([Api.movies(), Api.cinemas(), loadShowtimes(), loadUser()]).then(function (r) {
      S.movies = r[0].movies; S.cinemas = r[1].cinemas; S.loadError = null;
      var prefs = U.load('prefs', {}) || {}, ds = dates();
      var withShows = S.movies.filter(function (m) { return S.showtimes.some(function (s) { return s.movie_id === m.id; }); });
      S.movieId = (withShows.filter(function (m) { return m.id === prefs.movieId; })[0] || withShows[0] || S.movies[0] || {}).id || null;
      var today = todayId();
      S.dateId = ds.indexOf(prefs.dateId) >= 0 && prefs.dateId >= today ? prefs.dateId : (ds.indexOf(today) >= 0 ? today : (ds.filter(function (d) { return d >= today; })[0] || ds[0] || null));
      var want = S.showtimes.filter(function (s) { return s.id === prefs.showtimeId && s.bookable && U.dateOf(s.starts_at) === S.dateId && s.movie_id === S.movieId; })[0];
      S.showtimeId = want ? want.id : null; ensureShowtime();
      S.ready = true;
      if (blockedTag) warnLogout(); else note('info', '選好日期、場次、票種與座位，即可模擬購票。');
      renderAll();
      return resumeFromServer();
    }).then(function () {
      setView(location.hash === '#orders' ? 'orders' : 'buy', false);
      // 上次送出保留後頁面被關掉：只查詢、不重送（且必須是同一位會員）
      var pend = U.load('pending', null);
      if (pend && S.user && S.phase !== 'held' && Date.now() - pend.at < 120000 && pend.uid === S.user.id) reconcile(pend); else U.drop('pending');
      if (!pollStarted) {
        pollStarted = true;
        setInterval(function () { if (!document.hidden && S.view === 'buy' && S.phase !== 'held') loadShowtimes().catch(function () {}); }, 10000);
        setInterval(function () { if (!document.hidden && S.ready) checkIdentity(); }, 5000); // 沒收到 storage 事件的換人（例如別處登入）最多 5 秒內被發現
      }
    }).catch(function (e) {
      S.loadError = '無法載入場次：' + errText(e) + ' 請確認後端已啟動，再按「重試」。';
      note('error', S.loadError); $('hero-title').textContent = '無法連線'; renderCompare();
    });
  }
  boot();
})();
