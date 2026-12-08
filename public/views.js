/* ============ Emby 管理面板 · 页面视图 ============ */
(function () {
  'use strict';

  var A = window.App;
  var views = A.views;

  /* ---------------- 小工具 ---------------- */
  function table(cols, rows, empty) {
    if (!rows || !rows.length) {
      return '<div class="empty"><div class="big">📭</div>' + A.esc(empty || '暂无数据') + '</div>';
    }
    return '<div class="table-wrap"><table><thead><tr>' +
      cols.map(function (c) { return '<th>' + c + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>';
  }

  function loading() {
    return '<div class="card"><div class="empty">加载中…</div></div>';
  }

  function tsFmt(ts) {
    if (!ts) return '—';
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '—';
    return A.fmtDate(d.toISOString());
  }

  function dateInputValue(ts) {
    if (!ts) return '';
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '';
    var pad = function (n) { return n < 10 ? '0' + n : '' + n; };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  }

  function inputToTs(value) {
    if (!value) return 0;
    var d = new Date(value + 'T23:59:59');
    if (isNaN(d.getTime())) return 0;
    return Math.floor(d.getTime() / 1000);
  }

  function errorBanner(err) {
    return '<div class="banner"><div class="ico">⚠️</div><div><b>操作失败</b><div class="muted" style="margin-top:4px">' +
      A.esc(err && err.message ? err.message : String(err)) + '</div></div></div>';
  }

  function unconfiguredBanner() {
    return '<div class="banner"><div class="ico">⚙️</div><div><b>还没连接 Emby 服务器</b>' +
      '<div class="muted" style="margin-top:4px">请到「设置」页填写 Emby 服务器地址和 API Key（Emby 后台 → 高级 → API 密钥，新建一个）。</div>' +
      '<div style="margin-top:10px"><a class="btn primary small" href="#/settings">去设置</a></div></div></div>';
  }

  function badge(text, kind) {
    return '<span class="badge ' + (kind || 'muted') + '">' + A.esc(text) + '</span>';
  }

  function progressBar(pct) {
    var p = Math.max(0, Math.min(100, Number(pct) || 0));
    return '<div class="progress" title="' + p.toFixed(0) + '%"><i style="width:' + p + '%"></i></div>';
  }

  /* ================= 概览 ================= */
  views.overview = {
    title: '概览',
    subtitle: '',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var d = await A.get('/api/overview');
      var errKeys = Object.keys(d.errors || {});
      var errBanner = '';
      if (errKeys.length) {
        errBanner = '<div class="banner"><div class="ico">⚠️</div><div><b>部分数据加载失败</b>' +
          '<div class="muted small" style="margin-top:4px">' +
          A.esc(errKeys.map(function (k) { return d.errors[k]; }).join('；')) + '</div>' +
          '<div style="margin-top:8px"><button class="btn small" data-action="diagnose">连接诊断</button></div></div></div>';
      }
      var c = d.counts || {};
      var media = (c.movies || 0) + (c.series || 0) + (c.episodes || 0);
      var sessionRows = (d.sessions || []).map(function (s) {
        return '<tr>' +
          '<td><b>' + A.esc(s.user) + '</b></td>' +
          '<td>' + A.esc(s.series ? s.series + ' · ' + s.item : s.item) + '</td>' +
          '<td style="min-width:140px">' + progressBar(s.progress) + '<div class="small muted" style="margin-top:3px">' + (s.progress || 0) + '%</div></td>' +
          '<td>' + A.esc(s.client) + '<div class="small muted">' + A.esc(s.device) + '</div></td>' +
          '<td class="actions"><button class="btn small danger" data-action="session.stop" data-id="' + A.esc(s.id) + '">停止</button></td>' +
        '</tr>';
      });
      var activityRows = (d.activity || []).map(function (a) {
        return '<tr><td class="nowrap small muted">' + A.timeAgo(a.time) + '</td>' +
          '<td>' + A.esc(a.name) + (a.user ? '<div class="small muted">' + A.esc(a.user) + '</div>' : '') + '</td></tr>';
      });
      var userRows = (d.stats.per_user || []).slice(0, 6).map(function (u) {
        return '<tr><td>' + A.esc(u.user) + '</td><td>' + u.plays + ' 次</td><td>' + A.fmtMinutes(u.minutes) + '</td></tr>';
      });
      el.innerHTML = errBanner +
        '<div class="banner info"><div class="ico">🖥️</div><div><b>' + A.esc(d.server.name || 'Emby') + '</b>' +
          '<div class="muted small">版本 ' + A.esc(d.server.version || '—') + ' · ' + A.esc(d.server.os || '') + ' · 媒体库 ' + d.libraries + ' 个</div></div></div>' +
        '<div class="grid stats">' +
          '<div class="card stat"><div class="label">用户</div><div class="value">' + A.num(d.users) + '</div><div class="foot">已注册账号</div></div>' +
          '<div class="card stat"><div class="label">媒体总数</div><div class="value">' + A.num(media) + '</div><div class="foot">电影 ' + A.num(c.movies) + ' · 剧集 ' + A.num(c.episodes) + '</div></div>' +
          '<div class="card stat"><div class="label">正在播放</div><div class="value">' + A.num(d.active_sessions) + '</div><div class="foot">活跃会话</div></div>' +
          '<div class="card stat"><div class="label">7 天播放</div><div class="value">' + A.num(d.stats.total_plays) + '</div><div class="foot">共 ' + A.fmtMinutes(d.stats.total_minutes) + '</div></div>' +
        '</div>' +
        '<div class="card">' +
          '<div class="card-head"><div><h3>正在播放</h3><p class="hint">实时会话，可直接停止播放</p></div></div>' +
          table(['用户', '内容', '进度', '客户端', ''], sessionRows, '当前没有正在播放的会话') +
        '</div>' +
        '<div class="grid cols-2">' +
          '<div class="card"><div class="card-head"><div><h3>最近活动</h3><p class="hint">Emby 活动日志</p></div></div>' +
            table(['时间', '事件'], activityRows, '暂无活动') + '</div>' +
          '<div class="card"><div class="card-head"><div><h3>观看排行</h3><p class="hint">近 7 天（面板统计）</p></div></div>' +
            table(['用户', '次数', '时长'], userRows, '暂无观看记录') + '</div>' +
        '</div>';
    },
    actions: {
      'session.stop': async function (el) {
        await A.post('/api/sessions/' + encodeURIComponent(el.dataset.id) + '/stop');
        A.toast('已停止该会话', 'ok');
        A.route();
      }
    }
  };

  /* ================= 用户管理 ================= */
  var lastLibraries = [];

  function policyChips(p) {
    var chips = [];
    if (p.IsDisabled) chips.push(badge('已禁用', 'danger'));
    if (p.IsHidden) chips.push(badge('隐藏', 'muted'));
    if (p.EnableContentDownloading) chips.push('<span class="chip on">下载</span>');
    if (p.EnableVideoPlaybackTranscoding !== false) chips.push('<span class="chip on">转码</span>');
    if (p.EnableRemoteAccess !== false) chips.push('<span class="chip on">远程</span>');
    if (p.EnableLiveTvAccess) chips.push('<span class="chip on">直播</span>');
    return chips.join('') || '<span class="chip">默认策略</span>';
  }

  function toggleHtml(name, checked, title, desc) {
    return '<label class="check"><input type="checkbox" name="' + name + '"' + (checked ? ' checked' : '') + '>' +
      '<span><span class="t">' + title + '</span><span class="d">' + desc + '</span></span></label>';
  }

  function openUserEditor(user, libs) {
    var p = user ? (user.policy || {}) : {};
    var meta = user ? (user.meta || {}) : {};
    var val = function (v, d) { return v === undefined || v === null ? d : v; };
    var fields =
      '<form data-form="user-save" data-id="' + (user ? A.esc(user.id) : '') + '">' +
        '<div class="form-grid">' +
          (user ? '' :
            '<div class="field"><label>用户名 *</label><input type="text" name="name" placeholder="例如 family01" required></div>' +
            '<div class="field"><label>初始密码</label><input type="password" name="password" placeholder="至少 6 位，可留空"></div>') +
          '<div class="field"><label>每日观看配额（分钟）</label><input type="number" name="quota_minutes" min="0" value="' + A.esc(meta.quota_minutes || 0) + '"><span class="hint">0 = 不限制，超额自动停止播放</span></div>' +
          '<div class="field"><label>账号到期日</label><input type="date" name="expire_at" value="' + A.esc(dateInputValue(meta.expire_at)) + '"><span class="hint">到期后自动禁用账号</span></div>' +
          '<div class="field"><label>最大并发播放数</label><input type="number" name="max_concurrent" min="0" max="50" value="' + A.esc(meta.max_concurrent || (user && user.max_concurrent) || 0) + '"><span class="hint">0 = 不限制，超过后自动停止最晚开始的会话</span></div>' +
        '</div>' +
        '<div class="checks" style="margin-top:14px">' +
          toggleHtml('t_admin', !!p.IsAdministrator, 'Emby 管理员', '直接读取 Emby 用户策略；管理员会优先置顶') +
          toggleHtml('t_whitelist', !!meta.whitelist, '用户白名单', '仅用于分组与排序，不改变 Emby 权限或播放器黑白名单') +
          toggleHtml('t_hidden', !!p.IsHidden, '隐藏用户', '不在登录界面显示') +
          toggleHtml('t_allow_media_playback', val(p.EnableMediaPlayback, true), '允许播放', '关闭后无法播放任何媒体') +
          toggleHtml('t_allow_remote', val(p.EnableRemoteAccess, true), '允许远程访问', '关闭后只能局域网访问') +
          toggleHtml('t_allow_download', !!p.EnableContentDownloading, '允许下载', '可下载媒体到本地') +
          toggleHtml('t_allow_video_transcode', val(p.EnableVideoPlaybackTranscoding, true), '视频转码', '允许服务端视频转码') +
          toggleHtml('t_allow_audio_transcode', val(p.EnableAudioPlaybackTranscoding, true), '音频转码', '允许服务端音频转码') +
          toggleHtml('t_allow_live_tv', !!p.EnableLiveTvAccess, '电视直播', '允许观看直播频道') +
        '</div>' +
        '<div class="card-head" style="margin:18px 0 10px"><div><h3>媒体库访问</h3></div></div>' +
        '<label class="check" style="margin-bottom:8px"><input type="checkbox" name="t_all_folders"' + (val(p.EnableAllFolders, true) ? ' checked' : '') + '>' +
          '<span><span class="t">允许全部媒体库</span><span class="d">取消勾选后可指定媒体库</span></span></label>' +
        '<div class="checks" id="folder-checks">' +
          (libs || []).map(function (lib) {
            var checked = (p.EnabledFolders || []).indexOf(lib.id) >= 0;
            return '<label class="check"><input type="checkbox" name="folder" value="' + A.esc(lib.id) + '"' + (checked ? ' checked' : '') + '>' +
              '<span><span class="t">' + A.esc(lib.name) + '</span><span class="d">' + A.esc(lib.type) + '</span></span></label>';
          }).join('') +
        '</div>' +
        '<label class="check" style="margin-top:12px"><input type="checkbox" name="t_all_devices"' + (val(p.EnableAllDevices, true) ? ' checked' : '') + '>' +
          '<span><span class="t">允许所有设备</span><span class="d">取消后可在服务器端限制设备（高级选项）</span></span></label>' +
        '<div class="field" style="margin-top:14px"><label>备注</label><input type="text" name="note" value="' + A.esc(meta.note || '') + '" placeholder="可选"></div>' +
        '<div class="form-actions"><button type="button" class="btn" data-close>取消</button><button type="submit" class="btn primary">保存</button></div>' +
      '</form>';
    var m = A.modal({ title: user ? '编辑用户 · ' + user.name : '新建用户', body: fields, wide: true });
    m.modal.querySelector('[data-close]').onclick = function () { m.close(); };
    var allBox = m.modal.querySelector('[name=t_all_folders]');
    var folderBoxes = m.modal.querySelectorAll('[name=folder]');
    function syncFolders() {
      var all = allBox.checked;
      folderBoxes.forEach(function (b) { b.disabled = all; });
    }
    allBox.addEventListener('change', syncFolders);
    syncFolders();
  }

  views.users = {
    title: '用户管理',
    subtitle: '账号、策略、配额与到期时间',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var data = await A.get('/api/users');
      lastLibraries = data.libraries || [];
      views.users._featureUsers = data.items || [];
      var items = (data.items || []).slice();
      function userAdmin(u) { return u.is_admin === true || !!((u.policy || {}).IsAdministrator); }
      function userWhitelist(u) { return u.is_whitelisted === true || !!((u.meta || {}).whitelist); }
      function userDuration(u) {
        var m = u.meta || {};
        return u.has_duration === true || Number(m.quota_minutes || 0) > 0 || Number(m.expire_at || 0) > 0;
      }
      function userRank(u) { return userAdmin(u) ? 0 : (userWhitelist(u) ? 1 : (userDuration(u) ? 2 : 3)); }
      // 预计算每行的派生字段，搜索/筛选时只做内存比较，600 人也不会卡
      items.forEach(function (u) {
        var m = u.meta || {};
        u._admin = userAdmin(u);
        u._white = userWhitelist(u);
        u._duration = userDuration(u);
        u._expired = u.is_expired || (m.expire_at && Number(m.expire_at) * 1000 <= Date.now());
        u._search = [u.name, m.note, m.invite, u.id, (u.policy || {}).IsDisabled ? '已禁用' : '']
          .join(' ').toLocaleLowerCase();
      });
      items.sort(function (a, b) {
        return userRank(a) - userRank(b) || String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN');
      });
      var counts = {
        admin: items.filter(function (u) { return u._admin; }).length,
        whitelist: items.filter(function (u) { return u._white; }).length,
        duration: items.filter(function (u) { return u._duration; }).length
      };

      function rowHtml(u) {
        var m = u.meta || {};
        var labels = [];
        if (u._admin) labels.push(badge('Emby 管理员', 'accent'));
        if (u._white) labels.push(badge('白名单', 'ok'));
        if (u._duration) labels.push(badge('有时长', 'warn'));
        if (!labels.length) labels.push(badge('普通用户', 'muted'));
        if (u._expired) labels.push(badge('已过期', 'danger'));
        if (u.is_disabled) labels.push(badge('已禁用', 'danger'));
        var quota = m.quota_minutes > 0 ? A.fmtMinutes(u.today_minutes) + ' / ' + A.fmtMinutes(m.quota_minutes) : A.fmtMinutes(u.today_minutes) + ' / 不限';
        var expire = m.expire_at ? tsFmt(m.expire_at) : '—';
        return '<tr>' +
          '<td><b>' + A.esc(u.name) + '</b><div class="small muted">' + A.esc(u.id) + '</div></td>' +
          '<td class="user-priority">' + labels.join(' ') + '</td>' +
          '<td>' + policyChips(u.policy || {}) + '</td>' +
          '<td class="small">' + quota + '</td>' +
          '<td class="small">' + expire + '</td>' +
          '<td class="small muted">' + A.esc(m.invite || '—') + '</td>' +
          '<td class="actions">' +
            '<button class="btn small" data-action="user.edit" data-id="' + A.esc(u.id) + '">编辑</button> ' +
            '<button class="btn small" data-action="user.password" data-id="' + A.esc(u.id) + '" data-name="' + A.esc(u.name) + '">改密</button> ' +
            '<button class="btn small" data-action="user.toggle" data-id="' + A.esc(u.id) + '" data-name="' + A.esc(u.name) + '" data-disabled="' + (u.is_disabled ? '1' : '0') + '">' + (u.is_disabled ? '启用' : '禁用') + '</button> ' +
            '<button class="btn small danger" data-action="user.delete" data-id="' + A.esc(u.id) + '" data-name="' + A.esc(u.name) + '">删除</button>' +
          '</td>' +
        '</tr>';
      }

      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>用户列表</h3><p class="hint" data-user-count>共 ' + items.length + ' 个账号 · 管理员 ＞ 白名单 ＞ 有时长</p></div>' +
          '<div class="spacer"></div><button class="btn primary" data-action="user.create">＋ 新建用户</button></div>' +
          '<div class="user-filters"><input type="text" data-user-search placeholder="搜索用户名、备注、来源" aria-label="搜索用户">' +
          '<select data-user-filter aria-label="筛选用户"><option value="all">全部用户</option><option value="admin">管理员（' + counts.admin + '）</option><option value="whitelist">白名单（' + counts.whitelist + '）</option><option value="duration">有时长（' + counts.duration + '）</option><option value="expired">已过期</option><option value="disabled">已禁用</option><option value="enabled">未禁用</option></select></div>' +
          '<div class="table-wrap" data-user-table><table><thead><tr><th>用户</th><th>优先级 / 状态</th><th>Emby 策略</th><th>今日观看 / 配额</th><th>到期</th><th>来源</th><th>操作</th></tr></thead>' +
          '<tbody data-user-body></tbody></table></div>' +
          '<div data-pager class="pager"></div>' +
        '</div>';

      var searchBox = el.querySelector('[data-user-search]');
      var filterBox = el.querySelector('[data-user-filter]');
      var tbody = el.querySelector('[data-user-body]');
      var pager = el.querySelector('[data-pager]');
      var countLabel = el.querySelector('[data-user-count]');
      // 每页条数：默认 50，账号多了只渲染当前页，首屏 DOM 从 600 行降到 50 行
      var pageSize = Number(views.users._pageSize) || Number(((cfg.capacity || {}).page_size) || 50);
      var page = Number(views.users._page) || 1;
      var filtered = items;

      function pageCount() {
        if (!pageSize) return 1;
        return Math.max(1, Math.ceil(filtered.length / pageSize));
      }

      function renderRows() {
        var total = pageCount();
        if (page > total) page = total;
        var start = pageSize ? (page - 1) * pageSize : 0;
        var slice = pageSize ? filtered.slice(start, start + pageSize) : filtered;
        if (!filtered.length) {
          tbody.innerHTML = '<tr><td colspan="7"><div class="empty"><div class="big">📭</div>没有符合条件的用户</div></td></tr>';
        } else {
          tbody.innerHTML = slice.map(rowHtml).join('');
        }
        var shown = pageSize ? Math.min(filtered.length - start, pageSize) : filtered.length;
        if (countLabel) {
          countLabel.textContent = '共 ' + items.length + ' 个账号 · 当前显示 ' +
            (filtered.length ? (start + 1) + '–' + (start + Math.max(0, shown)) : 0) + ' / ' + filtered.length +
            ' · 管理员 ＞ 白名单 ＞ 有时长';
        }
        renderPager(total);
        // 通知扩展脚本给新渲染的行挂上批量选择与快捷操作
        el.dispatchEvent(new CustomEvent('users:rendered', { bubbles: true, detail: { start: start } }));
      }

      function renderPager(total) {
        if (!pager) return;
        var sizeSelect = '<span class="small muted">每页' +
            '<select data-page-size aria-label="每页条数">' +
              [50, 100, 200].map(function (n) { return '<option value="' + n + '"' + (n === pageSize ? ' selected' : '') + '>' + n + ' 条</option>'; }).join('') +
              '<option value="0"' + (pageSize === 0 ? ' selected' : '') + '>全部</option>' +
            '</select></span>';
        // 「全部」模式下没有翻页按钮，但每页选择器必须保留，否则回不到分页模式
        if (!pageSize || filtered.length <= pageSize) {
          pager.innerHTML = sizeSelect + '<span class="spacer"></span>' +
            (filtered.length > 50 ? '<span class="small muted">当前一次性展示 ' + filtered.length + ' 行</span>' : '');
          return;
        }
        var btn = function (label, target, disabled) {
          return '<button class="btn small" data-goto="' + target + '"' + (disabled ? ' disabled' : '') + '>' + label + '</button>';
        };
        pager.innerHTML = sizeSelect + '<span class="spacer"></span>' +
          '<span class="pager-btns">' +
            btn('首页', 1, page === 1) + btn('上一页', page - 1, page === 1) +
            '<span class="small">第 <b>' + page + '</b> / ' + total + ' 页</span>' +
            btn('下一页', page + 1, page === total) + btn('末页', total, page === total) +
          '</span>';
      }

      function applyFilters() {
        var query = (searchBox.value || '').trim().toLocaleLowerCase();
        var mode = filterBox.value;
        filtered = items.filter(function (u) {
          var matched = mode === 'all' || (mode === 'admin' && u._admin) ||
            (mode === 'whitelist' && u._white) || (mode === 'duration' && u._duration) ||
            (mode === 'expired' && u._expired) || (mode === 'disabled' && u.is_disabled) ||
            (mode === 'enabled' && !u.is_disabled);
          return matched && (!query || u._search.indexOf(query) >= 0);
        });
        page = 1;
        views.users._page = page;
        renderRows();
      }

      // 搜索防抖：连续输入只渲染一次，600 人列表打字不再一顿一顿
      var debounce = null;
      searchBox.addEventListener('input', function () {
        clearTimeout(debounce);
        debounce = setTimeout(applyFilters, 140);
      });
      filterBox.addEventListener('change', applyFilters);
      pager.addEventListener('click', function (e) {
        var target = e.target.closest('[data-goto]');
        if (!target || target.disabled) return;
        page = Math.max(1, Math.min(pageCount(), Number(target.dataset.goto) || 1));
        views.users._page = page;
        renderRows();
        var card = el.querySelector('.card');
        if (card) window.scrollTo({ top: Math.max(0, card.getBoundingClientRect().top + window.scrollY - 12), behavior: 'smooth' });
      });
      pager.addEventListener('change', function (e) {
        if (!e.target.matches('[data-page-size]')) return;
        pageSize = Number(e.target.value);
        views.users._pageSize = pageSize;
        page = 1;
        views.users._page = page;
        renderRows();
      });
      renderRows();
    },
    actions: {
      'user.create': function () { openUserEditor(null, lastLibraries); },
      'user.edit': async function (el) {
        // 复用列表数据，不再为编辑一个用户重新拉全量列表
        var cached = views.users._featureUsers || [];
        var user = cached.find(function (u) { return u.id === el.dataset.id; });
        if (!user) {
          var data = await A.get('/api/users');
          lastLibraries = data.libraries || [];
          user = (data.items || []).find(function (u) { return u.id === el.dataset.id; });
        }
        if (!user) return A.toast('用户不存在', 'err');
        openUserEditor(user, lastLibraries);
      },
      'user.password': function (el) {
        var m = A.modal({
          title: '修改密码 · ' + el.dataset.name,
          body: '<form data-form="user-password" data-id="' + A.esc(el.dataset.id) + '">' +
            '<div class="field"><label>新密码</label><input type="password" name="password" placeholder="至少 6 位" required></div>' +
            '<div class="form-actions" style="margin-top:16px"><button type="button" class="btn" data-cancel>取消</button><button type="submit" class="btn primary">确定</button></div></form>'
        });
        m.modal.querySelector('[data-cancel]').onclick = function () { m.close(); };
      },
      'user.toggle': async function (el) {
        var disabled = el.dataset.disabled === '1';
        await A.api('PATCH', '/api/users/' + encodeURIComponent(el.dataset.id), { toggles: { disabled: !disabled } });
        A.toast((disabled ? '已启用 ' : '已禁用 ') + el.dataset.name, 'ok');
        A.route();
      },
      'user.delete': async function (el) {
        var ok = await A.confirm('删除用户', '确定删除用户「' + el.dataset.name + '」吗？该操作不可恢复。');
        if (!ok) return;
        await A.del('/api/users/' + encodeURIComponent(el.dataset.id));
        A.toast('已删除', 'ok');
        A.route();
      }
    },
    forms: {
      'user-save': async function (fd, form) {
        var id = form.dataset.id;
        var toggles = {
          admin: fd.get('t_admin') === 'on',
          hidden: fd.get('t_hidden') === 'on',
          allow_media_playback: fd.get('t_allow_media_playback') === 'on',
          allow_remote: fd.get('t_allow_remote') === 'on',
          allow_download: fd.get('t_allow_download') === 'on',
          allow_video_transcode: fd.get('t_allow_video_transcode') === 'on',
          allow_audio_transcode: fd.get('t_allow_audio_transcode') === 'on',
          allow_live_tv: fd.get('t_allow_live_tv') === 'on',
          all_folders: fd.get('t_all_folders') === 'on',
          all_devices: fd.get('t_all_devices') === 'on',
          folders: fd.getAll('folder')
        };
        var payload = {
          toggles: toggles,
          quota_minutes: Number(fd.get('quota_minutes') || 0),
          expire_at: inputToTs(fd.get('expire_at')),
          max_concurrent: Number(fd.get('max_concurrent') || 0),
          whitelist: fd.get('t_whitelist') === 'on',
          note: fd.get('note') || ''
        };
        if (id) {
          await A.api('PATCH', '/api/users/' + encodeURIComponent(id), payload);
          A.toast('已保存', 'ok');
        } else {
          payload.name = (fd.get('name') || '').trim();
          payload.password = fd.get('password') || '';
          if (!payload.name) return A.toast('请输入用户名', 'err');
          await A.post('/api/users', payload);
          A.toast('用户已创建', 'ok');
        }
        var mask = form.closest('.modal-mask');
        if (mask) mask.remove();
        A.route();
      },
      'user-password': async function (fd, form) {
        var pw = fd.get('password') || '';
        if (pw.length < 6) return A.toast('密码至少 6 位', 'err');
        await A.post('/api/users/' + encodeURIComponent(form.dataset.id) + '/password', { password: pw });
        A.toast('密码已修改', 'ok');
        var mask = form.closest('.modal-mask');
        if (mask) mask.remove();
      }
    }
  };

  /* ================= 邀请码 ================= */
  function presetFields(prefix) {
    return '<div class="checks">' +
      toggleHtml(prefix + 'allow_download', false, '允许下载', '') +
      toggleHtml(prefix + 'allow_transcoding', true, '允许转码', '') +
      toggleHtml(prefix + 'allow_live_tv', false, '电视直播', '') +
    '</div>';
  }

  views.invites = {
    title: '邀请码',
    subtitle: '生成邀请码，让新用户自助注册',
    async mount(el) {
      var data = await A.get('/api/invites');
      var regUrl = location.origin + '/#/register';
      var rows = (data.items || []).map(function (inv) {
        var statusMap = {
          active: badge('可用', 'ok'),
          used: badge('已用完', 'muted'),
          expired: badge('已过期', 'warn'),
          revoked: badge('已作废', 'danger')
        };
        var users = (inv.uses || []).map(function (u) { return u.name; }).join('、') || '—';
        return '<tr>' +
          '<td class="mono"><b>' + A.esc(inv.code) + '</b><div class="small muted">' + (inv.note ? A.esc(inv.note) : '') + '</div></td>' +
          '<td>' + (statusMap[inv.status] || inv.status) + '</td>' +
          '<td>' + (inv.uses || []).length + ' / ' + inv.max_uses + '</td>' +
          '<td class="small">' + (inv.expires_at ? tsFmt(inv.expires_at) : '长期') + '</td>' +
          '<td class="small">' + (inv.user_expire_days > 0 ? inv.user_expire_days + ' 天' : '长期') + '</td>' +
          '<td class="small muted">' + A.esc(users) + '</td>' +
          '<td class="actions">' +
            '<button class="btn small" data-action="invite.copyCode" data-code="' + A.esc(inv.code) + '">复制码</button> ' +
            '<button class="btn small ghost" data-action="invite.copyLink" data-code="' + A.esc(inv.code) + '">复制链接</button> ' +
            (inv.status === 'active' ? '<button class="btn small danger" data-action="invite.revoke" data-code="' + A.esc(inv.code) + '">作废</button> ' : '') +
            '<button class="btn small danger" data-action="invite.delete" data-code="' + A.esc(inv.code) + '">删除</button>' +
          '</td>' +
        '</tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>生成邀请码</h3><p class="hint">用户打开注册链接 → 输入邀请码 → 自动创建 Emby 账号并套用策略</p></div></div>' +
          '<form data-form="invite-create">' +
            '<div class="form-grid">' +
              '<div class="field"><label>生成数量</label><input type="number" name="count" value="1" min="1" max="50"></div>' +
              '<div class="field"><label>每码可用次数</label><input type="number" name="max_uses" value="1" min="1" max="100"></div>' +
              '<div class="field"><label>邀请码有效期（天）</label><input type="number" name="expires_in_days" value="7" min="0" max="3650"><span class="hint">0 = 长期有效</span></div>' +
              '<div class="field"><label>注册账号有效期（天）</label><input type="number" name="user_expire_days" value="0" min="0" max="3650"><span class="hint">0 = 永久账号</span></div>' +
              '<div class="field"><label>备注</label><input type="text" name="note" placeholder="例如：朋友 A"></div>' +
            '</div>' +
            '<div style="margin-top:14px" class="small muted">注册用户默认策略：</div>' +
            presetFields('p_') +
            '<div class="form-actions"><button type="submit" class="btn primary">生成邀请码</button></div>' +
          '</form>' +
          '<div class="banner info" style="margin-top:16px"><div class="ico">🔗</div><div><b>注册地址</b>' +
            '<div class="mono small" style="margin-top:4px;word-break:break-all">' + A.esc(regUrl) + '</div>' +
            '<div style="margin-top:8px"><button class="btn small ghost" data-action="invite.copyLink" data-code="">复制注册地址</button>' +
            (data.registration_enabled === false ? ' <span class="badge danger">注册通道已关闭</span>' : '') + '</div></div></div>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>邀请码列表</h3><p class="hint">共 ' + (data.items || []).length + ' 个</p></div></div>' +
          table(['邀请码', '状态', '已用 / 上限', '到期', '账号有效期', '注册用户', '操作'], rows, '还没有邀请码') +
        '</div>';
    },
    actions: {
      'invite.copyCode': function (el) {
        A.copy(el.dataset.code).then(function () { A.toast('邀请码已复制', 'ok'); });
      },
      'invite.copyLink': function (el) {
        var code = el.dataset.code;
        var url = location.origin + '/#/register' + (code ? '?code=' + encodeURIComponent(code) : '');
        A.copy(url).then(function () { A.toast('链接已复制', 'ok'); });
      },
      'invite.revoke': async function (el) {
        var ok = await A.confirm('作废邀请码', '作废后该邀请码将无法继续注册，确定吗？');
        if (!ok) return;
        await A.post('/api/invites/' + encodeURIComponent(el.dataset.code) + '/revoke');
        A.toast('已作废', 'ok');
        A.route();
      },
      'invite.delete': async function (el) {
        var ok = await A.confirm('删除邀请码', '删除后不可恢复（已注册的账号不受影响），确定吗？');
        if (!ok) return;
        await A.post('/api/invites/' + encodeURIComponent(el.dataset.code) + '/remove');
        A.toast('已删除', 'ok');
        A.route();
      }
    },
    forms: {
      'invite-create': async function (fd) {
        var preset = {
          allow_download: fd.get('p_allow_download') === 'on',
          allow_transcoding: fd.get('p_allow_transcoding') === 'on',
          allow_live_tv: fd.get('p_allow_live_tv') === 'on',
          folders: 'all'
        };
        var data = await A.post('/api/invites', {
          count: Number(fd.get('count') || 1),
          max_uses: Number(fd.get('max_uses') || 1),
          expires_in_days: Number(fd.get('expires_in_days') || 0),
          user_expire_days: Number(fd.get('user_expire_days') || 0),
          note: fd.get('note') || '',
          preset: preset,
          welcome_message: fd.get('welcome_message') || '',
          server_address: fd.get('server_address') || '',
          client_links: String(fd.get('client_links') || '').split(/\n/).map(function (x) { return x.trim(); }).filter(Boolean)
        });
        A.toast('已生成 ' + data.codes.length + ' 个邀请码：' + data.codes.join('、'), 'ok', '成功');
        A.route();
      }
    }
  };

  /* ================= 媒体库 ================= */
  views.libraries = {
    title: '媒体库',
    subtitle: '查看媒体库并触发扫描',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var data = await A.get('/api/libraries');
      var rows = (data.items || []).map(function (lib) {
        var paths = (lib.paths || []).map(function (p) { return '<span class="chip">' + A.esc(p) + '</span>'; }).join('') || '—';
        return '<tr>' +
          '<td><b>' + A.esc(lib.name) + '</b></td>' +
          '<td>' + badge(lib.type || 'mixed', 'muted') + '</td>' +
          '<td class="small">' + paths + '</td>' +
          '<td class="actions"><button class="btn small" data-action="lib.scan" data-id="' + A.esc(lib.id) + '" data-name="' + A.esc(lib.name) + '">刷新元数据</button></td>' +
        '</tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>媒体库</h3><p class="hint">共 ' + (data.items || []).length + ' 个媒体库</p></div>' +
          '<div class="spacer"></div><button class="btn primary" data-action="lib.scanAll">扫描全部媒体库</button></div>' +
          table(['名称', '类型', '路径', '操作'], rows, '还没有媒体库') +
        '</div>';
    },
    actions: {
      'lib.scanAll': async function () {
        await A.post('/api/libraries/scan', {});
        A.toast('已触发全库扫描', 'ok');
      },
      'lib.scan': async function (el) {
        await A.post('/api/libraries/scan', { id: el.dataset.id });
        A.toast('已触发「' + el.dataset.name + '」刷新', 'ok');
      }
    }
  };

  /* ================= 会话与统计 ================= */
  var statsDays = 7;

  views.sessions = {
    title: '会话与统计',
    subtitle: '实时播放状态与观看数据',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var sessionsP = A.get('/api/sessions');
      var statsP = A.get('/api/stats?days=' + statsDays).catch(function () { return null; });
      var data = await sessionsP;
      var stats = (await statsP) || {
        days: statsDays, total_minutes: 0, total_plays: 0,
        per_user: [], per_day: [], top_items: [], active_now: 0
      };
      var rows = (data.items || []).map(function (s) {
        var title = s.series ? (s.series + (s.season ? ' S' + s.season : '') + (s.episode ? 'E' + s.episode : '')) : s.item;
        var state = s.paused ? badge('已暂停', 'warn') : badge('播放中', 'ok');
        return '<tr>' +
          '<td><b>' + A.esc(s.user) + '</b></td>' +
          '<td>' + A.esc(title) + '<div class="small muted">' + A.esc(s.item) + '</div></td>' +
          '<td style="min-width:150px">' + progressBar(s.progress) + '<div class="small muted" style="margin-top:3px">' + (s.progress || 0) + '% · ' + state + '</div></td>' +
          '<td class="small">' + A.esc(s.client) + '<div class="muted">' + A.esc(s.device) + '</div></td>' +
          '<td class="small">' + (s.bitrate ? A.fmtBytes(s.bitrate * 1000) + '/s' : '—') + '</td>' +
          '<td class="actions"><button class="btn small danger" data-action="session.stop" data-id="' + A.esc(s.id) + '">停止</button></td>' +
        '</tr>';
      });
      var other = (data.all || []).filter(function (s) { return !s.playing; }).map(function (s) {
        return '<tr><td>' + A.esc(s.user) + '</td><td>' + A.esc(s.client) + '</td><td>' + A.esc(s.device) + '</td>' +
          '<td class="small muted">' + A.timeAgo(s.last_activity) + '</td>' +
          '<td class="actions"><button class="btn small ghost" data-action="session.kick" data-id="' + A.esc(s.id) + '">断开会话</button></td></tr>';
      });
      var userRows = (stats.per_user || []).map(function (u) {
        return '<tr><td>' + A.esc(u.user) + '</td><td>' + u.plays + ' 次</td><td>' + A.fmtMinutes(u.minutes) + '</td></tr>';
      });
      var maxDay = Math.max.apply(null, (stats.per_day || []).map(function (d) { return d.minutes; }).concat([1]));
      var dayBars = (stats.per_day || []).length
        ? '<div class="bars">' + stats.per_day.map(function (d) {
            var pct = Math.max(2, Math.round(d.minutes / maxDay * 100));
            return '<div class="bar-row"><span class="muted">' + A.esc(d.date.slice(5)) + '</span>' +
              '<span class="track"><i style="width:' + pct + '%"></i></span>' +
              '<span class="num">' + A.fmtMinutes(d.minutes) + ' · ' + d.plays + ' 次</span></div>';
          }).join('') + '</div>'
        : '<div class="empty">暂无播放记录（面板运行后开始统计）</div>';
      var itemRows = (stats.top_items || []).map(function (it, i) {
        return '<tr><td>' + (i + 1) + '</td><td>' + A.esc(it.item) + '</td><td>' + it.plays + ' 次</td><td>' + A.fmtMinutes(it.minutes) + '</td></tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>正在播放</h3><p class="hint">共 ' + (data.items || []).length + ' 个活跃播放会话</p></div></div>' +
          table(['用户', '内容', '进度', '客户端', '码率', ''], rows, '当前没有正在播放的会话') +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>播放统计</h3><p class="hint">播放 ' + A.num(stats.total_plays) + ' 次 · 总时长 ' + A.fmtMinutes(stats.total_minutes) + '</p></div>' +
          '<div class="spacer"></div>' +
          '<button class="btn small' + (statsDays === 7 ? ' primary' : '') + '" data-action="stats.range" data-days="7">7 天</button> ' +
          '<button class="btn small' + (statsDays === 30 ? ' primary' : '') + '" data-action="stats.range" data-days="30">30 天</button></div>' +
          '<div class="grid cols-2">' +
            '<div>' + dayBars + '</div>' +
            '<div><div class="small muted" style="margin-bottom:8px">用户排行</div>' + table(['用户', '次数', '时长'], userRows, '暂无数据') +
              '<div class="small muted" style="margin:14px 0 8px">热门内容</div>' + table(['#', '内容', '次数', '时长'], itemRows, '暂无数据') + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>其他已连接会话</h3><p class="hint">未在播放的客户端连接</p></div></div>' +
          table(['用户', '客户端', '设备', '最后活动', ''], other, '没有其他连接') +
        '</div>';
    },
    actions: {
      'session.stop': async function (el) {
        await A.post('/api/sessions/' + encodeURIComponent(el.dataset.id) + '/stop');
        A.toast('已停止播放', 'ok');
        A.route();
      },
      'session.kick': async function (el) {
        var ok = await A.confirm('断开连接', '断开该客户端的连接？');
        if (!ok) return;
        await A.post('/api/sessions/' + encodeURIComponent(el.dataset.id) + '/stop');
        A.toast('已断开', 'ok');
        A.route();
      },
      'stats.range': function (el) {
        statsDays = Number(el.dataset.days) || 7;
        A.route();
      }
    }
  };

  /* ================= 设备 ================= */
  views.devices = {
    title: '设备',
    subtitle: '登录过的客户端与设备',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var data = await A.get('/api/devices');
      var rows = (data.items || []).map(function (d) {
        return '<tr>' +
          '<td><b>' + A.esc(d.name) + '</b></td>' +
          '<td>' + A.esc(d.app) + ' <span class="small muted">' + A.esc(d.version) + '</span></td>' +
          '<td class="small">' + A.esc(d.last_user || '—') + '</td>' +
          '<td class="small muted">' + A.timeAgo(d.last_activity) + '</td>' +
          '<td class="actions"><button class="btn small danger" data-action="device.delete" data-id="' + A.esc(d.id) + '" data-name="' + A.esc(d.name) + '">移除</button></td>' +
        '</tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>设备列表</h3><p class="hint">共 ' + (data.items || []).length + ' 台设备，移除后该设备需重新登录</p></div></div>' +
          table(['设备', '客户端', '最后用户', '最后活动', ''], rows, '还没有设备') +
        '</div>';
    },
    actions: {
      'device.delete': async function (el) {
        var ok = await A.confirm('移除设备', '移除「' + el.dataset.name + '」后该设备需要重新登录，确定吗？');
        if (!ok) return;
        await A.del('/api/devices/' + encodeURIComponent(el.dataset.id));
        A.toast('已移除', 'ok');
        A.route();
      }
    }
  };

  /* ================= 黑白名单 ================= */
  views.enforce = {
    title: '播放器黑白名单',
    subtitle: '按客户端 / 设备名拦截播放',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var data = await A.get('/api/enforce');
      var s = data.settings || {};
      var violations = (data.violations || []).map(function (v) {
        return '<tr><td class="small muted nowrap">' + A.esc(v.time) + '</td><td>' + A.esc(v.user) + '</td>' +
          '<td>' + A.esc(v.client) + '<div class="small muted">' + A.esc(v.device) + '</div></td>' +
          '<td class="small">' + A.esc(v.item) + '</td><td class="small">' + A.esc(v.reason) + '</td></tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>规则设置</h3><p class="hint">面板每 ' + (s.interval || 30) + ' 秒巡检一次会话，命中规则的播放会被立即停止</p></div></div>' +
          '<form data-form="enforce-save">' +
            '<div class="row" style="margin-bottom:14px">' +
              '<label class="switch"><input type="checkbox" name="enabled"' + (s.enabled ? ' checked' : '') + '><span></span></label>' +
              '<div><b>启用拦截</b><div class="small muted">关闭后只记录不拦截</div></div>' +
            '</div>' +
            '<div class="grid cols-2">' +
              '<div class="field"><label>模式</label>' +
                '<select name="mode">' +
                  '<option value="blacklist"' + (s.mode === 'blacklist' ? ' selected' : '') + '>黑名单：命中关键词的客户端被拦截</option>' +
                  '<option value="whitelist"' + (s.mode === 'whitelist' ? ' selected' : '') + '>白名单：只有命中关键词的客户端可播放</option>' +
                '</select></div>' +
              '<div class="field"><label>巡检间隔（秒）</label><input type="number" name="interval" min="5" max="600" value="' + (s.interval || 30) + '"></div>' +
            '</div>' +
            '<div class="field" style="margin-top:14px"><label>关键词列表（每行一个，支持 * 通配，忽略大小写）</label>' +
              '<textarea name="list" placeholder="例如：&#10;Kodi&#10;Infuse&#10;DLNA*">' + A.esc((s.list || []).join('\n')) + '</textarea>' +
              '<span class="hint">匹配范围：客户端名 + 设备名 + 应用程序版本。常见客户端名：Kodi、Infuse、Yamby、Hills Lite、Emby for Android…</span></div>' +
            '<div class="form-actions"><button type="submit" class="btn primary">保存规则</button></div>' +
          '</form>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>拦截记录</h3><p class="hint">最近 100 条</p></div></div>' +
          table(['时间', '用户', '客户端', '内容', '原因'], violations, '暂无拦截记录') +
        '</div>';
    },
    actions: {},
    forms: {
      'enforce-save': async function (fd) {
        var list = (fd.get('list') || '').split('\n').map(function (x) { return x.trim(); }).filter(Boolean);
        await A.api('PUT', '/api/enforce', {
          enabled: fd.get('enabled') === 'on',
          mode: fd.get('mode') || 'blacklist',
          interval: Number(fd.get('interval') || 30),
          list: list
        });
        A.toast('规则已保存', 'ok');
        A.route();
      }
    }
  };

  /* ================= 服务器 ================= */
  views.server = {
    title: '服务器',
    subtitle: '计划任务、日志与运维操作',
    async mount(el) {
      var cfg = A.state.config || {};
      if (!cfg.emby_configured) { el.innerHTML = unconfiguredBanner(); return; }
      el.innerHTML = loading();
      var tasks = await A.get('/api/tasks');
      var logs = await A.get('/api/logs');
      var taskRows = (tasks.items || []).map(function (t) {
        var stateBadge = t.state === 'Idle' ? badge('空闲', 'muted')
          : (String(t.state).indexOf('Running') === 0 ? badge('运行中', 'ok') : badge(t.state || '—', 'warn'));
        var last = t.last_start ? A.fmtDate(t.last_start) + (t.last_status ? ' · ' + t.last_status : '') : '—';
        return '<tr>' +
          '<td><b>' + A.esc(t.name) + '</b><div class="small muted">' + A.esc(t.category || '') + '</div></td>' +
          '<td>' + stateBadge + '</td>' +
          '<td class="small muted">' + last + '</td>' +
          '<td class="actions"><button class="btn small" data-action="task.run" data-id="' + A.esc(t.id) + '" data-name="' + A.esc(t.name) + '">立即运行</button></td>' +
        '</tr>';
      });
      var logRows = (logs.items || []).map(function (l) {
        return '<tr><td class="mono small">' + A.esc(l.name) + '</td>' +
          '<td class="small">' + A.fmtBytes(l.size) + '</td>' +
          '<td class="small muted">' + A.fmtDate(l.modified) + '</td>' +
          '<td class="actions"><button class="btn small" data-action="log.view" data-name="' + A.esc(l.name) + '">查看</button></td></tr>';
      });
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>运维操作</h3><p class="hint">谨慎操作，重启会中断正在播放的用户</p></div></div>' +
          '<div class="row">' +
            '<button class="btn" data-action="server.cacheClean">🧹 清理缓存</button>' +
            '<button class="btn" data-action="server.restart">🔄 重启 Emby</button>' +
            '<button class="btn danger" data-action="server.shutdown">⏻ 关闭 Emby</button>' +
          '</div>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>计划任务</h3><p class="hint">共 ' + (tasks.items || []).length + ' 个任务</p></div></div>' +
          table(['任务', '状态', '上次运行', ''], taskRows, '暂无任务') +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>服务器日志</h3><p class="hint">点击查看日志内容</p></div></div>' +
          table(['文件', '大小', '修改时间', ''], logRows, '暂无日志') +
        '</div>';
    },
    actions: {
      'task.run': async function (el) {
        await A.post('/api/tasks/' + encodeURIComponent(el.dataset.id) + '/run');
        A.toast('任务「' + el.dataset.name + '」已开始运行', 'ok');
      },
      'server.cacheClean': async function () {
        var data = await A.post('/api/server/cache-clean');
        A.toast('已运行缓存清理：' + (data.task || ''), 'ok');
      },
      'server.restart': async function () {
        var ok = await A.confirm('重启 Emby', '确定要重启 Emby 服务器吗？正在播放的用户会被中断。');
        if (!ok) return;
        await A.post('/api/server/restart');
        A.toast('重启指令已发送', 'ok');
      },
      'server.shutdown': async function () {
        var ok = await A.confirm('关闭 Emby', '确定要关闭 Emby 服务器吗？需要到服务器上手动重新启动。');
        if (!ok) return;
        await A.post('/api/server/shutdown');
        A.toast('关闭指令已发送', 'info');
      },
      'log.view': async function (el) {
        var name = el.dataset.name;
        var m = A.modal({
          title: '日志 · ' + name,
          body: '<div class="empty">加载中…</div>',
          wide: true
        });
        try {
          var data = await A.get('/api/logs/file?name=' + encodeURIComponent(name));
          m.modal.querySelector('.modal-body').innerHTML = '<pre class="log">' + A.esc(data.content || '') + '</pre>';
        } catch (err) {
          m.modal.querySelector('.modal-body').innerHTML = errorBanner(err);
        }
      }
    }
  };

  /* ================= 设置 ================= */
  views.settings = {
    title: '设置',
    subtitle: 'Emby 连接与面板安全',
    async mount(el) {
      var cfg = await A.get('/api/config');
      A.state.config = cfg;
      var enf = cfg.enforcement || {};
      var cap = cfg.capacity || {};
      el.innerHTML =
        '<div class="card"><div class="card-head"><div><h3>Emby 服务器</h3>' +
          '<p class="hint">在 Emby 后台「高级 → API 密钥」新建密钥后填入下方</p></div>' +
          '<div class="spacer"></div>' + (cfg.emby_configured ? badge('已连接', 'ok') : badge('未配置', 'warn')) +
          '<button type="button" class="btn small" data-action="settings.diagnose">连接诊断</button></div>' +
          '<form data-form="settings-emby">' +
            '<div class="form-grid">' +
              '<div class="field"><label>服务器地址</label><input type="text" name="emby_url" value="' + A.esc(cfg.emby_url || '') + '" placeholder="http://192.168.1.10:8096"></div>' +
              '<div class="field"><label>API Key</label><input type="password" name="api_key" placeholder="' + (cfg.has_api_key ? '已保存（' + A.esc(cfg.api_key_masked) + '），留空则不修改' : '粘贴 Emby API Key') + '"></div>' +
            '</div>' +
            '<label class="check" style="margin-top:12px;max-width:360px"><input type="checkbox" name="verify_ssl"' + (cfg.verify_ssl ? ' checked' : '') + '>' +
              '<span><span class="t">校验 HTTPS 证书</span><span class="d">Emby 使用自签名证书时可关闭</span></span></label>' +
            '<div class="form-actions"><button type="button" class="btn" data-action="settings.test">测试连接</button>' +
            '<button type="submit" class="btn primary">保存</button></div>' +
          '</form>' +
        '</div>' +
        '<div class="grid cols-2">' +
          '<div class="card"><div class="card-head"><div><h3>注册通道</h3><p class="hint">关闭后邀请码无法使用</p></div></div>' +
            '<form data-form="settings-registration"><div class="row">' +
              '<label class="switch"><input type="checkbox" name="enabled"' + ((cfg.registration || {}).enabled !== false ? ' checked' : '') + '><span></span></label>' +
              '<span>允许通过邀请码注册</span><div class="spacer"></div><button class="btn small primary" type="submit">保存</button>' +
            '</div></form>' +
            '<div class="banner info" style="margin-top:14px"><div class="ico">🔗</div><div><b>注册地址</b>' +
              '<div class="mono small" style="margin-top:4px;word-break:break-all">' + A.esc(location.origin + '/#/register') + '</div></div></div>' +
          '</div>' +
          '<div class="card"><div class="card-head"><div><h3>面板密码</h3><p class="hint">修改后需要重新登录</p></div></div>' +
            '<form data-form="settings-password">' +
              '<div class="field"><label>原密码</label><input type="password" name="old_password" autocomplete="current-password"></div>' +
              '<div class="field" style="margin-top:10px"><label>新密码</label><input type="password" name="new_password" autocomplete="new-password"></div>' +
              '<div class="form-actions"><button type="submit" class="btn primary">修改密码</button></div>' +
            '</form>' +
          '</div>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>容量与性能</h3>' +
          '<p class="hint">按实际人数调整。人越多，巡检间隔会自动放宽，播放历史只追加写入不重写整份状态</p></div>' +
          '<div class="spacer"></div>' + badge('当前 ' + A.num(cap.expected_users || 600) + ' 人规模', 'muted') + '</div>' +
          '<form data-form="settings-capacity"><div class="form-grid">' +
            '<div class="field"><label>预期账号规模</label><input type="number" name="expected_users" min="1" max="100000" value="' + A.esc(cap.expected_users || 600) + '">' +
              '<div class="hint">用于调节巡检频率：300–600 人 45 秒一轮，1000 人以上 60–90 秒一轮</div></div>' +
            '<div class="field"><label>用户列表每页条数</label><input type="number" name="page_size" min="20" max="500" value="' + A.esc(cap.page_size || 50) + '">' +
              '<div class="hint">分页只渲染当前页，600 人也不必一次画 600 行</div></div>' +
            '<div class="field"><label>播放历史保留条数</label><input type="number" name="history_max" min="1000" max="500000" step="1000" value="' + A.esc(cap.history_max || 60000) + '">' +
              '<div class="hint">超出后按天数裁剪，600 人建议 4–6 万条</div></div>' +
            '<div class="field"><label>播放历史保留天数</label><input type="number" name="history_days" min="7" max="365" value="' + A.esc(cap.history_days || 90) + '"></div>' +
          '</div><div class="form-actions"><button type="submit" class="btn primary">保存容量设置</button></div></form>' +
        '</div>' +
        '<div class="card"><div class="card-head"><div><h3>面板信息</h3></div></div>' +
          table(['项目', '值'], [
            '<tr><td>面板版本</td><td class="mono">v' + A.esc(cfg.version || '1.0.0') + '</td></tr>',
            '<tr><td>服务地址</td><td class="mono">' + A.esc(location.origin) + '</td></tr>',
            '<tr><td>Emby 状态</td><td>' + (cfg.emby_configured ? badge('已连接', 'ok') : badge('未配置', 'warn')) + '</td></tr>',
            '<tr><td>黑白名单巡检</td><td>' + (enf.enabled ? badge('已开启', 'ok') : badge('未开启', 'muted')) + ' · 间隔 ' + (enf.interval || 30) + ' 秒</td></tr>'
          ]) +
        '</div>';
    },
    actions: {
      'settings.diagnose': function () {
        if (A.diagnose) A.diagnose();
      },
      'settings.test': async function () {
        try {
          var data = await A.post('/api/config/test');
          A.toast('连接成功：' + (data.server.name || '') + ' v' + (data.server.version || ''), 'ok', 'Emby 连接正常');
        } catch (err) {
          A.toast(err.message, 'err', '连接失败');
        }
      }
    },
    forms: {
      'settings-emby': async function (fd) {
        var payload = {
          emby_url: (fd.get('emby_url') || '').trim(),
          verify_ssl: fd.get('verify_ssl') === 'on'
        };
        var key = (fd.get('api_key') || '').trim();
        if (key) payload.api_key = key;
        await A.api('PUT', '/api/config', payload);
        A.toast('设置已保存', 'ok');
        await A.refreshConfig();
        A.route();
      },
      'settings-registration': async function (fd) {
        await A.api('PUT', '/api/config', { registration: { enabled: fd.get('enabled') === 'on' } });
        A.toast('已保存', 'ok');
        await A.refreshConfig();
      },
      'settings-capacity': async function (fd) {
        await A.api('PUT', '/api/config', {
          capacity: {
            expected_users: Number(fd.get('expected_users') || 600),
            page_size: Number(fd.get('page_size') || 50),
            history_max: Number(fd.get('history_max') || 60000),
            history_days: Number(fd.get('history_days') || 90)
          }
        });
        A.toast('容量设置已保存，新的每页条数会在下次打开用户列表时生效', 'ok');
        await A.refreshConfig();
        A.route();
      },
      'settings-password': async function (fd) {
        var oldPw = fd.get('old_password') || '';
        var newPw = fd.get('new_password') || '';
        if (newPw.length < 6) return A.toast('新密码至少 6 位', 'err');
        await A.post('/api/password', { old_password: oldPw, new_password: newPw });
        A.toast('密码已修改，请重新登录', 'ok');
        setTimeout(function () { A.toast('2 秒后跳转登录页', 'info'); }, 300);
        setTimeout(function () { location.reload(); }, 2000);
      }
    }
  };

})();
