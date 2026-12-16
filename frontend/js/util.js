/* 共用工具：window.CPU。classic script，無外部相依。 */
(function () {
  'use strict';
  var WEEK = ['日', '一', '二', '三', '四', '五', '六'];
  var PRICE_NAME = { adult: '全票', student: '學生票', senior: '敬老票' };
  var PRICE_NOTE = { adult: '一般', student: '憑學生證', senior: '65 歲以上' };
  var STATUS = { held: '保留中', paid: '已付款', failed: '付款失敗', cancelled: '已取消', expired: '已逾時' };
  var STATUS_TONE = { held: 'warn', paid: 'ok', failed: 'bad', cancelled: 'mute', expired: 'bad' };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; });
  }
  function fmtTWD(n) { return 'NT$' + Number(n).toLocaleString('en-US'); }
  // 後端時間一律 +08:00（台北時間），以字串切片取日期與時間，避免瀏覽器時區影響。
  function dateOf(iso) { return String(iso).slice(0, 10); }
  function timeOf(iso) { return String(iso).slice(11, 16); }
  function dateLabel(day) { var p = day.split('-'); return +p[1] + '/' + +p[2]; }
  function weekOf(day) { var p = day.split('-'); return WEEK[new Date(Date.UTC(+p[0], +p[1] - 1, +p[2])).getUTCDay()]; }
  function fmtDateTime(iso) { return dateLabel(dateOf(iso)) + '（週' + weekOf(dateOf(iso)) + '）' + timeOf(iso); }
  // 帶 nowrap 的 HTML 版：日期與時間各成不可斷行單位，避免「19:30」在數字中間被折行。
  function fmtDateTimeHtml(iso) { return '<span class="nb">' + esc(dateLabel(dateOf(iso)) + '（週' + weekOf(dateOf(iso)) + '）') + '</span> <span class="nb">' + esc(timeOf(iso)) + '</span>'; }
  // 容錯的時間解析：後端 iso 可能帶 6 位小數秒（如 12:28:46.123456+08:00），部分瀏覽器（Safari 舊版）的 Date.parse 會回 NaN，
  // 所以先自己拆欄位；無時區視為台北 +08:00。無法解析回 NaN。
  function parseTime(iso) {
    var s = String(iso == null ? '' : iso).trim();
    var m = /^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.(\d+))?\s*(Z|[+-]\d\d(?::?\d\d)?)?$/.exec(s);
    if (!m) { var t = Date.parse(s); return isNaN(t) ? NaN : t; }
    var ms = m[7] ? Math.round(parseFloat('0.' + m[7]) * 1000) : 0, off = 8 * 60;
    if (m[8]) {
      if (m[8] === 'Z') off = 0;
      else { var sign = m[8].charAt(0) === '-' ? -1 : 1, hh = +m[8].slice(1, 3), mm = +(m[8].replace(':', '').slice(3, 5) || 0); off = sign * (hh * 60 + mm); }
    }
    return Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0), ms) - off * 60000;
  }
  function fmtStamp(iso) { return iso ? dateOf(iso) + ' ' + String(iso).slice(11, 19) : ''; }
  function fmtCountdown(sec) { sec = Math.max(0, Math.ceil(sec)); return Math.floor(sec / 60) + ':' + ('0' + (sec % 60)).slice(-2); }
  function priceName(n) { return PRICE_NAME[n] || n; }
  function seatCmp(a, b) { var ra = a.charAt(0), rb = b.charAt(0); return ra === rb ? (+a.slice(1)) - (+b.slice(1)) : (ra < rb ? -1 : 1); }
  function uid() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 8); }
  // 本機持久化（失敗不拋錯，例如私密模式）
  function load(key, fallback) { try { var v = localStorage.getItem('cp41.' + key); return v == null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
  function save(key, val) { try { localStorage.setItem('cp41.' + key, JSON.stringify(val)); return true; } catch (e) { return false; } }
  // 同一瀏覽器的各分頁共用 cookie 會話：登入、登出、換人時寫入此標記，其他分頁的 storage 事件會立刻重新核對身分。
  function signalSession() { save('session', { at: Date.now(), n: Math.random().toString(36).slice(2, 8) }); }
  // 換人或登出時清掉所有與會員身分綁定的本機資料（歷史快取、電子票票碼、待處理保留）。
  function dropIdentityData() {
    try { Object.keys(localStorage).forEach(function (k) { if (k.indexOf('cp41.history.') === 0 || k.indexOf('cp41.order.') === 0 || k === 'cp41.pending') localStorage.removeItem(k); }); } catch (e) { /* ignore */ }
  }
  function drop(key) { try { localStorage.removeItem('cp41.' + key); } catch (e) { /* ignore */ } }

  // Show the mobile checkout bar only below the schedule, leaving all dates reachable.
  var desk = document.querySelector('.desk');
  if (desk && window.IntersectionObserver) {
    new IntersectionObserver(function (entries) {
      var entry = entries[entries.length - 1];
      document.documentElement.classList.toggle('below-schedule', entry.boundingClientRect.bottom <= 0);
    }).observe(desk);
    document.documentElement.classList.add('monitor-schedule');
  }
  window.CPU = { esc: esc, fmtTWD: fmtTWD, dateOf: dateOf, timeOf: timeOf, dateLabel: dateLabel, weekOf: weekOf, fmtDateTime: fmtDateTime, fmtDateTimeHtml: fmtDateTimeHtml, fmtStamp: fmtStamp, parseTime: parseTime, signalSession: signalSession, dropIdentityData: dropIdentityData,
    fmtCountdown: fmtCountdown, priceName: priceName, PRICE_NAME: PRICE_NAME, PRICE_NOTE: PRICE_NOTE, STATUS: STATUS, STATUS_TONE: STATUS_TONE,
    seatCmp: seatCmp, uid: uid, load: load, save: save, drop: drop };
})();
