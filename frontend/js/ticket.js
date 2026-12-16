/* 電子票（模擬）卡片：window.CPTicket。依賴 CPU。
 * render(order, item, opts)  -> 單張票 HTML 字串
 * renderAll(order, opts)     -> 全部票 HTML（無票時回空字串）
 * opts.compact：省略 QR 大圖（歷史列表用）。QR 為後端回傳的 SVG data URI，無外部資源。
 * 票價為下單當下快照（order.items[].unit_price／price_name），調價不影響。 */
(function () {
  'use strict';
  var U = window.CPU, esc = U.esc;

  function render(order, item, opts) {
    opts = opts || {};
    var t = item.ticket;
    var redeemed = t && t.redeemed_at;
    var state = !t ? '' : (redeemed ? '<span class="badge badge-mute">已核銷 ' + esc(U.fmtStamp(t.redeemed_at)) + '</span>' : '<span class="badge badge-ok">有效，未核銷</span>');
    var qr = t && t.qr && !opts.compact
      ? '<img class="tk-qr' + (redeemed ? ' is-used' : '') + '" src="' + esc(t.qr) + '" width="112" height="112" alt="電子票 QR（模擬），座位 ' + esc(item.label) + '">'
      : '<div class="tk-qr tk-qr-none" aria-hidden="true">' + (t ? 'QR' : '—') + '</div>';
    return '<article class="tk' + (redeemed ? ' is-redeemed' : '') + '" data-cp="ticket" data-seat="' + esc(item.label) + '" data-ticket-id="' + (t ? t.id : '') + '">' +
      qr +
      '<div class="tk-body">' +
      '<h3 class="tk-title">' + esc(order.title) + '</h3>' +
      '<p class="tk-seat">' + esc(order.auditorium) + '　<b>' + esc(item.label) + '</b> 座</p>' +
      '<p>' + esc(order.cinema) + '｜' + U.fmtDateTimeHtml(order.starts_at) + '（台北時間 UTC+8）</p>' +
      '<p>' + esc(U.priceName(item.price_name)) + ' ' + U.fmtTWD(item.unit_price) + '（下單時票價）｜訂單 #' + order.id + '</p>' +
      (t ? '<p class="tk-token">票碼 <span class="mono" data-cp="ticket-token">' + esc(t.token) + '</span></p>' : '<p class="tk-token">尚未出票</p>') +
      '<p class="tk-tags"><span class="sim-badge">模擬，不可入場</span> ' + state + '</p>' +
      '</div></article>';
  }
  function renderAll(order, opts) {
    return order.items.filter(function (it) { return it.ticket; }).map(function (it) { return render(order, it, opts); }).join('');
  }
  window.CPTicket = { render: render, renderAll: renderAll };
})();
