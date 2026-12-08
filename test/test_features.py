# -*- coding: utf-8 -*-
"""针对上一轮新增账户功能的回归用例，全部使用本地 Mock Emby。"""
import http.cookiejar
import importlib.util
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.pop(0) if sys.path and sys.path[0] == str(HERE) else None
sys.path.insert(0, str(HERE))
sys.modules.pop('mock_emby', None)
import mock_emby

PANEL_PORT = 18117
EMBY_PORT = 18118
BASE = 'http://127.0.0.1:%d' % PANEL_PORT


def client():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [('X-Requested-With', 'emby-panel')]
    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(BASE + path, data=data, method=method,
                                         headers={'Content-Type': 'application/json'})
        try:
            with op.open(request, timeout=10) as response:
                payload = response.read()
                return response.status, json.loads(payload) if payload else {}
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            return exc.code, json.loads(payload) if payload else {}
    req.opener = op
    return req


def main():
    mock_emby.STATE = mock_emby.EmbyState()
    spec = importlib.util.spec_from_file_location('feature_panel_under_test', ROOT / 'emby_panel.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tmp = Path(tempfile.mkdtemp(prefix='emby-panel-features-'))
    emb = mock_emby.start(EMBY_PORT)
    panel = mod.Panel(data_dir=tmp, host='127.0.0.1', port=PANEL_PORT)
    server = mod.PanelServer(('127.0.0.1', PANEL_PORT), panel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    request = client()
    checks = 0
    def check(ok, label):
        nonlocal checks
        checks += 1
        if not ok: raise AssertionError(label)
        print('PASS', label)
    try:
        request('POST', '/api/setup', {'password':'panel123'})
        request('PUT', '/api/config', {'emby_url':'http://127.0.0.1:%d' % EMBY_PORT, 'api_key':'mock-key'})
        mock_emby.STATE.users.append({'Id':'u-bob','Name':'bob','Policy':{'IsAdministrator':False,'IsDisabled':False},'MockPassword':'pw123456'})
        panel.state['users_meta']['u-bob']={'expire_at':mod.now_ts()+60, 'disabled_by_expiry':True}
        mock_emby.STATE.user('u-bob')['Policy']['IsDisabled']=True
        panel.state['renewal_codes']=[{'code':'REN-TEST','days':5,'username':'bob','expires_at':0,'used_at':0,'revoked':False}]
        panel.save_state()
        # Failed policy re-enable must not consume the code or change expiry metadata.
        expiry_before=panel.state['users_meta']['u-bob']['expire_at']
        mock_emby.STATE.fail_paths.add('/Users/u-bob/Policy')
        status, result=request('POST','/api/renewals/redeem',{'code':'REN-TEST','username':'bob'})
        check(status==502 and panel.state['renewal_codes'][0]['used_at']==0 and panel.state['users_meta']['u-bob']['expire_at']==expiry_before,
              'Emby 续期失败不消费码、不提交新到期日: status=%s, code=%s, meta=%s' % (status, panel.state['renewal_codes'][0], panel.state['users_meta']['u-bob']))
        mock_emby.STATE.fail_paths.clear()
        status,result=request('POST','/api/renewals/redeem',{'code':'REN-TEST','username':'bob'})
        check(status==200 and result['expire_at']>mod.now_ts() and panel.state['renewal_codes'][0]['used_at']>0,
              '重试成功后续期码只消费一次')
        check(mock_emby.STATE.user('u-bob')['Policy']['IsDisabled'] is False,
              '到期自动禁用账号在成功续期后解禁')
        # An account disabled by an administrator must not be re-enabled by renewal.
        panel.state['users_meta']['u-bob']['disabled_by_expiry']=True
        status,_=request('PATCH','/api/users/u-bob',{'toggles':{'disabled':True}})
        check(status==200 and not panel.state['users_meta']['u-bob'].get('disabled_by_expiry'),
              '管理员手动禁用通过真实API清除自动解禁标记')
        panel.state['renewal_codes'].append({'code':'REN-MANUAL','days':2,'username':'bob','expires_at':0,'used_at':0,'revoked':False})
        panel.save_state()
        status,_=request('POST','/api/renewals/redeem',{'code':'REN-MANUAL','username':'bob'})
        check(status==200 and mock_emby.STATE.user('u-bob')['Policy']['IsDisabled'] is True,
              '续期不解除管理员手动禁用')
        # Permanent invite and strict numeric validation.
        status,data=request('POST','/api/invites',{'count':1,'expires_in_days':0,'user_expire_days':0,
          'welcome_message':'欢迎','server_address':'https://emby.example','client_links':['https://client.example']})
        code=data['codes'][0]
        inv=panel.find_invite(code)
        check(status==200 and inv['expires_at']==0,'零天邀请码有效期表示永久')
        status,info=request('GET','/api/register/check?code='+code)
        check(status==200 and info['welcome_message']=='欢迎' and info['server_address']=='https://emby.example' and info['client_links']==['https://client.example'],
              '邀请码校验返回完整引导信息')
        status,_=request('POST','/api/renewals',{'count':'bad','days':10})
        check(status==400,'非法整数参数返回400')
        # Expiry notifications require delivery and dedupe only after success.
        panel.state['users_meta']['u-bob']['expire_at']=mod.now_ts()+30
        panel.state['users_meta']['u-bob'].pop('disabled_by_expiry',None)
        panel.state['active']={}
        panel.config['notifications']['expiry_notice_days']=3
        panel.config['notifications']['webhook_url']=''
        mock_emby.STATE.sessions=[]
        panel.notify_expiring([])
        key='expiry:u-bob:%s' % panel.state['users_meta']['u-bob']['expire_at']
        check(key not in panel.state['notices_sent'],'离线无接收者时不提前标记到期提醒已发')
        mock_emby.STATE.add_playing_session(sid='bob-live',user='bob',uid='u-bob')
        panel.notify_expiring(mock_emby.STATE.sessions)
        check(any(x['session_id']=='bob-live' and '账号到期提醒' in x['body'].get('Header','') for x in mock_emby.STATE.messages),
              '到期提醒通过 Emby 会话消息送达')
        count=len(mock_emby.STATE.messages); panel.notify_expiring(mock_emby.STATE.sessions)
        check(len(mock_emby.STATE.messages)==count,'到期提醒按用户和到期日去重')
        webhook_events=[]
        panel.config['notifications']['webhook_url']='https://notify.example/endpoint'
        panel.send_webhook=lambda event,payload: webhook_events.append((event,payload)) or True
        panel.state['users_meta']['u-bob']['expire_at']=mod.now_ts()+45
        panel.notify_expiring([])
        check(webhook_events and webhook_events[-1][0]=='expiry' and webhook_events[-1][1]['user_id']=='u-bob',
              '离线用户到期通知调用 HTTPS Webhook 通道')
        # Concurrency control should warn then stop the newest session.
        panel.state['users_meta']['u-bob']['max_concurrent']=1
        sessions=[]; playing={}
        for sid in ['bob-live','bob-new']:
            sessions.append({'Id':sid,'UserId':'u-bob','UserName':'bob'})
            playing[sid]={'user_id':'u-bob','user':'bob','client':'Kodi','device':'TV','item':'Movie'}
        panel.state['active']={'bob-live':{'start':1},'bob-new':{'start':2}}
        panel.config['notifications']['concurrency_notice']=True
        panel.enforce_concurrency(playing,sessions)
        check('bob-new' in mock_emby.STATE.stops and any(x['session_id']=='bob-new' and '并发' in x['body'].get('Header','') for x in mock_emby.STATE.messages),
              '并发超限通知后停止最新会话')
        # API config does not leak secret URL, and omitted field preserves it.
        panel.config['notifications']['webhook_url']='https://notify.example/secret-token'
        status,config=request('GET','/api/config')
        check(status==200 and config['notifications']['has_webhook'] and 'webhook_url' not in config['notifications'] and 'secret-token' not in json.dumps(config),
              '配置API只暴露Webhook是否配置，不泄露地址')
        request('PUT','/api/config',{'notifications':{'expiry_notice_days':7,'concurrency_notice':False}})
        check(panel.config['notifications']['webhook_url']=='https://notify.example/secret-token',
              '保存其它通知设置不会清空Webhook')
        # Batch preview must remain owner-bound and one-shot.
        status,preview=request('POST','/api/users/batch/preview',{'user_ids':['u-bob'],'action':'disable'})
        check(status==200 and preview.get('token'),'批量禁用先产生预览令牌')
        second=client(); second('POST','/api/login',{'password':'panel123'})
        status,_=second('POST','/api/users/batch/apply',{'token':preview['token']})
        check(status==409 and preview['token'] in panel.batch_previews,
              '其他管理员会话不能执行或消费原会话预览')
        status,applied=request('POST','/api/users/batch/apply',{'token':preview['token']})
        check(status==200 and applied['succeeded']==1,'批量确认成功执行')
        status,_=request('POST','/api/users/batch/apply',{'token':preview['token']})
        check(status==409,'批量操作令牌一次性消费')
        # Previews become invalid when the policy changes, and when they expire.
        _,pending=request('POST','/api/users/batch/preview',{'user_ids':['u-bob'],'action':'enable'})
        request('PATCH','/api/users/u-bob',{'toggles':{'allow_download':True}})
        status,conflict=request('POST','/api/users/batch/apply',{'token':pending['token']})
        check(status==200 and conflict['failed']==1 and mock_emby.STATE.user('u-bob')['Policy']['IsDisabled'],
              '预览后权限改变时拒绝覆盖最新策略')
        _,pending=request('POST','/api/users/batch/preview',{'user_ids':['u-bob'],'action':'enable'})
        panel.batch_previews[pending['token']]['expires']=mod.now_ts()-1
        status,_=request('POST','/api/users/batch/apply',{'token':pending['token']})
        check(status==409,'过期预览令牌不可执行')
        _,pending=request('POST','/api/users/batch/preview',{'user_ids':['u-bob'],'action':'enable'})
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _: request('POST','/api/users/batch/apply',{'token':pending['token']}),range(2)))
        check(sorted(r[0] for r in results)==[200,409], '同时确认同一令牌最多执行一次')
        # Two distinct previews of the same original policy cannot both overwrite it.
        previews=[request('POST','/api/users/batch/preview',{'user_ids':['u-bob'],'action':'disable'})[1] for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda p: request('POST','/api/users/batch/apply',{'token':p['token']}),previews))
        check(sum(r[1]['succeeded'] for r in results)==1 and sum(r[1]['failed'] for r in results)==1,
              '不同预览并行更改同一用户时仅一个成功且另一个报告冲突')
        # Invalid configuration is rejected without changing memory or disk.
        before=json.loads(json.dumps(panel.config))
        status,_=request('PUT','/api/config',{'emby_url':'https://changed.example','notifications':{'expiry_notice_days':9,'webhook_url':'http://invalid.example'}})
        check(status==400 and panel.config==before and json.loads(panel.config_store.path.read_text())==before,
              '无效配置整项回滚，内存和磁盘均保持原值')
        status,new=request('POST','/api/users',{'name':'new-limit','password':'secret123','max_concurrent':2})
        uid=new['user']['id']
        check(status==200 and panel.state['users_meta'][uid]['max_concurrent']==2,
              '新建用户的并发上限实际持久化')
        # Notification batches rotate so the 501st and later users are not starved.
        saved_meta=panel.state['users_meta']
        panel.state['users_meta']={'notice-%d'%i:{'expire_at':mod.now_ts()+100} for i in range(501)}
        seen=[]; deliver=panel._deliver_notice
        panel._deliver_notice=lambda key,uid,*args: seen.append(uid) or False
        panel.notice_cursor=0
        try:panel.notify_expiring([]);panel.notify_expiring([])
        finally:panel._deliver_notice=deliver;panel.state['users_meta']=saved_meta
        check(len(set(seen))==501,'通知轮转覆盖超过500个账号')
        # A monitor run and renewal for one user share a lock across API calls.
        meta=panel.state['users_meta']['u-bob']
        meta.update(expire_at=mod.now_ts()-1)
        meta.pop('expired_handled',None);meta.pop('disabled_by_expiry',None)
        mock_emby.STATE.user('u-bob')['Policy']['IsDisabled']=False
        entered=threading.Event();release=threading.Event();renew_done=threading.Event();out={}
        original_policy=panel.get_policy
        def blocked_policy(user_id):
            if threading.current_thread().name=='expiry-race':
                entered.set()
                if not release.wait(3):raise AssertionError('expiry barrier timeout')
            return original_policy(user_id)
        panel.get_policy=blocked_policy
        expiry_thread=threading.Thread(target=panel.enforce_expiry,name='expiry-race')
        def renew_during_expiry():
            try:out['renew']=request('POST','/api/users/u-bob/renew',{'days':2})
            finally:renew_done.set()
        renew_thread=threading.Thread(target=renew_during_expiry)
        try:
            expiry_thread.start();check(entered.wait(2),'到期巡检进入受控并发场景')
            renew_thread.start()
            check(not renew_done.wait(.15),'同用户续期等待正在执行的到期巡检')
        finally:
            release.set();expiry_thread.join(4)
            if renew_thread.ident:renew_thread.join(4)
            panel.get_policy=original_policy
        check(not expiry_thread.is_alive() and not renew_thread.is_alive() and out.get('renew',(0,))[0]==200
              and meta['expire_at']>mod.now_ts() and not mock_emby.STATE.user('u-bob')['Policy']['IsDisabled'],
              '并发巡检和续期完成后账号到期日与启用状态一致')
        panel.state['renewal_codes'].append({'code':'REN-PARALLEL','days':2,'username':'bob','expires_at':0,'used_at':0,'revoked':False})
        old_expiry=meta['expire_at']
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _: request('POST','/api/renewals/redeem',{'code':'REN-PARALLEL','username':'bob'}),range(2)))
        check(sorted(r[0] for r in results)==[200,400] and meta['expire_at']==old_expiry+2*86400,
              '同一续期码并发兑换只延长一次')
        # Revocation cannot interleave after Emby re-enable but before code commit.
        meta.update(disabled_by_expiry=True,expired_handled=True)
        mock_emby.STATE.user('u-bob')['Policy']['IsDisabled']=True
        panel.state['renewal_codes'].append({'code':'REN-REVOKE','days':1,'username':'bob','expires_at':0,'used_at':0,'revoked':False})
        entered=threading.Event();release=threading.Event();revoke_done=threading.Event();out={}
        def blocked_redeem_policy(user_id):
            entered.set()
            if not release.wait(3):raise AssertionError('redemption barrier timeout')
            return original_policy(user_id)
        panel.get_policy=blocked_redeem_policy
        def redeem_before_revoke():
            out['redeem']=request('POST','/api/renewals/redeem',{'code':'REN-REVOKE','username':'bob'})
        def revoke_during_redeem():
            try:out['revoke']=second('POST','/api/renewals/REN-REVOKE/revoke')
            finally:revoke_done.set()
        redeem_thread=threading.Thread(target=redeem_before_revoke)
        revoke_thread=threading.Thread(target=revoke_during_redeem)
        try:
            redeem_thread.start();check(entered.wait(2),'续期兑换进入受控撤销并发场景')
            revoke_thread.start()
            check(not revoke_done.wait(.15),'作废请求等待正在执行的续期事务')
        finally:
            release.set();redeem_thread.join(4)
            if revoke_thread.ident:revoke_thread.join(4)
            panel.get_policy=original_policy
        check(not redeem_thread.is_alive() and not revoke_thread.is_alive() and out.get('redeem',(0,))[0]==200
              and panel.state['renewal_codes'][-1]['used_at']>0 and not mock_emby.STATE.user('u-bob')['Policy']['IsDisabled'],
              '兑换与撤销交错后Emby状态和码消费记录保持一致')
        panel.config['verify_ssl']=False
        with patch.object(mod.urllib.request,'urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.status=200
            delivered=mod.Panel.send_webhook(panel,'test',{})
            context=urlopen.call_args.kwargs['context']
        check(delivered and context.check_hostname and context.verify_mode==mod.ssl.CERT_REQUIRED,
              'Emby关闭证书校验不会关闭Webhook独立TLS校验')
        print('FEATURE_CHECKS:', checks)
        return 0
    finally:
        server.shutdown(); server.server_close(); emb.shutdown(); emb.server_close()


if __name__=='__main__':
    sys.exit(main())
