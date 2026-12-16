/* 後端 API 封裝：window.CPApi。同源 cookie（HttpOnly），不碰權杖。所有方法回 Promise，失敗拋 ApiError。
 * ApiError：{ status, code, message, network }；status 0 表示網路中斷或逾時（結果未知）。
 * serverNow()：以最近一次回應的 server_time 校正的伺服器時間（毫秒）。 */
(function () {
  'use strict';
  var offset = 0, synced = false; // 伺服器時間 - 本機時間（ms）

  function ApiError(status, code, message) { this.name = 'ApiError'; this.status = status; this.code = code; this.message = message; this.network = status === 0; }
  ApiError.prototype = Object.create(Error.prototype);

  function sync(data) {
    if (data && data.server_time) {
      var t = window.CPU && window.CPU.parseTime ? window.CPU.parseTime(data.server_time) : Date.parse(data.server_time);
      if (!isNaN(t)) { offset = t - Date.now(); synced = true; }
    }
  }
  function serverNow() { return Date.now() + offset; }

  function request(method, path, body, opts) {
    opts = opts || {};
    var ctl = new AbortController(), timer = setTimeout(function () { ctl.abort(); }, opts.timeout || 15000);
    if (opts.signal) opts.signal.addEventListener('abort', function () { ctl.abort(); });
    var init = { method: method, credentials: 'same-origin', cache: 'no-store', signal: ctl.signal, headers: {} };
    if (method !== 'GET') { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body || {}); }
    return fetch('/api' + path, init).then(function (res) {
      return res.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = null; }
        if (!res.ok) {
          var er = (data && data.error) || {};
          throw new ApiError(res.status, er.code || ('http_' + res.status), er.message || ('請求失敗（' + res.status + '）'));
        }
        if (!data || typeof data !== 'object') throw new ApiError(0, 'invalid_response', '未能確認結果，請先查詢目前狀態');
        sync(data);
        return data;
      });
    }, function (err) {
      if (err && err.name === 'AbortError' && opts.signal && opts.signal.aborted) throw new ApiError(0, 'aborted', '已取消');
      throw new ApiError(0, 'network', '無法連線到本機伺服器，請確認服務是否運作');
    }).then(function (v) { clearTimeout(timer); return v; }, function (e) { clearTimeout(timer); throw e instanceof ApiError ? e : new ApiError(0, 'network', '回應中斷，操作結果尚未確認'); });
  }
  function qs(o) {
    var p = [];
    Object.keys(o || {}).forEach(function (k) { if (o[k] !== undefined && o[k] !== null && o[k] !== '') p.push(encodeURIComponent(k) + '=' + encodeURIComponent(o[k])); });
    return p.length ? '?' + p.join('&') : '';
  }
  var get = function (p, o) { return request('GET', p, null, o); };
  var post = function (p, b, o) { return request('POST', p, b || {}, o); };

  window.CPApi = {
    ApiError: ApiError, request: request, serverNow: serverNow, isSynced: function () { return synced; },
    // 會員
    me: function () { return get('/auth/me'); },
    login: function (u, p) { return post('/auth/login', { username: u, password: p }); },
    register: function (u, p) { return post('/auth/register', { username: u, password: p }); },
    logout: function (tag) {
      // Only the session on the initiating page can be signed out.
      if (!tag || typeof tag !== 'string') return Promise.reject(new ApiError(400, 'session_tag_required', '請先確認登入狀態'));
      return post('/auth/logout', { session_tag: tag });
    },
    // 目錄
    cinemas: function () { return get('/cinemas'); },
    movies: function () { return get('/movies'); },
    showtimes: function (f, o) { return get('/showtimes' + qs(f), o); },
    seats: function (id, o) { return get('/showtimes/' + id + '/seats', o); },
    // 訂單
    createOrder: function (showtimeId, items, o) { return post('/orders', { showtime_id: showtimeId, items: items }, o); },
    order: function (id, o) { return get('/orders/' + id, o); },
    orders: function (o) { return get('/orders', o); },
    pay: function (id, success) { return post('/orders/' + id + '/pay', { success: !!success }); },
    cancel: function (id) { return post('/orders/' + id + '/cancel'); },
    // 管理員
    redeem: function (token) { return post('/tickets/redeem', { token: token }); },
    adminStats: function () { return get('/admin/stats'); },
    adminRecords: function (table, limit, offset) { return get('/admin/records/' + table + qs({ limit: limit, offset: offset })); },
    adminList: function (table, limit, offset) { return get('/admin/' + table + qs({ limit: limit, offset: offset })); },
    adminGet: function (table, id) { return get('/admin/' + table + '/' + id); },
    adminCreate: function (table, body) { return post('/admin/' + table, body); },
    adminPatch: function (table, id, body) { return request('PATCH', '/admin/' + table + '/' + id, body); },
    adminDelete: function (table, id) { return request('DELETE', '/admin/' + table + '/' + id, {}); },
    adminImport: function () { return post('/admin/import', {}); },
    adminReset: function (confirm) { return post('/admin/reset', { confirm: confirm }); }
  };
})();
