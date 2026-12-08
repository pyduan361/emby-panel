/* Optional administrative workflow extensions. */
(function () {
  'use strict';
  var A = window.App, V = A.views;
  function esc(x) { return A.esc(x == null ? '' : x); }
  function errorBox(err) { return '<div class="banner"><div class="ico">⚠️</div><div>' + esc(err && err.message || err) + '</div></div>'; }
  function table(head, rows) {
    return '<div class="table-wrap"><table><thead><tr>' + head.map(function (h) { return '<th>' + h + '</th>'; }).join('') + '</tr></thead><tbody>' + (rows.join('') || '<tr><td colspan="8" class="muted">暂无数据</td></tr>') + '</tbody></table></div>';
  }
  function safeDate(ts) { return ts ? A.fmtDate(new Date(Number(ts) * 1000).toISOString()) : '长期'; }
  function getSelected(root) {
    var userTable = root.querySelector('[data-user-table]');
    return userTable ? Array.prototype.map.call(userTable.querySelectorAll('[data-bulk-user]:checked'), function (x) { return x.value; }) : [];
  }
  function renderTemplatePanel(el) {
    var host = el.querySelector('[data-feature-templates]'); if (!host) return;
    A.get('/api/policy-templates').then(function (data) {
      var items = data.items || [];
      host.innerHTML = '<div class="card section-gap"><div class="card-head"><div><h3>权限模板</h3><p class="hint">从现有用户复制媒体库、设备、下载和转码权限</p></div><button class="btn small" data-action="feature.template-create">＋ 保存模板</button></div>' + table(['模板','来源用户','操作'], items.map(function (t) { return '<tr><td>' + esc(t.name) + '</td><td>' + esc(t.source_username || t.source_user_id) + '</td><td><button class="btn small danger" data-action="feature.template-delete" data-id="' + esc(t.id) + '">删除</button></td></tr>'; })) + '</div>';
      var select = el.querySelector('[name="bulk-template"]');
      if (select) select.innerHTML = '<option value="">选择权限模板</option>' + items.map(function (t) { return '<option value="' + esc(t.id) + '">' + esc(t.name) + '</option>'; }).join('');
    }).catch(function (e) { host.innerHTML = errorBox(e); });
  }
  var users = V.users, usersMount = users.mount;

  // 用户列表是分页渲染的，每翻一页都是新 DOM。把这个增强抽成幂等函数，
  // 初次挂载和 users:rendered 事件都调它，批量选择与快捷按钮才不会翻页就消失。
  function enhanceUserTable(el) {
    var card = el.querySelector('.card'); if (!card) return;
    var tableEl = card.querySelector('[data-user-table] table'); if (!tableEl) return;
    var head = tableEl.querySelector('thead tr');
    if (head && !head.querySelector('[data-select-head]')) head.insertAdjacentHTML('afterbegin', '<th data-select-head>选择</th>');
    tableEl.querySelectorAll('tbody tr').forEach(function (row) {
      if (row.querySelector('[data-bulk-user]')) return;
      var cells = row.querySelectorAll('td');
      if (!cells.length || !cells[0].querySelector('b')) return;
      var idNode = row.querySelector('td .muted'); var id = idNode && idNode.textContent || '';
      if (!id) return;
      row.insertAdjacentHTML('afterbegin', '<td><input type="checkbox" data-bulk-user value="' + esc(id) + '" aria-label="选择用户"></td>');
      var actions = row.querySelector('td.actions');
      var udata = (V.users._featureUsers || []).find(function (u) { return String(u.id) === String(id); });
      var tds = row.querySelectorAll('td');
      if (udata && Number(udata.max_concurrent || 0) > 0 && tds.length > 4) tds[4].insertAdjacentHTML('beforeend', '<div class="small muted">并发上限 ' + esc(udata.max_concurrent) + ' / ' + esc(udata.active_sessions || 0) + '</div>');
      if (actions) {
        var userName = row.querySelector('td b'); var name = userName ? userName.textContent : id;
        actions.insertAdjacentHTML('beforeend', ' <button class="btn small" data-action="feature.reset-password" data-id="' + esc(id) + '" data-name="' + esc(name) + '">生成新密码</button> <button class="btn small" data-action="feature.renew-user" data-id="' + esc(id) + '" data-name="' + esc(name) + '">续期</button>');
      }
    });
  }

  users.mount = async function (el) {
    await usersMount.call(this, el);
    var card = el.querySelector('.card'); if (!card) return;
    if (!card.querySelector('[data-user-table] table')) { card.insertAdjacentHTML('beforeend','<div data-feature-templates></div>'); renderTemplatePanel(el); return; }
    enhanceUserTable(el);
    el.addEventListener('users:rendered', function () { enhanceUserTable(el); });
    var filter = card.querySelector('.user-filters');
    if (!filter) card.insertAdjacentHTML('afterbegin','<div class="user-filters"><input type="text" data-user-search placeholder="搜索用户名"><select data-user-filter><option value="all">全部用户</option></select></div>');
    filter = card.querySelector('.user-filters');
    if (filter && !card.querySelector('[data-feature-batch]')) {
      filter.insertAdjacentHTML('afterend', '<form data-feature-batch class="batch-tools"><label class="inline-check"><input type="checkbox" data-select-visible>全选本页</label><span data-selected-count>已选 0 人</span><select name="batch-action"><option value="template">应用权限模板</option><option value="enable">批量启用</option><option value="disable">批量禁用</option></select><select name="bulk-template"><option value="">选择权限模板</option></select><button class="btn small primary" type="submit">预览操作</button></form><div data-feature-templates></div>');
      var form = card.querySelector('[data-feature-batch]');
      var userTable = card.querySelector('[data-user-table]');
      var actionSelect = form.querySelector('[name="batch-action"]'), templateSelect = form.querySelector('[name="bulk-template"]');
      function syncBatchTemplate() { templateSelect.style.display = actionSelect.value === 'template' ? '' : 'none'; }
      actionSelect.addEventListener('change', syncBatchTemplate); syncBatchTemplate();
      function syncBatchSelection() {
        var selected = userTable ? userTable.querySelectorAll('[data-bulk-user]:checked').length : 0;
        var out = form.querySelector('[data-selected-count]');
        if (out) out.textContent = '已选 ' + selected + ' 人';
        var selectVisible = form.querySelector('[data-select-visible]');
        var visible = userTable ? Array.prototype.filter.call(userTable.querySelectorAll('tbody tr'), function (row) {
          return row.style.display !== 'none' && row.querySelector('[data-bulk-user]');
        }) : [];
        var selectedVisible = visible.filter(function (row) { return row.querySelector('[data-bulk-user]').checked; }).length;
        if (selectVisible) {
          selectVisible.checked = visible.length > 0 && selectedVisible === visible.length;
          selectVisible.indeterminate = selectedVisible > 0 && selectedVisible < visible.length;
        }
      }
      card.addEventListener('change', function (e) {
        if (e.target.matches('[data-select-visible]') && userTable) {
          userTable.querySelectorAll('tbody tr').forEach(function (row) {
            var c = row.querySelector('[data-bulk-user]');
            if (c && row.style.display !== 'none') c.checked = e.target.checked;
          });
        }
        if (e.target.matches('[data-select-visible], [data-bulk-user]')) syncBatchSelection();
      });
      var search = card.querySelector('[data-user-search]'), filt = card.querySelector('[data-user-filter]');
      [search, filt].forEach(function (node) { if (node) node.addEventListener(node === search ? 'input' : 'change', function () { if (userTable) userTable.querySelectorAll('tbody tr').forEach(function (r) { var c = r.querySelector('[data-bulk-user]'); if (c && r.style.display === 'none') c.checked = false; }); syncBatchSelection(); }); });
      syncBatchSelection();
    }
    if (!card.querySelector('[data-feature-templates]')) card.insertAdjacentHTML('beforeend', '<div data-feature-templates></div>');
    renderTemplatePanel(el);
    if (!el.querySelector('[data-renewal-panel]')) el.insertAdjacentHTML('beforeend', '<div class="card section-gap" data-renewal-panel><div class="card-head"><div><h3>账号续期码</h3><p class="hint">续期码可绑定指定用户名；不绑定时由用户填写账号兑换</p></div></div><form data-feature-renewal class="form-grid"><div class="field"><label>数量</label><input name="count" type="number" min="1" max="50" value="1"></div><div class="field"><label>续期天数</label><input name="days" type="number" min="1" max="3650" value="30"></div><div class="field"><label>码有效期（天，0=永久）</label><input name="expires_in_days" type="number" min="0" max="3650" value="7"></div><div class="field"><label>绑定用户名（可空）</label><input name="username"></div><button class="btn primary" type="submit">生成续期码</button></form><div data-renewal-list class="section-gap"></div></div>');
    loadRenewals(el);
  };
  async function loadRenewals(el) {
    var host = el.querySelector('[data-renewal-list]'); if (!host) return;
    try { var d = await A.get('/api/renewals'); host.innerHTML = table(['续期码','天数','绑定账号','到期','状态','使用者','操作'], (d.items || []).map(function (r) { return '<tr><td class="mono">' + esc(r.code) + '</td><td>' + esc(r.days) + '</td><td>' + esc(r.username || '不限') + '</td><td>' + safeDate(r.expires_at) + '</td><td>' + esc(r.status) + '</td><td>' + esc(r.used_by || '—') + '</td><td><button class="btn small" data-action="feature.renew-copy" data-code="' + esc(r.code) + '">复制续期链接</button> <button class="btn small danger" data-action="feature.renew-revoke" data-code="' + esc(r.code) + '">作废</button></td></tr>'; })); } catch (e) { host.innerHTML = errorBox(e); }
  }
  users.actions['feature.template-create'] = function () {
    var options = (V.users._featureUsers || []).map(function (u) { return '<option value="' + esc(u.id) + '">' + esc(u.name) + '</option>'; }).join('');
    var m = A.modal({title:'保存权限模板',body:'<form data-feature-template-create><div class="field"><label>模板名称</label><input name="name" required maxlength="80"></div><div class="field"><label>复制哪个用户的权限</label><select name="source_user_id">' + options + '</select></div><div class="form-actions"><button class="btn primary">保存模板</button></div></form>'});
    m.modal.querySelector('form').onsubmit=async function(e){e.preventDefault();var f=e.currentTarget;try{await A.post('/api/policy-templates',{name:f.elements.name.value,source_user_id:f.elements.source_user_id.value});m.close();A.toast('模板已保存','ok');A.route();}catch(x){A.toast(x.message,'err');}};
  };
  users.actions['feature.template-delete'] = async function(el){if(!await A.confirm('删除模板','确定删除此权限模板？'))return;await A.del('/api/policy-templates/'+encodeURIComponent(el.dataset.id));A.route();};
  users.actions['feature.reset-password'] = async function(el){if(!await A.confirm('生成新密码','这会立刻替换旧密码，新密码只显示一次。确定继续？'))return;var d=await A.post('/api/users/'+encodeURIComponent(el.dataset.id)+'/password',{generate:true});if(!d||!d.password)throw new Error('服务器未返回随机新密码，请确认已升级后端');var m=A.modal({title:'新密码 · '+el.dataset.name,body:'<p class="banner">请立即复制并安全交付。关闭后面板无法再次查看；明文不会保存。</p><input class="once-secret" readonly value="'+esc(d.password)+'" data-once-secret><button class="btn" data-copy-secret>复制密码</button>'});m.modal.querySelector('[data-copy-secret]').onclick=function(){A.copy(m.modal.querySelector('[data-once-secret]').value).then(function(){A.toast('已复制','ok');});};var wipe=function(){var x=m.modal.querySelector('[data-once-secret]');if(x)x.value='';};m.modal.querySelector('[data-close]').addEventListener('click',wipe);m.root.addEventListener('mousedown',function(e){if(e.target===m.root)wipe();});};
  users.actions['feature.renew-user'] = function(el){var m=A.modal({title:'续期账号',body:'<form data-feature-user-renew><div class="field"><label>续期天数</label><input name="days" type="number" min="1" max="3650" value="30"></div><div class="form-actions"><button class="btn primary">确认续期</button></div></form>'});m.modal.querySelector('form').onsubmit=async function(e){e.preventDefault();try{var d=await A.post('/api/users/'+encodeURIComponent(el.dataset.id)+'/renew',{days:Number(e.currentTarget.elements.days.value)});A.toast('已续期至 '+safeDate(d.expire_at),'ok');m.close();A.route();}catch(x){A.toast(x.message,'err');}};};
  users.forms['feature-renewal']=async function(fd){var d=await A.post('/api/renewals',{count:Number(fd.get('count')),days:Number(fd.get('days')),expires_in_days:Number(fd.get('expires_in_days')),username:fd.get('username')||''});A.toast('生成续期码：'+(d.codes||[]).join('、'),'ok');A.route();};
  users.forms['feature-batch']=async function(fd,form){var ids=getSelected(form.closest('.card'));if(!ids.length)return A.toast('请先选择用户','err');var action=fd.get('batch-action'),payload={user_ids:ids,action:action};if(action==='template'){payload.template_id=fd.get('bulk-template');if(!payload.template_id)return A.toast('请选择权限模板','err');}var d=await A.api('POST','/api/users/batch/preview',payload,{timeout:150000});var rows=(d.items||[]).map(function(u){return '<tr><td>'+esc(u.name||u.id)+'</td><td>'+esc(u.error||JSON.stringify(u.changes||{}))+'</td></tr>';});var m=A.modal({title:'批量操作预览',wide:true,body:table(['用户','变更/原因'],rows),footer:'<button class="btn" data-close>取消</button><button class="btn primary" data-batch-apply '+(!d.token?'disabled':'')+'>确认执行</button>'});var b=m.modal.querySelector('[data-batch-apply]');b.onclick=async function(){b.disabled=true;try{var r=await A.api('POST','/api/users/batch/apply',{token:d.token},{timeout:150000});var results=r.results||r.items||[];m.modal.querySelector('.modal-body').innerHTML=table(['用户','结果','详情'],results.map(function(x){return '<tr><td>'+esc(x.name||x.id)+'</td><td>'+((x.ok===false||x.error)?'失败':'成功')+'</td><td>'+esc(x.error||x.message||'完成')+'</td></tr>';}));b.textContent='关闭并刷新';b.disabled=false;b.onclick=function(){m.close();A.route();};}catch(e){b.disabled=false;A.toast(e.message,'err');}};};
  users.actions['feature.renew-copy']=function(el){A.copy(location.origin+'/#/renew?code='+encodeURIComponent(el.dataset.code)).then(function(){A.toast('续期链接已复制','ok');});};
  users.actions['feature.renew-revoke']=async function(el){if(!await A.confirm('作废续期码','确定作废 '+el.dataset.code+'？'))return;await A.post('/api/renewals/'+encodeURIComponent(el.dataset.code)+'/revoke');A.route();};
  document.addEventListener('submit',function(e){var f=e.target;if(f.matches('[data-feature-renewal]')){e.preventDefault();var handler=users.forms['feature-renewal'];handler(new FormData(f),f).catch(function(x){A.toast(x.message,'err');});}});
  document.addEventListener('submit',function(e){var f=e.target;if(f.matches('[data-feature-batch]')){e.preventDefault();users.forms['feature-batch'](new FormData(f),f).catch(function(x){A.toast(x.message,'err');});}});
  var inviteView=V.invites,inviteMount=inviteView.mount;
  inviteView.mount=async function(el){await inviteMount.call(this,el);var g=el.querySelector('form[data-form="invite-create"] .form-grid');if(g&&!g.querySelector('[name="welcome_message"]'))g.insertAdjacentHTML('beforeend','<div class="field"><label>欢迎说明</label><textarea name="welcome_message"></textarea></div><div class="field"><label>Emby 地址</label><input name="server_address"></div><div class="field"><label>客户端链接（每行一个）</label><textarea name="client_links"></textarea></div>');};
  var inviteCreate=inviteView.forms['invite-create'];
  inviteView.forms['invite-create']=async function(fd,form){var links=String(fd.get('client_links')||'').split(/\n/).map(function(x){return x.trim();}).filter(Boolean);if(links.some(function(x){return !/^https?:\/\//i.test(x);}))return A.toast('客户端链接需使用 HTTP(S)','err');var submit=form&&form.querySelector('[type="submit"]');if(submit&&submit.disabled)return;if(submit){submit.disabled=true;submit.textContent='生成中…';}try{return await inviteCreate(fd,form);}finally{if(submit){submit.disabled=false;submit.textContent='生成邀请码';}}};
  var sessionView=V.sessions,sessionMount=sessionView.mount;
  sessionView.mount=async function(el){await sessionMount.call(this,el);el.querySelectorAll('button[data-action="session.stop"]').forEach(function(b){if(!b.parentElement.querySelector('[data-action="feature.session-message"]'))b.insertAdjacentHTML('afterend',' <button class="btn small" data-action="feature.session-message" data-id="'+esc(b.dataset.id)+'">发消息</button>');});};
  sessionView.actions['feature.session-message']=function(el){var m=A.modal({title:'发送会话消息',body:'<form data-message><div class="field"><label>标题</label><input name="header" value="面板通知" maxlength="80"></div><div class="field"><label>内容</label><textarea name="text" maxlength="500" required></textarea></div><button class="btn primary">发送</button></form>'});m.modal.querySelector('form').onsubmit=async function(e){e.preventDefault();var f=e.currentTarget;try{await A.post('/api/sessions/'+encodeURIComponent(el.dataset.id)+'/message',{header:f.elements.header.value,text:f.elements.text.value});m.close();A.toast('已发送','ok');}catch(x){A.toast(x.message,'err');}};};
  var settingsView=V.settings,settingsMount=settingsView.mount;
  settingsView.mount=async function(el){await settingsMount.call(this,el);var n=(A.state.config||{}).notifications||{};if(!el.querySelector('[data-extra-settings]'))el.insertAdjacentHTML('beforeend','<div class="card section-gap" data-extra-settings><h3>到期提醒 / 通知</h3><p class="hint">自助中心会显示到期提醒；Webhook 留空保持现有配置；勾选清除才关闭。</p><form data-extra-notify><div class="form-grid"><div class="field"><label>到期前提醒（天）</label><input type="number" name="expiry_notice_days" min="0" max="365" value="'+esc(n.expiry_notice_days||0)+'"></div><div class="field"><label>HTTPS Webhook（留空保持不变）</label><input type="password" name="webhook_url" autocomplete="off" placeholder="'+(n.has_webhook?'已配置（留空保持不变）':'未配置')+'"></div></div><label class="inline-check"><input type="checkbox" name="clear_webhook">清除已配置 Webhook</label><label class="inline-check"><input type="checkbox" name="concurrency_notice"'+(n.concurrency_notice===false?'':' checked')+'>并发超限提醒</label><div class="form-actions"><button class="btn primary">保存</button></div></form></div><div class="card section-gap" data-extra-audit><div class="card-head"><h3>操作审计</h3><button type="button" class="btn small" data-action="feature.audit">刷新</button></div><div data-audit-list>加载中…</div></div>');var f=el.querySelector('[data-extra-notify]');f.onsubmit=async function(e){e.preventDefault();try{var notice={expiry_notice_days:Number(f.elements.expiry_notice_days.value),concurrency_notice:f.elements.concurrency_notice.checked};var hook=f.elements.webhook_url.value.trim();if(f.elements.clear_webhook.checked){notice.webhook_url='';}else if(hook){notice.webhook_url=hook;}await A.api('PUT','/api/config',{notifications:notice});await A.refreshConfig();A.toast('已保存','ok');}catch(x){A.toast(x.message,'err');}};loadAudit(el);};
  async function loadAudit(el){var host=el.querySelector('[data-audit-list]');if(!host)return;try{var d=await A.get('/api/audit');host.innerHTML=table(['时间','操作','用户','结果','详情'],(d.items||[]).map(function(x){return '<tr><td>'+safeDate(x.at)+'</td><td>'+esc(x.action)+'</td><td>'+esc((x.user_ids||[]).join(', '))+'</td><td>'+esc(x.result||'ok')+'</td><td class="wrap-text">'+esc(x.detail||JSON.stringify(x.changed_fields||[]))+'</td></tr>';}));}catch(x){host.innerHTML=errorBox(x);}}
  settingsView.actions['feature.audit']=function(el){loadAudit(el.closest('[data-extra-audit]').parentElement);};
})();
