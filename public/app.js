/* ============ Emby 管理面板 · 核心 ============ */
(function () {
  'use strict';

  var state = {
    session: null,
    config: null,
    view: null,
    routeKey: 'overview',
    booted: false
  };
  var views = {};   // 由 views.js 填充
  var pendingControllers = [];
  state.navSeq = 0;

  // 切页时中止仍在进行的请求，避免旧请求把新页面覆盖成错误页
  function abortPendingRequests() {
    pendingControllers.forEach(function (c) { try { c.abort(); } catch (e) {} });
    pendingControllers = [];
  }

  /* ---------------- 工具 ---------------- */
  function esc(value) {
    return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fmtDate(iso, withTime) {
    if (!iso) return '—';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    var pad = function (n) { return n < 10 ? '0' + n : '' + n; };
    var s = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
    if (withTime !== false) s += ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    return s;
  }
  function timeAgo(iso) {
    if (!iso) return '—';
    var ts = new Date(iso).getTime();
    if (isNaN(ts)) return '—';
    var diff = Math.floor((Date.now() - ts) / 1000);
    if (diff < 0) diff = 0;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + ' 天前';
    return fmtDate(iso, false);
  }
  function fmtMinutes(m) {
    m = Number(m || 0);
    if (m <= 0) return '0 分钟';
    if (m >= 60) return (m / 60).toFixed(1) + ' 小时';
    return Math.round(m) + ' 分钟';
  }
  function fmtBytes(b) {
    b = Number(b || 0);
    var u = ['B', 'KB', 'MB', 'GB', 'TB'];
    var i = 0;
    while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
    return (i === 0 ? b : b.toFixed(1)) + ' ' + u[i];
  }
  function num(n) { return Number(n || 0).toLocaleString('zh-CN'); }

  /* ---------------- API ---------------- */
  async function api(method, path, body, options) {
    options = options || {};
    var controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = null;
    if (controller) {
      pendingControllers.push(controller);
      timer = setTimeout(function () {
        try { controller.abort(); } catch (e) { /* ignore */ }
      }, options.timeout || 20000);
    }
    var opts = {
      method: method,
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'emby-panel' }
    };
    if (controller) opts.signal = controller.signal;
    if (body !== undefined && body !== null) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    var res, text;
    try {
      res = await fetch(path, opts);
      text = await res.text();
    } catch (err) {
      if (err && err.name === 'AbortError') throw new Error('请求超时（20 秒）或被取消，请检查 Emby 是否能连通');
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
      if (controller) {
        var idx = pendingControllers.indexOf(controller);
        if (idx >= 0) pendingControllers.splice(idx, 1);
      }
    }
    var data = null;
    if (text) { try { data = JSON.parse(text); } catch (e) { data = { raw: text }; } }
    if (res.status === 401 && !options.publicAuth) {
      state.session = { authed: false, needs_setup: false };
      state.view = null;
      renderAuth('login');
      throw new Error((data && data.error) || '登录已过期，请重新登录');
    }
    if (!res.ok || (data && data.error)) {
      var apiError = new Error((data && data.error) || ('请求失败（HTTP ' + res.status + '）'));
      apiError.status = res.status;
      throw apiError;
    }
    return data;
  }
  function get(p) { return api('GET', p); }
  function post(p, b) { return api('POST', p, b); }
  function put(p, b) { return api('PUT', p, b); }
  function del(p) { return api('DELETE', p); }

  /* ---------------- UI 组件 ---------------- */
  function toast(msg, type, title) {
    var root = document.getElementById('toast-root');
    var el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.innerHTML = (title ? '<b>' + esc(title) + '</b>' : '') + esc(msg);
    root.appendChild(el);
    setTimeout(function () {
      el.style.opacity = '0';
      el.style.transition = 'opacity .3s';
      setTimeout(function () { el.remove(); }, 320);
    }, 3800);
  }

  function modal(opts) {
    var root = document.getElementById('modal-root');
    var mask = document.createElement('div');
    mask.className = 'modal-mask';
    mask.innerHTML =
      '<div class="modal ' + (opts.wide ? 'wide' : '') + '">' +
        '<div class="modal-head"><h2>' + esc(opts.title || '') + '</h2><div class="spacer"></div>' +
        '<button class="btn ghost small" data-close>关闭</button></div>' +
        '<div class="modal-body">' + (opts.body || '') + '</div>' +
        '<div class="modal-foot"' + (opts.footer ? '' : ' style="display:none"') + '>' + (opts.footer || '') + '</div>' +
      '</div>';
    root.appendChild(mask);
    function close(v) {
      mask.remove();
      if (opts.onClose) opts.onClose(v);
    }
    mask.querySelectorAll('[data-close]').forEach(function (btn) {
      btn.onclick = function () { close(null); };
    });
    mask.addEventListener('mousedown', function (e) { if (e.target === mask) close(null); });
    var escHandler = function (e) {
      if (e.key === 'Escape') {
        document.removeEventListener('keydown', escHandler);
        close(null);
      }
    };
    document.addEventListener('keydown', escHandler);
    return { root: mask, modal: mask.querySelector('.modal'), close: close };
  }

  function confirmDialog(title, message, danger) {
    return new Promise(function (resolve) {
      var m = modal({
        title: title,
        body: '<p class="muted" style="margin:0">' + esc(message) + '</p>',
        footer: '<button class="btn" data-no>取消</button>' +
                '<button class="btn ' + (danger === false ? 'primary' : 'danger') + '" data-yes>确定</button>',
        onClose: function (v) { resolve(v === true); }
      });
      m.modal.querySelector('[data-yes]').onclick = function () { m.close(true); };
      m.modal.querySelector('[data-no]').onclick = function () { m.close(false); };
    });
  }

  function copyText(text) {
    return navigator.clipboard && navigator.clipboard.writeText
      ? navigator.clipboard.writeText(text)
      : new Promise(function (resolve, reject) {
          try {
            var ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            ta.remove();
            resolve();
          } catch (e) { reject(e); }
        });
  }

  /* ---------------- 图标 ---------------- */
  var ICONS = {
    overview: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/>',
    users: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    invites: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M13 6v12"/>',
    libraries: '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 12 12 17 22 12"/>',
    sessions: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    devices: '<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
    enforce: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    billing: '<rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/><line x1="6" y1="15" x2="11" y2="15"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 9.5"/>',
    server: '<rect x="2" y="2" width="20" height="8" rx="2"/><rect x="2" y="14" width="20" height="8" rx="2"/><line x1="6" y1="6" x2="6.01" y2="6"/><line x1="6" y1="18" x2="6.01" y2="18"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>'
  };
  function icon(name, size) {
    var p = ICONS[name] || ICONS.overview;
    var s = size || 18;
    return '<svg viewBox="0 0 24 24" width="' + s + '" height="' + s + '" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' + p + '</svg>';
  }

  /* ---------------- 导航 ---------------- */
  var NAV = [
    { key: 'overview', label: '概览', icon: 'overview' },
    { key: 'users', label: '用户管理', icon: 'users' },
    { key: 'billing', label: '计费中心', icon: 'billing' },
    { key: 'lines', label: '线路网关', icon: 'enforce' },
    { key: 'rules', label: '播放器规则', icon: 'shield' },
    { key: 'invites', label: '邀请码', icon: 'invites' },
    { key: 'libraries', label: '媒体库', icon: 'libraries' },
    { key: 'sessions', label: '会话与统计', icon: 'sessions' },
    { key: 'devices', label: '设备', icon: 'devices' },
    { key: 'server', label: '服务器', icon: 'server' },
    { key: 'settings', label: '设置', icon: 'settings' }
  ];

  function brandMarkup() {
    var cfg = state.config || {};
    return '<div class="brand">' +
      '<div class="logo">' + icon('sessions', 18) + '</div>' +
      '<div><div class="name">Emby 管理面板</div><div class="ver">v' + esc((state.session && state.session.version) || '1.0.0') + '</div></div>' +
    '</div>';
  }

  function navMarkup() {
    return NAV.map(function (item) {
      var active = state.routeKey === item.key ? ' active' : '';
      return '<a href="#/' + item.key + '" class="nav-link' + active + '" data-nav="' + item.key + '">' +
        icon(item.icon) + '<span>' + item.label + '</span></a>';
    }).join('');
  }

  function sidebarFoot() {
    var cfg = state.config || {};
    var configured = !!(cfg.emby_configured);
    return '<div class="sidebar-foot">' +
      '<div class="row"><span class="dot ' + (configured ? 'ok' : '') + '"></span>' +
      '<span>' + (configured ? 'Emby 已连接' : 'Emby 未配置') + '</span></div>' +
      '<div class="mono small">' + esc(cfg.emby_url || '—') + '</div>' +
      '<div><a href="#" data-action="logout">退出登录</a></div>' +
    '</div>';
  }

  /* ---------------- 布局 ---------------- */
  function renderLayout(view) {
    var cfg = state.config || {};
    document.getElementById('app').innerHTML =
      '<div class="layout">' +
        '<aside class="sidebar">' + brandMarkup() + '<nav class="nav">' + navMarkup() + '</nav>' + sidebarFoot() + '</aside>' +
        '<main class="main">' +
          '<div class="topbar"><h1>' + esc(view.title || '') + '</h1>' +
          '<div class="sub">' + esc(view.subtitle || (cfg.emby_url ? cfg.emby_url : '')) + '</div></div>' +
          '<div class="content" id="view"></div>' +
        '</main>' +
      '</div>';
  }

  function mount(html) {
    var el = document.getElementById('view');
    if (el) el.innerHTML = html;
  }

  async function diagnoseDialog() {
    var m = modal({ title: 'Emby 连接诊断', body: '<div class="empty">诊断中…</div>', wide: true });
    var body = m.modal.querySelector('.modal-body');
    try {
      var data = await get('/api/diagnose');
      var html = '<p class="muted small" style="margin:0 0 12px">目标：' + esc(data.emby_url || '') + '</p>' +
        '<div class="table-wrap"><table><thead><tr><th>检查项</th><th>结果</th><th>耗时</th><th>详情</th></tr></thead><tbody>';
      (data.steps || []).forEach(function (s) {
        html += '<tr><td>' + esc(s.name) + '</td>' +
          '<td>' + (s.ok ? '<span class="badge ok">通过</span>' : '<span class="badge danger">失败</span>') + '</td>' +
          '<td class="small">' + (s.ms ? s.ms + ' ms' : '—') + '</td>' +
          '<td class="small muted">' + esc(s.error || s.detail || '') + '</td></tr>';
      });
      html += '</tbody></table></div>';
      if (!data.ok) {
        html += '<div class="banner" style="margin-top:14px"><div class="ico">💡</div><div><b>常见原因</b>' +
          '<div class="muted small" style="margin-top:4px">' +
          'TCP 失败：Emby 地址/端口写错、Emby 没运行、防火墙拦截。<br>' +
          '401：API Key 无效或无管理员权限。<br>' +
          '超时：面板主机到不了 Emby（不同网段/网络慢）。<br>' +
          '公开接口失败但鉴权通过：Emby 版本较旧，通常不影响使用。</div></div></div>';
      }
      body.innerHTML = html;
    } catch (err) {
      body.innerHTML = '<div class="banner"><div class="ico">⚠️</div><div>' + esc(err.message) + '</div></div>';
    }
  }

  function showViewError(err) {
    mount('<div class="banner"><div class="ico">⚠️</div><div><b>加载失败</b><div class="muted" style="margin-top:4px">' +
      esc(err && err.message ? err.message : String(err)) + '</div>' +
      '<div style="margin-top:10px"><button class="btn small" data-action="retry">重试</button>' +
      ' <button class="btn small" data-action="diagnose">连接诊断</button>' +
      ' <a class="btn small ghost" href="#/settings">去设置</a></div></div></div>');
  }

  /* ---------------- 登录 / 初始化 ---------------- */
  function renderAuth(mode) {
    state.view = null;
    var isSetup = mode === 'setup';
    var html =
      '<div class="auth-wrap"><div class="auth-card">' +
        '<div class="brand"><div class="logo">' + icon('sessions', 18) + '</div>' +
        '<div><div class="name">Emby 管理面板</div><div class="ver">v' + esc((state.session && state.session.version) || '1.0.0') + '</div></div></div>' +
        '<h2>' + (isSetup ? '初始化面板' : '管理员登录') + '</h2>' +
        '<div class="hint">' + (isSetup ? '首次使用，请先设置面板登录密码（至少 6 位）。Emby 地址和 API Key 设置完成后再填写。' : '请输入面板密码。') + '</div>' +
        '<form id="auth-form">' +
          '<div class="field"><label>' + (isSetup ? '设置密码' : '密码') + '</label>' +
          '<input type="password" id="auth-pw" autocomplete="' + (isSetup ? 'new-password' : 'current-password') + '" placeholder="' + (isSetup ? '至少 6 位' : '面板密码') + '"></div>' +
          (isSetup ? '<div class="field"><label>确认密码</label><input type="password" id="auth-pw2" placeholder="再次输入"></div>' : '') +
          '<div id="auth-error" class="small" style="color:var(--danger);min-height:18px;margin-top:8px"></div>' +
          '<button class="btn primary" type="submit">' + (isSetup ? '设置并进入' : '登录') + '</button>' +
        '</form>' +
        '<div class="auth-foot">' + (isSetup ? '' : '忘记密码？修改 data/config.json 中的 panel_password 字段后重启面板即可重置。') + '</div>' +
        '<div class="auth-foot"><a href="#/account">用户账号中心</a> · <a href="#/renew">兑换续期码</a> · <a href="#/register">邀请码注册</a></div>' +
      '</div></div>';
    document.getElementById('app').innerHTML = html;
    var form = document.getElementById('auth-form');
    var errEl = document.getElementById('auth-error');
    form.onsubmit = async function (e) {
      e.preventDefault();
      errEl.textContent = '';
      var pw = document.getElementById('auth-pw').value;
      var pw2 = isSetup ? document.getElementById('auth-pw2').value : null;
      if (!pw) return (errEl.textContent = '请输入密码');
      if (isSetup && pw !== pw2) return (errEl.textContent = '两次输入的密码不一致');
      if (isSetup && pw.length < 6) return (errEl.textContent = '密码至少 6 位');
      try {
        if (isSetup) await post('/api/setup', { password: pw });
        else await post('/api/login', { password: pw });
        toast(isSetup ? '面板已初始化' : '登录成功', 'ok');
        state.session = await get('/api/session');
        state.config = await get('/api/config');
        location.hash = '#/overview';
        await route();
      } catch (err) {
        errEl.textContent = err.message;
      }
    };
    document.getElementById('auth-pw').focus();
  }

  async function doLogout() {
    try { await post('/api/logout'); } catch (e) { /* ignore */ }
    state.session = { authed: false, needs_setup: false };
    state.config = null;
    state.view = null;
    location.hash = '';
    renderAuth('login');
  }

  /* ---------------- 路由 ---------------- */
  function isRegisterHash() {
    return (location.hash || '').indexOf('#/register') === 0;
  }

  function publicPortalKey() {
    var key = (location.hash.replace(/^#\/?/, '') || '').split('?')[0];
    return key === 'account' || key === 'renew' || key === 'shop' ? key : '';
  }

  async function route() {
    var seq = ++state.navSeq;
    abortPendingRequests();
    var portalKey = publicPortalKey();
    if (portalKey === 'account') return renderAccountPage(seq);
    if (portalKey === 'renew') return renderRenewPage(seq);
    if (portalKey === 'shop' && window.App && window.App.renderShop) return window.App.renderShop();
    if (isRegisterHash()) return renderRegisterPage();
    if (!state.session) {
      try {
        // 会话与配置并行请求：少一次网络往返，首屏能早一帧出内容
        var boot = await Promise.all([
          get('/api/session'),
          api('GET', '/api/config', null, { publicAuth: true }).catch(function () { return null; })
        ]);
        state.session = boot[0];
        if (boot[1]) state.config = boot[1];
      } catch (e) { state.session = state.session || { authed: false, needs_setup: false }; }
      if (seq !== state.navSeq) return;
    }
    if (!state.session || !state.session.authed) {
      if (isRegisterHash()) return renderRegisterPage();
      return renderAuth(state.session && state.session.needs_setup ? 'setup' : 'login');
    }
    if (isRegisterHash()) return renderRegisterPage();
    var key = (location.hash.replace(/^#\/?/, '') || 'overview').split('?')[0];
    if (key === 'login' || key === 'setup') { location.hash = '#/overview'; return; }
    var view = views[key] || views.overview;
    state.view = view;
    state.routeKey = key;
    state.config = state.config || {};
    renderLayout(view);
    try {
      await view.mount(document.getElementById('view'));
    } catch (err) {
      if (seq === state.navSeq) showViewError(err);
    }
  }

  function handleHash() {
    route();
  }

  async function boot() {
    window.addEventListener('hashchange', handleHash);
    if (publicPortalKey()) return route();
    // 会话与配置并行：省掉一次串行往返；未登录时配置请求只是快速 401，不触发跳转
    var first = await Promise.all([
      get('/api/session').catch(function () { return { authed: false, needs_setup: true }; }),
      api('GET', '/api/config', null, { publicAuth: true }).catch(function () { return null; })
    ]);
    state.session = first[0];
    if (first[1]) state.config = first[1];
    if (publicPortalKey()) return route();
    if (isRegisterHash()) return renderRegisterPage();
    if (!state.session.authed) {
      renderAuth(state.session.needs_setup ? 'setup' : 'login');
      return;
    }
    state.config = state.config || {};
    if (!location.hash || location.hash === '#' || location.hash === '#/login' || location.hash === '#/setup') {
      location.hash = '#/overview';
      return;
    }
    await route();
  }

  /* ---------------- 事件委托 ---------------- */
  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-action]');
    if (!el) return;
    var action = el.dataset.action;
    if (action === 'logout') { e.preventDefault(); doLogout(); return; }
    if (action === 'retry') { e.preventDefault(); route(); return; }
    if (action === 'diagnose') { e.preventDefault(); diagnoseDialog(); return; }
    var handler = state.view && state.view.actions && state.view.actions[action];
    if (handler) {
      e.preventDefault();
      try {
        var r = handler(el, el.dataset);
        if (r && typeof r.catch === 'function') r.catch(function (err) { toast(err.message, 'err'); });
      } catch (err) {
        toast(err.message, 'err');
      }
    }
  });

  document.addEventListener('submit', function (e) {
    var form = e.target.closest('form[data-form]');
    if (!form) return;
    e.preventDefault();
    var name = form.dataset.form;
    var handler = state.view && state.view.forms && state.view.forms[name];
    if (!handler) return;
    try {
      var r = handler(new FormData(form), form);
      if (r && typeof r.catch === 'function') r.catch(function (err) { toast(err.message, 'err'); });
    } catch (err) {
      toast(err.message, 'err');
    }
  });

  /* ---------------- 注册页（公开） ---------------- */
  function renderRegisterPage() {
    state.view = null;
    document.getElementById('app').innerHTML =
      '<div class="auth-wrap"><div class="auth-card">' +
        '<div class="brand"><div class="logo">' + icon('sessions', 18) + '</div>' +
        '<div><div class="name">邀请注册</div><div class="ver">Emby 账号自助注册</div></div></div>' +
        '<h2>使用邀请码注册</h2>' +
        '<div class="hint">输入管理员发给你的邀请码，创建自己的 Emby 账号。</div>' +
        '<form id="reg-form">' +
          '<div class="field"><label>邀请码</label><input type="text" id="reg-code" placeholder="EMB-XXXXXXXX" style="text-transform:uppercase"></div>' +
          '<div id="reg-code-tip" class="small" style="min-height:16px"></div>' +
          '<div class="field"><label>用户名</label><input type="text" id="reg-name" placeholder="2-32 个字符"></div>' +
          '<div class="field"><label>密码</label><input type="password" id="reg-pw" placeholder="至少 6 位"></div>' +
          '<div class="field"><label>确认密码</label><input type="password" id="reg-pw2" placeholder="再次输入"></div>' +
          '<div id="reg-error" class="small" style="color:var(--danger);min-height:18px;margin-top:8px"></div>' +
          '<button class="btn primary" type="submit">创建账号</button>' +
        '</form>' +
        '<div class="auth-foot"><a href="#/account">用户账号中心</a> · <a href="#/renew">兑换续期码</a> · <a href="#/overview">管理员登录 / 进入面板</a></div>' +
      '</div></div>';
    var tip = document.getElementById('reg-code-tip');
    var codeEl = document.getElementById('reg-code');
    var checkTimer = null;
    codeEl.addEventListener('input', function () {
      codeEl.value = codeEl.value.toUpperCase().replace(/\s/g, '');
      clearTimeout(checkTimer);
      tip.textContent = '';
      if (codeEl.value.length < 6) return;
      checkTimer = setTimeout(async function () {
        try {
          var r = await get('/api/register/check?code=' + encodeURIComponent(codeEl.value));
          tip.style.color = r.valid ? 'var(--ok)' : 'var(--danger)';
          if (r.valid) {
            var guide = [];
            if (r.welcome_message) guide.push(r.welcome_message);
            if (r.server_address) guide.push('服务器：' + r.server_address);
            if ((r.client_links || []).length) guide.push('客户端：' + r.client_links.join('、'));
            tip.innerHTML = '<b>邀请码有效，剩余 ' + esc(r.remaining) + ' 次使用</b>' + (guide.length ? '<div class="hint" style="margin-top:6px">' + guide.map(esc).join('<br>') + '</div>' : '');
          } else { tip.textContent = r.message; }
        } catch (e) { /* ignore */ }
      }, 260);
    });
    var form = document.getElementById('reg-form');
    var errEl = document.getElementById('reg-error');
    form.onsubmit = async function (e) {
      e.preventDefault();
      errEl.textContent = '';
      var code = codeEl.value.trim().toUpperCase();
      var name = document.getElementById('reg-name').value.trim();
      var pw = document.getElementById('reg-pw').value;
      var pw2 = document.getElementById('reg-pw2').value;
      if (!code) return (errEl.textContent = '请输入邀请码');
      if (!name) return (errEl.textContent = '请输入用户名');
      if (pw.length < 6) return (errEl.textContent = '密码至少 6 位');
      if (pw !== pw2) return (errEl.textContent = '两次输入的密码不一致');
      try {
        var registered = await post('/api/register', { code: code, name: name, password: pw });
         var guide = [];
         if (registered.welcome_message) guide.push(esc(registered.welcome_message));
        if (registered.server_address) guide.push('<b>服务器地址：</b>' + esc(registered.server_address));
        if ((registered.client_links || []).length) guide.push('<b>客户端链接：</b><br>' + registered.client_links.map(function (x) { return '<a href="' + esc(x) + '" target="_blank" rel="noopener">' + esc(x) + '</a>'; }).join('<br>'));
        document.getElementById('app').innerHTML =
          '<div class="auth-wrap"><div class="auth-card center">' +
            '<div style="font-size:40px;margin-bottom:10px">🎉</div>' +
            '<h2>注册成功</h2>' +
            '<div class="hint" style="margin-bottom:14px">账号 <b>' + esc(name) + '</b> 已创建，现在可以用它登录 Emby 客户端了。</div>' +
            '<div class="banner info" style="text-align:left">' + (guide.length ? guide.join('<br><br>') : '请打开 Emby 客户端，服务器地址填管理员提供的地址，用刚才的用户名和密码登录。') + '</div>' +
            '<div style="margin-top:16px"><a class="btn" href="#/register">再注册一个</a> <a class="btn primary" href="#/overview">进入面板</a></div>' +
          '</div></div>';
      } catch (err) {
        errEl.textContent = err.message;
      }
    };
    var prefill = /[?&]code=([^&]+)/.exec(location.hash || '');
    if (prefill) {
      codeEl.value = decodeURIComponent(prefill[1]).toUpperCase();
      try { codeEl.dispatchEvent(new Event('input')); } catch (e) { /* ignore */ }
      document.getElementById('reg-name').focus();
    } else {
      codeEl.focus();
    }
  }

  /* ---------------- 用户自助（公开入口，独立账号 Cookie） ---------------- */
  function accountApi(method, path, body) {
    return api(method, path, body, { publicAuth: true });
  }

  function portalFrame(title, description, body, wide) {
    state.view = null;
    document.getElementById('app').innerHTML =
      '<div class="auth-wrap"><div class="auth-card"' + (wide ? ' style="width:min(760px,100%)"' : '') + '>' +
        '<div class="brand"><div class="logo">' + icon('users', 18) + '</div>' +
        '<div><div class="name">Emby 账号中心</div><div class="ver">用户自助服务</div></div></div>' +
        '<h2>' + esc(title) + '</h2><div class="hint">' + esc(description) + '</div>' + body +
        '<div class="auth-foot"><a href="#/account">账号中心</a> · <a href="#/renew">兑换续期码</a> · ' +
          '<a href="#/register">邀请码注册</a> · <a href="#/overview">管理员入口</a></div>' +
      '</div></div>';
  }

  function portalCurrent(seq, key) {
    return seq === state.navSeq && publicPortalKey() === key;
  }

  function accountName(data) {
    var u = data && data.user;
    return typeof u === 'string' ? u : ((u && (u.name || u.username || u.Name)) || '我的账号');
  }

  function accountExpiry(value) {
    if (!value || value === '0') return '无到期限制';
    var numeric = Number(value);
    var d = new Date(isNaN(numeric) ? value : (numeric < 100000000000 ? numeric * 1000 : numeric));
    return isNaN(d.getTime()) ? '未提供有效到期时间' : fmtDate(d.toISOString());
  }

  function renderAccountLogin(seq, message) {
    portalFrame('登录我的 Emby 账号', '使用 Emby 用户名和密码登录，无需面板管理员密码。',
      '<form id="account-login-form" autocomplete="on">' +
        '<div class="field"><label for="account-username">Emby 用户名</label><input type="text" id="account-username" autocomplete="username" required></div>' +
        '<div class="field"><label for="account-password">Emby 密码</label><input type="password" id="account-password" autocomplete="current-password" required></div>' +
        '<div id="account-login-error" class="small" role="alert" style="color:var(--danger);min-height:18px;margin-top:8px">' + esc(message || '') + '</div>' +
        '<button class="btn primary" type="submit">登录账号</button>' +
      '</form>');
    var form = document.getElementById('account-login-form');
    var userInput = document.getElementById('account-username');
    var passwordInput = document.getElementById('account-password');
    var error = document.getElementById('account-login-error');
    var submit = form.querySelector('[type=submit]');
    form.onsubmit = async function (e) {
      e.preventDefault();
      if (submit.disabled) return;
      error.textContent = '';
      var username = userInput.value.trim();
      if (!username || !passwordInput.value) { error.textContent = '请输入 Emby 用户名和密码'; return; }
      submit.disabled = true;
      submit.textContent = '正在登录…';
      try {
        var data = await accountApi('POST', '/api/account/login', { username: username, password: passwordInput.value });
        if (portalCurrent(seq, 'account')) renderAccountDetails(data || {}, seq);
      } catch (err) {
        if (portalCurrent(seq, 'account')) error.textContent = err.message;
      } finally {
        passwordInput.value = '';
        submit.disabled = false;
        submit.textContent = '登录账号';
      }
    };
    userInput.focus();
  }

  async function renderAccountPage(seq) {
    portalFrame('我的账号', '正在读取账号状态…', '<div class="empty">加载中…</div>');
    try {
      var data = await accountApi('GET', '/api/account');
      if (portalCurrent(seq, 'account')) renderAccountDetails(data || {}, seq);
    } catch (err) {
      if (portalCurrent(seq, 'account')) renderAccountLogin(seq, err.status === 401 ? '' : ('无法读取账号：' + err.message));
    }
  }

  function renderAccountDetails(data, seq) {
    var name = accountName(data);
    var quota = Math.max(0, Number(data.quota_minutes) || 0);
    var used = Math.max(0, Number(data.quota_used) || 0);
    var notice = data.notice;
    if (notice && typeof notice === 'object') notice = notice.text || notice.message || '';
    portalFrame('你好，' + name, '查看账号有效期、今日观看配额及管理员通知。',
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));margin-bottom:16px">' +
        '<div class="card"><div class="small muted">账号到期时间</div><b>' + esc(accountExpiry(data.expire_at)) + '</b></div>' +
        '<div class="card"><div class="small muted">今日观看 / 每日配额</div><b>' + esc(fmtMinutes(used)) + ' / ' + esc(quota ? fmtMinutes(quota) : '不限') + '</b>' +
          (quota ? '<div class="small muted">剩余 ' + esc(fmtMinutes(Math.max(0, quota - used))) + '</div>' : '') + '</div>' +
      '</div>' +
      '<div class="banner info" style="margin-bottom:18px"><div><b>管理员通知</b><div style="white-space:pre-wrap;overflow-wrap:anywhere">' + esc(notice || '暂无通知') + '</div></div></div>' +
      '<div class="row" style="margin-bottom:18px"><a class="btn primary" style="width:auto;margin:0" href="#/shop">续费 / 购买套餐</a>' +
        '<a class="btn" style="width:auto;margin:0" href="#/renew">兑换续期码</a>' +
        '<button class="btn" style="width:auto;margin:0" id="account-refresh" type="button">刷新状态</button>' +
        '<button class="btn ghost" style="width:auto;margin:0" id="account-logout" type="button">退出账号</button></div>' +
      '<h3>修改本人 Emby 密码</h3><p class="small muted">请输入当前密码。新密码至少 6 位；本页不保存密码，提交后会清空输入。</p>' +
      '<form id="account-password-form">' +
        '<div class="field"><label for="account-old-password">当前密码</label><input type="password" id="account-old-password" autocomplete="current-password" required></div>' +
        '<div class="field"><label for="account-new-password">新密码（至少 6 位）</label><input type="password" id="account-new-password" autocomplete="new-password" minlength="6" required></div>' +
        '<div class="field"><label for="account-confirm-password">确认新密码</label><input type="password" id="account-confirm-password" autocomplete="new-password" minlength="6" required></div>' +
        '<div class="small" id="account-password-message" role="status" style="min-height:18px;margin-top:8px"></div>' +
        '<button class="btn primary" type="submit">保存新密码</button>' +
      '</form>', true);
    document.getElementById('account-refresh').onclick = function () { route(); };
    var logout = document.getElementById('account-logout');
    logout.onclick = async function () {
      if (logout.disabled) return;
      logout.disabled = true;
      try {
        await accountApi('POST', '/api/account/logout');
        if (portalCurrent(seq, 'account')) renderAccountLogin(seq);
      } catch (err) {
        if (portalCurrent(seq, 'account')) toast(err.message, 'err');
      } finally { logout.disabled = false; }
    };
    var form = document.getElementById('account-password-form');
    var oldInput = document.getElementById('account-old-password');
    var newInput = document.getElementById('account-new-password');
    var confirmInput = document.getElementById('account-confirm-password');
    var message = document.getElementById('account-password-message');
    var save = form.querySelector('[type=submit]');
    form.onsubmit = async function (e) {
      e.preventDefault();
      if (save.disabled) return;
      message.style.color = 'var(--danger)';
      message.textContent = '';
      if (!oldInput.value) { message.textContent = '请输入当前密码'; return; }
      if (newInput.value.length < 6) { message.textContent = '新密码至少 6 位'; return; }
      if (newInput.value !== confirmInput.value) { message.textContent = '两次输入的新密码不一致'; return; }
      save.disabled = true;
      save.textContent = '正在修改…';
      try {
        await accountApi('POST', '/api/account/password', { old_password: oldInput.value, new_password: newInput.value });
        if (portalCurrent(seq, 'account')) {
          message.style.color = 'var(--ok)';
          message.textContent = '密码修改成功。请在 Emby 客户端使用新密码登录。';
        }
      } catch (err) {
        if (portalCurrent(seq, 'account')) {
          message.textContent = err.status === 401 ? '账号验证失败或登录已过期，请刷新状态后重新登录。' : err.message;
        }
      } finally {
        oldInput.value = '';
        newInput.value = '';
        confirmInput.value = '';
        save.disabled = false;
        save.textContent = '保存新密码';
      }
    };
  }

  /* ---------------- 续期码兑换（公开） ---------------- */
  function renderRenewPage(seq) {
    portalFrame('兑换账号续期码', '输入 Emby 用户名和管理员提供的续期码。续期码请妥善保管，勿公开分享。',
      '<form id="renew-form">' +
        '<div class="field"><label for="renew-code">续期码</label><input type="text" id="renew-code" autocomplete="off" spellcheck="false" required style="text-transform:uppercase"></div>' +
        '<div id="renew-code-tip" class="small" role="status" style="min-height:18px;white-space:pre-wrap;overflow-wrap:anywhere"></div>' +
        '<div class="field"><label for="renew-username">Emby 用户名</label><input type="text" id="renew-username" autocomplete="username" required></div>' +
        '<div id="renew-error" class="small" role="alert" style="color:var(--danger);min-height:18px;margin-top:8px"></div>' +
        '<button class="btn primary" type="submit">确认兑换续期</button>' +
      '</form>');
    var codeInput = document.getElementById('renew-code');
    var nameInput = document.getElementById('renew-username');
    var tip = document.getElementById('renew-code-tip');
    var error = document.getElementById('renew-error');
    var form = document.getElementById('renew-form');
    var submit = form.querySelector('[type=submit]');
    var checkTimer = null;
    var checkSeq = 0;
    async function checkCode() {
      if (!portalCurrent(seq, 'renew')) return null;
      var code = codeInput.value.trim().toUpperCase().replace(/\s/g, '');
      var ticket = ++checkSeq;
      if (!code) return null;
      tip.style.color = 'var(--muted)';
      tip.textContent = '正在校验续期码…';
      try {
        var result = await accountApi('GET', '/api/renewals/check?code=' + encodeURIComponent(code));
        if (!portalCurrent(seq, 'renew') || ticket !== checkSeq || code !== codeInput.value.trim().toUpperCase().replace(/\s/g, '')) return null;
        tip.style.color = result.valid ? 'var(--ok)' : 'var(--danger)';
        tip.textContent = result.valid ? ('续期码有效，可续期 ' + (Number(result.days) || 0) + ' 天' + (result.username ? '；绑定账号：' + String(result.username) : '')) : (result.message || '续期码无效');
        if (result.valid && result.username) {
          nameInput.value = result.username;
          nameInput.readOnly = true;
        } else { nameInput.readOnly = false; }
        return result;
      } catch (err) {
        if (portalCurrent(seq, 'renew') && ticket === checkSeq) {
          tip.style.color = 'var(--danger)';
          tip.textContent = '校验失败：' + err.message;
        }
        return null;
      }
    }
    codeInput.addEventListener('input', function () {
      codeInput.value = codeInput.value.toUpperCase().replace(/\s/g, '');
      clearTimeout(checkTimer);
      checkSeq++;
      tip.textContent = '';
      error.textContent = '';
      nameInput.readOnly = false;
      if (codeInput.value) checkTimer = setTimeout(checkCode, 300);
    });
    form.onsubmit = async function (e) {
      e.preventDefault();
      if (submit.disabled) return;
      error.textContent = '';
      if (!codeInput.value.trim()) { error.textContent = '请输入续期码'; return; }
      if (!nameInput.value.trim()) { error.textContent = '请输入 Emby 用户名'; return; }
      clearTimeout(checkTimer);
      submit.disabled = true;
      submit.textContent = '正在校验并兑换…';
      try {
        var checked = await checkCode();
        if (!portalCurrent(seq, 'renew')) return;
        if (!checked || !checked.valid) { error.textContent = checked && checked.message ? checked.message : '请确认续期码有效后重试'; return; }
        var username = nameInput.value.trim();
        var code = codeInput.value.trim().toUpperCase().replace(/\s/g, '');
        codeInput.disabled = true;
        nameInput.disabled = true;
        var result = await accountApi('POST', '/api/renewals/redeem', { code: code, username: username });
        if (!portalCurrent(seq, 'renew')) return;
        portalFrame('续期兑换成功', '账号续期已提交成功。',
          '<div class="banner info"><div><b>' + esc(username) + '</b><div>' + esc((result && result.message) || '已成功兑换续期码，可前往账号中心查看有效期。') + '</div>' +
            (result && result.expire_at ? '<div>新的到期时间：' + esc(accountExpiry(result.expire_at)) + '</div>' : '') + '</div></div>' +
          '<div style="margin-top:16px"><a class="btn primary" href="#/account">查看我的账号</a></div>');
      } catch (err) {
        if (portalCurrent(seq, 'renew')) error.textContent = err.message;
      } finally {
        codeInput.disabled = false;
        nameInput.disabled = false;
        submit.disabled = false;
        submit.textContent = '确认兑换续期';
      }
    };
    var prefill = /[?&]code=([^&]*)/.exec(location.hash || '');
    if (prefill) {
      try { codeInput.value = decodeURIComponent(prefill[1].replace(/\+/g, ' ')).toUpperCase().replace(/\s/g, ''); }
      catch (err) { error.textContent = '链接中的续期码格式无效，请手动输入'; }
      if (codeInput.value) checkCode();
      nameInput.focus();
    } else { codeInput.focus(); }
  }

  /* ---------------- 导出 ---------------- */
  window.App = {
    state: state,
    views: views,
    api: api, get: get, post: post, put: put, del: del,
    esc: esc, fmtDate: fmtDate, timeAgo: timeAgo, fmtMinutes: fmtMinutes, fmtBytes: fmtBytes, num: num,
    toast: toast, modal: modal, confirm: confirmDialog, copy: copyText, icon: icon,
    renderAuth: renderAuth, renderLayout: renderLayout, renderRegisterPage: renderRegisterPage,
    mount: mount, route: route, boot: boot, showError: showViewError, diagnose: diagnoseDialog,
    refreshConfig: async function () {
      state.config = await get('/api/config');
      return state.config;
    }
  };
})();
