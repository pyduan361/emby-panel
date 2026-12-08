/* ============ Emby 管理面板 · v2 页面（计费 / 线路 / 风控 / 收银台） ============ */
(function () {
  'use strict';

  var A = window.App;
  var views = A.views;
  var esc = A.esc;

  /* ---------------- 小工具 ---------------- */
  function money(cents) {
    var v = Number(cents || 0) / 100;
    return '¥' + v.toFixed(2).replace(/\.00$/, '');
  }
  function tsFmt(ts) {
    if (!ts) return '—';
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '—';
    return A.fmtDate(d.toISOString());
  }
  function table(cols, rows, empty) {
    if (!rows || !rows.length) {
      return '<div class="empty"><div class="big">📭</div>' + esc(empty || '暂无数据') + '</div>';
    }
    return '<div class="table-wrap"><table><thead><tr>' +
      cols.map(function (c) { return '<th>' + c + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>';
  }
  function card(title, body, actions) {
    return '<div class="card"><div class="card-head"><h3 style="margin:0;font-size:15px">' + esc(title) + '</h3>' +
      '<div class="spacer"></div>' + (actions || '') + '</div>' + body + '</div>';
  }
  function loading() { return '<div class="card"><div class="empty">加载中…</div></div>'; }
  function badge(status) {
    var map = {
      pending: ['warn', '待支付'], paid: ['ok', '已支付'], cancelled: ['muted', '已取消'],
      expired: ['muted', '已超时'], refunded: ['danger', '已退款'],
      unused: ['accent', '未使用'], used: ['muted', '已使用'], void: ['danger', '已作废']
    };
    var m = map[status] || ['muted', status || '—'];
    return '<span class="badge ' + m[0] + '">' + esc(m[1]) + '</span>';
  }
  function splitLines(text) {
    return String(text || '').split(/[\n,]/).map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length; });
  }
  function tabs(items, active, key) {
    return '<div class="user-filters" style="margin-bottom:16px">' + items.map(function (t) {
      return '<button class="btn ' + (t[0] === active ? 'primary' : 'ghost') + ' small" data-' + key + '="' +
        t[0] + '">' + esc(t[1]) + '</button>';
    }).join('') + '</div>';
  }

  /* ==================================================================
     计费中心
     ================================================================== */
  views.billing = {
    title: '计费中心',
    mount: async function (el) {
      var tab = 'orders';
      var data = await A.get('/api/billing/overview');
      var orders = { items: [], total: 0, page: 1 };
      var cards = { items: [], summary: {} };
      var filter = { status: '', q: '' };

      async function loadOrders() {
        var qs = '?status=' + encodeURIComponent(filter.status) + '&q=' + encodeURIComponent(filter.q) + '&page=1';
        orders = await A.get('/api/billing/orders' + qs);
      }
      async function loadCards() {
        cards = await A.get('/api/billing/cards');
      }

      function statsRow(s) {
        function stat(label, value, foot) {
          return '<div class="card stat"><div class="label">' + esc(label) + '</div>' +
            '<div class="value">' + esc(value) + '</div>' +
            (foot ? '<div class="foot">' + esc(foot) + '</div>' : '') + '</div>';
        }
        return '<div class="grid stats" style="margin-bottom:16px">' +
          stat('近 ' + s.days + ' 天收入', money(s.revenue), '今日 ' + money(s.revenue_today)) +
          stat('已支付订单', s.paid_count + ' 单', '客单价 ' + money(s.avg_amount)) +
          stat('待支付', s.pending_count + ' 单', '合计 ' + money(s.pending_amount)) +
          stat('未用卡密', s.cards_unused + ' 张', '7 天内到期 ' + (s.expiring || []).length + ' 人') +
          '</div>';
      }

      function ordersTab() {
        var rows = (orders.items || []).map(function (o) {
          var ops = '';
          if (o.status === 'pending') {
            ops = '<button class="btn primary small" data-confirm="' + esc(o.no) + '">确认到账</button> ' +
                  '<button class="btn ghost small" data-cancel="' + esc(o.no) + '">取消</button>';
          } else if (o.status === 'paid') {
            ops = '<button class="btn ghost small" data-refund="' + esc(o.no) + '">退款</button>';
          }
          return '<tr><td class="mono">' + esc(o.no) + '</td>' +
            '<td>' + esc(o.username || '—') + '</td>' +
            '<td>' + esc(o.plan_name || '—') + '<span class="muted small"> / ' + (o.days || 0) + '天</span></td>' +
            '<td><b>' + money(o.amount) + '</b></td>' +
            '<td>' + badge(o.status) + '</td>' +
            '<td class="muted small">' + esc(o.channel || '—') + '</td>' +
            '<td class="muted small">' + tsFmt(o.paid_at || o.created) + '</td>' +
            '<td>' + ops + '</td></tr>';
        });
        return '<div class="user-filters">' +
            '<select id="ord-status">' +
              ['', 'pending', 'paid', 'refunded', 'cancelled', 'expired'].map(function (s) {
                var label = { '': '全部状态', pending: '待支付', paid: '已支付', refunded: '已退款',
                  cancelled: '已取消', expired: '已超时' }[s];
                return '<option value="' + s + '"' + (filter.status === s ? ' selected' : '') + '>' + label + '</option>';
              }).join('') +
            '</select>' +
            '<input id="ord-q" type="text" placeholder="搜索订单号 / 用户名 / 套餐" value="' + esc(filter.q) + '">' +
            '<button class="btn" id="ord-search">查询</button>' +
            '<div class="spacer"></div><span class="muted small">共 ' + orders.total + ' 单</span>' +
            '<button class="btn ghost" id="ord-new">手动开单</button>' +
          '</div>' +
          table(['订单号', '用户', '套餐', '金额', '状态', '渠道', '时间', '操作'], rows, '还没有订单');
      }

      function plansTab() {
        var rows = (data.plans || []).map(function (p) {
          return '<tr><td>' + esc(p.name) +
              (p.badge ? ' <span class="badge accent">' + esc(p.badge) + '</span>' : '') + '</td>' +
            '<td>' + (p.days || 0) + ' 天</td>' +
            '<td><b>' + money(p.price) + '</b></td>' +
            '<td>' + (p.device_limit ? p.device_limit + ' 台' : '不限') + '</td>' +
            '<td>' + (p.concurrent ? p.concurrent + ' 路' : '不限') + '</td>' +
            '<td class="muted small">' + esc((p.lines || []).join('、') || '全部线路') + '</td>' +
            '<td>' + (p.enabled ? '<span class="badge ok">上架</span>' : '<span class="badge muted">下架</span>') + '</td>' +
            '<td><button class="btn ghost small" data-plan="' + esc(p.id) + '">编辑</button> ' +
              '<button class="btn ghost small" data-plan-del="' + esc(p.id) + '">删除</button></td></tr>';
        });
        return card('套餐列表',
          table(['名称', '有效期', '价格', '设备数', '并发', '可用线路', '状态', '操作'], rows, '还没有套餐'),
          '<button class="btn primary" id="plan-new">新增套餐</button>');
      }

      function cardsTab() {
        var rows = (cards.items || []).map(function (c) {
          return '<tr><td class="mono">' + esc(c.code) + '</td>' +
            '<td>' + esc(c.plan_name) + '</td><td>' + (c.days || 0) + ' 天</td>' +
            '<td>' + badge(c.status) + '</td>' +
            '<td class="small">' + esc(c.used_by ? (c.used_by.slice(0, 10)) : '—') + '</td>' +
            '<td class="muted small">' + tsFmt(c.created) + '</td>' +
            '<td>' + (c.status === 'unused' ? '<button class="btn ghost small" data-card-void="' +
              esc(c.code) + '">作废</button>' : '') + '</td></tr>';
        });
        var s = cards.summary || {};
        return card('生成卡密',
            '<div class="form-grid">' +
              '<div class="field"><label>套餐</label><select id="card-plan">' +
                (data.plans || []).map(function (p) {
                  return '<option value="' + esc(p.id) + '">' + esc(p.name) + ' · ' + money(p.price) + '</option>';
                }).join('') + '</select></div>' +
              '<div class="field"><label>数量</label><input id="card-count" type="number" value="10" min="1" max="500"></div>' +
              '<div class="field"><label>备注</label><input id="card-note" type="text" placeholder="批次说明，可留空"></div>' +
              '<div class="field"><label>&nbsp;</label><button class="btn primary" id="card-gen">生成</button></div>' +
            '</div>' +
            '<p class="hint muted small" style="margin:10px 0 0">生成后可直接复制整批卡密发给用户；卡密在收银台兑换，自动顺延有效期。</p>',
            '') +
          '<div style="height:16px"></div>' +
          card('卡密记录 <span class="muted small">未用 ' + (s.unused || 0) + ' / 已用 ' + (s.used || 0) + '</span>',
            table(['卡密', '套餐', '天数', '状态', '使用人', '生成时间', '操作'], rows, '还没有卡密'));
      }

      function settingsTab() {
        var st = data.settings || {};
        var epay = st.epay || {};
        var manual = st.manual || {};
        var shop = data.shop || {};
        return '<div class="grid cols-2">' +
          card('商店设置',
            '<div class="form-grid">' +
              '<div class="field"><label>商店名称</label><input id="set-title" type="text" value="' + esc(shop.shop_title) + '"></div>' +
              '<div class="field"><label>订单超时（分钟）</label><input id="set-timeout" type="number" value="' +
                esc(st.order_timeout_minutes || 120) + '"></div>' +
            '</div>' +
            '<div class="field" style="margin-top:12px"><label>商店公告</label><textarea id="set-notice" rows="2">' +
              esc(shop.shop_notice) + '</textarea></div>' +
            '<div class="checks" style="margin-top:12px">' +
              '<label class="inline-check"><input id="set-shop" type="checkbox"' + (shop.shop_enabled ? ' checked' : '') + '> 开放商店</label>' +
              '<label class="inline-check"><input id="set-reg" type="checkbox"' + (shop.allow_self_register ? ' checked' : '') + '> 允许自助注册</label>' +
              '<label class="inline-check"><input id="set-card" type="checkbox"' + (shop.card_enabled ? ' checked' : '') + '> 卡密兑换</label>' +
              '<label class="inline-check"><input id="set-refund" type="checkbox"' + (st.refund_days_deduct ? ' checked' : '') + '> 退款时扣回天数</label>' +
            '</div>') +
          card('在线支付（易支付协议）',
            '<div class="checks" style="margin-bottom:12px"><label class="inline-check"><input id="ep-on" type="checkbox"' +
              (epay.enabled ? ' checked' : '') + '> 启用在线支付</label></div>' +
            '<div class="form-grid">' +
              '<div class="field"><label>网关地址</label><input id="ep-gw" type="text" placeholder="https://pay.example.com" value="' +
                esc(epay.gateway || '') + '"></div>' +
              '<div class="field"><label>商户 ID（pid）</label><input id="ep-pid" type="text" value="' + esc(epay.pid || '') + '"></div>' +
              '<div class="field"><label>商户密钥</label><input id="ep-key" type="password" placeholder="' +
                (epay.has_key ? '已保存，留空则不修改' : '填写商户密钥') + '"></div>' +
              '<div class="field"><label>站点名称</label><input id="ep-site" type="text" placeholder="显示在收银台" value="' +
                esc(epay.site_name || '') + '"></div>' +
              '<div class="field"><label>异步回调地址</label><input id="ep-notify" type="text" placeholder="留空自动生成" value="' +
                esc(epay.notify_url || '') + '"></div>' +
              '<div class="field"><label>同步跳回地址</label><input id="ep-return" type="text" placeholder="留空自动生成" value="' +
                esc(epay.return_url || '') + '"></div>' +
            '</div>' +
            '<p class="hint muted small" style="margin:10px 0 0">回调地址需公网可访问，例如 <span class="mono">' +
              esc(location.origin) + '/api/pay/notify</span></p>' +
            '<div class="form-actions"><button class="btn ghost" id="ep-test">测试网关</button></div>') +
          card('人工收款',
            '<div class="checks" style="margin-bottom:12px"><label class="inline-check"><input id="mn-on" type="checkbox"' +
              (manual.enabled ? ' checked' : '') + '> 允许人工转账</label></div>' +
            '<div class="field"><label>收款码图片地址</label><input id="mn-qr" type="text" placeholder="https://... 或留空" value="' +
              esc(manual.qrcode || '') + '"></div>' +
            '<div class="field" style="margin-top:10px"><label>付款说明</label><textarea id="mn-note" rows="2">' +
              esc(manual.note || '') + '</textarea></div>') +
          '</div>' +
          '<div class="form-actions" style="margin-top:16px"><button class="btn primary" id="set-save">保存设置</button></div>';
      }

      function render() {
        var body = '';
        if (tab === 'orders') body = ordersTab();
        else if (tab === 'plans') body = plansTab();
        else if (tab === 'cards') body = cardsTab();
        else body = settingsTab();
        el.innerHTML = statsRow(data.stats) +
          tabs([['orders', '订单'], ['plans', '套餐'], ['cards', '卡密'], ['settings', '收款设置']], tab, 'btab') +
          '<div id="btab-body">' + body + '</div>';
        bind();
      }

      function planModal(plan) {
        var p = plan || { name: '', days: 30, price: 1500, device_limit: 2, concurrent: 2, lines: [], enabled: true, sort: 0 };
        var m = A.modal({
          title: plan ? '编辑套餐' : '新增套餐',
          wide: true,
          body: '<div class="form-grid">' +
            '<div class="field"><label>套餐名称</label><input id="pf-name" type="text" value="' + esc(p.name) + '"></div>' +
            '<div class="field"><label>有效期（天）</label><input id="pf-days" type="number" value="' + (p.days || 30) + '"></div>' +
            '<div class="field"><label>价格（元）</label><input id="pf-price" type="number" step="0.01" value="' +
              ((p.price || 0) / 100) + '"></div>' +
            '<div class="field"><label>可绑定设备数（0 不限）</label><input id="pf-dev" type="number" value="' +
              (p.device_limit || 0) + '"></div>' +
            '<div class="field"><label>同时播放路数（0 不限）</label><input id="pf-con" type="number" value="' +
              (p.concurrent || 0) + '"></div>' +
            '<div class="field"><label>角标文字</label><input id="pf-badge" type="text" placeholder="如 推荐" value="' +
              esc(p.badge || '') + '"></div>' +
            '<div class="field"><label>排序（小的在前）</label><input id="pf-sort" type="number" value="' + (p.sort || 0) + '"></div>' +
            '<div class="field"><label>备注</label><input id="pf-note" type="text" value="' + esc(p.note || '') + '"></div>' +
            '</div>' +
            '<div class="checks" style="margin-top:12px"><label class="inline-check"><input id="pf-on" type="checkbox"' +
              (p.enabled !== false ? ' checked' : '') + '> 上架销售</label></div>',
          footer: '<button class="btn" data-close>取消</button><button class="btn primary" id="pf-save">保存</button>'
        });
        m.modal.querySelector('#pf-save').onclick = async function () {
          var body = {
            id: p.id || '',
            name: m.modal.querySelector('#pf-name').value.trim(),
            days: Number(m.modal.querySelector('#pf-days').value || 0),
            price: Math.round(Number(m.modal.querySelector('#pf-price').value || 0) * 100),
            device_limit: Number(m.modal.querySelector('#pf-dev').value || 0),
            concurrent: Number(m.modal.querySelector('#pf-con').value || 0),
            badge: m.modal.querySelector('#pf-badge').value.trim(),
            note: m.modal.querySelector('#pf-note').value.trim(),
            sort: Number(m.modal.querySelector('#pf-sort').value || 0),
            enabled: m.modal.querySelector('#pf-on').checked
          };
          if (!body.name) { A.toast('请填写套餐名称', 'warn'); return; }
          try {
            await A.post('/api/billing/plans', body);
            A.toast('已保存', 'ok');
            m.close();
            data = await A.get('/api/billing/overview');
            render();
          } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
        };
      }

      function bind() {
        el.querySelectorAll('[data-btab]').forEach(function (b) {
          b.onclick = function () { tab = b.getAttribute('data-btab'); render(); };
        });

        if (tab === 'orders') {
          var sel = el.querySelector('#ord-status');
          if (sel) sel.onchange = function () { filter.status = sel.value; reloadOrders(); };
          var search = el.querySelector('#ord-search');
          if (search) search.onclick = function () {
            filter.q = el.querySelector('#ord-q').value.trim();
            reloadOrders();
          };
          var nw = el.querySelector('#ord-new');
          if (nw) nw.onclick = function () { A.toast('请在「用户管理」里选择用户后开通，或使用收银台下单', 'info'); };
          el.querySelectorAll('[data-confirm]').forEach(function (b) {
            b.onclick = async function () {
              if (!(await A.confirm('确认到账', '确认已收到这笔款项？确认后将立即开通或续期。', false))) return;
              try {
                await A.post('/api/billing/orders/' + encodeURIComponent(b.getAttribute('data-confirm')) + '/confirm', {});
                A.toast('已开通', 'ok');
                await refresh();
              } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
            };
          });
          el.querySelectorAll('[data-cancel]').forEach(function (b) {
            b.onclick = async function () {
              if (!(await A.confirm('取消订单', '取消后未支付的账号会被回收，确定继续？'))) return;
              try {
                await A.post('/api/billing/orders/' + encodeURIComponent(b.getAttribute('data-cancel')) + '/cancel', {});
                A.toast('已取消', 'ok');
                await refresh();
              } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
            };
          });
          el.querySelectorAll('[data-refund]').forEach(function (b) {
            b.onclick = async function () {
              if (!(await A.confirm('退款', '按设置扣回对应天数，确定退款？'))) return;
              try {
                await A.post('/api/billing/orders/' + encodeURIComponent(b.getAttribute('data-refund')) + '/refund', {});
                A.toast('已退款', 'ok');
                await refresh();
              } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
            };
          });
        }

        if (tab === 'plans') {
          var pn = el.querySelector('#plan-new');
          if (pn) pn.onclick = function () { planModal(null); };
          el.querySelectorAll('[data-plan]').forEach(function (b) {
            b.onclick = function () {
              var id = b.getAttribute('data-plan');
              var p = (data.plans || []).filter(function (x) { return x.id === id; })[0];
              planModal(p);
            };
          });
          el.querySelectorAll('[data-plan-del]').forEach(function (b) {
            b.onclick = async function () {
              if (!(await A.confirm('删除套餐', '已产生的订单不受影响，确定删除？'))) return;
              try {
                await A.del('/api/billing/plans/' + encodeURIComponent(b.getAttribute('data-plan-del')));
                A.toast('已删除', 'ok');
                data = await A.get('/api/billing/overview');
                render();
              } catch (e) { A.toast(e.message || '删除失败', 'danger'); }
            };
          });
        }

        if (tab === 'cards') {
          var gen = el.querySelector('#card-gen');
          if (gen) gen.onclick = async function () {
            try {
              var res = await A.post('/api/billing/cards', {
                plan_id: el.querySelector('#card-plan').value,
                count: Number(el.querySelector('#card-count').value || 1),
                note: el.querySelector('#card-note').value.trim()
              });
              A.copy(res.text || '');
              A.toast('已生成 ' + (res.cards || []).length + ' 张，已复制到剪贴板', 'ok');
              await loadCards();
              render();
            } catch (e) { A.toast(e.message || '生成失败', 'danger'); }
          };
          el.querySelectorAll('[data-card-void]').forEach(function (b) {
            b.onclick = async function () {
              if (!(await A.confirm('作废卡密', '作废后无法再兑换，确定？'))) return;
              try {
                await A.post('/api/billing/cards/' + encodeURIComponent(b.getAttribute('data-card-void')) + '/void', {});
                A.toast('已作废', 'ok');
                await loadCards();
                render();
              } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
            };
          });
        }

        if (tab === 'settings') {
          var save = el.querySelector('#set-save');
          if (save) save.onclick = async function () {
            var body = {
              shop_enabled: el.querySelector('#set-shop').checked,
              allow_self_register: el.querySelector('#set-reg').checked,
              card_enabled: el.querySelector('#set-card').checked,
              refund_days_deduct: el.querySelector('#set-refund').checked,
              shop_title: el.querySelector('#set-title').value.trim(),
              shop_notice: el.querySelector('#set-notice').value.trim(),
              order_timeout_minutes: Number(el.querySelector('#set-timeout').value || 120),
              epay: {
                enabled: el.querySelector('#ep-on').checked,
                gateway: el.querySelector('#ep-gw').value.trim(),
                pid: el.querySelector('#ep-pid').value.trim(),
                key: el.querySelector('#ep-key').value,
                site_name: el.querySelector('#ep-site').value.trim(),
                notify_url: el.querySelector('#ep-notify').value.trim(),
                return_url: el.querySelector('#ep-return').value.trim()
              },
              manual: {
                enabled: el.querySelector('#mn-on').checked,
                qrcode: el.querySelector('#mn-qr').value.trim(),
                note: el.querySelector('#mn-note').value.trim()
              }
            };
            try {
              await A.put('/api/billing/settings', body);
              A.toast('设置已保存', 'ok');
              data = await A.get('/api/billing/overview');
              render();
            } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
          };
          var test = el.querySelector('#ep-test');
          if (test) test.onclick = async function () {
            try {
              var r = await A.post('/api/billing/epay/test', {});
              A.toast('网关可达，耗时 ' + r.ms + ' ms', 'ok');
            } catch (e) { A.toast(e.message || '网关不可达', 'danger'); }
          };
        }
      }

      async function reloadOrders() {
        await loadOrders();
        render();
      }
      async function refresh() {
        data = await A.get('/api/billing/overview');
        await loadOrders();
        await loadCards();
        render();
      }

      el.innerHTML = loading();
      await Promise.all([loadOrders(), loadCards()]);
      render();
    }
  };

  /* ==================================================================
     线路网关
     ================================================================== */
  views.lines = {
    title: '线路网关',
    mount: async function (el) {
      var data = await A.get('/api/gateway/status');

      function lineCard(item) {
        var l = item.line;
        var h = item.health || {};
        var st = item.stats || {};
        var dot = item.running && h.ok ? 'ok' : (item.running ? 'warn' : '');
        var statusText = item.running ? (h.ok ? '正常' : '已监听 · 上游异常') : '未启动';
        return '<div class="card" style="margin-bottom:14px">' +
          '<div class="card-head">' +
            '<span class="dot ' + dot + '"></span>' +
            '<h3 style="margin:0;font-size:15px">' + esc(l.name) + '</h3>' +
            '<span class="badge ' + (item.running ? (h.ok ? 'ok' : 'warn') : 'muted') + '">' + statusText + '</span>' +
            (l.region ? '<span class="chip on">' + esc(l.region) + '</span>' : '') +
            '<div class="spacer"></div>' +
            '<button class="btn ghost small" data-toggle="' + esc(l.id) + '">' + (l.enabled ? '停用' : '启用') + '</button>' +
            '<button class="btn ghost small" data-test="' + esc(l.id) + '">自检</button>' +
            '<button class="btn ghost small" data-edit="' + esc(l.id) + '">编辑</button>' +
            '<button class="btn ghost small" data-del="' + esc(l.id) + '">删除</button>' +
          '</div>' +
          '<div class="grid stats">' +
            '<div class="stat"><div class="label">入口端口</div><div class="value mono" style="font-size:20px">' +
              esc(l.port) + '</div><div class="foot mono">' + esc(l.upstream || '未配置上游') + '</div></div>' +
            '<div class="stat"><div class="label">延迟</div><div class="value">' +
              (h.ok ? esc(h.ms) + '<span style="font-size:13px"> ms</span>' : '—') + '</div>' +
              '<div class="foot">' + esc(h.version ? 'Emby ' + h.version : (h.error || '未探测')) + '</div></div>' +
            '<div class="stat"><div class="label">24h 可用率</div><div class="value">' +
              (h.uptime ? esc(h.uptime) + '<span style="font-size:13px">%</span>' : '—') + '</div>' +
              '<div class="foot">探测 ' + ((h.samples || []).length) + ' 次</div></div>' +
            '<div class="stat"><div class="label">今日请求</div><div class="value">' + (st.requests || 0) + '</div>' +
              '<div class="foot">流量 ' + A.fmtBytes(st.bytes || 0) + ' · 拦截 ' + (st.blocked || 0) + '</div></div>' +
          '</div>' +
          (item.error ? '<p class="hint" style="color:var(--danger);margin:10px 0 0">' + esc(item.error) + '</p>' : '') +
          (l.note ? '<p class="hint muted small" style="margin:10px 0 0">' + esc(l.note) + '</p>' : '') +
        '</div>';
      }

      function render() {
        var list = data.lines || [];
        el.innerHTML =
          '<div class="card" style="margin-bottom:16px"><div class="card-head">' +
            '<h3 style="margin:0;font-size:15px">线路入口</h3><div class="spacer"></div>' +
            '<span class="muted small">已识别令牌 ' + (data.tokens || 0) + ' · 设备 ' + (data.devices || 0) + '</span>' +
            '<button class="btn ghost" id="gw-apply">重新应用</button>' +
            '<button class="btn primary" id="gw-new">新增线路</button>' +
          '</div>' +
          '<p class="hint muted small" style="margin:0">每个线路是一个独立端口的反代入口，播放器把服务器地址填成对应端口即可。' +
          '黑白名单、设备上限、线路授权都在这一层判定，命中会直接返回 403，不会先播放再中断。</p></div>' +
          (list.length ? list.map(lineCard).join('') : '<div class="card"><div class="empty">还没有线路，点右上角新增</div></div>');
        bind();
      }

      function lineModal(line) {
        var l = line || { name: '线路 ' + ((data.lines || []).length + 1), port: 8091, upstream: '', region: '', note: '', enabled: true };
        var m = A.modal({
          title: line ? '编辑线路' : '新增线路',
          wide: true,
          body: '<div class="form-grid">' +
            '<div class="field"><label>名称</label><input id="lf-name" type="text" value="' + esc(l.name) + '"></div>' +
            '<div class="field"><label>入口端口</label><input id="lf-port" type="number" value="' + esc(l.port) + '"></div>' +
            '<div class="field"><label>上游 Emby 地址</label><input id="lf-up" type="text" placeholder="http://127.0.0.1:8096" value="' +
              esc(l.upstream || '') + '"></div>' +
            '<div class="field"><label>标签（如 电信 / 联通 / 海外）</label><input id="lf-region" type="text" value="' +
              esc(l.region || '') + '"></div>' +
            '<div class="field"><label>备注</label><input id="lf-note" type="text" value="' + esc(l.note || '') + '"></div>' +
            '</div><div class="checks" style="margin-top:12px">' +
            '<label class="inline-check"><input id="lf-on" type="checkbox"' + (l.enabled !== false ? ' checked' : '') +
            '> 创建后立即启用</label></div>' +
            '<p class="hint muted small" style="margin-top:10px">端口需在服务器防火墙放行；同机多线路可指向同一台上游，也可分别指向不同机房。</p>',
          footer: '<button class="btn" data-close>取消</button><button class="btn primary" id="lf-save">保存</button>'
        });
        m.modal.querySelector('#lf-save').onclick = async function () {
          var body = {
            id: l.id || '',
            name: m.modal.querySelector('#lf-name').value.trim(),
            port: Number(m.modal.querySelector('#lf-port').value || 0),
            upstream: m.modal.querySelector('#lf-up').value.trim(),
            region: m.modal.querySelector('#lf-region').value.trim(),
            note: m.modal.querySelector('#lf-note').value.trim(),
            enabled: m.modal.querySelector('#lf-on').checked
          };
          try {
            await A.post('/api/gateway/lines', body);
            A.toast('已保存', 'ok');
            m.close();
            data = await A.get('/api/gateway/status');
            render();
          } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
        };
      }

      function bind() {
        var nw = el.querySelector('#gw-new');
        if (nw) nw.onclick = function () { lineModal(null); };
        var ap = el.querySelector('#gw-apply');
        if (ap) ap.onclick = async function () {
          try {
            await A.post('/api/gateway/apply', {});
            A.toast('已重新应用', 'ok');
            data = await A.get('/api/gateway/status');
            render();
          } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
        };
        el.querySelectorAll('[data-toggle]').forEach(function (b) {
          b.onclick = async function () {
            try {
              await A.post('/api/gateway/lines/' + encodeURIComponent(b.getAttribute('data-toggle')) + '/toggle', {});
              data = await A.get('/api/gateway/status');
              render();
            } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
          };
        });
        el.querySelectorAll('[data-test]').forEach(function (b) {
          b.onclick = async function () {
            b.disabled = true;
            try {
              var r = await A.post('/api/gateway/lines/' + encodeURIComponent(b.getAttribute('data-test')) + '/test', {});
              var h = r.health || {};
              A.toast(h.ok ? ('上游正常，' + h.ms + ' ms') : ('上游异常：' + (h.error || '未知')), h.ok ? 'ok' : 'danger');
            } catch (e) { A.toast(e.message || '自检失败', 'danger'); }
            b.disabled = false;
          };
        });
        el.querySelectorAll('[data-edit]').forEach(function (b) {
          b.onclick = function () {
            var id = b.getAttribute('data-edit');
            var item = (data.lines || []).filter(function (x) { return x.line.id === id; })[0];
            if (item) lineModal(item.line);
          };
        });
        el.querySelectorAll('[data-del]').forEach(function (b) {
          b.onclick = async function () {
            if (!(await A.confirm('删除线路', '删除后该端口立即停止监听，确定？'))) return;
            try {
              await A.del('/api/gateway/lines/' + encodeURIComponent(b.getAttribute('data-del')));
              A.toast('已删除', 'ok');
              data = await A.get('/api/gateway/status');
              render();
            } catch (e) { A.toast(e.message || '删除失败', 'danger'); }
          };
        });
      }

      el.innerHTML = loading();
      render();
    }
  };

  /* ==================================================================
     播放器规则 / 风控
     ================================================================== */
  views.rules = {
    title: '播放器规则',
    mount: async function (el) {
      var data = await A.get('/api/gateway/rules');
      var risk = await A.get('/api/risk');
      var logs = await A.get('/api/gateway/logs?limit=60');
      var devices = await A.get('/api/gateway/devices');
      var tab = 'players';
      var rules = data.rules || {};
      var dl = data.device_limit || {};
      var ka = (risk.risk || {}).keepalive || {};

      function playersTab() {
        return card('播放器黑白名单',
          '<div class="form-grid">' +
            '<div class="field"><label>模式</label><select id="r-mode">' +
              '<option value="blacklist"' + (rules.mode !== 'whitelist' ? ' selected' : '') + '>黑名单：命中即拦截</option>' +
              '<option value="whitelist"' + (rules.mode === 'whitelist' ? ' selected' : '') + '>白名单：只放行命中的</option>' +
            '</select></div>' +
            '<div class="field"><label>动作</label><select id="r-action">' +
              '<option value="block"' + (rules.action !== 'log' ? ' selected' : '') + '>直接拦截（403）</option>' +
              '<option value="log"' + (rules.action === 'log' ? ' selected' : '') + '>仅记录，先观察</option>' +
            '</select></div>' +
            '<div class="field"><label>拦截提示语</label><input id="r-msg" type="text" value="' + esc(rules.message || '') + '"></div>' +
            '<div class="field"><label>&nbsp;</label><label class="inline-check"><input id="r-on" type="checkbox"' +
              (rules.enabled !== false ? ' checked' : '') + '> 启用规则</label></div>' +
          '</div>' +
          '<div class="form-grid" style="margin-top:14px">' +
            '<div class="field"><label>客户端名（每行一个，支持 *）</label><textarea id="r-clients" rows="5" placeholder="Kodi&#10;Infuse&#10;*Transmission*">' +
              esc((rules.clients || []).join('\n')) + '</textarea></div>' +
            '<div class="field"><label>设备名</label><textarea id="r-devices" rows="5" placeholder="*网页*&#10;*TV*">' +
              esc((rules.devices || []).join('\n')) + '</textarea></div>' +
            '<div class="field"><label>User-Agent 关键词</label><textarea id="r-ua" rows="5" placeholder="*python*&#10;*curl*">' +
              esc((rules.user_agents || []).join('\n')) + '</textarea></div>' +
          '</div>' +
          '<div class="form-grid" style="margin-top:14px">' +
            '<div class="field"><label>IP 黑名单（每行一个，支持 CIDR）</label><textarea id="r-ipb" rows="4" placeholder="1.2.3.4&#10;10.0.0.0/8">' +
              esc((rules.ip_blacklist || []).join('\n')) + '</textarea></div>' +
            '<div class="field"><label>IP 白名单（非空时只允许这些网段）</label><textarea id="r-ipw" rows="4" placeholder="203.0.113.0/24">' +
              esc((rules.ip_whitelist || []).join('\n')) + '</textarea></div>' +
          '</div>' +
          '<div class="form-actions"><button class="btn primary" id="r-save">保存规则</button></div>' +
          '<p class="hint muted small" style="margin-top:10px">客户端名可在「会话与统计」里看到实际值；' +
          '不确定时先选「仅记录」，跑一天看拦截记录再切成拦截。</p>');
      }

      function deviceTab() {
        return card('设备上限',
            '<div class="form-grid">' +
              '<div class="field"><label>统计窗口（天）</label><input id="d-window" type="number" value="' + (dl.window_days || 7) + '"></div>' +
              '<div class="field"><label>超限处理</label><select id="d-act">' +
                '<option value="block"' + (dl.overflow_action !== 'log' ? ' selected' : '') + '>拦截新设备</option>' +
                '<option value="log"' + (dl.overflow_action === 'log' ? ' selected' : '') + '>仅记录</option>' +
              '</select></div>' +
              '<div class="field"><label>&nbsp;</label><label class="inline-check"><input id="d-on" type="checkbox"' +
                (dl.enforce !== false ? ' checked' : '') + '> 启用设备上限</label></div>' +
            '</div>' +
            '<div class="form-actions"><button class="btn primary" id="d-save">保存</button></div>' +
            '<p class="hint muted small" style="margin-top:10px">上限值来自套餐的「可绑定设备数」，0 表示不限。</p>') +
          '<div style="height:16px"></div>' +
          card('设备台账',
            table(['用户', '套餐', '设备数', '最近设备', '操作'],
              (devices.items || []).map(function (r) {
                var d0 = (r.devices || [])[0] || {};
                return '<tr><td>' + esc(r.name) + '</td><td>' + esc(r.plan || '—') + '</td>' +
                  '<td>' + r.count + (r.device_limit ? ' / ' + r.device_limit : '') + '</td>' +
                  '<td class="small muted">' + esc((d0.client || '') + ' · ' + (d0.device || '')) +
                  (d0.last ? ' · ' + tsFmt(d0.last) : '') + '</td>' +
                  '<td>' + (d0.fp ? '<button class="btn ghost small" data-unbind="' + esc(r.uid) + '|' +
                    esc(d0.fp) + '">解绑最近一台</button>' : '') + '</td></tr>';
              }), '还没有设备记录') +
            '<p class="hint muted small" style="margin-top:10px">解绑后该设备不再计入上限，下次访问会重新登记。</p>');
      }

      function keepaliveTab() {
        return card('保号规则',
          '<div class="form-grid">' +
            '<div class="field"><label>每月最低观看（分钟）</label><input id="k-min" type="number" value="' + (ka.min_minutes || 60) + '"></div>' +
            '<div class="field"><label>不达标处理</label><select id="k-act">' +
              '<option value="warn"' + (ka.action !== 'disable' ? ' selected' : '') + '>站内提醒</option>' +
              '<option value="disable"' + (ka.action === 'disable' ? ' selected' : '') + '>自动禁用</option>' +
            '</select></div>' +
            '<div class="field"><label>新账号保护期（天）</label><input id="k-skip" type="number" value="' + (ka.skip_new_days || 7) + '"></div>' +
            '<div class="field"><label>&nbsp;</label><label class="inline-check"><input id="k-on" type="checkbox"' +
              (ka.enabled ? ' checked' : '') + '> 启用保号</label></div>' +
          '</div>' +
          '<div class="form-actions">' +
            '<button class="btn primary" id="k-save">保存</button>' +
            '<button class="btn ghost" id="k-preview">预检（不执行）</button>' +
            '<button class="btn ghost" id="k-run">立即执行</button>' +
          '</div>' +
          '<p class="hint muted small" style="margin-top:10px">播放时长来自面板启动后的会话统计，' +
          '面板停摆期间的时长无法回溯；管理员账号不参与判定。</p>');
      }

      function logsTab() {
        var rows = (logs.items || []).map(function (i) {
          return '<tr><td class="muted small">' + tsFmt(i.at) + '</td>' +
            '<td>' + (i.blocked ? '<span class="badge danger">拦截</span>' : '<span class="badge muted">放行</span>') + '</td>' +
            '<td>' + esc(i.line_name || i.line || '—') + '</td>' +
            '<td>' + esc(i.user || '—') + '</td>' +
            '<td class="small">' + esc(i.client || '—') + '<br><span class="muted">' + esc(i.device || '') + '</span></td>' +
            '<td class="mono small">' + esc(i.ip || '—') + '</td>' +
            '<td class="small">' + esc(i.status) + (i.ms ? ' · ' + i.ms + 'ms' : '') + '</td>' +
            '<td class="small muted">' + esc(i.reason || (i.path || '')) + '</td></tr>';
        });
        return card('访问与拦截记录',
          table(['时间', '结果', '线路', '用户', '客户端', 'IP', '状态', '说明'], rows, '还没有记录'),
          '<button class="btn ghost" id="lg-refresh">刷新</button>');
      }

      function render() {
        var body = tab === 'players' ? playersTab() : tab === 'devices' ? deviceTab()
          : tab === 'keepalive' ? keepaliveTab() : logsTab();
        el.innerHTML = tabs([['players', '播放器黑白名单'], ['devices', '设备上限'], ['keepalive', '保号'], ['logs', '拦截记录']], tab, 'rtab') + body;
        bind();
      }

      async function saveRules() {
        var body = {
          rules: {
            enabled: el.querySelector('#r-on').checked,
            mode: el.querySelector('#r-mode').value,
            action: el.querySelector('#r-action').value,
            message: el.querySelector('#r-msg').value.trim(),
            clients: splitLines(el.querySelector('#r-clients').value),
            devices: splitLines(el.querySelector('#r-devices').value),
            user_agents: splitLines(el.querySelector('#r-ua').value),
            ip_blacklist: splitLines(el.querySelector('#r-ipb').value),
            ip_whitelist: splitLines(el.querySelector('#r-ipw').value)
          }
        };
        var r = await A.put('/api/gateway/rules', body);
        rules = r.rules || rules;
        A.toast('规则已生效', 'ok');
      }

      function bind() {
        el.querySelectorAll('[data-rtab]').forEach(function (b) {
          b.onclick = function () { tab = b.getAttribute('data-rtab'); render(); };
        });
        var rs = el.querySelector('#r-save');
        if (rs) rs.onclick = async function () {
          try { await saveRules(); render(); } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
        };
        var ds = el.querySelector('#d-save');
        if (ds) ds.onclick = async function () {
          try {
            await A.put('/api/gateway/rules', {
              device_limit: {
                enforce: el.querySelector('#d-on').checked,
                window_days: Number(el.querySelector('#d-window').value || 7),
                overflow_action: el.querySelector('#d-act').value
              }
            });
            A.toast('已保存', 'ok');
            data = await A.get('/api/gateway/rules');
            dl = data.device_limit || {};
          } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
        };
        el.querySelectorAll('[data-unbind]').forEach(function (b) {
          b.onclick = async function () {
            var parts = b.getAttribute('data-unbind').split('|');
            try {
              await A.post('/api/gateway/devices/unbind', { uid: parts[0], fp: parts[1] });
              A.toast('已解绑', 'ok');
              devices = await A.get('/api/gateway/devices');
              render();
            } catch (e) { A.toast(e.message || '操作失败', 'danger'); }
          };
        });
        var ks = el.querySelector('#k-save');
        if (ks) ks.onclick = async function () {
          try {
            var r = await A.put('/api/risk', {
              keepalive: {
                enabled: el.querySelector('#k-on').checked,
                min_minutes: Number(el.querySelector('#k-min').value || 0),
                action: el.querySelector('#k-act').value,
                skip_new_days: Number(el.querySelector('#k-skip').value || 0)
              }
            });
            ka = r.risk.keepalive;
            A.toast('已保存', 'ok');
          } catch (e) { A.toast(e.message || '保存失败', 'danger'); }
        };
        var kp = el.querySelector('#k-preview');
        if (kp) kp.onclick = async function () {
          try {
            var r = await A.get('/api/risk/keepalive/preview');
            A.modal({
              title: '保号预检 · 不达标 ' + r.count + ' 人',
              wide: true,
              body: table(['用户', '本月分钟', '差额'], (r.items || []).map(function (i) {
                return '<tr><td>' + esc(i.name) + '</td><td>' + i.minutes + '</td><td class="muted">缺 ' + i.short + '</td></tr>';
              }), '全部达标'),
              footer: '<button class="btn" data-close>关闭</button>'
            });
          } catch (e) { A.toast(e.message || '预检失败', 'danger'); }
        };
        var kr = el.querySelector('#k-run');
        if (kr) kr.onclick = async function () {
          if (!(await A.confirm('立即执行', '将对不达标用户执行保号处理，确定？'))) return;
          try {
            var r = await A.post('/api/risk/keepalive/run', {});
            A.toast('已处理 ' + ((r.handled || []).length) + ' 人', 'ok');
          } catch (e) { A.toast(e.message || '执行失败', 'danger'); }
        };
        var lr = el.querySelector('#lg-refresh');
        if (lr) lr.onclick = async function () {
          logs = await A.get('/api/gateway/logs?limit=60');
          render();
        };
      }

      el.innerHTML = loading();
      render();
    }
  };

  /* ==================================================================
     公开收银台 #/shop
     ================================================================== */
  A.renderShop = async function () {
    var root = document.getElementById('app');
    root.innerHTML = '<div class="auth-wrap"><div class="boot">正在加载商店…</div></div>';
    var data;
    try {
      data = await A.get('/api/shop');
    } catch (e) {
      root.innerHTML = '<div class="auth-wrap"><div class="auth-card"><h2>商店暂不可用</h2>' +
        '<p class="muted">' + esc(e.message || '请稍后再试') + '</p>' +
        '<a class="btn primary" href="#/account">进入用户中心</a></div></div>';
      return;
    }
    var shop = data.shop || {};
    var plans = data.plans || [];
    var me = null;
    try { me = await A.get('/api/account/shop'); } catch (e) { me = null; }

    function planCards() {
      return '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px">' +
        plans.map(function (p) {
          return '<div class="card" style="display:flex;flex-direction:column;gap:8px">' +
            (p.badge ? '<span class="badge accent" style="align-self:flex-start">' + esc(p.badge) + '</span>' : '') +
            '<h3 style="margin:0;font-size:17px">' + esc(p.name) + '</h3>' +
            '<div style="font-size:26px;font-weight:750">' + money(p.price) +
              '<span class="muted" style="font-size:12px;font-weight:400"> / ' + (p.days || 0) + ' 天</span></div>' +
            '<div class="muted small">' + (p.device_limit ? p.device_limit + ' 台设备' : '设备不限') +
              ' · ' + (p.concurrent ? p.concurrent + ' 路同时播放' : '并发不限') + '</div>' +
            (p.note ? '<div class="muted small">' + esc(p.note) + '</div>' : '') +
            '<button class="btn primary" data-buy="' + esc(p.id) + '" style="margin-top:auto">立即开通</button>' +
          '</div>';
        }).join('') + '</div>';
    }

    function buyModal(planId) {
      var plan = plans.filter(function (p) { return p.id === planId; })[0];
      if (!plan) return;
      var mode = me ? 'renew' : 'new';
      var channels = [];
      if (shop.epay_enabled) channels.push(['epay', '在线支付（支付宝 / 微信）']);
      if (shop.manual_enabled) channels.push(['manual', '人工转账']);
      if (!channels.length) channels.push(['manual', '人工转账']);
      var body =
        '<div class="user-filters" style="margin-bottom:12px">' +
          '<button class="btn ' + (mode === 'renew' ? 'primary' : 'ghost') + ' small" data-mode="renew"' +
            (me ? '' : ' disabled') + '>续费我的账号</button>' +
          '<button class="btn ' + (mode === 'new' ? 'primary' : 'ghost') + ' small" data-mode="new">开通新账号</button>' +
        '</div>' +
        '<div id="buy-form"></div>' +
        '<div class="field" style="margin-top:12px"><label>支付方式</label><select id="buy-channel">' +
          channels.map(function (c) { return '<option value="' + c[0] + '">' + c[1] + '</option>'; }).join('') +
        '</select></div>';
      var m = A.modal({
        title: plan.name + ' · ' + money(plan.price),
        body: body,
        footer: '<button class="btn" data-close>取消</button><button class="btn primary" id="buy-go">提交订单</button>'
      });
      function paint() {
        var box = m.modal.querySelector('#buy-form');
        if (mode === 'renew') {
          box.innerHTML = me
            ? '<p class="muted small">将续费账号 <b>' + esc(me.user.name) + '</b>，当前到期：' +
              (me.expire_at ? tsFmt(me.expire_at) : '—') + '</p>'
            : '<p class="muted small">请先在 <a href="#/account">用户中心</a> 用 Emby 账号登录后再续费。</p>';
        } else {
          box.innerHTML =
            '<div class="form-grid">' +
              '<div class="field"><label>用户名</label><input id="buy-user" type="text" placeholder="登录 Emby 用的账号"></div>' +
              '<div class="field"><label>密码</label><input id="buy-pw" type="password" placeholder="至少 6 位"></div>' +
            '</div>';
        }
      }
      paint();
      m.modal.querySelectorAll('[data-mode]').forEach(function (b) {
        b.onclick = function () {
          mode = b.getAttribute('data-mode');
          m.modal.querySelectorAll('[data-mode]').forEach(function (x) {
            x.className = 'btn small ' + (x.getAttribute('data-mode') === mode ? 'primary' : 'ghost');
          });
          paint();
        };
      });
      m.modal.querySelector('#buy-go').onclick = async function () {
        var payload = { plan_id: plan.id, channel: m.modal.querySelector('#buy-channel').value };
        if (mode === 'renew') {
          if (!me) { A.toast('请先登录用户中心', 'warn'); return; }
          payload.uid = me.user.id;
        } else {
          payload.username = m.modal.querySelector('#buy-user').value.trim();
          payload.password = m.modal.querySelector('#buy-pw').value;
        }
        try {
          var r = await A.post('/api/shop/order', payload);
          var o = r.order;
          m.close();
          if (r.pay_url) {
            A.modal({
              title: '订单已创建',
              body: '<p>订单号 <b class="mono">' + esc(o.no) + '</b>，应付 <b>' + money(o.amount) + '</b></p>' +
                '<p class="muted small">点击下方按钮前往收银台；支付完成后会自动开通，回到本页刷新即可。</p>',
              footer: '<button class="btn" data-close>稍后支付</button>' +
                '<a class="btn primary" href="' + esc(r.pay_url) + '" target="_blank">去支付</a>'
            });
          } else {
            var man = r.manual || {};
            A.modal({
              title: '订单已创建',
              body: '<p>订单号 <b class="mono">' + esc(o.no) + '</b>，应付 <b>' + money(o.amount) + '</b></p>' +
                (man.qrcode ? '<img src="' + esc(man.qrcode) + '" style="max-width:220px;border-radius:10px">' : '') +
                '<p class="muted small">' + esc(man.note || '请联系管理员确认到账。') + '</p>',
              footer: '<button class="btn primary" data-close>知道了</button>'
            });
          }
        } catch (e) { A.toast(e.message || '下单失败', 'danger'); }
      };
    }

    function redeeemBox() {
      if (!shop.card_enabled) return '';
      return '<div class="card" style="margin-top:16px"><div class="card-head"><h3 style="margin:0;font-size:15px">卡密兑换</h3></div>' +
        '<div class="user-filters" style="margin:0">' +
          '<input id="shop-card" type="text" placeholder="EMB-XXXX-XXXX-XXXX" style="flex:1">' +
          '<button class="btn primary" id="shop-redeem">兑换</button>' +
        '</div><p class="hint muted small" style="margin:8px 0 0">兑换需先登录用户中心，时长自动顺延。</p></div>';
    }

    root.innerHTML = '<div class="auth-wrap" style="max-width:980px;align-items:stretch">' +
      '<div class="card"><div class="card-head"><div>' +
        '<h2 style="margin:0 0 6px">' + esc(shop.shop_title || '开通 / 续费') + '</h2>' +
        '<p class="muted small" style="margin:0">' + esc(shop.shop_notice || '') + '</p>' +
      '</div><div class="spacer"></div>' +
      '<a class="btn ghost small" href="#/account">用户中心</a>' +
      '<a class="btn ghost small" href="#/overview">管理后台</a></div></div>' +
      '<div style="height:16px"></div>' +
      (shop.shop_enabled ? planCards() : '<div class="card"><div class="empty">商店暂停营业</div></div>') +
      redeeemBox() +
      '</div>';

    root.querySelectorAll('[data-buy]').forEach(function (b) {
      b.onclick = function () { buyModal(b.getAttribute('data-buy')); };
    });
    var rd = root.querySelector('#shop-redeem');
    if (rd) rd.onclick = async function () {
      var code = root.querySelector('#shop-card').value.trim();
      if (!code) return;
      try {
        var r = await A.post('/api/shop/redeem', { code: code });
        A.toast('兑换成功，+' + r.days + ' 天', 'ok');
      } catch (e) { A.toast(e.message || '兑换失败', 'danger'); }
    };
  };
})();
